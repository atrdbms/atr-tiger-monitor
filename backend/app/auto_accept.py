"""Optional auto-accept of very strong matches to an already-verified tiger.

OFF by default. Only an admin can switch it on, and it should only be switched on after
scripts/evaluate.py, run on ATR's own verified camera-trap photos, shows that matches at the
chosen threshold are always correct.

What it can do: confirm that a new photo shows a tiger that is ALREADY verified (status
'active'), on the SAME body side as that tiger's verified photos, when the stripe match is far
above the normal 'strong' band and far ahead of every other tiger.
What it never does: create a tiger, link a new flank, touch provisional tigers, poor or fair
photos, unknown/front sides, near-duplicates, or photos a person has already looked at.

Every auto-accepted photo is recorded as a first review by the reserved account
'system-auto-accept', marked 'auto-accepted', audit-logged, and listed for a biologist to
spot-check ("looks right") or undo (back to the review queue, with the reason recorded).
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import audit
from .config import settings
from .models import AppSetting, Decision, Image, ImageStatus, Review, Role, Tiger, TigerStatus, User, Viewpoint

KEY = "auto_accept"
SYSTEM_USERNAME = "system-auto-accept"
DEFAULTS = {"enabled": False, "min_inliers": 100, "min_ratio": 3.0, "allow_fair_quality": False, "allow_night_ir": True}
# Hard limits the admin cannot go below.
FLOOR_RATIO = 2.0


def floor_inliers() -> int:
    return max(60, settings.strong_inliers + 20)


def get_config(db: Session) -> dict:
    row = db.get(AppSetting, KEY)
    cfg = dict(DEFAULTS)
    if row and isinstance(row.value, dict):
        cfg.update({k: row.value[k] for k in DEFAULTS if k in row.value})
    return cfg


def set_config(db: Session, user: User, body: dict, ip: str | None) -> dict:
    old = get_config(db)
    new = dict(old)
    for k in DEFAULTS:
        if k in body and body[k] is not None:
            new[k] = body[k]
    new["enabled"] = bool(new["enabled"])
    new["allow_fair_quality"] = bool(new["allow_fair_quality"])
    new["allow_night_ir"] = bool(new["allow_night_ir"])
    new["min_inliers"] = int(new["min_inliers"])
    new["min_ratio"] = round(float(new["min_ratio"]), 2)
    if new["min_inliers"] < floor_inliers():
        raise ValueError(f"The matching-points threshold cannot be lower than {floor_inliers()}")
    if new["min_ratio"] < FLOOR_RATIO:
        raise ValueError(f"The lead over the next tiger cannot be lower than {FLOOR_RATIO}x")
    if new["enabled"] and not old["enabled"]:
        reason = (body.get("reason") or "").strip()
        if len(reason) < 10:
            raise ValueError("Switching auto-accept on needs a written reason, e.g. which evaluation showed it is safe")
        new_reason = reason
    else:
        new_reason = (body.get("reason") or "").strip() or None
    row = db.get(AppSetting, KEY)
    if row is None:
        row = AppSetting(key=KEY, value=new, updated_by_id=user.id)
        db.add(row)
    else:
        row.value, row.updated_by_id = new, user.id
    changes = {k: {"from": old[k], "to": new[k]} for k in DEFAULTS if old[k] != new[k]}
    audit.log(db, user, "settings.auto_accept", "settings", KEY, {"changes": changes, "reason": new_reason}, ip)
    return new


def system_user(db: Session) -> User:
    u = db.execute(select(User).where(User.username == SYSTEM_USERNAME)).scalar()
    if u is None:
        # Cannot sign in: inactive, and '!' is not a valid bcrypt hash.
        u = User(username=SYSTEM_USERNAME, full_name="Auto-accept (system)", designation="Automatic rule, not a person",
                 role=Role.viewer, password_hash="!", is_active=False)
        db.add(u)
        db.flush()
    return u


def evaluate(db: Session, img: Image, cfg: dict | None = None) -> tuple[bool, str]:
    """Return (eligible, explanation). Pure check, changes nothing."""
    cfg = cfg or get_config(db)
    if not cfg["enabled"]:
        return False, "auto-accept is switched off"
    if img.status != ImageStatus.pending_review or img.tiger_id is not None or img.reviews:
        return False, "photo is not a fresh, unreviewed upload"
    if img.archived_at is not None:
        return False, "photo is archived"
    if img.viewpoint not in (Viewpoint.left, Viewpoint.right):
        return False, "body side is not set to left or right"
    ok_grades = {"good", "fair"} if cfg["allow_fair_quality"] else {"good"}
    if img.quality_grade not in ok_grades:
        return False, f"quality is '{img.quality_grade}'"
    if img.is_night_ir and not cfg["allow_night_ir"]:
        return False, "night / infrared photos are excluded"
    if img.near_duplicate_of_id:
        return False, "photo is a near-duplicate of another photo"
    known = [c for c in (img.candidates or []) if not c.get("pending_peer")]
    if not known:
        return False, "no suggestion"
    top = known[0]
    second = max([c["inliers"] for c in known[1:]] + [0])
    if top["inliers"] < cfg["min_inliers"]:
        return False, f"top match has {top['inliers']} points, below {cfg['min_inliers']}"
    if second and top["inliers"] < cfg["min_ratio"] * second:
        return False, f"next tiger is too close ({top['inliers']} vs {second} points)"
    t = db.get(Tiger, top["tiger_id"])
    if t is None or t.status != TigerStatus.active or t.archived_at is not None:
        return False, "suggested tiger is not a verified (active) profile"
    ref = db.get(Image, top["ref_image_id"])
    if ref is None or ref.tiger_id != t.id or ref.status not in (ImageStatus.confirmed, ImageStatus.new_tiger) \
            or ref.archived_at is not None or (ref.auto_accepted and not ref.auto_checked):
        return False, "matching reference photo is not verified by a person"
    if ref.viewpoint != img.viewpoint:
        return False, "reference photo shows a different body side"
    return True, f"{top['inliers']} matching points with {t.code} (next tiger {second})"


def try_auto_accept(db: Session, img: Image) -> bool:
    """Called by the pipeline after suggestions are computed. Caller commits."""
    ok, why = evaluate(db, img)
    if not ok:
        return False
    top = next(c for c in img.candidates if not c.get("pending_peer"))
    cfg = get_config(db)
    sysu = system_user(db)
    reason = (f"Automatic: {why}. Rule: at least {cfg['min_inliers']} points and {cfg['min_ratio']}x ahead of "
              "any other tiger. Needs a biologist spot-check.")
    db.add(Review(image_id=img.id, reviewer_id=sysu.id, stage=1, decision=Decision.confirmed_match, tiger_id=top["tiger_id"],
                  suggested_rank=1, suggested_score=top["inliers"], viewpoint=img.viewpoint.value,
                  species_confirmed_tiger=True, reason=reason))
    img.tiger_id = top["tiger_id"]
    img.status = ImageStatus.confirmed
    img.auto_accepted = True
    img.auto_checked = False
    audit.log(db, sysu, "review.auto_accept", "image", img.id,
              {"tiger_id": top["tiger_id"], "tiger_code": top.get("tiger_code"), "inliers": top["inliers"],
               "ref_image_id": top["ref_image_id"], "rule": cfg})
    return True


def spot_check(db: Session, user: User, img: Image, ok: bool, reason: str | None, ip: str | None) -> Image:
    from fastapi import HTTPException

    if not img.auto_accepted:
        raise HTTPException(409, "This photo was not auto-accepted")
    if img.auto_checked:
        raise HTTPException(409, "This photo has already been spot-checked")
    if img.status != ImageStatus.confirmed:
        raise HTTPException(409, f"Photo is '{img.status.value}'")
    reason = (reason or "").strip() or None
    first = next((r for r in reversed(img.reviews) if r.stage == 1), None)
    if ok:
        db.add(Review(image_id=img.id, reviewer_id=user.id, stage=2, decision=Decision.confirmed_match, tiger_id=img.tiger_id,
                      agrees_with_review_id=first.id if first else None, agrees=True, viewpoint=img.viewpoint.value,
                      reason=reason or "Spot-check of auto-accepted match: correct"))
        img.auto_checked = True
        audit.log(db, user, "review.spot_check", "image", img.id, {"result": "correct", "tiger_id": img.tiger_id, "reason": reason}, ip)
        if not img.is_reference:
            from .services import _ensure_reference
            _ensure_reference(db, img)
        return img
    if not reason:
        raise HTTPException(422, "Say what is wrong with the automatic match")
    old_tiger = img.tiger_id
    db.add(Review(image_id=img.id, reviewer_id=user.id, stage=2, decision=Decision.uncertain, tiger_id=None,
                  agrees_with_review_id=first.id if first else None, agrees=False, viewpoint=img.viewpoint.value,
                  reason=reason))
    img.tiger_id = None
    img.is_reference = False
    img.auto_checked = True
    img.status = ImageStatus.pending_review
    audit.log(db, user, "review.spot_check", "image", img.id, {"result": "wrong - undone", "was_tiger_id": old_tiger, "reason": reason}, ip)
    return img
