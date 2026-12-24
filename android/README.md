# Android Play Store Publisher

App-independent Android App Bundle (`.aab`), Play Console IAP SKU provisioning, AdMob Android ad-unit wiring, and Firestore VIP entitlement helper for **Flutter**, **React Native (bare)**, and **Expo** projects. All app-specific metadata lives inside the target project (under `store_metadata/google_play/` by default).

## Target Project Layout
```text
<project-root>/
  pubspec.yaml | package.json (+ app.json)
  android/app/build.gradle(.kts)        # applicationId, versionName, versionCode
  android/keystore.properties           # Flutter/RN signing config (gitignored), OR
  android/gradle.properties             # RN MYAPP_UPLOAD_STORE_FILE / UPLOAD_STORE_FILE
  store_metadata/google_play/
    en-US/                              # title.txt, short_description.txt, full_description.txt
    <locale>/                           # Optional additional locales
    images/                             # icon.png (512x512), featureGraphic.png (1024x500),
      phoneScreenshots/                 #   phone & tablet screenshots
      sevenInchScreenshots/
      tenInchScreenshots/
    products.json                       # Optional managed IAP / subscription catalog
```

## Contents
- `scripts/setup_wizard.py`: End-to-end build-to-publish onboarding & readiness auditor (`doctor`, `init-env`, `init-keystore`, `init-metadata`, `enable-apis`, `run`).
- `scripts/android_project.py`: Detects framework (`flutter`, `react-native`, `expo`), `applicationId`, version, and signing config; bumps `pubspec.yaml` (Flutter) or `android/app/build.gradle(.kts)` + `app.json` / `package.json` (RN/Expo).
- `scripts/google_oauth_setup.py`: One-time PKCE OAuth helper authorizing a Google Cloud **Desktop app** (or Web) OAuth Client ID JSON (`client_secret_*.json`) across Play Console, AdMob, AdSense (Web), and Firestore/Firebase, plus `--branding` checklist output.
- `publish.sh`: Auto-discovers the target project (or uses `--project-dir` / `PROJECT_DIR` / `FLUTTER_PROJECT_DIR`), detects framework & `applicationId`, validates signing, resolves AdMob IDs via `ensure_admob.py`, bumps version, runs checks, builds a signed `.aab` (`flutter build appbundle --release` or `./gradlew bundleRelease`), and uploads to Play Console. Supports `--doctor` and `--setup`.
- `scripts/play_publish.py`: Authenticates with `PLAY_SERVICE_ACCOUNT_JSON` or `GOOGLE_OAUTH_CLIENT_JSON` + `GOOGLE_OAUTH_REFRESH_TOKEN` and executes Play Publisher API v3 (`edits.insert -> edits.bundles.upload -> edits.tracks.update -> optional edits.listings/details/images/inappproducts -> edits.validate/commit`).
- `scripts/ensure_admob.py`: Resolves `ADMOB_ANDROID_APP_ID` and `ADMOB_ANDROID_{BANNER,INTERSTITIAL,REWARDED}_UNIT_ID` from `.env` or AdMob REST API v1beta (`list` / `create`, with HTTP `403` fallback), passing them via Gradle env/placeholders and `--dart-define` (Flutter) or `EXPO_PUBLIC_*` (RN/Expo).
- `scripts/sync_firebase_sha.py`: Registers upload/signing SHA-1 & SHA-256 fingerprints with Firebase Android apps and refreshes `google-services.json`.
- `scripts/manage_vip.py`: CLI to grant, revoke, or inspect backend VIP entitlements (`vip_entitlement`) in Firestore `prod_users` / `dev_users` using `FIREBASE_SERVICE_ACCOUNT_JSON` or unified OAuth credentials.

## First-Time Build-to-Publish Setup
```bash
# 1. Check readiness (project, JDK/keytool, signing, .gitignore, .env, OAuth/SA, Firebase, metadata)
./deploy/android/publish.sh --doctor

# 2. Guided onboarding: creates .env, scaffolds metadata, offers keystore generation, prints API links
./deploy/android/publish.sh --setup

# Individual wizard helpers (all idempotent)
python3 deploy/android/scripts/setup_wizard.py init-env
python3 deploy/android/scripts/setup_wizard.py init-keystore
python3 deploy/android/scripts/setup_wizard.py init-metadata
python3 deploy/android/scripts/setup_wizard.py enable-apis --apply
```

## Quick OAuth & Firebase Setup
> **Important (`client_secret` missing from downloaded JSON?):**
> Google **Android** and **iOS** OAuth Client IDs never include a `client_secret` (they are for in-app Sign-In only).
> For this CLI toolkit, create an OAuth Client ID with **Application type: Desktop app** in Google Cloud Console and **download the JSON immediately** (or click **+ Add secret** on an existing Web/Desktop client, or pass `--client-secret <secret>`).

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
1. **Signing Config**: `android/keystore.properties` (with `storeFile=`), OR for React Native/Expo `MYAPP_UPLOAD_STORE_FILE` / `UPLOAD_STORE_FILE` / `RELEASE_STORE_FILE` in `android/gradle.properties` or `~/.gradle/gradle.properties`.
2. **Expo Managed Apps**: Run `npx expo prebuild --platform android` before building via Gradle, or override `ANDROID_BUILD_CMD` (e.g., EAS local build).
3. **Play Console App Shell**: Google Play Developer API v3 cannot create brand-new public apps from scratch — create the app once in Play Console and upload the very first `.aab` manually to **Internal testing**.
4. **Environment File**:
   ```bash
   cp deploy/android/.env.example deploy/android/.env
   ```

## Usage
```bash
# Preview resolved target project, framework, package name, metadata, AdMob, and signing config
./deploy/android/publish.sh --dry-run

# Point at a React Native or Expo project explicitly
./deploy/android/publish.sh --framework react-native --project-dir /path/to/rn_app --dry-run

# Build a signed release AAB locally without uploading
./deploy/android/publish.sh --build-only --bump none

# Create/sync Play Console IAP SKUs only (no AAB upload)
./deploy/android/publish.sh --products-only

# Build & publish a draft release + sync listings, images & IAP products
./deploy/android/publish.sh --track internal --status draft --sync-metadata --sync-products
```
