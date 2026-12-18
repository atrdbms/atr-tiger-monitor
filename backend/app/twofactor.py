"""Two-step sign-in: a 6-digit code from a free authenticator app (TOTP, RFC 6238).

Works with Google Authenticator, Microsoft Authenticator, Authy, FreeOTP, Aegis and others.
No SMS, no e-mail and no internet connection is needed: the phone and the server both work
the code out from a shared secret and the current time.

- The secret is stored wrapped with a key derived from ATR_SECRET_KEY, so a copy of the
  database alone does not reveal it. (If ATR_SECRET_KEY is ever changed, everyone must set
  up 2-step sign-in again: an admin can reset it, or use `python -m app.cli reset-2fa`.)
- Each code can be used only once (replay protection).
- 10 one-time backup codes are given at setup, for a lost or broken phone. Only their
  SHA-256 is stored.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

from sqlalchemy.orm import Session

from .config import settings
from .models import AppSetting, Role, User

ISSUER = "ATR Tiger Stripes"
DIGITS = 6
PERIOD = 30
WINDOW = 1  # also accept the code from 30 s before / after (phone clock a little off)
BACKUP_COUNT = 10
BACKUP_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # no 0/o, 1/l/i

KEY = "security"
REQUIRE_CHOICES = ("none", "admins", "staff", "all")  # staff = everyone except viewers
DEFAULTS = {"require_2fa": "none"}


# ------------------------------------------------------------------ secret storage
def _wrap_key(user_id: int) -> bytes:
    return hmac.new(settings.secret_key.encode(), f"atr-totp-wrap:{user_id}".encode(), hashlib.sha256).digest()


def wrap(user_id: int, raw: bytes) -> str:
    k = _wrap_key(user_id)
    return base64.b64encode(bytes(a ^ b for a, b in zip(raw, k))).decode()


def unwrap(user_id: int, stored: str) -> bytes:
    k = _wrap_key(user_id)
    return bytes(a ^ b for a, b in zip(base64.b64decode(stored), k))


def new_secret() -> bytes:
    return secrets.token_bytes(20)


def b32(raw: bytes) -> str:
    return base64.b32encode(raw).decode().rstrip("=")


# ------------------------------------------------------------------ TOTP
def code_at(raw: bytes, step: int) -> str:
    mac = hmac.new(raw, struct.pack(">Q", step), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    n = (struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF) % (10 ** DIGITS)
    return str(n).zfill(DIGITS)


def current_step(now: float | None = None) -> int:
    return int((time.time() if now is None else now) // PERIOD)


def clean_code(code: str) -> str:
    return "".join(ch for ch in (code or "") if ch.isalnum()).lower()


def match_step(raw: bytes, code: str, last_step: int | None, now: float | None = None) -> int | None:
    """Return the time step the code belongs to, or None. Steps already used are refused."""
    code = clean_code(code)
    if len(code) != DIGITS or not code.isdigit():
        return None
    now_step = current_step(now)
    for step in range(now_step - WINDOW, now_step + WINDOW + 1):
        if last_step is not None and step <= last_step:
            continue
        if hmac.compare_digest(code_at(raw, step), code):
            return step
    return None


def otpauth_uri(raw: bytes, username: str) -> str:
    label = quote(f"{ISSUER}:{username}")
    return (f"otpauth://totp/{label}?secret={b32(raw)}&issuer={quote(ISSUER)}"
            f"&algorithm=SHA1&digits={DIGITS}&period={PERIOD}")


def qr_data_uri(text: str) -> str:
    import segno

    return segno.make(text, error="m").svg_data_uri(scale=6, border=2)


# ------------------------------------------------------------------ backup codes
def _hash_backup(code: str) -> str:
    return hashlib.sha256(clean_code(code).encode()).hexdigest()


def new_backup_codes() -> tuple[list[str], list[str]]:
    codes = ["".join(secrets.choice(BACKUP_ALPHABET) for _ in range(8)) for _ in range(BACKUP_COUNT)]
    shown = [f"{c[:4]}-{c[4:]}" for c in codes]
    return shown, [_hash_backup(c) for c in codes]


def use_backup_code(user: User, code: str) -> bool:
    c = clean_code(code)
    if len(c) != 8:
        return False
    h = _hash_backup(c)
    left = list(user.backup_codes or [])
    for stored in left:
        if hmac.compare_digest(stored, h):
            left.remove(stored)
            user.backup_codes = left  # new list so SQLAlchemy sees the change
            return True
    return False


def verify(user: User, code: str) -> str | None:
    """Check a sign-in code for an enrolled user. Returns 'app', 'backup' or None."""
    if not user.totp_enabled or not user.totp_secret:
        return None
    step = match_step(unwrap(user.id, user.totp_secret), code, user.totp_last_step)
    if step is not None:
        user.totp_last_step = step
        return "app"
    if use_backup_code(user, code):
        return "backup"
    return None


def clear(user: User) -> None:
    user.totp_enabled = False
    user.totp_secret = None
    user.totp_pending = None
    user.totp_last_step = None
    user.backup_codes = None


# ------------------------------------------------------------------ policy
def get_config(db: Session) -> dict:
    row = db.get(AppSetting, KEY)
    cfg = dict(DEFAULTS)
    if row and isinstance(row.value, dict):
        cfg.update({k: row.value[k] for k in DEFAULTS if k in row.value})
    if cfg["require_2fa"] not in REQUIRE_CHOICES:
        cfg["require_2fa"] = "none"
    return cfg


def required_for(db: Session, user: User) -> bool:
    mode = get_config(db)["require_2fa"]
    return (mode == "all" or (mode == "admins" and user.role == Role.admin)
            or (mode == "staff" and user.role != Role.viewer))
