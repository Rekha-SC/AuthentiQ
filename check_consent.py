"""
check_consent.py — proves Step 6 (consent) follows every rule in the architecture doc.

Run after simulate_consents.py:
    python check_consent.py

The rule checks run on an IN-MEMORY COPY of AuthentiQ's database, so they can
create, approve, decline and expire test requests without touching the real data.
Time is passed in as `now`, so "72 hours later" and "30 days later" are tested
instantly. OTPs are read from the mock SMS outbox, as a candidate would.
"""
from collections import Counter
from datetime import timedelta

import config
from authentiq.consent import (approve_with_otp, consent_summary, create_request, decline, load_consent,
                               process_timers, resend_request, send_otp, use_for_verification, withdraw)
from authentiq.notifications import read_outbox
from employer_node.consent_check import verify_consent_token
from shared.checks import CheckReport
from shared.clock import now_utc
from shared.database import fetch_all, in_memory_copy
from shared.files import read_csv, require_file
from simulate_consents import CASE_COUNTS, create_approved_consent, latest_otp_for

TEST_PHONE = "+919812345678"
TEST_EMAIL = "test.candidate@example.com"
report = CheckReport()


def new_request(connection, authentiq_id, now, reference):
    return create_request(connection, authentiq_id, "VLX", reference, TEST_PHONE, TEST_EMAIL, now)


def approved_request(connection, authentiq_id, now, reference):
    return create_approved_consent(connection, authentiq_id, "VLX", reference, TEST_PHONE, TEST_EMAIL, now).consent_id


def check_requests(connection, real_id, now):
    report.section("Creating a request")
    report.check("a Zyntriq ID is refused: 'No verifiable employment record'",
                 not new_request(connection, "AQ-ZTQ-2026-KD7M4P2R", now, "T-1").ok)
    report.check("a badly formed ID is refused", not new_request(connection, "AQ-123", now, "T-2").ok)
    outcome = new_request(connection, real_id, now, "T-3")
    consent_row = load_consent(connection, outcome.consent_id)
    report.check(f"a real ID creates a 'pending' request with {config.CONSENT_GRACE_HOURS} hours to answer",
                 outcome.ok and consent_row["status"] == "pending"
                 and consent_row["respond_by"] == (now + timedelta(hours=config.CONSENT_GRACE_HOURS)).isoformat())
    link_messages = [message for message in read_outbox() if outcome.consent_id in message["text"]]
    report.check("the candidate gets the consent link by SMS and by email",
                 {message["channel"] for message in link_messages} == {"sms", "email"})
    report.check("a second open request for the same hiring is refused", not new_request(connection, real_id, now, "T-3").ok)


def check_otp_rules(connection, real_id, now):
    report.section("OTP")
    consent_id = new_request(connection, real_id, now, "T-OTP").consent_id
    send_otp(connection, consent_id, now)
    otp = latest_otp_for(TEST_PHONE)
    database_text = "\n".join(str(tuple(row)) for row in connection.execute("SELECT * FROM otp_challenges"))
    report.check(f"a {config.OTP_DIGITS}-digit OTP is sent, and only its hash is stored", len(otp) == 6 and otp not in database_text)

    wrong_otp = f"{(int(otp) + 1) % 10 ** 6:06d}"
    first_try = approve_with_otp(connection, consent_id, wrong_otp, now)
    attempts_saved = connection.execute("SELECT attempts FROM otp_challenges WHERE consent_id = ? "
                                        "ORDER BY challenge_id DESC", (consent_id,)).fetchone()[0]
    report.check("a wrong OTP is refused and the attempt is still counted (no rollback)",
                 not first_try.ok and attempts_saved == 1)
    for _ in range(config.OTP_MAX_ATTEMPTS - 1):
        approve_with_otp(connection, consent_id, wrong_otp, now)
    report.check(f"after {config.OTP_MAX_ATTEMPTS} wrong tries the OTP is locked, even the right one fails",
                 not approve_with_otp(connection, consent_id, otp, now).ok)

    send_otp(connection, consent_id, now)
    late = now + timedelta(minutes=config.OTP_VALID_MINUTES + 1)
    report.check(f"an OTP older than {config.OTP_VALID_MINUTES} minutes is refused",
                 not approve_with_otp(connection, consent_id, latest_otp_for(TEST_PHONE), late).ok)
    send_otp(connection, consent_id, now)
    report.check(f"no more than {config.OTP_MAX_SENDS} OTPs per request", not send_otp(connection, consent_id, now).ok)
    approved = approve_with_otp(connection, consent_id, latest_otp_for(TEST_PHONE), now)
    consent_row = load_consent(connection, consent_id)
    report.check(f"the correct OTP approves the request for {config.CONSENT_VALID_DAYS} days",
                 approved.ok and consent_row["status"] == "approved"
                 and consent_row["valid_until"] == (now + timedelta(days=config.CONSENT_VALID_DAYS)).isoformat())


def check_single_use(connection, real_id, now):
    report.section("Using the consent (single use)")
    consent_id = approved_request(connection, real_id, now, "T-USE")
    report.check("another employer cannot use this consent", not use_for_verification(connection, consent_id, "ORB", now).ok)
    used = use_for_verification(connection, consent_id, "VLX", now)
    claims = verify_consent_token(used.consent_token, real_id.split("-")[1], real_id)
    report.check("the right employer gets a consent token the old employer accepts",
                 used.ok and claims["consent_id"] == consent_id and claims["requester"] == "VLX")
    report.check("the consent cannot be used a second time", not use_for_verification(connection, consent_id, "VLX", now).ok)
    consent_row = load_consent(connection, consent_id)
    report.check("once used, the candidate's phone and email are erased",
                 consent_row["candidate_phone"] is None and consent_row["candidate_email"] is None)
    report.check("HR's view of a consent never shows the candidate's contact details",
                 not {"candidate_phone", "candidate_email"} & set(consent_summary(connection, consent_id)))


def check_decline_and_withdraw(connection, real_id, now):
    report.section("Decline and withdraw")
    consent_id = new_request(connection, real_id, now, "T-DECLINE").consent_id
    declined = decline(connection, consent_id, now)
    send_otp_after_decline = send_otp(connection, consent_id, now)
    report.check("a declined request is closed: no OTP can approve it afterwards",
                 declined.ok and load_consent(connection, consent_id)["status"] == "declined"
                 and not send_otp_after_decline.ok)
    consent_id = approved_request(connection, real_id, now, "T-WITHDRAW")
    withdrew = withdraw(connection, consent_id, now)
    report.check("an approved consent can be withdrawn before the check, and then cannot be used",
                 withdrew.ok and not use_for_verification(connection, consent_id, "VLX", now).ok)


def check_timers(connection, real_id, now):
    report.section("Reminders, expiry and resend")
    consent_id = new_request(connection, real_id, now, "T-TIMER").consent_id
    for hours_later in (1, 25, 26, 49):
        process_timers(connection, now + timedelta(hours=hours_later))
    report.check("exactly 2 reminders: one after 24 hours, one after 48 hours",
                 load_consent(connection, consent_id)["reminders_sent"] == 2)
    after_grace = now + timedelta(hours=config.CONSENT_GRACE_HOURS)
    process_timers(connection, after_grace)
    consent_row = load_consent(connection, consent_id)
    report.check(f"no answer within {config.CONSENT_GRACE_HOURS} hours -> expired (silence is not consent)",
                 consent_row["status"] == "expired" and consent_row["candidate_phone"] is None)
    report.check("an expired request cannot be approved", not send_otp(connection, consent_id, after_grace).ok)
    resent = resend_request(connection, consent_id, TEST_PHONE, TEST_EMAIL, after_grace)
    report.check("HR may resend an expired request once, with fresh contact details",
                 resent.ok and load_consent(connection, consent_id)["status"] == "pending")
    process_timers(connection, after_grace + timedelta(hours=config.CONSENT_GRACE_HOURS))
    report.check("but not twice", not resend_request(connection, consent_id, TEST_PHONE, TEST_EMAIL,
                                                     after_grace + timedelta(hours=100)).ok)

    consent_id = approved_request(connection, real_id, now, "T-30DAYS")
    after_validity = now + timedelta(days=config.CONSENT_VALID_DAYS, minutes=1)
    process_timers(connection, after_validity)
    report.check(f"an approved consent not used within {config.CONSENT_VALID_DAYS} days expires",
                 load_consent(connection, consent_id)["status"] == "expired"
                 and not use_for_verification(connection, consent_id, "VLX", after_validity).ok)


def check_demo_cases():
    report.section("Demo cases (from simulate_consents.py)")
    demo_cases = read_csv(config.DEMO_CASES_FILE)
    scenario_counts = Counter(case["scenario"] for case in demo_cases)
    report.check(f"50 cases: {dict(scenario_counts)}", dict(scenario_counts) == CASE_COUNTS)
    consent_statuses = {row["consent_id"]: row["status"] for row in fetch_all(
        config.AUTHENTIQ_DB, "SELECT consent_id, status FROM consents WHERE hiring_reference LIKE 'DEMO-%'")}
    # Approved consents become 'used' once Step 7 has run the demo, so both are correct here.
    expected_statuses = {"genuine": {"approved", "used"}, "tampered": {"approved", "used"},
                         "declined": {"declined"}, "expired": {"expired"}}
    report.check("40 approved (or used by Step 7), 3 declined, 2 expired; Zyntriq got no consent at all",
                 all(consent_statuses.get(case["consent_id"]) in expected_statuses[case["scenario"]]
                     for case in demo_cases if case["scenario"] != "fakeco")
                 and all(not case["consent_id"] for case in demo_cases if case["scenario"] == "fakeco"))
    test_people = {row["authentiq_id"] for row in read_csv(config.DATASET_SPLIT_FILE) if row["split"] == "test"}
    report.check("every demo candidate comes from the CNN's test set (never seen in training)",
                 all(case["authentiq_id"] in test_people for case in demo_cases if case["scenario"] != "fakeco"))
    report.check("no demo case uses the same person twice",
                 len({case["authentiq_id"] for case in demo_cases}) == len(demo_cases))


def main():
    require_file(config.DEMO_CASES_FILE, "python simulate_consents.py")
    connection = in_memory_copy(config.AUTHENTIQ_DB)
    real_id = fetch_all(config.EMPLOYER_DIR / "ORB.db", "SELECT authentiq_id FROM issued_records LIMIT 1")[0][0]
    now = now_utc()
    check_requests(connection, real_id, now)
    check_otp_rules(connection, real_id, now)
    check_single_use(connection, real_id, now)
    check_decline_and_withdraw(connection, real_id, now)
    check_timers(connection, real_id, now)
    connection.close()
    check_demo_cases()
    report.finish()


if __name__ == "__main__":
    main()
