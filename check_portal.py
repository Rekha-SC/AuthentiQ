"""
check_portal.py — proves Step 9 (the portal) does what HR and the candidate need, safely.

Run after setup_accounts.py (no need to start anything; it starts its own servers):
    python check_portal.py

Part 1  Screen rules: every verdict has a display, HR never sees an original value, phones are masked
Part 2  The portal's client against the REAL platform (employer APIs + gateway + BFF as separate servers):
        HR logs in, asks for consent, the candidate approves by OTP, HR verifies a genuine and a forged
        letter; plus wrong password, bad input, another candidate declining, logout
Part 3  The Streamlit screens themselves, with Streamlit's own test runner (needs: pip install streamlit)

Runs on a COPY of AuthentiQ's database, so real data is never changed.
"""
import json
import shutil
import tempfile
from pathlib import Path

import config
from authentiq.consent import employer_name
from authentiq.verification import VERDICT_MESSAGES
from portal.bff_client import BffClient, PortalError
from portal import components as ui
from portal.presentation import (VERDICT_DISPLAY, approved_consents, consent_rows, demo_phone_messages, field_rows,
                                 ist, scans_csv, verdict_heading)
from run_platform import platform_servers
from shared.checks import CheckReport
from shared.database import fetch_all
from shared.files import read_csv, require_file
from shared.servers import start_servers, stop_servers
from simulate_consents import latest_otp_for

TEST_PHONE = "+919800000009"
TEST_EMAIL = "portal.test@example.com"
HR_EMAIL = "hr@vlx.example.com"
TEST_PORTS = (8020, 8021)           # gateway, BFF: never the ports of a platform you may be running
report = CheckReport()


def refused(action, *arguments) -> PortalError | None:
    """The PortalError an action raises, or None if it was allowed."""
    try:
        action(*arguments)
        return None
    except PortalError as problem:
        return problem


# ---------------------------------------------------------------------------
# Part 1: screen rules
# ---------------------------------------------------------------------------
def check_presentation():
    report.section("Part 1: what the screens show")
    report.check("every verdict the verifier can give has a colour and heading on screen",
                 set(VERDICT_MESSAGES) <= set(VERDICT_DISPLAY))
    sample_report = {"verdict": "mismatch", "message": "Mismatch: Annual CTC on this letter does not match.",
                     "field_results": [{"field": "ctc_lpa", "label": "Annual CTC",
                                        "letter_value": "Rs. 9.0 lakh per annum", "result": "mismatch"}]}
    tone, headline, _ = verdict_heading(sample_report)
    report.check(f"the result names the field in its headline, in red ('{headline}')",
                 (tone, headline) == ("bad", "Annual CTC does not match"))
    report.check("the field table has only Field / On the letter / Result: no column for an original value",
                 list(field_rows(sample_report)[0]) == ["Field", "On the letter", "Result"])
    consents = [{"consent_id": "CN-1", "authentiq_id": "AQ-1", "hiring_reference": "R1", "status": "approved",
                 "created_at": "2026-12-01T10:00:00", "respond_by": None},
                {"consent_id": "CN-2", "authentiq_id": "AQ-2", "hiring_reference": "R2", "status": "pending",
                 "created_at": "2026-12-01T10:00:00", "respond_by": "2026-12-04T10:00:00"}]
    report.check("the verify screen offers only APPROVED consents", list(approved_consents(consents)) == ["CN-1"])
    report.check("the consent table has no phone or email column",
                 not any(word in " ".join(consent_rows(consents)[0]).lower() for word in ("phone", "email", "mobile")))
    report.check(f"times are stored in UTC and shown in Indian time (14:12 UTC -> {ist('2026-12-10T14:12:00+00:00')})",
                 ist("2026-12-10T14:12:00+00:00") == "10 Dec, 19:42")
    attack = '<img src=x onerror="alert(1)">'
    drawn = ui.field_table({"field_results": [{"label": "Designation", "letter_value": attack, "result": "mismatch"}]})
    drawn += ui.consents_table([{**consents[0], "hiring_reference": attack}])
    report.check("a value with HTML in it is shown as text, never run as code (no cross-site scripting)",
                 attack not in drawn and "&lt;img src=x onerror=&quot;alert(1)&quot;&gt;" in drawn)
    export = scans_csv([{"scan_id": "SC-1", "checked_at": "2026-12-10T14:12:00+00:00", "authentiq_id": "AQ-1",
                         "issuer": "ORB, Ltd", "issuer_trust_level": "A", "verdict": "mismatch",
                         "mismatched_fields": ["Annual CTC", "Designation"], "duration_ms": 150}])
    report.check("the scan-history CSV keeps a comma inside a value in one column",
                 '"ORB, Ltd"' in export and len(export.splitlines()) == 2)
    phone_view = demo_phone_messages([{"sent_at": "2026-12-01T10:00:00+00:00", "channel": "sms",
                                       "recipient": TEST_PHONE, "text": "hello"}])
    report.check("the demo phone shows masked numbers (+91******0009)",
                 phone_view[0]["to"] == "+91******0009" and TEST_PHONE not in json.dumps(phone_view))
    inbox = demo_phone_messages([{"sent_at": "2026-12-01T10:00:00+00:00", "channel": "sms", "recipient": TEST_PHONE,
                                  "text": "Approve within 72 hours: https://authentiq.example/consent/CN-123456KDMRTP"},
                                 {"sent_at": "2026-12-01T10:01:00+00:00", "channel": "sms", "recipient": TEST_PHONE,
                                  "text": "Your AuthentiQ consent OTP is 733560. Valid for 10 minutes."}])
    report.check("the demo inbox shows the OTP large, and never mistakes digits in a link for a code",
                 [message["code"] for message in inbox] == ["733560", None] and "733560</div>" in ui.sms_inbox(inbox))


# ---------------------------------------------------------------------------
# Part 2: the portal's client against the real platform
# ---------------------------------------------------------------------------
def candidate_approves(candidate_portal: BffClient, consent_id: str) -> None:
    candidate_portal.send_otp(consent_id)
    candidate_portal.approve(consent_id, latest_otp_for(TEST_PHONE))


def check_journeys(bff_url: str, demo_logins: dict):
    report.section("Part 2: HR and candidate journeys over real HTTP")
    hr_portal, candidate_portal = BffClient(bff_url), BffClient(bff_url)
    genuine_candidate = dict(fetch_all(config.CANDIDATE_DB, "SELECT * FROM candidates WHERE company_code = 'ORB' LIMIT 1")[0])
    genuine_letter = config.GENUINE_DOCUMENTS_DIR / "ORB" / f"{genuine_candidate['authentiq_id']}-EXP.pdf"
    forged_case = next(case for case in read_csv(config.TAMPERED_MANIFEST)
                       if case["company_code"] == "ORB" and case["edited_field"] == "designation")
    forger = dict(fetch_all(config.CANDIDATE_DB, "SELECT * FROM candidates WHERE authentiq_id = ?",
                            (forged_case["authentiq_id"],))[0])

    problem = refused(hr_portal.login, HR_EMAIL, "wrong-password")
    report.check("a wrong password shows 'Invalid email or password' and stays logged out",
                 problem and problem.message == "Invalid email or password" and not hr_portal.is_logged_in)
    hr_portal.login(HR_EMAIL, demo_logins[HR_EMAIL]["password"])
    report.check(f"HR logs in as {hr_portal.user['company_name']}; the portal holds a session ID, not a token",
                 hr_portal.is_logged_in and hr_portal.user["company_code"] == "VLX"
                 and not hr_portal.session_cookie.startswith("eyJ"))

    problem = refused(hr_portal.request_consent, genuine_candidate["authentiq_id"], "OFFER-1", "98123", TEST_EMAIL)
    report.check(f"a bad mobile number is refused with a readable message ('{problem.message if problem else ''}')",
                 problem and problem.status_code == 422 and "candidate phone" in problem.message)

    def new_consent(candidate: dict, reference: str) -> str:
        return hr_portal.request_consent(candidate["authentiq_id"], reference, TEST_PHONE, TEST_EMAIL)["consent_id"]

    consent_id = new_consent(genuine_candidate, "OFFER-PORTAL-1")
    listed = {consent["consent_id"]: consent for consent in hr_portal.list_consents()}
    report.check("the new request appears on HR's list as pending", listed.get(consent_id, {}).get("status") == "pending")

    request_details = candidate_portal.consent_request(consent_id)
    report.check(f"the candidate sees who asks ({request_details['requesting_employer']}) and the "
                 f"{len(request_details['fields_requested'])} fields, but no phone or email",
                 request_details["requesting_employer"] == employer_name("VLX")
                 and len(request_details["fields_requested"]) == 9
                 and TEST_PHONE not in json.dumps(request_details) and TEST_EMAIL not in json.dumps(request_details))
    candidate_portal.send_otp(consent_id)
    wrong_otp = f"{(int(latest_otp_for(TEST_PHONE)) + 1) % 10 ** config.OTP_DIGITS:0{config.OTP_DIGITS}d}"
    problem = refused(candidate_portal.approve, consent_id, wrong_otp)
    report.check(f"a wrong OTP shows how many tries are left ('{problem.message if problem else ''}')",
                 problem and "attempts left" in problem.message)
    candidate_portal.approve(consent_id, latest_otp_for(TEST_PHONE))
    report.check("the right OTP approves, and the verify screen now offers this consent",
                 consent_id in approved_consents(hr_portal.list_consents()))

    genuine = hr_portal.verify(consent_id, genuine_candidate["pan"].lower(), "letter.pdf", genuine_letter.read_bytes())
    report.check(f"HR uploads the genuine letter -> {genuine['verdict']}, all {len(genuine['field_results'])} fields match",
                 genuine["verdict"] == "verified" and all(row["Result"] == "Matches" for row in field_rows(genuine)))

    forged_consent = new_consent(forger, "OFFER-PORTAL-2")
    candidate_approves(candidate_portal, forged_consent)
    forged = hr_portal.verify(forged_consent, forger["pan"], "letter.pdf",
                              (config.DATA_DIR / forged_case["file_path"]).read_bytes())
    flagged = [row["Field"] for row in field_rows(forged) if row["Result"] != "Matches"]
    report.check(f"HR uploads a letter with a changed designation -> {forged['verdict']}, flags {flagged}, "
                 f"and the true designation appears nowhere in the answer",
                 forged["verdict"] == "mismatch" and flagged == ["Designation"]
                 and forged_case["original_value"] not in json.dumps(forged))

    declined_consent = new_consent(genuine_candidate, "OFFER-PORTAL-3")
    candidate_portal.decline(declined_consent)
    statuses = {consent["consent_id"]: consent["status"] for consent in hr_portal.list_consents()}
    report.check("a candidate who declines shows as declined, and HR's list holds only VLX's own requests",
                 statuses.get(declined_consent) == "declined"
                 and all(consent["requesting_employer"] == "VLX" for consent in hr_portal.list_consents()))
    blocked = hr_portal.verify(declined_consent, genuine_candidate["pan"], "letter.pdf", genuine_letter.read_bytes())
    report.check(f"verifying with a declined consent -> {blocked['verdict']}", blocked["verdict"] == "blocked")

    scans = {scan["scan_id"]: scan for scan in hr_portal.list_scans()}
    report.check("scan history lists HR's checks with the mismatched field NAME only, never a value",
                 {genuine["scan_id"], forged["scan_id"]} <= set(scans)
                 and scans[forged["scan_id"]]["mismatched_fields"] == ["Designation"]
                 and forged_case["tampered_value"] not in json.dumps(scans))
    other_employer = BffClient(bff_url)
    other_employer.login("hr@ecv.example.com", demo_logins["hr@ecv.example.com"]["password"])
    report.check("another employer's scan history never shows VLX's checks",
                 not {genuine["scan_id"], forged["scan_id"]} & {scan["scan_id"] for scan in other_employer.list_scans()})
    progress = hr_portal.consent_status(consent_id)
    report.check("the result's progress steps come from the consent record (requested, approved, used)",
                 all(progress[moment] for moment in ("created_at", "decided_at", "used_at")))

    hr_portal.logout()
    problem = refused(hr_portal.list_consents)
    report.check("after logout the portal is logged out and the next call is refused (401)",
                 not hr_portal.is_logged_in and problem and problem.status_code == 401)
    unreachable = refused(BffClient("http://127.0.0.1:9").list_consents)
    report.check("if AuthentiQ is down the portal says so plainly, instead of crashing",
                 unreachable and unreachable.status_code == 503)


# ---------------------------------------------------------------------------
# Part 3: the Streamlit screens
# ---------------------------------------------------------------------------
def check_screens(bff_url: str, demo_logins: dict):
    report.section("Part 3: the Streamlit screens (Streamlit's own test runner)")
    try:
        from streamlit.testing.v1 import AppTest
    except ImportError:
        print("  [SKIP] Streamlit is not installed: run  pip install -r requirements.txt  and run this check again")
        return
    app = AppTest.from_file(str(config.BASE_DIR / "portal_app.py"), default_timeout=60)
    app.session_state["bff_client"] = BffClient(bff_url)        # the screens talk to the test servers
    app.run()
    report.check("the portal opens on the HR login form without errors",
                 not app.exception and [field.label for field in app.text_input] == ["Work email", "Password"])
    app.text_input[0].input(HR_EMAIL)
    app.text_input[1].input(demo_logins[HR_EMAIL]["password"])
    app.button[0].click()
    app.run()
    menu = [button.label for button in app.sidebar.button]
    report.check("signing in shows the sidebar menu: Consent requests, Verify a letter, Scan history",
                 not app.exception and any(label.startswith("Consent requests") for label in menu)
                 and {"Verify a letter", "Scan history"} <= set(menu))
    app.button(key="nav_history").click()
    app.run()
    report.check("the Scan history page opens from the menu, without errors",
                 not app.exception and any("Scan history" in block.value for block in app.markdown))
    app.session_state["view"] = "candidate"
    app.run()
    report.check("the candidate page shows the consent-ID box",
                 not app.exception and app.text_input[0].label == "Consent ID from the SMS link")


def main():
    require_file(config.HR_ACCOUNTS_FILE, "python setup_accounts.py")
    demo_logins = json.loads(config.HR_ACCOUNTS_FILE.read_text())
    check_presentation()
    gateway_port, bff_port = TEST_PORTS
    bff_url = f"http://{config.CONNECTOR_HOST}:{bff_port}"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary_folder:
        database_copy = Path(temporary_folder) / "authentiq_copy.db"
        shutil.copy(config.AUTHENTIQ_DB, database_copy)
        started_processes = start_servers(platform_servers(database_copy, gateway_port, bff_port))
        try:
            check_journeys(bff_url, demo_logins)
            check_screens(bff_url, demo_logins)
        finally:
            stop_servers(started_processes)
    report.finish()


if __name__ == "__main__":        # required on Windows: the servers run as separate processes
    main()
