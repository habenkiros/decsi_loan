#!/usr/bin/env bash
# DECSI Loan Hub — restore a nightly backup into the running Compose stack.
#
#   deploy/backup/restore_backup.sh backups/decsi_backup_YYYYMMDD_HHMMSS.tar.gz
#   COMPOSE_FILE=docker-compose.prod.yml deploy/backup/restore_backup.sh <archive>
#
# Replaces the current database and uploaded files with the backup's contents.
# Run from the project folder on the server. Asks before changing anything.
set -euo pipefail

ARCHIVE="${1:-}"
if [[ -z "$ARCHIVE" || ! -f "$ARCHIVE" ]]; then
  echo "Usage: $0 <path to decsi_backup_*.tar.gz>" >&2
  exit 2
fi

COMPOSE=(docker compose)
if [[ -n "${COMPOSE_FILE:-}" ]]; then
  COMPOSE+=(-f "$COMPOSE_FILE")
fi

if [[ -f "$ARCHIVE.sha256" ]]; then
  echo "Checking checksum…"
  (cd "$(dirname "$ARCHIVE")" && sha256sum -c "$(basename "$ARCHIVE").sha256")
else
  echo "No .sha256 file next to the archive; skipping checksum check."
fi

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
tar -xzf "$ARCHIVE" -C "$WORK"
for part in database.dump; do
  [[ -f "$WORK/$part" ]] || { echo "Archive has no $part" >&2; exit 1; }
done

DB_USER="$("${COMPOSE[@]}" exec -T db printenv POSTGRES_USER)"
DB_NAME="$("${COMPOSE[@]}" exec -T db printenv POSTGRES_DB)"

echo
echo "This will REPLACE the database '$DB_NAME' and all uploaded files"
echo "with the contents of $(basename "$ARCHIVE")."
if [[ "${RESTORE_YES:-}" != "1" ]]; then
  read -r -p "Type RESTORE to continue: " answer
  [[ "$answer" == "RESTORE" ]] || { echo "Cancelled."; exit 1; }
fi

APP_SERVICES=()
for svc in web ops-tick sla-tick; do
  if "${COMPOSE[@]}" ps --services --status running | grep -qx "$svc"; then
    APP_SERVICES+=("$svc")
  fi
done
if (( ${#APP_SERVICES[@]} )); then
  echo "Stopping ${APP_SERVICES[*]} during the restore…"
  "${COMPOSE[@]}" stop "${APP_SERVICES[@]}"
fi

echo "Restoring database…"
"${COMPOSE[@]}" exec -T db pg_restore -U "$DB_USER" -d "$DB_NAME" \
  --clean --if-exists --no-owner --no-acl --single-transaction < "$WORK/database.dump"

if [[ -f "$WORK/media.tar.gz" ]]; then
  echo "Restoring uploaded files…"
  "${COMPOSE[@]}" run --rm --no-deps -T -v "$WORK:/restore:ro" web \
    sh -c 'find /app/media -mindepth 1 -delete && tar -xzf /restore/media.tar.gz -C /app && chown -R 1000:1000 /app/media'
else
  echo "Archive has no media.tar.gz; uploaded files left as they are."
fi

if (( ${#APP_SERVICES[@]} )); then
  echo "Starting ${APP_SERVICES[*]}…"
  "${COMPOSE[@]}" start "${APP_SERVICES[@]}"
fi
echo "Restore finished from $(basename "$ARCHIVE")."
