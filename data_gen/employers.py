"""
employers.py — builds the MOCK EMPLOYER DATABASES (Step 3 of the data plan).

Key design idea: FEDERATED data.
    Each company gets its OWN database file (data/employers/ORB.db, VLX.db ...),
    exactly like real companies each run their own HR system.
    AuthentiQ never receives a copy of these tables. Later, AuthentiQ will
    only ASK each company's read-only API "does this field match?".

What goes in each employee record (about 10 fields, from the design doc):
    employee_id, name, designation, department, joining_date, relieving_date,
    ctc_lpa, exit_status, pan_hash, authentiq_id  (+ uan where the company has PF)

    - Only RELIEVED employees get an AuthentiQ ID (it is issued at relieving).
    - Only the PAN HASH is stored, never the PAN.
    - UAN is stored only for a PF-registered company (Orbitron Global Services). Veloxa Technologies and
      Eccentrova Solutions have no PF, so their employees have no UAN — this is why
      AuthentiQ keeps its own ID instead of relying on UAN alone.

We also build candidate_wallet.db: what each relieved CANDIDATE knows about
themselves (their real PAN, phone, email, AuthentiQ ID). It simulates the
candidate's side of the demo — e.g. typing their PAN for identity binding and
receiving the consent OTP. AuthentiQ itself never stores this table.
"""
import random
from datetime import date, timedelta

import config
from data_gen import fake_people
from shared.database import insert_rows, open_database

SIMULATION_TODAY = date.fromisoformat(config.SIMULATION_TODAY)
EARLIEST_JOINING_DATE = date(2015, 1, 1)
EARLIEST_RELIEVING_DATE = date(2023, 1, 1)
LATEST_RELIEVING_DATE = date(2026, 11, 30)
MINIMUM_DAYS_WORKED = 180          # relieved staff worked at least 6 months
ACTIVE_STAFF_MINIMUM_DAYS = 30     # active staff joined at least a month ago

EMPLOYEE_TABLE_SCHEMA = """
CREATE TABLE employees (
    employee_id     TEXT PRIMARY KEY,   -- company's own staff number, e.g. ORB-E00042
    name            TEXT NOT NULL,
    designation     TEXT NOT NULL,
    department      TEXT NOT NULL,
    joining_date    TEXT NOT NULL,      -- ISO format YYYY-MM-DD
    relieving_date  TEXT,               -- NULL while the person still works here
    ctc_lpa         REAL NOT NULL,      -- last CTC in lakhs per annum
    exit_status     TEXT NOT NULL,      -- Active / Resigned / Contract completed / Terminated
    pan_hash        TEXT NOT NULL,      -- HMAC-SHA256 of the PAN, never the PAN itself
    authentiq_id    TEXT UNIQUE,        -- issued only at relieving, NULL for active staff
    uan             TEXT                -- only if the company is PF-registered
);
"""
# UNIQUE also creates an index, so "find the employee with this AuthentiQ ID"
# (the lookup every verification does) stays fast even with millions of rows.

CANDIDATE_TABLE_SCHEMA = """
CREATE TABLE candidates (
    authentiq_id  TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    pan           TEXT NOT NULL,       -- raw PAN: the candidate knows their own PAN
    phone         TEXT NOT NULL,       -- for the consent OTP
    email         TEXT NOT NULL,
    company_code  TEXT NOT NULL,       -- which employer issued the ID
    uan           TEXT
);
"""

def unique_authentiq_id(random_generator, company_code, issue_year, issued_ids):
    """Draw IDs until we get one never used before, by ANY company."""
    while True:
        new_id = fake_people.make_authentiq_id(random_generator, company_code, issue_year)
        if new_id not in issued_ids:
            issued_ids.add(new_id)
            return new_id


def make_employee(random_generator, company, staff_number, is_relieved, issued_ids):
    """Create one employee record, plus the candidate's wallet entry if relieved.
    Returns (employee_record, candidate_record or None)."""
    first_name, last_name = fake_people.person_name(random_generator)
    full_name = f"{first_name} {last_name}"
    department = random_generator.choice(list(fake_people.DESIGNATIONS_BY_DEPARTMENT))
    designation, (minimum_ctc, maximum_ctc) = random_generator.choice(
        fake_people.DESIGNATIONS_BY_DEPARTMENT[department])
    pan = fake_people.make_pan(random_generator, last_name)
    uan = fake_people.make_uan(random_generator) if company["registry"]["epfo"] else None

    employee_record = {
        "employee_id": f"{company['code']}-E{staff_number:05d}",
        "name": full_name,
        "designation": designation,
        "department": department,
        "ctc_lpa": round(random_generator.uniform(minimum_ctc, maximum_ctc), 1),
        "pan_hash": fake_people.hash_pan(pan, config.PAN_HASH_KEY),
        "uan": uan,
    }

    if not is_relieved:
        joining_date = fake_people.random_date(
            random_generator, EARLIEST_JOINING_DATE,
            SIMULATION_TODAY - timedelta(days=ACTIVE_STAFF_MINIMUM_DAYS))
        employee_record.update(joining_date=joining_date.isoformat(), relieving_date=None,
                               exit_status="Active", authentiq_id=None)
        return employee_record, None

    relieving_date = fake_people.random_date(random_generator, EARLIEST_RELIEVING_DATE, LATEST_RELIEVING_DATE)
    joining_date = fake_people.random_date(
        random_generator, EARLIEST_JOINING_DATE, relieving_date - timedelta(days=MINIMUM_DAYS_WORKED))
    authentiq_id = unique_authentiq_id(random_generator, company["code"], relieving_date.year, issued_ids)
    employee_record.update(joining_date=joining_date.isoformat(), relieving_date=relieving_date.isoformat(),
                           exit_status=fake_people.pick_exit_status(random_generator),
                           authentiq_id=authentiq_id)

    candidate_record = {
        "authentiq_id": authentiq_id,
        "name": full_name,
        "pan": pan,
        "phone": fake_people.make_phone(random_generator),
        "email": fake_people.make_email(first_name, last_name, random_generator),
        "company_code": company["code"],
        "uan": uan,
    }
    return employee_record, candidate_record


def build_one_employer(random_generator, company, candidate_connection, issued_ids):
    """Create data/employers/<CODE>.db for one company. Returns its row counts."""
    employer_database = config.EMPLOYER_DIR / f"{company['code']}.db"
    employer_database.unlink(missing_ok=True)

    total_employees = company["employees"]
    relieved_count = company["relieved"]
    # Pick which staff numbers have left (random, but fixed by the seed).
    relieved_staff_numbers = set(random_generator.sample(range(1, total_employees + 1), relieved_count))

    employee_records, candidate_records = [], []
    for staff_number in range(1, total_employees + 1):
        employee_record, candidate_record = make_employee(
            random_generator, company, staff_number,
            is_relieved=staff_number in relieved_staff_numbers, issued_ids=issued_ids)
        employee_records.append(employee_record)
        if candidate_record:
            candidate_records.append(candidate_record)

    # insert_rows() writes all rows in one batch: much faster than one INSERT per row.
    with open_database(employer_database) as employer_connection:
        employer_connection.executescript(EMPLOYEE_TABLE_SCHEMA)
        insert_rows(employer_connection, "employees", employee_records)
    insert_rows(candidate_connection, "candidates", candidate_records)

    return {"company": company["name"], "employees": total_employees, "relieved": relieved_count}


def build_employers(random_generator: random.Random) -> list[dict]:
    """Build every company's HR database and the candidate wallet."""
    config.EMPLOYER_DIR.mkdir(parents=True, exist_ok=True)
    config.CANDIDATE_DB.unlink(missing_ok=True)

    issued_ids: set[str] = set()
    employer_summaries = []
    with open_database(config.CANDIDATE_DB) as candidate_connection:
        candidate_connection.executescript(CANDIDATE_TABLE_SCHEMA)
        for company in config.COMPANIES:
            if company["employees"] == 0:
                continue        # Zyntriq is a shell company: it has no real staff database
            employer_summaries.append(
                build_one_employer(random_generator, company, candidate_connection, issued_ids))
    return employer_summaries
