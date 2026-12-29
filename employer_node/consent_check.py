"""
consent_check.py — how an employer's connector checks AuthentiQ's consent token.

The token must:
    - be signed by AuthentiQ (checked with AuthentiQ's published PUBLIC key)
    - use exactly RS256   (refusing other algorithms blocks the well-known JWT
                           attacks where a forged token claims alg "none" or "HS256")
    - be addressed to THIS employer (aud), from AuthentiQ (iss), not expired (exp)
    - be about the SAME AuthentiQ ID that is being asked about (sub)
    - carry the verify scope
"""
from functools import lru_cache

import jwt

import config

EXPECTED_ISSUER = "authentiq"
EXPECTED_SCOPE = "verify:employment"
REQUIRED_CLAIMS = ["iss", "sub", "aud", "exp", "iat", "jti"]


class ConsentTokenError(Exception):
    """No valid consent for this question. Answered with HTTP 403."""


@lru_cache(maxsize=1)
def authentiq_public_key() -> bytes:
    if not config.CONSENT_PUBLIC_KEY_FILE.exists():
        raise FileNotFoundError("AuthentiQ's consent public key is missing. Run first: python setup_connectors.py")
    return config.CONSENT_PUBLIC_KEY_FILE.read_bytes()


def verify_consent_token(consent_token: str | None, company_code: str, authentiq_id: str) -> dict:
    """Returns the token's claims, or raises ConsentTokenError saying why it was refused."""
    if not consent_token:
        raise ConsentTokenError("consent token missing")
    try:
        claims = jwt.decode(consent_token, authentiq_public_key(), algorithms=["RS256"],
                            audience=company_code, issuer=EXPECTED_ISSUER,
                            options={"require": REQUIRED_CLAIMS})
    except jwt.ExpiredSignatureError:
        raise ConsentTokenError("consent token expired")
    except jwt.InvalidAudienceError:
        raise ConsentTokenError("consent token is for another employer")
    except jwt.InvalidTokenError as token_problem:
        raise ConsentTokenError(f"invalid consent token: {token_problem}")
    if claims["sub"] != authentiq_id:
        raise ConsentTokenError("consent token is for a different AuthentiQ ID")
    if claims.get("scope") != EXPECTED_SCOPE:
        raise ConsentTokenError("consent token does not allow verification")
    return claims
