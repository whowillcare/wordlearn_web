#!/usr/bin/env python3
"""Configure Firebase Web SDK settings, Option A auth proxy, and authorizedDomains."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

FIREBASE_ENV_TO_JS_KEY: tuple[tuple[str, str], ...] = (
    ("FIREBASE_WEB_API_KEY", "apiKey"),
    ("FIREBASE_WEB_AUTH_DOMAIN", "authDomain"),
    ("FIREBASE_WEB_PROJECT_ID", "projectId"),
    ("FIREBASE_WEB_STORAGE_BUCKET", "storageBucket"),
    ("FIREBASE_WEB_MESSAGING_SENDER_ID", "messagingSenderId"),
    ("FIREBASE_WEB_APP_ID", "appId"),
    ("FIREBASE_WEB_MEASUREMENT_ID", "measurementId"),
)

GOOGLE_OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
IDENTITY_TOOLKIT_ADMIN_BASE = "https://identitytoolkit.googleapis.com/admin/v2"
PROXY_FILENAME = ".firebase-auth-proxy.conf"

_PROJECT_ID_RE = re.compile(r"^[a-z0-9-]+$")
_INIT_APP_RE = re.compile(
    r"(firebase\.initializeApp\(\s*)\{(?P<body>.*?)\}(\s*\)\s*;?)",
    re.DOTALL,
)
_KV_RE = re.compile(
    r"""(?P<key>[A-Za-z_][A-Za-z0-9_]*)\s*:\s*(?P<quote>['"])(?P<val>[^'"]*)(?P=quote)"""
)


def load_env_file(env_path: str | None) -> dict[str, str]:
    values: dict[str, str] = {}
    if not env_path or not os.path.isfile(env_path):
        return values
    with open(env_path, "r", encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export ") :].strip()
            if "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if len(val) >= 2 and (
                (val[0] == '"' and val[-1] == '"')
                or (val[0] == "'" and val[-1] == "'")
            ):
                val = val[1:-1]
            values[key] = val
    return values


def merge_env(env_path: str | None) -> dict[str, str]:
    merged = load_env_file(env_path)
    for key, val in os.environ.items():
        if val != "" or key not in merged:
            merged[key] = val
    return merged


def extract_host(raw: str) -> str:
    cleaned = raw.strip()
    if not cleaned:
        return ""
    if "://" in cleaned:
        parsed = urllib.parse.urlparse(cleaned)
        return (parsed.hostname or "").strip().lower()
    cleaned = cleaned.split("/", 1)[0].split(":", 1)[0].strip().lower()
    return cleaned


def is_custom_auth_domain(auth_domain: str) -> bool:
    host = extract_host(auth_domain)
    if not host:
        return False
    if host in {"localhost", "127.0.0.1", "::1"}:
        return False
    if host.endswith(".firebaseapp.com") or host.endswith(".web.app"):
        return False
    return True


def extract_firebase_overrides(env: dict[str, str]) -> dict[str, str]:
    overrides: dict[str, str] = {}
    for env_key, js_key in FIREBASE_ENV_TO_JS_KEY:
        raw = str(env.get(env_key) or "").strip()
        if raw:
            overrides[js_key] = raw
    return overrides


def mask_secret(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        return "<unset>"
    if len(cleaned) <= 6:
        return "***"
    return f"{cleaned[:6]}..."


def parse_js_object_kv(body: str) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for match in _KV_RE.finditer(body):
        parsed[match.group("key")] = match.group("val")
    return parsed


def parse_service_worker_config(content: str) -> dict[str, str]:
    match = _INIT_APP_RE.search(content)
    if not match:
        return {}
    return parse_js_object_kv(match.group("body"))


def rewrite_service_worker_content(content: str, overrides: dict[str, str]) -> str:
    match = _INIT_APP_RE.search(content)
    if not match:
        raise ValueError(
            "Could not locate firebase.initializeApp({...}) block in service worker."
        )
    existing = parse_js_object_kv(match.group("body"))
    merged: dict[str, str] = {}
    for _, js_key in FIREBASE_ENV_TO_JS_KEY:
        val = overrides.get(js_key) or existing.get(js_key, "")
        if val:
            merged[js_key] = val
    for extra_key, extra_val in existing.items():
        if extra_key not in merged and extra_val:
            merged[extra_key] = extra_val

    formatted_obj = json.dumps(merged, indent=2)
    replacement = f"{match.group(1)}{formatted_obj}{match.group(3)}"
    return content[: match.start()] + replacement + content[match.end() :]


def render_nginx_auth_proxy(project_id: str) -> str:
    cleaned = project_id.strip()
    if not _PROJECT_ID_RE.match(cleaned):
        raise ValueError(
            f"Invalid FIREBASE_WEB_PROJECT_ID '{project_id}'; expected lowercase alphanumeric/hyphen project ID."
        )
    upstream = f"https://{cleaned}.firebaseapp.com"
    upstream_host = f"{cleaned}.firebaseapp.com"
    return (
        "# Auto-generated by configure_firebase_web.py for custom FIREBASE_WEB_AUTH_DOMAIN\n"
        "location ^~ /__/auth/ {\n"
        f"    proxy_pass {upstream};\n"
        "    proxy_ssl_server_name on;\n"
        f"    proxy_set_header Host {upstream_host};\n"
        "    proxy_set_header X-Forwarded-Host $http_host;\n"
        "    proxy_set_header X-Forwarded-Proto $scheme;\n"
        "    proxy_set_header X-Real-IP $remote_addr;\n"
        "    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;\n"
        "}\n\n"
        "location ^~ /__/firebase/ {\n"
        f"    proxy_pass {upstream};\n"
        "    proxy_ssl_server_name on;\n"
        f"    proxy_set_header Host {upstream_host};\n"
        "    proxy_set_header X-Forwarded-Host $http_host;\n"
        "    proxy_set_header X-Forwarded-Proto $scheme;\n"
        "    proxy_set_header X-Real-IP $remote_addr;\n"
        "    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;\n"
        "}\n"
    )


def _http_json(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    urlopen_fn: Callable[..., Any] = urllib.request.urlopen,
) -> dict[str, Any]:
    req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    with urlopen_fn(req, timeout=20) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw else {}


def _load_oauth_client_creds(path: str) -> dict[str, str]:
    with open(path, "r", encoding="utf-8") as handle:
        raw = json.load(handle)
    section = raw.get("installed") or raw.get("web") if isinstance(raw, dict) else None
    if not isinstance(section, dict):
        raise ValueError(f"Unsupported OAuth client JSON structure: {path}")
    client_id = str(section.get("client_id") or "").strip()
    client_secret = str(section.get("client_secret") or "").strip()
    if not client_id or not client_secret:
        raise ValueError(f"OAuth client JSON missing client_id/client_secret: {path}")
    return {
        "client_id": client_id,
        "client_secret": client_secret,
        "token_uri": str(section.get("token_uri") or GOOGLE_OAUTH_TOKEN_URL),
    }


def _resolve_bearer_token(
    env: dict[str, str],
    *,
    urlopen_fn: Callable[..., Any] = urllib.request.urlopen,
) -> str:
    explicit = str(env.get("FIREBASE_AUTH_API_TOKEN") or "").strip()
    if explicit:
        return explicit

    refresh_token = str(env.get("ADSENSE_OAUTH_REFRESH_TOKEN") or "").strip()
    if not refresh_token:
        return ""

    client_id = str(env.get("ADSENSE_OAUTH_CLIENT_ID") or "").strip()
    client_secret = str(env.get("ADSENSE_OAUTH_CLIENT_SECRET") or "").strip()
    token_uri = GOOGLE_OAUTH_TOKEN_URL

    client_json = str(env.get("ADSENSE_OAUTH_CLIENT_JSON") or "").strip()
    if (not client_id or not client_secret) and client_json and os.path.isfile(client_json):
        creds = _load_oauth_client_creds(client_json)
        client_id = client_id or creds["client_id"]
        client_secret = client_secret or creds["client_secret"]
        token_uri = creds["token_uri"]

    if not client_id or not client_secret:
        return ""

    payload = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
    ).encode("utf-8")
    data = _http_json(
        token_uri,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        body=payload,
        urlopen_fn=urlopen_fn,
    )
    return str(data.get("access_token") or "").strip()


def sync_authorized_domains(
    project_id: str,
    target_domains: list[str],
    env: dict[str, str],
    *,
    dry_run: bool = False,
    strict: bool = False,
    urlopen_fn: Callable[..., Any] = urllib.request.urlopen,
) -> bool:
    """Ensure target_domains are included in Firebase Auth authorizedDomains.

    Returns True when domains are already present or updated via API, False when skipped/failed.
    """
    cleaned_targets: list[str] = []
    for raw in target_domains:
        host = extract_host(raw)
        if host and host not in cleaned_targets:
            cleaned_targets.append(host)

    if not project_id or not cleaned_targets:
        return False

    if dry_run:
        print(
            "[wordlearn-firebase] [dry-run] Target Firebase Auth authorizedDomains: "
            f"{', '.join(cleaned_targets)}"
        )
        return False

    try:
        token = _resolve_bearer_token(env, urlopen_fn=urlopen_fn)
    except Exception as exc:
        msg = f"Could not refresh OAuth token for Firebase Auth authorizedDomains sync: {exc}"
        if strict:
            raise RuntimeError(msg) from exc
        print(f"[wordlearn-firebase] WARN: {msg}")
        return False

    if not token:
        print(
            "[wordlearn-firebase] Skipping Firebase Auth authorizedDomains sync "
            "(no FIREBASE_AUTH_API_TOKEN or ADSENSE_OAUTH_* credentials configured). "
            "Run deploy/android/scripts/google_oauth_setup.py --profile web or verify "
            f"domains in Firebase Console -> Authentication -> Settings -> Authorized domains: "
            f"{', '.join(cleaned_targets)}"
        )
        return False

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    encoded_project = urllib.parse.quote(project_id, safe="")
    get_url = f"{IDENTITY_TOOLKIT_ADMIN_BASE}/projects/{encoded_project}/config"

    try:
        cfg = _http_json(get_url, method="GET", headers=headers, urlopen_fn=urlopen_fn)
        existing = [
            str(item).strip()
            for item in (cfg.get("authorizedDomains") or [])
            if str(item).strip()
        ]
        existing_lower = {item.lower() for item in existing}
        missing = [d for d in cleaned_targets if d.lower() not in existing_lower]

        if not missing:
            print(
                "[wordlearn-firebase] Firebase Auth authorizedDomains already includes: "
                f"{', '.join(cleaned_targets)}"
            )
            return True

        merged = [*existing, *missing]
        patch_url = f"{get_url}?updateMask=authorizedDomains"
        _http_json(
            patch_url,
            method="PATCH",
            headers=headers,
            body=json.dumps({"authorizedDomains": merged}).encode("utf-8"),
            urlopen_fn=urlopen_fn,
        )
        print(
            "[wordlearn-firebase] Added domain(s) to Firebase Auth authorizedDomains: "
            f"{', '.join(missing)}"
        )
        return True
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        msg = (
            f"Identity Toolkit API returned HTTP {exc.code} syncing authorizedDomains "
            f"({body or exc.reason}). Run google_oauth_setup.py --profile web "
            "(for identitytoolkit scope) or add domains manually in Firebase Console."
        )
        if strict:
            raise RuntimeError(msg) from exc
        print(f"[wordlearn-firebase] WARN: {msg}")
        return False
    except Exception as exc:
        msg = f"Failed to sync Firebase Auth authorizedDomains: {exc}"
        if strict:
            raise RuntimeError(msg) from exc
        print(f"[wordlearn-firebase] WARN: {msg}")
        return False


def print_cloud_console_oauth_checklist(project_id: str, auth_domain: str) -> None:
    host = extract_host(auth_domain)
    if not host:
        return
    proj_qs = f"?project={urllib.parse.quote(project_id)}" if project_id else ""
    print(
        "[wordlearn-firebase] Custom authDomain Option A enabled "
        f"(nginx proxy -> https://{project_id}.firebaseapp.com).\n"
        "[wordlearn-firebase] One-time Google Cloud Console OAuth Web Client check "
        "(Google has no public API to modify standard OAuth Client URIs):\n"
        f"  1. Open: https://console.cloud.google.com/apis/credentials{proj_qs}\n"
        "  2. Edit your Firebase Web OAuth 2.0 Client ID ('Web client (auto created by Google Service)')\n"
        f"  3. Authorized JavaScript origins -> add: https://{host}\n"
        f"  4. Authorized redirect URIs       -> add: https://{host}/__/auth/handler"
    )


def run(args: argparse.Namespace) -> int:
    env = merge_env(args.env_file)
    overrides = extract_firebase_overrides(env)

    sw_config: dict[str, str] = {}
    sw_path = os.path.join(args.dist_dir, "firebase-messaging-sw.js") if args.dist_dir else ""
    if sw_path and os.path.isfile(sw_path):
        with open(sw_path, "r", encoding="utf-8") as handle:
            sw_config = parse_service_worker_config(handle.read())

    effective_project_id = (
        overrides.get("projectId") or sw_config.get("projectId") or ""
    ).strip()
    effective_auth_domain = extract_host(overrides.get("authDomain") or "")
    custom_auth = is_custom_auth_domain(effective_auth_domain)

    if overrides:
        if args.dry_run:
            print(
                "[wordlearn-firebase] [dry-run] Firebase Web overrides: "
                f"projectId={overrides.get('projectId', '<default>')}, "
                f"authDomain={overrides.get('authDomain', '<default>')}, "
                f"appId={overrides.get('appId', '<default>')}, "
                f"measurementId={overrides.get('measurementId', '<default>')}, "
                f"apiKey={mask_secret(overrides.get('apiKey', ''))}"
            )
        elif args.dist_dir:
            if not os.path.isfile(sw_path):
                print(
                    f"[wordlearn-firebase] Note: {sw_path} not found; skipping service worker rewrite."
                )
            else:
                with open(sw_path, "r", encoding="utf-8") as handle:
                    original = handle.read()
                updated = rewrite_service_worker_content(original, overrides)
                if updated != original:
                    with open(sw_path, "w", encoding="utf-8") as handle:
                        handle.write(updated)
                    print(
                        f"[wordlearn-firebase] Updated {sw_path} "
                        f"(appId={overrides.get('appId', '<unchanged>')}, "
                        f"measurementId={overrides.get('measurementId', '<unchanged>')})."
                    )
                else:
                    print(
                        f"[wordlearn-firebase] {sw_path} already matches Firebase Web overrides."
                    )
    else:
        print(
            "[wordlearn-firebase] No FIREBASE_WEB_* overrides set; using bundled defaults."
        )

    if custom_auth and effective_project_id:
        if args.dry_run:
            print(
                "[wordlearn-firebase] [dry-run] Option A nginx auth proxy would target: "
                f"https://{effective_project_id}.firebaseapp.com"
            )
        elif args.dist_dir:
            proxy_path = os.path.join(args.dist_dir, PROXY_FILENAME)
            proxy_content = render_nginx_auth_proxy(effective_project_id)
            with open(proxy_path, "w", encoding="utf-8") as handle:
                handle.write(proxy_content)
            print(
                f"[wordlearn-firebase] Wrote Option A nginx auth proxy snippet -> {proxy_path}"
            )
        print_cloud_console_oauth_checklist(effective_project_id, effective_auth_domain)
    elif not args.dry_run and args.dist_dir:
        proxy_path = os.path.join(args.dist_dir, PROXY_FILENAME)
        if os.path.isfile(proxy_path):
            os.remove(proxy_path)

    target_domains: list[str] = []
    web_host = extract_host(args.web_origin or "")
    if web_host:
        target_domains.append(web_host)
    if custom_auth and effective_auth_domain and effective_auth_domain not in target_domains:
        target_domains.append(effective_auth_domain)

    if target_domains and effective_project_id:
        sync_authorized_domains(
            effective_project_id,
            target_domains,
            env,
            dry_run=args.dry_run,
            strict=args.strict_auth_domains,
        )

    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Apply FIREBASE_WEB_* overrides, Option A auth proxy, and authorizedDomains."
    )
    parser.add_argument("--dist-dir", default="", help="Path to dist directory")
    parser.add_argument("--env-file", default="", help="Path to .env file")
    parser.add_argument(
        "--web-origin",
        default="",
        help="Public web origin or hostname (added to Firebase Auth authorizedDomains)",
    )
    parser.add_argument(
        "--strict-auth-domains",
        action="store_true",
        help="Fail if Identity Toolkit API authorizedDomains sync fails",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Inspect resolved overrides without modifying files",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    try:
        return run(parse_args(argv))
    except Exception as exc:
        print(f"[wordlearn-firebase] ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
