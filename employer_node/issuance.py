"""
issuance.py — "seals" each relieved employee's record at the moment of relieving.

For every relieved employee, inside the employer's own database:
    1. hash every field separately (field hashes)
    2. build the signing payload (field hashes + issuer + key ID + issue date)
    3. sign it with BOTH private keys (RSA + ML-DSA)
    4. store hashes + signatures in a new table, issued_records

The employee's raw data never leaves the employer. Later, AuthentiQ asks the
employer for the stored hashes and signatures and checks them itself.
"""
import json

from employer_node.hr_database import employer_database_path, relieved_employees
from shared.canonical import (SIGNED_FIELDS, build_signing_payload, compute_field_hashes,
                              record_hash)
from shared.database import insert_rows, open_database
from shared.signatures import HybridKeyPair, sign

ISSUED_RECORDS_SCHEMA = """
CREATE TABLE IF NOT EXISTS issued_records (
    authentiq_id             TEXT PRIMARY KEY REFERENCES employees (authentiq_id),
    employee_id              TEXT NOT NULL,
    issuer_code              TEXT NOT NULL,
    key_id                   TEXT NOT NULL,
    issued_at                TEXT NOT NULL,     -- the relieving date: the record is sealed at relieving
    field_hashes             TEXT NOT NULL,     -- JSON: {"name": "<sha256>", "ctc_lpa": "<sha256>", ...}
    record_hash              TEXT NOT NULL,     -- SHA-256 of the whole signed payload
    classical_signature      TEXT NOT NULL,     -- base64 RSA-PSS signature
    post_quantum_signature   TEXT NOT NULL      -- base64 ML-DSA-65 signature
);
"""

PROGRESS_EVERY_N_RECORDS = 50


def seal_one_record(company_code: str, key_pair: HybridKeyPair, employee_row) -> dict:
    """Hash and sign one employee record. Returns the row to store."""
    employee_record = {field_name: employee_row[field_name] for field_name in SIGNED_FIELDS}
    field_hashes = compute_field_hashes(employee_record)
    issued_at = employee_row["relieving_date"]
    signing_payload = build_signing_payload(company_code, key_pair.key_id, employee_row["authentiq_id"],
                                            issued_at, field_hashes)
    classical_signature_text, post_quantum_signature_text = sign(key_pair, signing_payload).to_text()
    return {
        "authentiq_id": employee_row["authentiq_id"],
        "employee_id": employee_row["employee_id"],
        "issuer_code": company_code,
        "key_id": key_pair.key_id,
        "issued_at": issued_at,
        "field_hashes": json.dumps(field_hashes, sort_keys=True),
        "record_hash": record_hash(signing_payload),
        "classical_signature": classical_signature_text,
        "post_quantum_signature": post_quantum_signature_text,
    }


def issue_records_for_company(company_code: str, key_pair: HybridKeyPair) -> int:
    """Seal every relieved employee of one company. Returns how many were sealed.
    Signing (the slow part) happens before the database is opened for writing."""
    employees_to_seal = relieved_employees(company_code)
    sealed_records = []
    for position, employee_row in enumerate(employees_to_seal, start=1):
        sealed_records.append(seal_one_record(company_code, key_pair, employee_row))
        if position % PROGRESS_EVERY_N_RECORDS == 0 or position == len(employees_to_seal):
            print(f"      {company_code}: {position}/{len(employees_to_seal)} records signed")

    with open_database(employer_database_path(company_code)) as employer_connection:
        employer_connection.executescript(ISSUED_RECORDS_SCHEMA)
        # Upsert: running issuance again re-seals the same records instead of duplicating them.
        insert_rows(employer_connection, "issued_records", sealed_records, conflict_columns=("authentiq_id",))
    return len(sealed_records)
