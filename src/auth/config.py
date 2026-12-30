"""Interpret the [login] section of .streamlit/secrets.toml.

Outcomes (checked in this order):
  oidc         : an [auth] section exists (Streamlit's OpenID Connect sign-in; RECOMMENDED). If it is incomplete or unsafe the app
                 is "unconfigured" (it never silently falls back to a weaker mode). OIDC always wins over demo mode.
  login        : users configured under [login.users] -> password login (simple local/classroom option)
  demo         : explicitly switched off with `[login] enabled = false` (bundled sample data only; banner on every page)
  unconfigured : no usable configuration -> the app REFUSES to show anything (fail closed)
"""
from __future__ import annotations
from collections.abc import Mapping
from dataclasses import dataclass, field
from src.auth.oidc import AccessRules, parse_oidc
from src.auth.passwords import ALGORITHM

OIDC_SETUP_STEPS = (
    "1. Register an OIDC application with your provider (Google, Microsoft Entra ID, Okta, Auth0) and set its redirect URI to\n"
    "   http://localhost:8501/oauth2callback  (use your https URL + /oauth2callback when deployed)\n"
    "2. Print a template:   python tools/oidc_setup.py template google      (or microsoft / okta / auth0)\n"
    "3. Print a cookie secret:   python tools/oidc_setup.py cookie-secret\n"
    "4. Put both, plus an [access] rule, into .streamlit/secrets.toml (keep it private)\n"
    "5. Check it without starting the app:   python tools/oidc_setup.py check\n"
    "6. Run:  streamlit run app.py"
)

SETUP_STEPS = (
    "1. In PowerShell, from the project folder:  New-Item -ItemType Directory -Force .streamlit\n"
    "2. Run:  python tools/generate_login_hash.py   (enter a username and password)\n"
    "3. Paste the printed block into .streamlit/secrets.toml (e.g. with notepad) and save it\n"
    "4. Restart the app:  streamlit run app.py\n"
    "(For a classroom demo without a login, put  [login]  and  enabled = false  in that file: only the bundled samples are then available.)"
)


@dataclass
class AuthConfig:
    mode: str                                   # "login" | "demo" | "unconfigured"
    users: dict = field(default_factory=dict)   # lower-case username -> stored hash
    timeout_minutes: float = 30.0
    max_failed_attempts: int = 5
    lockout_minutes: float = 5.0
    problem: str = ""
    providers: list = field(default_factory=list)   # OIDC: [None] (single provider) or provider names
    access: AccessRules | None = None                # OIDC: who is allowed in
    notice: str = ""


def _truthy(value, default=True) -> bool:
    if isinstance(value, str):
        return value.strip().lower() not in {"false", "0", "no", "off"}
    return default if value is None else bool(value)


def _number(value, default, minimum):
    try:
        return max(float(value), minimum)
    except (TypeError, ValueError):
        return default


def load_auth_config(secrets) -> AuthConfig:
    auth = secrets.get("auth") if isinstance(secrets, Mapping) else None
    if isinstance(auth, Mapping) and auth:
        settings = parse_oidc(auth, secrets.get("access"))
        if settings.problems:
            return AuthConfig("unconfigured", problem="OpenID Connect settings need attention: " + " ".join(settings.problems))
        notice = ""
        login = secrets.get("login")
        if isinstance(login, Mapping) and not _truthy(login.get("enabled"), True):
            notice = "The demo-mode setting ([login] enabled = false) is ignored because OIDC sign-in is configured."
        return AuthConfig("oidc", timeout_minutes=settings.access.session_timeout_minutes, providers=settings.providers,
                          access=settings.access, notice=notice)
    section = secrets.get("login") if isinstance(secrets, Mapping) else None
    if not isinstance(section, Mapping):
        return AuthConfig("unconfigured", problem="No [auth] (OpenID Connect) or [login] section was found in .streamlit/secrets.toml (or the file does not exist).")
    if not _truthy(section.get("enabled"), True):
        return AuthConfig("demo")
    raw_users = section.get("users")
    users = {}
    if isinstance(raw_users, Mapping):
        for name, stored in raw_users.items():
            if isinstance(stored, str) and stored.startswith(ALGORITHM + "$") and str(name).strip():
                users[str(name).strip().lower()] = stored
    if not users:
        return AuthConfig("unconfigured", problem="The [login.users] table is missing or contains no valid password hashes.")
    return AuthConfig(
        "login", users,
        timeout_minutes=_number(section.get("session_timeout_minutes"), 30.0, 1.0),
        max_failed_attempts=int(_number(section.get("max_failed_attempts"), 5, 1)),
        lockout_minutes=_number(section.get("lockout_minutes"), 5.0, 1.0))


def render_secrets_block(users: Mapping, *, timeout_minutes=30, max_failed_attempts=5, lockout_minutes=5, include_settings=True) -> str:
    """Text for secrets.toml (used by tools/generate_login_hash.py)."""
    lines = []
    if include_settings:
        lines += ["[login]", "enabled = true", f"session_timeout_minutes = {timeout_minutes}", f"max_failed_attempts = {max_failed_attempts}",
                  f"lockout_minutes = {lockout_minutes}", ""]
    lines.append("[login.users]")
    lines += [f'{name} = "{stored}"' for name, stored in users.items()]
    return "\n".join(lines) + "\n"
