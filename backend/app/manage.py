"""Administration from the command line (no web form needed, works with ALLOW_REGISTRATION=false).

    python -m app.manage create-user you@example.com      # prompts for the password twice (not echoed)
    python -m app.manage reset-password you@example.com   # new password; signs the user out everywhere
    python -m app.manage unlock you@example.com           # clear a sign-in lockout
"""
from __future__ import annotations

import argparse
import getpass
import sys

from sqlalchemy import select

from .auth import hash_password
from .db import SessionLocal
from .models import User
from .security import password_problem


def _ask_password(email: str) -> str:
    while True:
        pw = getpass.getpass("New password: ")
        problem = password_problem(pw, email)
        if problem:
            print(problem)
            continue
        if getpass.getpass("Repeat password: ") != pw:
            print("Passwords do not match.")
            continue
        return pw


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.manage")
    ap.add_argument("command", choices=["create-user", "reset-password", "unlock"])
    ap.add_argument("email")
    a = ap.parse_args(argv)
    email = a.email.strip().lower()
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == email))
        if a.command == "create-user":
            if user:
                print("A user with this email already exists.")
                return 1
            db.add(User(email=email, password_hash=hash_password(_ask_password(email))))
        elif user is None:
            print("No such user.")
            return 1
        elif a.command == "reset-password":
            user.password_hash = hash_password(_ask_password(email))
            user.token_version = (user.token_version or 0) + 1
            user.failed_logins, user.locked_until = 0, None
        else:
            user.failed_logins, user.locked_until = 0, None
        db.commit()
    print("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
