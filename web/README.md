# Generic Flutter Web Publisher (`deploy/web`)

Application-independent container, Helm chart, and Cloudflare Tunnel release kit for publishing any Flutter Web app onto a Kubernetes cluster managed by `k8s-ctl`.

## Contents
- `publish.sh`: Builds `flutter build web --release`, prepares `./dist`, renders app-specific Helm `Chart.yaml` / `values.yaml` / `package.yaml` into `.deploy-staging/` from `.env` + parent `pubspec.yaml`, optionally rewrites SEO URLs and configures Firebase/AdSense, and invokes `k8s-ctl deploy` + `k8s-ctl expose`.
- `scripts/render_manifests.py`: Reads parent `pubspec.yaml` (`name`, `description`, `version`) and `.env` overrides (`APP_NAME`, `APP_DESCRIPTION`, `IMAGE_PROJECT`, `IMAGE_NAME`, `HELM_RELEASE`, `K8S_NAMESPACE`) so tracked chart templates stay completely app-independent.
- `scripts/configure_firebase_web.py`: Rewrites `dist/firebase-messaging-sw.js`, writes Option A nginx proxy rules for custom `FIREBASE_WEB_AUTH_DOMAIN`, and syncs Firebase Auth `authorizedDomains`.
- `scripts/ensure_ads.py`: Resolves explicit AdSense slot IDs or queries/creates Display ad units via AdSense Management API v2, writes `/ads.txt` + `/ads-config.json`, and injects `window.__WEB_ADS__` + `adsbygoogle.js` into `dist/index.html`.
- `Dockerfile` & `nginx.conf`: Serves the Flutter Web bundle over port `8080` with `/healthz`, SPA routing, immutable asset caching, no-cache service worker/entrypoint/ads headers, and raw `.gz` passthrough.
- `package.yaml` & `chart/`: Generic `k8s-ctl` & Helm templates rendered dynamically per app at deploy time.

## Setup
```bash
cp .env.example .env
# Edit WEB_URL (and optional APP_NAME, K8S_NAMESPACE, ADSENSE_*, FIREBASE_WEB_*)
```

## Usage
```bash
# Validate rendered Helm chart, ads config, and inspect resolved commands
./publish.sh --dry-run

# Build Flutter web, sync ./dist, inject config, build image, deploy Helm + Tunnel
./publish.sh

# Reuse existing build/web, prepare ./dist only
./publish.sh --skip-flutter-build --build-only

# Cleanly undeploy Helm release and tunnel route
./publish.sh --undeploy
```
