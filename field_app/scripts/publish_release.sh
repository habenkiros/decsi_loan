#!/bin/sh
# Copy a built APK to ../field_app_dist/ with latest.json, for the Hub/front to offer as an update.
# Usage: scripts/publish_release.sh build/app/outputs/flutter-apk/app-release.apk ["release notes"]
set -eu
APK="$1"
NOTES="${2:-}"
cd "$(dirname "$0")/.."
VERSION_LINE=$(grep '^version:' pubspec.yaml | awk '{print $2}')
NAME="${VERSION_LINE%%+*}"
CODE="${VERSION_LINE##*+}"
DIST=../field_app_dist
mkdir -p "$DIST"
FILE="creditnexa-field-$NAME.apk"
cp "$APK" "$DIST/$FILE"
SHA=$(sha256sum "$DIST/$FILE" | awk '{print $1}')
python3 - "$DIST/latest.json" "$CODE" "$NAME" "$FILE" "$SHA" "$NOTES" <<'PY'
import json, sys
path, code, name, file, sha, notes = sys.argv[1:]
json.dump({'version_code': int(code), 'version_name': name, 'file': file, 'sha256': sha, 'notes': notes},
          open(path, 'w'), indent=2)
PY
echo "Published $FILE (version $NAME, code $CODE) to $DIST"
