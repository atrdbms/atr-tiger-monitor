"""End-to-end workflow: upload -> duplicate checks -> crop -> suggestions -> two-person verification."""
from __future__ import annotations

import os
import stat

import pytest
from sqlalchemy import text

META = {"camera_id": "CAM-012", "grid_id": "G-45", "range_name": "Mannanur", "beat": "Beat 3",
        "captured_at": "2026-11-02T21:14", "lat": "16.3412", "lon": "78.7891", "viewpoint": "left"}


def upload(client, path, **extra):
    meta = {**META, **extra}
    with open(path, "rb") as f:
        r = client.post("/api/images", data=meta, files=[("files", (path.name, f.read(), "image/jpeg"))])
    assert r.status_code == 200, r.text
    return r.json()["results"][0]


def crop(client, image_id, box):
    r = client.put(f"/api/images/{image_id}/crop", json={"box": box})
    assert r.status_code == 200, r.text
    return client.get(f"/api/images/{image_id}").json()


S = {}


def test_upload_goes_to_crop_queue_and_original_is_protected(login, photos):
    op = login("op")
    res = upload(op, photos["A1"][0])
    assert res["result"] == "created"
    img = op.get(f"/api/images/{res['image_id']}").json()
    assert img["status"] == "needs_crop"  # no detector configured -> person draws the box
    S["A1"] = res["image_id"]

    from app.config import settings
    from app.storage import sha256_file

    from app.db import SessionLocal
    from app.models import Image

    db = SessionLocal()
    row = db.get(Image, S["A1"])
    p = settings.data_dir / row.original_path
    db.close()
    assert sha256_file(p) == res["sha256"]
    assert not (os.stat(p).st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)), "original must be read-only"
    assert sha256_file(photos["A1"][0]) == res["sha256"]


def test_exact_duplicate_is_blocked(login, photos):
    op = login("op")
    res = upload(op, photos["A1"][0])
    assert res["result"] == "duplicate"
    assert res["image_id"] == S["A1"]
    # also blocked when the operator types different metadata
    res = upload(op, photos["A1"][0], camera_id="CAM-999")
    assert res["result"] == "duplicate"


def test_near_duplicate_is_flagged(login, photos):
    op = login("op")
    res = upload(op, photos["A1_resaved"][0])
    assert res["result"] == "created"
    assert "almost identical" in res["warning"]
    assert op.get(f"/api/images/{res['image_id']}").json()["near_duplicate_of_id"] == S["A1"]
    S["A1_resaved"] = res["image_id"]


def test_crop_quality_and_first_new_tiger(login, photos):
    op, bio1, bio2 = login("op"), login("bio1"), login("bio2")
    img = crop(op, S["A1"], photos["A1"][1])
    assert img["status"] == "pending_review"
    assert img["quality_grade"] in ("good", "fair")
    assert img["info_strip"][1] > 0  # camera data bar detected and masked
    assert img["candidates"] == []  # empty database

    # operators cannot review
    assert op.post(f"/api/images/{S['A1']}/review", json={"decision": "new_tiger"}).status_code == 403
    r = bio1.post(f"/api/images/{S['A1']}/review",
                  json={"decision": "new_tiger", "new_tiger": {"name": "Mannanur male", "sex": "male", "age_class": "adult"}})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "awaiting_second_review"
    assert r.json()["tiger_code"] == "ATR-T-001"

    # same person cannot do the second review
    assert bio1.post(f"/api/images/{S['A1']}/second-review", json={"agree": True}).status_code == 403
    r = bio2.post(f"/api/images/{S['A1']}/second-review", json={"agree": True})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "new_tiger"
    assert r.json()["is_reference"] is True
    t = bio2.get("/api/tigers").json()
    assert t[0]["code"] == "ATR-T-001" and t[0]["status"] == "active"


def test_infrared_photo_of_same_tiger_is_top_suggestion(login, photos):
    op, bio1, bio2 = login("op"), login("bio1"), login("bio2")
    res = upload(op, photos["A2"][0], captured_at="2026-11-05T02:40")
    S["A2"] = res["image_id"]
    img = crop(op, S["A2"], photos["A2"][1])
    assert img["is_night_ir"] is True
    top = img["candidates"][0]
    assert top["tiger_code"] == "ATR-T-001"
    assert top["band"] == "strong", top

    # declaring a new tiger against a strong suggestion needs a reason
    r = bio1.post(f"/api/images/{S['A2']}/review", json={"decision": "new_tiger"})
    assert r.status_code == 422 and "ATR-T-001" in r.json()["detail"]

    r = bio1.post(f"/api/images/{S['A2']}/review", json={"decision": "confirmed_match", "tiger_id": top["tiger_id"]})
    assert r.json()["status"] == "awaiting_second_review"
    r = bio2.post(f"/api/images/{S['A2']}/second-review", json={"agree": True})
    assert r.json()["status"] == "confirmed"
    rev = r.json()["reviews"]
    assert rev[0]["suggested_rank"] == 1


def test_different_tiger_same_camera_station_is_not_strong(login, photos):
    op = login("op")
    res = upload(op, photos["B1"][0])
    S["B1"] = res["image_id"]
    img = crop(op, S["B1"], photos["B1"][1])
    for c in img["candidates"]:
        if c.get("tiger_code") == "ATR-T-001":
            assert c["band"] == "weak", c


def test_disagreement_is_recorded_and_resolved(login, photos):
    bio1, bio2, admin = login("bio1"), login("bio2"), login("admin")
    a = bio1.get(f"/api/images/{S['B1']}").json()
    tid = a["candidates"][0]["tiger_id"] if a["candidates"] else None
    # bio1 wrongly matches B1 to ATR-T-001
    r = bio1.post(f"/api/images/{S['B1']}/review", json={"decision": "confirmed_match", "tiger_id": tid})
    assert r.status_code == 200, r.text
    r = bio2.post(f"/api/images/{S['B1']}/second-review", json={"agree": False, "decision": "new_tiger",
                                                                 "reason": "Stripe above hip differs"})
    assert r.json()["status"] == "disputed"
    assert bio2.post(f"/api/images/{S['B1']}/resolve", json={"decision": "new_tiger", "reason": "x"}).status_code == 403
    r = admin.post(f"/api/images/{S['B1']}/resolve", json={"decision": "new_tiger", "reason": "Agree with second reviewer"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "new_tiger" and r.json()["tiger_code"] == "ATR-T-002"
    stages = [(x["stage"], x["agrees"]) for x in r.json()["reviews"]]
    assert stages == [(1, None), (2, False), (3, None)]


def test_rejected_needs_reason_and_poor_quality_blocks(login, photos):
    bio1 = login("bio1")
    assert bio1.post(f"/api/images/{S['A1_resaved']}/review", json={"decision": "rejected"}).status_code in (409, 422)


def test_gps_is_restricted_by_role(login):
    for u, visible in [("viewer", False), ("op", False), ("bio1", True), ("admin", True)]:
        d = login(u).get(f"/api/images/{S['A1']}").json()
        assert ("lat" in d) == visible, u
    assert login("viewer").get(f"/api/images/{S['A1']}/file/original").status_code == 403
    assert login("viewer").get("/api/export/detections.geojson").status_code == 403
    gj = login("bio1").get("/api/export/detections.geojson").json()
    assert len(gj["features"]) >= 2


def test_tiger_profile(login):
    p = login("viewer").get("/api/tigers/1").json()
    assert p["code"] == "ATR-T-001"
    assert p["detections"] == 2
    assert p["reference_images"]["left"] == S["A1"]
    assert p["range_beat_history"][0]["range"] == "Mannanur"
    # 2 photos x 2 reviews, plus the wrong first review of tiger B (kept on record)
    assert len(p["approval_history"]) == 5


def test_audit_chain_and_database_protections(login):
    admin = login("admin")
    v = admin.get("/api/audit/verify").json()
    assert v["ok"] and v["rows_checked"] > 10
    assert login("bio1").get("/api/audit").status_code == 403

    from app.db import engine

    for sql in ["UPDATE audit_log SET action='x' WHERE id=1", "DELETE FROM audit_log WHERE id=1",
                f"DELETE FROM images WHERE id={S['A1']}", "UPDATE reviews SET reason='x'",
                f"UPDATE images SET sha256='abc' WHERE id={S['A1']}"]:
        with pytest.raises(Exception):
            with engine.begin() as c:
                c.execute(text(sql))
    r = admin.post("/api/admin/verify-originals").json()
    assert r["failed"] == []


def test_archive_is_soft(login):
    admin = login("admin")
    assert admin.post(f"/api/images/{S['A1_resaved']}/archive", json={"reason": "Duplicate re-saved copy"}).status_code == 200
    assert login("op").get(f"/api/images/{S['A1_resaved']}").json()["archived"] is True
    ids = [i["id"] for i in admin.get("/api/images").json()["items"]]
    assert S["A1_resaved"] not in ids


def test_missing_working_copy_is_rebuilt_and_missing_original_is_reported(login):
    import shutil

    from app.config import settings
    from app.db import SessionLocal
    from app.models import Image

    bio = login("bio1")
    shutil.rmtree(settings.work_dir / str(S["A1"]))
    r = bio.get(f"/api/images/{S['A1']}/file/thumb")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"

    db = SessionLocal()
    row = db.get(Image, S["B1"])
    orig = settings.data_dir / row.original_path
    db.close()
    os.chmod(orig, 0o644)
    hidden = orig.with_suffix(".hidden")
    orig.rename(hidden)
    shutil.rmtree(settings.work_dir / str(S["B1"]))
    try:
        r = bio.get(f"/api/images/{S['B1']}/file/thumb")
        assert r.status_code == 410 and "missing" in r.json()["detail"]
    finally:
        hidden.rename(orig)
