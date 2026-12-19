from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from geoalchemy2.shape import to_shape
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import audit, services, storage
from ..db import get_db
from ..models import AuditLog, Image, ImageStatus, Mark, Review, Tiger, TigerStatus, User
from ..security import can, current_user, require
from .auth import _client_ip

router = APIRouter(prefix="/api", tags=["tigers"])

VERIFIED = [ImageStatus.confirmed, ImageStatus.new_tiger]


@router.get("/tigers")
def list_tigers(include_inactive: bool = False, user: User = Depends(current_user), db: Session = Depends(get_db)):
    stmt = select(Tiger).order_by(Tiger.seq)
    if not include_inactive:
        stmt = stmt.where(Tiger.status.in_([TigerStatus.active, TigerStatus.provisional]))
    tigers = list(db.execute(stmt).scalars())
    stats = {
        tid: (n, first, last, l, r)
        for tid, n, first, last, l, r in db.execute(
            select(
                Image.tiger_id, func.count(), func.min(Image.captured_at), func.max(Image.captured_at),
                func.count().filter(Image.viewpoint == "left"), func.count().filter(Image.viewpoint == "right"),
            ).where(Image.status.in_(VERIFIED), Image.archived_at.is_(None)).group_by(Image.tiger_id)
        ).all()
    }
    refs = {}
    for i in db.execute(select(Image).where(Image.is_reference.is_(True), Image.archived_at.is_(None))).scalars():
        refs.setdefault(i.tiger_id, {})[i.viewpoint.value] = i.id
    out = []
    for t in tigers:
        n, first, last, l, r = stats.get(t.id, (0, None, None, 0, 0))
        d = services.tiger_out(t)
        d.update(detections=n, first_seen=first.isoformat() if first else None, last_seen=last.isoformat() if last else None,
                 left_count=l, right_count=r, reference_images=refs.get(t.id, {}))
        out.append(d)
    return out


@router.get("/tigers/{tiger_id}")
def tiger_profile(tiger_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    t = db.get(Tiger, tiger_id)
    if not t:
        raise HTTPException(404, "No such tiger")
    imgs = list(db.execute(select(Image).where(Image.tiger_id == t.id, Image.archived_at.is_(None))
                           .order_by(Image.captured_at.asc().nulls_last())).scalars())
    verified = [i for i in imgs if i.status in VERIFIED]
    ranges: dict[tuple, dict] = {}
    for i in verified:
        k = (i.range_name or "—", i.beat or "—", i.compartment or "—")
        e = ranges.setdefault(k, {"range": k[0], "beat": k[1], "compartment": k[2], "detections": 0, "first": None, "last": None, "cameras": set()})
        e["detections"] += 1
        e["cameras"].add(i.camera_id)
        if i.captured_at:
            e["first"] = min(filter(None, [e["first"], i.captured_at]))
            e["last"] = max(filter(None, [e["last"], i.captured_at]))
    reviews = list(db.execute(select(Review).where(Review.tiger_id == t.id).order_by(Review.id)).scalars())
    tiger_audit = list(db.execute(select(AuditLog).where(AuditLog.entity == "tiger", AuditLog.entity_id == str(t.id))
                                  .order_by(AuditLog.id)).scalars())
    d = services.tiger_out(t)
    d.update(
        first_seen=verified[0].captured_at.isoformat() if verified and verified[0].captured_at else None,
        last_seen=verified[-1].captured_at.isoformat() if verified and verified[-1].captured_at else None,
        detections=len(verified),
        images=[services.image_out(i, user) for i in imgs],
        reference_images={i.viewpoint.value: i.id for i in imgs if i.is_reference},
        range_beat_history=[{**v, "first": v["first"].isoformat() if v["first"] else None,
                             "last": v["last"].isoformat() if v["last"] else None, "cameras": sorted(v["cameras"])}
                            for v in sorted(ranges.values(), key=lambda v: v["first"] or datetime.min.replace(tzinfo=timezone.utc))],
        marks=[{"id": m.id, "kind": m.kind, "description": m.description, "image_id": m.image_id,
                "observed_on": m.observed_on.isoformat() if m.observed_on else None} for m in t.marks if not m.archived_at],
        approval_history=[{**services.review_out(r), "image_id": r.image_id} for r in reviews],
        profile_history=[{"at": a.at.isoformat(), "user": a.username, "action": a.action, "detail": a.detail} for a in tiger_audit],
        merged_from=[{"id": x.id, "code": x.code} for x in db.execute(select(Tiger).where(Tiger.merged_into_id == t.id)).scalars()],
    )
    return d


class TigerPatch(BaseModel):
    name: str | None = None
    sex: str | None = None
    age_class: str | None = None
    notes: str | None = None


SEXES = {"male", "female", "unknown"}
AGES = {"cub", "subadult", "adult", "unknown"}


@router.patch("/tigers/{tiger_id}")
def edit_tiger(tiger_id: int, body: TigerPatch, request: Request, user: User = Depends(require("edit_tiger")),
               db: Session = Depends(get_db)):
    t = db.get(Tiger, tiger_id)
    if not t:
        raise HTTPException(404)
    if body.sex and body.sex not in SEXES:
        raise HTTPException(422, f"sex must be one of {sorted(SEXES)}")
    if body.age_class and body.age_class not in AGES:
        raise HTTPException(422, f"age_class must be one of {sorted(AGES)}")
    changes = {}
    for f in ("name", "sex", "age_class", "notes"):
        v = getattr(body, f)
        if v is not None and v != getattr(t, f):
            changes[f] = {"from": getattr(t, f), "to": v}
            setattr(t, f, v)
    audit.log(db, user, "tiger.edit", "tiger", t.id, changes, _client_ip(request))
    db.commit()
    return services.tiger_out(t)


class MarkIn(BaseModel):
    kind: str
    description: str
    observed_on: str | None = None
    image_id: int | None = None


@router.post("/tigers/{tiger_id}/marks")
def add_mark(tiger_id: int, body: MarkIn, request: Request, user: User = Depends(require("edit_tiger")),
             db: Session = Depends(get_db)):
    t = db.get(Tiger, tiger_id)
    if not t:
        raise HTTPException(404)
    obs = datetime.fromisoformat(body.observed_on).replace(tzinfo=timezone.utc) if body.observed_on else None
    m = Mark(tiger_id=t.id, kind=body.kind, description=body.description, observed_on=obs, image_id=body.image_id,
             created_by_id=user.id)
    db.add(m)
    db.flush()
    audit.log(db, user, "tiger.mark_add", "tiger", t.id, {"mark_id": m.id, "kind": m.kind, "description": m.description},
              _client_ip(request))
    db.commit()
    return {"ok": True, "id": m.id}


@router.post("/tigers/{tiger_id}/reference/{image_id}")
def set_reference(tiger_id: int, image_id: int, request: Request, user: User = Depends(require("edit_tiger")),
                  db: Session = Depends(get_db)):
    img = db.get(Image, image_id)
    if not img or img.tiger_id != tiger_id or img.status not in VERIFIED:
        raise HTTPException(422, "Only a verified photo of this tiger can be a reference")
    for other in db.execute(select(Image).where(Image.tiger_id == tiger_id, Image.viewpoint == img.viewpoint,
                                                Image.is_reference.is_(True))).scalars():
        other.is_reference = False
    img.is_reference = True
    audit.log(db, user, "tiger.reference", "tiger", tiger_id, {"image_id": image_id, "side": img.viewpoint.value},
              _client_ip(request))
    db.commit()
    return {"ok": True}


class MergeIn(BaseModel):
    into_tiger_id: int
    reason: str


@router.post("/tigers/{tiger_id}/merge")
def merge(tiger_id: int, body: MergeIn, request: Request, user: User = Depends(require("merge_tiger")),
          db: Session = Depends(get_db)):
    src, dst = db.get(Tiger, tiger_id), db.get(Tiger, body.into_tiger_id)
    if not src or not dst:
        raise HTTPException(404)
    services.merge_tigers(db, user, src, dst, body.reason, _client_ip(request))
    db.commit()
    return {"ok": True}


class ArchiveIn(BaseModel):
    reason: str


@router.post("/tigers/{tiger_id}/archive")
def archive_tiger(tiger_id: int, body: ArchiveIn, request: Request, user: User = Depends(require("archive")),
                  db: Session = Depends(get_db)):
    t = db.get(Tiger, tiger_id)
    if not t or not body.reason.strip():
        raise HTTPException(422, "Archiving needs a reason")
    t.status, t.archived_at, t.archived_by_id, t.archive_reason = TigerStatus.archived, datetime.now(timezone.utc), user.id, body.reason
    audit.log(db, user, "tiger.archive", "tiger", t.id, {"reason": body.reason}, _client_ip(request))
    db.commit()
    return {"ok": True}


# ---------------------------------------------------------------- audit, stats, export
@router.get("/audit")
def audit_list(entity: str | None = None, entity_id: str | None = None, action: str | None = None, limit: int = 200,
               user: User = Depends(require("view_audit")), db: Session = Depends(get_db)):
    stmt = select(AuditLog).order_by(AuditLog.id.desc()).limit(min(limit, 2000))
    if entity:
        stmt = stmt.where(AuditLog.entity == entity)
    if entity_id:
        stmt = stmt.where(AuditLog.entity_id == entity_id)
    if action:
        stmt = stmt.where(AuditLog.action.like(action + "%"))
    return [{"id": a.id, "at": a.at.isoformat(), "user": a.username, "action": a.action, "entity": a.entity,
             "entity_id": a.entity_id, "detail": a.detail, "ip": a.ip} for a in db.execute(stmt).scalars()]


@router.get("/audit/verify")
def audit_verify(user: User = Depends(require("view_audit")), db: Session = Depends(get_db)):
    return audit.verify_chain(db)


@router.post("/admin/verify-originals")
def verify_originals(request: Request, user: User = Depends(require("view_audit")), db: Session = Depends(get_db)):
    bad = []
    n = 0
    for img in db.execute(select(Image)).scalars():
        n += 1
        if not storage.verify_original(img.original_path, img.sha256):
            bad.append({"image_id": img.id, "path": img.original_path})
    audit.log(db, user, "admin.verify_originals", "system", None, {"checked": n, "failed": len(bad)}, _client_ip(request))
    db.commit()
    return {"checked": n, "failed": bad}


@router.get("/stats")
def stats(user: User = Depends(current_user), db: Session = Depends(get_db)):
    by_status = dict(db.execute(select(Image.status, func.count()).where(Image.archived_at.is_(None)).group_by(Image.status)).all())
    tigers = dict(db.execute(select(Tiger.status, func.count()).group_by(Tiger.status)).all())
    # How often the reviewer's final choice was the AI's first suggestion (for monitoring, not proof)
    sysu = db.execute(select(User.id).where(User.username == "system-auto-accept")).scalar()
    accq = select(Review.suggested_rank, func.count()).where(Review.stage == 1, Review.decision == "confirmed_match")
    if sysu:  # automatic decisions would make the matcher look better than it is
        accq = accq.where(Review.reviewer_id != sysu)
    acc = db.execute(accq.group_by(Review.suggested_rank)).all()
    spot = db.execute(select(func.count()).select_from(Image).where(
        Image.auto_accepted.is_(True), Image.auto_checked.is_(False), Image.archived_at.is_(None))).scalar()
    return {
        "images": {k.value: v for k, v in by_status.items()},
        "tigers": {k.value: v for k, v in tigers.items()},
        "ai_rank_of_confirmed_matches": {str(k): v for k, v in acc},
        "auto_accepted_unchecked": spot,
    }


def _rows(db: Session, user: User):
    stmt = (select(Image).where(Image.status.in_(VERIFIED), Image.archived_at.is_(None)).order_by(Image.captured_at))
    for i in db.execute(stmt).scalars():
        r = {"image_id": i.id, "tiger_name": (i.tiger.name or "") if i.tiger else "",
             "tiger_code": i.tiger.code if i.tiger else "", "side": i.viewpoint.value,
             "captured_at": i.captured_at.isoformat() if i.captured_at else "", "camera_id": i.camera_id,
             "grid_id": i.grid_id or "", "range": i.range_name or "", "beat": i.beat or "",
             "compartment": i.compartment or "",
             "night_ir": i.is_night_ir, "quality": i.quality_grade,
             "verified_by": ("auto, spot-checked" if i.auto_checked else "auto, NOT yet checked") if i.auto_accepted else "people",
             "sha256": i.sha256}
        if can(user, "view_gps") and i.location is not None:
            pt = to_shape(i.location)
            r["lat"], r["lon"] = round(pt.y, 6), round(pt.x, 6)
        yield r


@router.get("/export/detections.csv")
def export_csv(request: Request, user: User = Depends(require("export")), db: Session = Depends(get_db)):
    rows = list(_rows(db, user))
    buf = io.StringIO()
    cols = ["image_id", "tiger_name", "tiger_code", "side", "captured_at", "camera_id", "grid_id", "range", "beat", "compartment", "night_ir", "quality",
            "verified_by", "sha256"] + (["lat", "lon"] if can(user, "view_gps") else [])
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
    audit.log(db, user, "export.csv", "system", None, {"rows": len(rows), "with_gps": can(user, "view_gps")}, _client_ip(request))
    db.commit()
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": "attachment; filename=atr_detections.csv"})


@router.get("/export/detections.geojson")
def export_geojson(request: Request, user: User = Depends(require("view_gps")), db: Session = Depends(get_db)):
    feats = [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [r["lon"], r["lat"]]},
              "properties": {k: v for k, v in r.items() if k not in ("lat", "lon")}}
             for r in _rows(db, user) if "lat" in r]
    audit.log(db, user, "export.geojson", "system", None, {"features": len(feats)}, _client_ip(request))
    db.commit()
    return Response(json.dumps({"type": "FeatureCollection", "features": feats}), media_type="application/geo+json",
                    headers={"Content-Disposition": "attachment; filename=atr_detections_RESTRICTED.geojson"})
