#!/usr/bin/env python3
"""Publish an Android App Bundle (.aab) and optional store listings to Google Play Console."""

from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

import google_oauth_setup


PLAY_API_BASE = "https://androidpublisher.googleapis.com/androidpublisher/v3"
PLAY_UPLOAD_BASE = "https://androidpublisher.googleapis.com/upload/androidpublisher/v3"
PLAY_SCOPE = "https://www.googleapis.com/auth/androidpublisher"
DEFAULT_TOKEN_URI = "https://oauth2.googleapis.com/token"
VALID_TRACKS = ("internal", "alpha", "beta", "production")
VALID_STATUSES = ("draft", "completed", "halted", "inProgress")
TRANSIENT_HTTP_CODES = frozenset({429, 500, 502, 503, 504})
LISTING_LIMITS = {
    "title": 30,
    "shortDescription": 80,
    "fullDescription": 4000,
}
SCREENSHOT_IMAGE_TYPES = (
    "phoneScreenshots",
    "sevenInchScreenshots",
    "tenInchScreenshots",
)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def sign_rs256(signing_input: bytes, private_key_pem: str) -> bytes:
    """Sign JWT bytes with RS256 using cryptography, falling back to openssl CLI."""
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding

        key = serialization.load_pem_private_key(
            private_key_pem.encode("utf-8"), password=None
        )
        return key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    except ImportError:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as kf:
            kf.write(private_key_pem)
            key_path = kf.name
        try:
            proc = subprocess.run(
                ["openssl", "dgst", "-sha256", "-sign", key_path],
                input=signing_input,
                capture_output=True,
                check=True,
            )
            return proc.stdout
        finally:
            try:
                os.remove(key_path)
            except OSError:
                pass


def load_service_account(sa_path: str) -> dict[str, Any]:
    if not sa_path or not os.path.isfile(sa_path):
        raise FileNotFoundError(f"Service account JSON not found: {sa_path}")
    with open(sa_path, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    for required in ("client_email", "private_key"):
        if not str(data.get(required) or "").strip():
            raise ValueError(f"Service account JSON missing required field '{required}'")
    return data


def build_jwt_assertion(
    service_account: dict[str, Any],
    *,
    now: int | None = None,
    scope: str = PLAY_SCOPE,
) -> str:
    ts = int(now if now is not None else time.time())
    token_uri = str(service_account.get("token_uri") or DEFAULT_TOKEN_URI)
    header = {"alg": "RS256", "typ": "JWT"}
    if service_account.get("private_key_id"):
        header["kid"] = service_account["private_key_id"]
    claims = {
        "iss": service_account["client_email"],
        "scope": scope,
        "aud": token_uri,
        "iat": ts,
        "exp": ts + 3600,
    }
    signing_input = (
        f"{_b64url(json.dumps(header, separators=(',', ':')).encode('utf-8'))}."
        f"{_b64url(json.dumps(claims, separators=(',', ':')).encode('utf-8'))}"
    ).encode("ascii")
    signature = sign_rs256(signing_input, str(service_account["private_key"]))
    return f"{signing_input.decode('ascii')}.{_b64url(signature)}"


def _http_request(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: int = 120,
    max_retries: int = 3,
    backoff_base: float = 2.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    urlopen_fn: Callable[..., Any] = urllib.request.urlopen,
) -> dict[str, Any]:
    for attempt in range(max_retries + 1):
        req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
        try:
            with urlopen_fn(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace").strip()
            except Exception:
                pass
            finally:
                try:
                    exc.close()
                except Exception:
                    pass
            if exc.code in TRANSIENT_HTTP_CODES and attempt < max_retries:
                delay = backoff_base * (2 ** attempt)
                print(
                    f"[play_publish] Transient HTTP {exc.code} on {method} {url}; "
                    f"retrying in {delay:.1f}s ({attempt + 1}/{max_retries})..."
                )
                sleep_fn(delay)
                continue
            raise RuntimeError(
                f"Google Play API {method} {url} failed with HTTP {exc.code}: {err_body or exc.reason}"
            ) from exc
        except urllib.error.URLError as exc:
            if attempt < max_retries:
                delay = backoff_base * (2 ** attempt)
                print(
                    f"[play_publish] Network error on {method} {url} ({exc.reason}); "
                    f"retrying in {delay:.1f}s ({attempt + 1}/{max_retries})..."
                )
                sleep_fn(delay)
                continue
            raise RuntimeError(
                f"Google Play API {method} {url} network error: {exc.reason}"
            ) from exc
    raise RuntimeError(f"Google Play API {method} {url} exhausted retries")


def fetch_access_token(
    service_account: dict[str, Any],
    *,
    urlopen_fn: Callable[..., Any] = urllib.request.urlopen,
) -> str:
    token_uri = str(service_account.get("token_uri") or DEFAULT_TOKEN_URI)
    assertion = build_jwt_assertion(service_account)
    body = urllib.parse.urlencode(
        {
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": assertion,
        }
    ).encode("utf-8")
    data = _http_request(
        token_uri,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        body=body,
        urlopen_fn=urlopen_fn,
    )
    token = str(data.get("access_token") or "").strip()
    if not token:
        raise RuntimeError("OAuth token response missing access_token")
    return token


def fetch_oauth_user_token(
    *,
    refresh_token: str,
    client_json_path: str = "",
    client_id: str = "",
    client_secret: str = "",
    token_uri: str = DEFAULT_TOKEN_URI,
    urlopen_fn: Callable[..., Any] = urllib.request.urlopen,
) -> str:
    if client_json_path:
        cfg = google_oauth_setup.load_oauth_client_json(client_json_path)
        client_id = cfg["client_id"]
        client_secret = cfg["client_secret"]
        token_uri = cfg["token_uri"]

    if not (client_id and client_secret and refresh_token):
        raise ValueError(
            "OAuth user auth requires client_json (or client_id + client_secret) and refresh_token."
        )

    body = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
    ).encode("utf-8")
    data = _http_request(
        token_uri,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        body=body,
        urlopen_fn=urlopen_fn,
    )
    token = str(data.get("access_token") or "").strip()
    if not token:
        raise RuntimeError("OAuth refresh token response missing access_token")
    return token


def resolve_play_access_token(
    *,
    service_account_path: str = "",
    oauth_client_json: str = "",
    oauth_refresh_token: str = "",
    oauth_client_id: str = "",
    oauth_client_secret: str = "",
    urlopen_fn: Callable[..., Any] = urllib.request.urlopen,
) -> tuple[str, str]:
    """Return (access_token, auth_label) using Service Account JSON or OAuth Client JSON."""
    if service_account_path.strip():
        sa = load_service_account(service_account_path.strip())
        token = fetch_access_token(sa, urlopen_fn=urlopen_fn)
        return token, f"service_account:{sa['client_email']}"

    if oauth_refresh_token.strip() and (
        oauth_client_json.strip() or (oauth_client_id.strip() and oauth_client_secret.strip())
    ):
        token = fetch_oauth_user_token(
            refresh_token=oauth_refresh_token.strip(),
            client_json_path=oauth_client_json.strip(),
            client_id=oauth_client_id.strip(),
            client_secret=oauth_client_secret.strip(),
            urlopen_fn=urlopen_fn,
        )
        label = (
            f"oauth:{google_oauth_setup.load_oauth_client_json(oauth_client_json.strip())['client_id']}"
            if oauth_client_json.strip()
            else f"oauth:{oauth_client_id.strip()}"
        )
        return token, label

    raise ValueError(
        "Missing Play Console credentials: supply --service-account JSON OR --oauth-client-json + --oauth-refresh-token."
    )


def collect_store_listings(metadata_dir: str) -> dict[str, dict[str, str]]:
    """Read title/short/full descriptions from <metadata_dir>/<locale>/."""
    listings: dict[str, dict[str, str]] = {}
    if not metadata_dir or not os.path.isdir(metadata_dir):
        return listings

    for entry in sorted(os.listdir(metadata_dir)):
        locale_dir = os.path.join(metadata_dir, entry)
        if not os.path.isdir(locale_dir):
            continue
        fields: dict[str, str] = {}
        mapping = {
            "title": "title.txt",
            "shortDescription": "short_description.txt",
            "fullDescription": "full_description.txt",
        }
        for api_key, filename in mapping.items():
            file_path = os.path.join(locale_dir, filename)
            if os.path.isfile(file_path):
                with open(file_path, "r", encoding="utf-8") as handle:
                    text = handle.read().strip()
                if text:
                    fields[api_key] = text
        if fields:
            listings[entry] = fields
    return listings


def validate_store_listings(listings: dict[str, dict[str, str]]) -> None:
    """Validate Play Store listing field character limits before uploading."""
    violations: list[str] = []
    for locale in sorted(listings.keys()):
        fields = listings[locale]
        for field_name, max_len in LISTING_LIMITS.items():
            val = fields.get(field_name, "")
            if len(val) > max_len:
                violations.append(
                    f"{locale}.{field_name} has {len(val)} chars (limit {max_len})"
                )
    if violations:
        raise ValueError(
            "Play Store listing validation failed: " + "; ".join(violations)
        )


def _find_single_image(images_dir: str, stem: str) -> str:
    if not images_dir or not os.path.isdir(images_dir):
        return ""
    for ext in (".png", ".jpg", ".jpeg"):
        cand = os.path.join(images_dir, f"{stem}{ext}")
        if os.path.isfile(cand):
            return cand
    return ""


def _find_screenshots(images_dir: str, subdir: str, limit: int = 8) -> list[str]:
    shot_dir = os.path.join(images_dir, subdir)
    if not os.path.isdir(shot_dir):
        return []
    files: list[str] = []
    for entry in sorted(os.listdir(shot_dir)):
        lower = entry.lower()
        if lower.endswith((".png", ".jpg", ".jpeg")):
            full = os.path.join(shot_dir, entry)
            if os.path.isfile(full):
                files.append(full)
    return files[:limit]


def collect_store_images(
    metadata_dir: str, locales: list[str]
) -> dict[str, dict[str, list[str]]]:
    """Collect per-locale (falling back to shared metadata_dir/images/) graphics."""
    result: dict[str, dict[str, list[str]]] = {}
    if not metadata_dir or not os.path.isdir(metadata_dir):
        return result

    shared_dir = os.path.join(metadata_dir, "images")
    for locale in sorted(locales):
        locale_dir = os.path.join(metadata_dir, locale, "images")
        per_type: dict[str, list[str]] = {}

        for image_type in ("icon", "featureGraphic"):
            found = _find_single_image(locale_dir, image_type) or _find_single_image(
                shared_dir, image_type
            )
            if found:
                per_type[image_type] = [found]

        for image_type in SCREENSHOT_IMAGE_TYPES:
            shots = _find_screenshots(locale_dir, image_type) or _find_screenshots(
                shared_dir, image_type
            )
            if shots:
                per_type[image_type] = shots

        if per_type:
            result[locale] = per_type
    return result


def _content_type_for_image(path: str) -> str:
    lower = path.lower()
    if lower.endswith((".jpg", ".jpeg")):
        return "image/jpeg"
    return "image/png"


def validate_publish_params(
    *,
    package_name: str,
    aab_path: str,
    track: str,
    status: str,
    user_fraction: float | None,
) -> None:
    if not package_name.strip():
        raise ValueError("package_name must not be empty")
    if aab_path and not os.path.isfile(aab_path):
        raise FileNotFoundError(f"App bundle (.aab) not found: {aab_path}")
    if not aab_path:
        raise FileNotFoundError("App bundle (.aab) path is required")
    if track not in VALID_TRACKS:
        raise ValueError(f"Invalid track '{track}'. Must be one of: {', '.join(VALID_TRACKS)}")
    if status not in VALID_STATUSES:
        raise ValueError(
            f"Invalid status '{status}'. Must be one of: {', '.join(VALID_STATUSES)}"
        )
    if status == "inProgress":
        if user_fraction is None or not (0.0 < user_fraction < 1.0):
            raise ValueError(
                "user_fraction between 0.0 and 1.0 (exclusive) is required when status='inProgress'"
            )
    elif user_fraction is not None:
        raise ValueError("user_fraction is only valid when status='inProgress'")


def load_products_catalog(products_path: str) -> list[dict[str, Any]]:
    if not products_path or not os.path.isfile(products_path):
        raise FileNotFoundError(f"Products catalog JSON not found: {products_path}")
    with open(products_path, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    raw_items = data.get("products") if isinstance(data, dict) else data
    if not isinstance(raw_items, list):
        raise ValueError(f"Invalid products catalog format in {products_path}")
    return [item for item in raw_items if isinstance(item, dict) and str(item.get("sku") or "").strip()]


def sync_in_app_products(
    *,
    package_name: str,
    products_path: str,
    service_account_path: str = "",
    oauth_client_json: str = "",
    oauth_refresh_token: str = "",
    oauth_client_id: str = "",
    oauth_client_secret: str = "",
    update_existing: bool = False,
    dry_run: bool = False,
    token: str | None = None,
    urlopen_fn: Callable[..., Any] = urllib.request.urlopen,
) -> dict[str, Any]:
    """Ensure managed in-app products (including VIP SKUs) exist in Play Console."""
    catalog = load_products_catalog(products_path)
    if dry_run:
        return {
            "dryRun": True,
            "packageName": package_name,
            "productSkus": [str(item["sku"]) for item in catalog],
            "updateExisting": update_existing,
        }

    if not token:
        token, _ = resolve_play_access_token(
            service_account_path=service_account_path,
            oauth_client_json=oauth_client_json,
            oauth_refresh_token=oauth_refresh_token,
            oauth_client_id=oauth_client_id,
            oauth_client_secret=oauth_client_secret,
            urlopen_fn=urlopen_fn,
        )

    pkg_escaped = urllib.parse.quote(package_name, safe="")
    auth_json_headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    existing_skus: set[str] = set()
    page_token = ""
    while True:
        list_url = f"{PLAY_API_BASE}/applications/{pkg_escaped}/inappproducts"
        if page_token:
            list_url = f"{list_url}?{urllib.parse.urlencode({'token': page_token})}"
        try:
            resp = _http_request(
                list_url,
                method="GET",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                urlopen_fn=urlopen_fn,
            )
        except RuntimeError as exc:
            msg = str(exc)
            if "HTTP 404" in msg:
                resp = {}
            elif "HTTP 403" in msg:
                raise RuntimeError(
                    f"{msg}. Ensure Play Console Merchant Profile is active and Service Account has Monetization permissions."
                ) from exc
            else:
                raise

        for item in resp.get("inappproduct") or []:
            sku = str(item.get("sku") or "").strip()
            if sku:
                existing_skus.add(sku)

        page_token = str((resp.get("tokenPagination") or {}).get("nextPageToken") or "").strip()
        if not page_token:
            break

    created: list[str] = []
    updated: list[str] = []
    skipped: list[str] = []

    for item in catalog:
        sku = str(item["sku"]).strip()
        payload = dict(item)
        payload["packageName"] = package_name
        body_bytes = json.dumps(payload).encode("utf-8")

        if sku in existing_skus:
            if not update_existing:
                skipped.append(sku)
                print(f"[play_publish] Existing IAP product kept as-is: {sku}")
                continue
            patch_url = (
                f"{PLAY_API_BASE}/applications/{pkg_escaped}/inappproducts/"
                f"{urllib.parse.quote(sku, safe='')}?autoConvertMissingPrices=true"
            )
            _http_request(
                patch_url,
                method="PATCH",
                headers=auth_json_headers,
                body=body_bytes,
                urlopen_fn=urlopen_fn,
            )
            updated.append(sku)
            print(f"[play_publish] Updated IAP product: {sku}")
        else:
            insert_url = (
                f"{PLAY_API_BASE}/applications/{pkg_escaped}/inappproducts"
                "?autoConvertMissingPrices=true"
            )
            _http_request(
                insert_url,
                method="POST",
                headers=auth_json_headers,
                body=body_bytes,
                urlopen_fn=urlopen_fn,
            )
            created.append(sku)
            print(f"[play_publish] Created IAP product: {sku}")

    return {"created": created, "updated": updated, "skipped": skipped}


def publish_to_play_console(
    *,
    package_name: str,
    aab_path: str,
    service_account_path: str = "",
    oauth_client_json: str = "",
    oauth_refresh_token: str = "",
    oauth_client_id: str = "",
    oauth_client_secret: str = "",
    track: str = "internal",
    status: str = "draft",
    user_fraction: float | None = None,
    release_name: str = "",
    release_notes: str = "",
    metadata_dir: str = "",
    sync_metadata: bool = False,
    sync_images: bool = True,
    contact_email: str = "",
    contact_website: str = "",
    default_language: str = "en-US",
    products_path: str = "",
    sync_products: bool = False,
    update_existing_products: bool = False,
    validate_only: bool = False,
    dry_run: bool = False,
    urlopen_fn: Callable[..., Any] = urllib.request.urlopen,
) -> dict[str, Any]:
    validate_publish_params(
        package_name=package_name,
        aab_path=aab_path,
        track=track,
        status=status,
        user_fraction=user_fraction,
    )
    listings = collect_store_listings(metadata_dir) if sync_metadata else {}
    if listings:
        validate_store_listings(listings)
    images = (
        collect_store_images(metadata_dir, sorted(listings.keys()))
        if sync_metadata and sync_images and listings
        else {}
    )
    catalog = load_products_catalog(products_path) if sync_products and products_path else []

    if dry_run:
        auth_mode = (
            f"service_account:{load_service_account(service_account_path)['client_email']}"
            if service_account_path.strip()
            else f"oauth:{google_oauth_setup.load_oauth_client_json(oauth_client_json)['client_id']}"
            if oauth_client_json.strip() and oauth_refresh_token.strip()
            else "oauth:client_id"
            if oauth_client_id.strip() and oauth_client_secret.strip() and oauth_refresh_token.strip()
            else "<unconfigured>"
        )
        image_summary = {
            locale: {img_type: len(paths) for img_type, paths in img_map.items()}
            for locale, img_map in sorted(images.items())
        }
        summary = {
            "dryRun": True,
            "packageName": package_name,
            "aabPath": aab_path,
            "track": track,
            "status": status,
            "userFraction": user_fraction,
            "releaseName": release_name,
            "syncMetadata": sync_metadata,
            "listingLocales": sorted(listings.keys()),
            "syncImages": sync_images,
            "imageUploads": image_summary,
            "contactWebsite": contact_website.strip(),
            "syncProducts": sync_products,
            "productSkus": [str(p["sku"]) for p in catalog],
            "validateOnly": validate_only,
            "authMode": auth_mode,
        }
        print(json.dumps(summary, indent=2))
        return summary

    token, _ = resolve_play_access_token(
        service_account_path=service_account_path,
        oauth_client_json=oauth_client_json,
        oauth_refresh_token=oauth_refresh_token,
        oauth_client_id=oauth_client_id,
        oauth_client_secret=oauth_client_secret,
        urlopen_fn=urlopen_fn,
    )
    pkg_escaped = urllib.parse.quote(package_name, safe="")
    auth_json_headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    products_summary: dict[str, Any] = {}
    if sync_products and products_path:
        products_summary = sync_in_app_products(
            package_name=package_name,
            products_path=products_path,
            service_account_path=service_account_path,
            update_existing=update_existing_products,
            dry_run=False,
            token=token,
            urlopen_fn=urlopen_fn,
        )

    # 1. Insert edit
    try:
        edit = _http_request(
            f"{PLAY_API_BASE}/applications/{pkg_escaped}/edits",
            method="POST",
            headers=auth_json_headers,
            body=b"{}",
            urlopen_fn=urlopen_fn,
        )
    except RuntimeError as exc:
        err_text = str(exc)
        if "HTTP 404" in err_text or "Package not found" in err_text:
            raise RuntimeError(
                f"Package '{package_name}' does not exist in Google Play Console yet.\n"
                "Google Play Android Developer API v3 cannot create brand-new public apps from scratch — "
                "one-time Play Console setup is required:\n"
                "  1. Open https://play.google.com/console/ -> All apps -> Create app\n"
                f"  2. Create the app and manually upload this first bundle once to Internal testing:\n"
                f"       {aab_path}\n"
                "     (This registers package name and Google Play App Signing.)\n"
                "  3. Re-run `./deploy/android/publish.sh --skip-flutter-build` to automatically sync "
                "all future builds, localized listings, icons, feature graphics, and IAP products.\n"
                f"Original API error: {err_text}"
            ) from exc
        raise
    edit_id = str(edit.get("id") or "").strip()
    if not edit_id:
        raise RuntimeError(f"Play edits.insert did not return edit id: {edit}")
    print(f"[play_publish] Opened edit {edit_id} for {package_name}")

    # 2. Upload App Bundle
    with open(aab_path, "rb") as aab_file:
        aab_bytes = aab_file.read()
    bundle = _http_request(
        f"{PLAY_UPLOAD_BASE}/applications/{pkg_escaped}/edits/{edit_id}/bundles?uploadType=media",
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/octet-stream",
            "Accept": "application/json",
        },
        body=aab_bytes,
        timeout=300,
        urlopen_fn=urlopen_fn,
    )
    version_code = bundle.get("versionCode")
    if version_code is None:
        raise RuntimeError(f"Play bundle upload did not return versionCode: {bundle}")
    print(f"[play_publish] Uploaded bundle versionCode={version_code} ({len(aab_bytes)} bytes)")

    # 3. Assign release to track
    release_obj: dict[str, Any] = {
        "versionCodes": [str(version_code)],
        "status": status,
    }
    if release_name:
        release_obj["name"] = release_name
    if user_fraction is not None:
        release_obj["userFraction"] = user_fraction
    if release_notes.strip():
        release_obj["releaseNotes"] = [
            {"language": "en-US", "text": release_notes.strip()[:500]}
        ]

    _http_request(
        f"{PLAY_API_BASE}/applications/{pkg_escaped}/edits/{edit_id}/tracks/{urllib.parse.quote(track, safe='')}",
        method="PUT",
        headers=auth_json_headers,
        body=json.dumps({"track": track, "releases": [release_obj]}).encode("utf-8"),
        urlopen_fn=urlopen_fn,
    )
    print(f"[play_publish] Updated track '{track}' with status='{status}'")

    # 4. Optional localized Play Store listings, app details & graphics sync
    if sync_metadata and listings:
        for locale, payload in listings.items():
            listing_body = dict(payload)
            listing_body["language"] = locale
            _http_request(
                f"{PLAY_API_BASE}/applications/{pkg_escaped}/edits/{edit_id}/listings/{urllib.parse.quote(locale, safe='')}",
                method="PUT",
                headers=auth_json_headers,
                body=json.dumps(listing_body).encode("utf-8"),
                urlopen_fn=urlopen_fn,
            )
        print(f"[play_publish] Synced Play Store listings for locales: {', '.join(sorted(listings))}")

        if contact_email.strip() or contact_website.strip():
            details_body: dict[str, str] = {"defaultLanguage": default_language or "en-US"}
            if contact_email.strip():
                details_body["contactEmail"] = contact_email.strip()
            if contact_website.strip():
                details_body["contactWebsite"] = contact_website.strip()
            _http_request(
                f"{PLAY_API_BASE}/applications/{pkg_escaped}/edits/{edit_id}/details",
                method="PATCH",
                headers=auth_json_headers,
                body=json.dumps(details_body).encode("utf-8"),
                urlopen_fn=urlopen_fn,
            )
            print(f"[play_publish] Updated app contact details (defaultLanguage={details_body['defaultLanguage']})")

        if sync_images and images:
            for locale in sorted(images.keys()):
                locale_esc = urllib.parse.quote(locale, safe="")
                for image_type, paths in images[locale].items():
                    type_esc = urllib.parse.quote(image_type, safe="")
                    try:
                        _http_request(
                            f"{PLAY_API_BASE}/applications/{pkg_escaped}/edits/{edit_id}/listings/{locale_esc}/{type_esc}",
                            method="DELETE",
                            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                            urlopen_fn=urlopen_fn,
                        )
                    except RuntimeError as exc:
                        if "HTTP 404" not in str(exc):
                            raise
                    for img_path in paths:
                        with open(img_path, "rb") as img_file:
                            img_bytes = img_file.read()
                        _http_request(
                            f"{PLAY_UPLOAD_BASE}/applications/{pkg_escaped}/edits/{edit_id}/listings/{locale_esc}/{type_esc}?uploadType=media",
                            method="POST",
                            headers={
                                "Authorization": f"Bearer {token}",
                                "Content-Type": _content_type_for_image(img_path),
                                "Accept": "application/json",
                            },
                            body=img_bytes,
                            timeout=120,
                            urlopen_fn=urlopen_fn,
                        )
            print(f"[play_publish] Uploaded Play Store graphics for locales: {', '.join(sorted(images))}")

    # 5. Validate & commit (unless validate_only)
    def _wrap_commit_error(exc: RuntimeError) -> RuntimeError:
        msg = str(exc)
        if "does not have a contact email address set" in msg:
            return RuntimeError(
                f"{msg}\n"
                "Hint: Set PLAY_CONTACT_EMAIL=\"you@example.com\" in deploy/android/.env "
                "(or pass --contact-email <email>) to set it via the Play API automatically, "
                "or configure it in Play Console under "
                "Grow users -> Store presence -> Store settings -> Store listing contact details."
            )
        return exc

    if validate_only:
        try:
            _http_request(
                f"{PLAY_API_BASE}/applications/{pkg_escaped}/edits/{edit_id}:validate",
                method="POST",
                headers=auth_json_headers,
                body=b"",
                urlopen_fn=urlopen_fn,
            )
        except RuntimeError as exc:
            raise _wrap_commit_error(exc) from exc
        print(f"[play_publish] Validated edit {edit_id} cleanly (not committed due to --validate-only)")
        committed = False
    else:
        try:
            _http_request(
                f"{PLAY_API_BASE}/applications/{pkg_escaped}/edits/{edit_id}:commit",
                method="POST",
                headers=auth_json_headers,
                body=b"",
                urlopen_fn=urlopen_fn,
            )
        except RuntimeError as exc:
            raise _wrap_commit_error(exc) from exc
        print(f"[play_publish] Committed edit {edit_id} to Play Console!")
        committed = True

    return {
        "editId": edit_id,
        "versionCode": version_code,
        "track": track,
        "status": status,
        "committed": committed,
        "listingLocales": sorted(listings.keys()),
        "products": products_summary,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Upload an Android App Bundle (.aab) to Google Play Console via Android Publisher API v3."
    )
    parser.add_argument("--aab", default="", help="Path to signed release .aab file")
    parser.add_argument("--package-name", required=True, help="Android applicationId")
    parser.add_argument("--service-account", default="", help="Path to service account JSON")
    parser.add_argument("--oauth-client-json", default="", help="Path to OAuth Client ID JSON")
    parser.add_argument("--oauth-refresh-token", default="", help="OAuth2 refresh token")
    parser.add_argument("--track", default="internal", choices=VALID_TRACKS)
    parser.add_argument("--status", default="draft", choices=VALID_STATUSES)
    parser.add_argument("--user-fraction", type=float, default=None)
    parser.add_argument("--release-name", default="")
    parser.add_argument("--release-notes", default="")
    parser.add_argument("--metadata-dir", default="")
    parser.add_argument("--sync-metadata", action="store_true")
    parser.add_argument("--skip-images", action="store_true")
    parser.add_argument("--contact-email", default="")
    parser.add_argument("--contact-website", default="")
    parser.add_argument("--default-language", default="en-US")
    parser.add_argument("--products-file", default="")
    parser.add_argument("--sync-products", action="store_true")
    parser.add_argument("--update-existing-products", action="store_true")
    parser.add_argument("--products-only", action="store_true")
    parser.add_argument("--validate-only", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    sa_path = args.service_account or os.environ.get("PLAY_SERVICE_ACCOUNT_JSON", "")
    oauth_json = args.oauth_client_json or os.environ.get("GOOGLE_OAUTH_CLIENT_JSON", "")
    oauth_refresh = args.oauth_refresh_token or os.environ.get("GOOGLE_OAUTH_REFRESH_TOKEN", "")

    try:
        if args.products_only:
            if not args.products_file:
                raise ValueError("--products-file is required with --products-only")
            res = sync_in_app_products(
                package_name=args.package_name,
                products_path=args.products_file,
                service_account_path=sa_path,
                oauth_client_json=oauth_json,
                oauth_refresh_token=oauth_refresh,
                update_existing=args.update_existing_products,
                dry_run=args.dry_run,
            )
            if args.dry_run:
                print(json.dumps(res, indent=2))
            return 0

        publish_to_play_console(
            package_name=args.package_name,
            aab_path=args.aab,
            service_account_path=sa_path,
            oauth_client_json=oauth_json,
            oauth_refresh_token=oauth_refresh,
            track=args.track,
            status=args.status,
            user_fraction=args.user_fraction,
            release_name=args.release_name,
            release_notes=args.release_notes,
            metadata_dir=args.metadata_dir,
            sync_metadata=args.sync_metadata,
            sync_images=not args.skip_images,
            contact_email=args.contact_email,
            contact_website=args.contact_website,
            default_language=args.default_language,
            products_path=args.products_file,
            sync_products=args.sync_products,
            update_existing_products=args.update_existing_products,
            validate_only=args.validate_only,
            dry_run=args.dry_run,
        )
        return 0
    except Exception as exc:
        print(f"[play_publish] ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
