from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit
from ..config import settings
from ..db import get_db
from ..models import Role, User
from ..security import COOKIE, PERMISSIONS, current_user, hash_password, make_token, require, verify_password

router = APIRouter(prefix="/api", tags=["auth"])


class LoginIn(BaseModel):
    username: str
    password: str


def _client_ip(request: Request) -> str | None:
    return request.headers.get("x-forwarded-for", request.client.host if request.client else None)


@router.post("/auth/login")
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    user = db.execute(select(User).where(User.username == body.username.strip().lower())).scalar()
    if not user or not user.is_active or not verify_password(body.password, user.password_hash):
        audit.log(db, None, "auth.failed", "user", None, {"username": body.username[:64]}, _client_ip(request))
        db.commit()
        raise HTTPException(401, "Wrong username or password")
    token = make_token(user)
    response.set_cookie(COOKIE, token, httponly=True, samesite="strict", secure=settings.cookie_secure,
                        max_age=settings.token_hours * 3600)
    audit.log(db, user, "auth.login", "user", user.id, None, _client_ip(request))
    db.commit()
    return {"token": token, "user": me_out(user)}


@router.post("/auth/logout")
def logout(response: Response):
    response.delete_cookie(COOKIE)
    return {"ok": True}


def me_out(u: User) -> dict:
    return {
        "id": u.id, "username": u.username, "full_name": u.full_name, "designation": u.designation,
        "role": u.role.value, "permissions": sorted(k for k, roles in PERMISSIONS.items() if u.role in roles),
    }


@router.get("/auth/me")
def me(user: User = Depends(current_user)):
    return me_out(user)


class PasswordIn(BaseModel):
    old_password: str
    new_password: str


@router.post("/auth/password")
def change_password(body: PasswordIn, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    if not verify_password(body.old_password, user.password_hash):
        raise HTTPException(403, "Current password is wrong")
    if len(body.new_password) < 10:
        raise HTTPException(422, "Use at least 10 characters")
    u = db.get(User, user.id)
    u.password_hash = hash_password(body.new_password)
    audit.log(db, u, "user.password", "user", u.id, None, _client_ip(request))
    db.commit()
    return {"ok": True}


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
            "role": u.role.value, "is_active": u.is_active, "created_at": u.created_at.isoformat() if u.created_at else None}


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
        changes["password"] = "reset"
    if u.id == admin.id and (u.role != Role.admin or not u.is_active):
        raise HTTPException(422, "You cannot remove your own admin access")
    audit.log(db, admin, "user.update", "user", u.id, changes, _client_ip(request))
    db.commit()
    return user_out(u)
