"""
bff_client.py — how the portal talks to the BFF. The portal's ONLY way into AuthentiQ.

Streamlit runs on a SERVER: the user's browser shows the screens, but this Python code
runs on the Streamlit server. So the session cookie is kept HERE, in server memory, one
BffClient per browser tab (st.session_state). The browser never holds a token.

Every call:
    - sends the session cookie and the X-Requested-With header (the BFF's CSRF guard)
    - turns any error answer into PortalError with a message fit to show the user
    - forgets the session on 401, so the portal shows the login screen again
Keeping this out of the screen code means it can be tested without a browser (check_portal.py).
"""
import httpx

import config


class PortalError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def error_message(response: httpx.Response) -> str:
    """FastAPI answers {"detail": "..."} (or a list of field problems); the consent endpoints {"message": "..."}."""
    try:
        body = response.json()
    except ValueError:
        return f"Unexpected answer from AuthentiQ ({response.status_code})"
    detail = body.get("detail") or body.get("message") or "Request refused"
    if isinstance(detail, list):                     # 422: list of invalid fields
        return "Please check: " + ", ".join(str(problem["loc"][-1]).replace("_", " ") for problem in detail)
    return detail


class BffClient:
    def __init__(self, base_url: str = f"http://{config.CONNECTOR_HOST}:{config.BFF_PORT}",
                 http_client: httpx.Client | None = None):
        self.http_client = http_client or httpx.Client(base_url=base_url, timeout=30)
        self.session_cookie: str | None = None
        self.user: dict | None = None                # {email, company_code, company_name} once logged in

    @property
    def is_logged_in(self) -> bool:
        return self.session_cookie is not None

    def _call(self, method: str, path: str, **request_options):
        headers = {config.CSRF_HEADER: "XMLHttpRequest"}
        if self.session_cookie:
            # Passed by hand: httpx (rightly) sends a Secure cookie only over HTTPS, and the demo is local HTTP.
            headers["Cookie"] = f"{config.SESSION_COOKIE_NAME}={self.session_cookie}"
        try:
            response = self.http_client.request(method, path, headers=headers, **request_options)
        except httpx.HTTPError:
            raise PortalError(503, "AuthentiQ is not reachable. Is run_platform.py running?")
        if response.status_code == 401:
            self.session_cookie, self.user = None, None
        if response.status_code >= 400:
            raise PortalError(response.status_code, error_message(response))
        return response

    # ---------------- HR ----------------
    def login(self, email: str, password: str) -> dict:
        response = self._call("POST", "/bff/login", json={"email": email, "password": password})
        self.session_cookie = response.cookies.get(config.SESSION_COOKIE_NAME)
        self.user = response.json()
        return self.user

    def logout(self) -> None:
        try:
            self._call("POST", "/bff/logout")
        finally:                                     # forget the session even if the server already ended it
            self.session_cookie, self.user = None, None

    def list_consents(self) -> list[dict]:
        return self._call("GET", "/bff/consents").json()

    def consent_status(self, consent_id: str) -> dict:
        """One of this employer's consents: status and the times it was requested, decided and used."""
        return self._call("GET", f"/bff/consents/{consent_id}").json()

    def list_scans(self) -> list[dict]:
        return self._call("GET", "/bff/scans").json()

    def request_consent(self, authentiq_id: str, hiring_reference: str, candidate_phone: str,
                        candidate_email: str) -> dict:
        return self._call("POST", "/bff/consents", json={
            "authentiq_id": authentiq_id.strip().upper(), "hiring_reference": hiring_reference.strip(),
            "candidate_phone": candidate_phone.strip(), "candidate_email": candidate_email.strip().lower()}).json()

    def verify(self, consent_id: str, candidate_pan: str, letter_name: str, letter_bytes: bytes) -> dict:
        return self._call("POST", "/bff/verifications",
                          data={"consent_id": consent_id, "candidate_pan": candidate_pan.strip().upper()},
                          files={"letter": (letter_name, letter_bytes, "application/pdf")}).json()

    # ---------------- Candidate (no login: the OTP proves who they are) ----------------
    def consent_request(self, consent_id: str) -> dict:
        return self._call("GET", f"/bff/candidate/consents/{consent_id.strip()}").json()

    def send_otp(self, consent_id: str) -> dict:
        return self._call("POST", f"/bff/candidate/consents/{consent_id}/otp").json()

    def approve(self, consent_id: str, otp: str) -> dict:
        return self._call("POST", f"/bff/candidate/consents/{consent_id}/approve", json={"otp": otp.strip()}).json()

    def decline(self, consent_id: str) -> dict:
        return self._call("POST", f"/bff/candidate/consents/{consent_id}/decline").json()
