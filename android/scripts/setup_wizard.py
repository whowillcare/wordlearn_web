#!/usr/bin/env python3
"""End-to-end Android build-to-publish setup wizard & readiness doctor.

Bridges every setup gap between a fresh Flutter, React Native, or Expo project
and a working Google Play Console release:
  - doctor        : 8-point readiness audit with actionable fix commands/links
  - init-env      : create/populate empty keys in deploy/android/.env
  - init-keystore : generate a dedicated upload keystore, PEM cert & signing config
  - init-metadata : scaffold Play Store listings, screenshot dirs & IAP example
  - enable-apis   : print/run gcloud enable command + Console setup links
  - run           : guided end-to-end onboarding finishing with doctor
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import string
import subprocess
import sys
from typing import Any

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import android_project  # noqa: E402
import ensure_admob  # noqa: E402
import google_oauth_setup  # noqa: E402
import play_publish  # noqa: E402
import sync_firebase_sha  # noqa: E402

REQUIRED_GCP_APIS = [
    "androidpublisher.googleapis.com",
    "admob.googleapis.com",
    "adsense.googleapis.com",
    "firestore.googleapis.com",
    "firebase.googleapis.com",
    "identitytoolkit.googleapis.com",
]

GITIGNORE_PATTERNS = [
    "*.jks",
    "*.keystore",
    "*.p12",
    "android/keystore/",
    "android/keystore.properties",
]

SCREENSHOT_DIRS = (
    "phoneScreenshots",
    "sevenInchScreenshots",
    "tenInchScreenshots",
)

SAMPLE_PRODUCTS = {
    "products": [
        {
            "sku": "pro_lifetime",
            "purchaseType": "managedUser",
            "defaultLanguage": "en-US",
            "defaultPrice": {"priceMicros": "4990000", "currency": "USD"},
            "listings": {
                "en-US": {
                    "title": "Pro Lifetime Unlock",
                    "description": "One-time purchase to remove ads and unlock all pro features.",
                }
            },
        }
    ]
}


def _slugify(raw: str) -> str:
    text = re.sub(r"[^a-z0-9-]+", "-", raw.strip().lower().replace("_", "-"))
    return re.sub(r"-{2,}", "-", text).strip("-") or "app"


def _read_app_name_and_desc(project_root: str) -> tuple[str, str]:
    name = ""
    desc = ""
    pubspec = os.path.join(project_root, "pubspec.yaml")
    if os.path.isfile(pubspec):
        with open(pubspec, "r", encoding="utf-8") as handle:
            for line in handle:
                if not line or line[0].isspace() or line.lstrip().startswith("#"):
                    continue
                m = re.match(r"^(name|description)\s*:\s*(.*)$", line.rstrip("\r\n"))
                if not m:
                    continue
                val = m.group(2).strip().strip("'\"")
                if m.group(1) == "name" and not name:
                    name = val
                elif m.group(1) == "description" and not desc:
                    desc = val

    app_json = os.path.join(project_root, "app.json")
    if os.path.isfile(app_json):
        try:
            data = json.load(open(app_json, "r", encoding="utf-8"))
            expo = data.get("expo") if isinstance(data.get("expo"), dict) else {}
            name = name or str(expo.get("name") or data.get("displayName") or data.get("name") or "").strip()
            desc = desc or str(expo.get("description") or data.get("description") or "").strip()
        except Exception:
            pass

    pkg_json = os.path.join(project_root, "package.json")
    if os.path.isfile(pkg_json):
        try:
            data = json.load(open(pkg_json, "r", encoding="utf-8"))
            raw_name = str(data.get("name") or "").strip()
            if raw_name.startswith("@") and "/" in raw_name:
                raw_name = raw_name.split("/", 1)[1].strip()
            name = name or raw_name
            desc = desc or str(data.get("description") or "").strip()
        except Exception:
            pass

    return (name or os.path.basename(os.path.abspath(project_root)) or "My App"), desc


def _resolve_maybe_relative(raw_path: str, *, project_root: str, env_dir: str) -> str:
    if not raw_path:
        return ""
    expanded = os.path.expanduser(raw_path.strip())
    if os.path.isabs(expanded):
        return expanded
    for base in (os.getcwd(), project_root, env_dir):
        cand = os.path.join(base, expanded)
        if os.path.exists(cand):
            return os.path.abspath(cand)
    return os.path.abspath(os.path.join(project_root, expanded))


def _find_keytool() -> str:
    kt = shutil.which("keytool")
    if kt:
        return kt
    java_home = os.environ.get("JAVA_HOME", "").strip()
    if java_home:
        cand = os.path.join(java_home, "bin", "keytool")
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return ""


def _generate_password(length: int = 24) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def _ensure_gitignore_entries(project_root: str) -> list[str]:
    gi_path = os.path.join(project_root, ".gitignore")
    existing_lines: list[str] = []
    if os.path.isfile(gi_path):
        with open(gi_path, "r", encoding="utf-8") as handle:
            existing_lines = handle.read().splitlines()
    existing_set = {line.strip() for line in existing_lines}
    added = [pat for pat in GITIGNORE_PATTERNS if pat not in existing_set]
    if added:
        with open(gi_path, "a", encoding="utf-8") as handle:
            if existing_lines and existing_lines[-1].strip():
                handle.write("\n")
            handle.write("# Android release signing secrets\n")
            for pat in added:
                handle.write(f"{pat}\n")
    return added


def _detect_project_id(
    project_root: str,
    env: dict[str, str],
    explicit_project_id: str = "",
) -> str:
    if explicit_project_id.strip():
        return explicit_project_id.strip()
    if env.get("FIREBASE_PROJECT_ID", "").strip():
        return env["FIREBASE_PROJECT_ID"].strip()
    fb = google_oauth_setup.detect_firebase_setup(project_root)
    if fb.get("projectId"):
        return str(fb["projectId"])
    oauth_path = env.get("GOOGLE_OAUTH_CLIENT_JSON", "").strip()
    if oauth_path:
        resolved = _resolve_maybe_relative(
            oauth_path, project_root=project_root, env_dir=os.path.dirname(os.path.dirname(SCRIPT_DIR))
        )
        if os.path.isfile(resolved):
            try:
                raw = json.load(open(resolved, "r", encoding="utf-8"))
                for key in ("installed", "web"):
                    sec = raw.get(key)
                    if isinstance(sec, dict) and sec.get("project_id"):
                        return str(sec["project_id"]).strip()
            except Exception:
                pass
    return ""


def _resolve_metadata_dir(project_root: str, env: dict[str, str], override: str = "") -> str:
    raw = override.strip() or env.get("PLAY_METADATA_DIR", "").strip() or "store_metadata/google_play"
    expanded = os.path.expanduser(raw)
    if os.path.isabs(expanded):
        return expanded
    return os.path.join(project_root, expanded)


def _count_images(directory: str) -> int:
    if not os.path.isdir(directory):
        return 0
    return sum(
        1
        for entry in os.listdir(directory)
        if os.path.isfile(os.path.join(directory, entry))
        and entry.lower().endswith((".png", ".jpg", ".jpeg"))
    )


def run_doctor(
    *,
    project_root: str,
    framework_override: str = "auto",
    env_file: str,
    probe_apis: bool = True,
    urlopen_fn: Any = None,
) -> dict[str, Any]:
    root = os.path.abspath(project_root)
    env_dir = os.path.dirname(os.path.abspath(env_file))
    env = ensure_admob.load_env_file(env_file) if os.path.isfile(env_file) else {}
    checks: list[dict[str, str]] = []

    def add(name: str, status: str, detail: str, fix: str = "") -> None:
        checks.append({"name": name, "status": status, "detail": detail, "fix": fix})

    # 1. Project & Framework
    detected_fw = ""
    detected_pkg = ""
    has_android_dir = False
    try:
        info = android_project.detect_project(root, explicit_framework=framework_override)
        detected_fw = info["framework"]
        detected_pkg = info["package_name"]
        has_android_dir = bool(info["has_android_dir"])
        ver_str = "<unknown>"
        try:
            ver_name, ver_code = android_project.read_version(root, detected_fw)
            ver_str = f"{ver_name}+{ver_code}"
        except Exception as ver_exc:
            ver_str = f"<error: {ver_exc}>"
        if detected_fw == "expo" and not has_android_dir:
            add(
                "Project & Framework",
                "WARN",
                f"framework={detected_fw}, package={detected_pkg or '<unset>'}, version={ver_str}, missing android/",
                "Run `npx expo prebuild --platform android` or set ANDROID_BUILD_CMD in deploy/android/.env.",
            )
        else:
            add(
                "Project & Framework",
                "PASS",
                f"framework={detected_fw}, package={detected_pkg or '<unset>'}, version={ver_str}",
            )
    except Exception as exc:
        add(
            "Project & Framework",
            "FAIL",
            str(exc),
            "Pass --project-dir pointing to a Flutter, React Native, or Expo project.",
        )

    # 2. Java & Keytool
    java_bin = shutil.which("java")
    java_home = os.environ.get("JAVA_HOME", "").strip()
    if not java_bin and java_home and os.path.isfile(os.path.join(java_home, "bin", "java")):
        java_bin = os.path.join(java_home, "bin", "java")
    keytool_bin = _find_keytool()
    if java_bin and keytool_bin:
        add("Java & Keytool", "PASS", f"java={java_bin}, keytool={keytool_bin}")
    else:
        add(
            "Java & Keytool",
            "FAIL",
            f"java={java_bin or '<missing>'}, keytool={keytool_bin or '<missing>'}",
            "Install JDK 17/21 and set JAVA_HOME in deploy/android/.env.",
        )

    # 3. Release Signing
    if detected_fw:
        try:
            props_path = android_project.verify_signing(
                root, detected_fw, env.get("ANDROID_KEYSTORE_PROPERTIES", "").strip()
            )
            sha_detail = ""
            if keytool_bin:
                try:
                    shas = sync_firebase_sha.read_keystore_shas(props_path)
                    sha_detail = f" ({len(shas)} SHA fingerprint(s) readable)"
                except Exception as sha_exc:
                    add(
                        "Release Signing",
                        "WARN",
                        f"config={props_path}, but SHA read failed: {sha_exc}",
                        "Verify keyAlias/storePassword in your signing properties file.",
                    )
                    sha_detail = "__WARNED__"
            if sha_detail != "__WARNED__":
                add("Release Signing", "PASS", f"config={props_path}{sha_detail}")
        except Exception as exc:
            add(
                "Release Signing",
                "FAIL",
                str(exc),
                f"Run: python3 {os.path.join(SCRIPT_DIR, 'setup_wizard.py')} init-keystore --project-dir \"{root}\"",
            )
    else:
        add("Release Signing", "WARN", "Skipped because framework could not be detected.")

    # 4. Git Ignore Hygiene
    gi_path = os.path.join(root, ".gitignore")
    gi_text = open(gi_path, "r", encoding="utf-8").read() if os.path.isfile(gi_path) else ""
    has_ks_ignore = ("*.jks" in gi_text or "*.keystore" in gi_text)
    has_props_ignore = "keystore.properties" in gi_text
    if has_ks_ignore and has_props_ignore:
        add("Git Ignore Hygiene", "PASS", ".gitignore covers keystore and keystore.properties")
    else:
        missing = []
        if not has_ks_ignore:
            missing.append("*.jks / *.keystore")
        if not has_props_ignore:
            missing.append("android/keystore.properties")
        add(
            "Git Ignore Hygiene",
            "WARN",
            f".gitignore missing: {', '.join(missing)}",
            "Add keystore patterns to .gitignore (init-keystore does this automatically).",
        )

    # 5. Android .env Config
    if not os.path.isfile(env_file):
        add(
            "Android .env Config",
            "FAIL",
            f"Missing {env_file}",
            f"Run: python3 {os.path.join(SCRIPT_DIR, 'setup_wizard.py')} init-env --project-dir \"{root}\"",
        )
    else:
        pkg_val = env.get("PLAY_PACKAGE_NAME", "").strip() or detected_pkg
        contact_email = env.get("PLAY_CONTACT_EMAIL", "").strip()
        track = env.get("PLAY_TRACK", "internal").strip() or "internal"
        if not pkg_val:
            add(
                "Android .env Config",
                "FAIL",
                "PLAY_PACKAGE_NAME is empty and applicationId could not be detected.",
                f"Set PLAY_PACKAGE_NAME in {env_file}.",
            )
        elif not contact_email:
            add(
                "Android .env Config",
                "WARN",
                f"package={pkg_val}, track={track}, PLAY_CONTACT_EMAIL is blank",
                f"Set PLAY_CONTACT_EMAIL in {env_file} to avoid Play API HTTP 403 on edits.details/commit.",
            )
        else:
            add(
                "Android .env Config",
                "PASS",
                f"package={pkg_val}, track={track}, contact_email={contact_email}",
            )

    # 6. Google Play / Cloud Auth
    sa_raw = env.get("PLAY_SERVICE_ACCOUNT_JSON", "").strip()
    oauth_raw = env.get("GOOGLE_OAUTH_CLIENT_JSON", "").strip()
    refresh_tok = env.get("GOOGLE_OAUTH_REFRESH_TOKEN", "").strip()
    secret_override = (
        env.get("GOOGLE_OAUTH_CLIENT_SECRET", "").strip()
        or os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET", "").strip()
    )
    if sa_raw:
        sa_path = _resolve_maybe_relative(sa_raw, project_root=root, env_dir=env_dir)
        if not os.path.isfile(sa_path):
            add(
                "Google Play / Cloud Auth",
                "FAIL",
                f"PLAY_SERVICE_ACCOUNT_JSON not found: {sa_raw}",
                "Update PLAY_SERVICE_ACCOUNT_JSON path or switch to Desktop OAuth Client JSON.",
            )
        else:
            try:
                sa_data = json.load(open(sa_path, "r", encoding="utf-8"))
                ok = (
                    sa_data.get("type") == "service_account"
                    and bool(sa_data.get("client_email"))
                    and bool(sa_data.get("private_key"))
                )
                if ok:
                    add(
                        "Google Play / Cloud Auth",
                        "PASS",
                        f"service_account={sa_data.get('client_email')}",
                    )
                else:
                    add(
                        "Google Play / Cloud Auth",
                        "FAIL",
                        f"Invalid service account JSON at {sa_path} (missing type/client_email/private_key).",
                        "Download a valid Service Account key JSON from Google Cloud Console.",
                    )
            except Exception as exc:
                add("Google Play / Cloud Auth", "FAIL", f"Failed reading {sa_path}: {exc}")
    elif oauth_raw:
        oauth_path = _resolve_maybe_relative(oauth_raw, project_root=root, env_dir=env_dir)
        try:
            cfg = google_oauth_setup.load_oauth_client_json(
                oauth_path, secret_override=secret_override
            )
            if refresh_tok:
                add(
                    "Google Play / Cloud Auth",
                    "PASS",
                    f"oauth_client={cfg['client_kind']} ({cfg['client_id']}), refresh_token=set",
                )
            else:
                add(
                    "Google Play / Cloud Auth",
                    "FAIL",
                    f"oauth_client={cfg['client_kind']} valid, but GOOGLE_OAUTH_REFRESH_TOKEN is empty.",
                    f"Run: python3 {os.path.join(SCRIPT_DIR, 'google_oauth_setup.py')} --client-json \"{oauth_path}\" --profile all --write-web-env",
                )
        except Exception as exc:
            first_line = str(exc).splitlines()[0]
            add(
                "Google Play / Cloud Auth",
                "FAIL",
                first_line,
                "Create a 'Desktop app' OAuth 2.0 Client ID (or click '+ Add secret' on existing client), download JSON immediately, and run google_oauth_setup.py.",
            )
    else:
        add(
            "Google Play / Cloud Auth",
            "FAIL",
            "Neither PLAY_SERVICE_ACCOUNT_JSON nor GOOGLE_OAUTH_CLIENT_JSON is configured.",
            "Create a 'Desktop app' OAuth Client ID in Cloud Console (so client_secret is included) and run: "
            f"python3 {os.path.join(SCRIPT_DIR, 'google_oauth_setup.py')} --client-json <path> --profile all --write-web-env",
        )

    # 7. Firebase Setup
    fb = google_oauth_setup.detect_firebase_setup(root)
    if fb.get("projectId") and fb.get("hasGoogleServicesJson"):
        add(
            "Firebase Setup",
            "PASS",
            f"project={fb['projectId']}, google-services.json=present, .firebaserc={fb['hasFirebaserc']}",
        )
    elif fb.get("projectId"):
        add(
            "Firebase Setup",
            "WARN",
            f"project={fb['projectId']}, android/app/google-services.json missing",
            "Download google-services.json from Firebase Console (or run sync_firebase_sha.py after registering SHA-1/SHA-256).",
        )
    else:
        add(
            "Firebase Setup",
            "WARN",
            "No Firebase project detected (.firebaserc / google-services.json missing).",
            "Optional: configure Firebase if using Auth, Crashlytics, FCM, or Firestore VIP.",
        )

    # 8. Play Store Metadata & Graphics
    meta_dir = _resolve_metadata_dir(root, env)
    if not os.path.isdir(meta_dir):
        add(
            "Play Store Metadata",
            "WARN",
            f"Missing {meta_dir}",
            f"Run: python3 {os.path.join(SCRIPT_DIR, 'setup_wizard.py')} init-metadata --project-dir \"{root}\"",
        )
    else:
        listings = play_publish.collect_store_listings(meta_dir)
        issues: list[str] = []
        if not listings:
            issues.append("no locale listings")
        else:
            try:
                play_publish.validate_store_listings(listings)
            except ValueError as val_exc:
                issues.append(str(val_exc))
        images_dir = os.path.join(meta_dir, "images")
        has_icon = any(
            os.path.isfile(os.path.join(images_dir, f"icon{ext}"))
            for ext in (".png", ".jpg", ".jpeg")
        )
        has_feature = any(
            os.path.isfile(os.path.join(images_dir, f"featureGraphic{ext}"))
            for ext in (".png", ".jpg", ".jpeg")
        )
        shot_counts = {d: _count_images(os.path.join(images_dir, d)) for d in SCREENSHOT_DIRS}
        if not has_icon:
            issues.append("missing images/icon.png")
        if not has_feature:
            issues.append("missing images/featureGraphic.png")
        low_shots = [f"{k}={v}" for k, v in shot_counts.items() if v < 2]
        if low_shots:
            issues.append(f"need >=2 screenshots ({', '.join(low_shots)})")

        if issues:
            add(
                "Play Store Metadata",
                "WARN",
                "; ".join(issues),
                f"Complete assets under {meta_dir} (or run setup_wizard.py init-metadata).",
            )
        else:
            add(
                "Play Store Metadata",
                "PASS",
                f"locales={','.join(sorted(listings.keys()))}, icon=ok, feature=ok, shots={shot_counts}",
            )

    # 9. Google APIs & OAuth Permissions
    doctor_project_id = _detect_project_id(root, env)
    doctor_pkg = env.get("PLAY_PACKAGE_NAME", "").strip() or detected_pkg
    doctor_admob_pub = ensure_admob.normalize_publisher_id(
        env.get("ADMOB_PUBLISHER_ID", "").strip(),
        env.get("ADMOB_ANDROID_APP_ID", "").strip(),
    )
    doctor_email = env.get("PLAY_CONTACT_EMAIL", "").strip() or "your Google account email"
    proj_qs = f"?project={doctor_project_id}" if doctor_project_id else ""
    if oauth_raw and refresh_tok and probe_apis:
        oauth_path = _resolve_maybe_relative(oauth_raw, project_root=root, env_dir=env_dir)
        try:
            cfg = google_oauth_setup.load_oauth_client_json(
                oauth_path, secret_override=secret_override
            )
            http_fn = urlopen_fn or google_oauth_setup.urllib.request.urlopen
            tokens = google_oauth_setup.exchange_refresh_token(
                cfg, refresh_tok, urlopen_fn=http_fn
            )
            access_tok = str(tokens["access_token"])
            try:
                granted_scopes = google_oauth_setup.verify_token_scopes(
                    access_tok, urlopen_fn=http_fn
                )
            except Exception:
                granted_scopes = None
            probe_results = google_oauth_setup.probe_api_access(
                access_tok,
                scopes=google_oauth_setup.resolve_scopes("all"),
                project_id=doctor_project_id,
                package_name=doctor_pkg,
                admob_publisher_id=doctor_admob_pub,
                granted_scopes=granted_scopes,
                urlopen_fn=http_fn,
            )
            blocking = [
                r
                for r in probe_results
                if r["status"] in {"API_DISABLED", "PERMISSION_DENIED", "MISSING_SCOPE", "ERROR"}
            ]
            uninit = [r for r in probe_results if r["status"] == "NOT_INITIALIZED"]
            if blocking:
                detail = "; ".join(f"{r['api']}={r['status']}" for r in blocking)
                fix_lines = [f"{r['api']}: {r['fix']}" for r in blocking]
                add(
                    "Google APIs & OAuth Permissions",
                    "FAIL",
                    detail,
                    " | ".join(fix_lines),
                )
            elif uninit:
                detail = "; ".join(f"{r['api']}={r['status']}" for r in uninit)
                fix_lines = [f"{r['api']}: {r['fix']}" for r in uninit]
                add(
                    "Google APIs & OAuth Permissions",
                    "WARN",
                    detail,
                    " | ".join(fix_lines),
                )
            else:
                add(
                    "Google APIs & OAuth Permissions",
                    "PASS",
                    f"All {len(probe_results)} probed Google Cloud APIs enabled and authorized.",
                )
        except Exception as exc:
            add(
                "Google APIs & OAuth Permissions",
                "FAIL",
                f"Token refresh or API probe failed: {exc}",
                f"Check Audience Test users (https://console.cloud.google.com/auth/audience{proj_qs}) "
                f"and re-run: python3 {os.path.join(SCRIPT_DIR, 'google_oauth_setup.py')} --client-json \"{oauth_path}\" --profile all --write-web-env",
            )
    elif not refresh_tok and not sa_raw:
        add(
            "Google APIs & OAuth Permissions",
            "WARN",
            f"Before running google_oauth_setup.py, ensure {doctor_email} is added under OAuth Test users and required APIs are enabled (prevents Error 403: access_denied).",
            f"1) Add Test user: https://console.cloud.google.com/auth/audience{proj_qs}  "
            f"2) Enable APIs: python3 {os.path.join(SCRIPT_DIR, 'setup_wizard.py')} enable-apis --project-id {doctor_project_id or '<project-id>'}  "
            f"3) Data Access scopes: https://console.cloud.google.com/auth/scopes{proj_qs}",
        )

    fail_count = sum(1 for c in checks if c["status"] == "FAIL")
    warn_count = sum(1 for c in checks if c["status"] == "WARN")
    return {
        "projectRoot": root,
        "envFile": env_file,
        "checks": checks,
        "failCount": fail_count,
        "warnCount": warn_count,
        "ready": fail_count == 0,
    }


def print_doctor_report(report: dict[str, Any]) -> None:
    print(f"\n[setup-wizard] Android Publish Readiness Report ({report['projectRoot']})")
    print(f"[setup-wizard] Env file: {report['envFile']}\n")
    for chk in report["checks"]:
        print(f"  [{chk['status']:4}] {chk['name']}: {chk['detail']}")

    action_items = [c for c in report["checks"] if c["status"] in ("FAIL", "WARN") and c.get("fix")]
    if action_items:
        print("\n[setup-wizard] Next Steps:")
        for idx, item in enumerate(action_items, start=1):
            print(f"  {idx}. ({item['status']}) {item['name']}: {item['fix']}")
    print(
        f"\n[setup-wizard] Summary: {report['failCount']} FAIL, {report['warnCount']} WARN — "
        + ("READY to build/dry-run." if report["ready"] else "Fix FAIL items above before publishing.")
    )


def init_env(
    *,
    project_root: str,
    env_file: str,
    framework_override: str = "auto",
    contact_email: str = "",
    contact_website: str = "",
) -> dict[str, str]:
    root = os.path.abspath(project_root)
    template_path = os.path.join(os.path.dirname(SCRIPT_DIR), ".env.example")
    existing = ensure_admob.load_env_file(env_file) if os.path.isfile(env_file) else {}

    updates: dict[str, str] = {}
    try:
        info = android_project.detect_project(root, explicit_framework=framework_override)
        if not existing.get("PLAY_PACKAGE_NAME", "").strip() and info.get("package_name"):
            updates["PLAY_PACKAGE_NAME"] = str(info["package_name"])
    except Exception:
        pass

    fb = google_oauth_setup.detect_firebase_setup(root)
    if not existing.get("FIREBASE_PROJECT_ID", "").strip() and fb.get("projectId"):
        updates["FIREBASE_PROJECT_ID"] = str(fb["projectId"])

    if contact_email.strip() and not existing.get("PLAY_CONTACT_EMAIL", "").strip():
        updates["PLAY_CONTACT_EMAIL"] = contact_email.strip()
    if contact_website.strip() and not existing.get("PLAY_CONTACT_WEBSITE", "").strip():
        updates["PLAY_CONTACT_WEBSITE"] = contact_website.strip()

    if not os.path.isfile(env_file) or updates:
        google_oauth_setup.upsert_env_file(env_file, updates, template_path=template_path)
    return updates


def init_keystore(
    *,
    project_root: str,
    framework_override: str = "auto",
    alias: str = "upload",
    keystore_path: str = "",
    dname: str = "CN=App Upload, OU=Mobile, O=Developer, L=City, ST=State, C=US",
    validity_days: int = 10000,
    password: str = "",
    force: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    root = os.path.abspath(project_root)
    info = android_project.detect_project(root, explicit_framework=framework_override)
    framework = info["framework"]
    app_name, _ = _read_app_name_and_desc(root)
    slug = _slugify(app_name)

    android_dir = os.path.join(root, "android")
    ks_dir = os.path.join(android_dir, "keystore")
    ks_path = os.path.abspath(keystore_path) if keystore_path else os.path.join(
        ks_dir, f"{slug}-upload-keystore.jks"
    )
    pem_path = os.path.join(os.path.dirname(ks_path), "upload_certificate.pem")
    props_path = os.path.join(android_dir, "keystore.properties")

    if not force:
        if os.path.exists(ks_path):
            raise FileExistsError(f"Keystore already exists: {ks_path} (pass --force to overwrite).")
        if os.path.exists(props_path):
            raise FileExistsError(
                f"Signing config already exists: {props_path} (pass --force to overwrite)."
            )

    rel_store = os.path.relpath(ks_path, android_dir)
    if dry_run:
        return {
            "dryRun": True,
            "framework": framework,
            "keystorePath": ks_path,
            "pemPath": pem_path,
            "propsPath": props_path,
            "alias": alias,
            "storeFileValue": rel_store,
        }

    keytool = _find_keytool()
    if not keytool:
        raise FileNotFoundError("keytool not found on PATH or $JAVA_HOME/bin/keytool.")

    store_pass = password or _generate_password(24)
    os.makedirs(os.path.dirname(ks_path), exist_ok=True)
    if os.path.exists(ks_path) and force:
        os.remove(ks_path)

    subprocess.check_call(
        [
            keytool,
            "-genkeypair",
            "-v",
            "-keystore",
            ks_path,
            "-keyalg",
            "RSA",
            "-keysize",
            "2048",
            "-validity",
            str(validity_days),
            "-alias",
            alias,
            "-storepass",
            store_pass,
            "-keypass",
            store_pass,
            "-dname",
            dname,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    subprocess.check_call(
        [
            keytool,
            "-exportcert",
            "-rfc",
            "-keystore",
            ks_path,
            "-alias",
            alias,
            "-storepass",
            store_pass,
            "-file",
            pem_path,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    with open(props_path, "w", encoding="utf-8") as handle:
        handle.write(
            f"storePassword={store_pass}\n"
            f"keyPassword={store_pass}\n"
            f"keyAlias={alias}\n"
            f"storeFile={rel_store}\n"
        )
    os.chmod(props_path, 0o600)
    os.chmod(ks_path, 0o600)

    shas = sync_firebase_sha.read_keystore_shas(props_path)
    gitignore_added = _ensure_gitignore_entries(root)

    rn_snippet = ""
    if framework != "flutter":
        rn_snippet = (
            f"MYAPP_UPLOAD_STORE_FILE={rel_store}\n"
            f"MYAPP_UPLOAD_KEY_ALIAS={alias}\n"
            f"MYAPP_UPLOAD_STORE_PASSWORD={store_pass}\n"
            f"MYAPP_UPLOAD_KEY_PASSWORD={store_pass}\n"
        )

    return {
        "framework": framework,
        "keystorePath": ks_path,
        "pemPath": pem_path,
        "propsPath": props_path,
        "alias": alias,
        "shas": shas,
        "gitignoreAdded": gitignore_added,
        "rnGradleSnippet": rn_snippet,
    }


def init_metadata(
    *,
    project_root: str,
    metadata_dir: str,
    locale: str = "en-US",
) -> dict[str, Any]:
    root = os.path.abspath(project_root)
    app_name, app_desc = _read_app_name_and_desc(root)
    title = app_name.strip()[:30]
    short_desc = (app_desc.strip() or f"{title} for Android.")[:80]
    full_desc = (
        app_desc.strip()
        or f"{title} brings a fast, polished mobile experience directly to your Android device."
    )

    locale_dir = os.path.join(metadata_dir, locale)
    images_dir = os.path.join(metadata_dir, "images")
    os.makedirs(locale_dir, exist_ok=True)
    for sub in SCREENSHOT_DIRS:
        os.makedirs(os.path.join(images_dir, sub), exist_ok=True)

    created: list[str] = []
    files = {
        os.path.join(locale_dir, "title.txt"): title + "\n",
        os.path.join(locale_dir, "short_description.txt"): short_desc + "\n",
        os.path.join(locale_dir, "full_description.txt"): full_desc + "\n",
        os.path.join(metadata_dir, "products.json.example"): json.dumps(SAMPLE_PRODUCTS, indent=2) + "\n",
    }
    for path, content in files.items():
        if not os.path.exists(path):
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(content)
            created.append(path)

    # Auto-populate Play Store icon.png (512x512) and featureGraphic.png (1024x500)
    icon_out = os.path.join(images_dir, "icon.png")
    icon_src = ""
    if not os.path.exists(icon_out):
        for rel in (
            os.path.join("web", "icons", "Icon-512.png"),
            os.path.join("assets", "sudoku_icon_1024x1024.png"),
            os.path.join("assets", "app_icon.png"),
            os.path.join("assets", "icon.png"),
            os.path.join("assets", "images", "icon.png"),
        ):
            cand = os.path.join(root, rel)
            if os.path.isfile(cand):
                icon_src = cand
                break
        if icon_src:
            try:
                from PIL import Image  # type: ignore[import-not-found]

                with Image.open(icon_src) as im:
                    im = im.convert("RGBA")
                    bbox = im.getbbox()
                    if bbox:
                        im = im.crop(bbox)
                    side = max(im.width, im.height)
                    bg = im.getpixel((min(2, im.width - 1), min(2, im.height - 1)))[:3]
                    sq = Image.new("RGB", (side, side), bg)
                    sq.paste(im, ((side - im.width) // 2, (side - im.height) // 2), im)
                    sq.resize((512, 512), Image.Resampling.LANCZOS).save(icon_out, format="PNG")
            except Exception:
                shutil.copy2(icon_src, icon_out)
            created.append(icon_out)

    feature_out = os.path.join(images_dir, "featureGraphic.png")
    if not os.path.exists(feature_out):
        try:
            from PIL import Image, ImageDraw, ImageFont  # type: ignore[import-not-found]

            w, h = 1024, 500
            canvas = Image.new("RGB", (w, h), (16, 29, 46))
            draw = ImageDraw.Draw(canvas)
            for y in range(h):
                t = y / (h - 1)
                r = int(16 + (34 - 16) * t)
                g = int(29 + (62 - 29) * t)
                b = int(46 + (96 - 46) * t)
                draw.line([(0, y), (w, y)], fill=(r, g, b))
            if os.path.isfile(icon_out):
                with Image.open(icon_out) as icon_im:
                    icon_sq = icon_im.convert("RGB").resize((240, 240), Image.Resampling.LANCZOS)
                    canvas.paste(icon_sq, (84, (h - 240) // 2))
            font_path = ""
            for cand_font in (
                os.path.join(root, "assets", "Permanent_Marker", "PermanentMarker-Regular.ttf"),
                "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            ):
                if os.path.isfile(cand_font):
                    font_path = cand_font
                    break
            title_font = ImageFont.truetype(font_path, 68) if font_path else ImageFont.load_default()
            sub_font = (
                ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 28)
                if os.path.isfile("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
                else ImageFont.load_default()
            )
            draw.text((370, 175), title, fill=(255, 255, 255), font=title_font)
            draw.text((370, 268), short_desc[:54], fill=(190, 214, 240), font=sub_font)
            canvas.save(feature_out, format="PNG")
            created.append(feature_out)
        except Exception:
            pass

    return {"metadataDir": metadata_dir, "locale": locale, "created": created}


def build_enable_apis_plan(project_id: str) -> dict[str, Any]:
    suffix = f"?project={project_id}" if project_id else ""
    gcloud_cmd = "gcloud services enable " + " ".join(REQUIRED_GCP_APIS)
    if project_id:
        gcloud_cmd += f" --project={project_id}"
    api_links = {
        api: google_oauth_setup.api_enable_url(api, project_id)
        for api in REQUIRED_GCP_APIS
    }
    return {
        "projectId": project_id,
        "apis": list(REQUIRED_GCP_APIS),
        "apiLinks": api_links,
        "gcloudCommand": gcloud_cmd,
        "links": {
            "enable_apis": f"https://console.cloud.google.com/apis/library{suffix}",
            "oauth_clients": f"https://console.cloud.google.com/auth/clients{suffix}",
            "oauth_audience": f"https://console.cloud.google.com/auth/audience{suffix}",
            "oauth_scopes": f"https://console.cloud.google.com/auth/scopes{suffix}",
            "play_console": "https://play.google.com/console/developers",
        },
    }


def _print_enable_apis(plan: dict[str, Any]) -> None:
    print("\n[setup-wizard] Required Google Cloud APIs (1-click enable links):")
    api_links = plan.get("apiLinks") or {}
    for api in plan["apis"]:
        link = api_links.get(api, "")
        print(f"  - {api}")
        if link:
            print(f"      {link}")
    print("\n[setup-wizard] Enable via gcloud CLI:")
    print(f"  {plan['gcloudCommand']}")
    print("\n[setup-wizard] Console Links:")
    print(f"  1. Enable APIs        : {plan['links']['enable_apis']}")
    print(f"  2. OAuth Clients      : {plan['links']['oauth_clients']}")
    print("     (Create Application type: 'Desktop app' and download JSON immediately so client_secret is included!)")
    print(f"  3. OAuth Test Users   : {plan['links']['oauth_audience']}")
    print("     (Add your Google email under 'Test users' while in Testing mode to prevent Error 403: access_denied!)")
    print(f"  4. OAuth Data Access  : {plan['links']['oauth_scopes']}")
    print(f"  5. Play Console       : {plan['links']['play_console']} (upload the very first .aab once manually)")


def main(argv: list[str] | None = None) -> int:
    default_env = os.path.join(os.path.dirname(SCRIPT_DIR), ".env")
    parser = argparse.ArgumentParser(
        description="End-to-end Android build-to-publish setup wizard and readiness doctor."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_doc = sub.add_parser("doctor", help="Audit project readiness from build to Play publish.")
    p_doc.add_argument("--project-dir", default=".")
    p_doc.add_argument("--framework", default="auto")
    p_doc.add_argument("--env-file", default=default_env)
    p_doc.add_argument("--no-probe-apis", action="store_true", help="Skip live Google Cloud API probes.")
    p_doc.add_argument("--json", action="store_true")

    p_env = sub.add_parser("init-env", help="Create/populate empty keys in deploy/android/.env.")
    p_env.add_argument("--project-dir", default=".")
    p_env.add_argument("--framework", default="auto")
    p_env.add_argument("--env-file", default=default_env)
    p_env.add_argument("--contact-email", default="")
    p_env.add_argument("--contact-website", default="")

    p_ks = sub.add_parser("init-keystore", help="Generate dedicated upload keystore and signing config.")
    p_ks.add_argument("--project-dir", default=".")
    p_ks.add_argument("--framework", default="auto")
    p_ks.add_argument("--alias", default="upload")
    p_ks.add_argument("--keystore-path", default="")
    p_ks.add_argument("--dname", default="CN=App Upload, OU=Mobile, O=Developer, L=City, ST=State, C=US")
    p_ks.add_argument("--validity-days", type=int, default=10000)
    p_ks.add_argument("--password", default="")
    p_ks.add_argument("--force", action="store_true")
    p_ks.add_argument("--dry-run", action="store_true")

    p_meta = sub.add_parser("init-metadata", help="Scaffold Play Store metadata & screenshot folders.")
    p_meta.add_argument("--project-dir", default=".")
    p_meta.add_argument("--framework", default="auto")
    p_meta.add_argument("--metadata-dir", default="")
    p_meta.add_argument("--env-file", default=default_env)
    p_meta.add_argument("--locale", default="en-US")

    p_api = sub.add_parser("enable-apis", help="Print/enable required Google Cloud APIs & Console links.")
    p_api.add_argument("--project-dir", default=".")
    p_api.add_argument("--env-file", default=default_env)
    p_api.add_argument("--project-id", default="")
    p_api.add_argument("--apply", action="store_true")

    p_run = sub.add_parser("run", help="Guided end-to-end onboarding finishing with doctor.")
    p_run.add_argument("--project-dir", default=".")
    p_run.add_argument("--framework", default="auto")
    p_run.add_argument("--env-file", default=default_env)
    p_run.add_argument("--client-json", default="")
    p_run.add_argument("--client-secret", default="")
    p_run.add_argument("--contact-email", default="")
    p_run.add_argument("--non-interactive", action="store_true")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "doctor":
            report = run_doctor(
                project_root=args.project_dir,
                framework_override=args.framework,
                env_file=args.env_file,
                probe_apis=not args.no_probe_apis,
            )
            if args.json:
                print(json.dumps(report, indent=2))
            else:
                print_doctor_report(report)
            return 0 if report["ready"] else 1

        if args.cmd == "init-env":
            updates = init_env(
                project_root=args.project_dir,
                env_file=args.env_file,
                framework_override=args.framework,
                contact_email=args.contact_email,
                contact_website=args.contact_website,
            )
            print(f"[setup-wizard] Prepared {args.env_file} (populated: {', '.join(sorted(updates)) or 'none needed'}).")
            return 0

        if args.cmd == "init-keystore":
            result = init_keystore(
                project_root=args.project_dir,
                framework_override=args.framework,
                alias=args.alias,
                keystore_path=args.keystore_path,
                dname=args.dname,
                validity_days=args.validity_days,
                password=args.password,
                force=args.force,
                dry_run=args.dry_run,
            )
            if args.dry_run:
                print(json.dumps(result, indent=2))
                return 0
            print(f"[setup-wizard] Generated keystore : {result['keystorePath']}")
            print(f"[setup-wizard] Exported PEM cert  : {result['pemPath']}")
            print(f"[setup-wizard] Wrote signing cfg  : {result['propsPath']}")
            for sha in result["shas"]:
                print(f"[setup-wizard] Fingerprint        : {sha}")
            if result["gitignoreAdded"]:
                print(f"[setup-wizard] Updated .gitignore : {', '.join(result['gitignoreAdded'])}")
            if result["rnGradleSnippet"]:
                print("\n[setup-wizard] Optional React Native android/gradle.properties snippet:")
                print(result["rnGradleSnippet"].rstrip())
            return 0

        if args.cmd == "init-metadata":
            env = ensure_admob.load_env_file(args.env_file) if os.path.isfile(args.env_file) else {}
            meta_dir = _resolve_metadata_dir(args.project_dir, env, args.metadata_dir)
            result = init_metadata(
                project_root=args.project_dir,
                metadata_dir=meta_dir,
                locale=args.locale,
            )
            print(
                f"[setup-wizard] Metadata ready at {result['metadataDir']} "
                f"(created {len(result['created'])} file(s))."
            )
            return 0

        if args.cmd == "enable-apis":
            env = ensure_admob.load_env_file(args.env_file) if os.path.isfile(args.env_file) else {}
            project_id = _detect_project_id(args.project_dir, env, args.project_id)
            plan = build_enable_apis_plan(project_id)
            _print_enable_apis(plan)
            if args.apply:
                if not shutil.which("gcloud"):
                    print("[setup-wizard] ERROR: gcloud CLI not found on PATH.", file=sys.stderr)
                    return 1
                cmd = ["gcloud", "services", "enable", *REQUIRED_GCP_APIS]
                if project_id:
                    cmd.append(f"--project={project_id}")
                subprocess.check_call(cmd)
                print("[setup-wizard] Enabled required Google Cloud APIs.")
            return 0

        if args.cmd == "run":
            root = os.path.abspath(args.project_dir)
            if not os.path.isfile(args.env_file):
                init_env(
                    project_root=root,
                    env_file=args.env_file,
                    framework_override=args.framework,
                    contact_email=args.contact_email,
                )
                print(f"[setup-wizard] Created {args.env_file}")

            env = ensure_admob.load_env_file(args.env_file) if os.path.isfile(args.env_file) else {}
            meta_dir = _resolve_metadata_dir(root, env)
            if not os.path.isdir(meta_dir):
                init_metadata(project_root=root, metadata_dir=meta_dir)
                print(f"[setup-wizard] Scaffolded Play Store metadata at {meta_dir}")

            try:
                info = android_project.detect_project(root, explicit_framework=args.framework)
                try:
                    android_project.verify_signing(
                        root, info["framework"], env.get("ANDROID_KEYSTORE_PROPERTIES", "").strip()
                    )
                except Exception:
                    if not args.non_interactive and sys.stdin.isatty():
                        ans = input(
                            "[setup-wizard] Release signing not configured. Generate a dedicated upload keystore now? [y/N]: "
                        ).strip().lower()
                        if ans in ("y", "yes"):
                            res = init_keystore(project_root=root, framework_override=args.framework)
                            print(f"[setup-wizard] Generated keystore: {res['keystorePath']}")
            except Exception as exc:
                print(f"[setup-wizard] WARN: {exc}")

            project_id = _detect_project_id(root, env)
            _print_enable_apis(build_enable_apis_plan(project_id))

            if args.client_json.strip():
                oauth_cmd = [
                    sys.executable,
                    os.path.join(SCRIPT_DIR, "google_oauth_setup.py"),
                    "--client-json",
                    args.client_json.strip(),
                    "--profile",
                    "all",
                    "--write-web-env",
                    "--android-env",
                    args.env_file,
                    "--project-dir",
                    root,
                ]
                if args.client_secret.strip():
                    oauth_cmd.extend(["--client-secret", args.client_secret.strip()])
                subprocess.check_call(oauth_cmd)

            report = run_doctor(
                project_root=root,
                framework_override=args.framework,
                env_file=args.env_file,
            )
            print_doctor_report(report)
            print("\n[setup-wizard] When ready:")
            print("  1. First build (manual Play Console bootstrap): ./deploy/android/publish.sh --build-only --bump none")
            print("  2. Verify release plan                        : ./deploy/android/publish.sh --dry-run")
            return 0 if report["ready"] else 1

    except Exception as exc:
        print(f"[setup-wizard] ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
