"""
simulate_consents.py — STEP 6 of the POC: consent for the 50 demo cases.

Run after Step 5:
    python simulate_consents.py

It plays out the consent part of the architecture doc's 50 demo cases:
    20 genuine letters   -> HR requests consent, candidate approves with the OTP
    20 tampered letters  -> same (consent does not stop fraud: a fraudster approves too)
     5 Zyntriq IDs        -> request refused: "No verifiable employment record"
     5 consent blocked   -> 3 candidates decline, 2 never answer (expired after 72 h)

The candidates are taken from the CNN's TEST set, so the demo uses people the
model never saw in training. The OTP is read from the mock SMS/email outbox,
exactly as a candidate would read it on their phone.

Writes data/demo/demo_cases.csv, which Step 7 (verification) runs.
Running it again replaces the previous demo consents.
"""
import random
from datetime import timedelta

import config
from authentiq.consent import approve_with_otp, create_request, decline, process_timers, send_otp
from authentiq.notifications import read_outbox
from authentiq.storage import initialise_authentiq_database
from shared.clock import now_utc
from shared.database import fetch_all, open_database
from shared.files import read_csv, require_file, write_csv

CASE_COUNTS = {"genuine": 20, "tampered": 20, "fakeco": 5, "declined": 3, "expired": 2}
DEMO_REFERENCE_PREFIX = "DEMO-"
DEMO_CASE_COLUMNS = ["case_id", "scenario", "authentiq_id", "issuer_code", "requesting_employer", "hiring_reference",
                     "consent_id", "consent_status", "letter_path", "edited_field", "expected_result"]
EXPECTED_RESULTS = {
    "genuine": "Match on every field",
    "tampered": "Mismatch, with the exact field named",
    "fakeco": "No verifiable employment record",
    "declined": "Check blocked: candidate declined",
    "expired": "Check blocked: consent expired",
}


def latest_otp_for(phone: str) -> str:
    """Read the newest OTP SMS sent to this phone from the mock gateway's outbox."""
    otp_messages = [message["text"] for message in read_outbox()
                    if message["recipient"] == phone and "OTP is" in message["text"]]
    return otp_messages[-1].split("OTP is ")[1][:config.OTP_DIGITS]


def create_approved_consent(connection, authentiq_id, requesting_employer, hiring_reference, phone, email, now):
    """HR requests consent, the candidate reads the OTP from their phone and approves. Returns the outcome."""
    outcome = create_request(connection, authentiq_id, requesting_employer, hiring_reference, phone, email, now)
    if not outcome.ok:
        return outcome
    send_otp(connection, outcome.consent_id, now)
    return approve_with_otp(connection, outcome.consent_id, latest_otp_for(phone), now)


def pick_demo_letters(random_generator) -> dict[str, list[dict]]:
    """Genuine and tampered letters of TEST-set people, one letter per person, no person used twice."""
    test_people = {row["authentiq_id"] for row in read_csv(config.DATASET_SPLIT_FILE) if row["split"] == "test"}
    tampered_rows = [row for row in read_csv(config.TAMPERED_MANIFEST) if row["authentiq_id"] in test_people]
    random_generator.shuffle(tampered_rows)
    people_in_order = list(dict.fromkeys(row["authentiq_id"] for row in tampered_rows))
    letter_by_person = {}
    for row in tampered_rows:
        letter_by_person.setdefault(row["authentiq_id"], row)

    counts = CASE_COUNTS
    genuine_people = people_in_order[:counts["genuine"]]
    tampered_people = people_in_order[counts["genuine"]:counts["genuine"] + counts["tampered"]]
    blocked_people = people_in_order[counts["genuine"] + counts["tampered"]:][:counts["declined"] + counts["expired"]]
    genuine_manifest = {row["document_id"]: row for row in read_csv(config.DOCUMENT_MANIFEST)}
    return {
        "genuine": [genuine_manifest[letter_by_person[person]["source_document_id"]] for person in genuine_people],
        "tampered": [letter_by_person[person] for person in tampered_people],
        "blocked": [genuine_manifest[letter_by_person[person]["source_document_id"]] for person in blocked_people],
    }


def hiring_company_for(issuer_code: str, random_generator) -> str:
    """The new employer is a different company from the one that issued the ID."""
    return random_generator.choice([code for code in config.CONNECTOR_PORTS if code != issuer_code])


def main(show_next_step: bool = True):
    require_file(config.DATASET_SPLIT_FILE, "python make_tampered_letters.py")
    require_file(config.CONSENT_PUBLIC_KEY_FILE, "python setup_connectors.py")
    initialise_authentiq_database()                         # adds the consent tables if missing
    random_generator = random.Random(config.RANDOM_SEED)
    letters = pick_demo_letters(random_generator)
    contacts = {row["authentiq_id"]: row for row in fetch_all(config.CANDIDATE_DB, "SELECT * FROM candidates")}
    config.MOCK_GATEWAY_OUTBOX.unlink(missing_ok=True)      # fresh mock outbox for the demo
    now = now_utc()
    demo_cases = []

    with open_database(config.AUTHENTIQ_DB) as connection:
        # Demo data only: remove the previous run's demo consents so the script can be run again.
        connection.execute(f"DELETE FROM otp_challenges WHERE consent_id IN (SELECT consent_id FROM consents "
                           f"WHERE hiring_reference LIKE '{DEMO_REFERENCE_PREFIX}%')")
        connection.execute(f"DELETE FROM consents WHERE hiring_reference LIKE '{DEMO_REFERENCE_PREFIX}%'")

        def add_case(scenario, authentiq_id, letter_row, outcome, hiring_company, hiring_reference):
            demo_cases.append({
                "case_id": f"CASE-{len(demo_cases) + 1:02d}", "scenario": scenario, "authentiq_id": authentiq_id,
                "issuer_code": authentiq_id.split("-")[1], "requesting_employer": hiring_company,
                "hiring_reference": hiring_reference, "consent_id": outcome.consent_id or "",
                "consent_status": outcome.status or "refused", "letter_path": letter_row["file_path"] if letter_row else "",
                "edited_field": (letter_row or {}).get("edited_field", ""), "expected_result": EXPECTED_RESULTS[scenario]})

        print("Step 6: consent for the demo cases ...")
        for scenario in ("genuine", "tampered"):
            for letter_row in letters[scenario]:
                authentiq_id = letter_row["authentiq_id"]
                candidate = contacts[authentiq_id]
                hiring_company = hiring_company_for(letter_row["company_code"], random_generator)
                hiring_reference = f"{DEMO_REFERENCE_PREFIX}{len(demo_cases) + 1:02d}"
                outcome = create_approved_consent(connection, authentiq_id, hiring_company, hiring_reference,
                                                  candidate["phone"], candidate["email"], now)
                add_case(scenario, authentiq_id, letter_row, outcome, hiring_company, hiring_reference)
        print(f"   {CASE_COUNTS['genuine'] + CASE_COUNTS['tampered']} candidates approved with an OTP")

        for fake_number in range(CASE_COUNTS["fakeco"]):
            fake_id = f"AQ-ZTQ-2026-FAKE{fake_number:04d}"
            hiring_reference = f"{DEMO_REFERENCE_PREFIX}{len(demo_cases) + 1:02d}"
            outcome = create_request(connection, fake_id, "VLX", hiring_reference,
                                     "+919000000000", "fake.candidate@example.com", now)
            add_case("fakeco", fake_id, None, outcome, "VLX", hiring_reference)
        print(f"   {CASE_COUNTS['fakeco']} Zyntriq IDs refused: {outcome.message}")

        started_long_ago = now - timedelta(hours=config.CONSENT_GRACE_HOURS + 1)
        blocked_scenarios = ["declined"] * CASE_COUNTS["declined"] + ["expired"] * CASE_COUNTS["expired"]
        for scenario, letter_row in zip(blocked_scenarios, letters["blocked"]):
            authentiq_id = letter_row["authentiq_id"]
            candidate = contacts[authentiq_id]
            hiring_company = hiring_company_for(letter_row["company_code"], random_generator)
            hiring_reference = f"{DEMO_REFERENCE_PREFIX}{len(demo_cases) + 1:02d}"
            created_at = now if scenario == "declined" else started_long_ago     # expired ones were sent 73 h ago
            outcome = create_request(connection, authentiq_id, hiring_company, hiring_reference,
                                     candidate["phone"], candidate["email"], created_at)
            if scenario == "declined":
                outcome = decline(connection, outcome.consent_id, now)
            add_case(scenario, authentiq_id, letter_row, outcome, hiring_company, hiring_reference)
        timer_counts = process_timers(connection, now)          # sends reminders, expires the 2 unanswered ones
        for demo_case in demo_cases:
            if demo_case["scenario"] == "expired":
                demo_case["consent_status"] = "expired"
        print(f"   {CASE_COUNTS['declined']} declined, {timer_counts['expired']} expired after "
              f"{config.CONSENT_GRACE_HOURS} hours without an answer")

    write_csv(config.DEMO_CASES_FILE, demo_cases, DEMO_CASE_COLUMNS)
    print(f"\n{len(demo_cases)} demo cases written to {config.DEMO_CASES_FILE.relative_to(config.BASE_DIR)}")
    if show_next_step:
        print("Next: python check_consent.py")


if __name__ == "__main__":
    main()
