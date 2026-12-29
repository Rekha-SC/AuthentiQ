"""
canonical.py — turns an employment record into exact bytes to hash and sign.

Why "canonical"?
    A hash changes completely if even one character changes. "Lakshmi Naidu"
    and "lakshmi  naidu " mean the same person but would give different hashes.
    So before hashing, every value is NORMALISED into one standard form.
    The employer (when signing) and AuthentiQ (when verifying) both use this
    same file, so they always produce identical bytes for identical facts.

Three things are produced:
    field hash   -> one SHA-256 per field. Lets AuthentiQ say exactly WHICH field
                    was changed ("CTC changed"), not just "something is wrong".
    payload      -> all field hashes + who issued it + when, as sorted JSON bytes.
                    This is what gets SIGNED.
    record hash  -> one SHA-256 of the payload: a short fingerprint of the whole record.
"""
import hashlib
import json
import re
from datetime import date

HASH_SCHEME_VERSION = "authentiq-v1"   # changes if we ever change the rules below

# The fields that are hashed and signed, in a fixed order.
SIGNED_FIELDS = (
    "authentiq_id", "employee_id", "name", "designation", "department",
    "joining_date", "relieving_date", "ctc_lpa", "exit_status",
)
DATE_FIELDS = {"joining_date", "relieving_date"}
DECIMAL_FIELDS = {"ctc_lpa"}


def normalise_value(field_name: str, value) -> str:
    """One standard text form per value, so equal facts always hash the same."""
    if value is None:
        return ""
    if field_name in DATE_FIELDS:
        return date.fromisoformat(str(value).strip()).isoformat()        # always YYYY-MM-DD
    if field_name in DECIMAL_FIELDS:
        return f"{float(value):.1f}"                                     # 17.4, never 17.40 or 17.4000001
    collapsed_spaces = re.sub(r"\s+", " ", str(value)).strip()
    return collapsed_spaces.casefold()                                   # "Lakshmi  NAIDU" -> "lakshmi naidu"


def field_hash(authentiq_id: str, field_name: str, value) -> str:
    """SHA-256 of one field. The AuthentiQ ID and the field name are mixed in, so the
    same value in another record or another field gives a different hash
    (e.g. 'Resigned' for one person cannot be copied onto another person's record)."""
    text_to_hash = f"{HASH_SCHEME_VERSION}|{authentiq_id}|{field_name}|{normalise_value(field_name, value)}"
    return hashlib.sha256(text_to_hash.encode("utf-8")).hexdigest()


def compute_field_hashes(record: dict) -> dict[str, str]:
    authentiq_id = record["authentiq_id"]
    return {field_name: field_hash(authentiq_id, field_name, record[field_name]) for field_name in SIGNED_FIELDS}


def build_signing_payload(issuer_code: str, key_id: str, authentiq_id: str,
                          issued_at: str, field_hashes: dict[str, str]) -> bytes:
    """The exact bytes that are signed. sort_keys + fixed separators mean the same
    content always produces the same bytes, on any computer."""
    payload = {
        "scheme": HASH_SCHEME_VERSION,
        "issuer": issuer_code,
        "key_id": key_id,
        "authentiq_id": authentiq_id,
        "issued_at": issued_at,
        "field_hashes": field_hashes,
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def record_hash(signing_payload: bytes) -> str:
    return hashlib.sha256(signing_payload).hexdigest()
