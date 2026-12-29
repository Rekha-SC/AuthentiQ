"""
employer_client.py — how AuthentiQ calls an employer's connector API.

AuthentiQ looks up the connector's address and API key, then asks one of the
three questions over HTTP. It gets back hashes and yes/no answers only.

The client works with any httpx.Client. Normally it opens a real HTTP connection
to the employer's address; the checks can pass FastAPI's TestClient instead,
which runs the same app in memory without opening a network port.
"""
import logging

import httpx

import config
from authentiq.connector_registry import load_connector_api_keys
from shared.database import fetch_value

REQUEST_TIMEOUT_SECONDS = 10      # never wait forever for a slow or dead employer server
logging.getLogger("httpx").setLevel(logging.WARNING)   # no log line for every successful request


class EmployerUnavailableError(Exception):
    """The employer's connector could not be reached or answered with an error."""


class EmployerConnectorClient:
    def __init__(self, company_code: str, http_client: httpx.Client | None = None):
        api_key = load_connector_api_keys().get(company_code)
        base_url = fetch_value(config.AUTHENTIQ_DB,
                               "SELECT base_url FROM employer_connectors WHERE company_code = ?", (company_code,))
        if not api_key or not base_url:
            raise LookupError(f"No connector registered for {company_code}. Run: python setup_connectors.py")
        self.company_code = company_code
        self.http_client = http_client or httpx.Client(base_url=base_url, timeout=REQUEST_TIMEOUT_SECONDS)
        self.headers = {"X-API-Key": api_key}

    def _request(self, method: str, path: str, consent_token: str, json_body: dict | None = None) -> dict | None:
        """None = no such sealed record (404). Any other failure raises EmployerUnavailableError."""
        try:
            response = self.http_client.request(method, path, json=json_body,
                                                headers={**self.headers, "X-Consent-Token": consent_token})
        except httpx.HTTPError as connection_problem:
            raise EmployerUnavailableError(f"{self.company_code} connector unreachable: {connection_problem}")
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise EmployerUnavailableError(f"{self.company_code} connector answered {response.status_code}: "
                                           f"{response.text[:200]}")
        return response.json()

    def get_sealed_record(self, authentiq_id: str, consent_token: str) -> dict | None:
        return self._request("GET", f"/v1/sealed-records/{authentiq_id}", consent_token)

    def compare_fields(self, authentiq_id: str, field_hashes: dict[str, str], consent_token: str) -> dict | None:
        return self._request("POST", f"/v1/sealed-records/{authentiq_id}/compare", consent_token,
                             {"field_hashes": field_hashes})

    def check_identity(self, authentiq_id: str, pan_hash: str, consent_token: str) -> dict | None:
        return self._request("POST", f"/v1/sealed-records/{authentiq_id}/identity", consent_token,
                             {"pan_hash": pan_hash})
