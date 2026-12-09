"""Append-only, hash-chained audit log.

Each row stores SHA-256(prev_hash + canonical JSON of the row). Changing or removing any
past row breaks the chain, which /api/audit/verify detects. The database also refuses
UPDATE and DELETE on the table (see init_db.py).
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .models import AuditLog, User

GENESIS = "0" * 64


def _row_digest(prev_hash: str, at: datetime, user_id, action, entity, entity_id, detail) -> str:
    body = json.dumps(
        {
            "at": at.astimezone(timezone.utc).isoformat(timespec="microseconds"),
            "user_id": user_id,
            "action": action,
            "entity": entity,
            "entity_id": entity_id,
            "detail": detail,
        },
        sort_keys=True,
        default=str,
        separators=(",", ":"),
    )
    return hashlib.sha256((prev_hash + body).encode()).hexdigest()


def log(db: Session, user: User | None, action: str, entity: str, entity_id=None, detail: dict | None = None, ip: str | None = None) -> None:
    """Add an audit row in the caller's transaction (it commits together with the change)."""
    # Serialise writers so the chain stays linear.
    db.execute(text("SELECT pg_advisory_xact_lock(724001)"))
    prev = db.execute(select(AuditLog.row_hash).order_by(AuditLog.id.desc()).limit(1)).scalar()
    prev = prev or GENESIS
    at = datetime.now(timezone.utc)
    eid = None if entity_id is None else str(entity_id)
    detail = json.loads(json.dumps(detail, default=str)) if detail is not None else None
    db.add(
        AuditLog(
            at=at,
            user_id=user.id if user else None,
            username=user.username if user else "system",
            action=action,
            entity=entity,
            entity_id=eid,
            detail=detail,
            ip=ip,
            prev_hash=prev,
            row_hash=_row_digest(prev, at, user.id if user else None, action, entity, eid, detail),
        )
    )
    db.flush()


def verify_chain(db: Session) -> dict:
    prev = GENESIS
    n = 0
    for row in db.execute(select(AuditLog).order_by(AuditLog.id)).scalars():
        n += 1
        expect = _row_digest(prev, row.at, row.user_id, row.action, row.entity, row.entity_id, row.detail)
        if row.prev_hash != prev or row.row_hash != expect:
            return {"ok": False, "rows_checked": n, "broken_at_id": row.id}
        prev = row.row_hash
    return {"ok": True, "rows_checked": n, "last_hash": prev}
