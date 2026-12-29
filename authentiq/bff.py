"""
bff.py — the BACKEND FOR FRONTEND: the only server the HR user's browser talks to.

Why a BFF?
    A token kept in browser JavaScript (localStorage) can be stolen by any injected script (XSS).
    So the browser gets ONLY a random session cookie that JavaScript cannot read:
        HttpOnly        scripts cannot read it
        Secure          sent only over HTTPS (browsers also allow localhost for development)
        SameSite=Strict not sent when another website triggers the request (stops CSRF)
    The access and refresh tokens stay here on the server, next to the SHA-256 of the cookie
    (so even a copy of this database holds no usable session IDs).

What the BFF does on each request:
    1. find the session from the cookie; end it after 30 idle minutes
    2. if the access token is about to expire, swap the refresh token for new ones (rotation)
    3. call the API gateway with "Authorization: Bearer <access token>"
    4. pass the gateway's answer back to the browser, never the tokens
Every state-changing request must also carry the X-Requested-With header: a plain HTML form
on another website cannot add custom headers, which is a second guard against CSRF.
"""
import hashlib
import secrets
from datetime import timedelta
from pathlib import Path

import httpx
import jwt
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, Field

import config
from authentiq.accounts import authenticate, load_account
from authentiq.consent import employer_name
from authentiq.tokens import (family_of, issue_access_token, revoke_family, rotate_refresh_token,
                              start_refresh_family)
from shared.clock import from_text, now_utc, to_text
from shared.database import open_database

REFRESH_WHEN_SECONDS_LEFT = 60          # refresh a little early, so a token never expires mid-request
CANDIDATE_ACTIONS = ("otp", "approve", "decline")


class LoginBody(BaseModel):
    email: str = Field(max_length=120)
    password: str = Field(max_length=200)


def hash_session_id(session_id: str) -> str:
    return hashlib.sha256(session_id.encode()).hexdigest()


def seconds_left(access_token: str) -> float:
    """Read the token's own expiry. The signature is not checked HERE: this token came from our own database,
    and the gateway checks the signature on every call anyway."""
    expires_at = jwt.decode(access_token, options={"verify_signature": False})["exp"]
    return expires_at - now_utc().timestamp()


def create_bff_app(database_path: Path = config.AUTHENTIQ_DB, gateway_client: httpx.Client | None = None) -> FastAPI:
    app = FastAPI(title="AuthentiQ BFF", version="1.0")
    gateway_client = gateway_client or httpx.Client(
        base_url=f"http://{config.CONNECTOR_HOST}:{config.GATEWAY_PORT}", timeout=30)

    def require_csrf_header(request: Request):
        if request.headers.get(config.CSRF_HEADER) != "XMLHttpRequest":
            raise HTTPException(403, f"Missing {config.CSRF_HEADER} header")

    def current_session(request: Request) -> dict:
        """The logged-in session, with a fresh access token. 401 means: log in again."""
        session_id = request.cookies.get(config.SESSION_COOKIE_NAME)
        if not session_id:
            raise HTTPException(401, "Not logged in")
        now = now_utc()
        with open_database(database_path) as connection:
            session_row = connection.execute("SELECT * FROM bff_sessions WHERE session_hash = ?",
                                             (hash_session_id(session_id),)).fetchone()
            session = dict(session_row) if session_row else None
            problem = keep_session_fresh(connection, session, now) if session \
                else "Session ended. Please log in again."
        # Raised AFTER the "with" block, so ending a session is SAVED, not rolled back.
        if problem:
            raise HTTPException(401, problem)
        return session

    def keep_session_fresh(connection, session: dict, now) -> str | None:
        """Ends an idle session, or refreshes a nearly expired access token (updating `session` in place).
        Returns a problem message, or None when the session is good to use."""
        if now - from_text(session["last_seen_at"]) > timedelta(minutes=config.SESSION_IDLE_MINUTES):
            end_session(connection, session, "idle timeout")
            return "Session timed out. Please log in again."
        if seconds_left(session["access_token"]) < REFRESH_WHEN_SECONDS_LEFT:
            rotated = rotate_refresh_token(connection, session["refresh_token"], now)
            if rotated is None:
                end_session(connection, session, "refresh refused")
                return "Session ended. Please log in again."
            session["refresh_token"], account = rotated
            session["access_token"] = issue_access_token(connection, account, now)
        connection.execute("UPDATE bff_sessions SET access_token = ?, refresh_token = ?, last_seen_at = ? "
                           "WHERE session_hash = ?",
                           (session["access_token"], session["refresh_token"], to_text(now), session["session_hash"]))
        return None

    def end_session(connection, session: dict, reason: str) -> None:
        family_id = family_of(connection, session["refresh_token"])
        if family_id:
            revoke_family(connection, family_id, now_utc(), reason)
        connection.execute("DELETE FROM bff_sessions WHERE session_hash = ?", (session["session_hash"],))

    def call_gateway(method: str, path: str, session: dict | None = None, **request_options) -> Response:
        """Forward to the gateway with the access token; hand back the answer, never the token."""
        headers = {"Authorization": f"Bearer {session['access_token']}"} if session else None
        try:
            gateway_response = gateway_client.request(method, path, headers=headers, **request_options)
        except httpx.HTTPError:
            raise HTTPException(503, "AuthentiQ is unavailable. Please try again.")
        passed_headers = {name: gateway_response.headers[name] for name in ("Retry-After",) if name in gateway_response.headers}
        return Response(gateway_response.content, status_code=gateway_response.status_code,
                        media_type="application/json", headers=passed_headers)

    @app.get("/health")
    def health():
        return {"status": "ok"}

    # ---------------- login / logout ----------------
    @app.post("/bff/login", dependencies=[Depends(require_csrf_header)])
    def login(body: LoginBody, response: Response):
        now = now_utc()
        with open_database(database_path) as connection:
            result = authenticate(connection, body.email, body.password, now)
            if result.ok:
                account = result.account
                session_id = secrets.token_urlsafe(32)
                connection.execute(
                    "INSERT INTO bff_sessions (session_hash, account_id, access_token, refresh_token, created_at, "
                    "last_seen_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (hash_session_id(session_id), account["account_id"], issue_access_token(connection, account, now),
                     start_refresh_family(connection, account["account_id"], now), to_text(now), to_text(now)))
        if not result.ok:                     # raised after the "with": the failed-login count is SAVED
            raise HTTPException(401, result.message)
        response.set_cookie(config.SESSION_COOKIE_NAME, session_id, max_age=config.REFRESH_TOKEN_HOURS * 3600,
                            httponly=True, secure=True, samesite="strict", path="/")
        return {"email": account["email"], "company_code": account["company_code"],
                "company_name": employer_name(account["company_code"])}

    @app.post("/bff/logout", dependencies=[Depends(require_csrf_header)])
    def logout(response: Response, session=Depends(current_session)):
        with open_database(database_path) as connection:
            end_session(connection, session, "logout")
        response.delete_cookie(config.SESSION_COOKIE_NAME, path="/", secure=True, httponly=True, samesite="strict")
        return {"message": "Logged out"}

    @app.get("/bff/me")
    def who_am_i(session=Depends(current_session)):
        with open_database(database_path) as connection:
            account = load_account(connection, session["account_id"])
        return {"email": account["email"], "company_code": account["company_code"],
                "company_name": employer_name(account["company_code"])}

    # ---------------- HR actions, forwarded to the gateway ----------------
    @app.post("/bff/consents", dependencies=[Depends(require_csrf_header)])
    def request_consent(body: dict, session=Depends(current_session)):
        return call_gateway("POST", "/v1/consents", session, json=body)       # the gateway validates the fields

    @app.get("/bff/consents")
    def list_consents(session=Depends(current_session)):
        return call_gateway("GET", "/v1/consents", session)

    @app.get("/bff/scans")
    def list_scans(session=Depends(current_session)):
        return call_gateway("GET", "/v1/scans", session)

    @app.get("/bff/consents/{consent_id}")
    def read_consent(consent_id: str, session=Depends(current_session)):
        return call_gateway("GET", f"/v1/consents/{consent_id}", session)

    @app.post("/bff/verifications", dependencies=[Depends(require_csrf_header)])
    def verify(consent_id: str = Form(...), candidate_pan: str = Form(...), letter: UploadFile = File(...),
               session=Depends(current_session)):
        return call_gateway("POST", "/v1/verifications", session,
                            data={"consent_id": consent_id, "candidate_pan": candidate_pan},
                            files={"letter": (letter.filename or "letter.pdf",
                                              letter.file.read(config.MAX_UPLOAD_BYTES + 1), "application/pdf")})

    # ---------------- Candidate consent page (no HR login; the OTP proves the candidate) ----------------
    @app.get("/bff/candidate/consents/{consent_id}")
    def candidate_reads_request(consent_id: str):
        return call_gateway("GET", f"/v1/candidate/consents/{consent_id}")

    @app.post("/bff/candidate/consents/{consent_id}/{action}", dependencies=[Depends(require_csrf_header)])
    def candidate_action(consent_id: str, action: str, body: dict | None = None):
        if action not in CANDIDATE_ACTIONS:
            raise HTTPException(404, "Unknown action")
        return call_gateway("POST", f"/v1/candidate/consents/{consent_id}/{action}", json=body)

    return app
