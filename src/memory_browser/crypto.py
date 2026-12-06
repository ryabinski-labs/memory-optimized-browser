"""Chrome-compatible v10 OSCrypt crypto (macOS).

Scheme per Chromium OSCrypt: PBKDF2-HMAC-SHA1, salt 'saltysalt', 1003
iterations, 16-byte key; AES-128-CBC, IV = 16 spaces, PKCS7 padding,
'v10' prefix. The Safe Storage password comes from the Keychain item
(service 'Chrome Safe Storage', account 'Chrome') read-only with consent.
"""

from __future__ import annotations

import hashlib

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.padding import PKCS7

SALT = b"saltysalt"
ITERATIONS = 1003
KEY_LEN = 16
IV = b" " * 16
PREFIX = b"v10"


def derive_key(safe_storage_password: str) -> bytes:
    """PBKDF2-HMAC-SHA1(saltysalt, 1003, 16) — the Chrome macOS KDF."""
    return hashlib.pbkdf2_hmac(
        "sha1", safe_storage_password.encode("utf-8"), SALT, ITERATIONS, KEY_LEN
    )


def encrypt_v10(plaintext: str, key: bytes) -> bytes:
    """b'v10' + AES-128-CBC(IV=16 spaces, PKCS7)."""
    if len(key) != KEY_LEN:
        raise ValueError(f"OSCrypt key must be {KEY_LEN} bytes")
    padder = PKCS7(128).padder()
    padded = padder.update(plaintext.encode("utf-8")) + padder.finalize()
    encryptor = Cipher(algorithms.AES(key), modes.CBC(IV)).encryptor()
    return PREFIX + encryptor.update(padded) + encryptor.finalize()


def decrypt_v10(blob: bytes, key: bytes) -> str:
    """Inverse of encrypt_v10; raises on non-v10 input."""
    if not blob.startswith(PREFIX):
        raise ValueError("value is not a v10 OSCrypt blob")
    if len(key) != KEY_LEN:
        raise ValueError(f"OSCrypt key must be {KEY_LEN} bytes")
    decryptor = Cipher(algorithms.AES(key), modes.CBC(IV)).decryptor()
    padded = decryptor.update(blob[len(PREFIX):]) + decryptor.finalize()
    unpadder = PKCS7(128).unpadder()
    return (unpadder.update(padded) + unpadder.finalize()).decode("utf-8")
