# Flutter Deploy Toolkit

Reusable, application-independent release toolkit for publishing Flutter **Web** and **Android** apps independently.

Mount this repository as a Git submodule at `deploy/` inside any Flutter project:

```bash
git submodule add <deploy-toolkit-repo-url> deploy
```

## Layout

- [`web/`](web/) — Build, render app-specific Helm/`k8s-ctl` manifests from `.env` + `pubspec.yaml`, configure SEO / AdSense / Firebase Web Auth proxy, containerize, and deploy Flutter Web via `k8s-ctl` (Helm + Cloudflare Tunnel).
  - Setup: `cp deploy/web/.env.example deploy/web/.env`
  - Publish: `./deploy/web/publish.sh`
- [`android/`](android/) — Bump version, resolve AdMob, run checks, build signed `.aab`, sync Play Store listings/graphics/screenshots/IAP SKUs, and publish to Google Play Console.
  - Setup: `cp deploy/android/.env.example deploy/android/.env`
  - Publish: `./deploy/android/publish.sh`
  - Optional helpers: `deploy/android/scripts/google_oauth_setup.py`, `sync_firebase_sha.py`, `manage_vip.py`
