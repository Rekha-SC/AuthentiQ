"""
rsa_keys.py — load an RSA signing key, or create it the first time, and publish its public half.

Used for two DIFFERENT keys (key separation: one key per job):
    consent tokens  (Step 6)  checked by employers
    access tokens   (Step 8)  checked by AuthentiQ's API gateway
If one key ever leaked, tokens of the other kind would still be safe.
In production these private keys live in a vault or HSM, not in files.
"""
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

RSA_KEY_SIZE_BITS = 2048


def load_or_create_rsa_key(private_key_file: Path, public_key_file: Path):
    if private_key_file.exists():
        private_key = serialization.load_pem_private_key(private_key_file.read_bytes(), password=None)
    else:
        private_key = rsa.generate_private_key(public_exponent=65537, key_size=RSA_KEY_SIZE_BITS)
        private_key_file.parent.mkdir(parents=True, exist_ok=True)
        private_key_file.write_bytes(private_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    if not public_key_file.exists():
        public_key_file.parent.mkdir(parents=True, exist_ok=True)
        public_key_file.write_bytes(private_key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    return private_key
