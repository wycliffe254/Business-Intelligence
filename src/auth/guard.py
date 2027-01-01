"""Streamlit side of the login: call require_login() at the top of app.py and of EVERY page (each page is its own entry point).

Behaviour by configuration (see src/auth/config.py):
  oidc         -> sign in through your OpenID Connect provider (st.login); the person must also pass the [access] rules;
                  inactivity timeout; Sign out button. No passwords are handled by this app. (Recommended.)
  login        -> sign-in form until authenticated; inactivity timeout; Sign out button
  demo         -> banner on every page; bundled sample data only (no uploads)
  unconfigured -> setup instructions and st.stop(): nothing else is shown (fail closed)
Only a signed-in flag, the username and a last-activity time are kept in session state; passwords are never stored.
"""
from __future__ import annotations
import time
from dataclasses import dataclass
import streamlit as st
from src.auth.config import OIDC_SETUP_STEPS, SETUP_STEPS, AuthConfig, load_auth_config
from src.auth.oidc import GENERIC_DENIAL, authorize_identity
from src.auth.service import authenticate
from src.auth.throttle import LoginThrottle

USER_KEY, ACTIVE_KEY, NOTICE_KEY = "auth_user", "auth_last_active", "auth_notice"
DATA_KEYS = ("pipeline_result", "dataset_label", "column_maps")      # cleared on sign-out / expiry


@dataclass
class AuthSession:
    user: str
    demo: bool = False


@st.cache_resource
def _throttle() -> LoginThrottle:
    return LoginThrottle()          # one shared instance per server process


def _secrets_dict() -> dict:
    """st.secrets as a plain nested dict; {} if there is no secrets file."""
    try:
        s = st.secrets
        return s.to_dict() if hasattr(s, "to_dict") else {k: (dict(v) if hasattr(v, "items") else v) for k, v in s.items()}
    except Exception:  # noqa: BLE001  (missing secrets.toml, etc.)
        return {}


def _clear_session() -> None:
    for k in (USER_KEY, ACTIVE_KEY, *DATA_KEYS):
        st.session_state.pop(k, None)


def _show_login_form(cfg: AuthConfig) -> None:
    st.title("Sign in")
    st.caption("Explainable BI & Financial Health Decision Support System")
    notice = st.session_state.pop(NOTICE_KEY, None)
    if notice:
        st.info(notice)
    with st.form("login_form", clear_on_submit=True):
        username = st.text_input("Username")
        password = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Sign in")
    if submitted:
        result = authenticate(cfg, _throttle(), username, password)
        if result.ok:
            st.session_state[USER_KEY] = result.username
            st.session_state[ACTIVE_KEY] = time.time()
            st.rerun()
        st.error(result.message)


OIDC_CLAIMS = ("name", "email", "email_verified", "sub")


def _oidc_supported() -> bool:
    return hasattr(st, "login") and hasattr(st, "user") and hasattr(st, "logout")


def _identity() -> tuple[bool, dict]:
    """(is_logged_in, claims) from st.user, defensively (the object's shape differs a little between Streamlit versions)."""
    user = st.user
    if not getattr(user, "is_logged_in", False):
        return False, {}
    try:
        claims = dict(user.to_dict())
    except Exception:  # noqa: BLE001
        claims = {k: getattr(user, k, None) for k in OIDC_CLAIMS}
    return True, claims


def _oidc_sign_out() -> None:
    _clear_session()
    st.logout()


def _require_oidc(cfg: AuthConfig) -> AuthSession:
    if cfg.notice:
        st.info(cfg.notice)
    if not _oidc_supported():
        st.title("Streamlit upgrade required")
        st.error("OpenID Connect sign-in needs a newer Streamlit with authentication support. Run:  pip install -r requirements.txt  "
                 "(it installs streamlit[auth]) and restart. The app stays locked until then.")
        st.stop()
    logged_in, claims = _identity()
    if not logged_in:
        st.title("Sign in")
        st.caption("Explainable BI & Financial Health Decision Support System")
        notice = st.session_state.pop(NOTICE_KEY, None)
        if notice:
            st.info(notice)
        st.write("Sign in with your organisation account to continue.")
        for provider in cfg.providers:
            label = "Sign in" if provider is None else f"Sign in with {provider.replace('_', ' ').title()}"
            if st.button(label, key=f"oidc_{provider}"):
                if provider:
                    st.login(provider)
                else:
                    st.login()
        st.stop()

    allowed, _reason = authorize_identity(cfg.access, claims)
    who = claims.get("name") or claims.get("email") or "user"
    if not allowed:
        _clear_session()
        st.title("Access denied")
        st.error(GENERIC_DENIAL)
        if st.button("Sign out", key="auth_sign_out_denied"):
            st.logout()
        st.stop()

    now, last = time.time(), st.session_state.get(ACTIVE_KEY)
    if last and now - last > cfg.timeout_minutes * 60:                         # inactivity timeout within a browser session
        st.session_state[NOTICE_KEY] = f"Your session expired after {cfg.timeout_minutes:g} minutes of inactivity. Please sign in again."
        _oidc_sign_out()
        st.stop()
    st.session_state[ACTIVE_KEY] = now
    st.session_state[USER_KEY] = str(claims.get("email", who)).lower()
    with st.sidebar:
        st.caption(f"Signed in as **{who}**")
        if st.button("Sign out", key="auth_sign_out"):
            _oidc_sign_out()
            st.stop()
    return AuthSession(st.session_state[USER_KEY])

def is_authenticated() -> bool:
    """Side-effect-free check: True only if this session is currently allowed in. Draws NOTHING (no widgets)."""
    cfg = load_auth_config(_secrets_dict())
    if cfg.mode == "demo":
        return True
    if cfg.mode == "unconfigured":
        return False
    now, last = time.time(), st.session_state.get(ACTIVE_KEY)
    idle_ok = not (last and now - last > cfg.timeout_minutes * 60)
    if cfg.mode == "oidc":
        if not _oidc_supported():
            return False
        logged_in, claims = _identity()
        return bool(logged_in and authorize_identity(cfg.access, claims)[0] and idle_ok)
    user = st.session_state.get(USER_KEY)
    return bool(user and user in cfg.users and idle_ok)

def require_login() -> AuthSession:
    cfg = load_auth_config(_secrets_dict())
    if cfg.mode == "unconfigured":
        st.title("Sign-in not configured")
        st.error("This app is protected and will not show anything until sign-in is set up. " + cfg.problem)
        st.markdown("**Recommended: OpenID Connect (Google, Microsoft Entra ID, Okta, Auth0)**")
        st.code(OIDC_SETUP_STEPS, language="text")
        st.markdown("**Alternative for local or classroom use: password login**")
        st.code(SETUP_STEPS, language="text")
        st.stop()
    if cfg.mode == "oidc":
        return _require_oidc(cfg)
    if cfg.mode == "demo":
        st.warning("**Demo mode: login is disabled.** Only the bundled sample datasets are available and uploads are switched off. "
                   "Do not use this mode for real or sensitive data.")
        return AuthSession("demo", demo=True)

    now = time.time()
    user, last = st.session_state.get(USER_KEY), st.session_state.get(ACTIVE_KEY)
    if user and (user not in cfg.users):                                   # account removed while signed in
        _clear_session()
        user = None
    elif user and last and now - last > cfg.timeout_minutes * 60:          # inactivity timeout
        _clear_session()
        st.session_state[NOTICE_KEY] = f"Your session expired after {cfg.timeout_minutes:g} minutes of inactivity. Please sign in again."
        user = None
    if not user:
        _show_login_form(cfg)
        st.stop()
    st.session_state[ACTIVE_KEY] = now
    with st.sidebar:
        st.caption(f"Signed in as **{user}**")
        if st.button("Sign out", key="auth_sign_out"):
            _clear_session()
            st.rerun()
    return AuthSession(user)
