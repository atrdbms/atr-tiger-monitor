"""Image quality checks on the tiger crop: blur, darkness, contrast, resolution.

Obstruction (grass, branches, another animal) cannot be measured reliably without a trained
segmentation model, so the reviewer records it. A 'poor' grade blocks identification unless
a biologist overrides it with a written reason (logged).
"""
from __future__ import annotations

import cv2
import numpy as np

from ..config import settings


def assess(crop_bgr: np.ndarray, night_ir: bool) -> tuple[dict, str, list[str]]:
    g = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2GRAY)
    h, w = g.shape
    # measure blur at a fixed scale so big and small crops are comparable
    s = 600 / max(h, w)
    gs = cv2.resize(g, (max(8, int(w * s)), max(8, int(h * s))), interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_LINEAR)
    blur = float(cv2.Laplacian(gs, cv2.CV_64F).var())
    brightness = float(g.mean())
    contrast = float(g.std())
    clipped = float(np.mean(g > 250))
    metrics = {
        "width": int(w),
        "height": int(h),
        "sharpness": round(blur, 1),
        "brightness": round(brightness, 1),
        "contrast": round(contrast, 1),
        "overexposed_fraction": round(clipped, 3),
        "night_ir": bool(night_ir),
    }
    problems: list[str] = []
    poor = False
    fair = False
    if min(h, w) < settings.min_crop_side_px:
        problems.append(f"Low resolution crop ({w}x{h}px)")
        poor = min(h, w) < settings.min_crop_side_px * 0.6 or poor
        fair = True
    if blur < settings.blur_poor:
        problems.append("Very blurred")
        poor = True
    elif blur < settings.blur_fair:
        problems.append("Slightly blurred")
        fair = True
    if brightness < settings.dark_poor:
        problems.append("Too dark")
        poor = True
    if contrast < settings.contrast_poor:
        problems.append("Very low contrast (stripes not visible)")
        poor = True
    if clipped > 0.25:
        problems.append("Overexposed (IR flash glare)" if night_ir else "Overexposed")
        fair = True
    grade = "poor" if poor else ("fair" if fair else "good")
    return metrics, grade, problems
