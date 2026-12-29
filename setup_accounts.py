"""
setup_accounts.py — STEP 8a: HR login accounts for the employers who verify candidates.

Run after Step 6:
    python setup_accounts.py

Creates one HR account per employer (ORB, VLX, ECV) with a random password,
and AuthentiQ's access-token signing key. The demo logins are saved to
data/authentiq_secrets/demo_hr_accounts.json, so you can log in in Step 9.
In a real product each HR user would choose their own password; it would never
be written to a file. Existing accounts are kept on later runs.
"""
import json
import secrets

import config
from authentiq.accounts import create_account
from authentiq.storage import initialise_authentiq_database
from authentiq.tokens import access_signing_key
from shared.database import open_database
from shared.files import require_file


def main():
    require_file(config.AUTHENTIQ_DB, "python onboard_issuers.py")
    initialise_authentiq_database()
    access_signing_key()
    demo_logins = json.loads(config.HR_ACCOUNTS_FILE.read_text()) if config.HR_ACCOUNTS_FILE.exists() else {}

    print("Step 8a: HR accounts for verifying employers ...")
    with open_database(config.AUTHENTIQ_DB) as connection:
        for company_code in config.CONNECTOR_PORTS:
            email = f"hr@{company_code.lower()}.example.com"
            exists = connection.execute("SELECT 1 FROM employer_accounts WHERE email = ?", (email,)).fetchone()
            if exists and email in demo_logins:
                print(f"   {email:<26} kept")
                continue
            if exists:          # an old account whose demo password was lost: replace it
                connection.execute("DELETE FROM employer_accounts WHERE email = ?", (email,))
            password = secrets.token_urlsafe(12)
            create_account(connection, email, company_code, password)
            demo_logins[email] = {"company_code": company_code, "password": password}
            print(f"   {email:<26} created")

    config.HR_ACCOUNTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    config.HR_ACCOUNTS_FILE.write_text(json.dumps(demo_logins, indent=2))
    print(f"\nDemo logins saved to {config.HR_ACCOUNTS_FILE.relative_to(config.BASE_DIR)}")
    print("Next: python check_security.py   (or start everything: python run_platform.py)")


if __name__ == "__main__":
    main()
