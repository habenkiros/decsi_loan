#!/usr/bin/env bash
# Deploy the DECSI Loan Hub on this server: update the code, back up, rebuild, migrate,
# and wait until the app reports healthy.
#
# Run by the GitHub Actions self-hosted runner after the tests pass (see
# docs/deployment/github_auto_deploy.md), or by hand from the project folder:
#
#   scripts/deploy_server.sh              # deploy the newest commit on origin/main
#   scripts/deploy_server.sh <commit>     # deploy that commit (must be on origin/main)
#
# Settings (environment variables, all optional):
#   DEPLOY_BRANCH        branch to deploy (default main)
#   DEPLOY_SKIP_BACKUP   1 = skip the backup before the update (not recommended)
#   DEPLOY_HEALTH_WAIT   seconds to wait for web to become healthy (default 300)
#
# The server's .env, backups and database volume are never changed, apart from the
# database migrations of the new version. A deploy refuses to run if tracked files on
# the server were edited by hand, so local changes are never thrown away.

set -euo pipefail

cd "$(dirname "$(readlink -f "$0")")/.."
PROJECT_DIR="$(pwd)"
COMPOSE=(docker compose -f docker-compose.prod.yml)
BRANCH="${DEPLOY_BRANCH:-main}"
HEALTH_WAIT="${DEPLOY_HEALTH_WAIT:-300}"
STATE_FILE="$PROJECT_DIR/.last_deployed"

log() { printf '[deploy %s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"; }
fail() { log "FAILED: $*"; exit 1; }

# One deploy at a time (a second push while one runs waits here). Stage 2 inherits
# the lock on fd 9 from stage 1, so it must not open the file again.
if [ "${DEPLOY_STAGE:-}" != "2" ]; then
  exec 9>"$PROJECT_DIR/.deploy.lock"
  flock 9
fi

# ---- Stage 1: update the code, then re-run the new copy of this script. ----
if [ "${DEPLOY_STAGE:-}" != "2" ]; then
  [ -f .env ] || fail "No .env in $PROJECT_DIR. Set up the server first (deploy/PRODUCTION.md)."
  if ! git diff --quiet || ! git diff --cached --quiet; then
    git status --short --untracked-files=no
    fail "Files tracked by git were edited on the server. Commit them in the repo or undo them (git stash), then deploy again."
  fi

  PREVIOUS="$(git rev-parse HEAD)"
  log "Fetching origin/$BRANCH"
  git fetch --quiet origin "$BRANCH"
  TARGET="${1:-origin/$BRANCH}"
  TARGET_SHA="$(git rev-parse --verify --quiet "$TARGET^{commit}")" || fail "Unknown commit: $TARGET"
  git merge-base --is-ancestor "$TARGET_SHA" "origin/$BRANCH" \
    || fail "$TARGET is not on origin/$BRANCH; only commits pushed to $BRANCH are deployed."

  if [ "$(git rev-parse --abbrev-ref HEAD)" != "$BRANCH" ]; then
    git checkout --quiet "$BRANCH"
  fi
  if ! git merge-base --is-ancestor HEAD "$TARGET_SHA"; then
    fail "The server has commits that are not in $TARGET. Check 'git log origin/$BRANCH..HEAD' on the server."
  fi
  git merge --ff-only --quiet "$TARGET_SHA"
  log "Code: $(git rev-parse --short "$PREVIOUS") -> $(git rev-parse --short HEAD)"

  # The update may have changed this script: run the new one for the rest.
  # flock is held by fd 9, which the new copy inherits.
  DEPLOY_STAGE=2 DEPLOY_PREVIOUS="$PREVIOUS" exec "$PROJECT_DIR/scripts/deploy_server.sh"
fi

# ---- Stage 2: back up, rebuild, migrate, health check. ----
PREVIOUS="${DEPLOY_PREVIOUS:-}"
VERSION="$(git rev-parse --short HEAD)"
export APP_VERSION="$VERSION"

if [ "${DEPLOY_SKIP_BACKUP:-0}" != "1" ] && [ -n "$("${COMPOSE[@]}" ps -q db 2>/dev/null)" ]; then
  log "Backing up the database and uploads before the update"
  "${COMPOSE[@]}" run --rm backup /scripts/run_backup.sh || fail "Backup failed; nothing was changed. Fix the backup, then deploy again."
else
  log "Backup skipped (DEPLOY_SKIP_BACKUP=1 or the database is not running yet)"
fi

log "Building and starting version $VERSION"
"${COMPOSE[@]}" up -d --build --remove-orphans

log "Applying database migrations"
"${COMPOSE[@]}" exec -T web python manage.py migrate --noinput

log "Waiting up to ${HEALTH_WAIT}s for the web service to report healthy"
web_id="$("${COMPOSE[@]}" ps -q web)"
deadline=$(( $(date +%s) + HEALTH_WAIT ))
status=""
while [ "$(date +%s)" -lt "$deadline" ]; do
  status="$(docker inspect --format '{{.State.Health.Status}}' "$web_id" 2>/dev/null || echo missing)"
  [ "$status" = "healthy" ] && break
  sleep 5
done

if [ "$status" != "healthy" ]; then
  "${COMPOSE[@]}" ps
  "${COMPOSE[@]}" logs --tail 80 web || true
  if [ -n "$PREVIOUS" ]; then
    log "To go back to the previous version:"
    log "  APP_VERSION=$(git rev-parse --short "$PREVIOUS") docker compose -f docker-compose.prod.yml up -d --no-build web ops-tick"
    log "  (if this update changed the database, also restore the backup taken just before it)"
  fi
  fail "web is '$status', not healthy, after ${HEALTH_WAIT}s"
fi

printf '%s %s\n' "$(git rev-parse HEAD)" "$(date -Iseconds)" > "$STATE_FILE"
# Drop untagged leftovers of earlier builds so old layers do not fill the disk.
docker image prune -f >/dev/null 2>&1 || true
log "Deployed $VERSION: web is healthy"
