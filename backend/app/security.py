"""Password hashing, session tokens and role checks."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from .config import settings
from .db import get_db
from .models import Role, User

COOKIE = "atr_session"

# What each role may do. Keep this table the single source of truth.
PERMISSIONS: dict[str, set[Role]] = {
    "upload": {Role.admin, Role.operator, Role.biologist},
    "set_crop": {Role.admin, Role.operator, Role.biologist},
    "review": {Role.admin, Role.biologist},
    # The second check (two-person verification) is done by an administrator.
    "second_review": {Role.admin},
    "resolve_dispute": {Role.admin},
    "edit_tiger": {Role.admin, Role.biologist},
    "merge_tiger": {Role.admin},
    "archive": {Role.admin},
    "view_gps": {Role.admin, Role.biologist},
    "download_original": {Role.admin, Role.biologist},
    "view_audit": {Role.admin},
    "manage_users": {Role.admin},
    "configure_auto_accept": {Role.admin},
    "manage_areas": {Role.admin},
    "export": {Role.admin, Role.biologist},
}


def hash_password(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt(rounds=12)).decode()


def verify_password(pw: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(pw.encode(), hashed.encode())
    except ValueError:
        return False


def make_token(user: User) -> str:
    now = datetime.now(timezone.utc)
    payload = {"sub": str(user.id), "role": user.role.value, "sv": user.session_version or 0,
               "iat": now, "exp": now + timedelta(hours=settings.token_hours)}
    return jwt.encode(payload, settings.secret_key, algorithm="HS256")


TICKET_MINUTES = 5


def make_ticket(user: User) -> str:
    """Short-lived proof that the password was right; exchanged for a session with the 6-digit code."""
    now = datetime.now(timezone.utc)
    payload = {"sub": str(user.id), "purpose": "2fa", "sv": user.session_version or 0,
               "iat": now, "exp": now + timedelta(minutes=TICKET_MINUTES)}
    return jwt.encode(payload, settings.secret_key, algorithm="HS256")


def read_ticket(ticket: str) -> tuple[int, int]:
    try:
        payload = jwt.decode(ticket, settings.secret_key, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Took too long. Please sign in again.")
    if payload.get("purpose") != "2fa":
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Please sign in again.")
    return int(payload["sub"]), int(payload.get("sv", 0))


def _token_from_request(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:]
    return request.cookies.get(COOKIE)


# While a user still has to set up 2-step sign-in, only these work.
SETUP_ALLOWED = ("/api/auth/me", "/api/auth/logout", "/api/auth/2fa", "/api/auth/password")
SETUP_REQUIRED = "2FA_SETUP_REQUIRED"


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    token = _token_from_request(request)
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not signed in")
    try:
        payload = jwt.decode(token, settings.secret_key, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Session expired, please sign in again")
    if payload.get("purpose"):  # a half-finished sign-in ticket is not a session
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not signed in")
    user = db.get(User, int(payload["sub"]))
    if not user or not user.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Account disabled")
    if int(payload.get("sv", 0)) != (user.session_version or 0):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "You were signed out. Please sign in again.")
    if not user.totp_enabled and not request.url.path.startswith(SETUP_ALLOWED):
        from . import twofactor

        if twofactor.required_for(db, user):
            raise HTTPException(status.HTTP_403_FORBIDDEN, SETUP_REQUIRED)
    return user


def can(user: User, action: str) -> bool:
    return user.role in PERMISSIONS[action]


def require(action: str):
    def dep(user: User = Depends(current_user)) -> User:
        if not can(user, action):
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"Your role ({user.role.value}) cannot {action.replace('_', ' ')}")
        return user

    return dep
