from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit, twofactor
from ..config import settings
from ..db import get_db
from ..models import AppSetting, Role, User
from ..security import (COOKIE, PERMISSIONS, TICKET_MINUTES, current_user, hash_password, make_ticket, make_token,
                        read_ticket, require, verify_password)

router = APIRouter(prefix="/api", tags=["auth"])


class LoginIn(BaseModel):
    username: str
    password: str


class CodeIn(BaseModel):
    ticket: str
    code: str


MAX_FAILS = 8
LOCK_MINUTES = 15


def _client_ip(request: Request) -> str | None:
    return request.headers.get("x-forwarded-for", request.client.host if request.client else None)


def _check_lock(user: User) -> None:
    if user.locked_until and user.locked_until > datetime.now(timezone.utc):
        mins = max(1, int((user.locked_until - datetime.now(timezone.utc)).total_seconds() // 60) + 1)
        raise HTTPException(429, f"Too many wrong tries. Wait {mins} minute(s), or ask an admin to reset your password.")


def _fail(db: Session, user: User | None, action: str, detail: dict, request: Request, message: str):
    if user is not None:
        user.failed_logins = (user.failed_logins or 0) + 1
        if user.failed_logins >= MAX_FAILS:
            user.locked_until = datetime.now(timezone.utc) + timedelta(minutes=LOCK_MINUTES)
            user.failed_logins = 0
            detail = {**detail, "locked_minutes": LOCK_MINUTES}
    audit.log(db, user, action, "user", user.id if user else None, detail, _client_ip(request))
    db.commit()
    raise HTTPException(401, message)


def _start_session(db: Session, user: User, request: Request, response: Response, how: str | None = None) -> dict:
    user.failed_logins = 0
    user.locked_until = None
    token = make_token(user)
    response.set_cookie(COOKIE, token, httponly=True, samesite="strict", secure=settings.cookie_secure,
                        max_age=settings.token_hours * 3600)
    audit.log(db, user, "auth.login", "user", user.id, {"second_step": how} if how else None, _client_ip(request))
    db.commit()
    return {"token": token, "user": me_out(user, db)}


@router.post("/auth/login")
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    user = db.execute(select(User).where(User.username == body.username.strip().lower())).scalar()
    if user is not None and user.username.startswith("system-"):
        user = None
    if user is not None:
        _check_lock(user)
    if not user or not user.is_active or not verify_password(body.password, user.password_hash):
        _fail(db, user if user and user.is_active else None, "auth.failed", {"username": body.username[:64]},
              request, "Wrong username or password")
    if user.totp_enabled:
        # Password is right; now the 6-digit code from the phone is needed.
        return {"need_code": True, "ticket": make_ticket(user), "minutes": TICKET_MINUTES}
    return _start_session(db, user, request, response)


@router.post("/auth/login/code")
def login_code(body: CodeIn, request: Request, response: Response, db: Session = Depends(get_db)):
    uid, sv = read_ticket(body.ticket)
    user = db.get(User, uid)
    if not user or not user.is_active or not user.totp_enabled or sv != (user.session_version or 0):
        raise HTTPException(401, "Please sign in again.")
    _check_lock(user)
    how = twofactor.verify(user, body.code)
    if not how:
        _fail(db, user, "auth.failed_code", None, request,
              "Wrong code. Use the newest 6-digit code in your authenticator app, or a backup code.")
    resp = _start_session(db, user, request, response, how)
    if how == "backup":
        resp["backup_codes_left"] = len(user.backup_codes or [])
    return resp


@router.post("/auth/logout")
def logout(response: Response):
    response.delete_cookie(COOKIE)
    return {"ok": True}


def me_out(u: User, db: Session | None = None) -> dict:
    out = {
        "id": u.id, "username": u.username, "full_name": u.full_name, "designation": u.designation,
        "role": u.role.value, "permissions": sorted(k for k, roles in PERMISSIONS.items() if u.role in roles),
        "two_factor": bool(u.totp_enabled),
    }
    if db is not None:
        out["must_setup_2fa"] = (not u.totp_enabled) and twofactor.required_for(db, u)
    return out


@router.get("/auth/me")
def me(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return me_out(user, db)


class PasswordIn(BaseModel):
    old_password: str
    new_password: str


@router.post("/auth/password")
def change_password(body: PasswordIn, request: Request, response: Response, user: User = Depends(current_user),
                    db: Session = Depends(get_db)):
    if not verify_password(body.old_password, user.password_hash):
        raise HTTPException(403, "Current password is wrong")
    if len(body.new_password) < 10:
        raise HTTPException(422, "Use at least 10 characters")
    u = db.get(User, user.id)
    u.password_hash = hash_password(body.new_password)
    u.session_version = (u.session_version or 0) + 1  # sign out other devices
    audit.log(db, u, "user.password", "user", u.id, None, _client_ip(request))
    db.commit()
    response.set_cookie(COOKIE, make_token(u), httponly=True, samesite="strict", secure=settings.cookie_secure,
                        max_age=settings.token_hours * 3600)
    return {"ok": True}


# ---------------------------------------------------------------- 2-step sign-in (own account)
class TwoFACodeIn(BaseModel):
    code: str


class TwoFAPasswordIn(BaseModel):
    password: str


@router.get("/auth/2fa")
def twofa_status(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return {"enabled": bool(user.totp_enabled), "required": twofactor.required_for(db, user),
            "backup_codes_left": len(user.backup_codes or []) if user.totp_enabled else 0}


@router.post("/auth/2fa/setup")
def twofa_setup(user: User = Depends(current_user), db: Session = Depends(get_db)):
    if user.totp_enabled:
        raise HTTPException(409, "2-step sign-in is already on for your account")
    raw = twofactor.new_secret()
    user.totp_pending = twofactor.wrap(user.id, raw)
    db.commit()
    uri = twofactor.otpauth_uri(raw, user.username)
    key = twofactor.b32(raw)
    return {"qr": twofactor.qr_data_uri(uri), "uri": uri, "key": " ".join(key[i:i + 4] for i in range(0, len(key), 4)),
            "issuer": twofactor.ISSUER, "account": user.username}


@router.post("/auth/2fa/enable")
def twofa_enable(body: TwoFACodeIn, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    if user.totp_enabled:
        raise HTTPException(409, "2-step sign-in is already on for your account")
    if not user.totp_pending:
        raise HTTPException(409, "Start the setup again")
    raw = twofactor.unwrap(user.id, user.totp_pending)
    step = twofactor.match_step(raw, body.code, None)
    if step is None:
        raise HTTPException(422, "That code is not right. Check the phone's time is automatic, and type the newest code.")
    shown, hashes = twofactor.new_backup_codes()
    user.totp_secret, user.totp_pending = user.totp_pending, None
    user.totp_enabled, user.totp_last_step, user.backup_codes = True, step, hashes
    audit.log(db, user, "user.2fa_on", "user", user.id, None, _client_ip(request))
    db.commit()
    return {"ok": True, "backup_codes": shown}


@router.post("/auth/2fa/backup-codes")
def twofa_new_backup(body: TwoFAPasswordIn, request: Request, user: User = Depends(current_user),
                     db: Session = Depends(get_db)):
    if not user.totp_enabled:
        raise HTTPException(409, "2-step sign-in is not on")
    if not verify_password(body.password, user.password_hash):
        raise HTTPException(403, "Password is wrong")
    shown, hashes = twofactor.new_backup_codes()
    user.backup_codes = hashes
    audit.log(db, user, "user.2fa_backup_codes", "user", user.id, None, _client_ip(request))
    db.commit()
    return {"backup_codes": shown}


@router.post("/auth/2fa/disable")
def twofa_disable(body: TwoFAPasswordIn, request: Request, response: Response, user: User = Depends(current_user),
                  db: Session = Depends(get_db)):
    if not user.totp_enabled:
        return {"ok": True}
    if twofactor.required_for(db, user):
        raise HTTPException(403, "An admin has made 2-step sign-in compulsory, so it cannot be switched off")
    if not verify_password(body.password, user.password_hash):
        raise HTTPException(403, "Password is wrong")
    twofactor.clear(user)
    user.session_version = (user.session_version or 0) + 1
    audit.log(db, user, "user.2fa_off", "user", user.id, None, _client_ip(request))
    db.commit()
    response.set_cookie(COOKIE, make_token(user), httponly=True, samesite="strict", secure=settings.cookie_secure,
                        max_age=settings.token_hours * 3600)
    return {"ok": True}


# ---------------------------------------------------------------- 2-step sign-in policy (admin)
class SecurityIn(BaseModel):
    require_2fa: str


def _security_out(db: Session) -> dict:
    cfg = twofactor.get_config(db)
    users = list(db.execute(select(User).where(~User.username.startswith("system-"), User.is_active.is_(True))).scalars())
    return {**cfg, "choices": list(twofactor.REQUIRE_CHOICES),
            "counts": {"active_users": len(users), "with_2fa": sum(1 for u in users if u.totp_enabled),
                       "admins": sum(1 for u in users if u.role == Role.admin),
                       "admins_with_2fa": sum(1 for u in users if u.role == Role.admin and u.totp_enabled)}}


@router.get("/settings/security")
def get_security(_: User = Depends(require("manage_users")), db: Session = Depends(get_db)):
    return _security_out(db)


@router.put("/settings/security")
def put_security(body: SecurityIn, request: Request, admin: User = Depends(require("manage_users")),
                 db: Session = Depends(get_db)):
    if body.require_2fa not in twofactor.REQUIRE_CHOICES:
        raise HTTPException(422, f"Choose one of: {', '.join(twofactor.REQUIRE_CHOICES)}")
    if body.require_2fa != "none" and not admin.totp_enabled:
        raise HTTPException(422, "Switch on 2-step sign-in for your own account first (My account), then make it compulsory")
    old = twofactor.get_config(db)
    row = db.get(AppSetting, twofactor.KEY)
    new = {**old, "require_2fa": body.require_2fa}
    if row is None:
        db.add(AppSetting(key=twofactor.KEY, value=new, updated_by_id=admin.id))
    else:
        row.value, row.updated_by_id = new, admin.id
    audit.log(db, admin, "settings.security", "settings", twofactor.KEY,
              {"require_2fa": {"from": old["require_2fa"], "to": body.require_2fa}}, _client_ip(request))
    db.commit()
    return _security_out(db)


# ---------------------------------------------------------------- users (admin)
class UserIn(BaseModel):
    username: str
    full_name: str
    designation: str | None = None
    role: Role
    password: str


class UserPatch(BaseModel):
    full_name: str | None = None
    designation: str | None = None
    role: Role | None = None
    is_active: bool | None = None
    password: str | None = None


def user_out(u: User) -> dict:
    return {"id": u.id, "username": u.username, "full_name": u.full_name, "designation": u.designation,
            "role": u.role.value, "is_active": u.is_active, "two_factor": bool(u.totp_enabled),
            "locked": bool(u.locked_until and u.locked_until > datetime.now(timezone.utc)), "created_at": u.created_at.isoformat() if u.created_at else None}


@router.get("/users")
def list_users(_: User = Depends(require("manage_users")), db: Session = Depends(get_db)):
    return [user_out(u) for u in db.execute(select(User).where(~User.username.startswith("system-")).order_by(User.username)).scalars()]


@router.get("/users/reviewers")
def reviewers(_: User = Depends(current_user), db: Session = Depends(get_db)):
    q = select(User).where(User.role.in_([Role.biologist, Role.admin]), User.is_active.is_(True))
    return [{"id": u.id, "full_name": u.full_name} for u in db.execute(q).scalars()]


@router.post("/users")
def create_user(body: UserIn, request: Request, admin: User = Depends(require("manage_users")), db: Session = Depends(get_db)):
    uname = body.username.strip().lower()
    if uname.startswith("system-"):
        raise HTTPException(422, "Usernames starting with 'system-' are reserved")
    if db.execute(select(User).where(User.username == uname)).scalar():
        raise HTTPException(409, "Username already exists")
    if len(body.password) < 10:
        raise HTTPException(422, "Use at least 10 characters for the password")
    u = User(username=uname, full_name=body.full_name, designation=body.designation, role=body.role,
             password_hash=hash_password(body.password))
    db.add(u)
    db.flush()
    audit.log(db, admin, "user.create", "user", u.id, {"username": uname, "role": body.role.value}, _client_ip(request))
    db.commit()
    return user_out(u)


@router.patch("/users/{user_id}")
def update_user(user_id: int, body: UserPatch, request: Request, admin: User = Depends(require("manage_users")),
                db: Session = Depends(get_db)):
    u = db.get(User, user_id)
    if not u or u.username.startswith("system-"):
        raise HTTPException(404, "No such user")
    changes = {}
    for f in ("full_name", "designation", "role", "is_active"):
        v = getattr(body, f)
        if v is not None and v != getattr(u, f):
            changes[f] = {"from": getattr(u, f), "to": v}
            setattr(u, f, v)
    if body.password:
        if len(body.password) < 10:
            raise HTTPException(422, "Use at least 10 characters for the password")
        u.password_hash = hash_password(body.password)
        u.session_version = (u.session_version or 0) + 1
        u.failed_logins, u.locked_until = 0, None
        changes["password"] = "reset"
    if u.id == admin.id and (u.role != Role.admin or not u.is_active):
        raise HTTPException(422, "You cannot remove your own admin access")
    audit.log(db, admin, "user.update", "user", u.id, changes, _client_ip(request))
    db.commit()
    return user_out(u)


@router.post("/users/{user_id}/reset-2fa")
def reset_2fa(user_id: int, request: Request, admin: User = Depends(require("manage_users")), db: Session = Depends(get_db)):
    """For a lost or new phone: removes the user's authenticator so they can set it up again at next sign-in."""
    u = db.get(User, user_id)
    if not u or u.username.startswith("system-"):
        raise HTTPException(404, "No such user")
    twofactor.clear(u)
    u.session_version = (u.session_version or 0) + 1
    u.failed_logins, u.locked_until = 0, None
    audit.log(db, admin, "user.2fa_reset", "user", u.id, {"username": u.username}, _client_ip(request))
    db.commit()
    return user_out(u)
