# Android Play Store Publisher

App-independent Flutter Android App Bundle (`.aab`), Play Console IAP SKU provisioning, AdMob Android ad-unit wiring, and Firestore VIP entitlement helper. All app-specific metadata lives inside the target Flutter project (under `store_metadata/google_play/` by default).

## Target Project Layout
```text
<flutter-project>/
  android/app/build.gradle.kts          # applicationId auto-detected when PLAY_PACKAGE_NAME is empty
  android/keystore.properties           # Release signing config (gitignored)
  store_metadata/google_play/
    en-US/                              # title.txt, short_description.txt, full_description.txt
    <locale>/                           # Optional additional locales
    images/                             # Shared icon.png (512x512), featureGraphic.png (1024x500),
      phoneScreenshots/                 #   and up to 8 phone screenshots (overridable per locale)
    products.json                       # Optional managed IAP / subscription catalog
```

## Contents
- `scripts/google_oauth_setup.py`: One-time PKCE OAuth helper authorizing a Google Cloud OAuth Client ID JSON (`client_secret_*.json`) across Play Console, AdMob, AdSense (Web), and Firestore/Firebase, plus `--branding` checklist output.
- `publish.sh`: Auto-discovers the target Flutter project (or uses `--project-dir` / `FLUTTER_PROJECT_DIR`), detects `applicationId`, validates `android/keystore.properties`, resolves AdMob IDs via `ensure_admob.py`, bumps `pubspec.yaml` version, runs `flutter analyze` + `flutter test`, builds `flutter build appbundle --release`, and uploads to Play Console.
- `scripts/play_publish.py`: Authenticates with `PLAY_SERVICE_ACCOUNT_JSON` or `GOOGLE_OAUTH_CLIENT_JSON` + `GOOGLE_OAUTH_REFRESH_TOKEN` and executes Play Publisher API v3 (`edits.insert -> edits.bundles.upload -> edits.tracks.update -> optional edits.listings/details/images/inappproducts -> edits.validate/commit`).
- `scripts/ensure_admob.py`: Resolves `ADMOB_ANDROID_APP_ID` and `ADMOB_ANDROID_{BANNER,INTERSTITIAL,REWARDED}_UNIT_ID` from `.env` or AdMob REST API v1beta (`list` / `create`, with HTTP `403` fallback), passing them to Gradle `manifestPlaceholders` and Flutter `--dart-define`.
- `scripts/manage_vip.py`: CLI to grant, revoke, or inspect backend VIP entitlements (`vip_entitlement`) in Firestore `prod_users` / `dev_users` using `FIREBASE_SERVICE_ACCOUNT_JSON` or unified OAuth credentials.

## Quick OAuth & Firebase Setup
```bash
# 1. Check Firebase project config (.firebaserc, firebase.json, google-services.json, CLI login)
python3 deploy/android/scripts/google_oauth_setup.py --firebase-check-only

# 2. Authorize one Desktop OAuth Client JSON across Play, AdMob, AdSense, and Firebase
python3 deploy/android/scripts/google_oauth_setup.py \
  --client-json /path/to/client_secret.json \
  --profile all \
  --write-web-env
```

## Prerequisites
1. **Signing Config**: `android/keystore.properties` (and its referenced `.jks`/`.keystore` file) inside the target Flutter project.
2. **Play Console App Shell**: Google Play Developer API v3 cannot create brand-new public apps from scratch — create the app once in Play Console and upload the very first `.aab` manually to **Internal testing**.
3. **Environment File**:
   ```bash
   cp deploy/android/.env.example deploy/android/.env
   ```

## Usage
```bash
# Preview resolved target project, package name, metadata, AdMob, and signing config
./deploy/android/publish.sh --dry-run

# Point at a different Flutter project explicitly
./deploy/android/publish.sh --project-dir /path/to/other_app --dry-run

# Build a signed release AAB locally without uploading
./deploy/android/publish.sh --build-only --bump none

# Create/sync Play Console IAP SKUs only (no AAB upload)
./deploy/android/publish.sh --products-only

# Build & publish a draft release + sync listings, images & IAP products
./deploy/android/publish.sh --track internal --status draft --sync-metadata --sync-products
```
