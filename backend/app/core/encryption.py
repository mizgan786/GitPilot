"""Symmetric encryption for GitHub access tokens at rest (Fernet / AES-128-CBC + HMAC)."""

from __future__ import annotations

import base64
import binascii

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

_HKDF_SALT = b"gitpilot.token-encryption.v1"


def _derive_fernet_key(secret: str) -> bytes:
    """Accept a native Fernet key as-is; otherwise derive one from any long secret."""
    try:
        if len(base64.urlsafe_b64decode(secret.encode())) == 32:
            return secret.encode()
    except (binascii.Error, ValueError):
        pass
    derived = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=_HKDF_SALT, info=b"fernet"
    ).derive(secret.encode())
    return base64.urlsafe_b64encode(derived)


class TokenDecryptionError(Exception):
    """Raised when a stored token cannot be decrypted (wrong key or corrupted data)."""


class TokenCipher:
    def __init__(self, secret: str) -> None:
        self._fernet = Fernet(_derive_fernet_key(secret))

    def encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode()).decode()

    def decrypt(self, ciphertext: str) -> str:
        try:
            return self._fernet.decrypt(ciphertext.encode()).decode()
        except InvalidToken as exc:
            raise TokenDecryptionError(
                "Stored GitHub token cannot be decrypted; TOKEN_ENCRYPTION_KEY may have changed."
            ) from exc
