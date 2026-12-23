#!/usr/bin/env python3
"""Manage backend Firestore VIP entitlements (grant/revoke/status) using a Firebase Service Account."""

from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

import ensure_admob
import google_oauth_setup
import play_publish


FIRESTORE_SCOPE = "https://www.googleapis.com/auth/datastore"
FIRESTORE_API_BASE = "https://firestore.googleapis.com/v1"


def _doc_url(project_id: str, collection: str, uid: str) -> str:
    return (
        f"{FIRESTORE_API_BASE}/projects/{urllib.parse.quote(project_id, safe='')}"
        f"/databases/(default)/documents/{urllib.parse.quote(collection, safe='')}"
        f"/{urllib.parse.quote(uid, safe='')}"
    )


def _decode_firestore_value(raw: dict[str, Any] | None) -> Any:
    if not isinstance(raw, dict):
        return None
    if "booleanValue" in raw:
        return bool(raw["booleanValue"])
    if "stringValue" in raw:
        return str(raw["stringValue"])
    if "timestampValue" in raw:
        return str(raw["timestampValue"])
    if "integerValue" in raw:
        return int(raw["integerValue"])
    if "nullValue" in raw:
        return None
    return raw


def _fetch_firestore_token(
    service_account: dict[str, Any],
    *,
    urlopen_fn: Callable[..., Any] = urllib.request.urlopen,
) -> str:
    token_uri = str(service_account.get("token_uri") or play_publish.DEFAULT_TOKEN_URI)
    assertion = play_publish.build_jwt_assertion(service_account, scope=FIRESTORE_SCOPE)
    body = urllib.parse.urlencode(
        {
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": assertion,
        }
    ).encode("utf-8")
    data = play_publish._http_request(
        token_uri,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        body=body,
        urlopen_fn=urlopen_fn,
    )
    token = str(data.get("access_token") or "").strip()
    if not token:
        raise RuntimeError("Firestore OAuth token exchange returned no access_token")
    return token


def execute_vip_action(
    *,
    action: str,
    uid: str,
    service_account_path: str = "",
    oauth_client_json: str = "",
    oauth_refresh_token: str = "",
    project_id: str = "",
    env_name: str = "prod",
    plan: str = "vip_lifetime",
    days: int | None = None,
    dry_run: bool = False,
    urlopen_fn: Callable[..., Any] = urllib.request.urlopen,
) -> dict[str, Any]:
    if not uid.strip():
        raise ValueError("uid must not be empty")
    collection = "dev_users" if env_name == "dev" else "prod_users"
    sa: dict[str, Any] | None = None
    if service_account_path.strip():
        sa = play_publish.load_service_account(service_account_path.strip())

    effective_project = project_id.strip() or (
        str(sa.get("project_id") or "").strip() if sa else ""
    )
    if not effective_project:
        repo_root = os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        )
        effective_project = google_oauth_setup.detect_firebase_setup(repo_root)["projectId"]
    if not effective_project:
        raise ValueError(
            "FIREBASE_PROJECT_ID is required (not found in service account JSON or Firebase config)."
        )

    url = _doc_url(effective_project, collection, uid.strip())
    if dry_run:
        summary = {
            "dryRun": True,
            "action": action,
            "projectId": effective_project,
            "collection": collection,
            "uid": uid.strip(),
            "plan": plan if action == "grant" else None,
            "days": days if action == "grant" else None,
        }
        print(json.dumps(summary, indent=2))
        return summary

    if sa is not None:
        token = _fetch_firestore_token(sa, urlopen_fn=urlopen_fn)
    elif oauth_client_json.strip() and oauth_refresh_token.strip():
        token = play_publish.fetch_oauth_user_token(
            refresh_token=oauth_refresh_token.strip(),
            client_json_path=oauth_client_json.strip(),
            urlopen_fn=urlopen_fn,
        )
    else:
        raise ValueError(
            "Missing Firestore credentials: set FIREBASE_SERVICE_ACCOUNT_JSON OR GOOGLE_OAUTH_CLIENT_JSON + GOOGLE_OAUTH_REFRESH_TOKEN."
        )
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    if action == "status":
        try:
            doc = play_publish._http_request(
                url,
                method="GET",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                urlopen_fn=urlopen_fn,
            )
        except RuntimeError as exc:
            if "HTTP 404" in str(exc):
                out = {
                    "exists": False,
                    "collection": collection,
                    "uid": uid.strip(),
                    "vip_entitlement": False,
                }
                print(json.dumps(out, indent=2))
                return out
            raise

        fields = doc.get("fields") or {}
        out = {
            "exists": True,
            "collection": collection,
            "uid": uid.strip(),
            "vip_entitlement": _decode_firestore_value(fields.get("vip_entitlement")) or False,
            "vip_mode": _decode_firestore_value(fields.get("vip_mode")) or False,
            "vip_plan": _decode_firestore_value(fields.get("vip_plan")),
            "vip_source": _decode_firestore_value(fields.get("vip_source")),
            "vip_expires_at": _decode_firestore_value(fields.get("vip_expires_at")),
        }
        print(json.dumps(out, indent=2))
        return out

    if action == "grant":
        fields_payload: dict[str, Any] = {
            "vip_entitlement": {"booleanValue": True},
            "vip_plan": {"stringValue": plan},
            "vip_source": {"stringValue": "admin_cli"},
        }
        if days is not None:
            if days <= 0:
                raise ValueError("--days must be positive")
            exp_dt = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(
                days=days
            )
            fields_payload["vip_expires_at"] = {
                "timestampValue": exp_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
            }
        else:
            fields_payload["vip_expires_at"] = {"nullValue": None}

        mask_params = "&".join(
            f"updateMask.fieldPaths={urllib.parse.quote(k, safe='')}"
            for k in fields_payload.keys()
        )
        play_publish._http_request(
            f"{url}?{mask_params}",
            method="PATCH",
            headers=headers,
            body=json.dumps({"fields": fields_payload}).encode("utf-8"),
            urlopen_fn=urlopen_fn,
        )
        print(f"[manage_vip] Granted VIP ({plan}) to {collection}/{uid.strip()}")
        return {
            "action": "grant",
            "collection": collection,
            "uid": uid.strip(),
            "vip_entitlement": True,
            "plan": plan,
        }

    if action == "revoke":
        fields_payload = {
            "vip_entitlement": {"booleanValue": False},
            "vip_mode": {"booleanValue": False},
            "vip_expires_at": {"nullValue": None},
        }
        mask_params = "&".join(
            f"updateMask.fieldPaths={urllib.parse.quote(k, safe='')}"
            for k in fields_payload.keys()
        )
        play_publish._http_request(
            f"{url}?{mask_params}",
            method="PATCH",
            headers=headers,
            body=json.dumps({"fields": fields_payload}).encode("utf-8"),
            urlopen_fn=urlopen_fn,
        )
        print(f"[manage_vip] Revoked VIP on {collection}/{uid.strip()}")
        return {
            "action": "revoke",
            "collection": collection,
            "uid": uid.strip(),
            "vip_entitlement": False,
        }

    raise ValueError(f"Unsupported action: {action}")


def main(argv: list[str] | None = None) -> int:
    default_env = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"
    )
    parser = argparse.ArgumentParser(
        description="Manage Firestore VIP entitlements."
    )
    parser.add_argument("action", choices=["grant", "revoke", "status"])
    parser.add_argument("uid", help="Firebase Auth UID")
    parser.add_argument("--env-file", default=default_env)
    parser.add_argument("--env", choices=["prod", "dev"], default="")
    parser.add_argument("--plan", default="vip_lifetime")
    parser.add_argument("--days", type=int, default=None)
    parser.add_argument("--service-account", default="")
    parser.add_argument("--oauth-client-json", default="")
    parser.add_argument("--oauth-refresh-token", default="")
    parser.add_argument("--project-id", default="")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    cfg = ensure_admob.merge_env(args.env_file or None)
    deploy_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sa_path = args.service_account or cfg.get("FIREBASE_SERVICE_ACCOUNT_JSON", "").strip()
    if sa_path and not os.path.isabs(sa_path) and os.path.isfile(os.path.join(deploy_dir, sa_path)):
        sa_path = os.path.join(deploy_dir, sa_path)
    oauth_json = args.oauth_client_json or cfg.get("GOOGLE_OAUTH_CLIENT_JSON", "").strip()
    if oauth_json and not os.path.isabs(oauth_json) and os.path.isfile(os.path.join(deploy_dir, oauth_json)):
        oauth_json = os.path.join(deploy_dir, oauth_json)
    oauth_refresh = args.oauth_refresh_token or cfg.get("GOOGLE_OAUTH_REFRESH_TOKEN", "").strip()
    project_id = args.project_id or cfg.get("FIREBASE_PROJECT_ID", "").strip()
    env_name = args.env or cfg.get("FIREBASE_ENV", "").strip() or "prod"

    try:
        execute_vip_action(
            action=args.action,
            uid=args.uid,
            service_account_path=sa_path,
            oauth_client_json=oauth_json,
            oauth_refresh_token=oauth_refresh,
            project_id=project_id,
            env_name=env_name,
            plan=args.plan,
            days=args.days,
            dry_run=args.dry_run,
        )
        return 0
    except Exception as exc:
        print(f"[manage_vip] ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
