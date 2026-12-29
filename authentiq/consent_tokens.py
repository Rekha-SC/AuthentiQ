"""
consent_tokens.py — AuthentiQ's signed proof that a candidate approved ONE check.

When an approved consent is used, AuthentiQ issues a short-lived consent token:
a JWT (JSON Web Token) signed with AuthentiQ's private RSA key (algorithm RS256).

    claims inside the token:
      iss       "authentiq"                      who issued it
      sub       AQ-ORB-2026-...                  which AuthentiQ ID it is about
      aud       ORB                              which employer may accept it
      consent_id, requester                      which consent, which new employer
      scope     "verify:employment"              what it allows
      iat / exp issued at / expires (5 minutes later)
      jti       a random unique token ID

The employer's connector checks the signature with AuthentiQ's PUBLIC key and
refuses to answer without a valid token. So even a stolen API key is useless
without a fresh token, and only AuthentiQ (holding the private key) can make one.
"""
import uuid
from datetime import datetime, timedelta
from functools import lru_cache

import jwt

import config
from shared.rsa_keys import load_or_create_rsa_key

TOKEN_ISSUER = "authentiq"
TOKEN_SCOPE = "verify:employment"
TOKEN_ALGORITHM = "RS256"            # RSA signature: AuthentiQ signs, employers only verify
SIGNING_KEY_ID = "authentiq-consent-1"


@lru_cache(maxsize=1)
def load_or_create_signing_key():
    """Created once, then reused; its public half is published for every employer."""
    return load_or_create_rsa_key(config.CONSENT_SIGNING_KEY_FILE, config.CONSENT_PUBLIC_KEY_FILE)


def issue_consent_token(authentiq_id: str, issuer_code: str, requesting_employer: str,
                        consent_id: str, now: datetime) -> str:
    claims = {
        "iss": TOKEN_ISSUER,
        "sub": authentiq_id,
        "aud": issuer_code,
        "consent_id": consent_id,
        "requester": requesting_employer,
        "scope": TOKEN_SCOPE,
        "iat": now,
        "exp": now + timedelta(minutes=config.CONSENT_TOKEN_MINUTES),
        "jti": uuid.uuid4().hex,
    }
    return jwt.encode(claims, load_or_create_signing_key(), algorithm=TOKEN_ALGORITHM,
                      headers={"kid": SIGNING_KEY_ID})
