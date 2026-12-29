"""
presentation.py — turns AuthentiQ's answers into what the screens show.

Plain functions with no Streamlit and no HTML in them, so the rules (which colour a verdict gets,
what a column holds, how a time is shown) are tested by check_portal.py without a browser.
portal/components.py turns their results into HTML; portal_app.py places them on the page.

Tones name the colour family of a label: good (green), bad (red), warn (amber), info (teal),
muted (grey), gold (brand). theme.css styles each one.
"""
import csv
import io
import re
import statistics
from collections import Counter
from datetime import timedelta, timezone

from authentiq.notifications import mask_phone
from shared.clock import from_text

INDIA_TIME = timezone(timedelta(hours=5, minutes=30), "IST")

# verdict -> (tone, heading)
VERDICT_DISPLAY = {
    "verified": ("good", "Verified"),
    "mismatch": ("bad", "Mismatch"),
    "identity_mismatch": ("bad", "Identity mismatch"),
    "wrong_letter": ("bad", "Wrong letter"),
    "integrity_failure": ("bad", "Integrity failure"),
    "no_record": ("warn", "No verifiable employment record"),
    "blocked": ("warn", "Check blocked"),
    "unreadable_letter": ("warn", "Letter could not be read"),
    "employer_unavailable": ("info", "Employer system unavailable"),
}
TRUST_LEVEL_TEXT = {"A": "A: verified on MCA, GST and EPFO", "B": "B: verified on MCA or GST",
                    "C": "C: small business, manually reviewed"}
# consent status -> (label, tone)
STATUS_DISPLAY = {"pending": ("Waiting for candidate", "warn"), "approved": ("Approved, ready to verify", "info"),
                  "used": ("Verified", "good"), "declined": ("Declined", "muted"), "expired": ("Expired", "muted"),
                  "withdrawn": ("Withdrawn", "muted")}
FIELD_RESULT_TEXT = {"match": "Matches", "mismatch": "Does not match"}
OTP_IN_MESSAGE = re.compile(r"OTP is (\d{6})")         # the wording notifications.py uses


def ist(timestamp: str | None) -> str:
    """'2026-12-10T14:12:00+00:00' (stored in UTC) -> '10 Dec, 19:42' (shown in Indian time)."""
    return from_text(timestamp).astimezone(INDIA_TIME).strftime("%d %b, %H:%M") if timestamp else ""


def verdict_heading(report: dict) -> tuple[str, str, str]:
    """(tone, headline, explanation) for the result's hero. Most messages already start with their heading
    ("Verified: every field ..."), so the heading is shown once, never twice."""
    tone, heading = VERDICT_DISPLAY.get(report["verdict"], ("info", report["verdict"].replace("_", " ").capitalize()))
    message = report["message"]
    if message.startswith(heading + ":"):
        message = message[len(heading) + 1:].lstrip()
    mismatched = [row["label"] for row in report["field_results"] if row["result"] == "mismatch"]
    if report["verdict"] == "mismatch" and mismatched:
        heading = f"{' and '.join(mismatched)} {'does' if len(mismatched) == 1 else 'do'} not match"
    elif report["verdict"] == "verified":
        heading = "Every field matches"
    return tone, heading, message


def verdict_box(report: dict) -> tuple[str, str]:
    """(tone, one-line text) for compact places such as the downloaded report."""
    tone, heading, message = verdict_heading(report)
    return tone, f"{heading}: {message}"


def match_summary(report: dict) -> tuple[int, int]:
    """(fields matching, fields checked)."""
    results = report["field_results"]
    return sum(row["result"] == "match" for row in results), len(results)


def field_rows(report: dict) -> list[dict]:
    """One row per field. HR sees what the LETTER says and whether it matches; never the original value."""
    return [{"Field": row["label"], "On the letter": row["letter_value"], "Result": FIELD_RESULT_TEXT[row["result"]]}
            for row in report["field_results"]]


def signature_text(report: dict) -> str | None:
    signatures = report.get("signatures")
    if not signatures:
        return None
    if all(signatures.values()):
        return "RSA + ML-DSA valid"
    return "Signature INVALID: " + ", ".join(name.replace("_", "-") for name, valid in signatures.items() if not valid)


def consent_rows(consents: list[dict]) -> list[dict]:
    """HR's request table: status and times only. No phone or email: HR typed them once, and that is all."""
    return [{"consent_id": consent["consent_id"], "authentiq_id": consent["authentiq_id"],
             "hiring_reference": consent["hiring_reference"], "status": STATUS_DISPLAY.get(consent["status"],
                                                                                           (consent["status"], "muted")),
             "requested": ist(consent["created_at"]),
             "answer_by": ist(consent["respond_by"]) if consent["status"] == "pending" else ""} for consent in consents]


def consent_counts(consents: list[dict]) -> dict[str, int]:
    statuses = Counter(consent["status"] for consent in consents)
    return {"waiting": statuses["pending"], "approved": statuses["approved"], "verified": statuses["used"],
            "closed": statuses["declined"] + statuses["expired"] + statuses["withdrawn"]}


def approved_consents(consents: list[dict]) -> dict[str, str]:
    """{consent_id: label} for the verify screen's drop-down: only consents that can be used now."""
    return {consent["consent_id"]: f"{consent['consent_id']}  ·  {consent['authentiq_id']}  ·  {consent['hiring_reference']}"
            for consent in consents if consent["status"] == "approved"}


def check_progress(consent: dict | None, report: dict) -> list[tuple[str, str, str]]:
    """The 4 steps above a result: (label, detail, state) with state done / bad / todo."""
    verdict_tone, heading = VERDICT_DISPLAY.get(report["verdict"], ("info", report["verdict"]))
    consent = consent or {}
    return [("Consent requested", ist(consent.get("created_at")), "done"),
            ("Approved by OTP", ist(consent.get("decided_at")), "done"),
            ("Letter checked", f"{report['duration_ms']} ms", "done"),
            (heading if report["verdict"] != "mismatch" else "Mismatch found",
             "Review below" if verdict_tone != "good" else "No action needed", "done" if verdict_tone == "good" else "bad")]


def scan_rows(scans: list[dict], search: str = "", verdict_filter: str = "All") -> list[dict]:
    """HR's scan history, filtered by a search text (ID or scan ID) and a verdict group."""
    search = search.strip().upper()
    groups = {"Verified": {"verified"}, "Mismatch": {"mismatch"}}
    return [scan for scan in scans
            if (not search or search in scan["authentiq_id"] or search in scan["scan_id"])
            and (verdict_filter == "All" or scan["verdict"] in groups.get(verdict_filter, set())
                 or (verdict_filter == "Other" and scan["verdict"] not in {"verified", "mismatch"}))]


def scan_stats(scans: list[dict]) -> dict:
    verdicts = Counter(scan["verdict"] for scan in scans)
    mismatched = Counter(field for scan in scans for field in scan["mismatched_fields"])
    return {"checks": len(scans), "verified": verdicts["verified"], "mismatch": verdicts["mismatch"],
            "verified_share": round(100 * verdicts["verified"] / len(scans)) if scans else 0,
            "most_common_mismatch": mismatched.most_common(1)[0][0] if mismatched else None,
            "median_ms": round(statistics.median(scan["duration_ms"] for scan in scans)) if scans else None}


def scans_csv(scans: list[dict]) -> str:
    """Export of the scan history. Same columns as the screen; still no letter values."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)                  # quotes any value with a comma or quote in it
    writer.writerow(["scan_id", "checked_at_ist", "authentiq_id", "issuer", "trust_level", "verdict",
                     "fields_not_matching", "duration_ms"])
    writer.writerows([scan["scan_id"], ist(scan["checked_at"]), scan["authentiq_id"], scan["issuer"] or "",
                      scan["issuer_trust_level"] or "", scan["verdict"], "; ".join(scan["mismatched_fields"]),
                      scan["duration_ms"]] for scan in scans)
    return buffer.getvalue()


def report_download_text(report: dict, company_name: str) -> str:
    """The result as a plain-text file HR can attach to the hiring record."""
    _, summary = verdict_box(report)
    matching, checked = match_summary(report)
    lines = [f"AuthentiQ verification report for {company_name}", "=" * 48,
             f"Scan ID:      {report['scan_id']}", f"AuthentiQ ID: {report['authentiq_id']}",
             f"Result:       {summary}", f"Fields:       {matching} of {checked} match",
             f"Issuer trust: {TRUST_LEVEL_TEXT.get(report['issuer_trust_level'], 'not registered')}",
             f"Signatures:   {signature_text(report) or '-'}", "", "Field by field (values as printed on the letter):"]
    lines += [f"  {row['Field']:<16} {row['Result']:<15} {row['On the letter']}" for row in field_rows(report)]
    if report.get("hr_report"):
        lines += ["", "Report for HR:", report["hr_report"]["text"]]
    lines += ["", "AuthentiQ never holds the employer's values; it proves only whether the letter matches the signed record."]
    return "\n".join(lines) + "\n"


def split_report(text: str) -> tuple[str, list[str]]:
    """'Summary ... Next steps:\\n- a\\n- b' -> ('Summary ...', ['a', 'b']), so the steps can be shown as cards."""
    summary, _, steps = text.partition("Next steps:")
    return summary.strip(), [line.strip()[2:] for line in steps.splitlines() if line.strip().startswith("- ")]


def demo_phone_messages(outbox: list[dict], limit: int = 4) -> list[dict]:
    """DEMO ONLY: the mock SMS gateway's latest texts, standing in for the candidate's phone. Newest first.
    The OTP is picked out by its own wording, so digits inside an ID or a link are never mistaken for it."""
    return [{"sent": ist(message["sent_at"]), "to": mask_phone(message["recipient"]), "text": message["text"],
             "code": code_match.group(1) if (code_match := OTP_IN_MESSAGE.search(message["text"])) else None}
            for message in reversed(outbox) if message["channel"] == "sms"][:limit]


def forensics_caption(forensics: dict) -> str:
    """One line under the heatmap: which model, how sure, which lines it marks."""
    marked = [region["field"] for region in forensics["regions"] if region["field"]]
    verdict = "looks edited" if forensics["is_suspicious"] else "shows no clear edit"
    lines = f"; marks the {', '.join(marked)} line{'s' if len(marked) > 1 else ''}" if marked else ""
    return (f"{forensics['method']}: page {verdict} (score {forensics['page_score']:.2f}, "
            f"threshold {forensics['threshold']:.2f}){lines}. Supporting evidence; the field check decides.")


def report_source_caption(hr_report: dict) -> str:
    if hr_report["source"] == "llm":
        return f"Written by {hr_report['model']} · checked before showing"
    return "Standard report (" + "; ".join(hr_report["problems"]) + ")"
