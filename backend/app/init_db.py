"""Create tables, PostGIS extension and the database-level protections."""
from __future__ import annotations

from sqlalchemy import text

from .db import Base, engine
from . import models  # noqa: F401  (registers tables)

# Columns added after the first release (create_all does not add columns to existing tables).
UPGRADES = [
    "ALTER TABLE images ADD COLUMN IF NOT EXISTS auto_accepted boolean NOT NULL DEFAULT false",
    "ALTER TABLE images ADD COLUMN IF NOT EXISTS auto_checked boolean NOT NULL DEFAULT false",
    "CREATE INDEX IF NOT EXISTS ix_images_auto_accepted ON images (auto_accepted)",
    "ALTER TABLE images ADD COLUMN IF NOT EXISTS compartment varchar(120)",
    "ALTER TABLE images ADD COLUMN IF NOT EXISTS area_source varchar(16)",
    "CREATE INDEX IF NOT EXISTS ix_images_compartment ON images (compartment)",
    "ALTER TABLE areas ADD COLUMN IF NOT EXISTS grid_id varchar(64)",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS totp_enabled boolean NOT NULL DEFAULT false",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS totp_secret varchar(64)",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS totp_pending varchar(64)",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS totp_last_step bigint",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS backup_codes json",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS failed_logins integer NOT NULL DEFAULT 0",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS locked_until timestamptz",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS session_version integer NOT NULL DEFAULT 0",
]

PROTECTIONS = [
    # Audit log is append-only, even for the application's own database user.
    """
    CREATE OR REPLACE FUNCTION atr_block_change() RETURNS trigger AS $$
    BEGIN
      RAISE EXCEPTION '% is append-only: % is not allowed', TG_TABLE_NAME, TG_OP;
    END; $$ LANGUAGE plpgsql;
    """,
    "DROP TRIGGER IF EXISTS audit_log_append_only ON audit_log;",
    "CREATE TRIGGER audit_log_append_only BEFORE UPDATE OR DELETE ON audit_log FOR EACH ROW EXECUTE FUNCTION atr_block_change();",
    "DROP TRIGGER IF EXISTS reviews_append_only ON reviews;",
    "CREATE TRIGGER reviews_append_only BEFORE UPDATE OR DELETE ON reviews FOR EACH ROW EXECUTE FUNCTION atr_block_change();",
    # Images and tigers are soft-deleted only.
    """
    CREATE OR REPLACE FUNCTION atr_block_delete() RETURNS trigger AS $$
    BEGIN
      RAISE EXCEPTION 'Rows in % are never deleted; archive them instead', TG_TABLE_NAME;
    END; $$ LANGUAGE plpgsql;
    """,
    "DROP TRIGGER IF EXISTS images_no_delete ON images;",
    "CREATE TRIGGER images_no_delete BEFORE DELETE ON images FOR EACH ROW EXECUTE FUNCTION atr_block_delete();",
    "DROP TRIGGER IF EXISTS areas_no_delete ON areas;",
    "CREATE TRIGGER areas_no_delete BEFORE DELETE ON areas FOR EACH ROW EXECUTE FUNCTION atr_block_delete();",
    "DROP TRIGGER IF EXISTS tigers_no_delete ON tigers;",
    "CREATE TRIGGER tigers_no_delete BEFORE DELETE ON tigers FOR EACH ROW EXECUTE FUNCTION atr_block_delete();",
    # The checksum of an original can never change once recorded.
    """
    CREATE OR REPLACE FUNCTION atr_freeze_checksum() RETURNS trigger AS $$
    BEGIN
      IF NEW.sha256 <> OLD.sha256 OR NEW.original_path <> OLD.original_path THEN
        RAISE EXCEPTION 'Original file checksum and path are immutable';
      END IF;
      RETURN NEW;
    END; $$ LANGUAGE plpgsql;
    """,
    "DROP TRIGGER IF EXISTS images_freeze_checksum ON images;",
    "CREATE TRIGGER images_freeze_checksum BEFORE UPDATE ON images FOR EACH ROW EXECUTE FUNCTION atr_freeze_checksum();",
]


def init_db() -> None:
    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS postgis"))
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        for stmt in UPGRADES + PROTECTIONS:
            conn.execute(text(stmt))


if __name__ == "__main__":
    init_db()
    print("Database ready.")
