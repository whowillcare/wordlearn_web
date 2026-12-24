#!/usr/bin/env python3
"""Ensure Google AdSense ad units exist and inject web ad configuration into dist/."""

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


ADSENSE_API_BASE = "https://adsense.googleapis.com/v2"
GOOGLE_OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_SELLER_TAG = "f08c47fec0942fa0"
ADS_MARKER_START = "<!-- WEB_ADS_START -->"
ADS_MARKER_END = "<!-- WEB_ADS_END -->"
AMP_BODY_MARKER_START = "<!-- WEB_AMP_ADS_START -->"
AMP_BODY_MARKER_END = "<!-- WEB_AMP_ADS_END -->"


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


def normalize_client_id(raw: str) -> tuple[str, str]:
    """Return (ca_pub_id, pub_id) normalized from ca-pub-..., pub-..., or digits."""
    cleaned = raw.strip()
    if not cleaned:
        return "", ""
    if cleaned.startswith("ca-pub-"):
        return cleaned, cleaned[len("ca-") :]
    if cleaned.startswith("pub-"):
        return f"ca-{cleaned}", cleaned
    if cleaned.isdigit():
        return f"ca-pub-{cleaned}", f"pub-{cleaned}"
    return cleaned, cleaned[len("ca-") :] if cleaned.startswith("ca-") else cleaned


def normalize_slot_id(raw: str) -> str:
    """Return bare numeric AdSense slot ID from raw value, resource name, or reportingDimensionId."""
    cleaned = raw.strip()
    if not cleaned:
        return ""
    if "/adunits/" in cleaned:
        cleaned = cleaned.rsplit("/adunits/", 1)[-1].strip()
    if ":" in cleaned:
        cleaned = cleaned.rsplit(":", 1)[-1].strip()
    return cleaned


def extract_slot_id(ad_unit: dict[str, Any]) -> str:
    name = str(ad_unit.get("name") or "").strip()
    if "/adunits/" in name:
        slot = normalize_slot_id(name)
        if slot:
            return slot
    reporting_id = str(ad_unit.get("reportingDimensionId") or "").strip()
    if reporting_id:
        return normalize_slot_id(reporting_id)
    return ""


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


def resolve_oauth_token(
    cfg: dict[str, str],
    *,
    urlopen_fn: Callable[..., Any] = urllib.request.urlopen,
) -> str:
    direct = cfg.get("ADSENSE_API_TOKEN", "").strip()
    if direct:
        return direct

    client_json = (
        cfg.get("ADSENSE_OAUTH_CLIENT_JSON", "").strip()
        or cfg.get("GOOGLE_OAUTH_CLIENT_JSON", "").strip()
    )
    refresh_token = (
        cfg.get("ADSENSE_OAUTH_REFRESH_TOKEN", "").strip()
        or cfg.get("GOOGLE_OAUTH_REFRESH_TOKEN", "").strip()
    )
    client_id = cfg.get("ADSENSE_OAUTH_CLIENT_ID", "").strip()
    client_secret = cfg.get("ADSENSE_OAUTH_CLIENT_SECRET", "").strip()
    token_uri = GOOGLE_OAUTH_TOKEN_URL

    if client_json and not (client_id and client_secret):
        resolved = client_json
        if not os.path.isabs(resolved):
            deploy_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            cand = os.path.join(deploy_dir, resolved)
            if os.path.isfile(cand):
                resolved = cand
        parsed = _load_oauth_client_creds(resolved)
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
            raise RuntimeError("OAuth token exchange succeeded without returning access_token")
        return token

    return ""


def list_ad_units(
    pub_id: str,
    ca_pub_id: str,
    token: str,
    *,
    urlopen_fn: Callable[..., Any] = urllib.request.urlopen,
) -> list[dict[str, Any]]:
    units: list[dict[str, Any]] = []
    page_token = ""
    base_url = (
        f"{ADSENSE_API_BASE}/accounts/{urllib.parse.quote(pub_id, safe='')}"
        f"/adclients/{urllib.parse.quote(ca_pub_id, safe='')}/adunits"
    )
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


def create_display_ad_unit(
    pub_id: str,
    ca_pub_id: str,
    token: str,
    display_name: str,
    *,
    urlopen_fn: Callable[..., Any] = urllib.request.urlopen,
) -> dict[str, Any]:
    url = (
        f"{ADSENSE_API_BASE}/accounts/{urllib.parse.quote(pub_id, safe='')}"
        f"/adclients/{urllib.parse.quote(ca_pub_id, safe='')}/adunits"
    )
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    payload = json.dumps(
        {
            "displayName": display_name,
            "state": "ACTIVE",
            "contentAdsSettings": {
                "type": "DISPLAY",
                "size": "320x50",
            },
        }
    ).encode("utf-8")
    return _http_json(url, method="POST", headers=headers, body=payload, urlopen_fn=urlopen_fn)


def resolve_ad_units(
    cfg: dict[str, str],
    *,
    dry_run: bool = False,
    strict: bool = False,
    urlopen_fn: Callable[..., Any] = urllib.request.urlopen,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Resolve AdSense config dict and newly discovered/created slot env updates."""
    raw_client_id = cfg.get("ADSENSE_CLIENT_ID", "").strip()
    enabled = parse_bool(cfg.get("ADS_ENABLED"), default=bool(raw_client_id))
    test_mode = parse_bool(cfg.get("ADSENSE_TEST_MODE"), default=False)
    auto_create = parse_bool(cfg.get("ADSENSE_AUTO_CREATE"), default=True)
    amp_auto_ads = parse_bool(cfg.get("ADSENSE_AMP_AUTO_ADS"), default=False)

    ca_pub_id, pub_id = normalize_client_id(raw_client_id)
    if not enabled or not ca_pub_id:
        return (
            {
                "enabled": False,
                "clientId": "",
                "pubId": "",
                "testMode": test_mode,
                "ampAutoAds": amp_auto_ads,
                "slots": {},
            },
            {},
        )

    unit_names = {
        "banner": cfg.get("ADSENSE_BANNER_UNIT_NAME", "").strip() or "Web Banner",
        "detail": cfg.get("ADSENSE_DETAIL_UNIT_NAME", "").strip() or "Web Detail",
    }
    raw_banner_slot = cfg.get("ADSENSE_BANNER_SLOT", "").strip()
    raw_detail_slot = cfg.get("ADSENSE_DETAIL_SLOT", "").strip()
    slots = {
        "banner": normalize_slot_id(raw_banner_slot),
        "detail": normalize_slot_id(raw_detail_slot),
    }
    discovered_env_updates: dict[str, str] = {}
    if raw_banner_slot and slots["banner"] != raw_banner_slot:
        discovered_env_updates["ADSENSE_BANNER_SLOT"] = slots["banner"]
    if raw_detail_slot and slots["detail"] != raw_detail_slot:
        discovered_env_updates["ADSENSE_DETAIL_SLOT"] = slots["detail"]
    missing_keys = [key for key, val in slots.items() if not val]

    if missing_keys:
        try:
            token = resolve_oauth_token(cfg, urlopen_fn=urlopen_fn)
        except Exception as exc:
            msg = f"AdSense OAuth token exchange failed: {exc}"
            if strict:
                raise RuntimeError(msg) from exc
            print(f"[ensure_ads] WARN: {msg}. Falling back to AdSense Auto Ads.", file=sys.stderr)
            token = ""

        if token:
            try:
                existing = list_ad_units(pub_id, ca_pub_id, token, urlopen_fn=urlopen_fn)
                by_name: dict[str, dict[str, Any]] = {}
                for unit in existing:
                    if str(unit.get("state") or "").upper() == "ARCHIVED":
                        continue
                    dname = str(unit.get("displayName") or "").strip().lower()
                    if dname and dname not in by_name:
                        by_name[dname] = unit

                for key in list(missing_keys):
                    target_name = unit_names[key]
                    matched = by_name.get(target_name.lower())
                    if matched:
                        slot_id = extract_slot_id(matched)
                        if slot_id:
                            slots[key] = slot_id
                            env_key = (
                                "ADSENSE_BANNER_SLOT" if key == "banner" else "ADSENSE_DETAIL_SLOT"
                            )
                            discovered_env_updates[env_key] = slot_id
                            print(
                                f"[ensure_ads] Found existing AdSense unit '{target_name}' -> slot {slot_id}"
                            )
                            continue

                    if auto_create and not dry_run:
                        created = create_display_ad_unit(
                            pub_id, ca_pub_id, token, target_name, urlopen_fn=urlopen_fn
                        )
                        slot_id = extract_slot_id(created)
                        if slot_id:
                            slots[key] = slot_id
                            env_key = (
                                "ADSENSE_BANNER_SLOT" if key == "banner" else "ADSENSE_DETAIL_SLOT"
                            )
                            discovered_env_updates[env_key] = slot_id
                            print(
                                f"[ensure_ads] Created AdSense Display unit '{target_name}' -> slot {slot_id}"
                            )
            except urllib.error.HTTPError as exc:
                err_body = ""
                try:
                    err_body = exc.read().decode("utf-8", errors="replace").strip()
                except Exception:
                    pass
                if exc.code == 403:
                    api_msg = ""
                    try:
                        parsed_err = json.loads(err_body) if err_body else {}
                        if isinstance(parsed_err, dict):
                            err_obj = parsed_err.get("error")
                            if isinstance(err_obj, dict):
                                api_msg = str(err_obj.get("message") or "").strip()
                    except Exception:
                        api_msg = ""
                    if "SERVICE_DISABLED" in err_body:
                        msg = (
                            f"AdSense API returned HTTP 403 (SERVICE_DISABLED): "
                            f"{api_msg or err_body or exc.reason}"
                        )
                    else:
                        detail = f" Google API message: {api_msg}" if api_msg else ""
                        msg = (
                            "AdSense API returned HTTP 403 (Google restricts "
                            "accounts.adclients.adunits.create to AdSense for Platforms accounts). "
                            "Create Display ad units in AdSense Console and set ADSENSE_BANNER_SLOT / "
                            "ADSENSE_DETAIL_SLOT in .env, or rely on Auto Ads via adsbygoogle.js + ads.txt."
                            f"{detail}"
                        )
                else:
                    msg = f"AdSense API HTTP {exc.code}: {err_body or exc.reason}"
                if strict:
                    raise RuntimeError(msg) from exc
                print(f"[ensure_ads] WARN: {msg}", file=sys.stderr)
            except Exception as exc:
                msg = f"AdSense API lookup/create failed: {exc}"
                if strict:
                    raise RuntimeError(msg) from exc
                print(f"[ensure_ads] WARN: {msg}", file=sys.stderr)

    clean_slots = {k: v for k, v in slots.items() if v}
    return (
        {
            "enabled": True,
            "clientId": ca_pub_id,
            "pubId": pub_id,
            "testMode": test_mode,
            "ampAutoAds": amp_auto_ads,
            "slots": clean_slots,
        },
        discovered_env_updates,
    )


def write_back_env_slots(env_path: str, updates: dict[str, str]) -> None:
    if not env_path or not os.path.isfile(env_path) or not updates:
        return
    with open(env_path, "r", encoding="utf-8") as handle:
        lines = handle.read().splitlines()

    remaining = dict(updates)
    new_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        replaced = False
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in remaining:
                new_lines.append(f'{key}="{remaining.pop(key)}"')
                replaced = True
        if not replaced:
            new_lines.append(line)

    for key, val in remaining.items():
        new_lines.append(f'{key}="{val}"')

    with open(env_path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(new_lines) + "\n")


def inject_ads_into_dist(dist_dir: str, ads_config: dict[str, Any]) -> None:
    if not ads_config.get("enabled") or not ads_config.get("clientId"):
        return
    if not os.path.isdir(dist_dir):
        raise FileNotFoundError(f"dist directory does not exist: {dist_dir}")

    ca_pub_id = ads_config["clientId"]
    pub_id = ads_config["pubId"]

    ads_txt_path = os.path.join(dist_dir, "ads.txt")
    with open(ads_txt_path, "w", encoding="utf-8") as handle:
        handle.write(f"google.com, {pub_id}, DIRECT, {GOOGLE_SELLER_TAG}\n")

    runtime_payload = {
        "enabled": True,
        "clientId": ca_pub_id,
        "testMode": bool(ads_config.get("testMode", False)),
        "slots": ads_config.get("slots") or {},
    }
    ads_config_path = os.path.join(dist_dir, "ads-config.json")
    with open(ads_config_path, "w", encoding="utf-8") as handle:
        json.dump(runtime_payload, handle, indent=2)
        handle.write("\n")

    index_path = os.path.join(dist_dir, "index.html")
    if not os.path.isfile(index_path):
        raise FileNotFoundError(f"index.html not found in dist directory: {index_path}")

    with open(index_path, "r", encoding="utf-8") as handle:
        html = handle.read()

    # Strip any previous injected blocks (current or legacy app-prefixed) so repeated runs stay idempotent.
    for start_pat, end_pat in (
        (r"<!--\s*(?:[A-Z0-9_]+_)?ADS_START\s*-->", r"<!--\s*(?:[A-Z0-9_]+_)?ADS_END\s*-->"),
        (r"<!--\s*(?:[A-Z0-9_]+_)?AMP_ADS_START\s*-->", r"<!--\s*(?:[A-Z0-9_]+_)?AMP_ADS_END\s*-->"),
    ):
        block_pattern = re.compile(rf"\s*{start_pat}.*?{end_pat}", re.DOTALL)
        html = block_pattern.sub("", html)

    amp_auto_ads = bool(ads_config.get("ampAutoAds", False))
    global_var = str(ads_config.get("globalVar") or "__WEB_ADS__").strip() or "__WEB_ADS__"
    runtime_json = json.dumps(runtime_payload, separators=(",", ":"))
    head_lines = [
        f"  {ADS_MARKER_START}",
        f'  <meta name="google-adsense-account" content="{ca_pub_id}">',
        f"  <script>window.{global_var} = {runtime_json};</script>",
        "  <script async"
        f' src="https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client={ca_pub_id}"'
        ' crossorigin="anonymous"></script>',
    ]
    if amp_auto_ads:
        head_lines.append(
            '  <script async custom-element="amp-auto-ads"'
            ' src="https://cdn.ampproject.org/v0/amp-auto-ads-0.1.js"></script>'
        )
    head_lines.append(f"  {ADS_MARKER_END}")
    snippet = "\n".join(head_lines)

    head_match = re.search(r"</head>", html, re.IGNORECASE)
    if not head_match:
        raise ValueError(f"Closing </head> tag not found in {index_path}")

    updated_html = f"{html[:head_match.start()]}{snippet}\n{html[head_match.start():]}"

    if amp_auto_ads:
        is_amp_doc = bool(
            re.search(r"<html\b[^>]*(?:\samp\b|\s⚡)", updated_html, re.IGNORECASE)
            or "cdn.ampproject.org/v0.js" in updated_html
        )
        if not is_amp_doc:
            print(
                "[ensure_ads] WARN: ADSENSE_AMP_AUTO_ADS is enabled, but index.html is a Flutter Web SPA "
                "(not an AMP HTML document with <html amp> + v0.js). AMP Auto Ads only activates on AMP pages; "
                "standard AdSense Auto Ads (adsbygoogle.js) is already included for Flutter Web.",
                file=sys.stderr,
            )

        body_match = re.search(r"<body\b[^>]*>", updated_html, re.IGNORECASE)
        if not body_match:
            raise ValueError(f"Opening <body> tag not found in {index_path}")
        amp_body_snippet = "\n".join(
            [
                "",
                f"  {AMP_BODY_MARKER_START}",
                '  <amp-auto-ads type="adsense"',
                f'          data-ad-client="{ca_pub_id}">',
                "  </amp-auto-ads>",
                f"  {AMP_BODY_MARKER_END}",
            ]
        )
        updated_html = (
            f"{updated_html[:body_match.end()]}{amp_body_snippet}{updated_html[body_match.end():]}"
        )

    with open(index_path, "w", encoding="utf-8") as handle:
        handle.write(updated_html)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Provision Google AdSense ad units and inject web ad config into dist/."
    )
    parser.add_argument("--dist-dir", default="", help="Path to built web dist directory")
    parser.add_argument("--env-file", default="", help="Path to .env file")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Resolve and validate ads configuration without modifying files or creating units",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Fail on AdSense API errors instead of falling back to Auto Ads",
    )
    parser.add_argument(
        "--print-json",
        action="store_true",
        help="Print resolved AdSense configuration JSON to stdout",
    )
    args = parser.parse_args(argv)

    cfg = merge_env(args.env_file or None)
    ads_config, updates = resolve_ad_units(cfg, dry_run=args.dry_run, strict=args.strict)

    if not ads_config.get("enabled"):
        print("[ensure_ads] Web ads disabled or ADSENSE_CLIENT_ID not configured; skipping.")
        return 0

    if args.print_json:
        print(json.dumps(ads_config, indent=2))
    else:
        slots_desc = ads_config.get("slots") or {}
        mode_desc = "display-slots + auto-ads" if slots_desc else "auto-ads only"
        print(
            f"[ensure_ads] AdSense enabled: client={ads_config['clientId']} "
            f"mode={mode_desc} slots={json.dumps(slots_desc)} "
            f"testMode={ads_config['testMode']} ampAutoAds={ads_config['ampAutoAds']}"
        )

    if args.dry_run:
        return 0

    if not args.dist_dir:
        print("[ensure_ads] ERROR: --dist-dir is required unless --dry-run is set.", file=sys.stderr)
        return 1

    if parse_bool(cfg.get("ADSENSE_WRITE_BACK_ENV"), default=False) and args.env_file and updates:
        write_back_env_slots(args.env_file, updates)
        print(f"[ensure_ads] Updated {args.env_file} with discovered/created slot IDs.")

    inject_ads_into_dist(args.dist_dir, ads_config)
    print(f"[ensure_ads] Injected ads.txt, ads-config.json, and index.html tags into {args.dist_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
