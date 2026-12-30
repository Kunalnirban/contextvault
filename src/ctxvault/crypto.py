"""Optional passphrase encryption for bundles/sync files (pip install ctxvault[crypto]).
scrypt-derived key + Fernet (AES-128-CBC + HMAC) from the `cryptography` package; no home-made crypto."""
import base64
import hashlib
import os

MAGIC = b"CTXV1"


def _fernet(passphrase: str, salt: bytes):
    try:
        from cryptography.fernet import Fernet
    except ImportError as e:
        raise RuntimeError("encryption needs: pip install ctxvault[crypto]") from e
    key = hashlib.scrypt(passphrase.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return Fernet(base64.urlsafe_b64encode(key))


def passphrase() -> str:
    p = os.environ.get("CTXVAULT_PASSPHRASE")
    if not p:
        raise RuntimeError("set CTXVAULT_PASSPHRASE to use encrypted bundles")
    return p


def encrypt(data: bytes, pw: str) -> bytes:
    salt = os.urandom(16)
    return MAGIC + salt + _fernet(pw, salt).encrypt(data)


def decrypt(blob: bytes, pw: str) -> bytes:
    if not blob.startswith(MAGIC):
        raise ValueError("not a ctxvault encrypted file")
    salt, token = blob[5:21], blob[21:]
    try:
        return _fernet(pw, salt).decrypt(token)
    except Exception as e:
        raise ValueError("wrong passphrase or corrupted file") from e
