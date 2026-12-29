"""
generate_data.py — STEP 1 of the POC: create all synthetic data.

Run from the project folder:
    python generate_data.py

It creates, inside the data/ folder:
    gov_registry.db           mock MCA / GST / EPFO / Udyam tables
    issuer_applications.json  the numbers each company submits at onboarding
    employers/ORB.db          Orbitron Global Services' own HR database  (500 staff, 250 relieved)
    employers/VLX.db          Veloxa Technologies' own HR database  (300 staff, 200 relieved)
    employers/ECV.db          Eccentrova Solutions' HR database   (50 staff, 50 relieved)
    candidate_wallet.db       what each relieved candidate knows (for the demo)

Running it again rebuilds everything from scratch, and because of the fixed
random seed in config.py, you get exactly the same data every time.
"""
import random

import config
from data_gen.employers import build_employers
from data_gen.registry import build_registry


def print_applications(applications):
    """Show which registration numbers each company typed into its form."""
    for application in applications:
        submitted_fields = [field_name for field_name in config.REGISTRY_NUMBER_FIELDS.values() if application[field_name]]
        print(f"   {application['company_name']:<12} submitted: {', '.join(submitted_fields) or 'nothing'}")


def print_employer_summaries(employer_summaries):
    for summary in employer_summaries:
        print(f"   {summary['company']:<12} {summary['employees']:>4} employees, "
              f"{summary['relieved']:>4} relieved (AuthentiQ IDs issued)")


def main():
    # One random generator, seeded once, passed to every builder.
    # Same seed -> same sequence of random numbers -> same data.
    random_generator = random.Random(config.RANDOM_SEED)

    print("Step 1a: building the mock government registry ...")
    print_applications(build_registry(random_generator))

    print("Step 1b: building one HR database per employer ...")
    print_employer_summaries(build_employers(random_generator))

    print(f"\nDone. Files are in: {config.DATA_DIR}")
    print("Next: run  python check_data.py  to confirm the data is correct.")


if __name__ == "__main__":
    main()
