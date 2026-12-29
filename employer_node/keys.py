"""
keys.py — creates, saves and loads one employer's signing keys.

Where keys live (POC):  data/employer_keys/<COMPANY_CODE>/
    key_info.json               key ID and algorithms (not secret)
    classical_private.pem       RSA private key, ENCRYPTED with a passphrase
    classical_public.pem        RSA public key (shared with AuthentiQ)
    post_quantum_private.bin    ML-DSA private key
    post_quantum_public.bin     ML-DSA public key (shared with AuthentiQ)

Keys are created once and then reused. Creating new keys on every run would
make every earlier signature impossible to check with the current key.
In production, private keys stay inside an HSM (Hardware Security Module).
"""
import json

from cryptography.hazmat.primitives import serialization

import config
from shared.signatures import (CLASSICAL_ALGORITHM, POST_QUANTUM_ALGORITHM, HybridKeyPair,
                               generate_key_pair)

KEY_INFO_FILE = "key_info.json"
CLASSICAL_PRIVATE_FILE = "classical_private.pem"
CLASSICAL_PUBLIC_FILE = "classical_public.pem"
POST_QUANTUM_PRIVATE_FILE = "post_quantum_private.bin"
POST_QUANTUM_PUBLIC_FILE = "post_quantum_public.bin"


def key_folder(company_code: str):
    return config.EMPLOYER_KEYS_DIR / company_code


def save_key_pair(company_code: str, key_pair: HybridKeyPair) -> None:
    folder = key_folder(company_code)
    folder.mkdir(parents=True, exist_ok=True)

    encrypted_private_pem = key_pair.classical_private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.BestAvailableEncryption(config.EMPLOYER_KEY_PASSPHRASE),
    )
    public_key = key_pair.public_part()

    (folder / CLASSICAL_PRIVATE_FILE).write_bytes(encrypted_private_pem)
    (folder / CLASSICAL_PUBLIC_FILE).write_bytes(public_key.classical_public_pem)
    (folder / POST_QUANTUM_PRIVATE_FILE).write_bytes(key_pair.post_quantum_private)
    (folder / POST_QUANTUM_PUBLIC_FILE).write_bytes(key_pair.post_quantum_public)
    # key_info.json is written LAST: if anything above failed, there is no
    # key_info.json, so the half-saved keys are never loaded by mistake.
    (folder / KEY_INFO_FILE).write_text(json.dumps({
        "key_id": key_pair.key_id,
        "classical_algorithm": CLASSICAL_ALGORITHM,
        "post_quantum_algorithm": POST_QUANTUM_ALGORITHM,
    }, indent=2))


def load_key_pair(company_code: str) -> HybridKeyPair:
    folder = key_folder(company_code)
    key_info = json.loads((folder / KEY_INFO_FILE).read_text())
    classical_private_key = serialization.load_pem_private_key(
        (folder / CLASSICAL_PRIVATE_FILE).read_bytes(), password=config.EMPLOYER_KEY_PASSPHRASE)
    return HybridKeyPair(
        key_id=key_info["key_id"],
        classical_private_key=classical_private_key,
        post_quantum_private=(folder / POST_QUANTUM_PRIVATE_FILE).read_bytes(),
        post_quantum_public=(folder / POST_QUANTUM_PUBLIC_FILE).read_bytes(),
    )


def load_or_create_key_pair(company_code: str) -> tuple[HybridKeyPair, bool]:
    """Returns (key_pair, was_newly_created)."""
    if (key_folder(company_code) / KEY_INFO_FILE).exists():
        return load_key_pair(company_code), False
    new_key_pair = generate_key_pair(key_id=f"{company_code}-K1")
    save_key_pair(company_code, new_key_pair)
    return new_key_pair, True
