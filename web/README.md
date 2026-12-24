# Generic Web Publisher (`deploy/web`)

Application-independent container, Helm chart, and Cloudflare Tunnel release kit for publishing **Flutter Web**, **Expo Web**, **React Native Web**, or generic JS web apps onto a Kubernetes cluster managed by `k8s-ctl`.

## Contents
- `publish.sh`: Auto-detects the project framework (`flutter`, `expo`, `react-native`, or `web`), builds web assets, prepares `./dist`, renders app-specific Helm `Chart.yaml` / `values.yaml` / `package.yaml` into `.deploy-staging/` from `.env` + project metadata (`pubspec.yaml` or `package.json` / `app.json`), optionally rewrites SEO URLs and configures Firebase/AdSense, and invokes `k8s-ctl deploy` + `k8s-ctl expose`.
- `scripts/render_manifests.py`: Reads `pubspec.yaml` (Flutter) or `package.json` / `app.json` (Expo / React Native / Web) plus `.env` overrides (`APP_NAME`, `APP_DESCRIPTION`, `APP_FRAMEWORK`, `IMAGE_PROJECT`, `IMAGE_NAME`, `HELM_RELEASE`, `K8S_NAMESPACE`) so tracked chart templates stay completely app-independent.
- `scripts/configure_firebase_web.py`: Rewrites `dist/firebase-messaging-sw.js`, writes Option A nginx proxy rules for custom `FIREBASE_WEB_AUTH_DOMAIN`, and syncs Firebase Auth `authorizedDomains`.
- `scripts/ensure_ads.py`: Resolves explicit AdSense slot IDs or queries/creates Display ad units via AdSense Management API v2, writes `/ads.txt` + `/ads-config.json`, and injects `window.__WEB_ADS__` + `adsbygoogle.js` into `dist/index.html`.
- `Dockerfile` & `nginx.conf`: Serves the static web bundle over port `8080` with `/healthz`, SPA routing, immutable asset caching, no-cache service worker/entrypoint/ads headers, and raw `.gz` passthrough.
- `package.yaml` & `chart/`: Generic `k8s-ctl` & Helm templates rendered dynamically per app at deploy time.

## Setup
```bash
cp .env.example .env
# Edit WEB_URL (and optional PROJECT_DIR, APP_FRAMEWORK, WEB_BUILD_CMD, APP_NAME, K8S_NAMESPACE, ADSENSE_*, FIREBASE_WEB_*)
```

## Framework Env Forwarding
- **Flutter (`flutter`)**: Passes `ADSENSE_*` and `FIREBASE_WEB_*` as `--dart-define=...` to `flutter build web --release`.
- **Expo / React Native / JS Web (`expo`, `react-native`, `web`)**: Exports `ADSENSE_*` and `FIREBASE_WEB_*` as raw vars plus `EXPO_PUBLIC_*`, `REACT_APP_*`, and `VITE_*` prefixes during the build command (and `PUBLIC_URL` when `BASE_HREF != "/"`).

## Usage
```bash
# Validate rendered Helm chart, framework detection, ads config, and inspect resolved commands
./publish.sh --dry-run

# Build web assets, sync ./dist, inject config, build image, deploy Helm + Tunnel
./publish.sh

# Explicitly deploy an Expo or React Native Web project
./publish.sh --framework expo --project-dir /path/to/expo-app --url https://app.example.com

# Reuse existing build output, prepare ./dist only
./publish.sh --skip-build --build-only

# Cleanly undeploy Helm release and tunnel route
./publish.sh --undeploy
```
