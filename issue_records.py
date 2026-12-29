"""
issue_records.py — STEP 3 of the POC: issuance.

Run after Steps 1 and 2:
    pip install cryptography dilithium-py reportlab
    python issue_records.py

For every APPROVED company (ORB, VLX, ECV):
    1. Create (or load) its hybrid signing keys: RSA + ML-DSA.
    2. Register its PUBLIC keys with AuthentiQ (refused unless approved in Step 2).
    3. Seal every relieved employee's record: field hashes + both signatures,
       stored in the company's own database (table issued_records).
    4. Print the genuine letters: relieving letter, experience letter, final payslip.
Zyntriq also tries to register a key, and AuthentiQ refuses it.

Signing 500 records with ML-DSA in pure Python takes about a minute.
"""
import time

import config
from authentiq.key_registry import IssuerNotApprovedError, register_public_key
from authentiq.onboarding import can_issue_ids
from authentiq.storage import initialise_authentiq_database
from employer_node.issuance import issue_records_for_company
from employer_node.keys import load_or_create_key_pair
from employer_node.letters import render_letters_for_company, write_manifest
from shared.database import open_database
from shared.files import require_file
from shared.signatures import generate_key_pair


def is_approved(company_code: str) -> bool:
    with open_database(config.AUTHENTIQ_DB) as connection:
        return can_issue_ids(connection, company_code)


def show_refused_registration(company: dict) -> None:
    """A company that is not approved makes its own keys and tries to register them."""
    self_made_key_pair = generate_key_pair(key_id=f"{company['code']}-K1")
    with open_database(config.AUTHENTIQ_DB) as connection:
        try:
            register_public_key(connection, company["code"], self_made_key_pair.public_part())
        except IssuerNotApprovedError as refusal:
            # Caught INSIDE the "with" block, so the refusal's audit-log entry is still saved.
            print(f"   {company['name']:<12} key registration REFUSED: {refusal}")


def issue_for_company(company: dict) -> list[dict]:
    company_code = company["code"]
    print(f"\n   {company['name']}")

    key_pair, was_newly_created = load_or_create_key_pair(company_code)
    print(f"      key {key_pair.key_id}: {'created' if was_newly_created else 'loaded from disk'}")

    with open_database(config.AUTHENTIQ_DB) as connection:
        register_public_key(connection, company_code, key_pair.public_part())
    print("      public key registered with AuthentiQ")

    issue_records_for_company(company_code, key_pair)
    return render_letters_for_company(company)


def main():
    require_file(config.AUTHENTIQ_DB, "python onboard_issuers.py")
    initialise_authentiq_database()          # adds the issuer_keys table if it is not there yet
    start_time = time.perf_counter()

    print("Step 3: sealing records and printing letters for approved issuers ...")
    all_manifest_rows = []
    for company in config.COMPANIES:
        if is_approved(company["code"]):
            all_manifest_rows += issue_for_company(company)
        else:
            print()
            show_refused_registration(company)

    write_manifest(all_manifest_rows)
    elapsed_seconds = time.perf_counter() - start_time
    print(f"\nDone in {elapsed_seconds:.0f} seconds: {len(all_manifest_rows)} letters, "
          f"manifest at {config.DOCUMENT_MANIFEST.relative_to(config.BASE_DIR)}")
    print("Next: run  python check_issuance.py  to confirm the results.")


if __name__ == "__main__":
    main()
