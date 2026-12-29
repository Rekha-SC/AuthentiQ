"""
verification.py — the verify orchestrator: one letter in, one field-by-field answer out.

HR enters the candidate's AuthentiQ ID and PAN, picks the approved consent, and
uploads the letter the candidate submitted. AuthentiQ then runs these checks
in order and STOPS at the first one that fails (architecture doc, figure 5):

    1. Issuer      is the ID's issuing employer registered and connected?      else no_record
    2. Consent     is there an approved, unused consent for THIS employer?       else blocked
                   (using it marks it 'used' and gives a 5-minute consent token)
    3. Identity    does hash(PAN) match the PAN hash sealed with this ID?        else identity_mismatch
    4. Letter      can the fields be read, and is it the letter for THIS ID?    else unreadable_letter / wrong_letter
    5. Record      fetch the sealed record; are BOTH signatures valid with the
                   issuer's registered public key?                              else integrity_failure
    6. Fields      hash every field printed on the letter and compare with the
                   SIGNED field hashes                                           -> verified / mismatch

AuthentiQ compares against the SIGNED hashes itself, rather than trusting the
employer's yes/no: if someone edited the employer's database after relieving,
the signature check in step 5 catches it.

What HR sees for a mismatch: which field, and what the LETTER says. Never the
original value: AuthentiQ only ever holds hashes of it (zero-data design).
Every check is timed and written to the scan log (the candidate's scan history).
"""
import json
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime

import config
from authentiq.consent import AUTHENTIQ_ID_PATTERN, employer_name, use_for_verification
from authentiq.employer_client import EmployerUnavailableError
from authentiq.forensics import analyse_letter
from authentiq.key_registry import get_public_key
from authentiq.storage import write_audit_event
from data_gen.fake_people import hash_pan
from shared.canonical import build_signing_payload, field_hash, record_hash
from shared.clock import to_text
from shared.document_fields import FIELD_TO_LABEL, format_for_print, read_fields_from_pdf
from shared.signatures import HybridSignature, verify

VERDICT_MESSAGES = {
    "verified": "Verified: every field on this letter matches {issuer}'s signed record.",
    "mismatch": "Mismatch: {fields} on this letter {verb} not match {issuer}'s signed record.",
    "no_record": "No verifiable employment record: the issuing employer is not registered with AuthentiQ.",
    "blocked": "Check blocked: {reason}.",
    "identity_mismatch": "Identity mismatch: this PAN does not belong to the person this AuthentiQ ID was issued to.",
    "wrong_letter": "This letter carries a different AuthentiQ ID ({letter_id}) from the one entered.",
    "unreadable_letter": "The letter's fields could not be read. Ask the candidate for the original PDF.",
    "integrity_failure": "Integrity failure: {issuer}'s stored record does not match its signature. Do not rely on it.",
    "employer_unavailable": "{issuer}'s system could not be reached. Try again later; this is not a sign of fraud.",
}


@dataclass
class VerificationReport:
    verdict: str
    message: str
    authentiq_id: str
    issuer_code: str | None = None
    issuer_trust_level: str | None = None
    field_results: list[dict] = field(default_factory=list)     # [{field, label, letter_value, result}]
    signatures: dict | None = None                               # {"classical": bool, "post_quantum": bool}
    duration_ms: int = 0
    scan_id: str | None = None
    forensics: dict | None = None        # Step 10: CNN heatmap, only after a mismatch
    hr_report: dict | None = None        # Step 10: plain-language report for HR

    @property
    def mismatched_fields(self) -> list[str]:
        return [result["field"] for result in self.field_results if result["result"] == "mismatch"]


def issuer_details(connection, issuer_code: str):
    return connection.execute(
        "SELECT issuers.company_name, issuers.trust_level FROM issuers JOIN employer_connectors USING (company_code) "
        "WHERE company_code = ? AND issuers.status = 'approved'", (issuer_code,)).fetchone()


def check_signatures(connection, sealed_record: dict, issuer_code: str) -> dict:
    """Rebuild the signed payload from the sealed record and check it with the issuer's PUBLIC key."""
    public_key = get_public_key(connection, issuer_code, sealed_record["key_id"])
    if public_key is None or sealed_record["issuer_code"] != issuer_code:
        return {"classical": False, "post_quantum": False}
    payload = build_signing_payload(sealed_record["issuer_code"], sealed_record["key_id"],
                                    sealed_record["authentiq_id"], sealed_record["issued_at"],
                                    sealed_record["field_hashes"])
    outcome = verify(public_key, payload, HybridSignature.from_text(sealed_record["classical_signature"],
                                                                    sealed_record["post_quantum_signature"]))
    record_hash_matches = record_hash(payload) == sealed_record["record_hash"]
    return {"classical": outcome.classical_valid and record_hash_matches,
            "post_quantum": outcome.post_quantum_valid and record_hash_matches}


def compare_fields(authentiq_id: str, letter_fields: dict, signed_field_hashes: dict) -> list[dict]:
    """One row per field printed on the letter: what it says, and whether it matches the signed hash."""
    return [{
        "field": field_name,
        "label": FIELD_TO_LABEL[field_name],
        "letter_value": format_for_print(field_name, letter_value),
        "result": "match" if field_hash(authentiq_id, field_name, letter_value) == signed_field_hashes.get(field_name)
                  else "mismatch",
    } for field_name, letter_value in letter_fields.items()]


def run_checks(connection, authentiq_id, consent_id, requesting_employer, candidate_pan, letter_path,
               client_for, now) -> VerificationReport:
    """Steps 1-6 above. Returns at the first failing step."""
    id_match = AUTHENTIQ_ID_PATTERN.match(authentiq_id or "")
    issuer_code = id_match.group(1) if id_match else None
    issuer = issuer_details(connection, issuer_code) if issuer_code else None
    if issuer is None:
        return VerificationReport("no_record", VERDICT_MESSAGES["no_record"], authentiq_id, issuer_code)
    report = VerificationReport("", "", authentiq_id, issuer_code, issuer["trust_level"])
    issuer_name = issuer["company_name"]

    def finish(verdict: str, **details) -> VerificationReport:
        report.verdict = verdict
        report.message = VERDICT_MESSAGES[verdict].format(issuer=issuer_name, **details)
        return report

    consent_outcome = use_for_verification(connection, consent_id or "", requesting_employer, now)
    if not consent_outcome.ok:
        return finish("blocked", reason=consent_outcome.message.split(":")[0].lower())
    consent_token = consent_outcome.consent_token

    try:
        employer_client = client_for(issuer_code)
        identity = employer_client.check_identity(authentiq_id, hash_pan(candidate_pan, config.PAN_HASH_KEY),
                                                  consent_token)
        if not identity or not identity["identity_match"]:
            return finish("identity_mismatch")

        letter_fields = read_fields_from_pdf(letter_path)
        if not letter_fields.get("authentiq_id") or len(letter_fields) < 3:
            return finish("unreadable_letter")
        if letter_fields["authentiq_id"] != authentiq_id:
            return finish("wrong_letter", letter_id=letter_fields["authentiq_id"])

        sealed_record = employer_client.get_sealed_record(authentiq_id, consent_token)
    except EmployerUnavailableError:
        return finish("employer_unavailable")
    if sealed_record is None:
        return finish("no_record")

    report.signatures = check_signatures(connection, sealed_record, issuer_code)
    if not all(report.signatures.values()):
        return finish("integrity_failure")

    report.field_results = compare_fields(authentiq_id, letter_fields, sealed_record["field_hashes"])
    if report.mismatched_fields:
        return finish("mismatch", fields=", ".join(FIELD_TO_LABEL[name] for name in report.mismatched_fields),
                      verb="do" if len(report.mismatched_fields) > 1 else "does")
    return finish("verified")


def verify_letter(connection, authentiq_id: str, consent_id: str | None, requesting_employer: str,
                  candidate_pan: str, letter_path, client_for, now: datetime,
                  tamper_locator=None, report_writer=None) -> VerificationReport:
    """Run the checks, time them, and write the scan log.
    client_for(issuer_code) returns an EmployerConnectorClient (real HTTP, or in-memory in the checks).
    Step 10, both optional:
        tamper_locator  after a MISMATCH, the CNN shows where on the page the letter was edited
        report_writer   report_writer(report) -> the plain-language report for HR (hr_report.write_hr_report)
    duration_ms measures the checks only; the heatmap reports its own time."""
    start_time = time.perf_counter()
    report = run_checks(connection, authentiq_id, consent_id, requesting_employer, candidate_pan,
                        letter_path, client_for, now)
    report.duration_ms = round((time.perf_counter() - start_time) * 1000)
    report.scan_id = "SC-" + uuid.uuid4().hex[:12].upper()

    connection.execute(
        "INSERT INTO scan_log (scan_id, checked_at, authentiq_id, issuer_code, requesting_employer, consent_id, "
        "verdict, mismatched_fields, duration_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (report.scan_id, to_text(now), authentiq_id, report.issuer_code, requesting_employer, consent_id,
         report.verdict, json.dumps(report.mismatched_fields), report.duration_ms))
    write_audit_event(connection, "verification", requesting_employer, authentiq_id,
                      f"{report.verdict} {report.mismatched_fields} in {report.duration_ms} ms")
    if tamper_locator is not None and report.verdict == "mismatch":
        report.forensics = analyse_letter(letter_path, tamper_locator)
    if report_writer is not None:
        report.hr_report = report_writer(report)
    return report


def scan_history(connection, authentiq_id: str) -> list[dict]:
    """What the CANDIDATE sees: who checked them, when, and the outcome (like a CIBIL enquiry log)."""
    return [{"checked_at": row["checked_at"], "employer": employer_name(row["requesting_employer"]),
             "verdict": row["verdict"]}
            for row in connection.execute("SELECT * FROM scan_log WHERE authentiq_id = ? ORDER BY checked_at",
                                          (authentiq_id,))]


def employer_scans(connection, requesting_employer: str, limit: int = 200) -> list[dict]:
    """What the HR team sees: ITS OWN checks, newest first. Like the candidate's history, only the NAMES of
    mismatched fields are kept, never the values on the letter."""
    return [{"scan_id": row["scan_id"], "checked_at": row["checked_at"], "authentiq_id": row["authentiq_id"],
             "issuer": employer_name(row["issuer_code"]) if row["issuer_code"] else None,
             "issuer_trust_level": row["trust_level"], "verdict": row["verdict"],
             "mismatched_fields": [FIELD_TO_LABEL[field_name] for field_name in json.loads(row["mismatched_fields"])],
             "duration_ms": row["duration_ms"]}
            for row in connection.execute(
                "SELECT scan_log.*, issuers.trust_level FROM scan_log LEFT JOIN issuers ON issuers.company_code = "
                "scan_log.issuer_code WHERE requesting_employer = ? ORDER BY checked_at DESC, scan_id LIMIT ?",
                (requesting_employer, limit))]
