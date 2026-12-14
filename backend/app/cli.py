"""Command-line administration.

  python -m app.cli init-db
  python -m app.cli create-user <username> <role> "<Full Name>"   (prompts for password)
  python -m app.cli reset-2fa <username>      (lost phone: removes 2-step sign-in and unlocks the account)
  python -m app.cli verify-originals
  python -m app.cli verify-audit
  python -m app.cli sheet-sync-once          (fetch photos from the Tiger Monitoring website now and send results back)
  python -m app.cli rebuild-work-files       (re-make previews and match features from originals, e.g. after a restore)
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
            if username.startswith("system-"):
                raise SystemExit("Usernames starting with 'system-' are reserved")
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
        elif cmd == "reset-2fa":
            from . import twofactor

            u = db.execute(select(User).where(User.username == argv[1].lower())).scalar()
            if u is None:
                print(f"No user '{argv[1]}'")
                return 1
            twofactor.clear(u)
            u.session_version = (u.session_version or 0) + 1
            u.failed_logins, u.locked_until = 0, None
            audit.log(db, None, "user.2fa_reset", "user", u.id, {"username": u.username, "via": "cli"})
            db.commit()
            print(f"2-step sign-in removed for '{u.username}'. They sign in with their password and set it up again.")
        elif cmd == "verify-originals":
            bad = 0
            for img in db.execute(select(Image)).scalars():
                if not storage.verify_original(img.original_path, img.sha256):
                    bad += 1
                    print(f"MISMATCH image {img.id}: {img.original_path}")
            print("All originals match their SHA-256." if not bad else f"{bad} file(s) missing or changed!")
            return 1 if bad else 0
        elif cmd == "rebuild-work-files":
            from .pipeline import features as F
            from .pipeline.preprocess import apply_crop

            ok = missing = 0
            for img in db.execute(select(Image).where(Image.archived_at.is_(None))).scalars():
                if not storage.rebuild_work_files(img):
                    missing += 1
                    print(f"MISSING original for image {img.id}: {img.original_path}")
                    continue
                if img.crop_box:
                    bgr = storage.decode(storage.original_abspath(img.original_path).read_bytes())
                    F.save(img.id, F.extract(apply_crop(bgr, img.crop_box, tuple(img.info_strip or (0, 0)))))
                ok += 1
            print(f"Rebuilt {ok} photo(s); {missing} original(s) missing.")
            return 1 if missing else 0
        elif cmd == "sheet-sync-once":
            from . import sheet_sync
            from .config import settings as cfg

            if not (cfg.sheet_sync_url and cfg.sheet_sync_key):
                print("Set ATR_SHEET_SYNC_URL and ATR_SHEET_SYNC_KEY first (deploy/.env).")
                return 1
            import urllib.error

            try:
                print(sheet_sync.run_once())
            except urllib.error.HTTPError as e:
                print(f"Google answered HTTP {e.code}. "
                      + ("The website link (ATR_SHEET_SYNC_URL) is wrong: run  sudo sh deploy/set-website-link.sh"
                         if e.code == 404 else "Check ATR_SHEET_SYNC_URL in deploy/.env."))
                return 1
            except sheet_sync.SyncError as e:
                print(f"The website refused: {e}" + ("  (check ATR_SHEET_SYNC_KEY in deploy/.env)" if "sync key" in str(e) else ""))
                return 1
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
