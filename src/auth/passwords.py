"""Password hashing with PBKDF2-HMAC-SHA256 from the standard library (no extra dependency).

Stored format:  pbkdf2_sha256$<iterations>$<salt_b64>$<hash_b64>
A random 16-byte salt is generated per password, and comparison is constant-time.
"""
from __future__ import annotations
import base64
import binascii
import functools
import hashlib
import hmac
import secrets

ALGORITHM = "pbkdf2_sha256"
DEFAULT_ITERATIONS = 600_000          # OWASP guidance for PBKDF2-HMAC-SHA256
MIN_ITERATIONS_FOR_NEW_HASHES = 100_000
MAX_ITERATIONS_ACCEPTED = 5_000_000   # refuse absurd values in a tampered file (denial-of-service guard)
SALT_BYTES = 16
MIN_PASSWORD_LENGTH = 10


def _derive(password: str, salt: bytes, iterations: int) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)


def hash_password(password: str, *, iterations: int = DEFAULT_ITERATIONS, salt: bytes | None = None) -> str:
    if not isinstance(password, str) or password == "":
        raise ValueError("Password must be a non-empty string.")
    if iterations < 1:
        raise ValueError("iterations must be positive.")
    salt = salt if salt is not None else secrets.token_bytes(SALT_BYTES)
    digest = _derive(password, salt, iterations)
    return "$".join([ALGORITHM, str(iterations), base64.b64encode(salt).decode(), base64.b64encode(digest).decode()])


def verify_password(password: str, stored: str) -> bool:
    """True only if `password` matches `stored`. Any malformed input returns False (never raises)."""
    try:
        algo, iters, salt_b64, hash_b64 = stored.split("$")
        iterations = int(iters)
        if algo != ALGORITHM or not (1 <= iterations <= MAX_ITERATIONS_ACCEPTED):
            return False
        salt, expected = base64.b64decode(salt_b64, validate=True), base64.b64decode(hash_b64, validate=True)
        if not expected or not isinstance(password, str):
            return False
        return hmac.compare_digest(_derive(password, salt, iterations), expected)
    except (ValueError, TypeError, AttributeError, binascii.Error):
        return False


@functools.lru_cache(maxsize=1)
def dummy_hash() -> str:
    """A throw-away hash used when the username does not exist, so a wrong username costs the same time as a wrong
    password and response time does not reveal which usernames are real."""
    return hash_password(secrets.token_urlsafe(16))


def check_password_strength(password: str) -> str | None:
    """Return a problem description, or None if acceptable."""
    if len(password) < MIN_PASSWORD_LENGTH:
        return f"Password must be at least {MIN_PASSWORD_LENGTH} characters."
    if password.lower() == password or password.upper() == password or not any(c.isdigit() for c in password):
        return "Password must mix upper and lower case letters and include a digit."
    return None
