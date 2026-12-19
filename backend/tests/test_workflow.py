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
    assert bio2.post(f"/api/images/{S['A1']}/second-review", json={"agree": True}).status_code == 403  # biologists no longer do the 2nd check
    r = login("admin").post(f"/api/images/{S['A1']}/second-review", json={"agree": True})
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
    r = login("admin").post(f"/api/images/{S['A2']}/second-review", json={"agree": True})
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
    r = login("admin").post(f"/api/images/{S['B1']}/second-review", json={"agree": False, "decision": "new_tiger",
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


# ---------------------------------------------------------------- optional auto-accept (off by default)
def _new_photo_of_tiger_a(tmp_path, pseed, night=False):
    import cv2

    from synthetic_tigers import camera_photo

    img, box = camera_photo(7, pseed, pseed % 3 + 1, night)  # other stations: not near-duplicates
    p = tmp_path / f"A_extra_{pseed}.jpg"
    cv2.imwrite(str(p), img, [cv2.IMWRITE_JPEG_QUALITY, 92])
    return p, box


def test_auto_accept_is_off_by_default_and_admin_only(login, photos):
    bio1, admin = login("bio1"), login("admin")
    cfg = bio1.get("/api/settings/auto-accept").json()
    assert cfg["enabled"] is False and cfg["min_inliers"] >= cfg["floor_inliers"] >= cfg["strong_inliers"]
    assert login("viewer").get("/api/settings/auto-accept").status_code == 403
    assert bio1.put("/api/settings/auto-accept", json={"enabled": True, "reason": "evaluation passed"}).status_code == 403
    r = admin.put("/api/settings/auto-accept", json={"enabled": True})
    assert r.status_code == 422 and "reason" in r.json()["detail"]
    r = admin.put("/api/settings/auto-accept", json={"min_inliers": 20})
    assert r.status_code == 422
    r = admin.put("/api/settings/auto-accept", json={"min_ratio": 1.2})
    assert r.status_code == 422

    # while off, a very strong match still waits for a person
    op = login("op")
    res = upload(op, photos["A3"][0])
    S["A3"] = res["image_id"]
    img = crop(op, S["A3"], photos["A3"][1])
    assert img["status"] == "pending_review" and not img["auto_accepted"]
    assert img["candidates"][0]["band"] == "strong"


def test_auto_accept_confirms_only_very_strong_same_side_match(login, tmp_path):
    admin, op, bio1 = login("admin"), login("op"), login("bio1")
    floor = admin.get("/api/settings/auto-accept").json()["floor_inliers"]
    r = admin.put("/api/settings/auto-accept", json={"enabled": True, "min_inliers": floor, "allow_fair_quality": True,
                                                     "reason": "Test only: synthetic evaluation"})
    assert r.status_code == 200 and r.json()["enabled"] is True

    p, box = _new_photo_of_tiger_a(tmp_path, 21)
    res = upload(op, p)
    img = crop(op, res["image_id"], box)
    S["A_auto1"] = img["id"]
    assert img["candidates"][0]["inliers"] >= floor, img["candidates"][0]
    assert img["status"] == "confirmed" and img["auto_accepted"] and not img["auto_checked"]
    assert img["tiger_code"] == "ATR-T-001"
    assert img["reviews"][0]["reviewer_username"] == "system-auto-accept"
    assert "Automatic" in img["reviews"][0]["reason"]

    # a different side never auto-accepts (no verified right flank of ATR-T-001)
    p, box = _new_photo_of_tiger_a(tmp_path, 22)
    res = upload(op, p, viewpoint="right")
    img = crop(op, res["image_id"], box)
    assert img["status"] == "pending_review" and not img["auto_accepted"]

    # listed for spot-check, counted separately, not counted as reviewer agreement with the AI
    q = bio1.get("/api/review/queue?kind=spotcheck").json()
    assert [x["id"] for x in q] == [S["A_auto1"]]
    st = bio1.get("/api/stats").json()
    assert st["auto_accepted_unchecked"] == 1
    assert sum(st["ai_rank_of_confirmed_matches"].values()) == 2  # A2 and the wrong B1 review only
    acts = [a["action"] for a in admin.get("/api/audit?limit=50").json()]
    assert "review.auto_accept" in acts and "settings.auto_accept" in acts

    # the system account cannot sign in, and is not shown or editable as a user
    assert login("admin").get("/api/users").json()[0]["username"] != "system-auto-accept"
    assert all(u["username"] != "system-auto-accept" for u in admin.get("/api/users").json())
    from fastapi.testclient import TestClient

    from app.main import app
    assert TestClient(app).post("/api/auth/login", json={"username": "system-auto-accept", "password": "!"}).status_code == 401
    assert admin.post("/api/users", json={"username": "system-x", "full_name": "x", "role": "admin",
                                          "password": "0123456789ab"}).status_code == 422


def test_spot_check_confirm_and_undo(login, tmp_path):
    admin, op, bio1, bio2 = login("admin"), login("op"), login("bio1"), login("bio2")
    assert login("viewer").post(f"/api/images/{S['A_auto1']}/spot-check", json={"correct": True}).status_code == 403
    r = bio1.post(f"/api/images/{S['A_auto1']}/spot-check", json={"correct": True})
    assert r.status_code == 200 and r.json()["auto_checked"] and r.json()["status"] == "confirmed"
    assert r.json()["reviews"][-1]["agrees"] is True
    assert bio2.post(f"/api/images/{S['A_auto1']}/spot-check", json={"correct": True}).status_code == 409

    p, box = _new_photo_of_tiger_a(tmp_path, 23)
    res = upload(op, p)
    img = crop(op, res["image_id"], box)
    assert img["auto_accepted"]
    r = bio2.post(f"/api/images/{img['id']}/spot-check", json={"correct": False})
    assert r.status_code == 422
    r = bio2.post(f"/api/images/{img['id']}/spot-check", json={"correct": False, "reason": "Ear notch differs"})
    d = r.json()
    assert d["status"] == "pending_review" and d["tiger_id"] is None
    assert d["reviews"][-1]["agrees"] is False and d["reviews"][-1]["reason"] == "Ear notch differs"
    # back in the normal review queue, decided by people as usual
    assert img["id"] in [x["id"] for x in bio1.get("/api/review/queue?kind=first").json()]
    r = bio1.post(f"/api/images/{img['id']}/review", json={"decision": "uncertain", "reason": "Check with field team"})
    assert r.status_code == 200 and r.json()["status"] == "uncertain"
    cfg = admin.get("/api/settings/auto-accept").json()
    assert cfg["counts"] == {"auto_accepted": 2, "undone": 1, "waiting_spot_check": 0}

    r = admin.put("/api/settings/auto-accept", json={"enabled": False})
    assert r.status_code == 200 and r.json()["enabled"] is False
    assert admin.get("/api/audit/verify").json()["ok"]


# ---------------------------------------------------------------- forest boundaries from KML
KML = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2"><Document>
<Schema name="c" id="S_c"><SimpleField type="string" name="RANGE"/><SimpleField type="string" name="BEAT"/>
<SimpleField type="string" name="COMP_NEW"/></Schema>
{pms}
<Placemark><name>camera</name><Point><coordinates>78.70,16.30,0</coordinates></Point></Placemark>
</Document></kml>"""
PM = """<Placemark><name>{c}</name><ExtendedData><SchemaData schemaUrl="#S_c">
<SimpleData name="RANGE">{r}</SimpleData><SimpleData name="BEAT">{b}</SimpleData><SimpleData name="COMP_NEW">{c}</SimpleData>
</SchemaData></ExtendedData><Polygon><outerBoundaryIs><LinearRing><coordinates>{x0},{y0},0 {x1},{y0},0 {x1},{y1},0 {x0},{y1},0 {x0},{y0},0</coordinates>
</LinearRing></outerBoundaryIs></Polygon></Placemark>"""


def _kml(rows):
    return KML.format(pms="".join(PM.format(r=r, b=b, c=c, x0=x0, y0=y0, x1=x1, y1=y1)
                                  for r, b, c, (x0, y0, x1, y1) in rows)).encode()


def test_kml_boundaries_fill_range_beat_compartment(login, photos, tmp_path):
    admin, op, bio = login("admin"), login("op"), login("bio1")
    data = _kml([("Mannanur", "Mannanur (N)", "301", (78.70, 16.30, 78.80, 16.40)),
                 ("Mannanur", "Mannanur (S)", "302", (78.70, 16.20, 78.80, 16.30))])
    f = [("file", ("Compartment layer.kml", data, "application/vnd.google-earth.kml+xml"))]
    assert op.post("/api/areas/preview", files=f).status_code == 403
    p = admin.post("/api/areas/preview", files=f).json()
    assert p["polygons"] == 2 and p["skipped"] == 1
    assert p["suggested"] == {"range_name": "RANGE", "beat": "BEAT", "compartment": "COMP_NEW", "grid_id": None}
    assert admin.post("/api/areas/preview", files=[("file", ("x.kml", b"<html>no</html>", "text/xml"))]).status_code == 422
    bomb = b'<?xml version="1.0"?><!DOCTYPE k [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;">]><kml>&b;</kml>'
    assert admin.post("/api/areas/preview", files=[("file", ("b.kml", bomb, "text/xml"))]).status_code == 422

    # existing photo A1 (GPS 16.3412, 78.7891, range typed "Mannanur", beat "Beat 3") gets updated on import
    r = admin.post("/api/areas/import", files=f, data={"range_field": "RANGE", "beat_field": "BEAT",
                                                        "compartment_field": "COMP_NEW"}).json()
    assert r["polygons"] == 2 and r["photos_updated"] >= 1
    a1 = bio.get(f"/api/images/{S['A1']}").json()
    assert (a1["range_name"], a1["beat"], a1["compartment"], a1["area_source"]) == ("Mannanur", "Mannanur (N)", "301", "kml")

    assert op.get("/api/areas/lookup?lat=16.25&lon=78.75").json() == {"range_name": "Mannanur", "beat": "Mannanur (S)", "compartment": "302",
                                                                 "grid_id": None, "camera_id": None}
    assert op.get("/api/areas/lookup?lat=10&lon=70").json() == {"range_name": None, "beat": None, "compartment": None,
                                                           "grid_id": None, "camera_id": None}

    # new upload: typed beat is wrong -> boundary wins, with a warning
    p2, box = _new_photo_of_tiger_a(tmp_path, 41)
    res = upload(op, p2, lat="16.25", lon="78.75", beat="Wrong beat")
    assert (res["beat"], res["compartment"]) == ("Mannanur (S)", "302")
    assert "Wrong beat" in res["warning"]
    # outside every boundary: typed values kept, warning shown
    p3, _ = _new_photo_of_tiger_a(tmp_path, 42)
    res = upload(op, p3, lat="12.0", lon="77.0")
    assert res["range_name"] == "Mannanur" and res["area_source"] == "form" and "outside" in res["warning"]

    # filters and exports
    items = bio.get("/api/images?compartment=302").json()["items"]
    assert [i["compartment"] for i in items] == ["302"]
    csv_text = bio.get("/api/export/detections.csv").text
    assert "compartment" in csv_text.splitlines()[0] and ",301," in csv_text

    # re-import of the same map replaces (archives) the old one; KMZ works
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("doc.kml", _kml([("Mannanur", "Mannanur (N)", "301A", (78.70, 16.30, 78.80, 16.40))]))
    r = admin.post("/api/areas/import", files=[("file", ("Compartment layer.kmz", buf.getvalue(), "application/zip"))],
                   data={"layer": "Compartment layer.kml", "range_field": "RANGE", "beat_field": "BEAT",
                         "compartment_field": "COMP_NEW"}).json()
    assert r["replaced"] == 2 and r["polygons"] == 1
    assert bio.get(f"/api/images/{S['A1']}").json()["compartment"] == "301A"
    layers = admin.get("/api/areas").json()["layers"]
    assert len(layers) == 1 and layers[0]["polygons"] == 1
    assert admin.post("/api/areas/archive", json={"layer": "Compartment layer.kml", "reason": "test"}).json()["archived"] == 1
    assert admin.get("/api/areas").json()["layers"] == []
    assert admin.get("/api/audit/verify").json()["ok"]


# ---------------------------------------------------------------- camera-trap grid map -> Grid ID and Camera ID
GRID_KML = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2"><Document>
<Schema name="g" id="S_g"><SimpleField type="int" name="Grid_ID"/><SimpleField type="string" name="BEAT"/>
<SimpleField type="string" name="RANGE_1"/></Schema>
{pms}
</Document></kml>"""
GRID_PM = """<Placemark><name>{g}</name><ExtendedData><SchemaData schemaUrl="#S_g">
<SimpleData name="Grid_ID">{g}</SimpleData><SimpleData name="BEAT">Somasila</SimpleData><SimpleData name="RANGE_1">Kollapur</SimpleData>
</SchemaData></ExtendedData><Polygon><outerBoundaryIs><LinearRing><coordinates>{x0},{y0},0 {x1},{y0},0 {x1},{y1},0 {x0},{y1},0 {x0},{y0},0</coordinates>
</LinearRing></outerBoundaryIs></Polygon></Placemark>"""


def test_grid_map_fills_grid_and_camera_ids(login, photos, tmp_path):
    admin, op = login("admin"), login("op")
    data = GRID_KML.format(pms=GRID_PM.format(g="300", x0=79.00, y0=16.00, x1=79.06, y1=16.06)
                           + GRID_PM.format(g="301.0", x0=79.06, y0=16.00, x1=79.12, y1=16.06)).encode()
    f = [("file", ("Grids.kml", data, "application/vnd.google-earth.kml+xml"))]
    p = admin.post("/api/areas/preview", files=f).json()
    # only the grid column is suggested: range/beat come from the compartment map
    assert p["suggested"] == {"range_name": None, "beat": None, "compartment": None, "grid_id": "Grid_ID"}
    r = admin.post("/api/areas/import", files=f, data={"grid_field": "Grid_ID"}).json()
    assert r["polygons"] == 2
    assert [l["grids"] for l in admin.get("/api/areas").json()["layers"] if l["layer"] == "Grids.kml"] == [2]

    lk = op.get("/api/areas/lookup?lat=16.01&lon=79.01").json()
    assert (lk["grid_id"], lk["camera_id"]) == ("300", "300A")

    seed = iter(range(61, 90))

    def up(lat, lon, **kw):
        ph, _ = _new_photo_of_tiger_a(tmp_path, next(seed))
        return upload(op, ph, lat=str(lat), lon=str(lon), **{"camera_id": "", "grid_id": "", **kw})

    a = up(16.0100, 79.0100)
    assert (a["result"], a["grid_id"], a["camera_id"]) == ("created", "300", "300A")
    a2 = up(16.0200, 79.0100)  # latitude +0.0100: still camera A
    assert a2["camera_id"] == "300A"
    b = up(16.0250, 79.0100)  # latitude +0.0150: next letter
    assert b["camera_id"] == "300B"
    assert op.get("/api/areas/lookup?lat=16.0100&lon=79.0450").json()["camera_id"] == "300C"  # longitude +0.0350
    c = up(16.0100, 79.0450, camera_id="c")  # a bare letter typed -> grid + letter
    assert c["camera_id"] == "300C"
    other = up(16.0100, 79.0800)  # grid "301.0" in the file is stored as 301
    assert (other["grid_id"], other["camera_id"]) == ("301", "301A")
    typed = up(16.0100, 79.0100, camera_id="301B", grid_id="G-9")  # typed IDs kept, mismatch flagged
    assert typed["camera_id"] == "301B" and typed["grid_id"] == "300"
    assert "does not match grid 300" in typed["warning"] and "G-9" in typed["warning"]
    out = up(12.0, 77.0)  # outside every grid and no Camera ID typed -> refused
    assert out["result"] == "error" and "No Camera ID" in out["message"]
    assert admin.post("/api/areas/archive", json={"layer": "Grids.kml", "reason": "test"}).json()["archived"] == 2
    assert admin.get("/api/audit/verify").json()["ok"]


def test_page_and_app_js_are_revalidated(app_client):
    for path in ("/", "/static/app.js"):
        r = app_client.get(path)
        assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
