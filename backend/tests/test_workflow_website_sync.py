"""Link with the Tiger Monitoring website: photos are fetched from the sheet's ID queue,
processed like any upload, and each change of status is sent back once."""
from __future__ import annotations

import base64

import cv2
import pytest


class FakeAppsScript:
    """Stands in for the website's Apps Script (actions idPending, idPhoto, idUpdate)."""

    def __init__(self):
        self.queue, self.photos, self.updates = {}, {}, []

    def __call__(self, action, **body):
        if action == "idPending":
            return {"ok": True, "items": [dict(v, queueNo=q) for q, v in self.queue.items() if v["status"] == "Waiting to send"]}
        if action == "idPhoto":
            q = body["queueNo"]
            if q not in self.photos:
                from app.sheet_sync import SyncError
                e = SyncError("idPhoto: photo file is missing from Drive")
                e.gone = True
                raise e
            return {"ok": True, "data": base64.b64encode(self.photos[q]).decode(), "name": f"{q}.jpg"}
        if action == "idExport":
            q = max(self.queue, default=900) + 1
            self.queue[q] = {"status": body["status"], "exported": body}
            return {"ok": True, "queueNo": q, "slNo": str(5000 + q)}
        if action == "idUpdate":
            self.queue[body["queueNo"]]["status"] = body["status"]
            self.updates.append(body)
            return {"ok": True}
        raise AssertionError(action)


@pytest.fixture()
def fake(monkeypatch):
    from app import sheet_sync

    f = FakeAppsScript()
    monkeypatch.setattr(sheet_sync, "call", f)
    return f


def _jpeg(seed_tiger, seed_photo, night=False):
    from synthetic_tigers import camera_photo

    img, box = camera_photo(seed_tiger, seed_photo, 3, night)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 92])
    return buf.tobytes(), box


def test_website_photo_is_fetched_reported_and_confirmed(login, fake):
    from app import sheet_sync

    data, box = _jpeg(611, 1)
    fake.queue[1] = {"status": "Waiting to send", "slNo": "1701", "date": "02/12/2026", "lat": "16.30000", "lon": "78.70000",
                     "range": "Mannanur", "beat": "Beat 9", "compt": "123", "addedBy": "staff1", "fileId": "abc",
                     "side": "Left"}
    fake.photos[1] = data
    fake.queue[2] = {"status": "Waiting to send", "slNo": "1702"}  # file deleted from Drive

    out = sheet_sync.run_once()
    assert out["fetched"] == 1
    by_q = {u["queueNo"]: u for u in fake.updates}
    assert by_q[1]["status"] == "Waiting for biologist" and not by_q[1]["final"]
    assert by_q[2]["status"] == "Error" and by_q[2]["final"]
    img_id = by_q[1]["imageNo"]

    admin = login("admin")
    img = admin.get(f"/api/images/{img_id}").json()
    assert img["status"] == "needs_crop" and img["camera_id"] == "TMS-website"
    assert "Sl_No 1701" in img["notes"] and img["beat"] == "Beat 9" and img["viewpoint"] == "left"

    # nothing changed -> nothing sent again, and the photo is not fetched twice
    n = len(fake.updates)
    assert sheet_sync.run_once() == {"fetched": 0, "updates_sent": 0, "new_sheet_rows": 0}
    assert len(fake.updates) == n

    # biologists identify it as a new tiger -> final result with the tiger's local name
    op, bio1, bio2 = login("op"), login("bio1"), login("bio2")
    assert op.put(f"/api/images/{img_id}/crop", json={"box": box}).status_code == 200
    sheet_sync.run_once()
    assert fake.updates[-1]["status"] == "Waiting for biologist"
    r = bio1.post(f"/api/images/{img_id}/review", json={"decision": "new_tiger", "new_tiger": {"name": "ATR M 99"}})
    assert r.status_code == 200, r.text
    sheet_sync.run_once()
    assert fake.updates[-1]["status"] == "Waiting for admin"
    assert login("admin").post(f"/api/images/{img_id}/second-review", json={"agree": True}).status_code == 200
    sheet_sync.run_once()
    last = fake.updates[-1]
    assert last["status"] == "New tiger" and last["final"] and last["tigerId"] == "ATR M 99"
    assert last["tigerCode"].startswith("ATR-T-")


def test_website_photo_already_in_id_system_reports_existing_result(login, fake):
    from app import sheet_sync

    data, _ = _jpeg(611, 1)  # same file as above
    fake.queue[3] = {"status": "Waiting to send", "slNo": "1703"}
    fake.photos[3] = data
    sheet_sync.run_once()
    u = next(u for u in fake.updates if u["queueNo"] == 3)
    assert u["status"] == "New tiger" and u["tigerId"] == "ATR M 99"


def test_photo_identified_here_is_added_to_the_sheet_once(login, fake):
    from app import sheet_sync

    sheet_sync.run_once()  # link switched on: only photos decided from now on are exported
    op, bio1, bio2 = login("op"), login("bio1"), login("bio2")
    data, box = _jpeg(733, 1)
    r = op.post("/api/images", data={"camera_id": "CAM-77", "range_name": "Amrabad", "beat": "Beat 2", "lat": "16.25",
                                     "lon": "78.80", "captured_at": "2026-12-01T05:30", "viewpoint": "right"},
                files=[("files", ("cam77.jpg", data, "image/jpeg"))])
    img_id = r.json()["results"][0]["image_id"]
    op.put(f"/api/images/{img_id}/crop", json={"box": box})
    assert sheet_sync.run_once()["new_sheet_rows"] == 0  # not decided yet
    bio1.post(f"/api/images/{img_id}/review", json={"decision": "new_tiger", "new_tiger": {"name": "ATR F 7"}})
    login("admin").post(f"/api/images/{img_id}/second-review", json={"agree": True})
    assert sheet_sync.run_once()["new_sheet_rows"] == 1
    ex = next(v["exported"] for v in fake.queue.values() if "exported" in v)
    assert ex["imageNo"] == img_id and ex["tigerId"] == "ATR F 7" and ex["status"] == "New tiger"
    assert ex["date"] == "01/12/2026" and ex["lat"] == "16.25000" and ex["lon"] == "78.80000"
    assert ex["beat"] == "Beat 2" and ex["camera"] == "CAM-77" and len(ex["photo"]) > 1000
    assert sheet_sync.run_once()["new_sheet_rows"] == 0  # never twice
