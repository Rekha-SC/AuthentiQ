"""
check_issuance.py — proves Step 3 (issuance) works, including forgery attempts.

Run after issue_records.py:
    python check_issuance.py

It checks, as AuthentiQ would, using ONLY the public keys AuthentiQ holds:
    - every sealed record's two signatures are valid
    - every stored field hash matches the employer's real data
    - changing one field is caught AND the exact field is named
    - a signature made with someone else's key is rejected
    - Zyntriq has no registered key, and no private key ever reached AuthentiQ
    - the printed letters say exactly what the records say
"""
import json
import random
from functools import lru_cache

import config
from authentiq.key_registry import get_public_key
from employer_node.hr_database import employer_database_path, relieved_employees
from shared.canonical import (SIGNED_FIELDS, build_signing_payload, compute_field_hashes, field_hash,
                              normalise_value, record_hash)
from shared.checks import CheckReport
from shared.database import fetch_all, fetch_value, open_database
from shared.document_fields import read_fields_from_pdf
from shared.files import read_csv, require_file
from shared.signatures import HybridSignature, generate_key_pair, sign, verify

LETTERS_TO_READ_BACK = 45          # a random sample; reading all 1,500 PDFs takes a few minutes
APPROVED_COMPANY_CODES = ("ORB", "VLX", "ECV")

report = CheckReport()


@lru_cache(maxsize=None)
def load_public_key(company_code: str, key_id: str):
    """Remembered after the first call, so checking 500 records reads each key once, not 500 times."""
    with open_database(config.AUTHENTIQ_DB) as connection:
        return get_public_key(connection, company_code, key_id)


def payload_from_issued_row(issued_row, field_hashes: dict) -> bytes:
    return build_signing_payload(issued_row["issuer_code"], issued_row["key_id"], issued_row["authentiq_id"],
                                 issued_row["issued_at"], field_hashes)


def check_keys():
    report.section("Keys")
    for company_code in APPROVED_COMPANY_CODES:
        key_folder_has_files = (config.EMPLOYER_KEYS_DIR / company_code / "key_info.json").exists()
        registered_key = load_public_key(company_code, f"{company_code}-K1")
        report.check(f"{company_code}: keys kept by the employer and public key registered with AuthentiQ",
                     key_folder_has_files and registered_key is not None)

    report.check("Zyntriq has no registered key", load_public_key("ZTQ", "ZTQ-K1") is None)
    refused_count = fetch_value(config.AUTHENTIQ_DB,
                                "SELECT COUNT(*) FROM audit_log WHERE event_type = 'key_registration_refused' "
                                "AND subject = 'ZTQ'")
    report.check("Zyntriq's refused registration is in the audit log", refused_count >= 1)

    authentiq_database_text = config.AUTHENTIQ_DB.read_bytes()
    report.check("no private key is stored anywhere in AuthentiQ's database",
                 b"PRIVATE KEY" not in authentiq_database_text)
    private_key_file = (config.EMPLOYER_KEYS_DIR / "ORB" / "classical_private.pem").read_bytes()
    report.check("employer RSA private key file is encrypted", b"ENCRYPTED PRIVATE KEY" in private_key_file)


def check_sealed_records():
    report.section("Sealed records (checked with AuthentiQ's public keys)")
    for company in config.COMPANIES:
        company_code = company["code"]
        if company_code not in APPROVED_COMPANY_CODES:
            continue
        issued_rows = fetch_all(employer_database_path(company_code), "SELECT * FROM issued_records")
        employees_by_id = {employee_row["authentiq_id"]: employee_row for employee_row in relieved_employees(company_code)}
        report.check(f"{company['name']}: one sealed record per relieved employee ({company['relieved']})",
                     len(issued_rows) == company["relieved"])

        hash_mismatches = signature_failures = record_hash_mismatches = 0
        for issued_row in issued_rows:
            stored_field_hashes = json.loads(issued_row["field_hashes"])
            employee_row = employees_by_id[issued_row["authentiq_id"]]
            real_values = {field_name: employee_row[field_name] for field_name in SIGNED_FIELDS}
            hash_mismatches += compute_field_hashes(real_values) != stored_field_hashes

            signing_payload = payload_from_issued_row(issued_row, stored_field_hashes)
            record_hash_mismatches += record_hash(signing_payload) != issued_row["record_hash"]
            public_key = load_public_key(company_code, issued_row["key_id"])
            signature = HybridSignature.from_text(issued_row["classical_signature"],
                                                  issued_row["post_quantum_signature"])
            signature_failures += not verify(public_key, signing_payload, signature).both_valid

        report.check(f"{company['name']}: every field hash matches the employer's data", hash_mismatches == 0)
        report.check(f"{company['name']}: every record hash matches its payload", record_hash_mismatches == 0)
        report.check(f"{company['name']}: both signatures (RSA + ML-DSA) valid on every record", signature_failures == 0)


def check_tampering_and_forgery():
    report.section("Tampering and forgery (in memory)")
    employer_database = employer_database_path("ORB")
    issued_row = fetch_all(employer_database, "SELECT * FROM issued_records LIMIT 1")[0]
    employee_row = fetch_all(employer_database, "SELECT * FROM employees WHERE authentiq_id = ?",
                             (issued_row["authentiq_id"],))[0]
    stored_field_hashes = json.loads(issued_row["field_hashes"])
    public_key = load_public_key("ORB", issued_row["key_id"])
    genuine_signature = HybridSignature.from_text(issued_row["classical_signature"],
                                                  issued_row["post_quantum_signature"])

    # A fraudster raises the CTC on their letter by 3 lakh.
    edited_record = {field_name: employee_row[field_name] for field_name in SIGNED_FIELDS}
    edited_record["ctc_lpa"] = employee_row["ctc_lpa"] + 3
    edited_field_hashes = compute_field_hashes(edited_record)
    changed_fields = [field_name for field_name in SIGNED_FIELDS
                      if edited_field_hashes[field_name] != stored_field_hashes[field_name]]
    report.check("a CTC edit is caught, and ONLY the CTC field is reported as changed", changed_fields == ["ctc_lpa"])

    edited_payload = payload_from_issued_row(issued_row, edited_field_hashes)
    edited_outcome = verify(public_key, edited_payload, genuine_signature)
    report.check("the genuine signature fails on the edited record (both RSA and ML-DSA)",
                 not edited_outcome.classical_valid and not edited_outcome.post_quantum_valid)

    forger_key_pair = generate_key_pair("FORGER-K1")
    forged_signature = sign(forger_key_pair, edited_payload)
    report.check("a record re-signed with a forger's own key is rejected",
                 not verify(public_key, edited_payload, forged_signature).both_valid)

    damaged_signature = HybridSignature(genuine_signature.classical[:-1] + b"\x00", genuine_signature.post_quantum)
    damaged_outcome = verify(public_key, payload_from_issued_row(issued_row, stored_field_hashes), damaged_signature)
    report.check("one broken signature is enough to fail the record (hybrid needs both)",
                 damaged_outcome.post_quantum_valid and not damaged_outcome.both_valid)

    report.check("same fact written differently gives the same hash ('Lakshmi  NAIDU ' = 'Lakshmi Naidu')",
                 field_hash("AQ-X", "name", "Lakshmi  NAIDU ") == field_hash("AQ-X", "name", "Lakshmi Naidu"))
    report.check("same value in another person's record gives a different hash",
                 field_hash("AQ-1", "exit_status", "Resigned") != field_hash("AQ-2", "exit_status", "Resigned"))


def check_letters():
    report.section("Printed letters")
    manifest_rows = read_csv(config.DOCUMENT_MANIFEST)
    expected_letters = 3 * sum(company["relieved"] for company in config.COMPANIES
                               if company["code"] in APPROVED_COMPANY_CODES)
    report.check(f"{expected_letters} letters in the manifest (3 per relieved employee)",
                 len(manifest_rows) == expected_letters)
    missing_files = [row["file_path"] for row in manifest_rows if not (config.DATA_DIR / row["file_path"]).exists()]
    report.check("every letter in the manifest exists as a PDF file", not missing_files)

    sample_rows = random.Random(config.RANDOM_SEED).sample(manifest_rows, LETTERS_TO_READ_BACK)
    readback_mismatches = []
    for manifest_row in sample_rows:
        fields_on_letter = read_fields_from_pdf(config.DATA_DIR / manifest_row["file_path"])
        expected_values = json.loads(manifest_row["printed_fields"])
        read_values = {field_name: normalise_value(field_name, fields_on_letter.get(field_name))
                       for field_name in expected_values}
        if read_values != expected_values:
            readback_mismatches.append(manifest_row["document_id"])
    report.check(f"{LETTERS_TO_READ_BACK} sampled letters read back to exactly the signed values", not readback_mismatches)


def main():
    require_file(config.DOCUMENT_MANIFEST, "python issue_records.py")
    check_keys()
    check_sealed_records()
    check_tampering_and_forgery()
    check_letters()
    report.finish()


if __name__ == "__main__":
    main()
