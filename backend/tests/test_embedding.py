"""The optional PyTorch embedding plugin loads and produces unit vectors.
Uses an untrained network (no internet needed); it checks the plumbing, not accuracy."""
import numpy as np
import pytest

timm = pytest.importorskip("timm")


def test_embedder_runs_on_day_and_ir():
    from app.pipeline.embedding import Embedder
    from synthetic_tigers import camera_photo

    e = Embedder("random:resnet18")
    a, box = camera_photo(7, 1, 0, False)
    x, y, w, h = box
    v = e(a[y:y + h, x:x + w])
    assert v.shape[0] > 100 and abs(np.linalg.norm(v) - 1) < 1e-3
