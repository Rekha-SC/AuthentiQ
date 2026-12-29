"""
run_verification_demo.py — STEP 7 of the POC: run the 50 demo cases end to end.

Run after Step 6:
    python run_verification_demo.py

What happens:
    1. Fresh consents are prepared (simulate_consents.py), because a consent can be used only once.
    2. The three employer APIs are started as REAL web servers (or reused if already running).
    3. Each demo case is verified over real HTTP, exactly as HR would run it.
    4. Results go to data/demo/verification_results.csv, with a summary of accuracy and timing.
"""
import statistics

import config
import simulate_consents
from authentiq.employer_client import EmployerConnectorClient
from authentiq.verification import verify_letter
from run_employer_nodes import employer_node_servers
from shared.clock import now_utc
from shared.database import fetch_all, open_database
from shared.files import read_csv, write_csv
from shared.servers import start_servers, stop_servers

EXPECTED_VERDICT = {"genuine": "verified", "tampered": "mismatch", "fakeco": "no_record",
                    "declined": "blocked", "expired": "blocked"}
RESULT_COLUMNS = ["case_id", "scenario", "authentiq_id", "expected_verdict", "verdict", "is_correct",
                  "edited_field", "mismatched_fields", "duration_ms", "message"]
UNREGISTERED_PAN = "KMNPX1234Z"           # Zyntriq "candidates" have no record anywhere


def is_correct(case: dict, report) -> bool:
    if report.verdict != EXPECTED_VERDICT[case["scenario"]]:
        return False
    return case["scenario"] != "tampered" or report.mismatched_fields == [case["edited_field"]]


def print_summary(results: list[dict]) -> None:
    print("\nResults by scenario:")
    for scenario, expected in EXPECTED_VERDICT.items():
        rows = [row for row in results if row["scenario"] == scenario]
        print(f"   {scenario:<9} expected {expected:<10} {sum(row['is_correct'] for row in rows):>2}/{len(rows)} correct")

    # Tamper detection, measured on the 40 letters that reached the field comparison.
    compared = [row for row in results if row["scenario"] in ("genuine", "tampered")]
    true_positives = sum(row["scenario"] == "tampered" and row["verdict"] == "mismatch" for row in compared)
    false_positives = sum(row["scenario"] == "genuine" and row["verdict"] == "mismatch" for row in compared)
    false_negatives = sum(row["scenario"] == "tampered" and row["verdict"] != "mismatch" for row in compared)
    precision = true_positives / max(true_positives + false_positives, 1)
    recall = true_positives / max(true_positives + false_negatives, 1)
    right_field = sum(row["scenario"] == "tampered" and row["is_correct"] for row in compared)
    print(f"\nTamper detection: precision {precision:.0%}, recall {recall:.0%}, "
          f"exact field named {right_field}/{sum(row['scenario'] == 'tampered' for row in compared)}")

    durations = [row["duration_ms"] for row in compared]
    print(f"System check time (40 full checks): median {statistics.median(durations):.0f} ms, "
          f"slowest {max(durations)} ms, target under {config.VERIFICATION_TARGET_MS} ms")
    print(f"\n{sum(row['is_correct'] for row in results)}/{len(results)} demo cases gave the expected result.")


def main():
    simulate_consents.main(show_next_step=False)     # fresh, unused consents for every run
    started_processes = start_servers(employer_node_servers())      # reuses any API already running
    pans = {row["authentiq_id"]: row["pan"] for row in fetch_all(config.CANDIDATE_DB, "SELECT authentiq_id, pan FROM candidates")}
    clients = {company_code: EmployerConnectorClient(company_code) for company_code in config.CONNECTOR_PORTS}
    results = []
    print("\nStep 7: verifying the 50 demo cases over real HTTP ...")
    try:
        with open_database(config.AUTHENTIQ_DB) as connection:
            for case in read_csv(config.DEMO_CASES_FILE):
                report = verify_letter(
                    connection, case["authentiq_id"], case["consent_id"] or None, case["requesting_employer"],
                    pans.get(case["authentiq_id"], UNREGISTERED_PAN),
                    config.DATA_DIR / case["letter_path"] if case["letter_path"] else None,
                    clients.get, now_utc())
                results.append({**case, "expected_verdict": EXPECTED_VERDICT[case["scenario"]],
                                "verdict": report.verdict, "is_correct": is_correct(case, report),
                                "mismatched_fields": ",".join(report.mismatched_fields),
                                "duration_ms": report.duration_ms, "message": report.message})
    finally:
        stop_servers(started_processes)

    write_csv(config.VERIFICATION_RESULTS_FILE, results, RESULT_COLUMNS)
    for row in results[::10]:
        print(f"   {row['case_id']}  {row['scenario']:<9} {row['duration_ms']:>4} ms  {row['message']}")
    print_summary(results)
    print(f"Details: {config.VERIFICATION_RESULTS_FILE.relative_to(config.BASE_DIR)}.  Next: python check_verification.py")


if __name__ == "__main__":         # required on Windows: the employer APIs run as separate processes
    main()
