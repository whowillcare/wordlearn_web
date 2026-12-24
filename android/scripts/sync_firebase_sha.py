#!/usr/bin/env python3
"""Idempotently register Android SHA-1/SHA-256 fingerprints in Firebase and refresh google-services.json."""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from typing import Any, Callable

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import play_publish  # noqa: E402

FIREBASE_API_BASE = "https://firebase.googleapis.com/v1beta1"


def normalize_sha(raw: str) -> tuple[str, str]:
    """Return (lowercase_hex_no_colons, cert_type) for a SHA-1 or SHA-256 fingerprint."""
    cleaned = re.sub(r"[^0-9a-fA-F]", "", raw).lower()
    if len(cleaned) == 40:
        return cleaned, "SHA_1"
    if len(cleaned) == 64:
        return cleaned, "SHA_256"
    raise ValueError(
        f"Invalid SHA fingerprint '{raw}': expected 40 (SHA-1) or 64 (SHA-256) hex characters."
    )


def read_keystore_shas(props_path: str) -> list[str]:
    """Extract SHA-1 and SHA-256 fingerprints from an Android keystore.properties file."""
    if not props_path or not os.path.isfile(props_path):
        raise FileNotFoundError(f"keystore.properties not found: {props_path}")

    props: dict[str, str] = {}
    with open(props_path, "r", encoding="utf-8") as handle:
        for line in handle:
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            k, v = stripped.split("=", 1)
            props[k.strip()] = v.strip()

    store_file = (
        props.get("storeFile")
        or props.get("MYAPP_UPLOAD_STORE_FILE")
        or props.get("UPLOAD_STORE_FILE")
        or props.get("RELEASE_STORE_FILE")
        or ""
    )
    if not store_file:
        raise ValueError(f"storeFile (or MYAPP_UPLOAD_STORE_FILE) missing in {props_path}")

    key_alias = (
        props.get("keyAlias")
        or props.get("MYAPP_UPLOAD_KEY_ALIAS")
        or props.get("UPLOAD_KEY_ALIAS")
        or props.get("RELEASE_KEY_ALIAS")
        or ""
    )
    store_password = (
        props.get("storePassword")
        or props.get("MYAPP_UPLOAD_STORE_PASSWORD")
        or props.get("UPLOAD_STORE_PASSWORD")
        or props.get("RELEASE_STORE_PASSWORD")
        or ""
    )
    if not key_alias or not store_password:
        raise ValueError(
            f"keyAlias/storePassword (or MYAPP_UPLOAD_KEY_ALIAS/MYAPP_UPLOAD_STORE_PASSWORD) missing in {props_path}"
        )

    resolved = os.path.expanduser(store_file)
    if not os.path.isabs(resolved):
        base_dir = os.path.dirname(os.path.abspath(props_path))
        for cand in (
            os.path.join(base_dir, resolved),
            os.path.join(base_dir, "app", resolved),
            os.path.join(os.path.dirname(base_dir), resolved),
        ):
            if os.path.isfile(cand):
                resolved = cand
                break
    if not os.path.isfile(resolved):
        raise FileNotFoundError(f"Keystore file referenced by {props_path} not found: {store_file}")

    out = subprocess.check_output(
        [
            "keytool",
            "-list",
            "-v",
            "-keystore",
            resolved,
            "-alias",
            key_alias,
            "-storepass",
            store_password,
        ],
        text=True,
    )
    shas: list[str] = []
    for line in out.splitlines():
        m = re.search(r"SHA(?:1|256):\s*([0-9A-Fa-f:]+)", line)
        if m:
            shas.append(m.group(1))
    if not shas:
        raise RuntimeError(f"No SHA-1/SHA-256 fingerprints parsed from {resolved}")
    return shas


def _api_request(
    url: str,
    *,
    method: str = "GET",
    token: str,
    body: dict[str, Any] | None = None,
    urlopen_fn: Callable[..., Any] = urllib.request.urlopen,
) -> dict[str, Any]:
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen_fn(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace").strip()
        except Exception:
            pass
        raise RuntimeError(
            f"Firebase API {method} {url} failed with HTTP {exc.code}: {err_body or exc.reason}"
        ) from exc


def sync_firebase_shas(
    *,
    project_id: str,
    app_id: str,
    shas: list[str],
    token: str,
    download_config_path: str = "",
    urlopen_fn: Callable[..., Any] = urllib.request.urlopen,
) -> dict[str, Any]:
    base = f"{FIREBASE_API_BASE}/projects/{project_id}/androidApps/{app_id}"
    existing_resp = _api_request(f"{base}/sha", method="GET", token=token, urlopen_fn=urlopen_fn)
    existing_hashes = {
        str(cert.get("shaHash", "")).lower().replace(":", "")
        for cert in existing_resp.get("certificates") or []
    }

    added: list[dict[str, str]] = []
    skipped: list[dict[str, str]] = []

    for raw in shas:
        sha_hex, cert_type = normalize_sha(raw)
        if sha_hex in existing_hashes:
            skipped.append({"shaHash": sha_hex, "certType": cert_type})
            print(f"[sync_firebase_sha] Already registered ({cert_type}): {sha_hex}")
            continue
        try:
            _api_request(
                f"{base}/sha",
                method="POST",
                token=token,
                body={"shaHash": sha_hex, "certType": cert_type},
                urlopen_fn=urlopen_fn,
            )
        except RuntimeError as exc:
            msg = str(exc)
            if "HTTP 409" in msg and "different project" in msg.lower():
                raise RuntimeError(
                    f"{msg}\n"
                    "Hint: An Android OAuth client for this package + SHA fingerprint already "
                    "exists in another Google Cloud project (often an old project or Play/API "
                    "project). Open Google Cloud Console -> APIs & Services -> Credentials in "
                    "that other project and delete the duplicate Android OAuth client, then "
                    "re-run sync_firebase_sha.py."
                ) from exc
            raise
        existing_hashes.add(sha_hex)
        added.append({"shaHash": sha_hex, "certType": cert_type})
        print(f"[sync_firebase_sha] Registered ({cert_type}): {sha_hex}")

    config_written = ""
    if download_config_path:
        cfg_resp = _api_request(f"{base}/config", method="GET", token=token, urlopen_fn=urlopen_fn)
        b64 = str(cfg_resp.get("configFileContents") or "").strip()
        if not b64:
            raise RuntimeError(f"Firebase config response missing configFileContents: {cfg_resp}")
        decoded = base64.b64decode(b64)
        parent = os.path.dirname(os.path.abspath(download_config_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(download_config_path, "wb") as handle:
            handle.write(decoded)
        config_written = download_config_path
        print(f"[sync_firebase_sha] Updated {download_config_path} ({len(decoded)} bytes)")

    return {
        "projectId": project_id,
        "appId": app_id,
        "added": added,
        "skipped": skipped,
        "configWritten": config_written,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Register Android SHA-1/SHA-256 fingerprints in Firebase and refresh google-services.json."
    )
    parser.add_argument("--project-id", required=True, help="Firebase project ID")
    parser.add_argument("--app-id", required=True, help="Firebase Android mobilesdk_app_id")
    parser.add_argument("--oauth-client-json", default="", help="Path to OAuth Client ID JSON")
    parser.add_argument("--oauth-refresh-token", default="", help="OAuth2 refresh token")
    parser.add_argument("--service-account", default="", help="Path to Service Account JSON")
    parser.add_argument("--keystore-props", default="", help="Path to Android keystore.properties")
    parser.add_argument(
        "--sha",
        action="append",
        default=[],
        help="SHA-1 or SHA-256 fingerprint (repeatable)",
    )
    parser.add_argument(
        "--download-config",
        default="",
        help="Destination path for refreshed google-services.json",
    )
    args = parser.parse_args(argv)

    shas = list(args.sha)
    if args.keystore_props:
        shas.extend(read_keystore_shas(args.keystore_props))

    if not shas and not args.download_config:
        parser.error("Provide at least one --sha, --keystore-props, or --download-config.")

    token, _ = play_publish.resolve_play_access_token(
        service_account_path=args.service_account,
        oauth_client_json=args.oauth_client_json,
        oauth_refresh_token=args.oauth_refresh_token,
    )

    try:
        result = sync_firebase_shas(
            project_id=args.project_id,
            app_id=args.app_id,
            shas=shas,
            token=token,
            download_config_path=args.download_config,
        )
        print(json.dumps(result, indent=2))
        return 0
    except Exception as exc:
        print(f"[sync_firebase_sha] ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
