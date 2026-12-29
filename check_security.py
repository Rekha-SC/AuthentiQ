"""
check_security.py — proves Step 8 (login, tokens, gateway, BFF) stops real attacks.

Run after setup_accounts.py:
    python check_security.py

Part 1  Passwords and login: hashing, same answer for unknown emails, lockout, blocked employer
Part 2  Tokens: expired, forged, unsigned, wrong audience; refresh rotation and reuse detection
Part 3  API gateway: no token, wrong scope, another employer's consent, bad uploads, rate limit, block
Part 4  BFF: cookie flags, no token in the browser, CSRF header, auto-refresh, stolen cookie, idle timeout
Part 5  The real thing: every server in its own process, one HR check end to end over HTTP

Everything runs on a COPY of AuthentiQ's database in a temporary folder, so real data is never changed.
"""
import json
import shutil
import tempfile
import time
import uuid
from datetime import timedelta
from pathlib import Path

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

import config
from authentiq.accounts import authenticate, block_employer, load_account
from authentiq.bff import create_bff_app, hash_session_id
from authentiq.consent_tokens import issue_consent_token
from authentiq.employer_client import EmployerConnectorClient
from authentiq.gateway import create_gateway_app
from authentiq.tokens import (InvalidAccessTokenError, access_signing_key, hash_refresh_token, issue_access_token,
                              rotate_refresh_token, start_refresh_family, verify_access_token)
from employer_node.connector_api import create_app
from run_platform import platform_servers
from shared.checks import CheckReport
from shared.clock import now_utc, to_text
from shared.database import fetch_all, open_database
from shared.files import require_file
from shared.servers import start_servers, stop_servers
from simulate_consents import latest_otp_for

TEST_PHONE = "+919800000008"
TEST_EMAIL = "security.test@example.com"
VERIFIER_EMAIL = "hr@vlx.example.com"            # VLX hires; the candidate's letter is from ORB
END_TO_END_PORTS = (8010, 8011)                  # not 8000/8001, so a running platform is never touched
CSRF_HEADERS = {config.CSRF_HEADER: "XMLHttpRequest"}
report = CheckReport()


# ---------------------------------------------------------------------------
# Helpers shared by the gateway, BFF and end-to-end parts
# ---------------------------------------------------------------------------
def account_for(database_path: Path, email: str) -> dict:
    return dict(fetch_all(database_path, "SELECT * FROM employer_accounts WHERE email = ?", (email,))[0])


def bearer(access_token: str) -> dict:
    return {"Authorization": f"Bearer {access_token}"}


def signed_token(claims: dict, **changes) -> str:
    """A token with AuthentiQ's real key but altered claims, e.g. a missing scope or a past expiry."""
    return jwt.encode({**claims, **changes}, access_signing_key(), algorithm="RS256")


def approved_consent_via(client, prefix: str, headers: dict, candidate: dict) -> str:
    """HR asks for consent, the candidate requests an OTP, reads it from their phone and approves."""
    consent_id = client.post(f"{prefix}/consents", headers=headers, json={
        "authentiq_id": candidate["authentiq_id"], "hiring_reference": "SEC-" + uuid.uuid4().hex[:8],
        "candidate_phone": TEST_PHONE, "candidate_email": TEST_EMAIL}).json()["consent_id"]
    client.post(f"{prefix}/candidate/consents/{consent_id}/otp", headers=headers)
    client.post(f"{prefix}/candidate/consents/{consent_id}/approve", headers=headers,
                json={"otp": latest_otp_for(TEST_PHONE)})
    return consent_id


def verify_via(client, prefix: str, headers: dict, consent_id: str, candidate: dict, letter_bytes: bytes):
    return client.post(f"{prefix}/verifications", headers=headers,
                       data={"consent_id": consent_id, "candidate_pan": candidate["pan"]},
                       files={"letter": ("letter.pdf", letter_bytes, "application/pdf")})


# ---------------------------------------------------------------------------
# Part 1: passwords and login
# ---------------------------------------------------------------------------
def check_accounts(database_path: Path, demo_logins: dict):
    report.section("Part 1: passwords and login")
    verifier = account_for(database_path, VERIFIER_EMAIL)
    stored_hashes = [row["password_hash"] for row in fetch_all(database_path, "SELECT password_hash FROM employer_accounts")]
    report.check("passwords are stored only as salted scrypt hashes, never in plain text",
                 all(stored.startswith("scrypt$") for stored in stored_hashes)
                 and not any(login["password"] in " ".join(stored_hashes) for login in demo_logins.values()))
    report.check("every account has a different salt (same password would still give different hashes)",
                 len({stored.split("$")[1] for stored in stored_hashes}) == len(stored_hashes))

    now = now_utc()
    with open_database(database_path) as connection:
        good_password = demo_logins[VERIFIER_EMAIL]["password"]
        report.check("the right email and password log in", authenticate(connection, VERIFIER_EMAIL, good_password, now).ok)
        wrong_password = authenticate(connection, VERIFIER_EMAIL, "guess-123", now)
        unknown_email = authenticate(connection, "nobody@vlx.example.com", "guess-123", now)
        report.check("a wrong password and an unknown email get the SAME message (no account fishing)",
                     not wrong_password.ok and wrong_password.message == unknown_email.message)

        for _ in range(config.LOGIN_MAX_FAILURES - 1):          # one failure already happened above
            authenticate(connection, VERIFIER_EMAIL, "guess-123", now)
        report.check(f"after {config.LOGIN_MAX_FAILURES} wrong passwords even the RIGHT password is refused (locked)",
                     not authenticate(connection, VERIFIER_EMAIL, good_password, now).ok)
        unlocked = authenticate(connection, VERIFIER_EMAIL, good_password,
                                now + timedelta(minutes=config.LOGIN_LOCK_MINUTES, seconds=1))
        report.check(f"the lock lifts after {config.LOGIN_LOCK_MINUTES} minutes", unlocked.ok)
        failures = connection.execute("SELECT COUNT(*) FROM audit_log WHERE event_type = 'login_failed' "
                                      "AND subject = ?", (verifier["account_id"],)).fetchone()[0]
        report.check(f"every failed login is in the audit log ({failures})", failures == config.LOGIN_MAX_FAILURES)


# ---------------------------------------------------------------------------
# Part 2: access and refresh tokens
# ---------------------------------------------------------------------------
def is_refused(access_token) -> bool:
    try:
        verify_access_token(access_token)
        return False
    except InvalidAccessTokenError:
        return True


def check_tokens(database_path: Path):
    report.section("Part 2: access tokens and refresh tokens")
    now = now_utc()
    verifier = account_for(database_path, VERIFIER_EMAIL)
    with open_database(database_path) as connection:
        access_token = issue_access_token(connection, verifier, now)
        claims = verify_access_token(access_token)
        report.check(f"the access token says who and what: employer {claims['employer']}, "
                     f"trust level {claims['trust_level']}, scope '{claims['scope']}', "
                     f"{(claims['exp'] - claims['iat']) // 60} minutes",
                     claims["employer"] == "VLX" and claims["scope"] == "verify:read consent:write"
                     and claims["exp"] - claims["iat"] == config.ACCESS_TOKEN_MINUTES * 60)

        forger_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        consent_token = issue_consent_token("AQ-ORB-2025-AAAAAAAA", "ORB", "VLX", "CN-TEST", now)
        for description, attack_token in (
                ("expired token", issue_access_token(connection, verifier, now - timedelta(minutes=16))),
                ("token signed by someone else's key (forged)", jwt.encode(claims, forger_key, algorithm="RS256")),
                ("unsigned token (alg 'none' attack)", jwt.encode(claims, None, algorithm="none")),
                ("token with a changed employer but the old signature",
                 access_token.rsplit(".", 2)[0] + "." + jwt.utils.base64url_encode(json.dumps(
                     {**claims, "employer": "ORB"}).encode()).decode() + "." + access_token.rsplit(".", 1)[1]),
                ("a CONSENT token used as an access token (wrong audience)", consent_token),
                ("no token at all", None)):
            report.check(f"{description} -> refused", is_refused(attack_token))

        first_refresh = start_refresh_family(connection, verifier["account_id"], now)
        second_refresh, _ = rotate_refresh_token(connection, first_refresh, now)
        report.check("using a refresh token gives a NEW one (rotation)", second_refresh != first_refresh)
        report.check("the OLD refresh token is refused when presented again",
                     rotate_refresh_token(connection, first_refresh, now) is None)
        report.check("...and that reuse revokes the whole family: the newer token is dead too",
                     rotate_refresh_token(connection, second_refresh, now) is None)
        late_refresh = start_refresh_family(connection, verifier["account_id"], now)
        report.check(f"a refresh token is refused after its {config.REFRESH_TOKEN_HOURS}-hour life",
                     rotate_refresh_token(connection, late_refresh,
                                          now + timedelta(hours=config.REFRESH_TOKEN_HOURS, seconds=1)) is None)
        stored = connection.execute("SELECT token_hash FROM refresh_tokens").fetchall()
        report.check("only SHA-256 hashes of refresh tokens are stored",
                     all(len(row[0]) == 64 for row in stored) and first_refresh not in str([tuple(row) for row in stored]))


# ---------------------------------------------------------------------------
# Part 3: the API gateway
# ---------------------------------------------------------------------------
def check_gateway(database_path: Path, employer_clients: dict, candidate: dict, letter_bytes: bytes):
    report.section("Part 3: API gateway")
    gateway = TestClient(create_gateway_app(database_path, employer_clients.get))
    now = now_utc()
    with open_database(database_path) as connection:
        verifier_token = issue_access_token(connection, account_for(database_path, VERIFIER_EMAIL), now)
        other_token = issue_access_token(connection, account_for(database_path, "hr@ecv.example.com"), now)
    claims = verify_access_token(verifier_token)
    request_body = {"authentiq_id": candidate["authentiq_id"], "hiring_reference": "SEC-GW-1",
                    "candidate_phone": TEST_PHONE, "candidate_email": TEST_EMAIL}

    report.check("no token -> 401", gateway.post("/v1/consents", json=request_body).status_code == 401)
    no_write_scope = bearer(signed_token(claims, scope="verify:read"))
    report.check("a token without the 'consent:write' scope cannot request consent -> 403",
                 gateway.post("/v1/consents", json=request_body, headers=no_write_scope).status_code == 403)
    report.check("a badly formed AuthentiQ ID is stopped at the door -> 422",
                 gateway.post("/v1/consents", headers=bearer(verifier_token),
                              json={**request_body, "authentiq_id": "AQ-ORB-' OR 1=1 --"}).status_code == 422)
    created = gateway.post("/v1/consents", headers=bearer(verifier_token),
                           json={**request_body, "requesting_employer": "ORB"})    # tries to act as ORB
    consent_id = created.json()["consent_id"]
    stored_employer = fetch_all(database_path, "SELECT requesting_employer FROM consents WHERE consent_id = ?",
                                (consent_id,))[0][0]
    report.check("the employer is taken from the signed token, never from the request body",
                 created.status_code == 201 and stored_employer == "VLX")
    report.check("another employer reading VLX's consent -> 404 (it cannot even tell the consent exists)",
                 gateway.get(f"/v1/consents/{consent_id}", headers=bearer(other_token)).status_code == 404)

    consent_id = approved_consent_via(gateway, "/v1", bearer(verifier_token), candidate)
    report.check("another employer cannot spend VLX's approved consent -> 404",
                 verify_via(gateway, "/v1", bearer(other_token), consent_id, candidate, letter_bytes).status_code == 404)
    genuine = verify_via(gateway, "/v1", bearer(verifier_token), consent_id, candidate, letter_bytes).json()
    report.check(f"control: through the gateway the genuine letter -> {genuine['verdict']}", genuine["verdict"] == "verified")
    report.check("a file that is not a PDF (checked by its content, not its name) -> 415",
                 verify_via(gateway, "/v1", bearer(verifier_token), consent_id, candidate,
                            b"MZ fake executable").status_code == 415)
    report.check(f"a letter larger than {config.MAX_UPLOAD_BYTES // (1024 * 1024)} MB -> 413",
                 verify_via(gateway, "/v1", bearer(verifier_token), consent_id, candidate,
                            b"%PDF-" + b"0" * config.MAX_UPLOAD_BYTES).status_code == 413)

    limited_gateway = TestClient(create_gateway_app(database_path, employer_clients.get, verifications_per_minute=2))
    answers = [verify_via(limited_gateway, "/v1", bearer(verifier_token), consent_id, candidate, b"x")
               for _ in range(3)]
    report.check("the 3rd verification in a minute (limit 2 here) -> 429 with Retry-After",
                 [answer.status_code for answer in answers] == [415, 415, 429] and "Retry-After" in answers[2].headers)

    with open_database(database_path) as connection:
        block_employer(connection, "ECV", "security-admin")
    report.check("blocking an employer works AT ONCE: its unexpired token -> 403",
                 gateway.get(f"/v1/consents/{consent_id}", headers=bearer(other_token)).status_code == 403)
    logged = fetch_all(database_path, "SELECT * FROM gateway_log")
    report.check(f"every gateway call is logged with employer and status ({len(logged)} calls)",
                 len(logged) >= 12 and {row["status_code"] for row in logged} >= {200, 201, 401, 403, 404, 413, 415, 429}
                 and "VLX" in {row["company_code"] for row in logged})


# ---------------------------------------------------------------------------
# Part 4: the BFF (what the browser talks to)
# ---------------------------------------------------------------------------
def check_bff(database_path: Path, employer_clients: dict, candidate: dict, letter_bytes: bytes, demo_logins: dict):
    report.section("Part 4: BFF and the session cookie")
    gateway = TestClient(create_gateway_app(database_path, employer_clients.get), base_url="https://gateway")
    browser = TestClient(create_bff_app(database_path, gateway), base_url="https://testserver")
    credentials = {"email": VERIFIER_EMAIL, "password": demo_logins[VERIFIER_EMAIL]["password"]}

    report.check(f"a request without the {config.CSRF_HEADER} header is refused -> 403 (CSRF guard)",
                 browser.post("/bff/login", json=credentials).status_code == 403)
    report.check("a wrong password -> 401 with the generic message",
                 browser.post("/bff/login", json={**credentials, "password": "nope"}, headers=CSRF_HEADERS)
                 .json()["detail"] == "Invalid email or password")
    login = browser.post("/bff/login", json=credentials, headers=CSRF_HEADERS)
    cookie_header = login.headers.get("set-cookie", "").lower()
    report.check("login sets the session cookie as HttpOnly, Secure and SameSite=Strict",
                 login.status_code == 200 and all(flag in cookie_header for flag in ("httponly", "secure", "samesite=strict")))
    report.check("the browser never receives a token (no JWT and no refresh token in the answer)",
                 "eyJ" not in login.text and "token" not in login.text.lower())
    session_id = browser.cookies.get(config.SESSION_COOKIE_NAME)
    stored_sessions = [tuple(row) for row in fetch_all(database_path, "SELECT * FROM bff_sessions")]
    report.check("the server stores only the cookie's SHA-256, not the cookie itself",
                 session_id not in str(stored_sessions) and hash_session_id(session_id) in str(stored_sessions))
    report.check("logged in: /bff/me shows the company", browser.get("/bff/me").json()["company_code"] == "VLX")

    with open_database(database_path) as connection:            # pretend 15 minutes have passed
        session = connection.execute("SELECT * FROM bff_sessions WHERE session_hash = ?",
                                     (hash_session_id(session_id),)).fetchone()
        expired_token = issue_access_token(connection, load_account(connection, session["account_id"]),
                                           now_utc() - timedelta(minutes=config.ACCESS_TOKEN_MINUTES))
        connection.execute("UPDATE bff_sessions SET access_token = ? WHERE session_hash = ?",
                           (expired_token, session["session_hash"]))
    consent_id = approved_consent_via(browser, "/bff", CSRF_HEADERS, candidate)
    refreshed = fetch_all(database_path, "SELECT * FROM bff_sessions WHERE session_hash = ?",
                          (hash_session_id(session_id),))[0]
    report.check("an expired access token is refreshed silently: HR never sees a logout",
                 consent_id.startswith("CN-") and refreshed["access_token"] != expired_token
                 and refreshed["refresh_token"] != session["refresh_token"])
    verdict = verify_via(browser, "/bff", CSRF_HEADERS, consent_id, candidate, letter_bytes).json()["verdict"]
    report.check(f"browser -> BFF -> gateway -> employer: the genuine letter -> {verdict}", verdict == "verified")

    stolen_cookie = {config.SESSION_COOKIE_NAME: session_id}
    browser.post("/bff/logout", headers=CSRF_HEADERS)
    attacker = TestClient(browser.app, base_url="https://testserver", cookies=stolen_cookie)
    report.check("after logout a stolen copy of the cookie is useless -> 401", attacker.get("/bff/me").status_code == 401)
    session_family = fetch_all(database_path, "SELECT revoked_at FROM refresh_tokens WHERE family_id = "
                               "(SELECT family_id FROM refresh_tokens WHERE token_hash = ?)",
                               (hash_refresh_token(session["refresh_token"]),))
    report.check(f"logout also revokes every refresh token of that login ({len(session_family)} in the family)",
                 len(session_family) >= 2 and all(row["revoked_at"] for row in session_family))

    browser.post("/bff/login", json=credentials, headers=CSRF_HEADERS)
    with open_database(database_path) as connection:
        connection.execute("UPDATE bff_sessions SET last_seen_at = ?",
                           (to_text(now_utc() - timedelta(minutes=config.SESSION_IDLE_MINUTES + 1)),))
    report.check(f"a session idle for over {config.SESSION_IDLE_MINUTES} minutes is ended -> 401",
                 browser.get("/bff/me").status_code == 401)
    report.check("a blocked employer cannot log in through the BFF",
                 browser.post("/bff/login", headers=CSRF_HEADERS, json={
                     "email": "hr@ecv.example.com", "password": demo_logins["hr@ecv.example.com"]["password"]}
                              ).status_code == 401)


# ---------------------------------------------------------------------------
# Part 5: real web servers, real HTTP
# ---------------------------------------------------------------------------
def check_end_to_end(database_path: Path, candidate: dict, letter_bytes: bytes, demo_logins: dict):
    report.section("Part 5: end to end over real HTTP (employer APIs, gateway, BFF in separate processes)")
    gateway_port, bff_port = END_TO_END_PORTS
    started_processes = start_servers(platform_servers(database_path, gateway_port, bff_port))
    try:
        with httpx.Client(base_url=f"http://{config.CONNECTOR_HOST}:{bff_port}", timeout=30) as browser:
            login = browser.post("/bff/login", headers=CSRF_HEADERS, json={
                "email": VERIFIER_EMAIL, "password": demo_logins[VERIFIER_EMAIL]["password"]})
            # httpx (like a browser on a real site) sends a Secure cookie only over HTTPS. Browsers make an
            # exception for localhost; here we pass the cookie by hand, as the Step 9 portal's server will.
            session_headers = {**CSRF_HEADERS, "Cookie": f"{config.SESSION_COOKIE_NAME}="
                                                          f"{login.cookies[config.SESSION_COOKIE_NAME]}"}
            start_time = time.perf_counter()
            consent_id = approved_consent_via(browser, "/bff", session_headers, candidate)
            verification = verify_via(browser, "/bff", session_headers, consent_id, candidate, letter_bytes).json()
            total_ms = round((time.perf_counter() - start_time) * 1000)
            report.check(f"login, consent, OTP approval and verification over HTTP -> {verification['verdict']} "
                         f"(whole journey {total_ms} ms, check itself {verification['duration_ms']} ms)",
                         login.status_code == 200 and verification["verdict"] == "verified")
            direct = httpx.get(f"http://{config.CONNECTOR_HOST}:{gateway_port}/v1/consents/{consent_id}")
            report.check("calling the gateway directly without a token -> 401", direct.status_code == 401)
    finally:
        stop_servers(started_processes)


def main():
    require_file(config.HR_ACCOUNTS_FILE, "python setup_accounts.py")
    demo_logins = json.loads(config.HR_ACCOUNTS_FILE.read_text())
    candidate = dict(fetch_all(config.CANDIDATE_DB, "SELECT * FROM candidates WHERE company_code = 'ORB' LIMIT 1")[0])
    letter_bytes = (config.GENUINE_DOCUMENTS_DIR / "ORB" / f"{candidate['authentiq_id']}-EXP.pdf").read_bytes()
    employer_clients = {company_code: EmployerConnectorClient(company_code, http_client=TestClient(create_app(company_code)))
                        for company_code in config.CONNECTOR_PORTS}

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary_folder:
        database_copy = Path(temporary_folder) / "authentiq_copy.db"
        shutil.copy(config.AUTHENTIQ_DB, database_copy)
        check_accounts(database_copy, demo_logins)
        check_tokens(database_copy)
        check_gateway(database_copy, employer_clients, candidate, letter_bytes)
        check_bff(database_copy, employer_clients, candidate, letter_bytes, demo_logins)
        fresh_copy = Path(temporary_folder) / "authentiq_end_to_end.db"     # ECV is not blocked here
        shutil.copy(config.AUTHENTIQ_DB, fresh_copy)
        check_end_to_end(fresh_copy, candidate, letter_bytes, demo_logins)
    report.finish()


if __name__ == "__main__":        # required on Windows: Part 5 starts servers as separate processes
    main()
