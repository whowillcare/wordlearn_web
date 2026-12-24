---
name: deploy-web
description: >-
  Use this skill when building, validating, configuring AdSense or Firebase Web,
  deploying, or undeploying a Flutter Web, Expo Web, React Native Web, or JS web
  app to Kubernetes via `deploy/web/publish.sh` and `k8s-ctl`.
---

# Deploy Web Runbook

Publishes a static web release (`flutter`, `expo`, `react-native`, or `web`) to Kubernetes with Helm and Cloudflare Tunnel using `deploy/web/publish.sh`.

## Prerequisites

1. **Config file**: `deploy/web/.env` (copy from `deploy/web/.env.example`; never commit `.env`).
   - Required for live tunnel deploy: `WEB_URL` (real public hostname, not `*.example.com`).
   - Optional overrides: `PROJECT_DIR` (legacy alias `FLUTTER_PROJECT_DIR`), `APP_FRAMEWORK` (`auto | flutter | expo | react-native | web`), `WEB_BUILD_CMD`, `WEB_BUILD_DIR`, `APP_NAME`, `APP_DESCRIPTION`, `IMAGE_PROJECT`, `IMAGE_NAME`, `HELM_RELEASE`, `K8S_NAMESPACE`, `BASE_HREF`, `WEB_EXCLUDE_ASSETS`, `SEO_SOURCE_ORIGIN`, `SEO_SOURCE_EMAIL`.
2. **`k8s-ctl`**: Executable `bin/k8s-ctl` in sibling `../k8s` repo (or set `K8S_DIR` / `--k8s-dir`).
3. **Version file**: Untracked `VERSION` in the parent project root (or `WEB_VERSION_FILE`). `publish.sh` syncs it into `.deploy-staging/VERSION` for `k8s-ctl` and copies bumped versions back out.

## Framework Env Forwarding

- **`flutter`**: Forwards `ADSENSE_*` and `FIREBASE_WEB_*` as `--dart-define=...` to `flutter build web --release`.
- **`expo` / `react-native` / `web`**: Exports `ADSENSE_*` and `FIREBASE_WEB_*` both unprefixed and with `EXPO_PUBLIC_`, `REACT_APP_`, and `VITE_` prefixes during the build command (plus `PUBLIC_URL` when `BASE_HREF != "/"`).

## Standard Workflow

1. **Dry-run first** (renders `.deploy-staging/`, runs `helm lint`, validates Firebase & AdSense config, prints `k8s-ctl` commands):
   ```bash
   ./deploy/web/publish.sh --dry-run
   ```
2. **Full build & deploy**:
   ```bash
   ./deploy/web/publish.sh
   ```
3. **Target a different project/framework explicitly**:
   ```bash
   ./deploy/web/publish.sh --framework expo --project-dir /path/to/app --url https://app.example.com --dry-run
   ```
4. **Build/stage `dist/` only** (skip `k8s-ctl`):
   ```bash
   ./deploy/web/publish.sh --skip-build --build-only
   ```
5. **Undeploy Helm release and tunnel route**:
   ```bash
   ./deploy/web/publish.sh --undeploy
   ```

## Pipeline Stages

1. `scripts/render_manifests.py` derives app identity from `.env` + `pubspec.yaml` (Flutter) or `package.json` / `app.json` (Expo/RN/Web) and renders `chart/Chart.yaml`, `chart/values.yaml`, and `package.yaml` into `.deploy-staging/`.
2. Builds the web bundle and syncs it into `deploy/web/dist/` (applying `WEB_EXCLUDE_ASSETS`).
3. Rewrites canonical/sitemap/legal URLs if `SEO_SOURCE_ORIGIN` / `SEO_SOURCE_EMAIL` are set.
4. `scripts/configure_firebase_web.py` updates `dist/firebase-messaging-sw.js`, injects Option A nginx reverse proxy rules for custom `FIREBASE_WEB_AUTH_DOMAIN`, and syncs Firebase Auth `authorizedDomains`.
5. `scripts/ensure_ads.py` resolves AdSense slots (or falls back to Auto Ads), writes `/ads.txt` and `/ads-config.json`, and injects `window.__WEB_ADS__` + `adsbygoogle.js` into `dist/index.html`.
6. Invokes `k8s-ctl deploy` followed by `k8s-ctl expose`.

## Verification

- Script unit tests:
  ```bash
  python3 -m unittest discover -s deploy/web/scripts -p "test_*.py" -v
  ```
- Confirm `helm lint` passed during `--dry-run`.
- After live deploy, check `https://<hostname>/healthz`, `/ads.txt`, and `/ads-config.json` (if AdSense enabled).

## Troubleshooting

- **Missing build output**: Check `WEB_BUILD_DIR` (defaults: `build/web` for Flutter; `dist`/`web-build`/`build`/`out` for Expo/RN/Web).
- **No JS build command**: Set `WEB_BUILD_CMD` in `deploy/web/.env` (e.g., `npx expo export --platform web`).
- **AdSense API 403 on ad-unit create**: Google limits ad-unit creation to AdSense for Platforms; set explicit `ADSENSE_BANNER_SLOT` / `ADSENSE_DETAIL_SLOT` or rely on Auto Ads (do not pass `--strict-ads`).
- **Firebase Auth `--skip-build` warning**: `FIREBASE_WEB_*` compile-time overrides require rebuilding the JS bundle to update compiled code.
