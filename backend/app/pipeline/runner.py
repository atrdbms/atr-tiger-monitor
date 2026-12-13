"""Processing pipeline: crop -> quality -> features -> top-5 suggested matches.

Runs on a decoded copy of the original. Nothing here assigns an identity.
"""
from __future__ import annotations

import logging
import traceback
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..config import settings
from ..models import Image, ImageStatus, Tiger, TigerStatus, Viewpoint
from .. import auto_accept, storage
from . import features as F
from .detect import get_detector
from .embedding import get_embedder
from .preprocess import apply_crop, detect_info_strips, is_infrared
from .quality import assess

log = logging.getLogger("atr.pipeline")

# Background work (processing uploads, updating suggestions) runs on its own small set of
# threads, one job after another. Before, every upload batch and every review decision started
# its own CPU-heavy job on the web server's threads, so a big folder upload could make all
# pages wait. Jobs wait here in order instead.
# ATR_PIPELINE_JOBS=0 runs the work straight away instead (used by the tests).
_jobs = (ThreadPoolExecutor(max_workers=settings.pipeline_jobs, thread_name_prefix="atr-job")
         if settings.pipeline_jobs > 0 else None)


def submit(fn, *args) -> None:
    """Queue background work; returns at once."""
    def run():
        try:
            fn(*args)
        except Exception:
            log.exception("background job %s failed", getattr(fn, "__name__", fn))
    if _jobs is None:
        run()
    else:
        _jobs.submit(run)


IDENTIFIED = (ImageStatus.confirmed, ImageStatus.new_tiger, ImageStatus.awaiting_second_review)
UNRESOLVED = (ImageStatus.pending_review, ImageStatus.uncertain, ImageStatus.awaiting_second_review, ImageStatus.disputed)


def compatible_viewpoints(vp: Viewpoint) -> list[Viewpoint]:
    """Left is compared with left, right with right. Unknown is compared with everything
    (and the reviewer is warned). Front views only with front views."""
    if vp == Viewpoint.left:
        return [Viewpoint.left, Viewpoint.unknown]
    if vp == Viewpoint.right:
        return [Viewpoint.right, Viewpoint.unknown]
    if vp == Viewpoint.front:
        return [Viewpoint.front, Viewpoint.unknown]
    return list(Viewpoint)


def load_original(img: Image) -> np.ndarray:
    data = storage.original_abspath(img.original_path).read_bytes()
    return storage.decode(data)


def process_image(db: Session, image_id: int) -> None:
    img = db.get(Image, image_id)
    if img is None:
        return
    try:
        bgr = load_original(img)
        wd = storage.work_dir(img.id)
        storage.save_jpeg(wd / "display.jpg", bgr, max_side=1800)
        storage.save_jpeg(wd / "thumb.jpg", bgr, max_side=360, quality=80)
        img.is_night_ir = is_infrared(bgr)
        if img.info_strip is None:
            img.info_strip = list(detect_info_strips(bgr))

        if img.crop_box is None:
            dets = get_detector().detect(bgr)
            if dets:
                d = dets[0]
                img.crop_box, img.crop_source, img.detector_confidence = d.box, "detector", d.confidence
            else:
                img.status = ImageStatus.needs_crop
                db.commit()
                return

        crop = apply_crop(bgr, img.crop_box, tuple(img.info_strip or (0, 0)))
        storage.save_jpeg(wd / "crop.jpg", crop, max_side=1400, quality=92)
        metrics, grade, problems = assess(crop, bool(img.is_night_ir))
        metrics["problems"] = problems
        img.quality, img.quality_grade = metrics, grade

        feats = F.extract(crop)
        emb = get_embedder()
        if emb is not None:
            feats.embedding = emb(crop)
            img.has_embedding = True
        F.save(img.id, feats)
        img.keypoint_count = int(len(feats.pts))
        img.candidates = find_candidates(db, img, feats)
        img.processing_error = None
        if img.status in (ImageStatus.processing, ImageStatus.needs_crop, ImageStatus.failed):
            img.status = ImageStatus.pending_review
            db.flush()
            db.refresh(img, ["reviews"])
            auto_accept.try_auto_accept(db, img)  # does nothing unless an admin switched it on
        db.commit()
    except Exception as e:  # keep the record, show the error to the user
        db.rollback()
        img = db.get(Image, image_id)
        img.status = ImageStatus.failed
        img.processing_error = f"{type(e).__name__}: {e}"
        log.error("processing failed for image %s\n%s", image_id, traceback.format_exc())
        db.commit()


def _gallery(db: Session, img: Image) -> list[Image]:
    """Identified photos that may be compared with this one."""
    vps = compatible_viewpoints(img.viewpoint)
    q = (
        select(Image)
        .join(Tiger, Image.tiger_id == Tiger.id)
        .where(
            Image.id != img.id,
            Image.archived_at.is_(None),
            Image.tiger_id.is_not(None),
            Image.status.in_(IDENTIFIED),
            Image.viewpoint.in_(vps),
            Tiger.status.in_([TigerStatus.active, TigerStatus.provisional]),
        )
        .order_by(Image.tiger_id, Image.is_reference.desc(), Image.captured_at.desc().nulls_last())
        .execution_options(populate_existing=True)  # never use stale objects from this session
    )
    per_key: dict[tuple, int] = {}
    out = []
    for g in db.execute(q).scalars():
        k = (g.tiger_id, g.viewpoint)
        if per_key.get(k, 0) >= settings.max_refs_per_tiger_side:
            continue
        per_key[k] = per_key.get(k, 0) + 1
        out.append(g)
    return out


def _pending_peers(db: Session, img: Image) -> list[Image]:
    """Unreviewed photos in the queue, so that several photos of one new tiger are grouped
    instead of each becoming a separate 'new tiger'."""
    vps = compatible_viewpoints(img.viewpoint)
    q = select(Image).where(
        Image.id != img.id,
        Image.archived_at.is_(None),
        Image.tiger_id.is_(None),
        Image.status.in_([ImageStatus.pending_review, ImageStatus.uncertain]),
        Image.viewpoint.in_(vps),
    ).limit(400).execution_options(populate_existing=True)
    return list(db.execute(q).scalars())


def find_candidates(db: Session, img: Image, feats: F.Features | None = None, top: int = 5) -> list[dict]:
    feats = feats or F.load(img.id)
    if feats is None:
        return []
    per_tiger: dict[int, dict] = {}
    for g in _gallery(db, img):
        gf = F.load(g.id)
        if gf is None or g.tiger_id is None:
            continue
        r = F.match(feats, gf)
        cos = None
        if feats.embedding is not None and gf.embedding is not None:
            cos = float(np.dot(feats.embedding, gf.embedding))
        cur = per_tiger.get(g.tiger_id)
        entry = {
            "tiger_id": g.tiger_id,
            "ref_image_id": g.id,
            "ref_viewpoint": g.viewpoint.value,
            "ref_night_ir": bool(g.is_night_ir),
            "inliers": r.inliers,
            "embedding_similarity": None if cos is None else round(cos, 3),
            "refs_compared": 1,
        }
        if cur is None:
            per_tiger[g.tiger_id] = entry
        else:
            cur["refs_compared"] += 1
            if (r.inliers, cos or 0) > (cur["inliers"], cur["embedding_similarity"] or 0):
                entry["refs_compared"] = cur["refs_compared"]
                per_tiger[g.tiger_id] = entry
            if cos is not None and (cur["embedding_similarity"] or -1) < cos:
                per_tiger[g.tiger_id]["embedding_similarity"] = round(cos, 3)

    def rank_key(e):
        # stripe evidence first; embedding breaks ties and lifts candidates with few keypoints
        return (e["inliers"] + 40 * max(0.0, (e["embedding_similarity"] or 0) - 0.5), e["inliers"])

    ranked = sorted(per_tiger.values(), key=rank_key, reverse=True)[:top]
    tigers = {t.id: t for t in db.execute(select(Tiger).where(Tiger.id.in_([e["tiger_id"] for e in ranked]))).scalars()}
    for i, e in enumerate(ranked, 1):
        t = tigers[e["tiger_id"]]
        e.update(rank=i, tiger_code=t.code, tiger_name=t.name, tiger_status=t.status.value, band=F.band(e["inliers"]))

    # Similar unreviewed photos (shown separately; not identities)
    peers = []
    for p in _pending_peers(db, img):
        pf = F.load(p.id)
        if pf is None:
            continue
        r = F.match(feats, pf)
        if r.inliers >= settings.moderate_inliers:
            peers.append({"image_id": p.id, "inliers": r.inliers, "band": F.band(r.inliers), "pending_peer": True})
    peers.sort(key=lambda d: -d["inliers"])
    return ranked + peers[:3]


def add_reference_to_queue(db: Session, ref_id: int, pending_ids: list[int], top: int = 5) -> None:
    """After a photo is identified, compare it with each unresolved photo and merge it into
    their suggestion lists. Much cheaper than recomputing every list from scratch."""
    db.expire_all()
    ref = db.get(Image, ref_id)
    rf = F.load(ref_id) if ref else None
    tiger = db.get(Tiger, ref.tiger_id) if ref and ref.tiger_id else None
    for iid in pending_ids:
        img = db.get(Image, iid)
        if img is None or img.status not in UNRESOLVED or img.tiger_id is not None:
            continue
        cands = [c for c in (img.candidates or []) if not (c.get("pending_peer") and c.get("image_id") == ref_id)]
        if rf is not None and tiger is not None and ref.viewpoint in compatible_viewpoints(img.viewpoint):
            f = F.load(iid)
            if f is not None:
                r = F.match(f, rf)
                known = [c for c in cands if not c.get("pending_peer")]
                peers = [c for c in cands if c.get("pending_peer")]
                cur = next((c for c in known if c["tiger_id"] == tiger.id), None)
                if cur is None or r.inliers > cur["inliers"]:
                    known = [c for c in known if c["tiger_id"] != tiger.id]
                    known.append({"tiger_id": tiger.id, "ref_image_id": ref.id, "ref_viewpoint": ref.viewpoint.value,
                                  "ref_night_ir": bool(ref.is_night_ir), "inliers": r.inliers, "embedding_similarity": None,
                                  "refs_compared": (cur or {}).get("refs_compared", 0) + 1})
                known.sort(key=lambda c: -c["inliers"])
                known = known[:top]
                tigers = {t.id: t for t in db.execute(select(Tiger).where(Tiger.id.in_([c["tiger_id"] for c in known]))).scalars()}
                for i, c in enumerate(known, 1):
                    t = tigers.get(c["tiger_id"])
                    c.update(rank=i, tiger_code=t.code if t else "?", tiger_name=t.name if t else None,
                             tiger_status=t.status.value if t else "?", band=F.band(c["inliers"]))
                cands = known + peers
        img.candidates = cands
    db.commit()


def refresh_candidates(db: Session, image_ids: list[int]) -> None:
    for iid in image_ids:
        db.expire_all()
        img = db.get(Image, iid)
        if img is None or img.status not in UNRESOLVED:
            continue
        img.candidates = find_candidates(db, img)
    db.commit()
