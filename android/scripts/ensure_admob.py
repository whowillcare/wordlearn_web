#!/usr/bin/env python3
"""Ensure Android AdMob App ID & Ad Units are resolved (via API or .env) for release builds."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

import google_oauth_setup


ADMOB_API_BASE = "https://admob.googleapis.com/v1beta"
GOOGLE_OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"


def parse_bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    trimmed = value.strip().lower()
    if not trimmed:
        return default
    if trimmed in {"1", "true", "yes", "on"}:
        return True
    if trimmed in {"0", "false", "no", "off"}:
        return False
    return default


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
                (val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")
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


def normalize_publisher_id(raw: str, app_id: str = "") -> str:
    cleaned = raw.strip()
    if not cleaned and "~" in app_id:
        cleaned = app_id.split("~", 1)[0]
    if not cleaned:
        return ""
    if cleaned.startswith("ca-app-pub-"):
        return f"pub-{cleaned[len('ca-app-pub-'):]}"
    if cleaned.startswith("ca-pub-"):
        return cleaned[len("ca-") :]
    if cleaned.startswith("pub-"):
        return cleaned
    if cleaned.isdigit():
        return f"pub-{cleaned}"
    return cleaned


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


def resolve_oauth_token(
    cfg: dict[str, str],
    *,
    urlopen_fn: Callable[..., Any] = urllib.request.urlopen,
) -> str:
    direct = cfg.get("ADMOB_API_TOKEN", "").strip()
    if direct:
        return direct

    client_json = (
        cfg.get("ADMOB_OAUTH_CLIENT_JSON", "").strip()
        or cfg.get("GOOGLE_OAUTH_CLIENT_JSON", "").strip()
    )
    refresh_token = (
        cfg.get("ADMOB_OAUTH_REFRESH_TOKEN", "").strip()
        or cfg.get("GOOGLE_OAUTH_REFRESH_TOKEN", "").strip()
    )
    client_id = cfg.get("ADMOB_OAUTH_CLIENT_ID", "").strip()
    client_secret = cfg.get("ADMOB_OAUTH_CLIENT_SECRET", "").strip()
    token_uri = GOOGLE_OAUTH_TOKEN_URL

    if client_json and not (client_id and client_secret):
        resolved_path = client_json
        if not os.path.isabs(resolved_path):
            deploy_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            cand = os.path.join(deploy_dir, resolved_path)
            if os.path.isfile(cand):
                resolved_path = cand
        parsed = google_oauth_setup.load_oauth_client_json(resolved_path)
        client_id = parsed["client_id"]
        client_secret = parsed["client_secret"]
        token_uri = parsed["token_uri"]

    if client_id and client_secret and refresh_token:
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
        token = str(data.get("access_token") or "").strip()
        if not token:
            raise RuntimeError("OAuth token exchange succeeded without access_token")
        return token

    return ""


def list_ad_units(
    pub_id: str,
    token: str,
    *,
    urlopen_fn: Callable[..., Any] = urllib.request.urlopen,
) -> list[dict[str, Any]]:
    units: list[dict[str, Any]] = []
    page_token = ""
    base_url = f"{ADMOB_API_BASE}/accounts/{urllib.parse.quote(pub_id, safe='')}/adUnits"
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}

    while True:
        url = base_url
        if page_token:
            url = f"{base_url}?{urllib.parse.urlencode({'pageToken': page_token})}"
        data = _http_json(url, method="GET", headers=headers, urlopen_fn=urlopen_fn)
        batch = data.get("adUnits") or []
        if isinstance(batch, list):
            units.extend(batch)
        page_token = str(data.get("nextPageToken") or "").strip()
        if not page_token:
            break

    return units


def create_ad_unit(
    pub_id: str,
    token: str,
    *,
    app_id: str,
    display_name: str,
    ad_format: str,
    urlopen_fn: Callable[..., Any] = urllib.request.urlopen,
) -> dict[str, Any]:
    url = f"{ADMOB_API_BASE}/accounts/{urllib.parse.quote(pub_id, safe='')}/adUnits"
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    payload = json.dumps(
        {
            "displayName": display_name,
            "appId": app_id,
            "adFormat": ad_format,
            "adTypes": ["RICH_MEDIA", "VIDEO"],
        }
    ).encode("utf-8")
    return _http_json(url, method="POST", headers=headers, body=payload, urlopen_fn=urlopen_fn)


def resolve_admob_config(
    cfg: dict[str, str],
    *,
    dry_run: bool = False,
    strict: bool = False,
    urlopen_fn: Callable[..., Any] = urllib.request.urlopen,
) -> tuple[dict[str, Any], dict[str, str]]:
    app_id = cfg.get("ADMOB_ANDROID_APP_ID", "").strip()
    pub_id = normalize_publisher_id(cfg.get("ADMOB_PUBLISHER_ID", ""), app_id)
    units = {
        "banner": cfg.get("ADMOB_ANDROID_BANNER_UNIT_ID", "").strip(),
        "interstitial": cfg.get("ADMOB_ANDROID_INTERSTITIAL_UNIT_ID", "").strip(),
        "rewarded": cfg.get("ADMOB_ANDROID_REWARDED_UNIT_ID", "").strip(),
    }
    any_configured = bool(app_id or pub_id or any(units.values()))
    enabled = parse_bool(cfg.get("ADMOB_ENABLED"), default=any_configured)
    auto_create = parse_bool(cfg.get("ADMOB_AUTO_CREATE"), default=True)

    if not enabled:
        return (
            {
                "enabled": False,
                "publisherId": "",
                "appId": "",
                "units": {},
            },
            {},
        )

    unit_specs = {
        "banner": (
            cfg.get("ADMOB_BANNER_UNIT_NAME", "").strip() or "Android Banner",
            "BANNER",
            "ADMOB_ANDROID_BANNER_UNIT_ID",
        ),
        "interstitial": (
            cfg.get("ADMOB_INTERSTITIAL_UNIT_NAME", "").strip()
            or "Android Interstitial",
            "INTERSTITIAL",
            "ADMOB_ANDROID_INTERSTITIAL_UNIT_ID",
        ),
        "rewarded": (
            cfg.get("ADMOB_REWARDED_UNIT_NAME", "").strip()
            or "Android Rewarded",
            "REWARDED",
            "ADMOB_ANDROID_REWARDED_UNIT_ID",
        ),
    }

    env_updates: dict[str, str] = {}
    missing_keys = [k for k, v in units.items() if not v]

    if missing_keys and pub_id:
        try:
            token = resolve_oauth_token(cfg, urlopen_fn=urlopen_fn)
        except Exception as exc:
            msg = f"AdMob OAuth token exchange failed: {exc}"
            if strict:
                raise RuntimeError(msg) from exc
            print(f"[ensure_admob] WARN: {msg}", file=sys.stderr)
            token = ""

        if token:
            try:
                existing = list_ad_units(pub_id, token, urlopen_fn=urlopen_fn)
                by_key: dict[tuple[str, str], str] = {}
                for unit in existing:
                    u_app = str(unit.get("appId") or "").strip()
                    if app_id and u_app and u_app != app_id:
                        continue
                    dname = str(unit.get("displayName") or "").strip().lower()
                    u_fmt = str(unit.get("adFormat") or "").strip().upper()
                    unit_id = str(unit.get("adUnitId") or "").strip()
                    if dname and u_fmt and unit_id:
                        by_key[(dname, u_fmt)] = unit_id

                for key in list(missing_keys):
                    target_name, ad_format, env_key = unit_specs[key]
                    found = by_key.get((target_name.lower(), ad_format))
                    if found:
                        units[key] = found
                        env_updates[env_key] = found
                        print(
                            f"[ensure_admob] Found existing AdMob {ad_format} unit '{target_name}' -> {found}"
                        )
                        continue

                    if auto_create and not dry_run and app_id:
                        created = create_ad_unit(
                            pub_id,
                            token,
                            app_id=app_id,
                            display_name=target_name,
                            ad_format=ad_format,
                            urlopen_fn=urlopen_fn,
                        )
                        unit_id = str(created.get("adUnitId") or "").strip()
                        if unit_id:
                            units[key] = unit_id
                            env_updates[env_key] = unit_id
                            print(
                                f"[ensure_admob] Created AdMob {ad_format} unit '{target_name}' -> {unit_id}"
                            )
            except urllib.error.HTTPError as exc:
                err_body = ""
                try:
                    err_body = exc.read().decode("utf-8", errors="replace").strip()
                except Exception:
                    pass
                if exc.code == 403:
                    msg = (
                        "AdMob API returned HTTP 403 (adUnits.create requires limited-access approval). "
                        "Create Banner/Interstitial/Rewarded ad units in AdMob Console and set "
                        "ADMOB_ANDROID_*_UNIT_ID in .env, or omit to use Google test unit IDs."
                    )
                else:
                    msg = f"AdMob API HTTP {exc.code}: {err_body or exc.reason}"
                if strict:
                    raise RuntimeError(msg) from exc
                print(f"[ensure_admob] WARN: {msg}", file=sys.stderr)
            except Exception as exc:
                msg = f"AdMob API lookup/create failed: {exc}"
                if strict:
                    raise RuntimeError(msg) from exc
                print(f"[ensure_admob] WARN: {msg}", file=sys.stderr)

    return (
        {
            "enabled": True,
            "publisherId": pub_id,
            "appId": app_id,
            "units": {k: v for k, v in units.items() if v},
        },
        env_updates,
    )


def write_back_env(env_path: str, updates: dict[str, str]) -> None:
    if not env_path or not os.path.isfile(env_path) or not updates:
        return
    with open(env_path, "r", encoding="utf-8") as handle:
        lines = handle.read().splitlines()

    remaining = dict(updates)
    out_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        replaced = False
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in remaining:
                out_lines.append(f'{key}="{remaining.pop(key)}"')
                replaced = True
        if not replaced:
            out_lines.append(line)
    for key, val in remaining.items():
        out_lines.append(f'{key}="{val}"')

    with open(env_path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(out_lines) + "\n")


def write_shell_env_out(out_path: str, config: dict[str, Any]) -> None:
    units = config.get("units") or {}
    pairs = {
        "ADMOB_ANDROID_APP_ID": config.get("appId") or "",
        "ADMOB_ANDROID_BANNER_UNIT_ID": units.get("banner") or "",
        "ADMOB_ANDROID_INTERSTITIAL_UNIT_ID": units.get("interstitial") or "",
        "ADMOB_ANDROID_REWARDED_UNIT_ID": units.get("rewarded") or "",
    }
    with open(out_path, "w", encoding="utf-8") as handle:
        for k, v in pairs.items():
            handle.write(f"{k}={shlex.quote(str(v))}\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Resolve or provision Android AdMob App ID and Ad Units."
    )
    parser.add_argument("--env-file", default="", help="Path to deploy/android/.env")
    parser.add_argument("--write-env-out", default="", help="Write shell-sourceable AdMob exports")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args(argv)

    cfg = merge_env(args.env_file or None)
    try:
        resolved, updates = resolve_admob_config(cfg, dry_run=args.dry_run, strict=args.strict)
    except Exception as exc:
        print(f"[ensure_admob] ERROR: {exc}", file=sys.stderr)
        return 1

    if not resolved.get("enabled"):
        print("[ensure_admob] AdMob overrides not configured; using AndroidManifest default & test unit IDs.")
    else:
        print(
            f"[ensure_admob] AdMob enabled: publisher={resolved['publisherId'] or '<unset>'} "
            f"appId={resolved['appId'] or '<manifest-default>'} "
            f"units={json.dumps(resolved['units'])}"
        )

    if not args.dry_run:
        if parse_bool(cfg.get("ADMOB_WRITE_BACK_ENV"), default=False) and args.env_file and updates:
            write_back_env(args.env_file, updates)
            print(f"[ensure_admob] Updated {args.env_file} with resolved AdMob unit IDs.")
        if args.write_env_out:
            write_shell_env_out(args.write_env_out, resolved)

    return 0


if __name__ == "__main__":
    sys.exit(main())
