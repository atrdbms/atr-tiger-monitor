"""Image repository on disk.

Layout under ATR_DATA_DIR:
  originals/<yyyy>/<sha[0:2]>/<sha256>.<ext>   exact uploaded bytes, chmod 0444, never rewritten
  work/<image_id>/display.jpg                 re-encoded copy without EXIF (no GPS leaks)
  work/<image_id>/crop.jpg                    tiger crop used for matching
  work/<image_id>/thumb.jpg
  features/<image_id>.npz                     keypoints + descriptors (+ embedding)
"""
from __future__ import annotations

import hashlib
import io
import os
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np
from PIL import ExifTags, Image as PILImage

from .config import settings

ALLOWED_EXT = {".jpg", ".jpeg", ".png", ".tif", ".tiff"}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def store_original(data: bytes, sha: str, filename: str) -> str:
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_EXT:
        ext = ".jpg"
    rel = Path("originals") / datetime.now(timezone.utc).strftime("%Y") / sha[:2] / f"{sha}{ext}"
    dest = settings.data_dir / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.exists():
        tmp = dest.with_suffix(dest.suffix + ".part")
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, dest)
        os.chmod(dest, 0o444)
    return str(rel)


def original_abspath(rel: str) -> Path:
    return settings.data_dir / rel


def work_dir(image_id: int) -> Path:
    d = settings.work_dir / str(image_id)
    d.mkdir(parents=True, exist_ok=True)
    return d


def decode(data: bytes) -> np.ndarray:
    """Decode to BGR, respecting EXIF orientation. Works on a copy; the bytes are untouched."""
    pil = PILImage.open(io.BytesIO(data))
    try:
        from PIL import ImageOps

        pil = ImageOps.exif_transpose(pil)
    except Exception:
        pass
    pil = pil.convert("RGB")
    return cv2.cvtColor(np.asarray(pil), cv2.COLOR_RGB2BGR)


def dhash64(bgr: np.ndarray) -> int:
    """64-bit difference hash; robust to re-saving, resizing and mild compression."""
    g = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    small = cv2.resize(g, (9, 8), interpolation=cv2.INTER_AREA)
    bits = (small[:, 1:] > small[:, :-1]).flatten()
    v = 0
    for b in bits:
        v = (v << 1) | int(b)
    # store as signed BIGINT
    return v - (1 << 64) if v >= (1 << 63) else v


def hamming(a: int, b: int) -> int:
    return bin((a ^ b) & ((1 << 64) - 1)).count("1")


def read_exif(data: bytes) -> dict:
    """Return capture time and GPS from EXIF if present."""
    out: dict = {}
    try:
        pil = PILImage.open(io.BytesIO(data))
        exif = pil.getexif()
        if not exif:
            return out
        tags = {ExifTags.TAGS.get(k, k): v for k, v in exif.items()}
        sub = exif.get_ifd(0x8769) if hasattr(exif, "get_ifd") else {}
        for k, v in sub.items():
            tags[ExifTags.TAGS.get(k, k)] = v
        dt = tags.get("DateTimeOriginal") or tags.get("DateTime")
        if dt:
            try:
                out["captured_at"] = datetime.strptime(str(dt).strip(), "%Y:%m:%d %H:%M:%S")
            except ValueError:
                pass
        gps = exif.get_ifd(0x8825) if hasattr(exif, "get_ifd") else {}
        if gps and 2 in gps and 4 in gps:
            def deg(v):
                d, m, s = (float(x) for x in v)
                return d + m / 60 + s / 3600

            lat, lon = deg(gps[2]), deg(gps[4])
            if gps.get(1) == "S":
                lat = -lat
            if gps.get(3) == "W":
                lon = -lon
            out["lat"], out["lon"] = lat, lon
        out["camera_model"] = tags.get("Model")
    except Exception:
        pass
    return out


def save_jpeg(path: Path, bgr: np.ndarray, max_side: int | None = None, quality: int = 88) -> None:
    img = bgr
    if max_side:
        h, w = img.shape[:2]
        s = max_side / max(h, w)
        if s < 1:
            img = cv2.resize(img, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA)
    path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(path), img, [cv2.IMWRITE_JPEG_QUALITY, quality])


def verify_original(rel: str, expected_sha: str) -> bool:
    p = original_abspath(rel)
    return p.exists() and sha256_file(p) == expected_sha


def rebuild_work_files(img) -> bool:
    """Re-create display/thumb/crop copies from the original. Returns False if the original is missing."""
    from .pipeline.preprocess import apply_crop  # local import avoids a cycle

    src = original_abspath(img.original_path)
    if not src.exists():
        return False
    bgr = decode(src.read_bytes())
    wd = work_dir(img.id)
    save_jpeg(wd / "display.jpg", bgr, max_side=1800)
    save_jpeg(wd / "thumb.jpg", bgr, max_side=360, quality=80)
    if img.crop_box:
        crop = apply_crop(bgr, img.crop_box, tuple(img.info_strip or (0, 0)))
        save_jpeg(wd / "crop.jpg", crop, max_side=1400, quality=92)
    return True
