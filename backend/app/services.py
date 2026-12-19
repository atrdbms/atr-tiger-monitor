"""Business rules for verification, tiger profiles and serialisation."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import HTTPException
from geoalchemy2.shape import to_shape
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import audit
from .config import settings
from .models import (
    Counter, Decision, Image, ImageStatus, Review, Tiger, TigerStatus, User, Viewpoint,
)
from .security import can

FINAL = {ImageStatus.confirmed, ImageStatus.new_tiger, ImageStatus.rejected}


# ---------------------------------------------------------------- serialisation
def image_out(img: Image, user: User, full: bool = False) -> dict:
    d = {
        "id": img.id,
        "sha256": img.sha256,
        "original_filename": img.original_filename,
        "width": img.width,
        "height": img.height,
        "file_size": img.file_size,
        "camera_id": img.camera_id,
        "grid_id": img.grid_id,
        "captured_at": img.captured_at.isoformat() if img.captured_at else None,
        "captured_at_source": img.captured_at_source,
        "range_name": img.range_name,
        "beat": img.beat,
        "compartment": img.compartment,
        "area_source": img.area_source,
        "location_name": img.location_name,
        "viewpoint": img.viewpoint.value,
        "session_label": img.session_label,
        "status": img.status.value,
        "quality_grade": img.quality_grade,
        "is_night_ir": img.is_night_ir,
        "tiger_id": img.tiger_id,
        "tiger_code": img.tiger.code if img.tiger else None,
        "tiger_name": img.tiger.name if img.tiger else None,
        "is_reference": img.is_reference,
        "auto_accepted": bool(img.auto_accepted),
        "auto_checked": bool(img.auto_checked),
        "uploaded_at": img.uploaded_at.isoformat() if img.uploaded_at else None,
        "archived": img.archived_at is not None,
        "near_duplicate_of_id": img.near_duplicate_of_id,
    }
    if can(user, "view_gps") and img.location is not None:
        pt = to_shape(img.location)
        d["lat"], d["lon"] = round(pt.y, 6), round(pt.x, 6)
    if full:
        d.update(
            notes=img.notes,
            crop_box=img.crop_box,
            crop_source=img.crop_source,
            info_strip=img.info_strip,
            quality=img.quality,
            quality_override_reason=img.quality_override_reason,
            keypoint_count=img.keypoint_count,
            candidates=img.candidates or [],
            processing_error=img.processing_error,
            archive_reason=img.archive_reason,
            reviews=[review_out(r) for r in img.reviews],
            gps_restricted=not can(user, "view_gps"),
        )
    return d


def review_out(r: Review) -> dict:
    return {
        "id": r.id,
        "stage": r.stage,
        "decision": r.decision.value,
        "tiger_id": r.tiger_id,
        "agrees": r.agrees,
        "reason": r.reason,
        "viewpoint": r.viewpoint,
        "suggested_rank": r.suggested_rank,
        "suggested_score": r.suggested_score,
        "reviewer": r.reviewer.full_name if r.reviewer else None,
        "reviewer_username": r.reviewer.username if r.reviewer else None,
        "at": r.created_at.isoformat() if r.created_at else None,
    }


def tiger_out(t: Tiger) -> dict:
    return {
        "id": t.id,
        "code": t.code,
        "name": t.name,
        "sex": t.sex,
        "age_class": t.age_class,
        "status": t.status.value,
        "merged_into_id": t.merged_into_id,
        "notes": t.notes,
        "created_at": t.created_at.isoformat() if t.created_at else None,
        "archived": t.archived_at is not None,
    }


# ---------------------------------------------------------------- tigers
def next_tiger_code(db: Session) -> tuple[int, str]:
    c = db.execute(select(Counter).where(Counter.name == "tiger").with_for_update()).scalar()
    if c is None:
        start = db.execute(select(func.coalesce(func.max(Tiger.seq), 0))).scalar()
        c = Counter(name="tiger", value=start)
        db.add(c)
        db.flush()
    c.value += 1
    return c.value, f"{settings.tiger_id_prefix}{c.value:0{settings.tiger_id_digits}d}"


def create_tiger(db: Session, user: User, info: dict | None, image: Image) -> Tiger:
    info = info or {}
    seq, code = next_tiger_code(db)
    t = Tiger(
        code=code,
        seq=seq,
        name=(info.get("name") or None),
        sex=info.get("sex") or "unknown",
        age_class=info.get("age_class") or "unknown",
        notes=info.get("notes"),
        status=TigerStatus.provisional,
        created_by_id=user.id,
    )
    db.add(t)
    db.flush()
    audit.log(db, user, "tiger.create", "tiger", t.id, {"code": code, "from_image": image.id, "status": "provisional"})
    return t


def tiger_sides(db: Session, tiger_id: int, exclude_image: int | None = None) -> set[str]:
    q = select(Image.viewpoint).where(
        Image.tiger_id == tiger_id,
        Image.archived_at.is_(None),
        Image.status.in_([ImageStatus.confirmed, ImageStatus.new_tiger, ImageStatus.awaiting_second_review]),
    )
    if exclude_image:
        q = q.where(Image.id != exclude_image)
    return {v.value for v in db.execute(q).scalars()}


def _ensure_reference(db: Session, img: Image) -> None:
    """First verified photo of each flank becomes that tiger's reference photo."""
    if img.tiger_id is None:
        return
    has_ref = db.execute(
        select(func.count()).select_from(Image).where(
            Image.tiger_id == img.tiger_id, Image.viewpoint == img.viewpoint,
            Image.is_reference.is_(True), Image.archived_at.is_(None), Image.id != img.id,
        )
    ).scalar()
    if not has_ref:
        img.is_reference = True


def _candidate_rank(img: Image, tiger_id: int | None) -> tuple[int | None, float | None]:
    for c in img.candidates or []:
        if c.get("tiger_id") == tiger_id and not c.get("pending_peer"):
            return c.get("rank"), c.get("inliers")
    return None, None


def _top_strong(img: Image) -> dict | None:
    for c in img.candidates or []:
        if not c.get("pending_peer") and c.get("band") == "strong":
            return c
    return None


# ---------------------------------------------------------------- verification
def first_review(db: Session, user: User, img: Image, body: dict, ip: str | None) -> Image:
    if img.archived_at:
        raise HTTPException(400, "Image is archived")
    if img.status not in (ImageStatus.pending_review, ImageStatus.uncertain):
        raise HTTPException(409, f"Image is '{img.status.value}', not waiting for a first review")
    decision = Decision(body["decision"])
    reason = (body.get("reason") or "").strip() or None
    species_ok = bool(body.get("species_confirmed_tiger", True))
    vp = body.get("viewpoint")
    if vp:
        vp_new = Viewpoint(vp)
        if vp_new != img.viewpoint:
            audit.log(db, user, "image.viewpoint", "image", img.id, {"from": img.viewpoint.value, "to": vp_new.value}, ip)
            img.viewpoint = vp_new
            img.viewpoint_source = "reviewer"

    if decision in (Decision.uncertain, Decision.rejected) and not reason:
        raise HTTPException(422, "Please give a reason for 'uncertain' or 'rejected'")

    tiger_id = None
    if decision in (Decision.confirmed_match, Decision.new_tiger):
        if not species_ok:
            raise HTTPException(422, "Only photos confirmed as tigers can be identified. Use 'rejected' for other species.")
        if img.viewpoint == Viewpoint.unknown:
            raise HTTPException(422, "Set the body side (left / right / front) before identifying")
        if img.quality_grade == "poor":
            override = (body.get("quality_override_reason") or "").strip()
            if not override:
                raise HTTPException(422, "Quality is poor (blurred, dark or too small). Reject it, or give a written override reason.")
            img.quality_override_reason = override
        if decision == Decision.confirmed_match:
            t = db.get(Tiger, int(body.get("tiger_id") or 0))
            if t is None or t.status in (TigerStatus.merged, TigerStatus.archived) or t.archived_at:
                raise HTTPException(422, "Choose an active tiger profile")
            sides = tiger_sides(db, t.id, exclude_image=img.id)
            if sides and img.viewpoint.value not in sides and not reason:
                raise HTTPException(
                    422,
                    f"{t.code} has no verified {img.viewpoint.value}-side photo yet. Linking a new flank needs a reason "
                    "(e.g. both flanks photographed together at a paired camera station).",
                )
            tiger_id = t.id
        else:
            strong = _top_strong(img)
            if strong and not reason:
                raise HTTPException(
                    422,
                    f"The system suggests {strong['tiger_code']} strongly ({strong['inliers']} matching points). "
                    "Explain why this is a different tiger.",
                )
            t = create_tiger(db, user, body.get("new_tiger"), img)
            tiger_id = t.id

    rank, score = _candidate_rank(img, tiger_id)
    r = Review(
        image_id=img.id, reviewer_id=user.id, stage=1, decision=decision, tiger_id=tiger_id,
        suggested_rank=rank, suggested_score=score, viewpoint=img.viewpoint.value,
        species_confirmed_tiger=species_ok, reason=reason,
    )
    db.add(r)
    db.flush()

    if decision == Decision.rejected:
        img.status = ImageStatus.rejected
        img.tiger_id = None
    elif decision == Decision.uncertain:
        img.status = ImageStatus.uncertain
        img.tiger_id = None
    else:
        img.tiger_id = tiger_id
        new_flank = decision == Decision.confirmed_match and img.viewpoint.value not in tiger_sides(db, tiger_id, exclude_image=img.id)
        needs_second = decision == Decision.new_tiger or settings.second_review_for_matches or new_flank
        if needs_second:
            img.status = ImageStatus.awaiting_second_review
        else:
            img.status = ImageStatus.confirmed
            _ensure_reference(db, img)
    audit.log(db, user, "review.first", "image", img.id,
              {"decision": decision.value, "tiger_id": tiger_id, "reason": reason, "status": img.status.value,
               "ai_rank": rank, "ai_inliers": score}, ip)
    return img


def second_review(db: Session, user: User, img: Image, body: dict, ip: str | None) -> Image:
    if img.status != ImageStatus.awaiting_second_review:
        raise HTTPException(409, "Image is not waiting for a second review")
    first = next((r for r in reversed(img.reviews) if r.stage == 1), None)
    if first is None:
        raise HTTPException(409, "No first review found")
    if first.reviewer_id == user.id:
        raise HTTPException(403, "The admin check must be done by a different person from the first reviewer")
    agree = bool(body.get("agree"))
    reason = (body.get("reason") or "").strip() or None
    if not agree and not reason:
        raise HTTPException(422, "Please record why you disagree")
    alt = body.get("decision")
    alt_tiger = body.get("tiger_id")
    r = Review(
        image_id=img.id, reviewer_id=user.id, stage=2,
        decision=first.decision if agree else Decision(alt or "uncertain"),
        tiger_id=first.tiger_id if agree else (int(alt_tiger) if alt_tiger else None),
        agrees_with_review_id=first.id, agrees=agree, viewpoint=img.viewpoint.value, reason=reason,
    )
    db.add(r)
    db.flush()
    if agree:
        t = db.get(Tiger, first.tiger_id)
        if first.decision == Decision.new_tiger:
            img.status = ImageStatus.new_tiger
            if t.status == TigerStatus.provisional:
                t.status = TigerStatus.active
                audit.log(db, user, "tiger.activate", "tiger", t.id, {"code": t.code, "second_review_of_image": img.id}, ip)
        else:
            img.status = ImageStatus.confirmed
        _ensure_reference(db, img)
    else:
        img.status = ImageStatus.disputed
    audit.log(db, user, "review.second", "image", img.id,
              {"agree": agree, "first_review": first.id, "alt_decision": alt, "alt_tiger": alt_tiger, "reason": reason,
               "status": img.status.value}, ip)
    return img


def resolve_dispute(db: Session, user: User, img: Image, body: dict, ip: str | None) -> Image:
    if img.status != ImageStatus.disputed:
        raise HTTPException(409, "Image is not disputed")
    decision = Decision(body["decision"])
    reason = (body.get("reason") or "").strip()
    if not reason:
        raise HTTPException(422, "A resolution needs a written reason")
    prior_tiger = img.tiger_id
    tiger_id = None
    if decision == Decision.confirmed_match:
        t = db.get(Tiger, int(body.get("tiger_id") or 0))
        if t is None or t.status in (TigerStatus.merged, TigerStatus.archived):
            raise HTTPException(422, "Choose an active tiger profile")
        tiger_id = t.id
    elif decision == Decision.new_tiger:
        first = next((r for r in img.reviews if r.stage == 1 and r.decision == Decision.new_tiger), None)
        if first and first.tiger_id:
            tiger_id = first.tiger_id
        else:
            tiger_id = create_tiger(db, user, body.get("new_tiger"), img).id
    db.add(Review(image_id=img.id, reviewer_id=user.id, stage=3, decision=decision, tiger_id=tiger_id,
                  viewpoint=img.viewpoint.value, reason=reason))
    img.tiger_id = tiger_id
    img.status = {
        Decision.confirmed_match: ImageStatus.confirmed,
        Decision.new_tiger: ImageStatus.new_tiger,
        Decision.uncertain: ImageStatus.uncertain,
        Decision.rejected: ImageStatus.rejected,
    }[decision]
    if tiger_id:
        t = db.get(Tiger, tiger_id)
        if t.status == TigerStatus.provisional:
            t.status = TigerStatus.active
        _ensure_reference(db, img)
    db.flush()
    _retire_orphan_provisional(db, user, prior_tiger, ip)
    audit.log(db, user, "review.resolve", "image", img.id, {"decision": decision.value, "tiger_id": tiger_id, "reason": reason}, ip)
    return img


def _retire_orphan_provisional(db: Session, user: User, tiger_id: int | None, ip) -> None:
    if not tiger_id:
        return
    t = db.get(Tiger, tiger_id)
    if t and t.status == TigerStatus.provisional:
        n = db.execute(select(func.count()).select_from(Image).where(Image.tiger_id == tiger_id, Image.archived_at.is_(None))).scalar()
        if n == 0:
            t.status = TigerStatus.archived
            t.archived_at = datetime.now(timezone.utc)
            t.archived_by_id = user.id
            t.archive_reason = "Provisional profile not confirmed (dispute resolved differently)"
            audit.log(db, user, "tiger.archive", "tiger", t.id, {"code": t.code, "reason": t.archive_reason}, ip)


def merge_tigers(db: Session, user: User, src: Tiger, dst: Tiger, reason: str, ip) -> None:
    if src.id == dst.id:
        raise HTTPException(422, "Cannot merge a tiger into itself")
    if dst.status in (TigerStatus.merged, TigerStatus.archived):
        raise HTTPException(422, "Target profile is not active")
    if not reason.strip():
        raise HTTPException(422, "Merging needs a written reason")
    imgs = list(db.execute(select(Image).where(Image.tiger_id == src.id)).scalars())
    for im in imgs:
        im.tiger_id = dst.id
        im.is_reference = im.is_reference and not tiger_sides(db, dst.id).__contains__(im.viewpoint.value)
    for m in src.marks:
        m.tiger_id = dst.id
    src.status = TigerStatus.merged
    src.merged_into_id = dst.id
    audit.log(db, user, "tiger.merge", "tiger", src.id,
              {"from": src.code, "into": dst.code, "images": [i.id for i in imgs], "reason": reason}, ip)
