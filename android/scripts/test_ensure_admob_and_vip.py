#!/usr/bin/env python3
"""Unit tests for deploy/android/scripts/ensure_admob.py and manage_vip.py."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ensure_admob  # noqa: E402
import manage_vip  # noqa: E402


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_args: object) -> None:
        return None


def _generate_firebase_sa(tmpdir: str) -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    sa_path = os.path.join(tmpdir, "firebase-sa.json")
    with open(sa_path, "w", encoding="utf-8") as handle:
        json.dump(
            {
                "project_id": "wordlearn-demo",
                "client_email": "firebase-admin@wordlearn-demo.iam.gserviceaccount.com",
                "private_key": pem,
                "token_uri": "https://oauth2.googleapis.com/token",
            },
            handle,
        )
    return sa_path


class EnsureAdMobTests(unittest.TestCase):
    def test_explicit_units_and_shell_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = {
                "ADMOB_ANDROID_APP_ID": "ca-app-pub-111~222",
                "ADMOB_ANDROID_BANNER_UNIT_ID": "ca-app-pub-111/333",
                "ADMOB_ANDROID_INTERSTITIAL_UNIT_ID": "ca-app-pub-111/444",
                "ADMOB_ANDROID_REWARDED_UNIT_ID": "ca-app-pub-111/555",
            }
            resolved, updates = ensure_admob.resolve_admob_config(cfg)
            self.assertTrue(resolved["enabled"])
            self.assertEqual(resolved["publisherId"], "pub-111")
            self.assertEqual(updates, {})

            out_path = os.path.join(tmpdir, "admob.env")
            ensure_admob.write_shell_env_out(out_path, resolved)
            with open(out_path, "r", encoding="utf-8") as handle:
                content = handle.read()
            self.assertIn("ADMOB_ANDROID_APP_ID='ca-app-pub-111~222'", content)
            self.assertIn("ADMOB_ANDROID_BANNER_UNIT_ID=ca-app-pub-111/333", content)

    def test_api_list_and_create_missing_units(self) -> None:
        calls: list[tuple[str, str]] = []

        def fake_urlopen(req, timeout=20):  # type: ignore[no-untyped-def]
            method = req.get_method()
            calls.append((method, req.full_url))
            if method == "GET":
                return _FakeResponse(
                    {
                        "adUnits": [
                            {
                                "appId": "ca-app-pub-111~222",
                                "adUnitId": "ca-app-pub-111/banner1",
                                "displayName": "Android Banner",
                                "adFormat": "BANNER",
                            }
                        ]
                    }
                )
            body = json.loads(req.data.decode("utf-8"))
            fmt = body["adFormat"]
            return _FakeResponse({"adUnitId": f"ca-app-pub-111/{fmt.lower()}_new"})

        cfg = {
            "ADMOB_ANDROID_APP_ID": "ca-app-pub-111~222",
            "ADMOB_API_TOKEN": "tok-admob",
            "ADMOB_AUTO_CREATE": "true",
        }
        resolved, updates = ensure_admob.resolve_admob_config(cfg, urlopen_fn=fake_urlopen)
        self.assertEqual(resolved["units"]["banner"], "ca-app-pub-111/banner1")
        self.assertEqual(resolved["units"]["interstitial"], "ca-app-pub-111/interstitial_new")
        self.assertEqual(resolved["units"]["rewarded"], "ca-app-pub-111/rewarded_new")
        self.assertEqual(len(updates), 3)
        self.assertEqual([c[0] for c in calls], ["GET", "POST", "POST"])

    def test_api_403_falls_back_gracefully_unless_strict(self) -> None:
        def fake_urlopen(req, timeout=20):  # type: ignore[no-untyped-def]
            if req.get_method() == "GET":
                return _FakeResponse({"adUnits": []})
            raise urllib.error.HTTPError(
                req.full_url, 403, "Forbidden", {}, io.BytesIO(b'{"error":"limited"}')
            )

        cfg = {
            "ADMOB_ANDROID_APP_ID": "ca-app-pub-111~222",
            "ADMOB_API_TOKEN": "tok-admob",
        }
        resolved, updates = ensure_admob.resolve_admob_config(
            cfg, strict=False, urlopen_fn=fake_urlopen
        )
        self.assertTrue(resolved["enabled"])
        self.assertEqual(resolved["units"], {})
        self.assertEqual(updates, {})

        with self.assertRaises(RuntimeError):
            ensure_admob.resolve_admob_config(cfg, strict=True, urlopen_fn=fake_urlopen)


class ManageVipTests(unittest.TestCase):
    def test_grant_revoke_and_status_payloads(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            sa_path = _generate_firebase_sa(tmpdir)
            requests_seen: list[tuple[str, str, dict | None]] = []

            def fake_urlopen(req, timeout=120):  # type: ignore[no-untyped-def]
                method = req.get_method()
                body = (
                    json.loads(req.data.decode("utf-8"))
                    if req.headers.get("Content-type") == "application/json" and req.data
                    else None
                )
                requests_seen.append((method, req.full_url, body))
                if req.full_url == "https://oauth2.googleapis.com/token":
                    return _FakeResponse({"access_token": "fs-token"})
                if method == "GET":
                    return _FakeResponse(
                        {
                            "fields": {
                                "vip_entitlement": {"booleanValue": True},
                                "vip_mode": {"booleanValue": False},
                                "vip_plan": {"stringValue": "vip_lifetime"},
                            }
                        }
                    )
                return _FakeResponse({})

            res_grant = manage_vip.execute_vip_action(
                action="grant",
                uid="uid-42",
                service_account_path=sa_path,
                env_name="prod",
                plan="vip_lifetime",
                days=30,
                urlopen_fn=fake_urlopen,
            )
            self.assertTrue(res_grant["vip_entitlement"])
            patch_req = requests_seen[-1]
            self.assertEqual(patch_req[0], "PATCH")
            self.assertIn("/documents/prod_users/uid-42?", patch_req[1])
            assert patch_req[2] is not None
            self.assertEqual(
                patch_req[2]["fields"]["vip_entitlement"], {"booleanValue": True}
            )
            self.assertIn("timestampValue", patch_req[2]["fields"]["vip_expires_at"])

            res_status = manage_vip.execute_vip_action(
                action="status",
                uid="uid-42",
                service_account_path=sa_path,
                env_name="prod",
                urlopen_fn=fake_urlopen,
            )
            self.assertTrue(res_status["vip_entitlement"])
            self.assertEqual(res_status["vip_plan"], "vip_lifetime")

            res_revoke = manage_vip.execute_vip_action(
                action="revoke",
                uid="uid-42",
                service_account_path=sa_path,
                env_name="dev",
                urlopen_fn=fake_urlopen,
            )
            self.assertFalse(res_revoke["vip_entitlement"])
            revoke_req = requests_seen[-1]
            self.assertIn("/documents/dev_users/uid-42?", revoke_req[1])
            assert revoke_req[2] is not None
            self.assertEqual(
                revoke_req[2]["fields"]["vip_entitlement"], {"booleanValue": False}
            )
            self.assertEqual(
                revoke_req[2]["fields"]["vip_mode"], {"booleanValue": False}
            )


if __name__ == "__main__":
    unittest.main()
