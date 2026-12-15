# WordLearn Web Publisher (`wordlearn_web`)

Container, Helm chart, and Cloudflare Tunnel release kit for publishing the WordLearn Flutter Web build onto a Kubernetes cluster managed by `k8s-ctl` (from `../k8s`).

## Contents
- `publish.sh`: Builds `flutter build web --release`, prepares `./dist` (excluding the native SQLite `dictionary.db`), rewrites SEO/sitemap URLs to `WEB_URL`, and invokes `k8s-ctl deploy`.
- `Dockerfile` & `nginx.conf`: Serves the Flutter Web bundle over port `8080` with `/healthz`, SPA routing, immutable asset caching, no-cache service worker/entrypoint headers, and raw `.gz` passthrough for `web_dictionary.json.gz`.
- `package.yaml` & `chart/`: Portable `k8s-ctl` packaging & Helm chart inheriting `global.imageRegistry` from `k8s/config/nodes.env` and Cloudflare credentials from `k8s/config/dns.env`.
- `.env.example`: Environment template for `WEB_URL` and optional path/namespace overrides.

## Setup

1. Create `.env` from the template (when mounted as `deploy/web` inside the Flutter repo):
   ```bash
   cp .env.example .env
   ```
   Edit `.env` and set your target public URL:
   ```dotenv
   WEB_URL="https://wordlearn.yourdomain.com"
   ```

2. Ensure your sibling `k8s` repository (`../../../k8s` or `../k8s`) has `config/nodes.env` and `config/dns.env` configured (for Cloudflare Tunnel DNS).

## Usage

```bash
# Validate Helm chart and inspect resolved command without deploying
./publish.sh --dry-run

# Build Flutter web, sync ./dist, build Docker image, push to cluster registry,
# deploy Helm release, and expose via Cloudflare Tunnel DNS
./publish.sh

# Override target URL directly on CLI
./publish.sh --url https://wordlearn.yourdomain.com

# Reuse an existing Flutter build/web bundle and prepare ./dist only
./publish.sh --skip-flutter-build --build-only

# Cleanly undeploy Helm release and tunnel route
./publish.sh --undeploy
```
