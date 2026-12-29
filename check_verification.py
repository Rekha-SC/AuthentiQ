"""
check_verification.py — proves Step 7 (verification) is correct, fast, and hard to fool.

Run after run_verification_demo.py:
    python check_verification.py

Part 1 checks the 50 demo results. Part 2 attacks the verifier with what
fraudsters and failures really look like: someone else's PAN, someone else's
letter, a reused consent, an insider editing the employer's database, an
employer that is down, and a letter that cannot be read.
Part 2 runs on in-memory copies, so real data is never changed.
"""
import json
import shutil
import statistics
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient
from reportlab.pdfgen import canvas

import config
from authentiq.employer_client import EmployerConnectorClient
from authentiq.verification import scan_history, verify_letter
from employer_node.connector_api import create_app
from employer_node.hr_database import employer_database_path
from shared.canonical import field_hash
from shared.checks import CheckReport
from shared.clock import now_utc
from shared.database import fetch_all, fetch_value, in_memory_copy, open_database
from shared.files import read_csv, require_file
from simulate_consents import create_approved_consent

TEST_PHONE = "+919812345678"
TEST_EMAIL = "test.candidate@example.com"
report = CheckReport()


def check_demo_results():
    report.section("The 50 demo cases (run over real HTTP by run_verification_demo.py)")
    results = read_csv(config.VERIFICATION_RESULTS_FILE)
    for scenario, expected in (("genuine", "verified"), ("tampered", "mismatch"), ("fakeco", "no_record"),
                               ("declined", "blocked"), ("expired", "blocked")):
        rows = [row for row in results if row["scenario"] == scenario]
        report.check(f"{scenario:<8} {len(rows):>2} cases -> {expected}", rows and all(row["is_correct"] == "True" for row in rows))
    tampered = [row for row in results if row["scenario"] == "tampered"]
    report.check("every tampered letter names exactly the edited field",
                 all(row["mismatched_fields"] == row["edited_field"] for row in tampered))

    full_checks = [int(row["duration_ms"]) for row in results if row["scenario"] in ("genuine", "tampered")]
    report.check(f"system check under {config.VERIFICATION_TARGET_MS} ms: median {statistics.median(full_checks):.0f} ms, "
                 f"slowest {max(full_checks)} ms", max(full_checks) < config.VERIFICATION_TARGET_MS)

    scans = fetch_all(config.AUTHENTIQ_DB, "SELECT * FROM scan_log")
    report.check(f"every check is in the scan log ({len(scans)} entries)", len(scans) >= len(results))
    letter_values = {field_value for case in read_csv(config.TAMPERED_MANIFEST)[:200]
                     for field_value in (case["original_value"], case["tampered_value"]) if len(field_value) > 4}
    scan_text = " ".join(str(tuple(scan)) for scan in scans)
    report.check("the scan log keeps field NAMES only, never the values on a letter",
                 not any(value in scan_text for value in letter_values))
    used = fetch_value(config.AUTHENTIQ_DB, "SELECT COUNT(*) FROM consents WHERE status = 'used' AND hiring_reference LIKE 'DEMO-%'")
    report.check("each of the 40 checked candidates' consents is now 'used' (single use)", used == 40)


def fetch_scans(connection) -> list:
    return connection.execute("SELECT scan_id FROM scan_log").fetchall()


def blank_pdf(folder: Path) -> Path:
    """A PDF with text but none of the letter's fields."""
    pdf_path = folder / "not_a_letter.pdf"
    pdf = canvas.Canvas(str(pdf_path))
    pdf.drawString(100, 750, "Hello, this is not an employment letter.")
    pdf.save()
    return pdf_path


def check_attacks_and_failures():
    report.section("Attacks and failures (on in-memory copies)")
    connection = in_memory_copy(config.AUTHENTIQ_DB)
    now = now_utc()
    clients = {company_code: EmployerConnectorClient(company_code, http_client=TestClient(create_app(company_code)))
               for company_code in config.CONNECTOR_PORTS}
    candidates = fetch_all(config.CANDIDATE_DB, "SELECT * FROM candidates WHERE company_code = 'ORB' LIMIT 2")
    owner, other_person = candidates
    owner_letter = config.GENUINE_DOCUMENTS_DIR / "ORB" / f"{owner['authentiq_id']}-EXP.pdf"
    other_letter = config.GENUINE_DOCUMENTS_DIR / "ORB" / f"{other_person['authentiq_id']}-EXP.pdf"

    def verify(pan, letter, client_for=clients.get, consent_id=None, employer="VLX", person=owner):
        consent_id = consent_id or create_approved_consent(
            connection, person["authentiq_id"], employer, f"T-{len(fetch_scans(connection))}-{employer}",
            TEST_PHONE, TEST_EMAIL, now).consent_id
        return verify_letter(connection, person["authentiq_id"], consent_id, employer, pan, letter, client_for, now)

    genuine = verify(owner["pan"], owner_letter)
    report.check(f"control: the owner's own genuine letter -> verified (issuer trust level {genuine.issuer_trust_level})",
                 genuine.verdict == "verified" and genuine.issuer_trust_level == "A")
    report.check("someone else's PAN -> identity_mismatch (stops a candidate using another person's ID)",
                 verify(other_person["pan"], owner_letter).verdict == "identity_mismatch")
    report.check("someone else's letter -> wrong_letter", verify(owner["pan"], other_letter).verdict == "wrong_letter")

    reused = create_approved_consent(connection, owner["authentiq_id"], "VLX", "T-REUSE", TEST_PHONE, TEST_EMAIL, now)
    verify(owner["pan"], owner_letter, consent_id=reused.consent_id)
    report.check("a consent used once cannot be used again -> blocked",
                 verify(owner["pan"], owner_letter, consent_id=reused.consent_id).verdict == "blocked")
    report.check("another employer cannot use VLX's consent -> blocked",
                 verify(owner["pan"], owner_letter, consent_id=reused.consent_id, employer="ECV").verdict == "blocked")

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary_folder:
        # An insider at ORB edits the stored CTC hash so a forged letter would "match".
        edited_database = Path(temporary_folder) / "ORB_edited.db"
        shutil.copy(employer_database_path("ORB"), edited_database)
        with open_database(edited_database) as edited_connection:     # opens AND closes the file (Windows needs it closed)
            stored = json.loads(edited_connection.execute("SELECT field_hashes FROM issued_records WHERE authentiq_id = ?",
                                                          (owner["authentiq_id"],)).fetchone()[0])
            stored["ctc_lpa"] = field_hash(owner["authentiq_id"], "ctc_lpa", 99.9)
            edited_connection.execute("UPDATE issued_records SET field_hashes = ? WHERE authentiq_id = ?",
                                      (json.dumps(stored), owner["authentiq_id"]))
        insider_clients = {**clients, "ORB": EmployerConnectorClient(
            "ORB", http_client=TestClient(create_app("ORB", database_path=edited_database)))}
        report.check("an insider edits the employer's stored record -> integrity_failure (signature no longer fits)",
                     verify(owner["pan"], owner_letter, client_for=insider_clients.get).verdict == "integrity_failure")

        offline_clients = {**clients, "ORB": EmployerConnectorClient("ORB")}
        offline_clients["ORB"].http_client.base_url = "http://127.0.0.1:9"        # nothing listens on port 9
        unavailable = verify(owner["pan"], owner_letter, client_for=offline_clients.get)
        report.check("employer system down -> employer_unavailable, and the message says it is not fraud",
                     unavailable.verdict == "employer_unavailable" and "not a sign of fraud" in unavailable.message)
        report.check("a PDF that is not a letter -> unreadable_letter",
                     verify(owner["pan"], blank_pdf(Path(temporary_folder))).verdict == "unreadable_letter")

    tampered_case = next(case for case in read_csv(config.TAMPERED_MANIFEST)
                         if case["company_code"] == "ORB" and case["edited_field"] == "ctc_lpa")
    fraudster = fetch_all(config.CANDIDATE_DB, "SELECT * FROM candidates WHERE authentiq_id = ?",
                          (tampered_case["authentiq_id"],))[0]
    mismatch = verify(fraudster["pan"], config.DATA_DIR / tampered_case["file_path"], person=fraudster)
    ctc_row = next(row for row in mismatch.field_results if row["field"] == "ctc_lpa")
    report.check(f"a raised CTC shows what the letter claims ({ctc_row['letter_value']}), "
                 f"never the employer's original value",
                 mismatch.mismatched_fields == ["ctc_lpa"]
                 and tampered_case["original_value"] not in json.dumps(mismatch.field_results))

    history = scan_history(connection, owner["authentiq_id"])
    report.check(f"the candidate's scan history lists every check ({len(history)}) with employer names, no field values",
                 len(history) >= 8 and all(set(entry) == {"checked_at", "employer", "verdict"} for entry in history))
    connection.close()


def main():
    require_file(config.VERIFICATION_RESULTS_FILE, "python run_verification_demo.py")
    check_demo_results()
    check_attacks_and_failures()
    report.finish()


if __name__ == "__main__":
    main()
