"""
onboard_issuers.py — STEP 2 of the POC: issuer onboarding.

Run after Step 1:
    python onboard_issuers.py

What it does:
    1. Creates AuthentiQ's own database (data/authentiq.db) if it does not exist.
    2. Reads every company's onboarding application.
    3. Checks each submitted number against the government registry
       (right format? registered? registered to THIS company's name?).
    4. Assigns trust Level A / B / C, or rejects the company.
    5. Simulates the admin's manual review of Level C companies.
    6. Saves every decision and writes each action to the audit log.
"""
import config
from authentiq.onboarding import approve_after_manual_review, evaluate_application, load_applications, save_decision
from authentiq.registry_client import MockRegistryClient
from authentiq.storage import initialise_authentiq_database
from shared.database import open_database

# In the real product an admin checks a Level C company's licence documents by hand
# and clicks "approve". Here we simulate that decision for the demo.
SIMULATED_MANUAL_REVIEWS = {
    "ECV": {"reviewer": "AuthentiQ admin", "note": "Udyam certificate and Shops & Establishments licence checked"},
}


def print_decision(decision) -> None:
    level_text = decision.trust_level.value if decision.trust_level else "-"
    print(f"\n   {decision.company_name:<12} Level {level_text:<2} {decision.status.value}")
    for reason in decision.reasons:
        print(f"      - {reason}")


def main():
    initialise_authentiq_database()
    registry_client = MockRegistryClient()

    with open_database(config.AUTHENTIQ_DB) as connection:
        print("Step 2a: checking every application against the government registry ...")
        for application in load_applications():
            decision = evaluate_application(application, registry_client)
            save_decision(connection, decision, application)
            print_decision(decision)

        print("\nStep 2b: manual review of Level C issuers ...")
        for company_code, review in SIMULATED_MANUAL_REVIEWS.items():
            approve_after_manual_review(connection, company_code, review["reviewer"], review["note"])
            print(f"   {company_code}: approved by {review['reviewer']} ({review['note']})")

        print("\nFinal issuer list:")
        for issuer_row in connection.execute("SELECT company_name, trust_level, status FROM issuers ORDER BY company_code"):
            print(f"   {issuer_row['company_name']:<12} Level {issuer_row['trust_level'] or '-':<2} {issuer_row['status']}")

    print("\nNext: run  python check_onboarding.py  to confirm the results.")


if __name__ == "__main__":
    main()
