import importlib.util, re, sys, tomllib
from pathlib import Path
from tests.helpers import *
from src.auth import passwords as pw
from src.auth.config import AuthConfig, load_auth_config, render_secrets_block
from src.auth.service import GENERIC_FAILURE, authenticate
from src.auth.throttle import LoginThrottle

ROOT = Path(__file__).resolve().parents[1]
FAST = 1000          # PBKDF2 iterations for fast tests only (real hashes use 600,000)
GOOD = "Correct-Horse-9"


def _cfg(**kw):
    users = {"alice": pw.hash_password(GOOD, iterations=FAST)}
    return AuthConfig("login", users, max_failed_attempts=kw.get("attempts", 3), lockout_minutes=kw.get("lockout", 5))


# ---------- hashing ----------
def test_hash_round_trip_and_wrong_password():
    h = pw.hash_password(GOOD, iterations=FAST)
    assert pw.verify_password(GOOD, h) and not pw.verify_password(GOOD + "x", h) and not pw.verify_password("", h)

def test_each_hash_uses_a_fresh_salt_and_hides_the_password():
    a, b = pw.hash_password(GOOD, iterations=FAST), pw.hash_password(GOOD, iterations=FAST)
    assert a != b and GOOD not in a and a.startswith("pbkdf2_sha256$1000$")

def test_default_iterations_meet_current_guidance():
    assert pw.DEFAULT_ITERATIONS >= 600_000

def test_malformed_or_tampered_hashes_never_verify_and_never_raise():
    good = pw.hash_password(GOOD, iterations=FAST)
    bad = ["", "garbage", "a$b$c", "pbkdf2_sha256$x$AAAA$AAAA", "md5$1000$AAAA$AAAA", "pbkdf2_sha256$0$AAAA$AAAA",
           "pbkdf2_sha256$99999999999$AAAA$AAAA", "pbkdf2_sha256$1000$!!!$!!!", good.replace("$1000$", "$1001$"), good[:-3], None, 123]
    for stored in bad:
        assert pw.verify_password(GOOD, stored) is False
    assert pw.verify_password(None, good) is False

def test_empty_password_cannot_be_hashed():
    for bad in ["", None]:
        try:
            pw.hash_password(bad)
            assert False
        except ValueError:
            pass

def test_password_strength_rules():
    assert pw.check_password_strength("short1A") and pw.check_password_strength("alllowercase123") and pw.check_password_strength("NoDigitsHereAtAll")
    assert pw.check_password_strength(GOOD) is None


# ---------- configuration (fail closed) ----------
def test_missing_or_empty_configuration_is_unconfigured_not_open():
    for secrets in [None, {}, {"login": None}, {"login": {}}, {"login": {"enabled": True}}, {"login": {"users": {}}},
                    {"login": {"users": {"bob": "plain-text-password"}}}, {"other": 1}]:
        assert load_auth_config(secrets).mode == "unconfigured", secrets

def test_login_mode_with_valid_users_and_bounds_on_settings():
    h = pw.hash_password(GOOD, iterations=FAST)
    cfg = load_auth_config({"login": {"users": {"Alice": h, "bad": "nope"}, "session_timeout_minutes": 0, "max_failed_attempts": "x", "lockout_minutes": 10}})
    assert cfg.mode == "login" and list(cfg.users) == ["alice"]          # lower-cased, invalid entry ignored
    assert cfg.timeout_minutes >= 1 and cfg.max_failed_attempts == 5 and cfg.lockout_minutes == 10

def test_demo_mode_only_when_explicitly_disabled():
    for flag in [False, "false", "False", "off", "0"]:
        assert load_auth_config({"login": {"enabled": flag}}).mode == "demo", flag
    assert load_auth_config({"login": {"enabled": True, "users": {}}}).mode == "unconfigured"

def test_generated_secrets_block_is_valid_toml_and_loads():
    h = pw.hash_password(GOOD, iterations=FAST)
    parsed = tomllib.loads(render_secrets_block({"alice": h}))
    assert load_auth_config(parsed).mode == "login" and load_auth_config(parsed).users["alice"] == h
    assert "login" in tomllib.loads(render_secrets_block({"bob": h}, include_settings=False))


# ---------- authentication decisions ----------
def test_correct_login_succeeds_and_username_is_case_insensitive():
    r = authenticate(_cfg(), LoginThrottle(), "  ALICE ", GOOD)
    assert r.ok and r.username == "alice"

def test_wrong_password_and_unknown_user_give_the_same_generic_message():
    t, c = LoginThrottle(), _cfg()
    a, b = authenticate(c, t, "alice", "wrong"), authenticate(c, t, "nobody", "wrong")
    assert not a.ok and not b.ok and a.message == b.message == GENERIC_FAILURE

def test_empty_credentials_fail():
    t, c = LoginThrottle(), _cfg()
    assert not authenticate(c, t, "", "").ok and not authenticate(c, t, "alice", "").ok and not authenticate(c, t, "", GOOD).ok

def test_unknown_user_still_costs_a_full_hash_verification(monkeypatch=None):
    import src.auth.service as svc
    calls = []
    real = svc.verify_password
    svc.verify_password = lambda p, s: (calls.append(1), real(p, s))[1]
    try:
        authenticate(_cfg(), LoginThrottle(), "nobody", "x")
        authenticate(_cfg(), LoginThrottle(), "alice", "x")
    finally:
        svc.verify_password = real
    assert len(calls) == 2          # same work for a nonexistent username (no timing oracle)

def test_lockout_blocks_even_the_correct_password_then_expires():
    t, c = LoginThrottle(), _cfg(attempts=3, lockout=5)
    for i in range(3):
        authenticate(c, t, "alice", "wrong", now=1000.0 + i)
    blocked = authenticate(c, t, "alice", GOOD, now=1010.0)
    assert not blocked.ok and blocked.locked and "Too many" in blocked.message
    assert authenticate(c, t, "alice", GOOD, now=1010.0 + 5 * 60 + 2).ok

def test_lockout_is_per_username_and_also_applies_to_invented_usernames():
    t, c = LoginThrottle(), _cfg(attempts=2)
    for _ in range(2):
        authenticate(c, t, "ghost", "x", now=1.0)
    assert authenticate(c, t, "ghost", "x", now=2.0).locked          # no way to tell it never existed
    assert authenticate(c, t, "alice", GOOD, now=2.0).ok            # other accounts unaffected

def test_success_resets_failure_count():
    t, c = LoginThrottle(), _cfg(attempts=3)
    authenticate(c, t, "alice", "x", now=1.0); authenticate(c, t, "alice", "x", now=2.0)
    assert authenticate(c, t, "alice", GOOD, now=3.0).ok
    authenticate(c, t, "alice", "x", now=4.0); authenticate(c, t, "alice", "x", now=5.0)
    assert authenticate(c, t, "alice", GOOD, now=6.0).ok            # would be locked if the count had not reset

def test_throttle_memory_is_bounded():
    t = LoginThrottle(max_tracked=50)
    for i in range(500):
        t.record_failure(f"user{i}", 5, 300, now=float(i))
    assert len(t._state) <= 50


# ---------- every page is guarded; secrets are not in the repo ----------
def _entry_points():
    return ["app.py"] + sorted(str(p.relative_to(ROOT)) for p in (ROOT / "pages").glob("*.py"))

def test_every_entry_point_calls_require_login_before_anything_else():
    for f in _entry_points():
        src = (ROOT / f).read_text()
        assert "require_login()" in src, f
        guard_at = src.index("require_login()")
        for risky in ["get_result()", "load_csv(", "run_pipeline(", "st.dataframe(", "st.download_button("]:
            if risky in src:
                assert guard_at < src.index(risky), f"{f}: {risky} appears before the login check"

def test_get_result_is_itself_guarded():
    assert "require_login()" in (ROOT / "src/ui_state.py").read_text().split("def get_result")[1].split("def ")[0]

def test_secrets_file_is_gitignored_and_example_has_no_real_hash():
    assert ".streamlit/secrets.toml" in (ROOT / ".gitignore").read_text()
    example = (ROOT / ".streamlit/secrets.toml.example").read_text()
    assert not re.search(r"pbkdf2_sha256\$\d+\$[A-Za-z0-9+/=]{10,}\$", example)
    assert not (ROOT / ".streamlit/secrets.toml").exists(), "a real secrets file must never ship in the project"

def test_no_password_hashes_or_plaintext_credentials_in_shipped_source():
    pattern = re.compile(r"pbkdf2_sha256\$\d+\$[A-Za-z0-9+/=]{16,}\$[A-Za-z0-9+/=]{20,}")
    for folder in ["src", "pages", "tools", "config", "docs"]:
        for p in (ROOT / folder).rglob("*"):
            if p.is_file() and p.suffix in {".py", ".md", ".toml", ".txt"}:
                assert not pattern.search(p.read_text()), p

def test_passwords_are_never_stored_in_session_state_by_the_guard():
    src = (ROOT / "src/auth/guard.py").read_text()
    assert "session_state[" in src and not re.search(r"session_state\[[^\]]*(pass|pwd)[^\]]*\]\s*=", src, re.I)


# ---------- the real guard code, end to end (stubbed streamlit) ----------
def test_guard_end_to_end_scenarios_via_page_harness():
    spec = importlib.util.spec_from_file_location("smoke_pages", ROOT / "tools" / "smoke_test_pages.py")
    mod = importlib.util.module_from_spec(spec)
    saved = {k: sys.modules.get(k) for k in ["streamlit", "streamlit.components", "streamlit.components.v1", "plotly", "plotly.graph_objects", "plotly.express", "src.ui_state", "src.auth.guard"]}
    try:
        spec.loader.exec_module(mod)
        assert mod.run_auth_scenarios() == []
    finally:
        for k, v in saved.items():
            sys.modules.pop(k, None)
            if v is not None:
                sys.modules[k] = v


def test_hash_tool_stdout_is_pure_toml_that_logs_in(tmp_path=None):
    """Prompts must go to stderr so `python tools/generate_login_hash.py > block.toml` produces a valid file."""
    import subprocess
    out = subprocess.run([sys.executable, str(ROOT / "tools" / "generate_login_hash.py"), "--iterations", "100000"],
                         input="Alice\nCorrect-Horse-9\nCorrect-Horse-9\n", capture_output=True, text=True, cwd=ROOT).stdout
    cfg = load_auth_config(tomllib.loads(out))
    assert cfg.mode == "login" and "alice" in cfg.users and GOOD not in out
    assert authenticate(cfg, LoginThrottle(), "Alice", GOOD).ok

def test_hash_tool_rejects_weak_and_mismatched_passwords():
    import subprocess
    run = lambda inp: subprocess.run([sys.executable, str(ROOT / "tools" / "generate_login_hash.py")], input=inp, capture_output=True, text=True, cwd=ROOT)
    for inp in ["bob\nshort\nshort\n", "bob\nCorrect-Horse-9\nCorrect-Horse-8\n", "b ob\n"]:
        r = run(inp)
        assert r.returncode != 0 and "pbkdf2" not in r.stdout
