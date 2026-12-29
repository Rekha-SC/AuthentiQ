"""
check_onboarding.py — proves Step 2 (issuer onboarding) works, including attacks.

Run after onboard_issuers.py:
    python check_onboarding.py

Besides the 4 real companies, it tries applications a fraudster might send:
    - an "impostor" that copies Orbitron Global Services' real CIN and GSTIN under its own name
    - a company with badly formatted numbers
    - an empty application
None of these may be approved. These extra checks run in memory only;
nothing is written to authentiq.db.
"""
import config
from shared.checks import CheckReport
from shared.files import require_file
from authentiq.onboarding import (IssuerStatus, TrustLevel, can_issue_ids, decide_trust_level, evaluate_application,
                                  load_applications)
from authentiq.registry_client import MockRegistryClient, normalise_company_name
from shared.database import fetch_all, fetch_value, open_database

report = CheckReport()


def load_issuers() -> dict:
    issuer_rows = fetch_all(config.AUTHENTIQ_DB, "SELECT * FROM issuers")
    return {issuer_row["company_code"]: issuer_row for issuer_row in issuer_rows}


def check_saved_decisions():
    report.section("Saved issuer decisions")
    issuers = load_issuers()
    expected_outcomes = {
        "ORB": ("A", "approved"),
        "VLX": ("B", "approved"),
        "ECV": ("C", "approved"),     # approved only after manual review
        "ZTQ": (None, "rejected"),
    }
    for company_code, (expected_level, expected_status) in expected_outcomes.items():
        issuer_row = issuers.get(company_code)
        passed = (issuer_row is not None and issuer_row["trust_level"] == expected_level
                  and issuer_row["status"] == expected_status)
        report.check(f"{company_code}: Level {expected_level or '-'}, {expected_status}", passed)

    report.check("Eccentrova Solutions was approved by a named reviewer (manual review recorded)",
                 bool(issuers["ECV"]["reviewed_by"]) and bool(issuers["ECV"]["reviewed_at"]))
    report.check("every issuer has plain-language decision reasons",
                 all(issuer_row["decision_reasons"].strip() for issuer_row in issuers.values()))

    with open_database(config.AUTHENTIQ_DB) as connection:
        report.check("approved issuers can issue IDs; Zyntriq cannot",
                     all(can_issue_ids(connection, code) for code in ("ORB", "VLX", "ECV"))
                     and not can_issue_ids(connection, "ZTQ"))
        report.check("an unknown company cannot issue IDs", not can_issue_ids(connection, "ZZZ"))

    issuer_count = fetch_value(config.AUTHENTIQ_DB, "SELECT COUNT(*) FROM issuers")
    report.check("exactly one row per company (re-running onboarding adds no duplicates)",
                 issuer_count == len(config.COMPANIES))


def check_audit_log():
    report.section("Audit log")
    decided_events = fetch_value(config.AUTHENTIQ_DB,
                                 "SELECT COUNT(*) FROM audit_log WHERE event_type = 'issuer_decided'")
    reviewed_events = fetch_all(config.AUTHENTIQ_DB,
                                "SELECT actor FROM audit_log WHERE event_type = 'issuer_reviewed' AND subject = 'ECV'")
    report.check("every onboarding decision is in the audit log", decided_events >= len(config.COMPANIES))
    report.check("the manual review is logged with the reviewer's name",
                 len(reviewed_events) >= 1 and reviewed_events[-1]["actor"] != "system")


def check_trust_rule():
    report.section("Trust-level rule")
    rule_cases = [
        ({"mca", "gst", "epfo"}, TrustLevel.A, IssuerStatus.APPROVED),
        ({"mca", "gst"}, TrustLevel.B, IssuerStatus.APPROVED),
        ({"gst"}, TrustLevel.B, IssuerStatus.APPROVED),
        ({"udyam"}, TrustLevel.C, IssuerStatus.PENDING_REVIEW),
        ({"epfo"}, TrustLevel.C, IssuerStatus.PENDING_REVIEW),
        (set(), None, IssuerStatus.REJECTED),
    ]
    for verified_registries, expected_level, expected_status in rule_cases:
        trust_level, status, _ = decide_trust_level(verified_registries)
        label = ", ".join(sorted(verified_registries)) or "nothing"
        report.check(f"{label:<14} -> Level {expected_level.value if expected_level else '-'}, {expected_status.value}",
                     trust_level == expected_level and status == expected_status)

    report.check("company names match despite 'Ltd' / 'Limited' / punctuation",
                 normalise_company_name("Veloxa Technologies Pvt. Ltd.") == normalise_company_name("veloxa technologies limited"))


def check_fraud_attempts():
    report.section("Fraud attempts (in memory, nothing saved)")
    registry_client = MockRegistryClient()
    applications = {application["company_code"]: application for application in load_applications()}
    real_company = applications["ORB"]

    impostor = {"company_code": "IMP", "company_name": "Impostor Solutions Pvt Ltd",
                "cin": real_company["cin"], "gstin": real_company["gstin"],
                "pf_code": real_company["pf_code"], "udyam_no": None}
    impostor_decision = evaluate_application(impostor, registry_client)
    report.check("impostor using Orbitron Global Services' real numbers is rejected (name does not match)",
                 impostor_decision.status == IssuerStatus.REJECTED)

    bad_format = {"company_code": "BAD", "company_name": "Orbitron Global Services",
                  "cin": "12345", "gstin": "GST-NUMBER", "pf_code": "PF1", "udyam_no": "UDYAM"}
    report.check("badly formatted numbers are rejected, even with a real company's name",
                 evaluate_application(bad_format, registry_client).status == IssuerStatus.REJECTED)

    empty_application = {"company_code": "EMP", "company_name": "Empty Co",
                         "cin": None, "gstin": None, "pf_code": None, "udyam_no": None}
    report.check("an empty application is rejected",
                 evaluate_application(empty_application, registry_client).status == IssuerStatus.REJECTED)

    lowercase_spaced = dict(real_company, cin=f"  {real_company['cin'].lower()} ")
    report.check("a real number typed in lowercase with spaces is still recognised",
                 evaluate_application(lowercase_spaced, registry_client).trust_level == TrustLevel.A)


def main():
    require_file(config.AUTHENTIQ_DB, "python onboard_issuers.py")
    check_saved_decisions()
    check_audit_log()
    check_trust_rule()
    check_fraud_attempts()
    report.finish()


if __name__ == "__main__":
    main()
