#!/usr/bin/env python3
"""Unified Google OAuth 2.0 (PKCE) & Firebase CLI setup helper for Flutter apps.

Authorizes one Google OAuth Desktop/Web Client ID JSON across:
  - Google Play Android Developer API (releases + IAP/VIP products)
  - Google AdMob API (Android/iOS ad units)
  - Google AdSense Management API (Web ad units)
  - Cloud Firestore & Firebase (server-side VIP entitlement management & rules)

Saves the resulting refresh token cleanly into `deploy/android/.env` (and
optionally `deploy/web/.env`), and verifies local Firebase CLI project config.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.server
import ipaddress
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from typing import Any, Callable


DEFAULT_AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
DEFAULT_TOKEN_URI = "https://oauth2.googleapis.com/token"
TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"

SCOPE_PLAY = "https://www.googleapis.com/auth/androidpublisher"
SCOPE_ADMOB = "https://www.googleapis.com/auth/admob.monetization"
SCOPE_ADSENSE = "https://www.googleapis.com/auth/adsense"
SCOPE_FIRESTORE = "https://www.googleapis.com/auth/datastore"
SCOPE_FIREBASE = "https://www.googleapis.com/auth/firebase"
SCOPE_IDENTITYTOOLKIT = "https://www.googleapis.com/auth/identitytoolkit"

SCOPE_PROFILES: dict[str, list[str]] = {
    "all": [
        SCOPE_PLAY,
        SCOPE_ADMOB,
        SCOPE_ADSENSE,
        SCOPE_FIRESTORE,
        SCOPE_FIREBASE,
        SCOPE_IDENTITYTOOLKIT,
    ],
    "android": [SCOPE_PLAY, SCOPE_ADMOB, SCOPE_FIRESTORE, SCOPE_FIREBASE],
    "play": [SCOPE_PLAY],
    "admob": [SCOPE_ADMOB],
    "web": [SCOPE_ADSENSE, SCOPE_IDENTITYTOOLKIT],
    "adsense": [SCOPE_ADSENSE],
    "firebase": [SCOPE_FIRESTORE, SCOPE_FIREBASE, SCOPE_IDENTITYTOOLKIT],
}

SCOPE_REQUIREMENTS: dict[str, dict[str, str]] = {
    SCOPE_PLAY: {
        "label": "Google Play Releases & IAP/VIP SKUs",
        "api": "androidpublisher.googleapis.com",
        "console_name": "Google Play Android Developer API",
        "account_hint": "Play Console -> Users and permissions -> grant release & store access for this app.",
    },
    SCOPE_ADMOB: {
        "label": "Google AdMob (Android/iOS Ad Units)",
        "api": "admob.googleapis.com",
        "console_name": "AdMob API",
        "account_hint": "Authorize with a Google account that has access to your AdMob publisher account.",
    },
    SCOPE_ADSENSE: {
        "label": "Google AdSense (Web Ad Units)",
        "api": "adsense.googleapis.com",
        "console_name": "AdSense Management API",
        "account_hint": "Authorize with a Google account that has access to your AdSense account.",
    },
    SCOPE_FIRESTORE: {
        "label": "Cloud Firestore (VIP Entitlements)",
        "api": "firestore.googleapis.com",
        "console_name": "Cloud Firestore API",
        "account_hint": "Ensure the Google account has Firestore IAM access (Editor/Owner) in this GCP project.",
    },
    SCOPE_FIREBASE: {
        "label": "Firebase Management",
        "api": "firebase.googleapis.com",
        "console_name": "Firebase Management API",
        "account_hint": "Ensure the Google account is a Firebase project Owner/Editor.",
    },
    SCOPE_IDENTITYTOOLKIT: {
        "label": "Firebase Auth (Authorized Domains)",
        "api": "identitytoolkit.googleapis.com",
        "console_name": "Identity Toolkit API",
        "account_hint": "Enable Firebase Authentication in Firebase Console if using Auth domain sync.",
    },
}


def api_enable_url(api: str, project_id: str = "") -> str:
    """Return direct Google Cloud Console Library link to enable an API."""
    base = f"https://console.cloud.google.com/apis/library/{urllib.parse.quote(api, safe='.')}"
    if project_id.strip():
        return f"{base}?project={urllib.parse.quote(project_id.strip())}"
    return base


def _console_project_ref(client_cfg: dict[str, Any] | None, project_id: str = "") -> str:
    if project_id.strip():
        return project_id.strip()
    if isinstance(client_cfg, dict):
        if str(client_cfg.get("project_id") or "").strip():
            return str(client_cfg["project_id"]).strip()
        cid = str(client_cfg.get("client_id") or "").strip()
        prefix = cid.split("-", 1)[0]
        if prefix.isdigit():
            return prefix
    return ""


def print_oauth_prerequisites(
    client_cfg: dict[str, Any] | None,
    scopes: list[str],
    *,
    project_id: str = "",
    contact_email: str = "",
    profile: str = "all",
    stream: Any = None,
) -> None:
    """Print pre-consent Google Cloud Console checklist so users avoid Error 403: access_denied."""
    out = stream if stream is not None else sys.stdout
    proj = _console_project_ref(client_cfg, project_id)
    proj_qs = f"?project={urllib.parse.quote(proj)}" if proj else ""
    email_hint = contact_email.strip() or "your Google account email"
    apis: list[str] = []

    print(
        f"\n[google_oauth_setup] Permissions & Setup Checklist (profile={profile}):",
        file=out,
    )
    print(
        f"  1. Add {email_hint} to OAuth Audience -> Test users (prevents Error 403: access_denied\n"
        f"     while the app is in Testing mode):\n"
        f"       https://console.cloud.google.com/auth/audience{proj_qs}",
        file=out,
    )
    print(
        f"  2. Enable required Google Cloud APIs for profile '{profile}':",
        file=out,
    )
    for scope in scopes:
        req = SCOPE_REQUIREMENTS.get(scope)
        if not req:
            print(f"       - {scope}", file=out)
            continue
        api = req["api"]
        if api not in apis:
            apis.append(api)
        print(f"       - {req['console_name']} ({api})", file=out)
        print(f"         Enable: {api_enable_url(api, proj)}", file=out)
    if apis:
        gcloud_cmd = "gcloud services enable " + " ".join(apis)
        if proj:
            gcloud_cmd += f" --project={proj}"
        print(f"     Or via gcloud CLI: {gcloud_cmd}", file=out)
    print(
        f"  3. Review sensitive OAuth scopes under Data Access (if Google blocks consent):\n"
        f"       https://console.cloud.google.com/auth/scopes{proj_qs}",
        file=out,
    )


def print_access_denied_help(
    client_cfg: dict[str, Any] | None,
    scopes: list[str],
    *,
    project_id: str = "",
    contact_email: str = "",
    profile: str = "all",
    error_reason: str = "",
    stream: Any = None,
) -> None:
    """Print targeted troubleshooting when OAuth fails, times out, or is cancelled."""
    out = stream if stream is not None else sys.stderr
    reason_line = f" ({error_reason})" if error_reason else ""
    print(
        f"\n[google_oauth_setup] OAuth authorization did not complete{reason_line}.",
        file=out,
    )
    print(
        "  If Google showed 'Error 403: access_denied' (or another consent block),\n"
        "  Google does NOT redirect back to the terminal. Fix it with the steps below:",
        file=out,
    )
    print_oauth_prerequisites(
        client_cfg,
        scopes,
        project_id=project_id,
        contact_email=contact_email,
        profile=profile,
        stream=out,
    )
    print(
        "  Tip: If you don't need every service yet, retry with a narrower profile\n"
        "       (e.g. --profile play, --profile android, or --profile web).\n"
        "  Tip: After authorizing, run with --check-apis to verify every API is enabled.",
        file=out,
    )


def load_oauth_client_json(path: str, *, secret_override: str = "") -> dict[str, Any]:
    """Parse a Google Cloud OAuth 2.0 Client ID JSON (Desktop 'installed' or 'web')."""
    if not path or not os.path.isfile(path):
        raise FileNotFoundError(f"OAuth client JSON not found: {path}")
    with open(path, "r", encoding="utf-8") as handle:
        raw = json.load(handle)

    if isinstance(raw, dict) and raw.get("type") == "service_account":
        raise ValueError(
            "Provided JSON is a Service Account key ('type': 'service_account'), not an OAuth 2.0 Client ID JSON. "
            "Put Service Account JSONs in PLAY_SERVICE_ACCOUNT_JSON / FIREBASE_SERVICE_ACCOUNT_JSON instead, "
            "or download a Desktop App OAuth Client ID JSON from Google Cloud Console -> Credentials."
        )

    section: dict[str, Any] | None = None
    client_kind = ""
    if isinstance(raw, dict):
        if isinstance(raw.get("installed"), dict):
            section = raw["installed"]
            client_kind = "installed"
        elif isinstance(raw.get("web"), dict):
            section = raw["web"]
            client_kind = "web"

    if section is None:
        if isinstance(raw, dict) and raw.get("client_id"):
            flat_project = str(raw.get("project_id") or "").strip()
            console_url = (
                f"https://console.cloud.google.com/auth/clients?project={flat_project}"
                if flat_project
                else "https://console.cloud.google.com/auth/clients"
            )
            raise ValueError(
                f"OAuth client JSON in {path} has a top-level 'client_id' without an 'installed' or 'web' section. "
                "This usually happens with an Android/iOS/raw OAuth JSON export. "
                f"Create a 'Desktop app' OAuth 2.0 Client ID at {console_url} and download its JSON immediately."
            )
        raise ValueError(
            f"Unrecognized OAuth client JSON structure in {path}; expected top-level 'installed' or 'web' object."
        )

    project_id = str(section.get("project_id") or "").strip()
    client_id = str(section.get("client_id") or "").strip()
    client_secret = secret_override.strip() or str(section.get("client_secret") or "").strip()
    if not client_id:
        raise ValueError(f"OAuth client JSON in {path} is missing client_id.")
    if not client_secret:
        console_url = (
            f"https://console.cloud.google.com/auth/clients?project={project_id}"
            if project_id
            else "https://console.cloud.google.com/auth/clients"
        )
        raise ValueError(
            f"OAuth client JSON in {path} contains client_id ('{client_id}') but is missing 'client_secret'.\n"
            "Common causes:\n"
            "  1. Wrong client type: Android (and iOS) OAuth 2.0 Client IDs never include a client_secret "
            "(Google omits secrets for mobile clients used only for in-app Sign-In). "
            "Create a 'Desktop app' OAuth 2.0 Client ID instead (recommended — no redirect URI needed).\n"
            "  2. Re-downloaded after creation: Google hides existing client secrets after the initial download. "
            "Open the client, click '+ Add secret', and download the updated JSON immediately "
            "(or pass --client-secret <secret> / set GOOGLE_OAUTH_CLIENT_SECRET).\n"
            f"Cloud Console Clients page: {console_url}"
        )

    raw_redirects = section.get("redirect_uris")
    redirect_uris = (
        [str(u).strip() for u in raw_redirects if str(u).strip()]
        if isinstance(raw_redirects, list)
        else []
    )

    return {
        "client_kind": client_kind,
        "project_id": project_id,
        "client_id": client_id,
        "client_secret": client_secret,
        "auth_uri": str(section.get("auth_uri") or DEFAULT_AUTH_URI),
        "token_uri": str(section.get("token_uri") or DEFAULT_TOKEN_URI),
        "redirect_uris": redirect_uris,
    }


def resolve_loopback_target(
    client_cfg: dict[str, Any], requested_port: int = 0
) -> tuple[str, int, str, str]:
    """Return (bind_host, bind_port, url_host, callback_path) for loopback OAuth.

    For 'web' clients, Google rejects random ephemeral ports unless explicitly
    registered under Authorized redirect URIs. When --port is omitted (0),
    auto-select any loopback HTTP redirect URI with an explicit port already in
    the JSON, or fall back to fixed port 8765.
    """
    if requested_port > 0:
        return ("127.0.0.1", requested_port, "127.0.0.1", "/callback")

    if client_cfg.get("client_kind") == "web":
        for raw_uri in client_cfg.get("redirect_uris") or []:
            parsed = urllib.parse.urlparse(str(raw_uri))
            if (
                parsed.scheme == "http"
                and (parsed.hostname or "").lower() in {"127.0.0.1", "localhost"}
                and parsed.port
            ):
                return (
                    "127.0.0.1",
                    parsed.port,
                    str(parsed.hostname).lower(),
                    parsed.path or "/",
                )
        return ("127.0.0.1", 8765, "127.0.0.1", "/callback")

    return ("127.0.0.1", 0, "127.0.0.1", "/callback")


def generate_pkce_pair() -> tuple[str, str]:
    """Return (code_verifier, s256_code_challenge) per RFC 7636."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def resolve_scopes(profile: str, extra_scopes: list[str] | None = None) -> list[str]:
    if profile not in SCOPE_PROFILES:
        raise ValueError(
            f"Unknown scope profile '{profile}'. Expected one of: {', '.join(sorted(SCOPE_PROFILES))}"
        )
    seen: list[str] = []
    for scope in [*SCOPE_PROFILES[profile], *(extra_scopes or [])]:
        cleaned = scope.strip()
        if cleaned and cleaned not in seen:
            seen.append(cleaned)
    return seen


def build_auth_url(
    client_cfg: dict[str, str],
    *,
    redirect_uri: str,
    scopes: list[str],
    state: str,
    code_challenge: str,
) -> str:
    params = urllib.parse.urlencode(
        {
            "client_id": client_cfg["client_id"],
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(scopes),
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "true",
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
    )
    sep = "&" if "?" in client_cfg["auth_uri"] else "?"
    return f"{client_cfg['auth_uri']}{sep}{params}"


def extract_code_from_input(raw_input: str, expected_state: str | None = None) -> str:
    text = raw_input.strip()
    if not text:
        raise ValueError("Authorization code input is empty.")
    if text.startswith("http://") or text.startswith("https://"):
        parsed = urllib.parse.urlparse(text)
        qs = urllib.parse.parse_qs(parsed.query)
        if "error" in qs:
            raise RuntimeError(f"OAuth authorization error: {qs['error'][0]}")
        if expected_state and qs.get("state", [""])[0] != expected_state:
            raise ValueError("OAuth CSRF state mismatch in redirect URL.")
        code = qs.get("code", [""])[0].strip()
        if not code:
            raise ValueError("Redirect URL does not contain a 'code' query parameter.")
        return code
    return text


def exchange_code_for_tokens(
    client_cfg: dict[str, str],
    *,
    code: str,
    redirect_uri: str,
    code_verifier: str,
    urlopen_fn: Callable[..., Any] = urllib.request.urlopen,
) -> dict[str, Any]:
    payload = urllib.parse.urlencode(
        {
            "code": code,
            "client_id": client_cfg["client_id"],
            "client_secret": client_cfg["client_secret"],
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
            "code_verifier": code_verifier,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        client_cfg["token_uri"],
        data=payload,
        headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urlopen_fn(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"OAuth code exchange failed HTTP {exc.code}: {err_body}") from exc

    if not str(data.get("access_token") or "").strip():
        raise RuntimeError(f"Token response missing access_token: {data}")
    return data


def exchange_refresh_token(
    client_cfg: dict[str, str],
    refresh_token: str,
    *,
    urlopen_fn: Callable[..., Any] = urllib.request.urlopen,
) -> dict[str, Any]:
    """Exchange a saved OAuth refresh_token for a fresh access_token."""
    if not refresh_token.strip():
        raise ValueError("OAuth refresh_token is empty.")
    payload = urllib.parse.urlencode(
        {
            "refresh_token": refresh_token.strip(),
            "client_id": client_cfg["client_id"],
            "client_secret": client_cfg["client_secret"],
            "grant_type": "refresh_token",
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        client_cfg["token_uri"],
        data=payload,
        headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urlopen_fn(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace").strip()
        raise RuntimeError(
            f"OAuth refresh token exchange failed HTTP {exc.code}: {err_body}"
        ) from exc

    if not str(data.get("access_token") or "").strip():
        raise RuntimeError(f"Token refresh response missing access_token: {data}")
    return data


def _extract_google_api_error(err_body: str) -> tuple[str, str, str]:
    """Return (message, reason, status) parsed from a Google JSON error payload."""
    message = err_body.strip()
    reason = ""
    status = ""
    try:
        parsed = json.loads(err_body)
        err = parsed.get("error") if isinstance(parsed, dict) else None
        if isinstance(err, dict):
            message = str(err.get("message") or message).strip()
            status = str(err.get("status") or "").strip()
            details = err.get("details")
            if isinstance(details, list):
                for item in details:
                    if isinstance(item, dict) and item.get("reason"):
                        reason = str(item["reason"]).strip()
                        break
            if not reason:
                errors = err.get("errors")
                if isinstance(errors, list) and errors and isinstance(errors[0], dict):
                    reason = str(errors[0].get("reason") or "").strip()
    except Exception:
        pass
    return message, reason, status


def _is_api_disabled(message: str, reason: str, err_body: str) -> bool:
    hay = f"{message} {reason} {err_body}".lower()
    return (
        "service_disabled" in hay
        or "accessnotconfigured" in hay
        or "has not been used in project" in hay
        or "api is disabled" in hay
        or "is not enabled" in hay
    )


def normalize_admob_publisher_id(raw_pub_id: str, app_id: str = "") -> str:
    """Normalize an AdMob publisher ID from pub-..., ca-app-pub-...~..., ca-pub-..., or digits."""
    cleaned = (raw_pub_id or "").strip()
    if not cleaned and "~" in (app_id or ""):
        cleaned = app_id.split("~", 1)[0].strip()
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


def probe_api_access(
    access_token: str,
    *,
    scopes: list[str],
    project_id: str = "",
    package_name: str = "",
    admob_publisher_id: str = "",
    granted_scopes: list[str] | None = None,
    urlopen_fn: Callable[..., Any] = urllib.request.urlopen,
) -> list[dict[str, str]]:
    """Run lightweight read-only probes to verify each API is enabled and authorized."""
    granted_set = set(granted_scopes) if granted_scopes is not None else None
    results: list[dict[str, str]] = []
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/json",
    }

    for scope in scopes:
        req_meta = SCOPE_REQUIREMENTS.get(scope)
        if not req_meta:
            continue
        api = req_meta["api"]
        label = req_meta["label"]
        enable_url = api_enable_url(api, project_id)

        if granted_set is not None and scope not in granted_set:
            results.append(
                {
                    "scope": scope,
                    "api": api,
                    "label": label,
                    "status": "MISSING_SCOPE",
                    "detail": f"Token is missing OAuth scope '{scope}'.",
                    "fix": f"Re-run google_oauth_setup.py with --profile all (or a profile granting {scope}).",
                    "enableUrl": enable_url,
                }
            )
            continue

        probe_url = ""
        if scope == SCOPE_PLAY:
            if not package_name.strip():
                results.append(
                    {
                        "scope": scope,
                        "api": api,
                        "label": label,
                        "status": "SKIPPED",
                        "detail": "PLAY_PACKAGE_NAME not set; skipped Play API probe.",
                        "fix": f"Enable {req_meta['console_name']}: {enable_url}",
                        "enableUrl": enable_url,
                    }
                )
                continue
            probe_url = (
                "https://androidpublisher.googleapis.com/androidpublisher/v3/applications/"
                f"{urllib.parse.quote(package_name.strip(), safe='')}/edits/0"
            )
        elif scope == SCOPE_ADMOB:
            norm_pub = normalize_admob_publisher_id(admob_publisher_id)
            if not norm_pub:
                results.append(
                    {
                        "scope": scope,
                        "api": api,
                        "label": label,
                        "status": "SKIPPED",
                        "detail": "Set ADMOB_PUBLISHER_ID or ADMOB_ANDROID_APP_ID to probe AdMob adUnits.",
                        "fix": f"Enable {req_meta['console_name']}: {enable_url}",
                        "enableUrl": enable_url,
                    }
                )
                continue
            probe_url = (
                f"https://admob.googleapis.com/v1beta/accounts/"
                f"{urllib.parse.quote(norm_pub, safe='')}/adUnits?pageSize=1"
            )
        elif scope == SCOPE_ADSENSE:
            probe_url = "https://adsense.googleapis.com/v2/accounts"
        elif scope == SCOPE_FIRESTORE:
            if not project_id.strip():
                results.append(
                    {
                        "scope": scope,
                        "api": api,
                        "label": label,
                        "status": "SKIPPED",
                        "detail": "Firebase/GCP project ID not set; skipped Firestore probe.",
                        "fix": f"Enable {req_meta['console_name']}: {enable_url}",
                        "enableUrl": enable_url,
                    }
                )
                continue
            probe_url = (
                f"https://firestore.googleapis.com/v1/projects/"
                f"{urllib.parse.quote(project_id.strip(), safe='')}/databases"
            )
        elif scope == SCOPE_FIREBASE:
            if not project_id.strip():
                results.append(
                    {
                        "scope": scope,
                        "api": api,
                        "label": label,
                        "status": "SKIPPED",
                        "detail": "Firebase/GCP project ID not set; skipped Firebase Management probe.",
                        "fix": f"Enable {req_meta['console_name']}: {enable_url}",
                        "enableUrl": enable_url,
                    }
                )
                continue
            probe_url = (
                f"https://firebase.googleapis.com/v1beta1/projects/"
                f"{urllib.parse.quote(project_id.strip(), safe='')}"
            )
        elif scope == SCOPE_IDENTITYTOOLKIT:
            if not project_id.strip():
                results.append(
                    {
                        "scope": scope,
                        "api": api,
                        "label": label,
                        "status": "SKIPPED",
                        "detail": "Firebase/GCP project ID not set; skipped Identity Toolkit probe.",
                        "fix": f"Enable {req_meta['console_name']}: {enable_url}",
                        "enableUrl": enable_url,
                    }
                )
                continue
            probe_url = (
                f"https://identitytoolkit.googleapis.com/admin/v2/projects/"
                f"{urllib.parse.quote(project_id.strip(), safe='')}/config"
            )

        req = urllib.request.Request(probe_url, headers=headers, method="GET")
        try:
            with urlopen_fn(req, timeout=15) as resp:
                resp.read()
            results.append(
                {
                    "scope": scope,
                    "api": api,
                    "label": label,
                    "status": "OK",
                    "detail": f"{req_meta['console_name']} enabled and accessible.",
                    "fix": "",
                    "enableUrl": enable_url,
                }
            )
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace").strip()
            except Exception:
                err_body = ""
            message, reason, status_str = _extract_google_api_error(err_body)
            lower_all = f"{message} {reason} {status_str}".lower()

            if exc.code == 403 and _is_api_disabled(message, reason, err_body):
                results.append(
                    {
                        "scope": scope,
                        "api": api,
                        "label": label,
                        "status": "API_DISABLED",
                        "detail": f"{req_meta['console_name']} is disabled on this GCP project.",
                        "fix": f"Enable {api}: {enable_url}",
                        "enableUrl": enable_url,
                    }
                )
            elif exc.code == 404 and scope == SCOPE_PLAY:
                if "applicationnotfound" in lower_all or "package not found" in lower_all:
                    results.append(
                        {
                            "scope": scope,
                            "api": api,
                            "label": label,
                            "status": "NOT_INITIALIZED",
                            "detail": f"API enabled, but package '{package_name}' is not initialized in Play Console yet.",
                            "fix": "Upload the first signed .aab manually once in Play Console.",
                            "enableUrl": enable_url,
                        }
                    )
                else:
                    results.append(
                        {
                            "scope": scope,
                            "api": api,
                            "label": label,
                            "status": "OK",
                            "detail": f"{req_meta['console_name']} enabled and accessible.",
                            "fix": "",
                            "enableUrl": enable_url,
                        }
                    )
            elif exc.code == 404 and scope == SCOPE_IDENTITYTOOLKIT and "configuration_not_found" in lower_all:
                results.append(
                    {
                        "scope": scope,
                        "api": api,
                        "label": label,
                        "status": "NOT_INITIALIZED",
                        "detail": "API enabled, but Firebase Authentication is not initialized yet.",
                        "fix": req_meta["account_hint"],
                        "enableUrl": enable_url,
                    }
                )
            elif exc.code == 404 and scope in {SCOPE_ADMOB, SCOPE_ADSENSE}:
                results.append(
                    {
                        "scope": scope,
                        "api": api,
                        "label": label,
                        "status": "NOT_INITIALIZED",
                        "detail": f"API enabled, but no account found ({message or 'HTTP 404'}).",
                        "fix": req_meta["account_hint"],
                        "enableUrl": enable_url,
                    }
                )
            elif exc.code in {401, 403}:
                results.append(
                    {
                        "scope": scope,
                        "api": api,
                        "label": label,
                        "status": "PERMISSION_DENIED",
                        "detail": message or f"HTTP {exc.code} access denied.",
                        "fix": f"{req_meta['account_hint']} (API Library: {enable_url})",
                        "enableUrl": enable_url,
                    }
                )
            else:
                results.append(
                    {
                        "scope": scope,
                        "api": api,
                        "label": label,
                        "status": "ERROR",
                        "detail": f"HTTP {exc.code}: {message or exc.reason}",
                        "fix": f"Check {req_meta['console_name']}: {enable_url}",
                        "enableUrl": enable_url,
                    }
                )
        except Exception as exc:
            results.append(
                {
                    "scope": scope,
                    "api": api,
                    "label": label,
                    "status": "ERROR",
                    "detail": str(exc),
                    "fix": f"Check network or retry --check-apis ({enable_url}).",
                    "enableUrl": enable_url,
                }
            )

    return results


def print_api_probe_report(
    results: list[dict[str, str]],
    *,
    project_id: str = "",
    stream: Any = None,
) -> None:
    out = stream if stream is not None else sys.stdout
    print("\n[google_oauth_setup] Live API & Permission Check:", file=out)
    disabled_apis: list[str] = []
    for item in results:
        status = item["status"]
        print(f"  [{status:17}] {item['label']} ({item['api']}): {item['detail']}", file=out)
        if item.get("fix") and status != "OK":
            print(f"                      Fix: {item['fix']}", file=out)
        if status == "API_DISABLED" and item["api"] not in disabled_apis:
            disabled_apis.append(item["api"])
    if disabled_apis:
        cmd = "gcloud services enable " + " ".join(disabled_apis)
        if project_id.strip():
            cmd += f" --project={project_id.strip()}"
        print(f"\n[google_oauth_setup] Enable all disabled APIs via gcloud:\n  {cmd}", file=out)


def verify_token_scopes(
    access_token: str,
    *,
    urlopen_fn: Callable[..., Any] = urllib.request.urlopen,
) -> list[str]:
    url = f"{TOKENINFO_URL}?{urllib.parse.urlencode({'access_token': access_token})}"
    req = urllib.request.Request(url, method="GET")
    with urlopen_fn(req, timeout=15) as resp:
        info = json.loads(resp.read().decode("utf-8"))
    raw_scope = str(info.get("scope") or "").strip()
    return [s for s in raw_scope.split() if s]


def detect_firebase_setup(project_root: str) -> dict[str, Any]:
    firebaserc_path = os.path.join(project_root, ".firebaserc")
    firebase_json_path = os.path.join(project_root, "firebase.json")
    google_services_path = os.path.join(project_root, "android", "app", "google-services.json")
    firestore_rules_path = os.path.join(project_root, "firestore.rules")

    project_id = ""
    if os.path.isfile(firebaserc_path):
        try:
            with open(firebaserc_path, "r", encoding="utf-8") as handle:
                rc = json.load(handle)
            project_id = str((rc.get("projects") or {}).get("default") or "").strip()
        except Exception:
            pass

    if not project_id and os.path.isfile(firebase_json_path):
        try:
            with open(firebase_json_path, "r", encoding="utf-8") as handle:
                fj = json.load(handle)
            project_id = str(
                ((fj.get("flutter") or {}).get("platforms") or {})
                .get("android", {})
                .get("default", {})
                .get("projectId")
                or ""
            ).strip()
        except Exception:
            pass

    if not project_id and os.path.isfile(google_services_path):
        try:
            with open(google_services_path, "r", encoding="utf-8") as handle:
                gs = json.load(handle)
            project_id = str((gs.get("project_info") or {}).get("project_id") or "").strip()
        except Exception:
            pass

    cli_path = shutil.which("firebase") or ""
    cli_config = os.path.expanduser("~/.config/configstore/firebase-tools.json")
    cli_logged_in = os.path.isfile(cli_config)

    return {
        "projectId": project_id,
        "hasFirebaserc": os.path.isfile(firebaserc_path),
        "hasFirebaseJson": os.path.isfile(firebase_json_path),
        "hasGoogleServicesJson": os.path.isfile(google_services_path),
        "hasFirestoreRules": os.path.isfile(firestore_rules_path),
        "firebaseCliPath": cli_path,
        "firebaseCliLoggedIn": cli_logged_in,
    }


def ensure_firebaserc(project_root: str, project_id: str) -> bool:
    if not project_id:
        return False
    rc_path = os.path.join(project_root, ".firebaserc")
    if os.path.isfile(rc_path):
        return False
    with open(rc_path, "w", encoding="utf-8") as handle:
        json.dump({"projects": {"default": project_id}}, handle, indent=2)
        handle.write("\n")
    return True


def deploy_firestore_rules(project_root: str, project_id: str) -> None:
    cli_path = shutil.which("firebase")
    if not cli_path:
        raise RuntimeError("firebase CLI not found on PATH; cannot deploy firestore.rules.")
    cmd = [cli_path, "deploy", "--only", "firestore:rules"]
    if project_id:
        cmd.extend(["--project", project_id])
    subprocess.run(cmd, cwd=project_root, check=True)


_TWO_PART_SUFFIXES = frozenset(
    {
        "co.uk",
        "org.uk",
        "gov.uk",
        "ac.uk",
        "com.au",
        "net.au",
        "org.au",
        "co.jp",
        "co.nz",
        "com.br",
        "com.cn",
        "com.hk",
        "com.tw",
        "com.sg",
    }
)


def extract_root_domain(host_or_url: str) -> str:
    """Extract the top private domain suitable for OAuth Authorized Domains."""
    raw = (host_or_url or "").strip()
    if not raw:
        return ""
    if "://" in raw:
        host = (urllib.parse.urlparse(raw).hostname or "").strip().lower()
    else:
        host = raw.split("/", 1)[0].split(":", 1)[0].strip().lower()
    host = host.rstrip(".")
    if not host or host == "localhost":
        return ""
    try:
        ipaddress.ip_address(host)
        return ""
    except ValueError:
        pass

    parts = [p for p in host.split(".") if p]
    if len(parts) < 2:
        return ""
    suffix = ".".join(parts[-2:])
    if suffix in _TWO_PART_SUFFIXES and len(parts) >= 3:
        return ".".join(parts[-3:])
    return suffix


def _read_env_file_simple(path: str) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path or not os.path.isfile(path):
        return values
    with open(path, "r", encoding="utf-8") as handle:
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


def collect_branding_info(
    project_root: str,
    *,
    web_env_path: str = "",
    android_env_path: str = "",
    client_cfg: dict[str, Any] | None = None,
    support_email: str = "",
) -> dict[str, Any]:
    """Assemble values for Google Cloud Console -> Google Auth Platform -> Branding."""
    app_name = "My App"
    manifest_path = os.path.join(project_root, "web", "manifest.json")
    if os.path.isfile(manifest_path):
        try:
            with open(manifest_path, "r", encoding="utf-8") as handle:
                manifest = json.load(handle)
            app_name = str(
                manifest.get("short_name") or manifest.get("name") or app_name
            ).strip()
        except Exception:
            pass
    if app_name == "My App":
        pubspec_path = os.path.join(project_root, "pubspec.yaml")
        if os.path.isfile(pubspec_path):
            try:
                with open(pubspec_path, "r", encoding="utf-8") as handle:
                    for raw_line in handle:
                        if raw_line.startswith("name:"):
                            cand_name = raw_line.split(":", 1)[1].strip().strip("'\"")
                            if cand_name:
                                app_name = cand_name
                                break
            except Exception:
                pass
    if app_name == "My App":
        app_json_path = os.path.join(project_root, "app.json")
        if os.path.isfile(app_json_path):
            try:
                with open(app_json_path, "r", encoding="utf-8") as handle:
                    app_cfg = json.load(handle)
                expo_cfg = app_cfg.get("expo") if isinstance(app_cfg.get("expo"), dict) else {}
                cand_name = str(
                    expo_cfg.get("name")
                    or app_cfg.get("displayName")
                    or app_cfg.get("name")
                    or ""
                ).strip()
                if cand_name:
                    app_name = cand_name
            except Exception:
                pass
    if app_name == "My App":
        pkg_json_path = os.path.join(project_root, "package.json")
        if os.path.isfile(pkg_json_path):
            try:
                with open(pkg_json_path, "r", encoding="utf-8") as handle:
                    pkg_cfg = json.load(handle)
                cand_name = str(pkg_cfg.get("name") or "").strip()
                if cand_name:
                    app_name = cand_name
            except Exception:
                pass

    web_env = _read_env_file_simple(web_env_path)
    android_env = _read_env_file_simple(android_env_path)

    raw_web_url = (web_env.get("WEB_URL") or "").strip()
    origin = "https://example.com"
    if raw_web_url:
        candidate = raw_web_url if "://" in raw_web_url else f"https://{raw_web_url}"
        parsed = urllib.parse.urlparse(candidate)
        if parsed.netloc:
            origin = f"{parsed.scheme or 'https'}://{parsed.netloc}".rstrip("/")

    effective_client = client_cfg
    if effective_client is None:
        env_client_path = (
            android_env.get("GOOGLE_OAUTH_CLIENT_JSON")
            or os.environ.get("GOOGLE_OAUTH_CLIENT_JSON")
            or ""
        ).strip()
        if env_client_path:
            expanded = os.path.expanduser(env_client_path)
            if os.path.isfile(expanded):
                try:
                    effective_client = load_oauth_client_json(expanded)
                except Exception:
                    effective_client = None

    gcp_project_ref = ""
    if isinstance(effective_client, dict):
        cid = str(effective_client.get("client_id") or "").strip()
        prefix = cid.split("-", 1)[0]
        if prefix.isdigit():
            gcp_project_ref = prefix

    fb_info = detect_firebase_setup(project_root)
    if not gcp_project_ref:
        gcp_project_ref = (
            web_env.get("FIREBASE_WEB_PROJECT_ID")
            or android_env.get("FIREBASE_PROJECT_ID")
            or fb_info.get("projectId")
            or ""
        ).strip()

    auth_domain = (web_env.get("FIREBASE_WEB_AUTH_DOMAIN") or "").strip()
    authorized_domains: list[str] = []
    for raw_dom in (origin, auth_domain):
        root_dom = extract_root_domain(raw_dom)
        if root_dom and root_dom not in authorized_domains:
            authorized_domains.append(root_dom)
    if auth_domain.lower().endswith(".firebaseapp.com") and "firebaseapp.com" not in authorized_domains:
        authorized_domains.append("firebaseapp.com")

    logo_path = ""
    for rel_logo in (
        os.path.join("web", "icons", "oauth-logo-120.png"),
        os.path.join("web", "icons", "Icon-192.png"),
        os.path.join("assets", "app_icon.png"),
    ):
        cand_logo = os.path.join(project_root, rel_logo)
        if os.path.isfile(cand_logo):
            logo_path = cand_logo
            break

    privacy_path = os.path.join(project_root, "web", "privacy.html")
    terms_path = os.path.join(project_root, "web", "terms.html")
    effective_email = (
        support_email
        or web_env.get("SUPPORT_EMAIL")
        or android_env.get("SUPPORT_EMAIL")
        or ""
    ).strip()

    proj_qs = f"?project={urllib.parse.quote(gcp_project_ref)}" if gcp_project_ref else ""
    return {
        "app_name": app_name,
        "origin": origin,
        "home_page": f"{origin}/",
        "privacy_policy_url": f"{origin}/privacy.html",
        "terms_of_service_url": f"{origin}/terms.html",
        "privacy_file_exists": os.path.isfile(privacy_path),
        "terms_file_exists": os.path.isfile(terms_path),
        "authorized_domains": authorized_domains,
        "logo_path": logo_path,
        "support_email": effective_email,
        "gcp_project_ref": gcp_project_ref,
        "branding_console_url": f"https://console.cloud.google.com/auth/branding{proj_qs}",
        "audience_console_url": f"https://console.cloud.google.com/auth/audience{proj_qs}",
    }


def _print_branding_guide(info: dict[str, Any]) -> None:
    support = info["support_email"] or "<your Google account email>"
    domains = ", ".join(info["authorized_domains"]) or "<not detected>"
    logo = info["logo_path"] or "<none>"
    print(
        "\n[google_oauth_setup] Google Auth Platform -> Branding Setup "
        "(Google provides no public API to edit public OAuth Branding; copy these fields):"
    )
    print(f"  Branding Console URL   : {info['branding_console_url']}")
    print(f"  Audience Console URL   : {info['audience_console_url']}  (add Test users here if in Testing mode)")
    print(f"  App name               : {info['app_name']}")
    print(f"  User support email     : {support}")
    print(f"  App logo (120x120 PNG) : {logo}")
    print(f"  Application home page  : {info['home_page']}")
    print(
        f"  Privacy policy link    : {info['privacy_policy_url']} "
        f"(web/privacy.html exists: {info['privacy_file_exists']})"
    )
    print(
        f"  Terms of service link  : {info['terms_of_service_url']} "
        f"(web/terms.html exists: {info['terms_file_exists']})"
    )
    print(f"  Authorized domains     : {domains}")
    print(f"  Developer contact email: {support}")


def upsert_env_file(
    env_path: str,
    updates: dict[str, str],
    *,
    template_path: str | None = None,
) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(env_path)), exist_ok=True)
    if os.path.isfile(env_path):
        with open(env_path, "r", encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    elif template_path and os.path.isfile(template_path):
        with open(template_path, "r", encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    else:
        lines = []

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

    if remaining and new_lines and new_lines[-1].strip():
        new_lines.append("")
    for key, val in remaining.items():
        new_lines.append(f'{key}="{val}"')

    with open(env_path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(new_lines) + "\n")
    try:
        os.chmod(env_path, 0o600)
    except OSError:
        pass


def _run_loopback_flow(
    client_cfg: dict[str, Any],
    *,
    scopes: list[str],
    port: int = 0,
    no_browser: bool = False,
    timeout_seconds: int = 180,
    project_id: str = "",
    contact_email: str = "",
    profile: str = "all",
) -> tuple[str, str, str]:
    """Open local loopback listener, launch browser consent, return (code, redirect_uri, state)."""
    verifier, challenge = generate_pkce_pair()
    state = secrets.token_urlsafe(24)
    result_box: dict[str, str] = {}
    done_event = threading.Event()
    bind_host, bind_port, url_host, callback_path = resolve_loopback_target(
        client_cfg, port
    )

    class _CallbackHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path not in {"/", "/callback", callback_path}:
                self.send_response(404)
                self.end_headers()
                return
            qs = urllib.parse.parse_qs(parsed.query)
            result_box["code"] = qs.get("code", [""])[0]
            result_box["state"] = qs.get("state", [""])[0]
            result_box["error"] = qs.get("error", [""])[0]

            ok = bool(result_box["code"]) and result_box["state"] == state and not result_box["error"]
            self.send_response(200 if ok else 400)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            msg = (
                "<h2>Authorization successful!</h2><p>You may close this tab and return to your terminal.</p>"
                if ok
                else f"<h2>Authorization failed</h2><p>{result_box.get('error') or 'Missing code/state mismatch.'}</p>"
            )
            self.wfile.write(f"<html><body style='font-family:sans-serif;padding:2rem;'>{msg}</body></html>".encode("utf-8"))
            done_event.set()

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server = http.server.HTTPServer((bind_host, bind_port), _CallbackHandler)
    actual_port = server.server_address[1]
    redirect_uri = f"http://{url_host}:{actual_port}{callback_path}"
    auth_url = build_auth_url(
        client_cfg,
        redirect_uri=redirect_uri,
        scopes=scopes,
        state=state,
        code_challenge=challenge,
    )

    serve_thread = threading.Thread(target=server.serve_forever, daemon=True)
    serve_thread.start()
    try:
        print_oauth_prerequisites(
            client_cfg,
            scopes,
            project_id=project_id,
            contact_email=contact_email,
            profile=profile,
        )
        if client_cfg.get("client_kind") == "web":
            print(
                "\n[google_oauth_setup] Using a Web application OAuth client — make sure this exact URL\n"
                f"  is registered under Authorized redirect URIs in Cloud Console:\n    {redirect_uri}\n"
                "  (Tip: Creating a 'Desktop app' OAuth client avoids redirect URI setup entirely.)"
            )
        print("\n[google_oauth_setup] Open this URL to authorize Google Play, AdMob, AdSense & Firebase:\n")
        print(f"  {auth_url}\n")
        print(
            "[google_oauth_setup] Waiting for browser callback (press Ctrl+C if Google shows "
            "'Error 403: access_denied')...\n"
        )
        if not no_browser:
            webbrowser.open(auth_url)

        if not done_event.wait(timeout=timeout_seconds):
            raise TimeoutError(
                f"Timed out after {timeout_seconds}s waiting for Google OAuth callback on {redirect_uri}. "
                "Re-run with --manual-code if running over headless SSH."
            )
        if result_box.get("error"):
            raise RuntimeError(f"Google OAuth returned error: {result_box['error']}")
        if result_box.get("state") != state:
            raise RuntimeError("OAuth CSRF state mismatch.")
        code = result_box.get("code", "").strip()
        if not code:
            raise RuntimeError("OAuth callback did not contain an authorization code.")
        return code, redirect_uri, verifier
    finally:
        server.shutdown()
        server.server_close()


def _format_capability_report(granted_scopes: list[str], fb_info: dict[str, Any]) -> None:
    checks = [
        ("Google Play Releases & IAP/VIP SKUs", SCOPE_PLAY in granted_scopes),
        ("Google AdMob (Android/iOS Ad Units)", SCOPE_ADMOB in granted_scopes),
        ("Google AdSense (Web Ad Units)", SCOPE_ADSENSE in granted_scopes),
        ("Cloud Firestore (VIP Entitlements)", SCOPE_FIRESTORE in granted_scopes),
        ("Firebase Management", SCOPE_FIREBASE in granted_scopes),
        ("Firebase Auth (Authorized Domains)", SCOPE_IDENTITYTOOLKIT in granted_scopes),
    ]
    print("\n[google_oauth_setup] Granted OAuth Capabilities:")
    for label, ok in checks:
        mark = "OK" if ok else "MISSING"
        print(f"  [{mark}] {label}")

    print("\n[google_oauth_setup] Local Firebase Project Status:")
    print(f"  Project ID          : {fb_info['projectId'] or '<not detected>'}")
    print(f"  .firebaserc         : {fb_info['hasFirebaserc']}")
    print(f"  firebase.json       : {fb_info['hasFirebaseJson']}")
    print(f"  google-services.json: {fb_info['hasGoogleServicesJson']}")
    print(f"  firestore.rules     : {fb_info['hasFirestoreRules']}")
    print(f"  firebase CLI        : {fb_info['firebaseCliPath'] or '<not found>'}")
    print(f"  firebase logged in  : {fb_info['firebaseCliLoggedIn']}")


def main(argv: list[str] | None = None) -> int:
    scripts_dir = os.path.dirname(os.path.abspath(__file__))
    deploy_android_dir = os.path.dirname(scripts_dir)
    project_root = os.path.dirname(os.path.dirname(deploy_android_dir))
    default_android_env = os.path.join(deploy_android_dir, ".env")
    default_android_tpl = os.path.join(deploy_android_dir, ".env.example")
    default_web_env = os.path.join(project_root, "deploy", "web", ".env")
    default_web_tpl = os.path.join(project_root, "deploy", "web", ".env.example")

    parser = argparse.ArgumentParser(
        description="Authorize one Google OAuth Client JSON across Play Console, AdMob, AdSense, and Firebase."
    )
    parser.add_argument(
        "--client-json",
        default="",
        help="Path to downloaded Google Cloud OAuth Client ID JSON (client_secret_*.json)",
    )
    parser.add_argument(
        "--client-secret",
        default="",
        help="Optional OAuth client_secret override (or set GOOGLE_OAUTH_CLIENT_SECRET)",
    )
    parser.add_argument(
        "--profile",
        default="all",
        choices=sorted(SCOPE_PROFILES.keys()),
        help="OAuth scope bundle (default: all)",
    )
    parser.add_argument("--extra-scope", action="append", default=[])
    parser.add_argument("--port", type=int, default=0, help="Loopback callback port (0 = ephemeral)")
    parser.add_argument("--no-browser", action="store_true", help="Print URL instead of opening browser")
    parser.add_argument(
        "--manual-code",
        action="store_true",
        help="Paste full redirect URL or code manually (for SSH/headless setups)",
    )
    parser.add_argument("--android-env", default=default_android_env)
    parser.add_argument("--web-env", default=default_web_env)
    parser.add_argument(
        "--write-web-env",
        action="store_true",
        help="Also create/update deploy/web/.env with ADSENSE_OAUTH_* credentials",
    )
    parser.add_argument("--no-write-env", action="store_true", help="Print summary only; do not write .env")
    parser.add_argument("--deploy-rules", action="store_true", help="Deploy firestore.rules via firebase CLI")
    parser.add_argument("--firebase-check-only", action="store_true", help="Check Firebase config without OAuth flow")
    parser.add_argument(
        "--branding",
        action="store_true",
        help="Print Google Cloud Console Auth Branding fields (Home/Privacy/Terms/Logo) and exit",
    )
    parser.add_argument(
        "--open-branding",
        action="store_true",
        help="Open Google Cloud Console Auth Branding page in browser",
    )
    parser.add_argument(
        "--support-email",
        default="",
        help="Support/Developer email displayed in Google Auth Branding guide",
    )
    parser.add_argument(
        "--project-dir",
        default="",
        help="Path to target Flutter project root (default: auto-discover)",
    )
    parser.add_argument(
        "--check-apis",
        action="store_true",
        help="Verify saved OAuth refresh token scopes and probe required Google Cloud APIs without re-authorizing",
    )
    parser.add_argument(
        "--skip-api-check",
        action="store_true",
        help="Skip live API probe after OAuth authorization",
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    if args.project_dir.strip():
        project_root = os.path.abspath(os.path.expanduser(args.project_dir.strip()))

    fb_info = detect_firebase_setup(project_root)
    android_env_values = _read_env_file_simple(args.android_env)
    contact_email_hint = (
        args.support_email.strip()
        or android_env_values.get("PLAY_CONTACT_EMAIL", "").strip()
        or android_env_values.get("SUPPORT_EMAIL", "").strip()
    )
    package_name_hint = android_env_values.get("PLAY_PACKAGE_NAME", "").strip()
    admob_pub_hint = normalize_admob_publisher_id(
        os.environ.get("ADMOB_PUBLISHER_ID", "").strip()
        or android_env_values.get("ADMOB_PUBLISHER_ID", "").strip(),
        os.environ.get("ADMOB_ANDROID_APP_ID", "").strip()
        or android_env_values.get("ADMOB_ANDROID_APP_ID", "").strip(),
    )

    client_secret_override = (
        args.client_secret.strip() or os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET", "").strip()
    )

    if args.branding or args.open_branding:
        opt_client_cfg: dict[str, Any] | None = None
        opt_json = args.client_json.strip() or os.environ.get("GOOGLE_OAUTH_CLIENT_JSON", "").strip()
        if opt_json:
            expanded_json = os.path.expanduser(opt_json)
            if os.path.isfile(expanded_json):
                try:
                    opt_client_cfg = load_oauth_client_json(
                        expanded_json, secret_override=client_secret_override
                    )
                except Exception:
                    opt_client_cfg = None
        branding_info = collect_branding_info(
            project_root,
            web_env_path=args.web_env,
            android_env_path=args.android_env,
            client_cfg=opt_client_cfg,
            support_email=args.support_email,
        )
        _print_branding_guide(branding_info)
        if args.open_branding and not args.dry_run:
            webbrowser.open(branding_info["branding_console_url"])
        return 0

    if args.firebase_check_only:
        if fb_info["projectId"] and not fb_info["hasFirebaserc"]:
            ensure_firebaserc(project_root, fb_info["projectId"])
            fb_info = detect_firebase_setup(project_root)
        _format_capability_report([], fb_info)
        if args.deploy_rules and not args.dry_run:
            deploy_firestore_rules(project_root, fb_info["projectId"])
        return 0

    if args.check_apis:
        check_json_path = (
            args.client_json.strip()
            or os.environ.get("GOOGLE_OAUTH_CLIENT_JSON", "").strip()
            or android_env_values.get("GOOGLE_OAUTH_CLIENT_JSON", "").strip()
        )
        refresh_token = (
            os.environ.get("GOOGLE_OAUTH_REFRESH_TOKEN", "").strip()
            or android_env_values.get("GOOGLE_OAUTH_REFRESH_TOKEN", "").strip()
        )
        if not check_json_path:
            print(
                "[google_oauth_setup] ERROR: Pass --client-json or set GOOGLE_OAUTH_CLIENT_JSON in deploy/android/.env.",
                file=sys.stderr,
            )
            return 1
        try:
            client_cfg = load_oauth_client_json(
                os.path.expanduser(check_json_path),
                secret_override=client_secret_override,
            )
            scopes = resolve_scopes(args.profile, args.extra_scope)
            proj_ref = _console_project_ref(
                client_cfg,
                fb_info["projectId"] or android_env_values.get("FIREBASE_PROJECT_ID", ""),
            )
            if not refresh_token:
                print_oauth_prerequisites(
                    client_cfg,
                    scopes,
                    project_id=proj_ref,
                    contact_email=contact_email_hint,
                    profile=args.profile,
                )
                print(
                    "\n[google_oauth_setup] GOOGLE_OAUTH_REFRESH_TOKEN is not set yet. "
                    "Complete setup above, then run google_oauth_setup.py without --check-apis.",
                    file=sys.stderr,
                )
                return 1
            tokens = exchange_refresh_token(client_cfg, refresh_token)
            try:
                granted = verify_token_scopes(str(tokens["access_token"]))
            except Exception:
                granted = str(tokens.get("scope") or "").split()
            _format_capability_report(granted, fb_info)
            results = probe_api_access(
                str(tokens["access_token"]),
                scopes=scopes,
                project_id=proj_ref,
                package_name=package_name_hint,
                admob_publisher_id=admob_pub_hint,
                granted_scopes=granted,
            )
            print_api_probe_report(results, project_id=proj_ref)
            blocking = [
                r
                for r in results
                if r["status"] in {"API_DISABLED", "PERMISSION_DENIED", "MISSING_SCOPE", "ERROR"}
            ]
            return 1 if blocking else 0
        except Exception as exc:
            print(f"[google_oauth_setup] ERROR: {exc}", file=sys.stderr)
            return 1

    client_json_path = (
        args.client_json.strip()
        or os.environ.get("GOOGLE_OAUTH_CLIENT_JSON", "").strip()
        or android_env_values.get("GOOGLE_OAUTH_CLIENT_JSON", "").strip()
    )
    if not client_json_path:
        print(
            "[google_oauth_setup] ERROR: Pass --client-json <path/to/client_secret.json> "
            "(or set GOOGLE_OAUTH_CLIENT_JSON).",
            file=sys.stderr,
        )
        return 1

    try:
        client_cfg = load_oauth_client_json(
            client_json_path, secret_override=client_secret_override
        )
        scopes = resolve_scopes(args.profile, args.extra_scope)
    except Exception as exc:
        print(f"[google_oauth_setup] ERROR: {exc}", file=sys.stderr)
        return 1

    proj_ref = _console_project_ref(
        client_cfg,
        fb_info["projectId"] or android_env_values.get("FIREBASE_PROJECT_ID", ""),
    )

    if args.dry_run:
        verifier, challenge = generate_pkce_pair()
        _, preview_port, preview_host, preview_path = resolve_loopback_target(
            client_cfg, args.port
        )
        preview_redirect = f"http://{preview_host}:{preview_port or 8765}{preview_path}"
        preview_url = build_auth_url(
            client_cfg,
            redirect_uri=preview_redirect,
            scopes=scopes,
            state="dry-run-state",
            code_challenge=challenge,
        )
        print("[google_oauth_setup] [dry-run] Validated OAuth Client JSON:")
        print(f"  Client Kind   : {client_cfg['client_kind']}")
        print(f"  Client ID     : {client_cfg['client_id']}")
        print(f"  Profile       : {args.profile}")
        print(f"  Scopes        : {', '.join(scopes)}")
        print(f"  Auth URL      : {preview_url}")
        print_oauth_prerequisites(
            client_cfg,
            scopes,
            project_id=proj_ref,
            contact_email=contact_email_hint,
            profile=args.profile,
        )
        _format_capability_report(scopes, fb_info)
        branding_info = collect_branding_info(
            project_root,
            web_env_path=args.web_env,
            android_env_path=args.android_env,
            client_cfg=client_cfg,
            support_email=args.support_email,
        )
        _print_branding_guide(branding_info)
        return 0

    try:
        if args.manual_code:
            print_oauth_prerequisites(
                client_cfg,
                scopes,
                project_id=proj_ref,
                contact_email=contact_email_hint,
                profile=args.profile,
            )
            verifier, challenge = generate_pkce_pair()
            state = secrets.token_urlsafe(24)
            redirect_uri = "http://127.0.0.1"
            url = build_auth_url(
                client_cfg,
                redirect_uri=redirect_uri,
                scopes=scopes,
                state=state,
                code_challenge=challenge,
            )
            print("\n[google_oauth_setup] Open this URL in any browser:\n")
            print(f"  {url}\n")
            pasted = input("Paste the full redirect URL (or 'code' value): ")
            code = extract_code_from_input(pasted, expected_state=state)
        else:
            code, redirect_uri, verifier = _run_loopback_flow(
                client_cfg,
                scopes=scopes,
                port=args.port,
                no_browser=args.no_browser,
                project_id=proj_ref,
                contact_email=contact_email_hint,
                profile=args.profile,
            )

        tokens = exchange_code_for_tokens(
            client_cfg,
            code=code,
            redirect_uri=redirect_uri,
            code_verifier=verifier,
        )
        refresh_token = str(tokens.get("refresh_token") or "").strip()
        if not refresh_token:
            raise RuntimeError(
                "Google did not return a refresh_token. Revoke prior consent in Google Account Permissions "
                "or ensure prompt=consent was used."
            )

        try:
            granted = verify_token_scopes(str(tokens["access_token"]))
        except Exception:
            granted = str(tokens.get("scope") or "").split()

        if fb_info["projectId"] and not fb_info["hasFirebaserc"]:
            ensure_firebaserc(project_root, fb_info["projectId"])
            fb_info = detect_firebase_setup(project_root)

        _format_capability_report(granted, fb_info)

        if not args.skip_api_check:
            results = probe_api_access(
                str(tokens["access_token"]),
                scopes=scopes,
                project_id=proj_ref,
                package_name=package_name_hint,
                admob_publisher_id=admob_pub_hint,
                granted_scopes=granted,
            )
            print_api_probe_report(results, project_id=proj_ref)

        if not args.no_write_env:
            abs_client_json = os.path.abspath(client_json_path)
            android_updates = {
                "GOOGLE_OAUTH_CLIENT_JSON": abs_client_json,
                "GOOGLE_OAUTH_REFRESH_TOKEN": refresh_token,
            }
            if fb_info["projectId"]:
                android_updates["FIREBASE_PROJECT_ID"] = fb_info["projectId"]
            upsert_env_file(
                args.android_env,
                android_updates,
                template_path=default_android_tpl,
            )
            print(f"\n[google_oauth_setup] Saved unified OAuth credentials -> {args.android_env}")

            if args.write_web_env or os.path.isfile(args.web_env):
                web_updates = {
                    "ADSENSE_OAUTH_CLIENT_JSON": abs_client_json,
                    "ADSENSE_OAUTH_REFRESH_TOKEN": refresh_token,
                }
                upsert_env_file(
                    args.web_env,
                    web_updates,
                    template_path=default_web_tpl,
                )
                print(f"[google_oauth_setup] Saved AdSense OAuth credentials -> {args.web_env}")

        if args.deploy_rules:
            deploy_firestore_rules(project_root, fb_info["projectId"])
            print("[google_oauth_setup] Deployed firestore.rules cleanly.")

        branding_info = collect_branding_info(
            project_root,
            web_env_path=args.web_env,
            android_env_path=args.android_env,
            client_cfg=client_cfg,
            support_email=args.support_email,
        )
        _print_branding_guide(branding_info)

        return 0
    except KeyboardInterrupt:
        print_access_denied_help(
            client_cfg,
            scopes,
            project_id=proj_ref,
            contact_email=contact_email_hint,
            profile=args.profile,
            error_reason="cancelled with Ctrl+C while waiting for Google OAuth callback",
        )
        return 1
    except TimeoutError as exc:
        print_access_denied_help(
            client_cfg,
            scopes,
            project_id=proj_ref,
            contact_email=contact_email_hint,
            profile=args.profile,
            error_reason=str(exc),
        )
        return 1
    except Exception as exc:
        err_text = str(exc)
        if any(
            marker in err_text.lower()
            for marker in (
                "access_denied",
                "org_internal",
                "invalid_scope",
                "redirect_uri_mismatch",
                "unauthorized_client",
            )
        ):
            print_access_denied_help(
                client_cfg,
                scopes,
                project_id=proj_ref,
                contact_email=contact_email_hint,
                profile=args.profile,
                error_reason=err_text,
            )
        else:
            print(f"[google_oauth_setup] ERROR: {err_text}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
