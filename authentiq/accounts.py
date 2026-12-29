"""
accounts.py — HR user accounts of the employers who VERIFY candidates.

Passwords:
    Stored only as an scrypt hash with a random salt. scrypt is deliberately slow
    and memory-hungry, so trying millions of guesses on a stolen database is
    impractical (plain SHA-256 would be far too fast to guess against).
Login protection:
    - The same "Invalid email or password" message whether the email exists or not,
      and a hash is computed even for unknown emails, so attackers cannot tell
      which emails have accounts (user enumeration).
    - 5 wrong passwords lock the account for 15 minutes.
Blocking:
    An AuthentiQ admin can block an employer. The gateway checks the account's
    status on EVERY request, so a block takes effect at once, even though access
    tokens themselves would stay valid for up to 15 minutes.
"""
import base64
import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

import config
from authentiq.storage import write_audit_event
from shared.clock import from_text, to_text

SCRYPT_COST = 2 ** 14         # CPU/memory cost; higher = slower guessing
SCRYPT_BLOCK_SIZE = 8
SCRYPT_PARALLELISM = 1
INVALID_LOGIN_MESSAGE = "Invalid email or password"


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(password.encode(), salt=salt, n=SCRYPT_COST, r=SCRYPT_BLOCK_SIZE,
                             p=SCRYPT_PARALLELISM, dklen=32)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(derived).decode()


def password_matches(password: str, stored_hash: str) -> bool:
    _, salt_text, derived_text = stored_hash.split("$")
    derived = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt_text), n=SCRYPT_COST,
                             r=SCRYPT_BLOCK_SIZE, p=SCRYPT_PARALLELISM, dklen=32)
    return hmac.compare_digest(derived, base64.b64decode(derived_text))


DUMMY_PASSWORD_HASH = hash_password("timing-equaliser")    # checked when the email is unknown


@dataclass
class LoginResult:
    ok: bool
    message: str
    account: dict | None = None


def create_account(connection, email: str, company_code: str, password: str, role: str = "hr") -> str:
    account_id = "AC-" + uuid.uuid4().hex[:10].upper()
    connection.execute(
        "INSERT INTO employer_accounts (account_id, email, company_code, role, password_hash, status) "
        "VALUES (?, ?, ?, ?, ?, 'active')", (account_id, email.lower(), company_code, role, hash_password(password)))
    write_audit_event(connection, "account_created", "admin", account_id, f"{email} ({company_code})")
    return account_id


def load_account(connection, account_id: str):
    return connection.execute("SELECT * FROM employer_accounts WHERE account_id = ?", (account_id,)).fetchone()


def authenticate(connection, email: str, password: str, now: datetime) -> LoginResult:
    """Returns the result instead of raising, so failed attempts are SAVED (no rollback)."""
    account = connection.execute("SELECT * FROM employer_accounts WHERE email = ?",
                                 ((email or "").lower(),)).fetchone()
    if account is None:
        password_matches(password or "", DUMMY_PASSWORD_HASH)          # same time as a real check
        return LoginResult(False, INVALID_LOGIN_MESSAGE)
    if account["locked_until"] and now < from_text(account["locked_until"]):
        return LoginResult(False, "Account locked after too many failed logins. Try again later.")
    if account["status"] != "active":
        return LoginResult(False, "This employer account is blocked. Contact AuthentiQ.")

    if not password_matches(password or "", account["password_hash"]):
        failures = account["failed_logins"] + 1
        locked_until = to_text(now + timedelta(minutes=config.LOGIN_LOCK_MINUTES)) \
            if failures >= config.LOGIN_MAX_FAILURES else None
        connection.execute("UPDATE employer_accounts SET failed_logins = ?, locked_until = ? WHERE account_id = ?",
                           (0 if locked_until else failures, locked_until, account["account_id"]))
        write_audit_event(connection, "login_failed", account["email"], account["account_id"],
                          "locked" if locked_until else f"failure {failures}")
        return LoginResult(False, INVALID_LOGIN_MESSAGE)

    connection.execute("UPDATE employer_accounts SET failed_logins = 0, locked_until = NULL WHERE account_id = ?",
                       (account["account_id"],))
    write_audit_event(connection, "login", account["email"], account["account_id"], "success")
    return LoginResult(True, "Logged in", dict(account))


def block_employer(connection, company_code: str, admin_name: str) -> None:
    connection.execute("UPDATE employer_accounts SET status = 'blocked' WHERE company_code = ?", (company_code,))
    write_audit_event(connection, "employer_blocked", admin_name, company_code, "all accounts blocked")
