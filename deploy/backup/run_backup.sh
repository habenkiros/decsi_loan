#!/usr/bin/env bash
# DECSI Loan Hub — nightly backup (database + media).
# Designed to run inside the `backup` Compose service, or from the host via cron.
set -euo pipefail

STAMP="$(date +%Y%m%d_%H%M%S)"
BACKUP_DIR="${BACKUP_DIR:-/backups}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"
DB_HOST="${DB_HOST:-db}"
DB_PORT="${DB_PORT:-5432}"
DB_NAME="${DB_NAME:-decsiloandb}"
DB_USER="${DB_USER:-decsiloandbuser}"
DB_PASSWORD="${DB_PASSWORD:-decsiloandbpassword}"
MEDIA_PATH="${MEDIA_PATH:-/app/media}"

mkdir -p "$BACKUP_DIR"
# Archives hold the whole customer database: readable by the owner (root) only.
umask 077
WORK="$BACKUP_DIR/.work_$STAMP"
mkdir -p "$WORK"
trap 'rm -rf "$WORK"' EXIT

echo "[$(date -Iseconds)] Starting DECSI backup → $BACKUP_DIR"

export PGPASSWORD="$DB_PASSWORD"
pg_dump \
  -h "$DB_HOST" \
  -p "$DB_PORT" \
  -U "$DB_USER" \
  -d "$DB_NAME" \
  --no-owner \
  --no-acl \
  -F c \
  -f "$WORK/database.dump"

pg_dump \
  -h "$DB_HOST" \
  -p "$DB_PORT" \
  -U "$DB_USER" \
  -d "$DB_NAME" \
  --no-owner \
  --no-acl \
  -f "$WORK/database.sql"

if [[ -d "$MEDIA_PATH" ]]; then
  tar -czf "$WORK/media.tar.gz" -C "$(dirname "$MEDIA_PATH")" "$(basename "$MEDIA_PATH")"
else
  echo "[$(date -Iseconds)] WARN: media path missing ($MEDIA_PATH) — DB-only backup"
fi

# Check the dump can be read back before trusting it.
pg_restore --list "$WORK/database.dump" > /dev/null

ARCHIVE="$BACKUP_DIR/decsi_backup_${STAMP}.tar.gz"
# Write under a temporary name so a half-written file never looks like a backup.
tar -czf "$ARCHIVE.partial" -C "$WORK" .
tar -tzf "$ARCHIVE.partial" > /dev/null
mv "$ARCHIVE.partial" "$ARCHIVE"
sha256sum "$ARCHIVE" | sed "s|$BACKUP_DIR/||" > "$ARCHIVE.sha256"
echo "[$(date -Iseconds)] Wrote $ARCHIVE ($(du -h "$ARCHIVE" | awk '{print $1}'))"

# Optional second copy (another disk, NAS or mounted share).
OFFSITE_DIR="${BACKUP_OFFSITE_DIR:-}"
if [[ -n "$OFFSITE_DIR" ]]; then
  mkdir -p "$OFFSITE_DIR"
  cp "$ARCHIVE" "$OFFSITE_DIR/$(basename "$ARCHIVE").partial"
  mv "$OFFSITE_DIR/$(basename "$ARCHIVE").partial" "$OFFSITE_DIR/$(basename "$ARCHIVE")"
  cp "$ARCHIVE.sha256" "$OFFSITE_DIR/"
  (cd "$OFFSITE_DIR" && sha256sum -c "$(basename "$ARCHIVE").sha256" > /dev/null)
  echo "[$(date -Iseconds)] Copied to $OFFSITE_DIR (checksum OK)"
fi

# Drop archives older than retention (whole days).
for dir in "$BACKUP_DIR" ${OFFSITE_DIR:+"$OFFSITE_DIR"}; do
  find "$dir" -maxdepth 1 -type f \( -name 'decsi_backup_*.tar.gz' -o -name 'decsi_backup_*.tar.gz.sha256' \) \
    -mtime "+${RETENTION_DAYS}" -print -delete || true
  rm -f "$dir"/decsi_backup_*.partial
done

echo "[$(date -Iseconds)] Backup finished (retention ${RETENTION_DAYS} days)."
