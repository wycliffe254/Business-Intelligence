"""
Executes app.py and every page script against several datasets using lightweight stand-ins for streamlit and plotly.
This does NOT test the visual layout; it catches runtime errors (KeyError, NaN formatting, empty-data crashes) in page code.

    python tools/smoke_test_pages.py
"""
import io, os, runpy, sys, traceback
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))


class Stub:
    def __call__(self, *a, **k): return Stub()
    def __getattr__(self, n): return Stub()
    def __enter__(self): return Stub()
    def __exit__(self, *a): return False
    def __iter__(self): return iter([])
    def __bool__(self): return False


class StopPage(Exception):
    pass


class Rerun(Exception):
    pass


class FakeUser:
    """Stand-in for st.user: signed out unless claims are given."""
    def __init__(self, claims=None):
        self.is_logged_in = claims is not None
        self._claims = dict(claims or {})
    def to_dict(self): return {"is_logged_in": self.is_logged_in, **self._claims}
    def __getattr__(self, n):
        if n.startswith("_"): raise AttributeError(n)
        return self._claims.get(n)


class FakeUpload:
    def __init__(self, text, name="upload.csv"):
        self._b, self.name = text.encode(), name
    def getvalue(self): return self._b


class FakeSt(ModuleType):
    def __init__(self):
        super().__init__("streamlit")
        self.session_state, self.upload = {}, None
        self.secrets, self.inputs, self.submit, self.calls, self.uploader_calls, self._singletons = {}, {}, False, [], 0, {}
        self.user, self.pressed, self.login_calls, self.logout_calls = FakeUser(), set(), [], 0
        self.sidebar = self
        self.components = ModuleType("streamlit.components"); self.components.v1 = Stub()
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def columns(self, spec, **k): return [Stub() for _ in range(spec if isinstance(spec, int) else len(spec))]
    def tabs(self, labels): return [Stub() for _ in labels]
    def selectbox(self, label, options, **k): return list(options)[0]
    def multiselect(self, *a, **k): return []
    def date_input(self, label, value=None, **k): return value
    def file_uploader(self, *a, **k):
        self.uploader_calls += 1
        return self.upload
    def text_input(self, label, **k): return self.inputs.get(label, "")
    def form_submit_button(self, *a, **k): return self.submit
    def rerun(self): raise Rerun()
    def cache_resource(self, f=None, **k):
        def deco(fn):
            return lambda *a, **kw: self._singletons.setdefault(fn.__name__, fn(*a, **kw))
        return deco(f) if callable(f) else deco
    def _record(self, kind, text): self.calls.append((kind, str(text)))
    def error(self, text="", *a, **k): self._record("error", text); return Stub()
    def warning(self, text="", *a, **k): self._record("warning", text); return Stub()
    def info(self, text="", *a, **k): self._record("info", text); return Stub()
    def stop(self): raise StopPage()
    def cache_data(self, *a, **k):
        return (lambda f: f) if not (a and callable(a[0])) else a[0]
    def download_button(self, *a, **k): return False
    def button(self, label="", *a, **k): return label in self.pressed
    def login(self, provider=None): self.login_calls.append(provider)
    def logout(self):
        self.logout_calls += 1
        self.user = FakeUser()
    def __getattr__(self, n):
        if n.startswith("__"): raise AttributeError(n)
        return Stub()


TEST_USER, TEST_PASSWORD = "tester", "Correct-Horse-9"


def login_secrets(**extra):
    from src.auth.passwords import hash_password
    section = {"enabled": True, "users": {TEST_USER: hash_password(TEST_PASSWORD, iterations=1000)}, "max_failed_attempts": 3}
    section.update(extra)
    return {"login": section}


class OldFakeSt(FakeSt):
    """A Streamlit without st.login / st.user / st.logout (older than 1.42)."""
    _MISSING = ("login", "logout", "user")

    def __getattribute__(self, name):
        if name in OldFakeSt._MISSING:
            raise AttributeError(name)
        return super().__getattribute__(name)

    def __getattr__(self, name):          # the catch-all stand-in must not "invent" the missing functions either
        if name in OldFakeSt._MISSING:
            raise AttributeError(name)
        return super().__getattr__(name)


def install(secrets=None, authed=True, cls=None):
    import time
    st = (cls or FakeSt)()
    st.secrets = login_secrets() if secrets is None else secrets
    if authed and secrets is None:
        st.session_state.update({"auth_user": TEST_USER, "auth_last_active": time.time()})
    sys.modules["streamlit"] = st
    sys.modules["streamlit.components"] = st.components
    sys.modules["streamlit.components.v1"] = st.components.v1
    for m in ["plotly", "plotly.graph_objects", "plotly.express"]:
        sys.modules[m] = Stub() if m != "plotly" else ModuleType("plotly")
    sys.modules["plotly"].graph_objects = sys.modules["plotly.graph_objects"]
    sys.modules["plotly"].express = sys.modules["plotly.express"]
    return st


DATASETS = {
    "original sample": None,
    "synthetic sample": (ROOT / "data/sample/thika_road_hardware_agrovet_synthetic_dataset.csv").read_text(),
    "partial: date+item+sales": "Date,Item,Sales\n" + "\n".join(f"2025-{m:02d}-05,Cement,{1000 + m * 40}" for m in range(1, 9)) + "\n",
    "partial: sales+cogs+expenses": "date,type,net_sales_kes,cogs_kes,expense_amount_kes\n" + "\n".join(
        f"2025-{m:02d}-10,SALE,{1000 + m * 50},{700 + m * 20},0\n2025-{m:02d}-15,EXPENSE,0,0,{150 + m}" for m in range(1, 9)) + "\n",
    "combined Amount + Type": "Date,Description,Amount (KES),Type\n" + "\n".join(
        f"2025-{m:02d}-05,Cement,{2000 + m * 50},Income\n2025-{m:02d}-20,Rent,{900 + m},Expense" for m in range(1, 9)) + "\n",
    "partial: expenses only": "date,expense_amount_kes\n2025-01-05,100\n2025-02-05,200\n",
}


def run_all():
    failures = 0
    for label, csv in DATASETS.items():
        st = install()
        for mod in [m for m in list(sys.modules) if m.startswith("src.") or m == "src"]:
            if mod != "src.ui_state":
                pass
        for _m in ("src.ui_state", "src.auth.guard"):
            sys.modules.pop(_m, None)
        if csv is not None:
            st.upload = FakeUpload(csv)
        scripts = ["app.py"] + sorted(str(p.relative_to(ROOT)) for p in (ROOT / "pages").glob("*.py"))
        for script in scripts:
            try:
                runpy.run_path(str(ROOT / script), run_name="__main__")
                status = "ok"
            except StopPage:
                status = "ok (st.stop)"
            except Exception:
                status = "ERROR"
                failures += 1
                print(f"[{label}] {script}: ERROR"); traceback.print_exc()
            if status == "ERROR":
                continue
        print(f"[{label}] finished")
    print("SMOKE TEST:", "FAILED" if failures else "all pages ran without runtime errors")
    return failures


def _run_script(script):
    """Run one script like Streamlit would: st.stop() ends it, st.rerun() re-executes it (once)."""
    for _ in range(2):
        try:
            runpy.run_path(str(ROOT / script), run_name="__main__")
            return "ran"
        except StopPage:
            return "stopped"
        except Rerun:
            continue
    return "rerun-loop"


def oidc_secrets(access=None, **auth_extra):
    auth = {"redirect_uri": "http://localhost:8501/oauth2callback", "cookie_secret": "Kf3Lm9Qw2Zr8Tp5Vb1Nc7Hd4Sg6Yj0Xa-Rt8Uw3Ei5Oq",
            "client_id": "1234567890-abcdefg.apps.googleusercontent.com", "client_secret": "GOCSPX-AbCdEfGhIjKlMnOpQrStUv",
            "server_metadata_url": "https://accounts.google.com/.well-known/openid-configuration"}
    auth.update(auth_extra)
    return {"auth": auth, "access": access if access is not None else {"allowed_emails": ["owner@company.co.ke"]}}


def run_oidc_scenarios():
    """Exercise the OIDC branch of the real guard. Returns a list of failure descriptions (empty = all good)."""
    import time
    problems = []
    scripts = ["app.py"] + sorted(str(p.relative_to(ROOT)) for p in (ROOT / "pages").glob("*.py"))
    OWNER = {"email": "owner@company.co.ke", "email_verified": True, "name": "Owner"}

    def fresh(secrets, claims=None, cls=None):
        for m in ("src.ui_state", "src.auth.guard"):
            sys.modules.pop(m, None)
        st = install(secrets, authed=False, cls=cls)
        st.user = FakeUser(claims)
        return st

    def all_stop(st, label):
        for sc in scripts:
            if _run_script(sc) != "stopped":
                problems.append(f"{label}: {sc} did not stop")
        if "pipeline_result" in st.session_state:
            problems.append(f"{label}: data was loaded")

    # a. placeholders / unsafe values -> refuse everywhere, show setup help, never call st.login
    bad = oidc_secrets(client_id="<from your identity provider>", cookie_secret="short", redirect_uri="http://example.org/oauth2callback")
    st = fresh(bad, OWNER)
    all_stop(st, "placeholder OIDC settings")
    if st.login_calls or not any("not configured" in t.lower() or "will not show" in t.lower() for k, t in st.calls):
        problems.append("placeholder OIDC settings: missing setup message or st.login was called")
    for k, t in st.calls:
        if "GOCSPX" in t or "Kf3Lm9" in t:
            problems.append("a secret value was displayed on the page")

    # b. valid OIDC but NO access rule -> refuse (anyone the provider authenticates must not get in)
    st = fresh({"auth": oidc_secrets()["auth"]}, OWNER)
    all_stop(st, "no access rule")
    if not any("access rule" in t.lower() for k, t in st.calls):
        problems.append("no access rule: message did not explain the problem")

    # c. signed out -> every page stops at the sign-in page; the button starts the provider login
    st = fresh(oidc_secrets())
    all_stop(st, "OIDC signed out")
    st.pressed = {"Sign in"}
    _run_script("app.py")
    if st.login_calls != [None]:
        problems.append(f"sign-in button did not call st.login(): {st.login_calls}")

    # d. signed in + allow-listed -> everything runs
    st = fresh(oidc_secrets(), OWNER)
    for sc in scripts:
        if _run_script(sc) == "stopped" and sc != "app.py":
            problems.append(f"allowed user: {sc} stopped")
    if "pipeline_result" not in st.session_state:
        problems.append("allowed user: no data loaded")

    # e. authenticated but NOT on the list -> denied everywhere, generic message that reveals no rules
    st = fresh(oidc_secrets(), {"email": "stranger@gmail.com", "email_verified": True})
    all_stop(st, "authenticated stranger")
    errs = [t for k, t in st.calls if k == "error"]
    if not errs or any("allow" in t.lower() or "owner@" in t.lower() for t in errs):
        problems.append(f"denial message missing or reveals rules: {errs}")

    # f. unverified email, look-alike domains and case handling
    cases = [
        ({"allowed_emails": ["owner@company.co.ke"]}, {"email": "owner@company.co.ke", "email_verified": False}, False, "unverified email"),
        ({"allowed_emails": ["owner@company.co.ke"]}, {"email": "owner@company.co.ke"}, False, "missing email_verified claim"),
        ({"allowed_emails": ["owner@company.co.ke"], "require_verified_email": False}, {"email": "owner@company.co.ke"}, True, "claim optional when configured"),
        ({"allowed_domains": ["good.com"]}, {"email": "ann@good.com.evil.io", "email_verified": True}, False, "look-alike domain suffix"),
        ({"allowed_domains": ["good.com"]}, {"email": "ann@notgood.com", "email_verified": True}, False, "look-alike domain prefix"),
        ({"allowed_domains": ["good.com"]}, {"email": "Ann@GOOD.com", "email_verified": True}, True, "domain, case-insensitive"),
        ({"allow_any_authenticated": True}, {"email": "anyone@gmail.com", "email_verified": True}, True, "explicit allow-any"),
        ({"allowed_emails": ["owner@company.co.ke"]}, {"name": "No Email", "email_verified": True}, False, "no email claim"),
    ]
    for access, claims, expect_ok, label in cases:
        st = fresh(oidc_secrets(access), claims)
        ran = _run_script("pages/1_Data_Quality.py")
        got_in = ran != "stopped" or "pipeline_result" in st.session_state
        # a page only runs through when allowed AND data exists; use app.py to load data
        st = fresh(oidc_secrets(access), claims)
        got_in = _run_script("app.py") != "stopped"
        if got_in != expect_ok:
            problems.append(f"access case '{label}': expected {'allow' if expect_ok else 'deny'}")

    # g. a leftover demo flag must NOT switch protection off when OIDC is configured
    sec = oidc_secrets(); sec["login"] = {"enabled": False}
    st = fresh(sec)
    st.upload = FakeUpload("Date,Sales\n2025-01-05,100\n")
    all_stop(st, "demo flag with OIDC")

    # h. inactivity timeout -> st.logout(), data cleared, page stops
    st = fresh(oidc_secrets(), OWNER)
    _run_script("app.py")
    st.session_state["auth_last_active"] = time.time() - 3 * 3600
    if _run_script("pages/1_Data_Quality.py") != "stopped" or st.logout_calls != 1 or "pipeline_result" in st.session_state:
        problems.append("OIDC idle timeout did not sign out and clear data")

    # i. explicit sign out -> st.logout(), data cleared
    st = fresh(oidc_secrets(), OWNER)
    _run_script("app.py")
    st.pressed = {"Sign out"}
    _run_script("app.py")
    if st.logout_calls != 1 or "pipeline_result" in st.session_state:
        problems.append("Sign out did not call st.logout() and clear data")

    # j. a Streamlit without OIDC support stays locked
    st = fresh(oidc_secrets(), OWNER, cls=OldFakeSt)
    all_stop(st, "old Streamlit")
    if not any("upgrade" in t.lower() or "pip install" in t.lower() for k, t in st.calls):
        problems.append("old Streamlit: no upgrade instruction")
    return problems


def run_auth_scenarios():
    """Exercise the real guard code. Returns a list of failure descriptions (empty = all good)."""
    import time
    problems = []
    scripts = ["app.py"] + sorted(str(p.relative_to(ROOT)) for p in (ROOT / "pages").glob("*.py"))

    def fresh(secrets=None, authed=True):
        for m in ("src.ui_state", "src.auth.guard"):
            sys.modules.pop(m, None)
        return install(secrets, authed)

    # 1. no secrets -> refuses on EVERY script, shows setup help, no data
    st = fresh(secrets={}, authed=False)
    for sc in scripts:
        if _run_script(sc) != "stopped":
            problems.append(f"unconfigured: {sc} did not stop")
    if "pipeline_result" in st.session_state:
        problems.append("unconfigured: data was loaded")
    if not any("not configured" in t.lower() or "will not show" in t.lower() or "will not run" in t.lower() for k, t in st.calls):
        problems.append("unconfigured: no setup message shown")

    # 2. configured but signed out -> every script stops at the login form, no data
    st = fresh(authed=False)
    for sc in scripts:
        if _run_script(sc) != "stopped":
            problems.append(f"signed-out: {sc} did not stop")
    if "pipeline_result" in st.session_state:
        problems.append("signed-out: data was loaded")

    # 3. wrong password -> generic error, still signed out ; unknown user -> identical message
    st = fresh(authed=False)
    st.inputs, st.submit = {"Username": TEST_USER, "Password": "wrong-password"}, True
    _run_script("app.py")
    msg_wrong = [t for k, t in st.calls if k == "error"]
    st.calls.clear()
    st.inputs = {"Username": "nobody", "Password": "wrong-password"}
    _run_script("app.py")
    msg_unknown = [t for k, t in st.calls if k == "error"]
    if "auth_user" in st.session_state or msg_wrong != msg_unknown or not msg_wrong:
        problems.append(f"wrong-credentials handling: {msg_wrong} vs {msg_unknown}")

    # 4. lockout after max_failed_attempts (3 here): even the CORRECT password is refused
    st = fresh(authed=False)
    st.submit = True
    for _ in range(3):
        st.inputs = {"Username": TEST_USER, "Password": "wrong-password"}
        _run_script("app.py")
    st.inputs, st.calls = {"Username": TEST_USER, "Password": TEST_PASSWORD}, []
    _run_script("app.py")
    if "auth_user" in st.session_state or not any("too many" in t.lower() for k, t in st.calls):
        problems.append("lockout did not block the correct password")

    # 5. correct password -> signed in, app and all pages run, data available
    st = fresh(authed=False)
    st.inputs, st.submit = {"Username": TEST_USER, "Password": TEST_PASSWORD}, True
    _run_script("app.py")
    st.submit = False
    if st.session_state.get("auth_user") != TEST_USER:
        problems.append("correct credentials did not sign in")
    else:
        for sc in scripts:
            if _run_script(sc) == "stopped" and sc != "app.py":
                problems.append(f"signed-in: {sc} stopped")
        if "pipeline_result" not in st.session_state:
            problems.append("signed-in: no data after running the app")

    # 6. inactivity timeout -> signed out, data cleared, notice shown
    st = fresh()
    _run_script("app.py")
    st.session_state["auth_last_active"] = time.time() - 3 * 3600
    if _run_script("pages/1_Data_Quality.py") != "stopped" or "pipeline_result" in st.session_state or "auth_user" in st.session_state:
        problems.append("expired session was not signed out and cleared")

    # 7. demo mode (explicit enabled=false): banner everywhere, NO uploader offered, samples work
    st = fresh(secrets={"login": {"enabled": False}}, authed=False)
    st.upload = FakeUpload("Date,Sales\n2025-01-05,100\n")
    for sc in scripts:
        _run_script(sc)
    if st.uploader_calls != 0:
        problems.append("demo mode offered a file uploader")
    if "pipeline_result" not in st.session_state:
        problems.append("demo mode did not load the bundled sample")
    if sum(1 for k, t in st.calls if k == "warning" and "demo mode" in t.lower()) < len(scripts):
        problems.append("demo banner missing on some pages")
    return problems


if __name__ == "__main__":
    bad = run_auth_scenarios()
    print("AUTH SCENARIOS (password/demo):", "FAILED: " + "; ".join(bad) if bad else "all passed")
    bad_oidc = run_oidc_scenarios()
    print("AUTH SCENARIOS (OIDC):", "FAILED: " + "; ".join(bad_oidc) if bad_oidc else "all passed")
    bad = bad + bad_oidc
    sys.exit(1 if (run_all() or bad) else 0)
