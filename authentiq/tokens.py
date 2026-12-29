"""
tokens.py — access tokens and refresh tokens (architecture doc, "Tokens" table).

Access token (JWT, RS256, 15 minutes)
    Carries who the caller is and what they may do:
      sub = account ID, employer = company code, trust_level, role,
      scope = "verify:read consent:write", aud = "authentiq-gateway".
    The gateway checks it with AuthentiQ's access PUBLIC key on every request.
    It lives only inside the BFF; the browser never sees it.

Refresh token (random, 8-hour family, rotated on EVERY use)
    Used by the BFF to get a new access token when the old one expires.
    Only its SHA-256 hash is stored. Each use returns a NEW refresh token and
    marks the old one used. If a used (old) token is ever presented again, someone
    has copied it, so the WHOLE family is revoked at once ("reuse detection").
"""
import hashlib
import secrets
import uuid
from datetime import datetime, timedelta
from functools import lru_cache

import jwt

import config
from authentiq.storage import write_audit_event
from shared.clock import from_text, to_text
from shared.rsa_keys import load_or_create_rsa_key

ACCESS_TOKEN_ISSUER = "authentiq"
ACCESS_TOKEN_AUDIENCE = "authentiq-gateway"
HR_SCOPES = "verify:read consent:write"


class InvalidAccessTokenError(Exception):
    """Missing, forged, expired or wrongly addressed access token. Answered with 401."""


@lru_cache(maxsize=1)
def access_signing_key():
    return load_or_create_rsa_key(config.ACCESS_SIGNING_KEY_FILE, config.ACCESS_PUBLIC_KEY_FILE)


@lru_cache(maxsize=1)
def access_public_key() -> bytes:
    access_signing_key()                                  # make sure the key pair exists
    return config.ACCESS_PUBLIC_KEY_FILE.read_bytes()


def issuer_trust_level(connection, company_code: str) -> str | None:
    issuer_row = connection.execute("SELECT trust_level FROM issuers WHERE company_code = ?", (company_code,)).fetchone()
    return issuer_row["trust_level"] if issuer_row else None


def issue_access_token(connection, account, now: datetime) -> str:
    claims = {
        "iss": ACCESS_TOKEN_ISSUER, "aud": ACCESS_TOKEN_AUDIENCE,
        "sub": account["account_id"], "employer": account["company_code"],
        "trust_level": issuer_trust_level(connection, account["company_code"]),
        "role": account["role"], "scope": HR_SCOPES,
        "iat": now, "exp": now + timedelta(minutes=config.ACCESS_TOKEN_MINUTES), "jti": uuid.uuid4().hex,
    }
    return jwt.encode(claims, access_signing_key(), algorithm="RS256", headers={"kid": "authentiq-access-1"})


def verify_access_token(access_token: str | None) -> dict:
    if not access_token:
        raise InvalidAccessTokenError("access token missing")
    try:
        return jwt.decode(access_token, access_public_key(), algorithms=["RS256"], audience=ACCESS_TOKEN_AUDIENCE,
                          issuer=ACCESS_TOKEN_ISSUER, options={"require": ["exp", "iat", "sub", "aud", "iss", "jti"]})
    except jwt.ExpiredSignatureError:
        raise InvalidAccessTokenError("access token expired")
    except jwt.InvalidTokenError as token_problem:
        raise InvalidAccessTokenError(f"invalid access token: {token_problem}")


def hash_refresh_token(refresh_token: str) -> str:
    return hashlib.sha256(refresh_token.encode()).hexdigest()


def store_refresh_token(connection, account_id: str, family_id: str, family_expires_at: str, now: datetime) -> str:
    refresh_token = secrets.token_urlsafe(32)
    connection.execute(
        "INSERT INTO refresh_tokens (token_hash, family_id, account_id, issued_at, expires_at) VALUES (?, ?, ?, ?, ?)",
        (hash_refresh_token(refresh_token), family_id, account_id, to_text(now), family_expires_at))
    return refresh_token


def start_refresh_family(connection, account_id: str, now: datetime) -> str:
    """A new login starts a new family that lives at most 8 hours."""
    return store_refresh_token(connection, account_id, uuid.uuid4().hex,
                               to_text(now + timedelta(hours=config.REFRESH_TOKEN_HOURS)), now)


def revoke_family(connection, family_id: str, now: datetime, reason: str) -> None:
    connection.execute("UPDATE refresh_tokens SET revoked_at = ? WHERE family_id = ? AND revoked_at IS NULL",
                       (to_text(now), family_id))
    write_audit_event(connection, "refresh_family_revoked", "system", family_id, reason)


def rotate_refresh_token(connection, refresh_token: str, now: datetime) -> tuple[str, dict] | None:
    """Swap a refresh token for a new one. Returns (new_refresh_token, account) or None if refused."""
    token_row = connection.execute("SELECT * FROM refresh_tokens WHERE token_hash = ?",
                                   (hash_refresh_token(refresh_token or ""),)).fetchone()
    if token_row is None:
        return None
    if token_row["used_at"] or token_row["revoked_at"]:
        # An old token came back: it was copied. Kill every token from this login.
        revoke_family(connection, token_row["family_id"], now, "refresh token reuse detected")
        return None
    if now >= from_text(token_row["expires_at"]):
        return None
    account = connection.execute("SELECT * FROM employer_accounts WHERE account_id = ?",
                                 (token_row["account_id"],)).fetchone()
    if account is None or account["status"] != "active":
        revoke_family(connection, token_row["family_id"], now, "account not active")
        return None
    connection.execute("UPDATE refresh_tokens SET used_at = ? WHERE token_hash = ?", (to_text(now), token_row["token_hash"]))
    new_refresh_token = store_refresh_token(connection, token_row["account_id"], token_row["family_id"],
                                            token_row["expires_at"], now)
    return new_refresh_token, dict(account)


def family_of(connection, refresh_token: str) -> str | None:
    token_row = connection.execute("SELECT family_id FROM refresh_tokens WHERE token_hash = ?",
                                   (hash_refresh_token(refresh_token or ""),)).fetchone()
    return token_row["family_id"] if token_row else None
