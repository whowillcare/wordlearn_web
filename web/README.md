# WordLearn Web Publisher (`wordlearn_web`)

Container, Helm chart, and Cloudflare Tunnel release kit for publishing the WordLearn Flutter Web build onto a Kubernetes cluster managed by `k8s-ctl` (from `../k8s`).

## Contents
- `publish.sh`: Builds `flutter build web --release`, prepares `./dist` (excluding the native SQLite `dictionary.db`), rewrites SEO/sitemap URLs to `WEB_URL`, provisions Google AdSense config/slots via `scripts/ensure_ads.py`, and invokes `k8s-ctl deploy` + `k8s-ctl expose`.
- `scripts/ensure_ads.py`: Resolves explicit AdSense slot IDs or queries/creates Display ad units via AdSense Management API v2 (`https://adsense.googleapis.com/v2`), writes `/ads.txt` + `/ads-config.json`, and injects `window.__WORDLEARN_ADS__` + `adsbygoogle.js` into `dist/index.html`.
- `Dockerfile` & `nginx.conf`: Serves the Flutter Web bundle over port `8080` with `/healthz`, SPA routing, immutable asset caching, no-cache service worker/entrypoint/ads headers, and raw `.gz` passthrough for `web_dictionary.json.gz`.
- `package.yaml` & `chart/`: Portable `k8s-ctl` packaging & Helm chart inheriting `global.imageRegistry` from `k8s/config/nodes.env` and Cloudflare credentials from `k8s/config/dns.env`.
- `.env.example`: Environment template for `WEB_URL`, AdSense integration (`ADSENSE_*`), and optional path/namespace overrides.

## Setup

1. Create `.env` from the template (when mounted as `deploy/web` inside the Flutter repo):
   ```bash
   cp .env.example .env
   ```
   Edit `.env` and set your target public URL (and optional Google AdSense settings):
   ```dotenv
   WEB_URL="https://wordlearn.yourdomain.com"
   # Optional Web Ads (Google AdSense)
   ADSENSE_CLIENT_ID="ca-pub-1234567890123456"
   ADSENSE_BANNER_SLOT="1234567890"
   ADSENSE_DETAIL_SLOT="0987654321"
   ```

   **About AdSense API lookup/auto-creation:**
   - Web browsers use **Google AdSense** (`ca-pub-...`, `adsbygoogle.js`, `/ads.txt`) rather than mobile AdMob (`google_mobile_ads`).
   - If `ADSENSE_BANNER_SLOT` / `ADSENSE_DETAIL_SLOT` are omitted and you supply `ADSENSE_API_TOKEN` (or `ADSENSE_OAUTH_*` refresh credentials), `publish.sh` checks existing units by display name (`WordLearn Web Banner`, `WordLearn Web Detail`) and attempts `adunits.create` when missing.
   - Because Google restricts `accounts.adclients.adunits.create` to *AdSense for Platforms* projects (`HTTP 403` on standard accounts), `publish.sh` warns and gracefully falls back to AdSense Auto Ads (`adsbygoogle.js` + `/ads.txt`) unless `--strict-ads` is passed.
   - Standard AdSense Auto Ads (`adsbygoogle.js`) works on Flutter Web SPAs; if you also want AMP Auto Ads tags (`amp-auto-ads-0.1.js` in `<head>` and `<amp-auto-ads>` right after `<body>`), set `ADSENSE_AMP_AUTO_ADS="true"` (note: AMP Auto Ads itself only runs on valid AMP HTML documents).
   - VIP users (`SettingsRepository.isVip`) never see web ad slots.

2. Ensure your sibling `k8s` repository (`../../../k8s` or `../k8s`) has `config/nodes.env` and `config/dns.env` configured (for Cloudflare Tunnel DNS).

## Usage

```bash
# Validate Helm chart, ads config, and inspect resolved commands without deploying
./publish.sh --dry-run

# Build Flutter web, sync ./dist, inject AdSense config, push image, deploy Helm + Tunnel
./publish.sh

# Reuse existing build/web, prepare ./dist + ads config only
./publish.sh --skip-flutter-build --build-only

# Deploy without injecting web ads
./publish.sh --skip-ads

# Cleanly undeploy Helm release and tunnel route
./publish.sh --undeploy
```
