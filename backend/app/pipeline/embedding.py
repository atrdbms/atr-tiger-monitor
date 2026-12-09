"""Optional deep re-identification embedding (PyTorch).

Enable with ATR_MATCHER=sift+embedding. Two ways to get a model:

1. Pretrained wildlife re-ID model, e.g. MegaDescriptor (WildlifeDatasets project,
   "hf-hub:BVRA/MegaDescriptor-L-384", loaded through timm). It was trained on many species
   including tigers (ATRW dataset). It is a reasonable starting point but has NOT been
   validated on ATR camera-trap photos, especially infrared night frames.
2. Your own fine-tuned model from scripts/train_embedding.py (triplet loss on verified ATR
   crops). Set ATR_EMBEDDING_MODEL=file:/path/to/model.pt

The embedding is used to re-rank and widen the candidate list. The reviewer still decides.
"""
from __future__ import annotations

from functools import lru_cache

import numpy as np

from ..config import settings


class Embedder:
    def __init__(self, spec: str):
        import timm  # type: ignore
        import torch  # type: ignore

        self.torch = torch
        if spec.startswith("file:"):
            ckpt = torch.load(spec[5:], map_location="cpu", weights_only=False)
            self.model = timm.create_model(ckpt["arch"], pretrained=False, num_classes=0)
            self.model.load_state_dict(ckpt["state_dict"])
            self.size = int(ckpt.get("input_size", 224))
        elif spec.startswith("random:"):  # for tests only
            self.model = timm.create_model(spec[7:], pretrained=False, num_classes=0)
            self.size = 224
        else:
            self.model = timm.create_model(spec, pretrained=True, num_classes=0)
            cfg = getattr(self.model, "pretrained_cfg", {}) or {}
            self.size = int((cfg.get("input_size") or (3, 224, 224))[-1])
        self.model.eval()

    def __call__(self, crop_bgr: np.ndarray) -> np.ndarray:
        import cv2

        torch = self.torch
        # grey 3-channel input so day and IR photos look alike to the network
        g = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2GRAY)
        g = cv2.createCLAHE(2.0, (8, 8)).apply(g)
        g = cv2.resize(g, (self.size, self.size), interpolation=cv2.INTER_AREA)
        x = np.repeat(g[None, :, :], 3, axis=0).astype(np.float32) / 255.0
        x = (x - 0.5) / 0.5
        with torch.no_grad():
            v = self.model(torch.from_numpy(x)[None]).cpu().numpy()[0]
        return (v / (np.linalg.norm(v) + 1e-8)).astype(np.float32)


@lru_cache(maxsize=1)
def get_embedder() -> Embedder | None:
    if "embedding" not in settings.matcher:
        return None
    return Embedder(settings.embedding_model)
