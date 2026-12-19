"""Runtime settings, read from environment variables (see deploy/.env.example)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _bool(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    if v is None:
        return default
    return v.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    database_url: str = field(
        default_factory=lambda: os.environ.get(
            "ATR_DATABASE_URL", "postgresql+psycopg://atr:atrdev@localhost:5432/atr"
        )
    )
    # Root of the image repository. Originals are written once and made read-only.
    data_dir: Path = field(default_factory=lambda: Path(os.environ.get("ATR_DATA_DIR", "./data")).resolve())
    secret_key: str = field(default_factory=lambda: os.environ.get("ATR_SECRET_KEY", "change-me-in-production"))
    token_hours: int = field(default_factory=lambda: int(os.environ.get("ATR_TOKEN_HOURS", "10")))
    cookie_secure: bool = field(default_factory=lambda: _bool("ATR_COOKIE_SECURE", False))

    # Camera clocks are local time; times without a zone are read in this zone.
    timezone: str = field(default_factory=lambda: os.environ.get("ATR_TIMEZONE", "Asia/Kolkata"))

    # Tiger ID format, e.g. ATR-T-001
    tiger_id_prefix: str = field(default_factory=lambda: os.environ.get("ATR_TIGER_ID_PREFIX", "ATR-T-"))
    tiger_id_digits: int = field(default_factory=lambda: int(os.environ.get("ATR_TIGER_ID_DIGITS", "3")))

    # Two-person verification. New tigers always need a second check by an admin.
    second_review_for_matches: bool = field(default_factory=lambda: _bool("ATR_SECOND_REVIEW_FOR_MATCHES", True))

    # Matching engine: "sift" (default, no training needed) or "sift+embedding"
    matcher: str = field(default_factory=lambda: os.environ.get("ATR_MATCHER", "sift"))
    embedding_model: str = field(
        default_factory=lambda: os.environ.get("ATR_EMBEDDING_MODEL", "hf-hub:BVRA/MegaDescriptor-L-384")
    )
    detector: str = field(default_factory=lambda: os.environ.get("ATR_DETECTOR", "none"))  # none | megadetector
    # Memory for keeping photo features ready for matching, per server worker (MB).
    # About 0.8 MB per photo: 250 MB keeps ~300 photos. Lower it on a small machine.
    feature_cache_mb: int = field(default_factory=lambda: int(os.environ.get("ATR_FEATURE_CACHE_MB", "250")))
    # Photos processed at the same time per worker. Matching is CPU-heavy; running many
    # uploads in parallel only makes every page slow.
    pipeline_jobs: int = field(default_factory=lambda: int(os.environ.get("ATR_PIPELINE_JOBS", "1")))
    max_refs_per_tiger_side: int = field(default_factory=lambda: int(os.environ.get("ATR_MAX_REFS", "12")))

    # Quality gates (see pipeline/quality.py). Values tuned on synthetic data; re-tune on ATR photos.
    min_crop_side_px: int = field(default_factory=lambda: int(os.environ.get("ATR_MIN_CROP_SIDE", "200")))
    blur_poor: float = field(default_factory=lambda: float(os.environ.get("ATR_BLUR_POOR", "40")))
    blur_fair: float = field(default_factory=lambda: float(os.environ.get("ATR_BLUR_FAIR", "120")))
    dark_poor: float = field(default_factory=lambda: float(os.environ.get("ATR_DARK_POOR", "35")))
    contrast_poor: float = field(default_factory=lambda: float(os.environ.get("ATR_CONTRAST_POOR", "18")))

    # Match score bands (RANSAC inliers). Only labels for the reviewer, never a decision.
    strong_inliers: int = field(default_factory=lambda: int(os.environ.get("ATR_STRONG_INLIERS", "40")))
    moderate_inliers: int = field(default_factory=lambda: int(os.environ.get("ATR_MODERATE_INLIERS", "18")))

    # Perceptual-hash distance (0-64) below which two photos are flagged as near-duplicates
    near_dup_hamming: int = field(default_factory=lambda: int(os.environ.get("ATR_NEAR_DUP_HAMMING", "6")))
    # Photos in the same grid whose latitude and longitude are both within this many degrees of an earlier
    # camera share its letter (300A); only a point further away starts the next letter (300B).
    camera_site_deg: float = field(default_factory=lambda: float(os.environ.get("ATR_CAMERA_SITE_DEG", "0.01")))

    # Link with the Tiger Monitoring website (Google Apps Script web app). Empty = off.
    # Photos staff upload there (and tick "send for identification") are fetched every few
    # minutes, and each result is written back to the sheet's ID_Queue tab.
    sheet_sync_url: str = field(default_factory=lambda: os.environ.get("ATR_SHEET_SYNC_URL", "").strip())
    sheet_sync_key: str = field(default_factory=lambda: os.environ.get("ATR_SHEET_SYNC_KEY", "").strip())
    sheet_sync_minutes: float = field(default_factory=lambda: float(os.environ.get("ATR_SHEET_SYNC_MINUTES", "5")))
    sheet_sync_camera: str = field(default_factory=lambda: os.environ.get("ATR_SHEET_SYNC_CAMERA", "TMS-website"))

    @property
    def originals_dir(self) -> Path:
        return self.data_dir / "originals"

    @property
    def work_dir(self) -> Path:
        return self.data_dir / "work"

    @property
    def features_dir(self) -> Path:
        return self.data_dir / "features"


settings = Settings()
