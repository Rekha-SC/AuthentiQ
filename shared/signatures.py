"""
signatures.py — HYBRID digital signatures: one classical + one post-quantum.

What a digital signature does:
    The employer signs with its PRIVATE key (kept secret, only it has it).
    Anyone can check the signature with the matching PUBLIC key.
    If even one byte of the signed data changes, the check fails.
    So a valid signature proves: (1) this exact data, (2) signed by this key-holder.

Why TWO signatures ("hybrid")?
    Classical  : RSA-2048 with PSS padding. Indian Digital Signature Certificates
                 (DSCs) use RSA, so this is the legally recognised part today.
                 A large future quantum computer could break RSA.
    Post-quantum: ML-DSA-65 (NIST standard FIPS 204, formerly "Dilithium"),
                 designed to resist quantum computers.
    A record is valid only if BOTH signatures pass. An attacker would have to
    break both algorithms, so the record stays safe for 10-15+ years.

Libraries:
    cryptography  -> RSA            (pip install cryptography)
    dilithium-py  -> ML-DSA-65      (pip install dilithium-py), pure Python, works on Windows
    In production ML-DSA would come from liboqs or an HSM; the methods stay the same.
"""
import base64
from dataclasses import dataclass

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

try:
    from dilithium_py.ml_dsa import ML_DSA_65
except ImportError as missing_library:
    raise ImportError(
        "Post-quantum signatures need the dilithium-py package. Run:  pip install dilithium-py"
    ) from missing_library

CLASSICAL_ALGORITHM = "RSA-2048-PSS-SHA256"
POST_QUANTUM_ALGORITHM = "ML-DSA-65"
RSA_KEY_SIZE_BITS = 2048
RSA_PUBLIC_EXPONENT = 65537
RSA_PSS_PADDING = padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.MAX_LENGTH)


@dataclass
class HybridPublicKey:
    """What the employer shares with AuthentiQ. Safe to publish."""
    key_id: str
    classical_public_pem: bytes
    post_quantum_public: bytes


@dataclass
class HybridKeyPair:
    """Both private keys + both public keys. The private parts never leave the employer."""
    key_id: str
    classical_private_key: rsa.RSAPrivateKey
    post_quantum_private: bytes
    post_quantum_public: bytes

    def public_part(self) -> HybridPublicKey:
        classical_public_pem = self.classical_private_key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        return HybridPublicKey(self.key_id, classical_public_pem, self.post_quantum_public)


@dataclass
class HybridSignature:
    classical: bytes
    post_quantum: bytes

    def to_text(self) -> tuple[str, str]:
        """Base64 text, so signatures can be stored in a TEXT column or sent as JSON."""
        return base64.b64encode(self.classical).decode(), base64.b64encode(self.post_quantum).decode()

    @classmethod
    def from_text(cls, classical_text: str, post_quantum_text: str) -> "HybridSignature":
        return cls(base64.b64decode(classical_text), base64.b64decode(post_quantum_text))


def generate_key_pair(key_id: str) -> HybridKeyPair:
    classical_private_key = rsa.generate_private_key(
        public_exponent=RSA_PUBLIC_EXPONENT, key_size=RSA_KEY_SIZE_BITS)
    post_quantum_public, post_quantum_private = ML_DSA_65.keygen()
    return HybridKeyPair(key_id, classical_private_key, post_quantum_private, post_quantum_public)


def sign(key_pair: HybridKeyPair, message: bytes) -> HybridSignature:
    classical = key_pair.classical_private_key.sign(message, RSA_PSS_PADDING, hashes.SHA256())
    post_quantum = ML_DSA_65.sign(key_pair.post_quantum_private, message)
    return HybridSignature(classical, post_quantum)


@dataclass
class VerificationOutcome:
    classical_valid: bool
    post_quantum_valid: bool

    @property
    def both_valid(self) -> bool:
        return self.classical_valid and self.post_quantum_valid


def verify(public_key: HybridPublicKey, message: bytes, signature: HybridSignature) -> VerificationOutcome:
    """Check both signatures separately, so a report can say which one failed."""
    classical_public_key = serialization.load_pem_public_key(public_key.classical_public_pem)
    try:
        classical_public_key.verify(signature.classical, message, RSA_PSS_PADDING, hashes.SHA256())
        classical_valid = True
    except InvalidSignature:
        classical_valid = False

    try:
        post_quantum_valid = bool(ML_DSA_65.verify(public_key.post_quantum_public, message, signature.post_quantum))
    except (ValueError, IndexError):          # a damaged signature can fail to even decode
        post_quantum_valid = False

    return VerificationOutcome(classical_valid, post_quantum_valid)
