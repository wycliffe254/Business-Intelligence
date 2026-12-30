"""OpenID Connect (OIDC) settings validation and the app-level authorisation decision. No Streamlit dependency.

Streamlit's built-in st.login() performs the actual OIDC sign-in with the identity provider (Google, Microsoft Entra ID, Okta,
Auth0 ...) using the [auth] section of .streamlit/secrets.toml. This module (1) refuses to start with placeholder or unsafe
values and (2) decides whether the AUTHENTICATED person may use this application. Authentication proves who someone is; it does not
decide who is allowed in, so an explicit rule is required (see [access]).
"""
from __future__ import annotations
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlparse

MIN_COOKIE_SECRET_LENGTH = 32
CALLBACK_PATH = "/oauth2callback"
LOCAL_HOSTS = {"localhost", "127.0.0.1"}
PLACEHOLDER_PATTERNS = re.compile(r"(<[^>]*>|from-your|a-long-random|your-|changeme|change-me|example\.com|xxxx|placeholder|replace)", re.I)
PROVIDER_KEYS = ("client_id", "client_secret", "server_metadata_url")
GENERIC_DENIAL = "Your account is not authorised to use this application. Please contact the administrator."

# Metadata URL shapes, used only by tools/oidc_setup.py to print templates
METADATA_TEMPLATES = {
    "google": "https://accounts.google.com/.well-known/openid-configuration",
    "microsoft": "https://login.microsoftonline.com/<TENANT_ID>/v2.0/.well-known/openid-configuration",
    "okta": "https://<YOUR_OKTA_DOMAIN>/.well-known/openid-configuration",
    "auth0": "https://<YOUR_TENANT>.auth0.com/.well-known/openid-configuration",
}


@dataclass
class AccessRules:
    allowed_emails: set = field(default_factory=set)
    allowed_domains: set = field(default_factory=set)
    allow_any_authenticated: bool = False
    require_verified_email: bool = True
    session_timeout_minutes: float = 30.0

    @property
    def has_rule(self) -> bool:
        return bool(self.allowed_emails or self.allowed_domains or self.allow_any_authenticated)


@dataclass
class OidcSettings:
    providers: list                     # [None] for the single-provider [auth] form, else provider names for [auth.<name>]
    access: AccessRules
    problems: list = field(default_factory=list)


def _is_placeholder(value) -> bool:
    return not isinstance(value, str) or not value.strip() or bool(PLACEHOLDER_PATTERNS.search(value))


def _lower_set(values) -> set:
    if isinstance(values, str):
        values = [values]
    return {str(v).strip().lower() for v in (values or []) if str(v).strip()}


def _check_provider(block: Mapping, label: str) -> list:
    out = []
    for key in PROVIDER_KEYS:
        if _is_placeholder(block.get(key)):
            out.append(f"{label}{key} is missing or still a placeholder.")
    url = block.get("server_metadata_url")
    if isinstance(url, str) and not _is_placeholder(url):
        p = urlparse(url)
        if p.scheme != "https" or not p.netloc or not p.path.endswith("openid-configuration"):
            out.append(f"{label}server_metadata_url must be an https URL ending in openid-configuration.")
    return out


def parse_oidc(auth_section: Mapping, access_section) -> OidcSettings:
    """Validate the [auth] (+ optional [access]) sections. Any problem -> the caller treats the app as unconfigured."""
    problems = []
    redirect = auth_section.get("redirect_uri")
    if _is_placeholder(redirect):
        problems.append("redirect_uri is missing or still a placeholder.")
    else:
        u = urlparse(redirect)
        local = u.scheme == "http" and (u.hostname or "") in LOCAL_HOSTS
        if not (u.scheme == "https" or local):
            problems.append("redirect_uri must use https (plain http is only allowed for localhost during development).")
        if u.path.rstrip("/") != CALLBACK_PATH:
            problems.append(f"redirect_uri must end with {CALLBACK_PATH}.")
    secret = auth_section.get("cookie_secret")
    if _is_placeholder(secret) or len(str(secret)) < MIN_COOKIE_SECRET_LENGTH:
        problems.append(f"cookie_secret must be a unique random value of at least {MIN_COOKIE_SECRET_LENGTH} characters "
                        "(generate one with: python tools/oidc_setup.py cookie-secret).")

    named = {k: v for k, v in auth_section.items() if isinstance(v, Mapping)}
    if named:
        providers = sorted(named)
        for name in providers:
            problems += _check_provider(named[name], f"[auth.{name}] ")
    else:
        providers = [None]
        problems += _check_provider(auth_section, "")

    a = access_section if isinstance(access_section, Mapping) else {}
    rules = AccessRules(
        allowed_emails=_lower_set(a.get("allowed_emails")), allowed_domains={d.lstrip("@") for d in _lower_set(a.get("allowed_domains"))},
        allow_any_authenticated=a.get("allow_any_authenticated") is True,
        require_verified_email=a.get("require_verified_email") is not False)
    try:
        rules.session_timeout_minutes = max(float(a.get("session_timeout_minutes", 30)), 1.0)
    except (TypeError, ValueError):
        rules.session_timeout_minutes = 30.0
    if not rules.has_rule:
        problems.append("No access rule: add allowed_emails and/or allowed_domains under [access] (or set allow_any_authenticated = true "
                        "ONLY if your identity provider already restricts who can sign in). Without this, anyone the provider authenticates "
                        "would be let in, e.g. any Google account.")
    return OidcSettings(providers, rules, problems)


def authorize_identity(rules: AccessRules, claims: Mapping) -> tuple[bool, str]:
    """Decide whether an authenticated identity may use the app. Returns (allowed, internal_reason). The reason is for logging/tests;
    users only ever see GENERIC_DENIAL so the rules are not revealed."""
    email = str(claims.get("email") or "").strip().lower()
    if "@" not in email:
        return False, "no email claim"
    verified = claims.get("email_verified")
    if rules.require_verified_email and not (verified is True or str(verified).lower() == "true"):
        return False, "email not verified"
    if rules.allow_any_authenticated:
        return True, "any authenticated user"
    if email in rules.allowed_emails:
        return True, "email allow-listed"
    domain = email.rsplit("@", 1)[1]
    if domain in rules.allowed_domains:           # exact match: 'good.com' never matches 'good.com.evil.io' or 'notgood.com'
        return True, "domain allow-listed"
    return False, "not on allow-list"
