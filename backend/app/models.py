"""Database schema (PostgreSQL + PostGIS).

Design rules taken from the ATR specification:
* Nothing is hard-deleted: rows carry archived_at / archived_by / archive_reason.
* Every original file has a SHA-256 checksum, unique across the whole repository.
* GPS is stored as a PostGIS geography point and only serialised for roles allowed to see it.
* Left and right flank images stay separate; a tiger's left and right sets are only linked
  by an explicit, reviewed merge.
* Identity is never set by the software. ImageAssignment rows are created by reviewers.
"""
from __future__ import annotations

import enum
from datetime import datetime

from geoalchemy2 import Geography, Geometry
from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


class Role(str, enum.Enum):
    admin = "admin"
    operator = "operator"  # data-entry operator
    biologist = "biologist"  # verifier
    viewer = "viewer"


class Viewpoint(str, enum.Enum):
    left = "left"
    right = "right"
    front = "front"
    unknown = "unknown"


class ImageStatus(str, enum.Enum):
    processing = "processing"
    needs_crop = "needs_crop"  # no tiger box found; operator/biologist must draw it
    pending_review = "pending_review"
    awaiting_second_review = "awaiting_second_review"
    disputed = "disputed"  # two reviewers disagreed; admin or senior biologist resolves
    confirmed = "confirmed"  # identity verified (one or two people, per settings)
    new_tiger = "new_tiger"  # verified as a new individual (always two people)
    uncertain = "uncertain"
    rejected = "rejected"
    failed = "failed"


class Decision(str, enum.Enum):
    confirmed_match = "confirmed_match"
    new_tiger = "new_tiger"
    uncertain = "uncertain"
    rejected = "rejected"


class TigerStatus(str, enum.Enum):
    provisional = "provisional"  # created by first reviewer, waiting for a second
    active = "active"
    merged = "merged"
    archived = "archived"


class SoftDelete:
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    archived_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    archive_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(200))
    designation: Mapped[str | None] = mapped_column(String(200))
    role: Mapped[Role] = mapped_column(Enum(Role, name="role"))
    password_hash: Mapped[str] = mapped_column(String(200))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Two-step sign-in (authenticator app). Secrets are stored wrapped, see twofactor.py.
    totp_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    totp_secret: Mapped[str | None] = mapped_column(String(64))
    totp_pending: Mapped[str | None] = mapped_column(String(64))  # during setup, before the first code is confirmed
    totp_last_step: Mapped[int | None] = mapped_column(BigInteger)  # last code used (each code works once)
    backup_codes: Mapped[list | None] = mapped_column(JSON)  # SHA-256 of unused backup codes
    # Too many wrong passwords/codes -> short lock.
    failed_logins: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Bumped to sign the user out everywhere (password change, 2-step reset).
    session_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class Tiger(SoftDelete, Base):
    __tablename__ = "tigers"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True, index=True)  # ATR-T-001
    seq: Mapped[int] = mapped_column(Integer, unique=True)
    name: Mapped[str | None] = mapped_column(String(120))  # name or local code
    sex: Mapped[str] = mapped_column(String(16), default="unknown")  # male/female/unknown
    age_class: Mapped[str] = mapped_column(String(16), default="unknown")  # cub/subadult/adult/unknown
    status: Mapped[TigerStatus] = mapped_column(Enum(TigerStatus, name="tiger_status"), default=TigerStatus.provisional)
    merged_into_id: Mapped[int | None] = mapped_column(ForeignKey("tigers.id"))
    notes: Mapped[str | None] = mapped_column(Text)
    created_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    marks: Mapped[list[Mark]] = relationship(back_populates="tiger", order_by="Mark.id")


class Mark(SoftDelete, Base):
    """Injury or identifying mark recorded on a tiger profile."""

    __tablename__ = "marks"
    id: Mapped[int] = mapped_column(primary_key=True)
    tiger_id: Mapped[int] = mapped_column(ForeignKey("tigers.id"), index=True)
    kind: Mapped[str] = mapped_column(String(32))  # injury / scar / ear_notch / tail / other
    description: Mapped[str] = mapped_column(Text)
    observed_on: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    image_id: Mapped[int | None] = mapped_column(ForeignKey("images.id"))
    created_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    tiger: Mapped[Tiger] = relationship(back_populates="marks")


class Image(SoftDelete, Base):
    __tablename__ = "images"
    id: Mapped[int] = mapped_column(primary_key=True)
    sha256: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    phash: Mapped[int | None] = mapped_column(BigInteger, index=True)  # 64-bit dHash for near-duplicates
    near_duplicate_of_id: Mapped[int | None] = mapped_column(ForeignKey("images.id"))
    original_filename: Mapped[str] = mapped_column(String(300))
    original_path: Mapped[str] = mapped_column(String(500))  # relative to data_dir, read-only file
    file_size: Mapped[int] = mapped_column(BigInteger)
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)

    # Field metadata
    camera_id: Mapped[str] = mapped_column(String(64), index=True)
    grid_id: Mapped[str | None] = mapped_column(String(64), index=True)
    captured_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    captured_at_source: Mapped[str] = mapped_column(String(16), default="form")  # form / exif
    range_name: Mapped[str | None] = mapped_column(String(120), index=True)
    beat: Mapped[str | None] = mapped_column(String(120), index=True)
    compartment: Mapped[str | None] = mapped_column(String(120), index=True)
    area_source: Mapped[str | None] = mapped_column(String(16))  # kml (from boundaries + GPS) / form (typed)
    location_name: Mapped[str | None] = mapped_column(String(200))
    location = mapped_column(Geography(geometry_type="POINT", srid=4326), nullable=True)  # restricted
    viewpoint: Mapped[Viewpoint] = mapped_column(Enum(Viewpoint, name="viewpoint"), default=Viewpoint.unknown)
    viewpoint_source: Mapped[str] = mapped_column(String(16), default="operator")
    session_label: Mapped[str | None] = mapped_column(String(120))  # e.g. survey cycle "Phase IV 2026"
    notes: Mapped[str | None] = mapped_column(Text)

    # Processing results (computed on a copy, never on the original)
    status: Mapped[ImageStatus] = mapped_column(Enum(ImageStatus, name="image_status"), default=ImageStatus.processing, index=True)
    crop_box: Mapped[list | None] = mapped_column(JSON)  # [x, y, w, h] in original pixels
    crop_source: Mapped[str | None] = mapped_column(String(16))  # detector / manual / full
    detector_confidence: Mapped[float | None] = mapped_column(Float)
    info_strip: Mapped[list | None] = mapped_column(JSON)  # [top_px, bottom_px] masked camera data bars
    quality: Mapped[dict | None] = mapped_column(JSON)
    quality_grade: Mapped[str | None] = mapped_column(String(8))  # good / fair / poor
    quality_override_reason: Mapped[str | None] = mapped_column(Text)
    is_night_ir: Mapped[bool | None] = mapped_column(Boolean)
    keypoint_count: Mapped[int | None] = mapped_column(Integer)
    has_embedding: Mapped[bool] = mapped_column(Boolean, default=False)
    candidates: Mapped[list | None] = mapped_column(JSON)  # top-5 suggestions, cached
    processing_error: Mapped[str | None] = mapped_column(Text)

    # Identity (set only through reviews)
    tiger_id: Mapped[int | None] = mapped_column(ForeignKey("tigers.id"), index=True)
    is_reference: Mapped[bool] = mapped_column(Boolean, default=False)
    # Set when the optional auto-accept rule (off by default) confirmed the match without a person.
    auto_accepted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", index=True)
    auto_checked: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")  # spot-checked by a biologist

    uploaded_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    uploaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    tiger: Mapped[Tiger | None] = relationship(foreign_keys=[tiger_id])
    reviews: Mapped[list[Review]] = relationship(back_populates="image", order_by="Review.id")


class Review(Base):
    """One reviewer's decision on one image. Never updated, only appended."""

    __tablename__ = "reviews"
    id: Mapped[int] = mapped_column(primary_key=True)
    image_id: Mapped[int] = mapped_column(ForeignKey("images.id"), index=True)
    reviewer_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    stage: Mapped[int] = mapped_column(Integer)  # 1 = first review, 2 = second review, 3 = dispute resolution
    decision: Mapped[Decision] = mapped_column(Enum(Decision, name="decision"))
    tiger_id: Mapped[int | None] = mapped_column(ForeignKey("tigers.id"))
    suggested_rank: Mapped[int | None] = mapped_column(Integer)  # rank of chosen tiger in AI list (None if not listed)
    suggested_score: Mapped[float | None] = mapped_column(Float)
    agrees_with_review_id: Mapped[int | None] = mapped_column(ForeignKey("reviews.id"))
    agrees: Mapped[bool | None] = mapped_column(Boolean)
    viewpoint: Mapped[str | None] = mapped_column(String(16))
    species_confirmed_tiger: Mapped[bool] = mapped_column(Boolean, default=True)
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    image: Mapped[Image] = relationship(back_populates="reviews")
    reviewer: Mapped[User] = relationship()


class AuditLog(Base):
    """Append-only, hash-chained audit trail. UPDATE/DELETE are blocked by a database trigger."""

    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    username: Mapped[str | None] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(64), index=True)
    entity: Mapped[str] = mapped_column(String(32))
    entity_id: Mapped[str | None] = mapped_column(String(64), index=True)
    detail: Mapped[dict | None] = mapped_column(JSON)
    ip: Mapped[str | None] = mapped_column(String(64))
    prev_hash: Mapped[str] = mapped_column(String(64))
    row_hash: Mapped[str] = mapped_column(String(64))


class Area(SoftDelete, Base):
    """One forest boundary polygon imported from a KML/KMZ file. A polygon can carry any of
    Range, Beat and Compartment (e.g. a compartment layer whose attributes also name the beat and
    range, or a separate range layer). Replaced boundaries are archived, never deleted."""

    __tablename__ = "areas"
    id: Mapped[int] = mapped_column(primary_key=True)
    layer: Mapped[str] = mapped_column(String(200), index=True)  # import label, e.g. "Compartment layer.kml"
    range_name: Mapped[str | None] = mapped_column(String(120))
    beat: Mapped[str | None] = mapped_column(String(120))
    compartment: Mapped[str | None] = mapped_column(String(120))
    grid_id: Mapped[str | None] = mapped_column(String(64))  # camera-trap grid cell, e.g. "300"
    geom = mapped_column(Geometry(geometry_type="MULTIPOLYGON", srid=4326, spatial_index=True))
    area_m2: Mapped[float | None] = mapped_column(Float)
    attributes: Mapped[dict | None] = mapped_column(JSON)
    uploaded_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    uploaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AppSetting(Base):
    """Settings an admin can change from the web page (every change is audit-logged)."""

    __tablename__ = "app_settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON)
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class Counter(Base):
    """Monotonic counters, e.g. next tiger number. Codes are never reused."""

    __tablename__ = "counters"
    name: Mapped[str] = mapped_column(String(32), primary_key=True)
    value: Mapped[int] = mapped_column(Integer, default=0)


__all__ = [
    "AppSetting", "Area", "AuditLog", "Counter", "Decision", "Image", "ImageStatus", "Mark", "Review", "Role",
    "Tiger", "TigerStatus", "User", "Viewpoint", "UniqueConstraint",
]


class SheetLink(Base):
    """A photo that came from the Tiger Monitoring website (Google Sheet "ID_Queue" tab).
    Keeps which queue entry it belongs to and the last result sent back, so each change of
    status is reported once."""

    __tablename__ = "sheet_links"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    queue_no: Mapped[int] = mapped_column(Integer, unique=True, index=True)
    image_id: Mapped[int | None] = mapped_column(ForeignKey("images.id"))
    sl_no: Mapped[str | None] = mapped_column(String(40))
    last_sent: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
