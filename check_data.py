"""
check_data.py — proves the synthetic data is correct before we build on it.

Run after generate_data.py:
    python check_data.py

Each check prints PASS or FAIL. Why bother?
    Every later step (issuance, consent, verification, the CNN) trusts this
    data. If an ID were duplicated or a raw PAN leaked into an employer DB,
    the bug would show up much later and be hard to trace. Checking now is
    cheap.
"""
import json
import re

import config
from data_gen.fake_people import hash_pan
from shared.checks import CheckReport
from shared.database import fetch_all, fetch_value

AUTHENTIQ_ID_PATTERN = re.compile(r"^AQ-[A-Z]{3}-20\d{2}-[A-Z0-9]{8}$")
PAN_PATTERN = re.compile(r"^[A-Z]{3}P[A-Z]\d{4}[A-Z]$")
RAW_PAN_ANYWHERE = re.compile(r"\b[A-Z]{3}P[A-Z]\d{4}[A-Z]\b")

report = CheckReport()


def registries_found(application: dict) -> set[str]:
    """The registers in which the number this company submitted really exists."""
    return {registry_name for registry_name, number_field in config.REGISTRY_NUMBER_FIELDS.items()
            if application[number_field] and fetch_value(
                config.REGISTRY_DB, f"SELECT COUNT(*) FROM {registry_name} WHERE {number_field} = ?",
                (application[number_field],))}


def check_registry():
    report.section("Registry")
    applications = {application["company_code"]: application
                    for application in json.loads(config.APPLICATIONS_FILE.read_text())}
    report.check("Orbitron Global Services found in MCA, GST and EPFO (-> Level A)",
                 registries_found(applications["ORB"]) == {"mca", "gst", "epfo"})
    report.check("Veloxa Technologies found in MCA and GST, not EPFO (-> Level B)",
                 registries_found(applications["VLX"]) == {"mca", "gst"})
    report.check("Eccentrova Solutions found only in Udyam (-> Level C)", registries_found(applications["ECV"]) == {"udyam"})
    report.check("Zyntriq submitted numbers but none are in any registry (-> Rejected)",
                 applications["ZTQ"]["cin"] and registries_found(applications["ZTQ"]) == set())


def check_one_employer(company, employees) -> None:
    """All checks on one company's rows (read from the database once)."""
    company_name = company["name"]
    relieved = [employee for employee in employees if employee["authentiq_id"]]
    report.check(f"{company_name}: {len(employees)} employees, {len(relieved)} relieved",
                 len(employees) == company["employees"] and len(relieved) == company["relieved"])
    report.check(f"{company_name}: every relieving date is after the joining date",
                 all(employee["relieving_date"] > employee["joining_date"] for employee in relieved))
    report.check(f"{company_name}: active staff have no AuthentiQ ID",
                 not any(employee["authentiq_id"] for employee in employees if employee["exit_status"] == "Active"))
    all_stored_text = " ".join(str(column_value) for employee in employees for column_value in employee)
    report.check(f"{company_name}: no raw PAN stored", not RAW_PAN_ANYWHERE.search(all_stored_text))
    report.check(f"{company_name}: UAN present only if PF-registered",
                 any(employee["uan"] for employee in employees) == company["registry"]["epfo"])
    report.check(f"{company_name}: every AuthentiQ ID has the right format",
                 all(AUTHENTIQ_ID_PATTERN.match(employee["authentiq_id"]) for employee in relieved))


def check_employers_and_wallet():
    report.section("Employer databases")
    pan_hash_by_id = {}
    for company in config.COMPANIES:
        if company["employees"] == 0:
            continue
        employees = fetch_all(config.EMPLOYER_DIR / f"{company['code']}.db", "SELECT * FROM employees")
        check_one_employer(company, employees)
        pan_hash_by_id.update({employee["authentiq_id"]: employee["pan_hash"]
                               for employee in employees if employee["authentiq_id"]})

    expected_total = sum(company["relieved"] for company in config.COMPANIES)
    # pan_hash_by_id has one entry per distinct ID, so a duplicate ID would make it smaller.
    report.check("AuthentiQ IDs are unique across all companies", len(pan_hash_by_id) == expected_total)

    report.section("Candidate wallet")
    candidates = fetch_all(config.CANDIDATE_DB, "SELECT authentiq_id, pan FROM candidates")
    report.check(f"one wallet entry per relieved employee ({expected_total})", len(candidates) == expected_total)
    report.check("every PAN has the correct format", all(PAN_PATTERN.match(candidate["pan"]) for candidate in candidates))
    # Identity binding preview: hash(the candidate's PAN) must equal the employer's stored pan_hash.
    report.check(f"hash(candidate PAN) matches the employer's pan_hash for all {expected_total}",
                 all(hash_pan(candidate["pan"], config.PAN_HASH_KEY) == pan_hash_by_id.get(candidate["authentiq_id"])
                     for candidate in candidates))


def print_sample_record():
    print("\nSample record from Orbitron Global Services (what lives in the employer's own DB):")
    sample_employee = fetch_all(config.EMPLOYER_DIR / "ORB.db",
                                "SELECT * FROM employees WHERE authentiq_id IS NOT NULL LIMIT 1")[0]
    for column_name in sample_employee.keys():
        print(f"   {column_name:<15} {sample_employee[column_name]}")


if __name__ == "__main__":
    check_registry()
    check_employers_and_wallet()
    print_sample_record()
    report.finish()
