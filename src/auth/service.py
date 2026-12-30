"""Authentication decision logic (no Streamlit): throttling, constant-time-ish checks, generic error message."""
from __future__ import annotations
from dataclasses import dataclass
from src.auth.config import AuthConfig
from src.auth.passwords import dummy_hash, verify_password
from src.auth.throttle import LoginThrottle

GENERIC_FAILURE = "Invalid username or password."


@dataclass
class AuthResult:
    ok: bool
    message: str = ""
    username: str = ""
    locked: bool = False


def authenticate(cfg: AuthConfig, throttle: LoginThrottle, username: str, password: str, now: float | None = None) -> AuthResult:
    key = (username or "").strip().lower()
    locked_for = throttle.seconds_locked(key, now)
    if locked_for > 0:
        return AuthResult(False, f"Too many failed attempts. Try again in about {max(1, round(locked_for / 60))} minute(s).", locked=True)
    stored = cfg.users.get(key)
    # Always run one full hash verification (a dummy one for unknown users) so timing does not reveal valid usernames.
    matched = verify_password(password or "", stored if stored else dummy_hash())
    if stored and matched and key:
        throttle.record_success(key)
        return AuthResult(True, username=key)
    throttle.record_failure(key, cfg.max_failed_attempts, cfg.lockout_minutes * 60, now)
    return AuthResult(False, GENERIC_FAILURE)
