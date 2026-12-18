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
  echo "Note: uncommitted changes are NOT included; the bundle is built from the last commit." >&2
fi

VERSION="${APP_VERSION:-$(git rev-parse --short HEAD)}"
OUT="$ROOT/release"
mkdir -p "$OUT"
WORK="$(mktemp -d "$OUT/.build.XXXXXX")"   # on disk: the images are several GB
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/decsi_loan"

echo "Exporting source of commit $VERSION …"
git archive --format=tar HEAD | tar -x -C "$WORK/decsi_loan"
echo "$VERSION" > "$WORK/decsi_loan/VERSION"
# Never ship signing keys or local secrets, even if someone committed them by mistake.
rm -f "$WORK/decsi_loan/deploy/license/private_key.pem" "$WORK/decsi_loan/.env"
# Ship only what DECSI needs. presentation/ and most of docs/ are Seqela sales and contract
# material (proposals to other banks, pricing, internal assessments): never in the bundle.
rm -rf "$WORK/decsi_loan/presentation" "$WORK/decsi_loan/agent-transcripts" \
  "$WORK/decsi_loan/.cursor" "$WORK/decsi_loan/.claude" "$WORK/decsi_loan/.github"
(
  cd "$WORK/decsi_loan/docs"
  for f in * .[!.]*; do
    [[ -e "$f" ]] || continue
    case "$f" in
      user_manual|deployment|migration_templates|migration_templates.zip|INSA_SECURITY_CLEARANCE_CHECKLIST.md|"customer API.txt") ;;
      *) rm -rf -- "$f" ;;
    esac
  done
  rm -f deployment/DEDEbit_LICENSE_KEY_7DAY.txt
)

echo "Building images for $VERSION from the exported source …"
(cd "$WORK/decsi_loan" && APP_VERSION="$VERSION" DB_PASSWORD=build-only \
  docker compose -p decsi-release-build -f docker-compose.prod.yml build web backup)
docker pull nginx:1.27-alpine
docker pull postgres:16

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
