"""Baseline stripe matcher: RootSIFT keypoints + ratio test + geometric verification.

Why this baseline: it needs no training data, works on day and infrared photos after
grayscale + CLAHE normalisation, and its evidence is visible (the reviewer sees which
stripe points matched). It is the same family of method as ExtractCompare / HotSpotter used
for tigers and other striped/spotted animals. Its score is the number of geometrically
consistent point matches ("inliers"). It is a suggestion, not proof.

A trained re-ID model (pipeline/embedding.py) can be added on top once ATR has enough
verified, labelled photos.
"""
from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from ..config import settings
from .preprocess import normalise_gray

MAX_KP = 1500
# Keypoints are taken only inside an ellipse inscribed in the crop box. The box corners are
# background (trees, grass at the same camera station), which otherwise produces strong false
# matches between different tigers photographed at one station.
BODY_ELLIPSE = 0.92
RATIO = 0.8


@dataclass
class Features:
    pts: np.ndarray  # (n, 2) float32, in normalised-crop pixels
    desc: np.ndarray  # (n, 128) float32 RootSIFT
    size: tuple[int, int]  # (w, h) of normalised crop
    embedding: np.ndarray | None = None


_sift = None


def _get_sift():
    global _sift
    if _sift is None:
        _sift = cv2.SIFT_create(nfeatures=MAX_KP, contrastThreshold=0.02, edgeThreshold=12)
    return _sift


def extract(crop_bgr: np.ndarray) -> Features:
    gray, _ = normalise_gray(crop_bgr)
    h, w = gray.shape
    mask = np.zeros((h, w), np.uint8)
    cv2.ellipse(mask, (w // 2, h // 2), (int(w / 2 * BODY_ELLIPSE), int(h / 2 * BODY_ELLIPSE)), 0, 0, 360, 255, -1)
    kps, desc = _get_sift().detectAndCompute(gray, mask)
    if desc is None or len(kps) == 0:
        return Features(np.zeros((0, 2), np.float32), np.zeros((0, 128), np.float32), (gray.shape[1], gray.shape[0]))
    desc = desc.astype(np.float32)
    desc /= desc.sum(axis=1, keepdims=True) + 1e-7  # RootSIFT
    desc = np.sqrt(desc)
    pts = np.array([k.pt for k in kps], np.float32)
    return Features(pts, desc, (gray.shape[1], gray.shape[0]))


def path_for(image_id: int) -> Path:
    return settings.features_dir / f"{image_id}.npz"


def save(image_id: int, f: Features) -> None:
    p = path_for(image_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    arrays = {"pts": f.pts, "desc": f.desc.astype(np.float16), "size": np.array(f.size)}
    if f.embedding is not None:
        arrays["emb"] = f.embedding.astype(np.float32)
    tmp = p.with_suffix(".tmp.npz")
    np.savez_compressed(tmp, **arrays)
    tmp.replace(p)
    _cache_drop(image_id)


# In-memory cache of loaded feature files, limited by SIZE (not by count).
# Each photo's features take about 0.8 MB in memory. The old cache kept up to 4096 of them
# per server worker (about 3 GB each, 6 GB for two workers), so memory grew all day as more
# photos were compared, until the machine began swapping and everything became slow.
# Entries are keyed by the file's modification time, so a photo that was reprocessed in the
# other worker is re-read instead of using old features.
_cache: OrderedDict[int, tuple[int, int, Features]] = OrderedDict()
_cache_bytes = 0
_cache_lock = threading.Lock()


def _nbytes(f: Features) -> int:
    return int(f.pts.nbytes + f.desc.nbytes + (f.embedding.nbytes if f.embedding is not None else 0)) + 256


def _cache_drop(image_id: int) -> None:
    global _cache_bytes
    with _cache_lock:
        hit = _cache.pop(image_id, None)
        if hit is not None:
            _cache_bytes -= hit[1]


def cache_clear() -> None:
    global _cache_bytes
    with _cache_lock:
        _cache.clear()
        _cache_bytes = 0


def cache_info() -> dict:
    with _cache_lock:
        return {"entries": len(_cache), "mb": round(_cache_bytes / 2**20, 1),
                "limit_mb": settings.feature_cache_mb}


def load(image_id: int) -> Features | None:
    global _cache_bytes
    p = path_for(image_id)
    try:
        mtime = p.stat().st_mtime_ns
    except (FileNotFoundError, NotADirectoryError):
        _cache_drop(image_id)
        return None
    with _cache_lock:
        hit = _cache.get(image_id)
        if hit is not None and hit[0] == mtime:
            _cache.move_to_end(image_id)
            return hit[2]
    with np.load(p) as z:
        f = Features(z["pts"].copy(), z["desc"].astype(np.float32), tuple(int(v) for v in z["size"]),
                     z["emb"].copy() if "emb" in z else None)
    limit = settings.feature_cache_mb * 2**20
    size = _nbytes(f)
    if size > limit:
        return f
    with _cache_lock:
        old = _cache.pop(image_id, None)
        if old is not None:
            _cache_bytes -= old[1]
        _cache[image_id] = (mtime, size, f)
        _cache_bytes += size
        while _cache_bytes > limit and _cache:
            _, (_, s, _) = _cache.popitem(last=False)
            _cache_bytes -= s
    return f


load.cache_clear = cache_clear  # old name, kept for scripts that call it


@dataclass
class MatchResult:
    inliers: int
    good: int
    pairs: list  # [[ax, ay, bx, by], ...] inlier pairs in normalised coordinates


def _ratio_matches(a: np.ndarray, b: np.ndarray) -> list[tuple[int, int]]:
    if len(a) < 2 or len(b) < 2:
        return []
    index = dict(algorithm=1, trees=4)  # FLANN KD-tree
    flann = cv2.FlannBasedMatcher(index, dict(checks=48))
    out = []
    for m in flann.knnMatch(a, b, k=2):
        if len(m) == 2 and m[0].distance < RATIO * m[1].distance:
            out.append((m[0].queryIdx, m[0].trainIdx))
    return out


def match(a: Features, b: Features, want_pairs: bool = False) -> MatchResult:
    ab = _ratio_matches(a.desc, b.desc)
    if len(ab) < 6:
        return MatchResult(0, len(ab), [])
    # cross-check: keep only mutual matches (cuts repeated-texture noise such as grass)
    ba = {q: t for q, t in _ratio_matches(b.desc, a.desc)}
    mutual = [(i, j) for i, j in ab if ba.get(j) == i]
    if len(mutual) < 6:
        return MatchResult(0, len(mutual), [])
    pa = np.float32([a.pts[i] for i, _ in mutual])
    pb = np.float32([b.pts[j] for _, j in mutual])
    # A tiger flank is not flat and photos differ in pose, so allow a generous threshold.
    thr = 0.012 * max(max(a.size), max(b.size))
    method = getattr(cv2, "USAC_MAGSAC", cv2.RANSAC)
    H, mask = cv2.findHomography(pa, pb, method, max(6.0, thr), maxIters=4000, confidence=0.999)
    if H is None or mask is None:
        return MatchResult(0, len(mutual), [])
    mask = mask.ravel().astype(bool)
    # reject degenerate solutions (mirror images, collapse to a line)
    det = np.linalg.det(H[:2, :2])
    if det <= 0.05 or det > 20:
        return MatchResult(0, len(mutual), [])
    n = int(mask.sum())
    pairs = []
    if want_pairs:
        pairs = [[float(pa[k][0]), float(pa[k][1]), float(pb[k][0]), float(pb[k][1])] for k in np.where(mask)[0]]
    return MatchResult(n, len(mutual), pairs)


def band(inliers: int) -> str:
    if inliers >= settings.strong_inliers:
        return "strong"
    if inliers >= settings.moderate_inliers:
        return "moderate"
    return "weak"


def draw_matches(a_bgr: np.ndarray, b_bgr: np.ndarray, pairs: list, height: int = 520) -> np.ndarray:
    """Side-by-side picture (both scaled to the same height) with lines between matched stripe points.
    `pairs` are in the normalise_gray() coordinates of each crop."""
    ga, _ = normalise_gray(a_bgr)
    gb, _ = normalise_gray(b_bgr)
    fa, fb = height / ga.shape[0], height / gb.shape[0]
    ca = cv2.resize(a_bgr, (max(8, int(ga.shape[1] * fa)), height))
    cb = cv2.resize(b_bgr, (max(8, int(gb.shape[1] * fb)), height))
    off = ca.shape[1] + 12
    canvas = np.full((height, off + cb.shape[1], 3), 255, np.uint8)
    canvas[:, : ca.shape[1]] = ca
    canvas[:, off:] = cb
    rng = np.random.default_rng(7)
    for ax, ay, bx, by in pairs[:150]:
        col = tuple(int(c) for c in rng.integers(60, 255, 3))
        p1 = (int(ax * fa), int(ay * fa))
        p2 = (int(bx * fb) + off, int(by * fb))
        cv2.line(canvas, p1, p2, col, 1, cv2.LINE_AA)
        cv2.circle(canvas, p1, 4, col, -1)
        cv2.circle(canvas, p2, 4, col, -1)
    return canvas
