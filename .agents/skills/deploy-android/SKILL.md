---
name: deploy-android
description: >-
  Use this skill when building signed Android App Bundles (.aab), bumping app
  versions, configuring AdMob/OAuth/Firebase SHA fingerprints, syncing Play Store
  metadata/screenshots/IAP products, or publishing Flutter, React Native, or Expo
  apps to Google Play Console via `deploy/android/publish.sh`.
---

# Deploy Android Runbook

Builds a signed release `.aab` and publishes it to Google Play Console for **Flutter**, **React Native (bare)**, and **Expo** projects using `deploy/android/publish.sh`.

## Prerequisites

1. **Config file**: `deploy/android/.env` (copy from `deploy/android/.env.example`; never commit `.env`).
   - Key options: `PROJECT_DIR` (legacy alias `FLUTTER_PROJECT_DIR`), `APP_FRAMEWORK` (`auto | flutter | react-native | expo`), `PLAY_PACKAGE_NAME`, `PLAY_TRACK`, `PLAY_RELEASE_STATUS`, `VERSION_BUMP`, `PLAY_SYNC_METADATA`, `PLAY_SYNC_IMAGES`, `PLAY_SYNC_PRODUCTS`, `PLAY_CONTACT_EMAIL`, `ANDROID_TEST_CMD`, `ANDROID_BUILD_CMD`, `ANDROID_AAB_PATH`.
2. **Release signing** (validated by `scripts/android_project.py verify-signing`):
   - `android/keystore.properties` defining `storeFile=` (Flutter or RN), **or**
   - For RN/Expo: `MYAPP_UPLOAD_STORE_FILE` / `UPLOAD_STORE_FILE` / `RELEASE_STORE_FILE` in `android/gradle.properties` or `~/.gradle/gradle.properties`.
3. **Play API credentials**: Either `PLAY_SERVICE_ACCOUNT_JSON` or unified OAuth (`GOOGLE_OAUTH_CLIENT_JSON` + `GOOGLE_OAUTH_REFRESH_TOKEN`).
4. **Expo managed projects**: Run `npx expo prebuild --platform android` before building with Gradle, or set `ANDROID_BUILD_CMD` (e.g., EAS local build).
5. **First Play Console upload**: Play Developer API v3 cannot create brand-new apps — create the app shell in Play Console and upload the very first `.aab` manually to **Internal testing**.

## One-Time Setup, Doctor, Auth, Firebase & VIP Helpers

```bash
# 1. Audit readiness from fresh build to Play publish
./deploy/android/publish.sh --doctor

# 2. Run guided onboarding (creates .env, metadata, optional upload keystore, prints API links)
./deploy/android/publish.sh --setup

# Individual wizard subcommands
python3 deploy/android/scripts/setup_wizard.py init-env
python3 deploy/android/scripts/setup_wizard.py init-keystore
python3 deploy/android/scripts/setup_wizard.py init-metadata
python3 deploy/android/scripts/setup_wizard.py enable-apis --apply

# Check Firebase config & CLI login
python3 deploy/android/scripts/google_oauth_setup.py --firebase-check-only

# Authorize Desktop app OAuth Client JSON across Play, AdMob, AdSense, and Firebase
python3 deploy/android/scripts/google_oauth_setup.py \
  --client-json /path/to/client_secret.json --profile all --write-web-env

# Register upload/signing SHA-1 & SHA-256 with Firebase and refresh google-services.json
python3 deploy/android/scripts/sync_firebase_sha.py --help

# Manage server-side VIP entitlements in Firestore
python3 deploy/android/scripts/manage_vip.py --help
```

## Standard Workflow

1. **Dry-run first** (verifies framework, `applicationId`, version, signing, metadata paths, AdMob config):
   ```bash
   ./deploy/android/publish.sh --dry-run
   ```
2. **Build signed AAB locally only**:
   ```bash
   ./deploy/android/publish.sh --build-only --bump none
   ```
3. **Sync IAP products only** (no AAB build/upload):
   ```bash
   ./deploy/android/publish.sh --products-only
   ```
4. **Validate Play Console edit without committing**:
   ```bash
   ./deploy/android/publish.sh --skip-build --validate-only
   ```
5. **Publish draft release with metadata, images & IAP SKUs**:
   ```bash
   ./deploy/android/publish.sh --track internal --status draft --sync-metadata --sync-products
   ```

## Verification

- Script unit tests:
  ```bash
  python3 -m unittest discover -s deploy/android/scripts -p "test_*.py" -v
  ```
- Confirm `--dry-run` reports the expected `Framework`, `Package Name`, `Keystore Cfg`, `Test Cmd`, and `Build Cmd`.

## Troubleshooting

- **OAuth JSON missing `client_secret` (only `client_id`)**: Either the downloaded client is an **Android**/**iOS** OAuth client (Google omits secrets for mobile clients) or it was re-downloaded after initial creation. Create a **Desktop app** OAuth 2.0 Client ID and download the JSON immediately, or click **+ Add secret** on the client and re-download (or pass `--client-secret <secret>`).
- **HTTP 403 "this app does not have a contact email"**: Set `PLAY_CONTACT_EMAIL` in `deploy/android/.env` (Play Publisher API uses `PATCH` on `edits.details`).
- **HTTP 404 package not found**: The app shell does not exist in Play Console yet; create it manually and upload the first `.aab` once.
- **HTTP 409 SHA already exists in Firebase**: That keystore SHA-1 is already registered in another GCP/Firebase project — generate a dedicated upload keystore per app.
- **HTTP 503 transient Play API error**: `scripts/play_publish.py` retries automatically with bounded exponential backoff.
- **Expo missing `android/` dir**: Run `npx expo prebuild --platform android` or set `ANDROID_BUILD_CMD` and `ANDROID_AAB_PATH`.
