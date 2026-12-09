"""Command-line administration.

  python -m app.cli init-db
  python -m app.cli create-user <username> <role> "<Full Name>"   (prompts for password)
  python -m app.cli verify-originals
  python -m app.cli verify-audit
"""
from __future__ import annotations

import getpass
import sys

from sqlalchemy import select

from . import audit, storage
from .db import SessionLocal
from .init_db import init_db
from .models import Image, Role, User
from .security import hash_password


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 1
    cmd = argv[0]
    if cmd == "init-db":
        init_db()
        print("Database ready.")
        return 0
    db = SessionLocal()
    try:
        if cmd == "create-user":
            username, role, full_name = argv[1].lower(), Role(argv[2]), argv[3]
            pw = getpass.getpass("Password (min 10 chars): ")
            if len(pw) < 10 or pw != getpass.getpass("Repeat: "):
                print("Passwords too short or do not match")
                return 1
            u = User(username=username, full_name=full_name, role=role, password_hash=hash_password(pw))
            db.add(u)
            db.flush()
            audit.log(db, None, "user.create", "user", u.id, {"username": username, "role": role.value, "via": "cli"})
            db.commit()
            print(f"Created {role.value} '{username}'")
        elif cmd == "verify-originals":
            bad = 0
            for img in db.execute(select(Image)).scalars():
                if not storage.verify_original(img.original_path, img.sha256):
                    bad += 1
                    print(f"MISMATCH image {img.id}: {img.original_path}")
            print("All originals match their SHA-256." if not bad else f"{bad} file(s) missing or changed!")
            return 1 if bad else 0
        elif cmd == "verify-audit":
            print(audit.verify_chain(db))
        else:
            print(__doc__)
            return 1
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
