"""Shared preprocessing so day-colour and night-infrared photos are compared on equal terms."""
from __future__ import annotations

import cv2
import numpy as np


def is_infrared(bgr: np.ndarray) -> bool:
    """IR/night frames are (near) monochrome: tiny colour saturation everywhere."""
    small = cv2.resize(bgr, (160, 120), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    sat = hsv[..., 1].astype(np.float32)
    b, g, r = [small[..., i].astype(np.float32) for i in range(3)]
    chan_spread = np.mean(np.maximum(np.maximum(abs(b - g), abs(g - r)), abs(b - r)))
    return float(np.percentile(sat, 90)) < 40 or chan_spread < 6


def detect_info_strips(bgr: np.ndarray) -> tuple[int, int]:
    """Find the camera's data bar (date, time, temperature, logo) at the top/bottom.

    These bars are identical in every photo from the same camera brand, so keypoints in
    them produce false matches between different tigers. Returns (top_px, bottom_px) to mask.
    """
    g = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    h = g.shape[0]
    limit = int(h * 0.15)

    def scan(rows):
        band = 0
        for i in rows:
            row = g[i]
            dark = np.mean(row < 40)
            bright = np.mean(row > 215)
            # a data bar row is mostly a flat colour (black or white) with some text pixels
            if dark > 0.7 or bright > 0.85:
                band += 1
            else:
                break
        return band

    top = scan(range(0, limit))
    bottom = scan(range(h - 1, h - 1 - limit, -1))
    # ignore tiny bands (e.g. 1-2 px borders) and pad real ones slightly
    top = top + 4 if top >= 8 else 0
    bottom = bottom + 4 if bottom >= 8 else 0
    return min(top, limit), min(bottom, limit)


def normalise_gray(bgr: np.ndarray, max_side: int = 900, min_side: int = 320) -> tuple[np.ndarray, float]:
    """Grayscale + CLAHE at a standard scale. Returns (image, scale applied)."""
    g = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if bgr.ndim == 3 else bgr
    h, w = g.shape[:2]
    m = max(h, w)
    s = max_side / m if m > max_side else (min_side / m if m < min_side else 1.0)
    if s != 1.0:
        g = cv2.resize(g, (max(8, int(w * s)), max(8, int(h * s))), interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC)
    clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8))
    return clahe.apply(g), s


def apply_crop(bgr: np.ndarray, box: list | None, strips: tuple[int, int] = (0, 0)) -> np.ndarray:
    h, w = bgr.shape[:2]
    top, bottom = strips
    if box:
        x, y, bw, bh = (int(round(v)) for v in box)
    else:
        x, y, bw, bh = 0, 0, w, h
    y0 = max(y, top)
    y1 = min(y + bh, h - bottom)
    x0, x1 = max(0, x), min(w, x + bw)
    if x1 - x0 < 16 or y1 - y0 < 16:
        raise ValueError("Crop box is too small or lies inside the camera data strip")
    return bgr[y0:y1, x0:x1].copy()
