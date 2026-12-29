"""
pick_demo_candidates.py — print two ready-to-use people for an end-to-end portal demo.

    python pick_demo_candidates.py              people from Veloxa (VLX) and Eccentrova (ECV)
    python pick_demo_candidates.py ORB ECV      choose the two companies yourself

Every relieving letter has a genuine copy and a forged twin, so:
Person 1 -> upload the GENUINE letter -> expect MATCHED.
Person 2 -> upload the FORGED letter  -> expect MISMATCH (the script says which field was changed).

Pick companies that are NOT your own: log in as ORB HR, test people from VLX and ECV.
Everything is read from your own data folder, so the IDs always exist on this laptop.
"""

import csv
import sqlite3
import sys
from contextlib import closing

import config

DOCUMENTS_FOLDER = config.DATA_DIR / "documents"


def forged_relieving_letters() -> dict[str, dict]:
    """AuthentiQ ID -> row of manifest_tampered.csv, for forged relieving (REL) letters."""
    with open(DOCUMENTS_FOLDER / "manifest_tampered.csv", newline="", encoding="utf-8") as manifest_file:
        return {row["authentiq_id"]: row for row in csv.DictReader(manifest_file) if row["document_type"] == "REL"}


def first_candidate(connection, company_code: str, forged_letters: dict):
    """First person of this company who has both a genuine and a forged relieving letter on disk."""
    for candidate in connection.execute("SELECT * FROM candidates WHERE company_code = ? ORDER BY authentiq_id",
                                        (company_code,)):
        genuine_letter = DOCUMENTS_FOLDER / "genuine" / company_code / f"{candidate['authentiq_id']}-REL.pdf"
        if genuine_letter.exists() and candidate["authentiq_id"] in forged_letters:
            return candidate
    sys.exit(f"No suitable candidate found for {company_code}. Run python rebuild_all.py first.")


def print_person(title: str, candidate, hiring_reference: str, letter_path, expected_result: str) -> None:
    print(f"\n{title}")
    print(f"  Name               {candidate['name']}")
    print(f"  AuthentiQ ID       {candidate['authentiq_id']}")
    print(f"  Hiring reference   {hiring_reference}   (any text, new one for each request)")
    print(f"  Mobile             {candidate['phone']}")
    print(f"  Email              {candidate['email']}")
    print(f"  PAN (Verify page)  {candidate['pan']}")
    print(f"  Upload this letter {letter_path}")
    print(f"  Expected result    {expected_result}")


def main() -> None:
    matched_company, mismatch_company = (sys.argv[1:3] if len(sys.argv) >= 3 else ("VLX", "ECV"))
    forged_letters = forged_relieving_letters()
    with closing(sqlite3.connect(config.CANDIDATE_DB)) as connection:
        connection.row_factory = sqlite3.Row
        matched_person = first_candidate(connection, matched_company.upper(), forged_letters)
        mismatch_person = first_candidate(connection, mismatch_company.upper(), forged_letters)

    genuine_letter = DOCUMENTS_FOLDER / "genuine" / matched_company.upper() / f"{matched_person['authentiq_id']}-REL.pdf"
    forgery = forged_letters[mismatch_person["authentiq_id"]]
    forged_letter = config.DATA_DIR / forgery["file_path"]

    print("Log in as HR of a company NOT listed below (for example hr@orb.example.com).")
    print_person("PERSON 1  -> MATCHED", matched_person, "OFFER-201", genuine_letter,
                 "Verified: every field matches")
    print_person("PERSON 2  -> MISMATCH", mismatch_person, "OFFER-202", forged_letter,
                 f"Mismatch on {forgery['edited_field'].replace('_', ' ')} "
                 f"('{forgery['original_value']}' was changed to '{forgery['tampered_value']}')")


if __name__ == "__main__":
    main()
