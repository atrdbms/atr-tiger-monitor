"""Link with the Tiger Monitoring website (Google Sheet + Drive, through its Apps Script web app).

Forest staff upload camera-trap photos on the Tiger Monitoring website. The photo is saved to
Google Drive and listed in the sheet's "ID_Queue" tab. This server cannot be reached from the
internet (Tailscale only), so it fetches the work itself:

1. Every few minutes it asks the Apps Script for queue entries that are "Waiting to send"
   (action idPending), downloads each photo through the Apps Script (idPhoto) and stores it
   exactly like a photo uploaded on this site, by the reserved account "sheet-sync".
2. The normal pipeline runs: tiger box, quality, top-5 suggestions, and the optional
   auto-accept rule (Settings, admin only). Everything else waits for a biologist here.
3. Each time a photo's state changes, the result is sent back (idUpdate): "Waiting for
   biologist", "Auto-identified", "Confirmed by biologist", the tiger and the matching points.

Switched on by ATR_SHEET_SYNC_URL + ATR_SHEET_SYNC_KEY (see deploy/.env.example).
Only one server worker runs the sync at a time (PostgreSQL advisory lock).
"""
from __future__ import annotations

import base64
import json
import logging
import threading
import time
import urllib.request
from datetime import datetime, timezone

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from . import audit, storage
from .config import settings
from .db import SessionLocal, engine
from .models import AppSetting, Image, ImageStatus, Review, Role, SheetLink, Tiger, User, Viewpoint

log = logging.getLogger("atr.sheet_sync")

SYNC_USERNAME = "sheet-sync"
LOCK_ID = 74_210_001  # any fixed number, shared by all workers
FETCH_PER_CYCLE = 20
state: dict = {"enabled": False, "last_run": None, "last_error": None, "fetched": 0, "updates_sent": 0}


class SyncError(Exception):
    pass


def call(action: str, **body) -> dict:
    """POST to the Apps Script web app. Google answers a POST with a redirect that must be
    followed with GET; urllib does that by itself."""
    payload = json.dumps({"action": action, "syncKey": settings.sheet_sync_key, **body}).encode()
    req = urllib.request.Request(settings.sheet_sync_url, data=payload,
                                 headers={"Content-Type": "text/plain;charset=utf-8"}, method="POST")
    with urllib.request.urlopen(req, timeout=90) as r:
        raw = r.read()
    try:
        out = json.loads(raw)
    except ValueError:
        raise SyncError(f"{action}: the Apps Script did not answer with JSON (is the web-app link right?)")
    if not out.get("ok"):
        err = SyncError(f"{action}: {out.get('error') or 'refused'}")
        err.gone = bool(out.get("gone"))  # type: ignore[attr-defined]
        raise err
    return out


def sync_user(db: Session) -> User:
    u = db.execute(select(User).where(User.username == SYNC_USERNAME)).scalar()
    if u is None:
        # Cannot sign in: inactive, and '!' is not a valid bcrypt hash.
        u = User(username=SYNC_USERNAME, full_name="Tiger Monitoring website (automatic)",
                 designation="Photos uploaded by forest staff on the Tiger Monitoring website",
                 role=Role.operator, password_hash="!", is_active=False)
        db.add(u)
        db.flush()
    return u


def _date(s: str | None) -> datetime | None:
    s = (s or "").strip()
    for fmt in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y", "%Y-%m-%d"):
        try:
            from zoneinfo import ZoneInfo
            return datetime.strptime(s, fmt).replace(tzinfo=ZoneInfo(settings.timezone))
        except ValueError:
            continue
    return None


def _point(lat, lon) -> str | None:
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
        return None
    return f"SRID=4326;POINT({lon} {lat})"


def _side(s: str | None) -> Viewpoint:
    s = (s or "").strip().lower()
    return {"left": Viewpoint.left, "l": Viewpoint.left, "right": Viewpoint.right, "r": Viewpoint.right,
            "front": Viewpoint.front}.get(s, Viewpoint.unknown)


def tiger_label(t: Tiger | None) -> str:
    if t is None:
        return ""
    return (t.name or "").strip() or t.code


def result_for(db: Session, link: SheetLink) -> dict:
    """What to tell the website about this photo now."""
    img = db.get(Image, link.image_id) if link.image_id else None
    base = {"imageNo": img.id if img else None, "tigerId": "", "tigerCode": "", "points": None, "final": False}
    if img is None:
        return {**base, "status": "Error", "detail": "The photo could not be read", "final": True}
    if img.archived_at is not None:
        return {**base, "status": "Removed", "detail": "Archived in the ID system: " + (img.archive_reason or ""), "final": True}
    t = db.get(Tiger, img.tiger_id) if img.tiger_id else None
    known = [c for c in (img.candidates or []) if not c.get("pending_peer")]
    top = known[0] if known else None
    pts = top["inliers"] if top else None
    sugg = (f"Best suggestion {top.get('tiger_code')}{' (' + top['tiger_name'] + ')' if top.get('tiger_name') else ''}: "
            f"{top['inliers']} matching points ({top.get('band', '')})") if top else "No similar tiger found yet"
    s = img.status
    if s == ImageStatus.processing:
        return {**base, "status": "Received", "detail": "Being processed"}
    if s == ImageStatus.needs_crop:
        return {**base, "status": "Waiting for biologist", "detail": "A box must be drawn around the tiger in the ID system"}
    if s == ImageStatus.pending_review:
        return {**base, "status": "Waiting for biologist", "detail": sugg, "points": pts}
    if s == ImageStatus.awaiting_second_review:
        return {**base, "status": "Waiting for second biologist", "detail": f"First biologist chose {tiger_label(t) or 'a new tiger'}",
                "points": pts}
    if s == ImageStatus.disputed:
        return {**base, "status": "Waiting for biologist", "detail": "The two biologists disagree; an administrator will decide"}
    if s == ImageStatus.uncertain:
        return {**base, "status": "Uncertain", "detail": "A biologist could not decide. " + sugg, "points": pts}
    if s == ImageStatus.rejected:
        return {**base, "status": "Rejected", "detail": "Not usable for identification (no tiger, or too poor)", "final": True}
    if s == ImageStatus.failed:
        return {**base, "status": "Error", "detail": "Processing failed: " + (img.processing_error or "")[:200]}
    if s in (ImageStatus.confirmed, ImageStatus.new_tiger):
        cand = next((c for c in known if t and c["tiger_id"] == t.id), None)
        out = {**base, "tigerId": tiger_label(t), "tigerCode": t.code if t else "", "final": True,
               "points": cand["inliers"] if cand else None}
        if img.auto_accepted and not img.auto_checked:
            return {**out, "status": "Auto-identified",
                    "detail": f"Very strong stripe match ({out['points']} points) with {t.code if t else '?'}; a biologist will spot-check it"}
        if s == ImageStatus.new_tiger:
            return {**out, "status": "New tiger", "detail": f"Confirmed by biologists as a new tiger, {t.code if t else ''}"}
        return {**out, "status": "Confirmed by biologist",
                "detail": f"{t.code if t else ''}" + (" (automatic match checked by a biologist)" if img.auto_accepted else "")}
    return {**base, "status": s.value, "detail": ""}


def fetch_new(db: Session) -> list[int]:
    """Download photos waiting in the sheet's queue. Returns new image ids to process."""
    from .routers.images import ingest_bytes  # here to avoid an import cycle

    items = call("idPending", limit=FETCH_PER_CYCLE).get("items") or []
    if not items:
        return []
    user = sync_user(db)
    known_hashes = [(i, h) for i, h in db.execute(select(Image.id, Image.phash).where(Image.phash.is_not(None))).all()]
    new_ids = []
    for it in items:
        q = int(it["queueNo"])
        if db.execute(select(SheetLink).where(SheetLink.queue_no == q)).scalar():
            continue  # already here; its status is reported below
        try:
            ph = call("idPhoto", queueNo=q)
        except SyncError as e:
            if getattr(e, "gone", False):
                db.add(SheetLink(queue_no=q, image_id=None, sl_no=str(it.get("slNo") or "")))
                db.commit()
            log.warning("queue %s: %s", q, e)
            continue
        data = base64.b64decode(ph["data"])
        name = ph.get("name") or f"sheet-{q}.jpg"
        sl = str(it.get("slNo") or "")
        notes = (f"From the Tiger Monitoring website: record Sl_No {sl}, ID queue {q}, uploaded by "
                 f"{it.get('addedBy') or '?'}. Drive file {it.get('fileId') or '?'}.")
        r = ingest_bytes(db, user, data, name, known_hashes, None, camera_id=settings.sheet_sync_camera,
                         captured_at=_date(it.get("date")), range_name=it.get("range"), beat=it.get("beat"),
                         compartment=it.get("compt"), location_name=it.get("location"),
                         location=_point(it.get("lat"), it.get("lon")), viewpoint=_side(it.get("side")), notes=notes)
        if r["result"] == "error":
            log.warning("queue %s: %s", q, r.get("message"))
            db.add(SheetLink(queue_no=q, image_id=None, sl_no=sl))
        else:
            db.add(SheetLink(queue_no=q, image_id=r["image_id"], sl_no=sl))
            if r["result"] == "created":
                new_ids.append(r["image_id"])
            audit.log(db, user, "sheet_sync.fetch", "image", r["image_id"], {"queue_no": q, "sl_no": sl, "result": r["result"]}, None)
        db.commit()
        state["fetched"] += 1
    return new_ids


def report(db: Session) -> int:
    """Send every changed result back to the sheet."""
    sent = 0
    for link in db.execute(select(SheetLink).order_by(SheetLink.id)).scalars().all():
        res = result_for(db, link)
        if link.last_sent == res:
            continue
        call("idUpdate", queueNo=link.queue_no, **res)
        link.last_sent = res
        db.commit()
        sent += 1
    state["updates_sent"] += sent
    return sent


EXPORT_KEY = "sheet_export_since"
EXPORT_PER_CYCLE = 10
FINAL = (ImageStatus.confirmed, ImageStatus.new_tiger)


def export_since(db: Session) -> datetime:
    """Photos decided after the link was first switched on are exported; older ones are not
    (they may already be in the sheet)."""
    row = db.get(AppSetting, EXPORT_KEY)
    if row is None:
        now = datetime.now(timezone.utc)
        row = AppSetting(key=EXPORT_KEY, value={"since": now.isoformat()}, updated_by_id=sync_user(db).id)
        db.add(row)
        db.commit()
        return now
    return datetime.fromisoformat(row.value["since"])


def export_decided(db: Session) -> int:
    """Photos uploaded directly here (not from the website) that a biologist has identified get
    a new row in the Tiger Monitoring sheet, with the photo saved to Google Drive."""
    since = export_since(db)
    user = sync_user(db)
    last_review = select(func.max(Review.created_at)).where(Review.image_id == Image.id).scalar_subquery()
    q = (select(Image).where(Image.status.in_(FINAL), Image.archived_at.is_(None), Image.uploaded_by_id != user.id,
                             ~select(SheetLink.id).where(SheetLink.image_id == Image.id).exists(),
                             (Image.auto_accepted.is_(False)) | (Image.auto_checked.is_(True)),
                             last_review >= since)
         .order_by(Image.id).limit(EXPORT_PER_CYCLE))
    done = 0
    for img in db.execute(q).scalars().all():
        t = db.get(Tiger, img.tiger_id) if img.tiger_id else None
        lat = lon = None
        if img.location is not None:
            lat, lon = db.execute(select(func.ST_Y(func.ST_GeomFromWKB(func.ST_AsBinary(Image.location))),
                                         func.ST_X(func.ST_GeomFromWKB(func.ST_AsBinary(Image.location))))
                                  .where(Image.id == img.id)).one()
        photo = storage.work_dir(img.id) / "display.jpg"
        if not photo.exists():
            storage.rebuild_work_files(img)
        from zoneinfo import ZoneInfo
        cap = img.captured_at.astimezone(ZoneInfo(settings.timezone)) if img.captured_at else None
        res = result_for(db, SheetLink(image_id=img.id))
        out = call("idExport", imageNo=img.id, date=cap.strftime("%d/%m/%Y") if cap else "",
                   lat=f"{lat:.5f}" if lat is not None else "", lon=f"{lon:.5f}" if lon is not None else "",
                   range=img.range_name or "", beat=img.beat or "", compt=img.compartment or "",
                   location=img.location_name or "", camera=img.camera_id or "",
                   tigerId=tiger_label(t), tigerCode=t.code if t else "", status=res["status"], detail=res["detail"],
                   points=res["points"], photoName=f"ID{img.id}_{img.original_filename}"[:120],
                   photo=base64.b64encode(photo.read_bytes()).decode() if photo.exists() else "")
        db.add(SheetLink(queue_no=int(out["queueNo"]), image_id=img.id, sl_no=str(out.get("slNo") or ""), last_sent=res))
        audit.log(db, user, "sheet_sync.export", "image", img.id, {"queue_no": out["queueNo"], "sl_no": out.get("slNo")}, None)
        db.commit()
        done += 1
    return done


def run_once() -> dict:
    from .pipeline import runner
    from .routers.images import _process_bg

    db = SessionLocal()
    try:
        new_ids = fetch_new(db)
        if new_ids:
            runner.submit(_process_bg, new_ids)
        sent = report(db)
        try:
            exported = export_decided(db)
        except SyncError as e:  # e.g. the website's Apps Script is an older version without idExport
            db.rollback()
            log.warning("could not add identified photos to the sheet: %s", e)
            exported = 0
        state["last_run"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        state["last_error"] = None
        return {"fetched": len(new_ids), "updates_sent": sent, "new_sheet_rows": exported}
    except Exception as e:
        db.rollback()
        state["last_error"] = f"{type(e).__name__}: {e}"
        raise
    finally:
        db.close()


def _loop() -> None:
    wait = max(30.0, settings.sheet_sync_minutes * 60)
    while True:
        try:
            with engine.connect() as conn:
                if not conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK_ID}).scalar():
                    conn.rollback()
                    time.sleep(wait)  # another worker runs the sync; check again later in case it stops
                    continue
                conn.commit()
                log.info("website photo sync running every %.1f minutes", wait / 60)
                while True:
                    try:
                        run_once()
                    except Exception:
                        log.exception("website photo sync failed (will retry)")
                    conn.execute(text("SELECT 1"))  # keep the lock's connection alive
                    conn.commit()
                    time.sleep(wait)
        except Exception:
            log.exception("website photo sync: database connection lost")
            time.sleep(wait)


def start() -> None:
    if not (settings.sheet_sync_url and settings.sheet_sync_key):
        return
    state["enabled"] = True
    threading.Thread(target=_loop, name="sheet-sync", daemon=True).start()
