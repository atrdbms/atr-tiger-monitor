"""Test setup. Needs a PostgreSQL+PostGIS database that may be wiped:

  export ATR_TEST_DATABASE_URL=postgresql+psycopg://atr:atrdev@localhost:5432/atr_test
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

os.environ["ATR_DATABASE_URL"] = os.environ.get(
    "ATR_TEST_DATABASE_URL", "postgresql+psycopg://atr:atrdev@localhost:5432/atr_test"
)
os.environ["ATR_DATA_DIR"] = tempfile.mkdtemp(prefix="atr_test_data_")
os.environ["ATR_PIPELINE_JOBS"] = "0"  # process uploads inside the request, so tests can check results
os.environ["ATR_SECRET_KEY"] = "test-secret-key-with-enough-length-0123456789"


@pytest.fixture(scope="session")
def app_client():
    from sqlalchemy import text

    from app.db import engine
    from app.init_db import init_db

    with engine.begin() as c:
        c.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))
    init_db()

    from fastapi.testclient import TestClient

    from app.db import SessionLocal
    from app.main import app
    from app.models import Role, User
    from app.security import hash_password

    db = SessionLocal()
    for u, r in [("admin", Role.admin), ("op", Role.operator), ("bio1", Role.biologist), ("bio2", Role.biologist),
                 ("viewer", Role.viewer)]:
        db.add(User(username=u, full_name=u.upper(), role=r, password_hash=hash_password("password-123")))
    db.commit()
    db.close()
    return TestClient(app)


@pytest.fixture(scope="session")
def login(app_client):
    from fastapi.testclient import TestClient

    from app.main import app

    clients = {}

    def get(username: str) -> TestClient:
        if username not in clients:
            c = TestClient(app)
            r = c.post("/api/auth/login", json={"username": username, "password": "password-123"})
            assert r.status_code == 200, r.text
            clients[username] = c
        return clients[username]

    return get


@pytest.fixture(scope="session")
def photos(tmp_path_factory):
    """Synthetic photos: tiger A (3 photos, day + IR), tiger B (2 photos), all at one camera station."""
    import cv2

    from synthetic_tigers import camera_photo

    d = tmp_path_factory.mktemp("photos")
    spec = {
        "A1": (7, 1, 0, False), "A2": (7, 2, 0, True), "A3": (7, 3, 0, True),
        "B1": (108, 11, 0, False), "B2": (108, 12, 0, True),
    }
    out = {}
    for k, (tseed, pseed, station, night) in spec.items():
        img, box = camera_photo(tseed, pseed, station, night)
        p = d / f"{k}.jpg"
        cv2.imwrite(str(p), img, [cv2.IMWRITE_JPEG_QUALITY, 92])
        out[k] = (p, box)
    # a re-saved, slightly smaller copy of A1 (different bytes, same picture)
    img = cv2.imread(str(out["A1"][0]))
    small = cv2.resize(img, (img.shape[1] * 9 // 10, img.shape[0] * 9 // 10))
    p = d / "A1_resaved.jpg"
    cv2.imwrite(str(p), small, [cv2.IMWRITE_JPEG_QUALITY, 75])
    out["A1_resaved"] = (p, None)
    return out
