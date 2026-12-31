#!/bin/sh
# Copy the release APKs to ../field_app_dist/ with latest.json, for the Hub/front to offer.
# Build first:  flutter build apk --release --split-per-abi --target-platform android-arm,android-arm64
# Usage:        scripts/publish_release.sh ["release notes"]
# Two files: arm64 (most phones) and a 32-bit one for older/"Go" phones; each stays under 20 MB.
set -eu
NOTES="${1:-}"
cd "$(dirname "$0")/.."
OUT=build/app/outputs/flutter-apk
VERSION_LINE=$(grep '^version:' pubspec.yaml | awk '{print $2}')
NAME="${VERSION_LINE%%+*}"
CODE="${VERSION_LINE##*+}"
DIST=../field_app_dist
mkdir -p "$DIST"
F64="creditnexa-field-$NAME-arm64.apk"
F32="creditnexa-field-$NAME-arm32.apk"
cp "$OUT/app-arm64-v8a-release.apk" "$DIST/$F64"
cp "$OUT/app-armeabi-v7a-release.apk" "$DIST/$F32"
python3 - "$DIST" "$CODE" "$NAME" "$F64" "$F32" "$NOTES" <<'PY'
import hashlib, json, os, sys
dist, code, name, f64, f32, notes = sys.argv[1:]
sha = lambda f: hashlib.sha256(open(os.path.join(dist, f), 'rb').read()).hexdigest()
json.dump({'version_code': int(code), 'version_name': name, 'notes': notes,
           'file': f64, 'sha256': sha(f64), 'file_arm32': f32, 'sha256_arm32': sha(f32)},
          open(os.path.join(dist, 'latest.json'), 'w'), indent=2)
PY
ls -l "$DIST/$F64" "$DIST/$F32"
echo "Published version $NAME (code $CODE) to $DIST"
