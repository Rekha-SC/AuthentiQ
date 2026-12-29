"""
show_portal_examples.py — STEP 9 helper: what to type into the portal when you try it.

    python show_portal_examples.py

Prints candidates relieved by ORB (so log in as VLX or ECV to verify them), with each one's
AuthentiQ ID, PAN, their genuine letter and a forged copy of it. In real life HR gets the
ID and PAN from the candidate; here they come from the simulated candidate wallet.
"""
import config
from shared.database import fetch_all
from shared.files import read_csv, require_file

EXAMPLE_COUNT = 3


def main():
    require_file(config.TAMPERED_MANIFEST, "python make_tampered_letters.py")
    forged_cases = {}                                     # one forged letter per candidate, first few only
    for case in read_csv(config.TAMPERED_MANIFEST):
        if case["company_code"] == "ORB" and len(forged_cases) < EXAMPLE_COUNT:
            forged_cases.setdefault(case["authentiq_id"], case)
    candidates = fetch_all(config.CANDIDATE_DB, f"SELECT authentiq_id, name, pan, phone FROM candidates "
                                                f"WHERE authentiq_id IN ({', '.join('?' * len(forged_cases))})",
                           tuple(forged_cases))
    print("Log in as hr@vlx.example.com (password in data/authentiq_secrets/demo_hr_accounts.json)\n")
    for candidate in candidates:
        forged = forged_cases[candidate["authentiq_id"]]
        genuine_letter = config.GENUINE_DOCUMENTS_DIR / "ORB" / f"{forged['source_document_id']}.pdf"
        print(candidate["name"])
        print(f"   AuthentiQ ID   {candidate['authentiq_id']}")
        print(f"   PAN            {candidate['pan']}")
        print(f"   Mobile         {candidate['phone']}")
        print(f"   Genuine letter {genuine_letter.relative_to(config.BASE_DIR)}")
        print(f"   Forged letter  {(config.DATA_DIR / forged['file_path']).relative_to(config.BASE_DIR)}"
              f"   ({forged['edited_field']}: '{forged['original_value']}' -> '{forged['tampered_value']}')\n")


if __name__ == "__main__":
    main()
