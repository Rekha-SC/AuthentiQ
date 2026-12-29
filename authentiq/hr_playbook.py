"""
hr_playbook.py — what HR should do next, for each kind of result. The "retrieval" part of the Gen AI report.

The LLM is not trusted to invent HR policy. Instead, the matching entries from this playbook are
RETRIEVED (by verdict, and by which fields did not match) and given to it as the only advice it may use.
Changing the advice means editing this list, not retraining or re-prompting anything.
"""
PLAYBOOK = [
    {"verdict": "verified", "advice": "The letter matches the record the old employer signed at relieving; no further "
                                      "employment check is needed for these fields."},
    {"verdict": "verified", "advice": "Keep the scan ID in the hiring file as evidence that the check was done."},
    {"verdict": "mismatch", "advice": "A mismatch is a reason to ask, not proof of fraud on its own: ask the candidate "
                                      "to explain and to share the letter exactly as they received it."},
    {"verdict": "mismatch", "advice": "Do not tell the candidate which value is expected: AuthentiQ only proves "
                                      "whether the letter matches the signed record; it never sees the record itself."},
    {"verdict": "mismatch", "field": "ctc_lpa", "advice": "For a CTC mismatch, ask for payslips or Form 16 issued by "
                                                          "the old employer."},
    {"verdict": "mismatch", "field": "joining_date", "advice": "For a date mismatch, the candidate's EPFO service "
                                                               "history (UAN passbook) shows the months of service."},
    {"verdict": "mismatch", "field": "relieving_date", "advice": "For a date mismatch, the candidate's EPFO service "
                                                                "history (UAN passbook) shows the months of service."},
    {"verdict": "mismatch", "field": "designation", "advice": "For a designation mismatch, ask the candidate about "
                                                              "their role; with their consent, confirm with the old "
                                                              "employer's HR."},
    {"verdict": "mismatch", "field": "exit_status", "advice": "For an exit status mismatch, confirm the reason for "
                                                              "leaving with the old employer's HR, with the "
                                                              "candidate's consent."},
    {"verdict": "mismatch", "field": "name", "advice": "For a name mismatch, check for a spelling difference against "
                                                       "the candidate's PAN card before drawing any conclusion."},
    {"verdict": "identity_mismatch", "advice": "The PAN does not belong to the holder of this AuthentiQ ID. Confirm "
                                               "the PAN with the candidate in person before going further."},
    {"verdict": "wrong_letter", "advice": "The letter belongs to a different AuthentiQ ID. Ask the candidate for "
                                          "their own letter."},
    {"verdict": "integrity_failure", "advice": "The old employer's stored record no longer matches its own "
                                               "signature. Report the scan ID to AuthentiQ and do not rely on it."},
    {"verdict": "no_record", "advice": "The issuing employer is not registered with AuthentiQ. Use your usual "
                                       "background check for this employer."},
    {"verdict": "blocked", "advice": "The check needs an approved, unused consent. Ask the candidate to approve a "
                                     "new request."},
    {"verdict": "unreadable_letter", "advice": "Ask the candidate for the original PDF, not a scan or a photo."},
    {"verdict": "employer_unavailable", "advice": "Try again later. An unreachable employer is not a sign of fraud."},
    {"verdict": "mismatch", "needs": "forensics", "advice": "The heatmap is supporting evidence that shows where to "
                                                            "look; the field check is the deciding result."},
]


def retrieve_advice(verdict: str, mismatched_fields: list[str], has_forensics: bool) -> list[str]:
    """Every entry for this verdict whose field (if any) did not match, without repeating the same advice."""
    advice = []
    for entry in PLAYBOOK:
        field_applies = "field" not in entry or entry["field"] in mismatched_fields
        forensics_applies = entry.get("needs") != "forensics" or has_forensics
        if entry["verdict"] == verdict and field_applies and forensics_applies and entry["advice"] not in advice:
            advice.append(entry["advice"])
    return advice
