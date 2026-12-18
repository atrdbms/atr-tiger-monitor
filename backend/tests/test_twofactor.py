"""2-step sign-in with an authenticator app (TOTP), backup codes, lockout and the admin policy."""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

PW = "password-123"


def _client():
    from app.main import app
    return TestClient(app)


def _secret(c: TestClient) -> bytes:
    import base64

    r = c.post("/api/auth/2fa/setup")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["qr"].startswith("data:image/svg+xml")
    assert body["uri"].startswith("otpauth://totp/")
    key = body["key"].replace(" ", "")
    return base64.b32decode(key + "=" * (-len(key) % 8))


def _code(raw: bytes, offset: int = 0) -> str:
    from app import twofactor
    return twofactor.code_at(raw, twofactor.current_step() + offset)


def _make_user(login, name: str, role: str = "operator"):
    r = login("admin").post("/api/users", json={"username": name, "full_name": name, "role": role, "password": PW})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _password_login(name: str):
    c = _client()
    r = c.post("/api/auth/login", json={"username": name, "password": PW})
    return c, r


def test_rfc6238_reference_code():
    from app import twofactor
    raw = b"12345678901234567890"  # RFC 6238 test secret, SHA1
    assert twofactor.code_at(raw, 59 // 30) == "287082"  # last 6 digits of 94287082
    assert twofactor.code_at(raw, 1111111109 // 30) == "081804"


def test_enroll_then_sign_in_needs_code(app_client, login):
    _make_user(login, "tf1")
    c, r = _password_login("tf1")
    assert r.status_code == 200 and "token" in r.json()  # no 2FA yet: password is enough
    raw = _secret(c)
    assert c.post("/api/auth/2fa/enable", json={"code": "000000" if _code(raw) != "000000" else "111111"}).status_code == 422
    r = c.post("/api/auth/2fa/enable", json={"code": _code(raw)})
    assert r.status_code == 200, r.text
    backup = r.json()["backup_codes"]
    assert len(backup) == 10 and len(set(backup)) == 10
    assert c.get("/api/auth/2fa").json() == {"enabled": True, "required": False, "backup_codes_left": 10}

    # Password alone now gives only a ticket, not a session.
    c2, r = _password_login("tf1")
    body = r.json()
    assert body["need_code"] is True and "token" not in body
    assert "atr_session" not in c2.cookies
    assert c2.get("/api/auth/me").status_code == 401
    # The ticket cannot be used as a session token.
    assert _client().get("/api/auth/me", headers={"Authorization": f"Bearer {body['ticket']}"}).status_code == 401

    assert c2.post("/api/auth/login/code", json={"ticket": body["ticket"], "code": "123"}).status_code == 401
    # The code used at enrolment cannot be replayed; the next one works.
    r = c2.post("/api/auth/login/code", json={"ticket": body["ticket"], "code": _code(raw, 1)})
    assert r.status_code == 200, r.text
    assert c2.get("/api/auth/me").json()["two_factor"] is True
    # Same code a second time: refused.
    c3, r = _password_login("tf1")
    assert c3.post("/api/auth/login/code", json={"ticket": r.json()["ticket"], "code": _code(raw, 1)}).status_code == 401

    # Backup code works once, with or without the dash.
    c4, r = _password_login("tf1")
    r = c4.post("/api/auth/login/code", json={"ticket": r.json()["ticket"], "code": backup[0].replace("-", "").upper()})
    assert r.status_code == 200 and r.json()["backup_codes_left"] == 9
    c5, r = _password_login("tf1")
    assert c5.post("/api/auth/login/code", json={"ticket": r.json()["ticket"], "code": backup[0]}).status_code == 401


def test_admin_reset_signs_user_out_and_removes_2fa(app_client, login):
    uid = _make_user(login, "tf2")
    c, _ = _password_login("tf2")
    raw = _secret(c)
    assert c.post("/api/auth/2fa/enable", json={"code": _code(raw)}).status_code == 200
    assert {u["username"]: u for u in login("admin").get("/api/users").json()}["tf2"]["two_factor"] is True
    r = login("admin").post(f"/api/users/{uid}/reset-2fa")
    assert r.status_code == 200 and r.json()["two_factor"] is False
    assert c.get("/api/auth/me").status_code == 401  # old session ended
    c2, r = _password_login("tf2")
    assert "token" in r.json()  # password alone again
    # Only admins can reset.
    assert login("op").post(f"/api/users/{uid}/reset-2fa").status_code == 403


def test_lockout_after_many_wrong_passwords(app_client, login):
    _make_user(login, "tf3")
    c = _client()
    for _ in range(8):
        assert c.post("/api/auth/login", json={"username": "tf3", "password": "wrong-password"}).status_code == 401
    r = c.post("/api/auth/login", json={"username": "tf3", "password": PW})
    assert r.status_code == 429  # even the right password waits
    users = {u["username"]: u for u in login("admin").get("/api/users").json()}
    assert users["tf3"]["locked"] is True
    # Admin password reset unlocks.
    login("admin").patch(f"/api/users/{users['tf3']['id']}", json={"password": "another-pass-1"})
    assert c.post("/api/auth/login", json={"username": "tf3", "password": "another-pass-1"}).status_code == 200


def test_policy_forces_setup_before_anything_else(app_client, login):
    admin = login("admin")
    # An admin must protect their own account before making 2FA compulsory.
    assert admin.put("/api/settings/security", json={"require_2fa": "all"}).status_code == 422
    araw = _secret(admin)
    assert admin.post("/api/auth/2fa/enable", json={"code": _code(araw)}).status_code == 200
    try:
        r = admin.put("/api/settings/security", json={"require_2fa": "all"})
        assert r.status_code == 200, r.text
        _make_user(login, "tf4", "biologist")
        c, r = _password_login("tf4")
        assert r.json()["user"]["must_setup_2fa"] is True
        r = c.get("/api/tigers")
        assert r.status_code == 403 and r.json()["detail"] == "2FA_SETUP_REQUIRED"
        raw = _secret(c)
        assert c.post("/api/auth/2fa/enable", json={"code": _code(raw)}).status_code == 200
        assert c.get("/api/tigers").status_code == 200
        # Cannot switch it off while compulsory.
        assert c.post("/api/auth/2fa/disable", json={"password": PW}).status_code == 403
        # "admins" mode: operators are not forced.
        assert admin.put("/api/settings/security", json={"require_2fa": "admins"}).status_code == 200
        _make_user(login, "tf5", "operator")
        c5, r = _password_login("tf5")
        assert r.json()["user"]["must_setup_2fa"] is False
        assert c5.get("/api/tigers").status_code == 200
        # "staff" mode: everyone except viewers.
        assert admin.put("/api/settings/security", json={"require_2fa": "staff"}).status_code == 200
        assert _password_login("tf5")[1].json()["user"]["must_setup_2fa"] is True
        cv, r = _password_login("viewer")
        assert r.json()["user"]["must_setup_2fa"] is False
        assert cv.get("/api/tigers").status_code == 200
        # Non-admins cannot change the policy.
        assert login("bio1").put("/api/settings/security", json={"require_2fa": "none"}).status_code == 403
    finally:
        assert admin.put("/api/settings/security", json={"require_2fa": "none"}).status_code == 200
    # Switching off own 2FA needs the password.
    assert admin.post("/api/auth/2fa/disable", json={"password": "nope"}).status_code == 403
    assert admin.post("/api/auth/2fa/disable", json={"password": PW}).status_code == 200
    assert admin.get("/api/auth/me").json()["two_factor"] is False  # still signed in (cookie renewed)


def test_password_change_signs_out_other_devices(app_client, login):
    _make_user(login, "tf6")
    a, _ = _password_login("tf6")
    b, _ = _password_login("tf6")
    assert a.post("/api/auth/password", json={"old_password": PW, "new_password": "brand-new-pass"}).status_code == 200
    assert a.get("/api/auth/me").status_code == 200
    assert b.get("/api/auth/me").status_code == 401
