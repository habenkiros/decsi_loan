# CreditNexa Field (Android app)

Collateral field visits for DECSI loan officers and engineers: site GPS, details, photos and notes,
captured fully offline and sent to CreditNexa when there is signal. It talks to the Field API
(`/field/api/v1/`, see `fieldapi/api.py`), which runs on the front (or on the Hub when
`CREDITNEXA_ROLE=all`).

## How staff use it

1. Install the APK (the link is on **Collateral → My field phones** in the Hub).
2. On **My field phones**, press **Pair a phone** and scan the QR code with the app (within 15 minutes).
3. **My field visits** lists the open collateral work; each item shows site GPS ✓/✗ and photos n/min,
   counting what is still on the phone.
4. Captures wait in the **Outbox** and are sent in order whenever there is signal (also every
   ~15 minutes in the background). Each shows: on phone → received → in CreditNexa / waiting for
   review / refused (with the reason).

## Build (no local Flutter needed)

Everything runs in the official Flutter image:

```bash
docker run --rm -v "$PWD":/app -w /app -u "$(id -u):$(id -g)" -e HOME=/tmp \
  ghcr.io/cirruslabs/flutter:stable sh -c "flutter pub get && flutter test"
```

Debug APK (installable for testing):

```bash
docker run --rm -v "$PWD":/app -w /app -u "$(id -u):$(id -g)" -e HOME=/tmp \
  ghcr.io/cirruslabs/flutter:stable flutter build apk --debug
```

Output: `build/app/outputs/flutter-apk/app-debug.apk`.

## Release signing

The release key belongs to DECSI/Seqela and is **never committed**. Create it once and keep it safe
(losing it means phones must uninstall the app to install a new version):

```bash
keytool -genkey -v -keystore android/creditnexa-field.jks -alias creditnexa-field \
  -keyalg RSA -keysize 4096 -validity 10000
```

Then create `android/key.properties` (also not committed):

```
storeFile=../creditnexa-field.jks
storePassword=…
keyAlias=creditnexa-field
keyPassword=…
```

Build: `flutter build apk --release --split-per-abi --target-platform android-arm,android-arm64`
(one APK per CPU type, each under 20 MB). For a test Hub on plain http (office LAN), build with
`CN_ALLOW_HTTP=1` in the environment; never publish that build to production. Without `key.properties` the release build uses the debug key,
which is only for testing.

## Publish an update

Raise `version:` in `pubspec.yaml` (the number after `+` must go up), build the release APK, then:

```bash
scripts/publish_release.sh "What changed"
```

It copies both APKs (arm64 for most phones, 32-bit for older ones) to `../field_app_dist/` with `latest.json`. That folder is mounted into the web
container (`docker-compose.prod.yml` and `docker-compose.front.yml`); copy it to the server that phones
reach (the front, or the single server). Phones see it under **Settings → Check for updates**.

## End-to-end test against a running Hub

```bash
CN_E2E_URL=http://localhost:8000/field/api/v1/ CN_E2E_KEY=<key> CN_E2E_PHOTO=/path/photo.jpg \
  flutter test test/e2e_test.dart
```

The key comes from **My field phones** for an officer with an open field visit; the photo must be a
JPEG over 512 KB so it is sent in pieces (the test drops the connection after the first piece).

## Translations

Strings are in `lib/src/l10n.dart` (English and Tigrinya). The Tigrinya text needs a check by a native
speaker before release; the app starts in English until the user picks ትግ in Settings.
