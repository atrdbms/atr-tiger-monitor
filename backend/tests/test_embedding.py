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


def test_feature_cache_is_limited_by_size(monkeypatch):
    import numpy as np

    from app.config import settings
    from app.pipeline import features as F

    monkeypatch.setattr(settings, "feature_cache_mb", 2)  # ~2 photos' worth
    F.cache_clear()
    rng = np.random.default_rng(0)
    for i in range(900001, 900006):
        f = F.Features(rng.random((1500, 2), np.float32), rng.random((1500, 128), np.float32), (400, 300))
        F.save(i, f)
        assert F.load(i) is not None
    info = F.cache_info()
    assert info["mb"] <= 2 and 1 <= info["entries"] < 5
    # a reprocessed photo (new file) is read again, not served from the old cache entry
    F.save(900005, F.Features(np.zeros((3, 2), np.float32), np.zeros((3, 128), np.float32), (10, 10)))
    assert len(F.load(900005).pts) == 3
    F.cache_clear()
