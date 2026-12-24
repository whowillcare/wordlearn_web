# App Deploy Toolkit

Reusable, application-independent release toolkit for publishing **Flutter**, **React Native (bare)**, **Expo**, and generic **Web** apps independently.

Mount this repository as a Git submodule at `deploy/` inside any target project:

```bash
git submodule add <deploy-toolkit-repo-url> deploy
```

## Layout

- [`web/`](web/) — Build web assets, render app-specific Helm/`k8s-ctl` manifests from `.env` + `pubspec.yaml` / `package.json` / `app.json`, configure SEO / AdSense / Firebase Web Auth proxy, containerize, and deploy via `k8s-ctl` (Helm + Cloudflare Tunnel).
  - Setup: `cp deploy/web/.env.example deploy/web/.env`
  - Publish: `./deploy/web/publish.sh`
- [`android/`](android/) — Detect framework & `applicationId`, verify signing, resolve AdMob, bump version, run checks, build signed `.aab`, sync Play Store listings/graphics/screenshots/IAP SKUs, and publish to Google Play Console.
  - Setup: `cp deploy/android/.env.example deploy/android/.env`
  - Publish: `./deploy/android/publish.sh`
  - Helpers: `deploy/android/scripts/android_project.py`, `google_oauth_setup.py`, `sync_firebase_sha.py`, `manage_vip.py`
- [`AGENTS.md`](AGENTS.md) & [`.agents/skills/`](.agents/skills/) — Agent rules and step-by-step skills (`deploy-web`, `deploy-android`) for AI coding agents. Parent repos can symlink `deploy/.agents/skills/*` into `<parent>/.agents/skills/` and reference `deploy/AGENTS.md` from their root `AGENTS.md`.
