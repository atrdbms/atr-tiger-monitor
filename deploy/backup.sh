#!/usr/bin/env bash
# Encrypted backup of the database and image repository.
# Run nightly from cron as root, e.g.:  30 1 * * *  /opt/atr-tiger-monitor/deploy/backup.sh
# Needs: pg_dump (or docker), gpg, and the PUBLIC key of the backup officer imported
# (gpg --import atr-backup-public.asc). The private key is kept offline, not on this server.
set -euo pipefail
DATA_DIR="${ATR_DATA_DIR:-/srv/atr/data}"
DEST="${ATR_BACKUP_DIR:-/srv/atr-backups}"
RECIPIENT="${ATR_BACKUP_GPG_RECIPIENT:?set ATR_BACKUP_GPG_RECIPIENT to the backup key id or email}"
KEEP_DAYS="${ATR_BACKUP_KEEP_DAYS:-60}"
STAMP="$(date +%Y%m%d-%H%M)"
mkdir -p "$DEST"; chmod 700 "$DEST"

# 1. Database (custom format, includes audit log)
if command -v docker >/dev/null && docker compose -f "$(dirname "$0")/docker-compose.yml" ps db >/dev/null 2>&1; then
  docker compose -f "$(dirname "$0")/docker-compose.yml" exec -T db pg_dump -U atr -Fc atr
else
  pg_dump -Fc "${PGDATABASE:-atr}"
fi | gpg --batch --yes --trust-model always --encrypt --recipient "$RECIPIENT" -o "$DEST/atr-db-$STAMP.dump.gpg"

# 2. Image repository: originals never change, so a manifest + incremental tar is enough
find "$DATA_DIR/originals" -type f -printf '%P\n' | sort > "$DEST/originals-manifest-$STAMP.txt"
tar -C "$DATA_DIR" --listed-incremental="$DEST/originals.snar" -cf - originals \
  | gpg --batch --yes --trust-model always --encrypt --recipient "$RECIPIENT" -o "$DEST/atr-originals-$STAMP.tar.gpg"

# 3. Checksums of the backup files themselves
( cd "$DEST" && sha256sum atr-*-"$STAMP".* > "SHA256SUMS-$STAMP" )

# 4. Retention (originals tars are incremental: keep all of them; prune only DB dumps)
find "$DEST" -name 'atr-db-*.dump.gpg' -mtime +"$KEEP_DAYS" -delete
echo "Backup $STAMP done. Copy $DEST to the off-site / second location."
