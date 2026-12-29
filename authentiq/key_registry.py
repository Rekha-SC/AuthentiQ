"""
key_registry.py — AuthentiQ's list of each issuer's PUBLIC keys.

When AuthentiQ later checks a record, it needs the issuer's public key to
verify the signature. So every approved employer registers its public keys here.

The gate: only an APPROVED issuer (Step 2) may register keys. Zyntriq can create
keys on its own computer, but AuthentiQ refuses to register them, so nothing
Zyntriq signs will ever verify.

AuthentiQ stores public keys only. It never sees a private key.
"""
import base64

from authentiq.onboarding import can_issue_ids
from authentiq.storage import write_audit_event
from shared.clock import utc_now
from shared.database import insert_rows
from shared.signatures import CLASSICAL_ALGORITHM, POST_QUANTUM_ALGORITHM, HybridPublicKey


class IssuerNotApprovedError(Exception):
    """Raised when a company that is not approved tries to register keys."""


def register_public_key(connection, company_code: str, public_key: HybridPublicKey) -> None:
    if not can_issue_ids(connection, company_code):
        write_audit_event(connection, "key_registration_refused", "system", company_code,
                          f"key {public_key.key_id}: issuer is not approved")
        raise IssuerNotApprovedError(f"{company_code} is not an approved issuer; key {public_key.key_id} refused")

    insert_rows(connection, "issuer_keys", [{
        "company_code": company_code,
        "key_id": public_key.key_id,
        "classical_algorithm": CLASSICAL_ALGORITHM,
        "classical_public_pem": public_key.classical_public_pem.decode(),
        "post_quantum_algorithm": POST_QUANTUM_ALGORITHM,
        "post_quantum_public": base64.b64encode(public_key.post_quantum_public).decode(),
        "status": "active",
        "registered_at": utc_now(),
    }], conflict_columns=("company_code", "key_id"))    # re-registering the same key updates it
    write_audit_event(connection, "key_registered", "system", company_code, f"key {public_key.key_id}")


def get_public_key(connection, company_code: str, key_id: str) -> HybridPublicKey | None:
    """Returns the ACTIVE public key, or None if unknown or revoked."""
    key_row = connection.execute(
        "SELECT * FROM issuer_keys WHERE company_code = ? AND key_id = ? AND status = 'active'",
        (company_code, key_id),
    ).fetchone()
    if key_row is None:
        return None
    return HybridPublicKey(
        key_id=key_row["key_id"],
        classical_public_pem=key_row["classical_public_pem"].encode(),
        post_quantum_public=base64.b64decode(key_row["post_quantum_public"]),
    )
