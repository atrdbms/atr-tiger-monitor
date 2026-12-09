"""Synthetic camera-trap photos of striped 'tigers' for testing the pipeline.

These are NOT real tigers. They only exercise the software: unique stripe patterns per
individual, different poses (perspective warp), day colour vs infrared night frames,
camera data strips, and shared backgrounds at one camera station (a classic source of
false matches). Real accuracy must be measured on ATR's own verified photos
(scripts/evaluate.py).

  python scripts/synthetic_tigers.py OUT_DIR --tigers 6 --photos 4
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import cv2
import numpy as np


def stripe_pattern(seed: int, w: int = 1100, h: int = 520) -> np.ndarray:
    """Binary stripe mask (255 = stripe) unique to one individual."""
    rng = np.random.default_rng(seed)
    m = np.zeros((h, w), np.uint8)
    x = 20
    while x < w - 20:
        x += int(rng.integers(26, 60))
        pts = []
        y = int(rng.integers(0, h // 5))
        cx = x
        y_end = int(rng.integers(h * 3 // 5, h))
        while y < y_end:
            pts.append((cx, y))
            y += int(rng.integers(12, 30))
            cx += int(rng.integers(-9, 10))
        if len(pts) < 2:
            continue
        thick = int(rng.integers(5, 15))
        cv2.polylines(m, [np.array(pts, np.int32)], False, 255, thick, cv2.LINE_AA)
        if rng.random() < 0.45:  # fork / bifurcation
            k = int(rng.integers(1, len(pts)))
            bx, by = pts[k]
            cv2.line(m, (bx, by), (bx + int(rng.integers(-40, 40)), by + int(rng.integers(20, 70))), 255, max(3, thick - 4), cv2.LINE_AA)
        if rng.random() < 0.3:  # breakpoint
            k = int(rng.integers(0, len(pts)))
            cv2.circle(m, pts[k], thick, 0, -1)
        for _ in range(int(rng.integers(0, 3))):  # small spots / irregular marks
            cv2.ellipse(m, (int(rng.integers(0, w)), int(rng.integers(0, h))), (int(rng.integers(4, 12)), int(rng.integers(8, 20))),
                        float(rng.integers(0, 180)), 0, 360, 255, -1)
    return m


def flank_image(seed: int) -> np.ndarray:
    m = stripe_pattern(seed)
    h, w = m.shape
    yy = np.linspace(0, 1, h)[:, None]
    fur = np.zeros((h, w, 3), np.float32)
    fur[..., 0] = 40 + 60 * yy  # B
    fur[..., 1] = 120 + 70 * yy  # G
    fur[..., 2] = 215 + 30 * yy  # R  -> orange top, paler belly
    noise = np.random.default_rng(seed + 999).normal(0, 9, (h, w, 1)).astype(np.float32)
    fur = fur + noise
    stripes = (m.astype(np.float32) / 255.0)[..., None]
    img = fur * (1 - 0.9 * stripes) + 15 * stripes
    body = np.zeros((h, w), np.uint8)
    cv2.ellipse(body, (w // 2, h // 2), (w // 2 - 4, h // 2 - 4), 0, 0, 360, 255, -1)
    img[body == 0] = 0
    return np.clip(img, 0, 255).astype(np.uint8), body


def background(station: int, w: int = 1920, h: int = 1080) -> np.ndarray:
    rng = np.random.default_rng(10_000 + station)
    base = rng.normal(0, 1, (h // 8, w // 8, 3)).astype(np.float32)
    base = cv2.resize(base, (w, h), interpolation=cv2.INTER_CUBIC)
    bg = np.empty((h, w, 3), np.float32)
    bg[..., 0] = 60 + 25 * base[..., 0]
    bg[..., 1] = 105 + 35 * base[..., 1]
    bg[..., 2] = 85 + 25 * base[..., 2]
    # tree trunks and grass blades: fixed per station, so they recur in every photo there
    for _ in range(int(rng.integers(3, 7))):
        x = int(rng.integers(0, w))
        cv2.rectangle(bg, (x, 0), (x + int(rng.integers(25, 70)), h), (40, 55, 70), -1)
    for _ in range(500):
        x, y = int(rng.integers(0, w)), int(rng.integers(h // 2, h))
        cv2.line(bg, (x, y), (x + int(rng.integers(-15, 15)), y - int(rng.integers(20, 70))), (40, 140, 70), 2)
    return np.clip(bg, 0, 255).astype(np.uint8)


def info_strip(img: np.ndarray, text: str) -> None:
    h, w = img.shape[:2]
    cv2.rectangle(img, (0, h - 44), (w, h), (0, 0, 0), -1)
    cv2.putText(img, text, (20, h - 14), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2, cv2.LINE_AA)
    cv2.putText(img, "TRAILCAM", (w - 190, h - 14), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2, cv2.LINE_AA)


def camera_photo(tiger_seed: int, photo_seed: int, station: int, night: bool, mirror: bool = False) -> tuple[np.ndarray, list[int]]:
    """Render one photo. Returns (bgr, [x, y, w, h] ground-truth box of the flank)."""
    rng = np.random.default_rng(photo_seed)
    flank, body = flank_image(tiger_seed)
    if mirror:  # the other flank of an animal is a different pattern; caller passes another seed
        flank, body = flank[:, ::-1].copy(), body[:, ::-1].copy()
    fh, fw = flank.shape[:2]
    bg = background(station)
    H, W = bg.shape[:2]
    scale = float(rng.uniform(0.6, 1.05))
    tw, th = int(fw * scale), int(fh * scale)
    x0 = int(rng.integers(40, W - tw - 40))
    y0 = int(rng.integers(120, H - th - 80))
    j = 0.09  # perspective jitter = pose change
    src = np.float32([[0, 0], [fw, 0], [fw, fh], [0, fh]])
    dst = np.float32([[x0 + rng.uniform(-j, j) * tw, y0 + rng.uniform(-j, j) * th],
                      [x0 + tw + rng.uniform(-j, j) * tw, y0 + rng.uniform(-j, j) * th],
                      [x0 + tw + rng.uniform(-j, j) * tw, y0 + th + rng.uniform(-j, j) * th],
                      [x0 + rng.uniform(-j, j) * tw, y0 + th + rng.uniform(-j, j) * th]])
    M = cv2.getPerspectiveTransform(src, dst)
    warped = cv2.warpPerspective(flank, M, (W, H))
    mask = cv2.warpPerspective(body, M, (W, H)) > 128
    img = bg.copy()
    img[mask] = warped[mask]
    # a few grass blades in front of the body (partial obstruction)
    for _ in range(int(rng.integers(5, 25))):
        x, y = int(rng.integers(x0, x0 + tw)), int(rng.integers(y0 + th // 2, y0 + th + 40))
        cv2.line(img, (x, min(H - 1, y)), (x + int(rng.integers(-10, 10)), y - int(rng.integers(30, 90))), (50, 150, 80), 2)
    if night:
        g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32)
        g = g * float(rng.uniform(1.1, 1.5)) + float(rng.uniform(5, 30))  # IR flash: fur bright, stripes stay dark
        g += rng.normal(0, 7, g.shape)
        g = cv2.GaussianBlur(np.clip(g, 0, 255).astype(np.uint8), (3, 3), 0)
        img = cv2.cvtColor(g, cv2.COLOR_GRAY2BGR)
    else:
        img = np.clip(img.astype(np.float32) * float(rng.uniform(0.8, 1.15)), 0, 255).astype(np.uint8)
    info_strip(img, f"2026-0{1 + photo_seed % 9}-1{photo_seed % 9} 0{photo_seed % 9}:1{photo_seed % 6}  CAM-{station:03d}  24C")
    xs, ys = dst[:, 0], dst[:, 1]
    box = [int(xs.min()), int(ys.min()), int(xs.max() - xs.min()), int(ys.max() - ys.min())]
    return img, box


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--tigers", type=int, default=6)
    ap.add_argument("--photos", type=int, default=4)
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    manifest = []
    for t in range(a.tigers):
        for p in range(a.photos):
            night = p % 2 == 1
            station = (t + p) % 3
            img, box = camera_photo(tiger_seed=t * 101 + 7, photo_seed=t * 1000 + p, station=station, night=night)
            name = f"T{t:02d}_p{p}_{'IR' if night else 'day'}_cam{station}.jpg"
            cv2.imwrite(str(out / name), img, [cv2.IMWRITE_JPEG_QUALITY, 90])
            manifest.append({"file": name, "tiger": t, "night": night, "station": station, "box": box, "side": "left"})
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1))
    print(f"Wrote {len(manifest)} photos to {out}")


if __name__ == "__main__":
    main()
