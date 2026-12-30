"""
Create login credentials for the app.

    python tools/generate_login_hash.py                 # prompts for username + password, prints a full [login] block
    python tools/generate_login_hash.py --user-only     # prints just a [login.users] line (to ADD another user)
    python tools/generate_login_hash.py --demo          # prints the block that switches login off (bundled samples only)

Paste the printed text into .streamlit/secrets.toml. Keep that file private and out of version control.
The password is read without echo, asked twice, and never written anywhere by this script.
"""
import argparse
import getpass
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.auth.config import render_secrets_block                                   # noqa: E402
from src.auth.passwords import (DEFAULT_ITERATIONS, MIN_ITERATIONS_FOR_NEW_HASHES,   # noqa: E402
                                check_password_strength, hash_password)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--user-only", action="store_true", help="print only the [login.users] entry")
    ap.add_argument("--demo", action="store_true", help="print the demo-mode block (login disabled)")
    ap.add_argument("--iterations", type=int, default=DEFAULT_ITERATIONS)
    args = ap.parse_args()

    if args.demo:
        print("[login]\nenabled = false\n")
        print("# Demo mode: login is OFF, a warning banner shows on every page, and only the bundled samples can be used.", file=sys.stderr)
        return 0
    if args.iterations < MIN_ITERATIONS_FOR_NEW_HASHES:
        print(f"Refusing: use at least {MIN_ITERATIONS_FOR_NEW_HASHES:,} iterations.", file=sys.stderr)
        return 2
    # Prompts go to stderr so that redirecting stdout (e.g. `> block.toml`) captures ONLY the TOML block.
    print("Username (letters, digits, . _ -): ", end="", file=sys.stderr, flush=True)
    username = input().strip().lower()
    if not re.fullmatch(r"[a-z0-9._-]{2,40}", username):
        print("Username must be 2-40 characters: letters, digits, dot, underscore or hyphen.", file=sys.stderr)
        return 2
    password = getpass.getpass("Password: ")
    problem = check_password_strength(password)
    if problem:
        print(problem, file=sys.stderr)
        return 2
    if getpass.getpass("Repeat password: ") != password:
        print("Passwords do not match.", file=sys.stderr)
        return 2
    users = {username: hash_password(password, iterations=args.iterations)}
    print("\n# ---- paste into .streamlit/secrets.toml (keep this file private; do NOT commit it) ----\n")
    print(render_secrets_block(users, include_settings=not args.user_only))
    return 0


if __name__ == "__main__":
    sys.exit(main())
