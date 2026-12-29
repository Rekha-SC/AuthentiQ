"""
storage.py — AuthentiQ's OWN database (data/authentiq.db).

What AuthentiQ stores (and what it never stores):
    YES: issuers (approved companies and their trust level), their PUBLIC keys, the audit log,
         and in later steps consents and scan history.
    NO:  employee records. Those stay in each employer's own database.

Tables are created with "CREATE TABLE IF NOT EXISTS", so this can run any
number of times without harm, and later steps add their tables here.
"""
import config
from shared.clock import utc_now
from shared.database import open_database

AUTHENTIQ_SCHEMA = """
CREATE TABLE IF NOT EXISTS issuers (
    company_code       TEXT PRIMARY KEY,
    company_name       TEXT NOT NULL,
    trust_level        TEXT,               -- 'A', 'B', 'C', or NULL when rejected
    status             TEXT NOT NULL,      -- 'approved', 'pending_review', 'rejected'
    verified_registries TEXT NOT NULL,     -- e.g. 'mca,gst,epfo'
    decision_reasons   TEXT NOT NULL,      -- plain-language reasons, one per line
    cin                TEXT,
    gstin              TEXT,
    pf_code            TEXT,
    udyam_no           TEXT,
    decided_at         TEXT NOT NULL,      -- UTC time of the automatic decision
    reviewed_by        TEXT,               -- admin who did the manual review (Level C)
    reviewed_at        TEXT
);

-- Append-only: rows are only ever added, never changed or deleted,
-- so there is a permanent record of who did what and when.
CREATE TABLE IF NOT EXISTS audit_log (
    event_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    event_time    TEXT NOT NULL,
    event_type    TEXT NOT NULL,          -- e.g. 'issuer_decided', 'issuer_reviewed'
    actor         TEXT NOT NULL,          -- 'system' or the admin's name
    subject       TEXT NOT NULL,          -- what it was about, e.g. a company code
    details       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_log_subject ON audit_log (subject);

-- Public keys of approved issuers (Step 3). One company can have several keys
-- over time (key rotation), so the key is identified by company + key_id.
CREATE TABLE IF NOT EXISTS issuer_keys (
    company_code            TEXT NOT NULL REFERENCES issuers (company_code),
    key_id                  TEXT NOT NULL,
    classical_algorithm     TEXT NOT NULL,
    classical_public_pem    TEXT NOT NULL,
    post_quantum_algorithm  TEXT NOT NULL,
    post_quantum_public     TEXT NOT NULL,     -- base64 text
    status                  TEXT NOT NULL,     -- 'active' or 'revoked'
    registered_at           TEXT NOT NULL,
    PRIMARY KEY (company_code, key_id)
);

-- Where each approved employer's connector API lives (Step 5). The API KEY is
-- a secret, so it is NOT stored here but in a separate secrets file.
CREATE TABLE IF NOT EXISTS employer_connectors (
    company_code   TEXT PRIMARY KEY REFERENCES issuers (company_code),
    base_url       TEXT NOT NULL,      -- e.g. http://127.0.0.1:8101
    registered_at  TEXT NOT NULL
);

-- Consent requests (Step 6). One row per hiring: which ID, which new employer, and its state.
-- status: pending -> approved / declined / expired;  approved -> used / withdrawn / expired
CREATE TABLE IF NOT EXISTS consents (
    consent_id           TEXT PRIMARY KEY,
    authentiq_id         TEXT NOT NULL,
    issuer_code          TEXT NOT NULL REFERENCES issuers (company_code),  -- old employer holding the record
    requesting_employer  TEXT NOT NULL,          -- new employer asking to verify
    hiring_reference     TEXT NOT NULL,          -- e.g. the offer number
    purpose              TEXT NOT NULL,
    fields_requested     TEXT NOT NULL,          -- JSON list of fields the check may compare
    status               TEXT NOT NULL,
    candidate_phone      TEXT,                   -- needed only while the request is open; erased after
    candidate_email      TEXT,
    created_at           TEXT NOT NULL,
    respond_by           TEXT NOT NULL,          -- end of the 72-hour grace period
    reminders_sent       INTEGER NOT NULL DEFAULT 0,
    resend_count         INTEGER NOT NULL DEFAULT 0,
    decided_at           TEXT,                   -- approved or declined at
    valid_until          TEXT,                   -- approved consents can be used until then
    used_at              TEXT,
    closed_at            TEXT                    -- declined / expired / withdrawn / used
);
CREATE INDEX IF NOT EXISTS idx_consents_authentiq_id ON consents (authentiq_id);

-- One-time passwords. Only a HASH of the OTP is stored, never the OTP itself.
CREATE TABLE IF NOT EXISTS otp_challenges (
    challenge_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    consent_id     TEXT NOT NULL REFERENCES consents (consent_id),
    otp_hash       TEXT NOT NULL,
    sent_at        TEXT NOT NULL,
    expires_at     TEXT NOT NULL,
    attempts       INTEGER NOT NULL DEFAULT 0,
    is_spent       INTEGER NOT NULL DEFAULT 0      -- 1 once used successfully or locked
);

-- Every verification (Step 7). The candidate's scan history reads this table.
-- Only field NAMES are kept, never the values printed on the letter.
CREATE TABLE IF NOT EXISTS scan_log (
    scan_id              TEXT PRIMARY KEY,
    checked_at           TEXT NOT NULL,
    authentiq_id         TEXT NOT NULL,
    issuer_code          TEXT,
    requesting_employer  TEXT NOT NULL,
    consent_id           TEXT,
    verdict              TEXT NOT NULL,       -- verified / mismatch / blocked / no_record / ...
    mismatched_fields    TEXT NOT NULL,       -- JSON list of field names, e.g. ["ctc_lpa"]
    duration_ms          INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_scan_log_authentiq_id ON scan_log (authentiq_id);

-- Step 8: HR user accounts of employers who VERIFY (the requesting side).
CREATE TABLE IF NOT EXISTS employer_accounts (
    account_id      TEXT PRIMARY KEY,
    email           TEXT NOT NULL UNIQUE,
    company_code    TEXT NOT NULL,
    role            TEXT NOT NULL,            -- 'hr'
    password_hash   TEXT NOT NULL,            -- scrypt, never the password
    status          TEXT NOT NULL,            -- 'active' or 'blocked'
    failed_logins   INTEGER NOT NULL DEFAULT 0,
    locked_until    TEXT
);

-- Refresh tokens: only their HASH is stored. Tokens from one login form a "family".
CREATE TABLE IF NOT EXISTS refresh_tokens (
    token_hash      TEXT PRIMARY KEY,
    family_id       TEXT NOT NULL,
    account_id      TEXT NOT NULL REFERENCES employer_accounts (account_id),
    issued_at       TEXT NOT NULL,
    expires_at      TEXT NOT NULL,            -- end of the family's 8-hour life
    used_at         TEXT,                     -- set when rotated: it may never be used again
    revoked_at      TEXT
);
CREATE INDEX IF NOT EXISTS idx_refresh_tokens_family ON refresh_tokens (family_id);

-- BFF sessions: the browser holds only a random session ID; the tokens stay here.
CREATE TABLE IF NOT EXISTS bff_sessions (
    session_hash    TEXT PRIMARY KEY,         -- SHA-256 of the cookie value, never the value itself
    account_id      TEXT NOT NULL REFERENCES employer_accounts (account_id),
    access_token    TEXT NOT NULL,
    refresh_token   TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    last_seen_at    TEXT NOT NULL
);

-- Every call through the API gateway.
CREATE TABLE IF NOT EXISTS gateway_log (
    event_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    event_time      TEXT NOT NULL,
    method          TEXT NOT NULL,
    path            TEXT NOT NULL,
    company_code    TEXT,                     -- from the access token, when there is one
    status_code     INTEGER NOT NULL,
    duration_ms     INTEGER NOT NULL
);
"""


def initialise_authentiq_database() -> None:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open_database(config.AUTHENTIQ_DB) as connection:
        connection.executescript(AUTHENTIQ_SCHEMA)


def write_audit_event(connection, event_type: str, actor: str, subject: str, details: str) -> None:
    connection.execute(
        "INSERT INTO audit_log (event_time, event_type, actor, subject, details) VALUES (?, ?, ?, ?, ?)",
        (utc_now(), event_type, actor, subject, details),
    )
