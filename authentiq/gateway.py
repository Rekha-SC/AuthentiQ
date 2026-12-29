"""
gateway.py — the AuthentiQ API GATEWAY: the only door into the platform.

Every request passes these checks, in this order, before any business code runs:
    1. Authentication   a valid 15-minute access token (JWT, RS256) signed by AuthentiQ
    2. Account status   the HR account and its employer are still active (a block works at once)
    3. Authorisation    the token's scope allows this action (verify:read / consent:write)
    4. Rate limit       at most N verifications per employer per minute (429 + Retry-After)
    5. Input checks     typed fields, ID and PAN formats, upload size and real PDF type
    6. Object access    an employer only ever sees ITS OWN consents (else 404, so it learns nothing)
    7. Logging          every call (method, path, employer, status, time) goes to gateway_log

The employer is ALWAYS taken from the signed token, never from the request body,
so one employer cannot act as another by editing a field.

Candidate endpoints (OTP, approve, decline) need no HR login: the candidate proves
themselves with the OTP sent to their own phone and email.
"""
import os
import tempfile
import threading
import time
from collections import defaultdict, deque
from dataclasses import asdict
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

import config
from authentiq.consent import (AUTHENTIQ_ID_PATTERN, ConsentOutcome, approve_with_otp, candidate_view,
                               consent_summary, create_request, decline, employer_consents, load_consent, send_otp)
from authentiq.tokens import InvalidAccessTokenError, verify_access_token
from authentiq.verification import employer_scans, verify_letter
from shared.clock import now_utc, to_text
from shared.database import fetch_value, open_database

PAN_PATTERN = r"^[A-Z]{5}[0-9]{4}[A-Z]$"
PHONE_PATTERN = r"^\+91[6-9][0-9]{9}$"
EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[a-z]{2,}$"
RATE_WINDOW_SECONDS = 60


class ConsentRequestBody(BaseModel):
    authentiq_id: str = Field(pattern=AUTHENTIQ_ID_PATTERN.pattern)
    hiring_reference: str = Field(min_length=1, max_length=40)
    candidate_phone: str = Field(pattern=PHONE_PATTERN)
    candidate_email: str = Field(pattern=EMAIL_PATTERN, max_length=120)


class OtpBody(BaseModel):
    otp: str = Field(pattern=rf"^[0-9]{{{config.OTP_DIGITS}}}$")


class SlidingWindowRateLimiter:
    """Remembers when each employer last called; allows at most `limit` calls in any 60 seconds.
    In memory, so it is per gateway process. With several gateway servers, the same idea runs on Redis."""

    def __init__(self, limit: int):
        self.limit = limit
        self.call_times: dict[str, deque] = defaultdict(deque)
        self.lock = threading.Lock()                     # FastAPI runs requests on several threads

    def seconds_until_allowed(self, caller_key: str) -> int:
        """0 = allowed now (and the call is counted); otherwise how long to wait."""
        current_time = time.monotonic()
        with self.lock:
            recent_calls = self.call_times[caller_key]
            while recent_calls and current_time - recent_calls[0] >= RATE_WINDOW_SECONDS:
                recent_calls.popleft()
            if len(recent_calls) >= self.limit:
                return int(RATE_WINDOW_SECONDS - (current_time - recent_calls[0])) + 1
            recent_calls.append(current_time)
            return 0


def outcome_response(outcome: ConsentOutcome, success_status: int = 200, refusal_status: int = 409) -> JSONResponse:
    """Consent functions RETURN refusals (so their audit rows are kept); here they become HTTP answers."""
    return JSONResponse(status_code=success_status if outcome.ok else refusal_status,
                        content={"ok": outcome.ok, "message": outcome.message,
                                 "consent_id": outcome.consent_id, "status": outcome.status})


def create_gateway_app(database_path: Path = config.AUTHENTIQ_DB, client_for=None,
                       verifications_per_minute: int = config.VERIFICATIONS_PER_MINUTE,
                       tamper_locator=None, report_writer=None) -> FastAPI:
    """client_for(issuer_code) -> EmployerConnectorClient. Real HTTP in run_platform.py, in-process in the checks.
    tamper_locator / report_writer: Step 10's CNN heatmap and HR report (both optional, see verify_letter)."""
    app = FastAPI(title="AuthentiQ API gateway", version="1.0")
    bearer_scheme = HTTPBearer(auto_error=False)
    rate_limiter = SlidingWindowRateLimiter(verifications_per_minute)

    # Each endpoint opens its OWN connection with "with open_database(...)": a SQLite connection may only be
    # used by the thread that opened it, and FastAPI may run a dependency and its endpoint on different threads.

    def require_scope(scope: str):
        def check_caller(request: Request,
                         credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme)) -> dict:
            try:
                claims = verify_access_token(credentials.credentials if credentials else None)
            except InvalidAccessTokenError as token_problem:
                raise HTTPException(401, str(token_problem), headers={"WWW-Authenticate": "Bearer"})
            request.state.company_code = claims["employer"]
            account_status = fetch_value(database_path, "SELECT status FROM employer_accounts WHERE account_id = ?",
                                         (claims["sub"],))
            if account_status != "active":
                raise HTTPException(403, "Account or employer blocked")
            if scope not in claims["scope"].split():
                raise HTTPException(403, f"Token lacks the '{scope}' scope")
            return claims
        return check_caller

    @app.middleware("http")
    async def log_every_call(request: Request, call_next):
        start_time = time.perf_counter()
        response = await call_next(request)
        with open_database(database_path) as connection:
            connection.execute(
                "INSERT INTO gateway_log (event_time, method, path, company_code, status_code, duration_ms) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (to_text(now_utc()), request.method, request.url.path,
                 getattr(request.state, "company_code", None), response.status_code,
                 round((time.perf_counter() - start_time) * 1000)))
        return response

    @app.get("/health")
    def health():
        return {"status": "ok"}

    # ---------------- HR: consent requests ----------------
    @app.post("/v1/consents", status_code=201)
    def request_consent(body: ConsentRequestBody, caller=Depends(require_scope("consent:write"))):
        with open_database(database_path) as connection:
            outcome = create_request(connection, body.authentiq_id, caller["employer"], body.hiring_reference,
                                     body.candidate_phone, body.candidate_email, now_utc())
        return outcome_response(outcome, success_status=201)

    @app.get("/v1/consents")
    def list_consents(caller=Depends(require_scope("verify:read"))):
        with open_database(database_path) as connection:
            return employer_consents(connection, caller["employer"])    # only the caller's own

    @app.get("/v1/scans")
    def list_scans(caller=Depends(require_scope("verify:read"))):
        with open_database(database_path) as connection:
            return employer_scans(connection, caller["employer"])       # only the caller's own checks

    @app.get("/v1/consents/{consent_id}")
    def read_consent(consent_id: str, caller=Depends(require_scope("verify:read"))):
        with open_database(database_path) as connection:
            summary = consent_summary(connection, consent_id)
        if summary is None or summary["requesting_employer"] != caller["employer"]:
            raise HTTPException(404, "Consent not found")      # same answer for "not yours": nothing leaks
        return summary

    # ---------------- HR: verify a letter ----------------
    @app.post("/v1/verifications")
    def verify(consent_id: str = Form(max_length=40), candidate_pan: str = Form(pattern=PAN_PATTERN),
               letter: UploadFile = File(...), caller=Depends(require_scope("verify:read"))):
        wait_seconds = rate_limiter.seconds_until_allowed(caller["employer"])
        if wait_seconds:
            raise HTTPException(429, "Too many verifications. Slow down.", headers={"Retry-After": str(wait_seconds)})
        letter_bytes = letter.file.read(config.MAX_UPLOAD_BYTES + 1)   # never reads more than the limit
        if len(letter_bytes) > config.MAX_UPLOAD_BYTES:
            raise HTTPException(413, f"Letter larger than {config.MAX_UPLOAD_BYTES // (1024 * 1024)} MB")
        if not letter_bytes.startswith(b"%PDF-"):              # check the CONTENT, not the file name
            raise HTTPException(415, "The letter must be a PDF")
        # The PDF reader needs a file. It is closed before reading (Windows) and always deleted.
        file_handle, temporary_path = tempfile.mkstemp(suffix=".pdf")
        try:
            with os.fdopen(file_handle, "wb") as temporary_file:
                temporary_file.write(letter_bytes)
            with open_database(database_path) as connection:
                consent_row = load_consent(connection, consent_id)
                if consent_row is None or consent_row["requesting_employer"] != caller["employer"]:
                    raise HTTPException(404, "Consent not found")
                report = verify_letter(connection, consent_row["authentiq_id"], consent_id, caller["employer"],
                                       candidate_pan, Path(temporary_path), client_for, now_utc(),
                                       tamper_locator, report_writer)
        finally:
            os.remove(temporary_path)
        return asdict(report)

    # ---------------- Candidate: answer a consent request ----------------
    @app.get("/v1/candidate/consents/{consent_id}")
    def candidate_reads_request(consent_id: str):
        with open_database(database_path) as connection:
            request_details = candidate_view(connection, consent_id)
        if request_details is None:
            raise HTTPException(404, "Consent request not found")
        return request_details

    @app.post("/v1/candidate/consents/{consent_id}/otp")
    def candidate_requests_otp(consent_id: str):
        return candidate_action(send_otp, consent_id)

    @app.post("/v1/candidate/consents/{consent_id}/approve")
    def candidate_approves(consent_id: str, body: OtpBody):
        return candidate_action(approve_with_otp, consent_id, body.otp)

    @app.post("/v1/candidate/consents/{consent_id}/decline")
    def candidate_declines(consent_id: str):
        return candidate_action(decline, consent_id)

    def candidate_action(consent_function, consent_id: str, *answer):
        with open_database(database_path) as connection:
            outcome = consent_function(connection, consent_id, *answer, now_utc())
        return outcome_response(outcome, refusal_status=400)

    return app
