"""
consent.py — the candidate's approval for ONE verification (architecture doc, section 5).

Life of a consent request:

    HR creates request ──► pending ──(OTP correct)──► approved ──(check runs)──► used
                              │                          │
                              ├─(candidate declines)─► declined          ├─(candidate withdraws)─► withdrawn
                              └─(no answer in 72 h)──► expired           └─(30 days pass)────────► expired
                                   (HR may resend once)

Rules:
    - Reminders at 24 h and 48 h; silence is NOT consent: after 72 h it expires.
    - OTP: 6 digits, sent to phone AND email, valid 10 minutes, 5 wrong tries, 3 sends.
      Only a hash of the OTP is stored.
    - Approved consent is single-use: for this employer and this hiring only, 30 days.
    - The candidate's phone and email are kept only while the request is open,
      and erased as soon as it is closed (data minimisation, DPDP Act).
    - A request is refused if the ID's issuer is not an approved AuthentiQ issuer:
      "No verifiable employment record" (e.g. Zyntriq).

Every function takes `now`, so tests can jump 72 hours ahead instantly.
Business results are RETURNED (ConsentOutcome), not raised: a wrong OTP must
still save the attempt count, and raising would undo that save (rollback).
"""
import hashlib
import hmac
import json
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

import config
from authentiq.consent_tokens import issue_consent_token
from authentiq.notifications import mask_phone, send_message
from authentiq.onboarding import can_issue_ids
from authentiq.storage import write_audit_event
from shared.canonical import SIGNED_FIELDS
from shared.clock import from_text, to_text
from shared.document_fields import FIELD_TO_LABEL

AUTHENTIQ_ID_PATTERN = re.compile(r"^AQ-([A-Z]{3})-20\d{2}-[A-Z0-9]{8}$")
CONSENT_LINK_BASE = "https://authentiq.example/consent/"      # the candidate's consent page (Step 9)
OPEN_STATUSES = ("pending", "approved")


@dataclass
class ConsentOutcome:
    ok: bool
    message: str
    consent_id: str | None = None
    status: str | None = None
    consent_token: str | None = None


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def load_consent(connection, consent_id: str):
    return connection.execute("SELECT * FROM consents WHERE consent_id = ?", (consent_id,)).fetchone()


def hash_otp(consent_id: str, otp: str) -> str:
    """The consent ID is mixed in, so the same OTP in two requests gives different hashes."""
    return hashlib.sha256(f"{consent_id}|{otp}".encode()).hexdigest()


def employer_name(company_code: str) -> str:
    """'VLX' -> 'Veloxa Technologies' for messages the candidate reads."""
    return next((company["name"] for company in config.COMPANIES if company["code"] == company_code), company_code)


def notify_candidate(consent_row, text: str) -> None:
    """Same message by SMS and email (handles a changed phone number)."""
    if consent_row["candidate_phone"]:
        send_message("sms", consent_row["candidate_phone"], text)
    if consent_row["candidate_email"]:
        send_message("email", consent_row["candidate_email"], text)


def close_consent(connection, consent_id: str, final_status: str, now: datetime, actor: str) -> None:
    """Final state: record it and erase the candidate's contact details."""
    connection.execute(
        "UPDATE consents SET status = ?, closed_at = ?, candidate_phone = NULL, candidate_email = NULL "
        "WHERE consent_id = ?", (final_status, to_text(now), consent_id))
    write_audit_event(connection, f"consent_{final_status}", actor, consent_id, f"status={final_status}")


def refuse(message: str, consent_row=None) -> ConsentOutcome:
    return ConsentOutcome(False, message, consent_row["consent_id"] if consent_row else None,
                          consent_row["status"] if consent_row else None)


# ---------------------------------------------------------------------------
# HR side: create and resend
# ---------------------------------------------------------------------------
def create_request(connection, authentiq_id: str, requesting_employer: str, hiring_reference: str,
                   candidate_phone: str, candidate_email: str, now: datetime) -> ConsentOutcome:
    id_match = AUTHENTIQ_ID_PATTERN.match(authentiq_id or "")
    if not id_match:
        return refuse("Invalid AuthentiQ ID format")
    issuer_code = id_match.group(1)
    is_connected = connection.execute("SELECT 1 FROM employer_connectors WHERE company_code = ?",
                                      (issuer_code,)).fetchone()
    if not (can_issue_ids(connection, issuer_code) and is_connected):
        write_audit_event(connection, "consent_refused", requesting_employer, authentiq_id, "issuer not registered")
        return refuse("No verifiable employment record: the issuing employer is not registered with AuthentiQ")
    already_open = connection.execute(
        f"SELECT consent_id FROM consents WHERE authentiq_id = ? AND requesting_employer = ? "
        f"AND hiring_reference = ? AND status IN {OPEN_STATUSES}",
        (authentiq_id, requesting_employer, hiring_reference)).fetchone()
    if already_open:
        return refuse(f"A consent request for this hiring is already open ({already_open['consent_id']})")

    consent_id = "CN-" + uuid.uuid4().hex[:12].upper()
    connection.execute(
        "INSERT INTO consents (consent_id, authentiq_id, issuer_code, requesting_employer, hiring_reference, purpose, "
        "fields_requested, status, candidate_phone, candidate_email, created_at, respond_by) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?)",
        (consent_id, authentiq_id, issuer_code, requesting_employer, hiring_reference,
         "Employment verification for a job offer", json.dumps(SIGNED_FIELDS), candidate_phone, candidate_email,
         to_text(now), to_text(now + timedelta(hours=config.CONSENT_GRACE_HOURS))))
    write_audit_event(connection, "consent_requested", requesting_employer, consent_id, authentiq_id)
    notify_candidate(load_consent(connection, consent_id),
                     f"{employer_name(requesting_employer)} asks to verify your employment record ({authentiq_id}) for offer "
                     f"{hiring_reference}. Review and approve within {config.CONSENT_GRACE_HOURS} hours: "
                     f"{CONSENT_LINK_BASE}{consent_id}")
    return ConsentOutcome(True, "Consent request sent to the candidate", consent_id, "pending")


def resend_request(connection, consent_id: str, candidate_phone: str, candidate_email: str,
                   now: datetime) -> ConsentOutcome:
    """HR may resend an EXPIRED, never-answered request once. Contacts are given again,
    because they were erased when the request expired."""
    consent_row = load_consent(connection, consent_id)
    if consent_row is None or consent_row["status"] != "expired" or consent_row["decided_at"]:
        return refuse("Only an expired, unanswered request can be resent", consent_row)
    if consent_row["resend_count"] >= config.CONSENT_MAX_RESENDS:
        return refuse("This request was already resent once", consent_row)
    connection.execute(
        "UPDATE consents SET status = 'pending', candidate_phone = ?, candidate_email = ?, respond_by = ?, "
        "reminders_sent = 0, resend_count = resend_count + 1, closed_at = NULL WHERE consent_id = ?",
        (candidate_phone, candidate_email, to_text(now + timedelta(hours=config.CONSENT_GRACE_HOURS)), consent_id))
    write_audit_event(connection, "consent_resent", consent_row["requesting_employer"], consent_id, "resent once")
    notify_candidate(load_consent(connection, consent_id),
                     f"Reminder: {employer_name(consent_row['requesting_employer'])} asks to verify your employment record. "
                     f"Respond within {config.CONSENT_GRACE_HOURS} hours: {CONSENT_LINK_BASE}{consent_id}")
    return ConsentOutcome(True, "Request resent", consent_id, "pending")


# ---------------------------------------------------------------------------
# Candidate side: OTP, approve, decline, withdraw
# ---------------------------------------------------------------------------
def is_answerable(consent_row, now: datetime) -> bool:
    return consent_row is not None and consent_row["status"] == "pending" and now < from_text(consent_row["respond_by"])


def send_otp(connection, consent_id: str, now: datetime) -> ConsentOutcome:
    consent_row = load_consent(connection, consent_id)
    if not is_answerable(consent_row, now):
        return refuse("This request can no longer be answered", consent_row)
    sends_so_far = connection.execute("SELECT COUNT(*) FROM otp_challenges WHERE consent_id = ?",
                                      (consent_id,)).fetchone()[0]
    if sends_so_far >= config.OTP_MAX_SENDS:
        return refuse("Too many OTPs requested for this consent", consent_row)

    otp = f"{secrets.randbelow(10 ** config.OTP_DIGITS):0{config.OTP_DIGITS}d}"   # secrets = unpredictable
    connection.execute("UPDATE otp_challenges SET is_spent = 1 WHERE consent_id = ?", (consent_id,))  # old OTPs die
    connection.execute(
        "INSERT INTO otp_challenges (consent_id, otp_hash, sent_at, expires_at) VALUES (?, ?, ?, ?)",
        (consent_id, hash_otp(consent_id, otp), to_text(now),
         to_text(now + timedelta(minutes=config.OTP_VALID_MINUTES))))
    notify_candidate(consent_row, f"Your AuthentiQ consent OTP is {otp}. Valid for {config.OTP_VALID_MINUTES} "
                                  f"minutes. Never share it with anyone.")
    return ConsentOutcome(True, f"OTP sent to {mask_phone(consent_row['candidate_phone'])} and email",
                          consent_id, "pending")


def approve_with_otp(connection, consent_id: str, otp: str, now: datetime) -> ConsentOutcome:
    consent_row = load_consent(connection, consent_id)
    if not is_answerable(consent_row, now):
        return refuse("This request can no longer be answered", consent_row)
    challenge = connection.execute(
        "SELECT * FROM otp_challenges WHERE consent_id = ? AND is_spent = 0 ORDER BY challenge_id DESC LIMIT 1",
        (consent_id,)).fetchone()
    if challenge is None or now >= from_text(challenge["expires_at"]):
        return refuse("No valid OTP: please request a new one", consent_row)

    attempts = challenge["attempts"] + 1
    is_correct = hmac.compare_digest(hash_otp(consent_id, otp or ""), challenge["otp_hash"])
    is_locked = not is_correct and attempts >= config.OTP_MAX_ATTEMPTS
    connection.execute("UPDATE otp_challenges SET attempts = ?, is_spent = ? WHERE challenge_id = ?",
                       (attempts, int(is_correct or is_locked), challenge["challenge_id"]))
    if not is_correct:
        write_audit_event(connection, "consent_otp_wrong", "candidate", consent_id, f"attempt {attempts}")
        attempts_left = config.OTP_MAX_ATTEMPTS - attempts
        return refuse("Wrong OTP. This OTP is now locked; request a new one" if is_locked
                      else f"Wrong OTP: {attempts_left} attempts left", consent_row)

    valid_until = now + timedelta(days=config.CONSENT_VALID_DAYS)
    connection.execute("UPDATE consents SET status = 'approved', decided_at = ?, valid_until = ? WHERE consent_id = ?",
                       (to_text(now), to_text(valid_until), consent_id))
    write_audit_event(connection, "consent_approved", "candidate", consent_id, f"valid until {to_text(valid_until)}")
    notify_candidate(consent_row, f"You approved {employer_name(consent_row['requesting_employer'])} to verify your employment "
                                  f"record once, until {valid_until:%d %B %Y}. You can withdraw before the check runs.")
    return ConsentOutcome(True, "Consent approved", consent_id, "approved")


def decline(connection, consent_id: str, now: datetime) -> ConsentOutcome:
    consent_row = load_consent(connection, consent_id)
    if not is_answerable(consent_row, now):
        return refuse("This request can no longer be answered", consent_row)
    connection.execute("UPDATE consents SET decided_at = ? WHERE consent_id = ?", (to_text(now), consent_id))
    notify_candidate(consent_row, f"You declined the verification request from "
                                  f"{employer_name(consent_row['requesting_employer'])}.")
    close_consent(connection, consent_id, "declined", now, "candidate")
    return ConsentOutcome(True, "Candidate declined verification", consent_id, "declined")


def withdraw(connection, consent_id: str, now: datetime) -> ConsentOutcome:
    consent_row = load_consent(connection, consent_id)
    if consent_row is None or consent_row["status"] != "approved":
        return refuse("Only an approved, unused consent can be withdrawn", consent_row)
    notify_candidate(consent_row, f"You withdrew consent for {employer_name(consent_row['requesting_employer'])}.")
    close_consent(connection, consent_id, "withdrawn", now, "candidate")
    return ConsentOutcome(True, "Consent withdrawn", consent_id, "withdrawn")


# ---------------------------------------------------------------------------
# Time-driven work: reminders and expiry (a scheduler would run this every few minutes)
# ---------------------------------------------------------------------------
def process_timers(connection, now: datetime) -> dict[str, int]:
    counts = {"reminders": 0, "expired": 0}
    for consent_row in connection.execute(
            f"SELECT * FROM consents WHERE status IN {OPEN_STATUSES}").fetchall():
        consent_id = consent_row["consent_id"]
        if consent_row["status"] == "pending":
            if now >= from_text(consent_row["respond_by"]):
                notify_candidate(consent_row, "Your verification request expired without an answer.")
                close_consent(connection, consent_id, "expired", now, "system")
                counts["expired"] += 1
                continue
            window_start = from_text(consent_row["respond_by"]) - timedelta(hours=config.CONSENT_GRACE_HOURS)
            hours_open = (now - window_start).total_seconds() / 3600
            reminders_due = sum(hours_open >= reminder_hour for reminder_hour in config.CONSENT_REMINDER_HOURS)
            if reminders_due > consent_row["reminders_sent"]:
                hours_left = config.CONSENT_GRACE_HOURS - int(hours_open)
                notify_candidate(consent_row, f"Reminder: {employer_name(consent_row['requesting_employer'])} is waiting for your "
                                              f"consent ({hours_left} hours left): {CONSENT_LINK_BASE}{consent_id}")
                connection.execute("UPDATE consents SET reminders_sent = ? WHERE consent_id = ?",
                                   (reminders_due, consent_id))
                counts["reminders"] += 1
        elif now >= from_text(consent_row["valid_until"]):
            close_consent(connection, consent_id, "expired", now, "system")
            counts["expired"] += 1
    return counts


# ---------------------------------------------------------------------------
# Verification side: use the consent once and get a consent token
# ---------------------------------------------------------------------------
def use_for_verification(connection, consent_id: str, requesting_employer: str, now: datetime) -> ConsentOutcome:
    """Single use: marks the consent 'used' and returns a 5-minute consent token for the employer API."""
    consent_row = load_consent(connection, consent_id)
    if consent_row is None or consent_row["requesting_employer"] != requesting_employer:
        return refuse("No consent from this candidate for your company")
    if consent_row["status"] != "approved":
        return refuse(f"Consent is {consent_row['status']}: verification blocked", consent_row)
    if now >= from_text(consent_row["valid_until"]):
        return refuse("Consent has expired: verification blocked", consent_row)

    consent_token = issue_consent_token(consent_row["authentiq_id"], consent_row["issuer_code"],
                                        requesting_employer, consent_id, now)
    connection.execute("UPDATE consents SET used_at = ? WHERE consent_id = ?", (to_text(now), consent_id))
    # Scan history: the candidate is told every time a company checks them.
    notify_candidate(consent_row, f"{employer_name(requesting_employer)} verified your employment record on {now:%d %B %Y}.")
    close_consent(connection, consent_id, "used", now, requesting_employer)
    return ConsentOutcome(True, "Consent used: verification may run", consent_id, "used", consent_token)


# What HR may see of a consent: status and dates only, never the candidate's phone or email.
SUMMARY_COLUMNS = ("consent_id", "authentiq_id", "requesting_employer", "hiring_reference", "status",
                   "created_at", "respond_by", "decided_at", "valid_until", "used_at")


def consent_summary(connection, consent_id: str) -> dict | None:
    consent_row = load_consent(connection, consent_id)
    return {column_name: consent_row[column_name] for column_name in SUMMARY_COLUMNS} if consent_row else None


def employer_consents(connection, requesting_employer: str, limit: int = 50) -> list[dict]:
    """HR's dashboard: this employer's own consent requests, newest first."""
    return [dict(row) for row in connection.execute(
        f"SELECT {', '.join(SUMMARY_COLUMNS)} FROM consents WHERE requesting_employer = ? "
        f"ORDER BY created_at DESC, consent_id LIMIT ?", (requesting_employer, limit))]


def candidate_view(connection, consent_id: str) -> dict | None:
    """What the candidate's consent page shows before they decide: who asks, why, and which fields.
    No contact details, so a leaked link reveals nothing personal."""
    consent_row = load_consent(connection, consent_id)
    if consent_row is None:
        return None
    return {"consent_id": consent_id, "authentiq_id": consent_row["authentiq_id"],
            "requesting_employer": employer_name(consent_row["requesting_employer"]),
            "issuer": employer_name(consent_row["issuer_code"]), "purpose": consent_row["purpose"],
            "fields_requested": [FIELD_TO_LABEL[field_name] for field_name in json.loads(consent_row["fields_requested"])],
            "status": consent_row["status"], "respond_by": consent_row["respond_by"]}
