from __future__ import annotations

import logging
from datetime import datetime
from zoneinfo import ZoneInfo

import cv2
from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .. import areas, audit, auto_accept, services, storage
from ..config import settings
from ..db import SessionLocal, get_db
from ..models import Image, ImageStatus, Tiger, User, Viewpoint
from ..pipeline import features as F
from ..pipeline import runner
from ..pipeline.preprocess import apply_crop
from ..security import can, current_user, require
from .auth import _client_ip

router = APIRouter(prefix="/api", tags=["images"])

MAX_BYTES = 60 * 1024 * 1024


def _process_bg(ids: list[int]) -> None:
    db = SessionLocal()
    try:
        for i in ids:
            runner.process_image(db, i)
            db.expunge_all()  # do not keep every processed photo in memory until the batch ends
    except Exception:
        logging.getLogger("atr").exception("background processing failed")
    finally:
        db.close()


def _parse_time(s: str | None) -> datetime | None:
    if not s:
        return None
    s = s.strip()
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=ZoneInfo(settings.timezone))
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(s)
        return dt if dt.tzinfo else dt.replace(tzinfo=ZoneInfo(settings.timezone))
    except ValueError:
        raise HTTPException(422, f"Cannot read date/time '{s}'")


def _point(lat, lon):
    if lat in (None, "") or lon in (None, ""):
        return None
    lat, lon = float(lat), float(lon)
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise HTTPException(422, "GPS coordinates out of range")
    return f"SRID=4326;POINT({lon} {lat})"


def ingest_bytes(db: Session, user: User, data: bytes, name: str, known_hashes: list, ip: str | None, *,
                 camera_id: str, grid_id: str | None = None, captured_at: datetime | None = None,
                 range_name: str | None = None, beat: str | None = None, compartment: str | None = None,
                 location_name: str | None = None, location: str | None = None,
                 viewpoint: Viewpoint = Viewpoint.unknown, session_label: str | None = None,
                 notes: str | None = None) -> dict:
    """Store one uploaded photo (checksum, duplicate checks, metadata). Used by the upload page
    and by the Tiger Monitoring sheet sync. The caller commits and starts processing."""
    if len(data) > MAX_BYTES:
        return {"filename": name, "result": "error", "message": "File larger than 60 MB"}
    sha = storage.sha256_bytes(data)
    dup = db.execute(select(Image).where(Image.sha256 == sha)).scalar()
    if dup:
        audit.log(db, user, "image.duplicate_blocked", "image", dup.id, {"filename": name, "sha256": sha}, ip)
        return {
            "filename": name, "result": "duplicate", "sha256": sha, "image_id": dup.id,
            "message": f"Exact copy of image #{dup.id} ({dup.original_filename}), uploaded "
                       f"{dup.uploaded_at:%d %b %Y}. Status: {dup.status.value}"
                       + (f", tiger {dup.tiger.code}" if dup.tiger else "") + ". Not added again.",
        }
    try:
        bgr = storage.decode(data)
    except Exception:
        return {"filename": name, "result": "error", "message": "Not a readable image"}
    exif = storage.read_exif(data)
    ph = storage.dhash64(bgr)
    near = None
    for iid, h in known_hashes:
        if storage.hamming(ph, h) <= settings.near_dup_hamming:
            near = iid
            break
    cap, src = captured_at, "form"
    if exif.get("captured_at"):
        cap, src = exif["captured_at"].replace(tzinfo=ZoneInfo(settings.timezone)), "exif"
    pt = location or (_point(exif["lat"], exif["lon"]) if "lat" in exif else None)
    typed_camera = (camera_id or "").strip()
    if not typed_camera:
        # Camera ID from the grid map (grid number + letter): needs a GPS point inside a loaded grid
        grid = None
        if pt:
            lon_s, lat_s = pt.split("(")[1].rstrip(")").split()
            grid = areas.lookup(db, float(lat_s), float(lon_s))["grid_id"]
        if not grid:
            return {"filename": name, "result": "error",
                    "message": "No Camera ID: type one, or give GPS that falls inside the loaded grid map"
                               + ("" if pt else " (this photo has no GPS)")}
    rel = storage.store_original(data, sha, name)
    img = Image(
        sha256=sha, phash=ph, near_duplicate_of_id=near, original_filename=name[:300], original_path=rel,
        file_size=len(data), width=bgr.shape[1], height=bgr.shape[0], camera_id=typed_camera,
        grid_id=(grid_id or "").strip() or None, captured_at=cap, captured_at_source=src,
        range_name=(range_name or "").strip() or None, beat=(beat or "").strip() or None,
        compartment=(compartment or "").strip() or None, area_source="form",
        location_name=(location_name or "").strip() or None, location=pt, viewpoint=viewpoint,
        session_label=(session_label or "").strip() or None, notes=notes, status=ImageStatus.processing,
        uploaded_by_id=user.id,
    )
    db.add(img)
    db.flush()
    area_warnings = areas.apply_to_image(db, img)  # Range / Beat / Compartment / Grid from loaded boundaries
    area_warnings += areas.fill_camera(db, img, typed_camera)  # blank Camera ID -> grid + letter (300A)
    known_hashes.append((img.id, ph))
    audit.log(db, user, "image.upload", "image", img.id,
              {"filename": name, "sha256": sha, "camera_id": img.camera_id, "near_duplicate_of": near}, ip)
    r = {"filename": name, "result": "created", "image_id": img.id, "sha256": sha,
         "camera_id": img.camera_id, "grid_id": img.grid_id,
         "range_name": img.range_name, "beat": img.beat, "compartment": img.compartment, "area_source": img.area_source}
    warns = []
    if near:
        warns.append(f"Looks almost identical to image #{near} (resized or re-saved copy, or a burst frame). Check before reviewing.")
    warns += area_warnings
    if warns:
        r["warning"] = " ".join(warns)
    return r



@router.post("/images")
async def upload(
    request: Request,
    background: BackgroundTasks,
    files: list[UploadFile] = File(...),
    camera_id: str = Form(""),
    grid_id: str | None = Form(None),
    captured_at: str | None = Form(None),
    range_name: str | None = Form(None),
    beat: str | None = Form(None),
    compartment: str | None = Form(None),
    location_name: str | None = Form(None),
    lat: str | None = Form(None),
    lon: str | None = Form(None),
    viewpoint: Viewpoint = Form(Viewpoint.unknown),
    session_label: str | None = Form(None),
    notes: str | None = Form(None),
    user: User = Depends(require("upload")),
    db: Session = Depends(get_db),
):
    form_time = _parse_time(captured_at)
    form_point = _point(lat, lon)
    ip = _client_ip(request)
    results, new_ids = [], []
    known_hashes = [(i, h) for i, h in db.execute(select(Image.id, Image.phash).where(Image.phash.is_not(None))).all()]
    for uf in files:
        data = await uf.read()
        name = uf.filename or "upload.jpg"
        r = ingest_bytes(db, user, data, name, known_hashes, ip, camera_id=camera_id, grid_id=grid_id, captured_at=form_time,
                         range_name=range_name, beat=beat, compartment=compartment, location_name=location_name,
                         location=form_point, viewpoint=viewpoint, session_label=session_label, notes=notes)
        if r["result"] == "created":
            new_ids.append(r["image_id"])
        results.append(r)
    db.commit()
    if new_ids:
        background.add_task(runner.submit, _process_bg, new_ids)
    return {"results": results}


@router.get("/images")
def list_images(
    status: str | None = None,
    tiger_id: int | None = None,
    camera_id: str | None = None,
    range_name: str | None = None,
    beat: str | None = None,
    compartment: str | None = None,
    viewpoint: str | None = None,
    night_ir: bool | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    q: str | None = None,
    include_archived: bool = False,
    page: int = Query(1, ge=1),
    per_page: int = Query(48, ge=1, le=200),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    stmt = select(Image)
    if not include_archived:
        stmt = stmt.where(Image.archived_at.is_(None))
    if status:
        stmt = stmt.where(Image.status.in_([ImageStatus(s) for s in status.split(",")]))
    if tiger_id:
        stmt = stmt.where(Image.tiger_id == tiger_id)
    if camera_id:
        stmt = stmt.where(Image.camera_id == camera_id)
    if range_name:
        stmt = stmt.where(Image.range_name.ilike(range_name))
    if beat:
        stmt = stmt.where(Image.beat.ilike(beat))
    if compartment:
        stmt = stmt.where(Image.compartment.ilike(compartment))
    if viewpoint:
        stmt = stmt.where(Image.viewpoint == Viewpoint(viewpoint))
    if night_ir is not None:
        stmt = stmt.where(Image.is_night_ir.is_(night_ir))
    if date_from:
        stmt = stmt.where(Image.captured_at >= _parse_time(date_from))
    if date_to:
        stmt = stmt.where(Image.captured_at <= _parse_time(date_to + "T23:59" if len(date_to) == 10 else date_to))
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Image.original_filename.ilike(like), Image.camera_id.ilike(like), Image.grid_id.ilike(like),
                              Image.sha256.like(q.lower() + "%")))
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar()
    rows = db.execute(stmt.order_by(Image.captured_at.desc().nulls_last(), Image.id.desc())
                      .offset((page - 1) * per_page).limit(per_page)).scalars()
    return {"total": total, "page": page, "items": [services.image_out(i, user) for i in rows]}


def _get(db: Session, image_id: int) -> Image:
    img = db.get(Image, image_id)
    if not img:
        raise HTTPException(404, "No such image")
    return img


@router.get("/images/{image_id}")
def get_image(image_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return services.image_out(_get(db, image_id), user, full=True)


@router.get("/images/{image_id}/file/{kind}")
def image_file(image_id: int, kind: str, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    img = _get(db, image_id)
    if kind == "original":
        if not can(user, "download_original"):
            raise HTTPException(403, "Your role cannot download originals (they may contain GPS in EXIF)")
        audit.log(db, user, "image.download_original", "image", img.id, None, _client_ip(request))
        db.commit()
        return FileResponse(storage.original_abspath(img.original_path), filename=img.original_filename)
    if kind not in ("display", "thumb", "crop"):
        raise HTTPException(404)
    p = settings.work_dir / str(img.id) / f"{kind}.jpg"
    if not p.exists():
        if img.status == ImageStatus.processing:
            raise HTTPException(404, "Not processed yet")
        # Working copies can be re-made from the original (e.g. after a restore).
        if not storage.rebuild_work_files(img):
            logging.getLogger("atr").warning("image %s: original file missing at %s", img.id, img.original_path)
            raise HTTPException(410, "The original photo file is missing on the server. "
                                     "Run 'python -m app.cli verify-originals' and restore it from backup.")
        if not p.exists():
            raise HTTPException(404, "No crop yet")
    return FileResponse(p, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=300"})


@router.get("/images/{image_id}/compare/{ref_id}")
def compare(image_id: int, ref_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Side-by-side picture of the two crops with matched stripe points joined by lines."""
    a, b = _get(db, image_id), _get(db, ref_id)
    fa, fb = F.load(a.id), F.load(b.id)
    if fa is None or fb is None:
        raise HTTPException(404, "Features not computed")
    r = F.match(fa, fb, want_pairs=True)
    ca = cv2.imread(str(settings.work_dir / str(a.id) / "crop.jpg"))
    cb = cv2.imread(str(settings.work_dir / str(b.id) / "crop.jpg"))
    # crop.jpg may be downscaled; features are in normalise_gray scale of the full crop,
    # which draw_matches reproduces from whatever crop it is given.
    from ..pipeline.preprocess import normalise_gray
    sa = fa.size[0] / normalise_gray(ca)[0].shape[1]
    sb = fb.size[0] / normalise_gray(cb)[0].shape[1]
    pairs = [[x1 / sa, y1 / sa, x2 / sb, y2 / sb] for x1, y1, x2, y2 in r.pairs]
    vis = F.draw_matches(ca, cb, pairs)
    label = f"#{a.id} vs #{b.id}: {r.inliers} matching stripe points - suggestion only, check by eye"
    vis = cv2.copyMakeBorder(vis, 40, 0, 0, 0, cv2.BORDER_CONSTANT, value=(255, 255, 255))
    cv2.putText(vis, label, (10, 27), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (30, 30, 30), 2, cv2.LINE_AA)
    ok, buf = cv2.imencode(".jpg", vis, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return Response(buf.tobytes(), media_type="image/jpeg")


class CropIn(BaseModel):
    box: list[float] | None = None  # x, y, w, h in original pixels; None = whole frame
    viewpoint: Viewpoint | None = None


@router.put("/images/{image_id}/crop")
def set_crop(image_id: int, body: CropIn, request: Request, background: BackgroundTasks,
             user: User = Depends(require("set_crop")), db: Session = Depends(get_db)):
    img = _get(db, image_id)
    if img.status in services.FINAL or img.status == ImageStatus.awaiting_second_review:
        raise HTTPException(409, "Image already verified; crop is locked")
    if body.box is not None:
        if len(body.box) != 4:
            raise HTTPException(422, "box must be [x, y, w, h]")
        x, y, w, h = body.box
        x, y = max(0, x), max(0, y)
        w, h = min(w, img.width - x), min(h, img.height - y)
        if w < 32 or h < 32:
            raise HTTPException(422, "Crop box too small")
        box = [round(x), round(y), round(w), round(h)]
    else:
        box = [0, 0, img.width, img.height]
    audit.log(db, user, "image.crop", "image", img.id,
              {"from": img.crop_box, "to": box, "viewpoint": body.viewpoint.value if body.viewpoint else None}, _client_ip(request))
    img.crop_box, img.crop_source = box, ("manual" if body.box else "full")
    if body.viewpoint:
        img.viewpoint, img.viewpoint_source = body.viewpoint, "operator"
    img.status = ImageStatus.processing
    db.commit()
    background.add_task(runner.submit, _process_bg, [img.id])
    return {"ok": True}


class MetaIn(BaseModel):
    camera_id: str | None = None
    grid_id: str | None = None
    captured_at: str | None = None
    range_name: str | None = None
    beat: str | None = None
    compartment: str | None = None
    location_name: str | None = None
    lat: float | None = None
    lon: float | None = None
    viewpoint: Viewpoint | None = None
    session_label: str | None = None
    notes: str | None = None
    reason: str


@router.patch("/images/{image_id}")
def edit_metadata(image_id: int, body: MetaIn, request: Request, user: User = Depends(require("upload")),
                  db: Session = Depends(get_db)):
    img = _get(db, image_id)
    if not body.reason.strip():
        raise HTTPException(422, "Give a reason for the correction")
    changes = {}
    for f in ("camera_id", "grid_id", "range_name", "beat", "compartment", "location_name", "session_label", "notes", "viewpoint"):
        v = getattr(body, f)
        if v is not None and v != getattr(img, f):
            if f == "viewpoint" and img.status in services.FINAL:
                raise HTTPException(409, "Viewpoint of a verified photo can only change through a new review")
            changes[f] = {"from": getattr(img, f), "to": v}
            setattr(img, f, v)
    if body.captured_at:
        t = _parse_time(body.captured_at)
        changes["captured_at"] = {"from": img.captured_at, "to": t}
        img.captured_at, img.captured_at_source = t, "corrected"
    if body.lat is not None and body.lon is not None:
        if not can(user, "view_gps"):
            raise HTTPException(403, "Your role cannot edit GPS")
        changes["location"] = "changed"  # coordinates themselves stay out of the log
        img.location = _point(body.lat, body.lon)
        for w in areas.apply_to_image(db, img):
            changes.setdefault("area_warnings", []).append(w)
    elif any(k in changes for k in ("range_name", "beat", "compartment")):
        img.area_source = "form"
    audit.log(db, user, "image.edit", "image", img.id, {"changes": changes, "reason": body.reason}, _client_ip(request))
    db.commit()
    return services.image_out(img, user, full=True)


@router.post("/images/{image_id}/reprocess")
def reprocess(image_id: int, background: BackgroundTasks, user: User = Depends(require("set_crop")), db: Session = Depends(get_db)):
    img = _get(db, image_id)
    if img.status in (ImageStatus.pending_review, ImageStatus.uncertain, ImageStatus.failed):
        background.add_task(runner.submit, _refresh_or_process, img.id)
        return {"ok": True}
    raise HTTPException(409, "Only unverified photos can be reprocessed")


def _refresh_or_process(image_id: int):
    db = SessionLocal()
    try:
        runner.process_image(db, image_id)
    finally:
        db.close()


class ArchiveIn(BaseModel):
    reason: str


@router.post("/images/{image_id}/archive")
def archive(image_id: int, body: ArchiveIn, request: Request, user: User = Depends(require("archive")), db: Session = Depends(get_db)):
    img = _get(db, image_id)
    if not body.reason.strip():
        raise HTTPException(422, "Archiving needs a reason")
    from datetime import timezone as tz
    img.archived_at, img.archived_by_id, img.archive_reason = datetime.now(tz.utc), user.id, body.reason
    audit.log(db, user, "image.archive", "image", img.id, {"reason": body.reason}, _client_ip(request))
    db.commit()
    return {"ok": True}


@router.post("/images/{image_id}/restore")
def restore(image_id: int, request: Request, user: User = Depends(require("archive")), db: Session = Depends(get_db)):
    img = _get(db, image_id)
    img.archived_at = img.archived_by_id = img.archive_reason = None
    audit.log(db, user, "image.restore", "image", img.id, None, _client_ip(request))
    db.commit()
    return {"ok": True}


@router.get("/images/{image_id}/verify-checksum")
def verify_checksum(image_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    img = _get(db, image_id)
    ok = storage.verify_original(img.original_path, img.sha256)
    return {"image_id": img.id, "sha256": img.sha256, "ok": ok}


# ---------------------------------------------------------------- reviews
class ReviewIn(BaseModel):
    decision: str
    tiger_id: int | None = None
    viewpoint: Viewpoint | None = None
    reason: str | None = None
    quality_override_reason: str | None = None
    species_confirmed_tiger: bool = True
    new_tiger: dict | None = None


def _after_decision(ref_id: int, pending_ids: list[int]):
    db = SessionLocal()
    try:
        runner.add_reference_to_queue(db, ref_id, pending_ids)
    except Exception:
        logging.getLogger("atr").exception("updating suggestions after a decision failed")
    finally:
        db.close()


def _queue_ids(db: Session, exclude: int) -> list[int]:
    return [i for i in db.execute(select(Image.id).where(
        Image.status.in_([ImageStatus.pending_review, ImageStatus.uncertain]), Image.archived_at.is_(None), Image.id != exclude
    )).scalars()]


@router.post("/images/{image_id}/review")
def review(image_id: int, body: ReviewIn, request: Request, background: BackgroundTasks,
           user: User = Depends(require("review")), db: Session = Depends(get_db)):
    img = _get(db, image_id)
    services.first_review(db, user, img, body.model_dump(), _client_ip(request))
    db.commit()
    db.refresh(img)
    background.add_task(runner.submit, _after_decision, img.id, _queue_ids(db, img.id))
    return services.image_out(img, user, full=True)


class SecondIn(BaseModel):
    agree: bool
    decision: str | None = None
    tiger_id: int | None = None
    reason: str | None = None


@router.post("/images/{image_id}/second-review")
def second(image_id: int, body: SecondIn, request: Request, background: BackgroundTasks,
           user: User = Depends(require("second_review")), db: Session = Depends(get_db)):
    img = _get(db, image_id)
    services.second_review(db, user, img, body.model_dump(), _client_ip(request))
    db.commit()
    db.refresh(img)
    background.add_task(runner.submit, _after_decision, img.id, _queue_ids(db, img.id))
    return services.image_out(img, user, full=True)


class ResolveIn(BaseModel):
    decision: str
    tiger_id: int | None = None
    reason: str
    new_tiger: dict | None = None


@router.post("/images/{image_id}/resolve")
def resolve(image_id: int, body: ResolveIn, request: Request, background: BackgroundTasks,
            user: User = Depends(require("resolve_dispute")), db: Session = Depends(get_db)):
    img = _get(db, image_id)
    services.resolve_dispute(db, user, img, body.model_dump(), _client_ip(request))
    db.commit()
    db.refresh(img)
    background.add_task(runner.submit, _after_decision, img.id, _queue_ids(db, img.id))
    return services.image_out(img, user, full=True)


class SpotIn(BaseModel):
    correct: bool
    reason: str | None = None


@router.post("/images/{image_id}/spot-check")
def spot_check(image_id: int, body: SpotIn, request: Request, background: BackgroundTasks,
               user: User = Depends(require("review")), db: Session = Depends(get_db)):
    img = _get(db, image_id)
    auto_accept.spot_check(db, user, img, body.correct, body.reason, _client_ip(request))
    db.commit()
    db.refresh(img)
    if not body.correct:
        background.add_task(runner.submit, _refresh_one, img.id)
    return services.image_out(img, user, full=True)


def _refresh_one(image_id: int):
    db = SessionLocal()
    try:
        runner.refresh_candidates(db, [image_id])
    except Exception:
        logging.getLogger("atr").exception("refreshing suggestions failed")
    finally:
        db.close()


class AutoAcceptIn(BaseModel):
    enabled: bool | None = None
    min_inliers: int | None = None
    min_ratio: float | None = None
    allow_fair_quality: bool | None = None
    allow_night_ir: bool | None = None
    reason: str | None = None


def _auto_out(db: Session) -> dict:
    cfg = auto_accept.get_config(db)
    n_total = db.execute(select(func.count()).select_from(Image).where(Image.auto_accepted.is_(True))).scalar()
    n_wrong = db.execute(select(func.count()).select_from(Image).where(
        Image.auto_accepted.is_(True), Image.auto_checked.is_(True), Image.status != ImageStatus.confirmed)).scalar()
    n_unchecked = db.execute(select(func.count()).select_from(Image).where(
        Image.auto_accepted.is_(True), Image.auto_checked.is_(False), Image.archived_at.is_(None))).scalar()
    return {**cfg, "floor_inliers": auto_accept.floor_inliers(), "floor_ratio": auto_accept.FLOOR_RATIO,
            "strong_inliers": settings.strong_inliers,
            "counts": {"auto_accepted": n_total, "undone": n_wrong, "waiting_spot_check": n_unchecked}}


@router.get("/settings/auto-accept")
def get_auto_accept(user: User = Depends(require("review")), db: Session = Depends(get_db)):
    return _auto_out(db)


@router.put("/settings/auto-accept")
def put_auto_accept(body: AutoAcceptIn, request: Request, user: User = Depends(require("configure_auto_accept")),
                    db: Session = Depends(get_db)):
    auto_accept.set_config(db, user, body.model_dump(), _client_ip(request))
    db.commit()
    return _auto_out(db)


@router.get("/review/queue")
def queue(kind: str = "first", user: User = Depends(current_user), db: Session = Depends(get_db)):
    statuses = {
        "crop": [ImageStatus.needs_crop],
        "first": [ImageStatus.pending_review],
        "uncertain": [ImageStatus.uncertain],
        "second": [ImageStatus.awaiting_second_review],
        "disputed": [ImageStatus.disputed],
        "processing": [ImageStatus.processing, ImageStatus.failed],
        "spotcheck": [ImageStatus.confirmed],
    }.get(kind)
    if statuses is None:
        raise HTTPException(404)
    stmt = select(Image).where(Image.status.in_(statuses), Image.archived_at.is_(None))
    if kind == "spotcheck":
        stmt = stmt.where(Image.auto_accepted.is_(True), Image.auto_checked.is_(False))
    rows = db.execute(stmt.order_by(Image.uploaded_at, Image.id).limit(500)).scalars()
    out = []
    for i in rows:
        d = services.image_out(i, user)
        if kind == "second":
            first = next((r for r in reversed(i.reviews) if r.stage == 1), None)
            d["first_review"] = services.review_out(first) if first else None
            d["mine"] = bool(first and first.reviewer_id == user.id)
        if kind == "disputed":
            d["reviews"] = [services.review_out(r) for r in i.reviews]
        top = next((c for c in (i.candidates or []) if not c.get("pending_peer")), None)
        d["top_candidate"] = top
        out.append(d)
    return out
