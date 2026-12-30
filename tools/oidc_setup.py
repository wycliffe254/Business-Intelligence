"""
Helper for OpenID Connect (OIDC) sign-in.

    python tools/oidc_setup.py cookie-secret              # prints a strong random cookie_secret
    python tools/oidc_setup.py template google            # prints a secrets.toml template (google | microsoft | okta | auth0)
    python tools/oidc_setup.py template google --out .streamlit/secrets.toml   # writes it as UTF-8 (refuses to overwrite; add --force)
                                                          # (avoid ">" redirection in Windows PowerShell 5: it writes UTF-16, which cannot be read)
    python tools/oidc_setup.py check [path/to/secrets.toml]   # validates your secrets file WITHOUT starting the app

`check` never prints secret values; it reports which settings are missing, still placeholders, or unsafe.
"""
import secrets
import sys
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.auth.config import load_auth_config                 # noqa: E402
from src.auth.oidc import METADATA_TEMPLATES                 # noqa: E402

TEMPLATE = '''# ---- paste into .streamlit/secrets.toml (keep this file private; do NOT commit it) ----
[auth]
redirect_uri = "http://localhost:8501/oauth2callback"     # deployed: "https://<your-domain>/oauth2callback" (and register the same URL with the provider)
cookie_secret = "<run: python tools/oidc_setup.py cookie-secret>"
client_id = "<from your identity provider>"
client_secret = "<from your identity provider>"
server_metadata_url = "{metadata}"

# Who may use the app. Authentication alone does not grant access: choose at least one rule.
[access]
allowed_emails = ["you@example.com"]            # exact addresses
# allowed_domains = ["yourcompany.co.ke"]       # everyone at these domains
# allow_any_authenticated = true                # ONLY if the provider already restricts who can sign in
# require_verified_email = true                 # default; set false only for providers that omit the email_verified claim (e.g. Entra ID)
# session_timeout_minutes = 30
'''


def check(path: Path) -> int:
    if not path.exists():
        print(f"No secrets file at {path}. The app would refuse to start (nothing is displayed until sign-in is configured).")
        return 1
    cfg = load_auth_config(tomllib.loads(path.read_text(encoding="utf-8-sig")))
    print(f"Sign-in mode: {cfg.mode}")
    if cfg.notice:
        print("Note:", cfg.notice)
    if cfg.mode == "unconfigured":
        print("Problems:", cfg.problem)
        return 1
    if cfg.mode == "oidc":
        a = cfg.access
        print(f"Providers: {', '.join(p or '(single provider)' for p in cfg.providers)}")
        print(f"Access rules: {len(a.allowed_emails)} email(s), {len(a.allowed_domains)} domain(s)"
              + (", ANY authenticated user" if a.allow_any_authenticated else "") + f"; verified email required: {a.require_verified_email}")
    elif cfg.mode == "demo":
        print("Demo mode: no sign-in, bundled samples only. Do not use for real data.")
    print("OK")
    return 0


def main(argv) -> int:
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "cookie-secret":
        print(secrets.token_urlsafe(48))
        return 0
    if cmd == "template":
        args = argv[2:]
        out = None
        if "--out" in args:
            i = args.index("--out")
            out = Path(args[i + 1]) if i + 1 < len(args) else None
            args = args[:i] + args[i + 2:]
            if out is None:
                print("--out needs a file path.", file=sys.stderr)
                return 2
        force = "--force" in args
        args = [a for a in args if a != "--force"]
        provider = args[0] if args else "google"
        if provider not in METADATA_TEMPLATES:
            print("Provider must be one of: " + ", ".join(METADATA_TEMPLATES), file=sys.stderr)
            return 2
        text = TEMPLATE.format(metadata=METADATA_TEMPLATES[provider])
        if out is None:
            print(text)
            return 0
        if out.exists() and not force:
            print(f"{out} already exists; not overwriting (use --force to replace it).", file=sys.stderr)
            return 1
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8", newline="\n")
        print(f"Wrote {out}. Now edit it: fill in client_id, client_secret and cookie_secret, and set [access].")
        return 0
    if cmd == "check":
        return check(Path(argv[2]) if len(argv) > 2 else Path(".streamlit/secrets.toml"))
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
