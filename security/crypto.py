"""Encrypting secrets that must be stored, not just checked (Bit 12, ADR-0014).

Passwords and API keys are stored HASHED: we only need to check them.
Webhook secrets are different: we must USE them to sign, so we need the real
value back. Those are ENCRYPTED, with keys that live outside the database
(environment variables now; a secrets manager or KMS in production).
A stolen database backup then contains only ciphertext.

Fernet = AES-128-CBC + HMAC-SHA256 (authenticated encryption): a token that
was changed fails to decrypt, instead of producing garbage.
"""

from functools import cache

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings

PREFIX = "fernet:"  # marks a value as encrypted, so plaintext can never be mistaken for it

# Every column holding encrypted values, for key rotation.
ENCRYPTED_COLUMNS = [("webhooks_webhookendpoint", "secret")]


class DecryptionError(Exception):
    pass


@cache
def _fernet(keys: tuple[str, ...]) -> MultiFernet:
    return MultiFernet([Fernet(k) for k in keys])


def fernet() -> MultiFernet:
    return _fernet(tuple(settings.FIELD_ENCRYPTION_KEYS))


def encrypt(plaintext: str) -> str:
    return PREFIX + fernet().encrypt(plaintext.encode()).decode()


def decrypt(stored: str) -> str:
    if not stored.startswith(PREFIX):
        raise DecryptionError("value is not encrypted")
    try:
        return fernet().decrypt(stored[len(PREFIX) :].encode()).decode()
    except InvalidToken as error:
        raise DecryptionError("cannot decrypt: wrong key, or the value was altered") from error


def rotate(stored: str) -> str:
    """Re-encrypt with the newest key (the first in FIELD_ENCRYPTION_KEYS)."""
    token = fernet().rotate(stored[len(PREFIX) :].encode())
    return PREFIX + token.decode()
