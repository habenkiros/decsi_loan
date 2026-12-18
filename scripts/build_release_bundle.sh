#!/usr/bin/env bash
# Build an offline release bundle for a data centre without internet access.
#
# Run on a machine WITH internet (Seqela build box), from the repo root:
#   ./scripts/build_release_bundle.sh
#
# Output: release/decsi-loan-hub-<version>.tar.gz containing
#   - images.tar          all Docker images (app, backup, nginx, postgres)
#   - the source tree at <version> (git archive; no .env, keys, media or backups)
#   - VERSION
# On the DECSI server: unpack it, then run ./scripts/install_decsi.sh — the installer
# finds images.tar, loads it and starts without building or pulling anything.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

command -v docker >/dev/null || { echo "docker is required" >&2; exit 1; }
command -v git >/dev/null || { echo "git is required" >&2; exit 1; }

if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
  echo "Commit your changes first: the bundle is built from the committed tree." >&2
  exit 1
fi

VERSION="${APP_VERSION:-$(git rev-parse --short HEAD)}"
OUT="$ROOT/release"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$OUT" "$WORK/decsi_loan"

echo "Building images for $VERSION …"
APP_VERSION="$VERSION" DB_PASSWORD=build-only docker compose -f docker-compose.prod.yml build web backup
docker pull nginx:1.27-alpine
docker pull postgres:16

echo "Exporting source …"
git archive --format=tar HEAD | tar -x -C "$WORK/decsi_loan"
echo "$VERSION" > "$WORK/decsi_loan/VERSION"
# Never ship signing keys or local secrets, even if someone committed them by mistake.
rm -f "$WORK/decsi_loan/deploy/license/private_key.pem" "$WORK/decsi_loan/.env"

echo "Saving images (this takes a few minutes) …"
docker save \
  "decsi-loan-hub:$VERSION" \
  "decsi-loan-hub-backup:$VERSION" \
  nginx:1.27-alpine \
  postgres:16 \
  -o "$WORK/decsi_loan/images.tar"

BUNDLE="$OUT/decsi-loan-hub-$VERSION.tar.gz"
tar -C "$WORK" -czf "$BUNDLE" decsi_loan
sha256sum "$BUNDLE" > "$BUNDLE.sha256"
echo "Done: $BUNDLE"
echo "Checksum: $(cut -d' ' -f1 "$BUNDLE.sha256")"
