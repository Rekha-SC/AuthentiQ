"""
connector_service.py — the ONLY questions an employer will answer about a former employee.

AuthentiQ never gets a copy of the HR database. Instead each employer runs a
small connector that answers three narrow questions about one AuthentiQ ID:

    get_sealed_record   -> the stored field HASHES and both SIGNATURES (no names, no salary)
    compare_fields      -> "for each field you send a hash of, does it match?"  match / mismatch
    check_identity      -> "is this the PAN hash of the person the ID was issued to?"  yes / no

The answers are hashes and yes/no only, so even AuthentiQ never sees a raw value.

Every question needs TWO things (Step 6):
    the API key        -> proves the caller is AuthentiQ               (else 401)
    a consent token    -> proves the candidate approved THIS check,     (else 403)
                          signed by AuthentiQ, for this employer and this ID

This file is plain Python with no web code. The FastAPI connector (REST) and the
MCP server both call this same class, so the rules live in one place.
Every call, allowed or refused, is written to the employer's own access log.
"""
import hashlib
import hmac
import json
import re

from employer_node.consent_check import ConsentTokenError, verify_consent_token
from employer_node.hr_database import employer_database_path
from employer_node.keys import key_folder
from shared.canonical import SIGNED_FIELDS
from shared.database import open_database
from shared.clock import utc_now

API_KEY_HASH_FILE = "connector_api_key.sha256"
AUTHENTIQ_ID_PATTERN = re.compile(r"^AQ-[A-Z]{3}-20\d{2}-[A-Z0-9]{8}$")
SHA256_HEX_PATTERN = re.compile(r"^[0-9a-f]{64}$")

ACCESS_LOG_SCHEMA = """
CREATE TABLE IF NOT EXISTS connector_access_log (
    event_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    event_time    TEXT NOT NULL,
    operation     TEXT NOT NULL,      -- get_sealed_record / compare_fields / check_identity
    authentiq_id  TEXT,
    outcome       TEXT NOT NULL       -- 'answered', 'not_found', 'refused_bad_key', 'refused_no_consent', 'invalid_request'
);
"""


class InvalidRequestError(ValueError):
    """The question was malformed (bad ID, unknown field, not a SHA-256 hash)."""


def hash_api_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode()).hexdigest()


def validate_authentiq_id(authentiq_id: str) -> None:
    if not AUTHENTIQ_ID_PATTERN.match(authentiq_id or ""):
        raise InvalidRequestError("authentiq_id has an invalid format")


def validate_field_hashes(field_hashes: dict) -> None:
    if not field_hashes:
        raise InvalidRequestError("send at least one field hash")
    unknown_fields = set(field_hashes) - set(SIGNED_FIELDS)
    if unknown_fields:
        raise InvalidRequestError(f"unknown fields: {sorted(unknown_fields)}")
    if not all(isinstance(value, str) and SHA256_HEX_PATTERN.match(value) for value in field_hashes.values()):
        raise InvalidRequestError("every field hash must be a 64-character lowercase SHA-256 hex string")


class ConnectorService:
    def __init__(self, company_code: str, database_path=None):
        """database_path lets the checks point a connector at a modified COPY of the HR database."""
        self.company_code = company_code
        self.database_path = database_path or employer_database_path(company_code)
        api_key_hash_path = key_folder(company_code) / API_KEY_HASH_FILE
        if not api_key_hash_path.exists():
            raise FileNotFoundError(f"No connector API key for {company_code}. Run first: python setup_connectors.py")
        # The employer stores only a HASH of the API key, like a password. A leaked file reveals no key.
        self.api_key_hash = api_key_hash_path.read_text().strip()
        with open_database(self.database_path) as connection:
            connection.executescript(ACCESS_LOG_SCHEMA)

    # ------------------------------------------------------------------ helpers
    def is_authorised(self, presented_api_key: str | None) -> bool:
        """compare_digest takes the same time whether the first or the last character is wrong,
        so an attacker cannot guess the key one character at a time by measuring response times."""
        return bool(presented_api_key) and hmac.compare_digest(hash_api_key(presented_api_key), self.api_key_hash)

    def log_access(self, operation: str, authentiq_id: str | None, outcome: str) -> None:
        with open_database(self.database_path) as connection:
            connection.execute(
                "INSERT INTO connector_access_log (event_time, operation, authentiq_id, outcome) VALUES (?, ?, ?, ?)",
                (utc_now(), operation, authentiq_id, outcome))

    def _load_sealed_row(self, authentiq_id: str):
        with open_database(self.database_path) as connection:
            return connection.execute(
                "SELECT issued_records.*, employees.pan_hash FROM issued_records "
                "JOIN employees USING (authentiq_id) WHERE authentiq_id = ?", (authentiq_id,)).fetchone()

    def _answer(self, operation: str, authentiq_id: str, consent_token: str | None, build_answer,
                validate_request=lambda: None):
        """Shared flow for all three questions: validate, check consent, look up, answer, and log the outcome."""
        try:
            validate_authentiq_id(authentiq_id)
            validate_request()
        except InvalidRequestError:
            self.log_access(operation, authentiq_id, "invalid_request")
            raise
        try:
            verify_consent_token(consent_token, self.company_code, authentiq_id)
        except ConsentTokenError:
            self.log_access(operation, authentiq_id, "refused_no_consent")
            raise
        sealed_row = self._load_sealed_row(authentiq_id)
        self.log_access(operation, authentiq_id, "answered" if sealed_row else "not_found")
        return build_answer(sealed_row) if sealed_row else None

    # ------------------------------------------------------------ the three questions
    def get_sealed_record(self, authentiq_id: str, consent_token: str | None) -> dict | None:
        """Hashes + signatures only. AuthentiQ checks the signatures with the public key it holds."""
        return self._answer("get_sealed_record", authentiq_id, consent_token, lambda sealed_row: {
            "authentiq_id": sealed_row["authentiq_id"],
            "issuer_code": sealed_row["issuer_code"],
            "key_id": sealed_row["key_id"],
            "issued_at": sealed_row["issued_at"],
            "field_hashes": json.loads(sealed_row["field_hashes"]),
            "record_hash": sealed_row["record_hash"],
            "classical_signature": sealed_row["classical_signature"],
            "post_quantum_signature": sealed_row["post_quantum_signature"],
        })

    def compare_fields(self, authentiq_id: str, field_hashes: dict[str, str], consent_token: str | None) -> dict | None:
        def build_answer(sealed_row):
            stored_hashes = json.loads(sealed_row["field_hashes"])
            field_results = {field_name: "match" if hmac.compare_digest(sent_hash, stored_hashes[field_name])
                             else "mismatch" for field_name, sent_hash in field_hashes.items()}
            return {"authentiq_id": authentiq_id, "field_results": field_results,
                    "all_match": all(result == "match" for result in field_results.values())}
        return self._answer("compare_fields", authentiq_id, consent_token, build_answer,
                            validate_request=lambda: validate_field_hashes(field_hashes))

    def check_identity(self, authentiq_id: str, pan_hash: str, consent_token: str | None) -> dict | None:
        def validate_pan_hash():
            if not isinstance(pan_hash, str) or not SHA256_HEX_PATTERN.match(pan_hash):
                raise InvalidRequestError("pan_hash must be a 64-character lowercase SHA-256 hex string")
        return self._answer("check_identity", authentiq_id, consent_token, lambda sealed_row: {
            "authentiq_id": authentiq_id,
            "identity_match": hmac.compare_digest(pan_hash, sealed_row["pan_hash"]),
        }, validate_request=validate_pan_hash)
