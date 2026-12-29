"""
setup_connectors.py — STEP 5a: connect AuthentiQ to each approved employer.

Run after Step 3:
    python setup_connectors.py

For every APPROVED issuer (ORB, VLX, ECV):
    1. Create a random API key (once; reused on later runs).
       - The employer keeps only a SHA-256 HASH of it, like a stored password.
       - AuthentiQ keeps the key itself in its secrets file, to send with each call.
    2. Register the employer's connector address in AuthentiQ's database.
Zyntriq is not approved, so it gets no connector.
It also creates AuthentiQ's consent-token signing key (Step 6) and publishes its
PUBLIC half, which every employer's connector uses to check consent tokens.
"""
import secrets

import config
from authentiq.consent_tokens import load_or_create_signing_key
from authentiq.connector_registry import load_connector_api_keys, register_connector, save_connector_api_keys
from authentiq.onboarding import can_issue_ids
from authentiq.storage import initialise_authentiq_database
from employer_node.connector_service import API_KEY_HASH_FILE, hash_api_key
from employer_node.keys import key_folder
from shared.database import open_database
from shared.files import require_file

API_KEY_BYTES = 32      # 256 bits of randomness: impossible to guess


def main():
    require_file(config.AUTHENTIQ_DB, "python onboard_issuers.py")
    initialise_authentiq_database()            # adds the employer_connectors table if missing
    api_keys = load_connector_api_keys()

    print("Step 5a: connecting AuthentiQ to each approved employer ...")
    with open_database(config.AUTHENTIQ_DB) as connection:
        for company in config.COMPANIES:
            company_code = company["code"]
            if not can_issue_ids(connection, company_code):
                print(f"   {company['name']:<12} not approved -> no connector")
                continue

            key_hash_path = key_folder(company_code) / API_KEY_HASH_FILE
            if company_code not in api_keys or not key_hash_path.exists():
                api_keys[company_code] = secrets.token_urlsafe(API_KEY_BYTES)
                key_hash_path.parent.mkdir(parents=True, exist_ok=True)
                key_hash_path.write_text(hash_api_key(api_keys[company_code]))
                key_status = "new API key created"
            else:
                key_status = "existing API key kept"

            base_url = register_connector(connection, company_code)
            print(f"   {company['name']:<12} {base_url}  ({key_status})")

    save_connector_api_keys(api_keys)
    load_or_create_signing_key()
    print(f"   consent-token public key published: {config.CONSENT_PUBLIC_KEY_FILE.relative_to(config.BASE_DIR)}")
    print("\nNext: python check_connectors.py   (or start the APIs: python run_employer_nodes.py)")


if __name__ == "__main__":
    main()
