"""Pluggable tiger detector.

Default ("none"): no automatic detection. The image goes to the crop queue and a person draws
a box around the tiger's flank (shoulder to hip). This is deliberate: matching on the full frame
lets background (same trees at the same camera station) create false matches.

"megadetector": uses Microsoft's MegaDetector through the PytorchWildlife package
(`pip install PytorchWildlife`). It finds "animal" boxes, not tigers specifically, so the
species is still confirmed by the reviewer. Weights download on first use, so the server needs
internet once, or copy the weights into the torch cache. Not tested in this prototype's build
environment (no internet access to the weights there).

To add your own trained detector, subclass Detector and register it in get_detector().
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

import numpy as np

from ..config import settings


@dataclass
class Detection:
    box: list[float]  # x, y, w, h in pixels
    confidence: float
    label: str = "animal"


class Detector:
    name = "none"

    def detect(self, bgr: np.ndarray) -> list[Detection]:
        return []


class MegaDetector(Detector):
    name = "megadetector"

    def __init__(self):
        from PytorchWildlife.models import detection as pw_detection  # type: ignore

        self.model = pw_detection.MegaDetectorV6(pretrained=True)

    def detect(self, bgr: np.ndarray) -> list[Detection]:
        rgb = bgr[..., ::-1].copy()
        res = self.model.single_image_detection(rgb)
        out = []
        dets = res["detections"]
        for (x1, y1, x2, y2), conf, cls in zip(dets.xyxy, dets.confidence, dets.class_id):
            if int(cls) == 0:  # 0 = animal
                out.append(Detection([float(x1), float(y1), float(x2 - x1), float(y2 - y1)], float(conf)))
        return sorted(out, key=lambda d: -d.confidence)


@lru_cache(maxsize=1)
def get_detector() -> Detector:
    if settings.detector == "megadetector":
        return MegaDetector()
    return Detector()
