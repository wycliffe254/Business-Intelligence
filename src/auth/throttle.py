"""Failed-login throttling (lockout). Server-side, in memory: it resets when the app restarts."""
from __future__ import annotations
import threading
import time


class LoginThrottle:
    def __init__(self, max_tracked: int = 5000):
        self._state: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._max_tracked = max_tracked

    def seconds_locked(self, key: str, now: float | None = None) -> int:
        now = time.time() if now is None else now
        with self._lock:
            entry = self._state.get(key)
            if not entry:
                return 0
            remaining = entry["locked_until"] - now
            if remaining > 0:
                return int(remaining) + 1
            if entry["locked_until"] and remaining <= 0:      # lockout over: start fresh
                del self._state[key]
            return 0

    def record_failure(self, key: str, max_attempts: int, lockout_seconds: float, now: float | None = None) -> None:
        now = time.time() if now is None else now
        with self._lock:
            entry = self._state.setdefault(key, {"fails": 0, "locked_until": 0.0, "last": now})
            if now - entry["last"] > max(lockout_seconds, 900):   # old failures are forgiven
                entry["fails"] = 0
            entry["fails"] += 1
            entry["last"] = now
            if entry["fails"] >= max_attempts:
                entry["locked_until"] = now + lockout_seconds
                entry["fails"] = 0
            if len(self._state) > self._max_tracked:              # bound memory (attackers can invent usernames)
                for k in sorted(self._state, key=lambda k: self._state[k]["last"])[: len(self._state) - self._max_tracked]:
                    del self._state[k]

    def record_success(self, key: str) -> None:
        with self._lock:
            self._state.pop(key, None)
