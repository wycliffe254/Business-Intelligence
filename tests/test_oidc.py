import importlib.util, subprocess, sys, tomllib
from pathlib import Path
from tests.helpers import *
from src.auth.config import load_auth_config
from src.auth.oidc import GENERIC_DENIAL, AccessRules, authorize_identity, parse_oidc

ROOT = Path(__file__).resolve().parents[1]
SECRET = "GOCSPX-AbCdEfGhIjKlMnOpQrStUv"
COOKIE = "Kf3Lm9Qw2Zr8Tp5Vb1Nc7Hd4Sg6Yj0Xa-Rt8Uw3Ei5Oq"


def auth(**kw):
    a = {"redirect_uri": "http://localhost:8501/oauth2callback", "cookie_secret": COOKIE, "client_id": "1234567890-abc.apps.googleusercontent.com",
         "client_secret": SECRET, "server_metadata_url": "https://accounts.google.com/.well-known/openid-configuration"}
    a.update(kw)
    return a


def cfg(access=None, **kw):
    return load_auth_config({"auth": auth(**kw), "access": {"allowed_emails": ["owner@company.co.ke"]} if access is None else access})


# ---------- configuration validation: fail closed ----------
def test_valid_single_provider_configuration():
    c = cfg()
    assert c.mode == "oidc" and c.providers == [None] and c.access.allowed_emails == {"owner@company.co.ke"}

def test_valid_multiple_named_providers():
    a = {"redirect_uri": "https://app.example.org/oauth2callback", "cookie_secret": COOKIE,
         "google": {"client_id": "g-1234567890", "client_secret": SECRET, "server_metadata_url": "https://accounts.google.com/.well-known/openid-configuration"},
         "microsoft": {"client_id": "m-1234567890", "client_secret": SECRET + "z", "server_metadata_url": "https://login.microsoftonline.com/abc-tenant/v2.0/.well-known/openid-configuration"}}
    c = load_auth_config({"auth": a, "access": {"allowed_domains": ["company.co.ke"]}})
    assert c.mode == "oidc" and c.providers == ["google", "microsoft"]

def test_unedited_template_values_are_all_rejected():
    for key, value in [("client_id", "from-your-identity-provider"), ("client_secret", "from-your-identity-provider"), ("cookie_secret", "a-long-random-secret"),
                       ("client_id", "<from your identity provider>"), ("client_id", ""), ("client_secret", None), ("cookie_secret", "short-but-unique-9"),
                       ("server_metadata_url", "<https://x/.well-known/openid-configuration>")]:
        assert cfg(**{key: value}).mode == "unconfigured", (key, value)

def test_redirect_uri_rules():
    assert cfg(redirect_uri="https://app.company.co.ke/oauth2callback").mode == "oidc"
    assert cfg(redirect_uri="http://127.0.0.1:8501/oauth2callback").mode == "oidc"
    for bad in ["http://app.company.co.ke/oauth2callback", "https://app.company.co.ke/", "https://app.company.co.ke/callback", "ftp://localhost/oauth2callback", None]:
        assert cfg(redirect_uri=bad).mode == "unconfigured", bad

def test_metadata_url_must_be_https_openid_configuration():
    for bad in ["http://accounts.google.com/.well-known/openid-configuration", "https://accounts.google.com/", "not a url", None]:
        assert cfg(server_metadata_url=bad).mode == "unconfigured", bad

def test_a_broken_auth_section_never_falls_back_to_a_weaker_mode():
    from src.auth.passwords import hash_password
    secrets = {"auth": auth(client_id="<from your identity provider>"), "access": {"allowed_emails": ["a@b.co"]},
               "login": {"users": {"bob": hash_password("Correct-Horse-9", iterations=1000)}}}
    assert load_auth_config(secrets).mode == "unconfigured"
    secrets["login"] = {"enabled": False}
    assert load_auth_config(secrets).mode == "unconfigured"

def test_no_access_rule_is_refused_unless_explicitly_waived():
    assert cfg(access={}).mode == "unconfigured" and "access rule" in cfg(access={}).problem.lower()
    assert cfg(access={"allowed_emails": []}).mode == "unconfigured"
    assert cfg(access={"allow_any_authenticated": "yes"}).mode == "unconfigured"          # must be the real boolean true
    assert cfg(access={"allow_any_authenticated": True}).mode == "oidc"

def test_oidc_wins_over_demo_flag_and_says_so():
    c = load_auth_config({"auth": auth(), "access": {"allowed_emails": ["a@b.co"]}, "login": {"enabled": False}})
    assert c.mode == "oidc" and "ignored" in c.notice

def test_problem_messages_never_contain_secret_values():
    bad = load_auth_config({"auth": auth(client_id="<x>", cookie_secret="short")})
    assert bad.mode == "unconfigured" and SECRET not in bad.problem and COOKIE not in bad.problem and "short" not in bad.problem.split("at least")[0].replace("cookie_secret", "")


# ---------- authorisation decisions ----------
def R(**kw): return AccessRules(**kw)

def test_exact_email_match_is_case_and_space_insensitive():
    r = R(allowed_emails={"owner@company.co.ke"})
    assert authorize_identity(r, {"email": "  Owner@Company.co.ke ", "email_verified": True})[0]
    assert not authorize_identity(r, {"email": "owner2@company.co.ke", "email_verified": True})[0]
    assert not authorize_identity(r, {"email": "owner@company.co.ke.evil.io", "email_verified": True})[0]

def test_domain_rule_matches_only_the_exact_domain():
    r = R(allowed_domains={"good.com"})
    ok = lambda e: authorize_identity(r, {"email": e, "email_verified": True})[0]
    assert ok("ann@good.com") and ok("ANN@GOOD.COM")
    assert not ok("ann@good.com.evil.io") and not ok("ann@notgood.com") and not ok("ann@sub.good.com") and not ok("good.com@evil.io") and not ok("ann")

def test_email_must_be_verified_by_default():
    r = R(allowed_emails={"a@b.co"})
    assert not authorize_identity(r, {"email": "a@b.co", "email_verified": False})[0]
    assert not authorize_identity(r, {"email": "a@b.co"})[0]
    assert authorize_identity(r, {"email": "a@b.co", "email_verified": "true"})[0]
    assert authorize_identity(R(allowed_emails={"a@b.co"}, require_verified_email=False), {"email": "a@b.co"})[0]

def test_missing_or_malformed_claims_are_denied():
    r = R(allowed_emails={"a@b.co"}, allow_any_authenticated=True)
    for claims in [{}, {"email": None}, {"email": ""}, {"email": "no-at-sign", "email_verified": True}, {"name": "X", "email_verified": True}]:
        assert not authorize_identity(r, claims)[0], claims

def test_denial_message_reveals_nothing_about_the_rules():
    assert "allow" not in GENERIC_DENIAL.lower() and "@" not in GENERIC_DENIAL and "domain" not in GENERIC_DENIAL.lower()


# ---------- project hygiene ----------
def test_requirements_include_the_streamlit_auth_extra():
    reqs = (ROOT / "requirements.txt").read_text()
    assert "streamlit[auth]" in reqs and "1.42" in reqs

def test_secrets_example_documents_oidc_and_contains_no_real_values():
    ex = (ROOT / ".streamlit/secrets.toml.example").read_text()
    assert "[auth]" in ex and "[access]" in ex and "oauth2callback" in ex
    assert load_auth_config(tomllib.loads(ex)).mode == "unconfigured"          # copying it unedited must NOT work

def test_oidc_tool_template_check_and_cookie_secret():
    tool = [sys.executable, str(ROOT / "tools" / "oidc_setup.py")]
    run = lambda *a: subprocess.run(tool + list(a), capture_output=True, text=True, cwd=ROOT)
    s1, s2 = run("cookie-secret").stdout.strip(), run("cookie-secret").stdout.strip()
    assert len(s1) >= 32 and s1 != s2
    for provider in ["google", "microsoft", "okta", "auth0"]:
        t = run("template", provider)
        assert t.returncode == 0 and "[auth]" in t.stdout and "openid-configuration" in t.stdout and "[access]" in t.stdout
        assert tomllib.loads(t.stdout)["auth"]["redirect_uri"].endswith("/oauth2callback")
    assert run("template", "nonsense").returncode == 2

def test_oidc_check_tool_accepts_a_good_file_and_refuses_placeholders(tmp_path=None):
    import tempfile
    d = Path(tempfile.mkdtemp())
    good = d / "good.toml"
    good.write_text(f'[auth]\nredirect_uri="http://localhost:8501/oauth2callback"\ncookie_secret="{COOKIE}"\nclient_id="1234567890-abc"\nclient_secret="{SECRET}"\n'
                    'server_metadata_url="https://accounts.google.com/.well-known/openid-configuration"\n[access]\nallowed_emails=["a@b.co"]\n')
    r = subprocess.run([sys.executable, str(ROOT / "tools/oidc_setup.py"), "check", str(good)], capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0 and "oidc" in r.stdout and SECRET not in r.stdout and COOKIE not in r.stdout
    tpl = subprocess.run([sys.executable, str(ROOT / "tools/oidc_setup.py"), "template", "google"], capture_output=True, text=True, cwd=ROOT).stdout
    (d / "tpl.toml").write_text(tpl)
    r = subprocess.run([sys.executable, str(ROOT / "tools/oidc_setup.py"), "check", str(d / "tpl.toml")], capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 1 and "placeholder" in r.stdout
    assert subprocess.run([sys.executable, str(ROOT / "tools/oidc_setup.py"), "check", str(d / "missing.toml")], capture_output=True, text=True, cwd=ROOT).returncode == 1


# ---------- the real guard, end to end ----------
def test_oidc_guard_end_to_end_scenarios_via_page_harness():
    spec = importlib.util.spec_from_file_location("smoke_pages_oidc", ROOT / "tools" / "smoke_test_pages.py")
    mod = importlib.util.module_from_spec(spec)
    keys = ["streamlit", "streamlit.components", "streamlit.components.v1", "plotly", "plotly.graph_objects", "plotly.express", "src.ui_state", "src.auth.guard"]
    saved = {k: sys.modules.get(k) for k in keys}
    try:
        spec.loader.exec_module(mod)
        assert mod.run_oidc_scenarios() == []
    finally:
        for k, v in saved.items():
            sys.modules.pop(k, None)
            if v is not None:
                sys.modules[k] = v


def test_template_out_writes_utf8_and_never_overwrites():
    import tempfile
    d = Path(tempfile.mkdtemp())
    target = d / "sub" / "secrets.toml"
    tool = [sys.executable, str(ROOT / "tools" / "oidc_setup.py"), "template", "microsoft", "--out", str(target)]
    r = subprocess.run(tool, capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0 and target.exists()
    raw = target.read_bytes()
    assert not raw.startswith((b"\xff\xfe", b"\xfe\xff", b"\xef\xbb\xbf")) and b"\x00" not in raw          # plain UTF-8, no BOM, not UTF-16
    assert "login.microsoftonline.com" in raw.decode("utf-8") and tomllib.loads(raw.decode("utf-8"))["auth"]
    target.write_text("# my real settings\n")
    r2 = subprocess.run(tool, capture_output=True, text=True, cwd=ROOT)
    assert r2.returncode == 1 and target.read_text() == "# my real settings\n"                              # untouched
    assert subprocess.run(tool + ["--force"], capture_output=True, text=True, cwd=ROOT).returncode == 0

def test_check_tool_tolerates_a_utf8_bom_from_notepad():
    import tempfile
    d = Path(tempfile.mkdtemp()) / "s.toml"
    d.write_bytes(b"\xef\xbb\xbf" + (f'[auth]\nredirect_uri="http://localhost:8501/oauth2callback"\ncookie_secret="{COOKIE}"\nclient_id="1234567890-abc"\n'
                                      f'client_secret="{SECRET}"\nserver_metadata_url="https://accounts.google.com/.well-known/openid-configuration"\n'
                                      '[access]\nallowed_emails=["a@b.co"]\n').encode())
    r = subprocess.run([sys.executable, str(ROOT / "tools/oidc_setup.py"), "check", str(d)], capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0 and "oidc" in r.stdout
