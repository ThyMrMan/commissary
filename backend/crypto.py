"""Encryption at rest (Fernet), signed session tokens, and password hashing (scrypt)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer


def load_or_create_key(key_path: Path) -> bytes:
    """Load or generate a Fernet key stored with restrictive permissions."""
    key_path.parent.mkdir(parents=True, exist_ok=True)
    if key_path.exists():
        raw = key_path.read_bytes().strip()
        if raw:
            return raw
    key = Fernet.generate_key()
    key_path.write_bytes(key)
    try:
        os.chmod(key_path, 0o600)
    except OSError:
        pass
    return key


class CryptoBox:
    """Encrypt/decrypt sensitive settings and sign session cookies."""

    def __init__(self, key_path: Path):
        self._key = load_or_create_key(key_path)
        self._fernet = Fernet(self._key)
        self._signer = URLSafeTimedSerializer(
            secret_key=hashlib.sha256(self._key + b":session").hexdigest(),
            salt="commissary-v2-session",
        )

    def encrypt(self, plaintext: str) -> str:
        if not plaintext:
            return ""
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def decrypt(self, ciphertext: str) -> str:
        if not ciphertext:
            return ""
        try:
            return self._fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")
        except (InvalidToken, ValueError):
            return ""

    def sign_session(self, payload: dict[str, Any]) -> str:
        return self._signer.dumps(payload)

    def verify_session(self, token: str, max_age_seconds: int) -> dict[str, Any] | None:
        if not token:
            return None
        try:
            data = self._signer.loads(token, max_age=max_age_seconds)
            return data if isinstance(data, dict) else None
        except (BadSignature, SignatureExpired):
            return None


def hash_password(password: str) -> str:
    """Hash a password with stdlib hashlib.scrypt (zero C-extension deps)."""
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${base64.b64encode(salt).decode('ascii')}${base64.b64encode(dk).decode('ascii')}"


def verify_password(password: str, stored: str | None) -> bool:
    if not stored or not password:
        return False
    parts = stored.split("$")
    if len(parts) != 3 or parts[0] != "scrypt":
        return False
    try:
        salt = base64.b64decode(parts[1])
        expected = base64.b64decode(parts[2])
    except Exception:
        return False
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=len(expected))
    return hmac.compare_digest(dk, expected)
