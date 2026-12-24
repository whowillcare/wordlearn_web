# Deploy Toolkit Agent Guide

This repository is a **reusable, application-independent** release toolkit mounted as a Git submodule at `deploy/` inside mobile/web app projects. It supports **Flutter**, **React Native (bare)**, **Expo**, and generic JS web projects.

## Hard Invariants

1. **Strict app-independence** — Never hardcode app names, domains, bundle IDs, support emails, secrets, or app-specific asset paths in tracked files under this repo. All app-specific settings belong in gitignored `.env` files or the target project's manifests (`pubspec.yaml`, `package.json`, `app.json`, `android/app/build.gradle(.kts)`, `store_metadata/google_play/`).
2. **Secret hygiene** — Never commit, print, or overwrite `.env`, `VERSION`, `.deploy-staging/`, `dist/`, `*.jks`, `*.keystore`, `*.p12`, or Google OAuth / Service Account JSON files.
3. **Dry-run first** — Always validate changes and release config with `--dry-run` before invoking live deploys or Play Console uploads.
4. **Backwards compatibility** — Keep legacy Flutter aliases working (`FLUTTER_PROJECT_DIR`, `--skip-flutter-build`, `--flutter-dir`).

## Layout

- `web/` — Builds web assets, renders Helm/`k8s-ctl` manifests into `.deploy-staging/`, rewrites SEO URLs, configures Firebase Web Option A auth proxy & AdSense, and deploys via `k8s-ctl` (Helm + Cloudflare Tunnel).
- `android/` — Detects framework & `applicationId`, audits/bootstraps setup (`--doctor`, `--setup` via `setup_wizard.py`), verifies signing, resolves AdMob IDs, bumps version, runs checks, builds a signed `.aab`, syncs Play Store listings/images/IAP SKUs, and publishes to Google Play Console.

## Framework Support Matrix

| Framework | Auto-detect marker | Web build & output | Android build & version file |
| --- | --- | --- | --- |
| `flutter` | `pubspec.yaml` | `flutter build web --release` → `build/web` | `flutter build appbundle --release` · `pubspec.yaml` |
| `expo` | `package.json` (`expo`) or `app.json` (`expo`) | `npx expo export --platform web` → `dist`/`web-build` | `./gradlew bundleRelease` (after prebuild) · `build.gradle(.kts)` / `app.json` |
| `react-native` | `package.json` (`react-native`) | `WEB_BUILD_CMD` or `npm run build(:web)` → `dist`/`build` | `./gradlew bundleRelease` · `android/app/build.gradle(.kts)` + `package.json` |
| `web` | `package.json` (other) | `WEB_BUILD_CMD` or `npm run build(:web)` → `dist`/`build`/`out` | N/A |

Override auto-detection via `APP_FRAMEWORK` (`.env`) or `--framework <fw>`.

## Skills (Detailed Runbooks)

- **Web deploy**: [`.agents/skills/deploy-web/SKILL.md`](.agents/skills/deploy-web/SKILL.md)
- **Android Play Console deploy**: [`.agents/skills/deploy-android/SKILL.md`](.agents/skills/deploy-android/SKILL.md)

When this repo is mounted as a submodule at `deploy/`, parent projects can expose both skills at the parent repo root by symlinking `deploy/.agents/skills/*` into `<parent>/.agents/skills/` and referencing `deploy/AGENTS.md` from `<parent>/AGENTS.md`.

## Verification After Editing This Repo

```bash
python3 -m unittest discover -s web/scripts -p "test_*.py" -v
python3 -m unittest discover -s android/scripts -p "test_*.py" -v
bash -n web/publish.sh && bash -n android/publish.sh
```
