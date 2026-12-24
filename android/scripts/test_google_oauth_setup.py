#!/usr/bin/env python3
"""Unit tests for unified google_oauth_setup.py and OAuth client JSON wiring across deploy scripts."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import os
import stat
import sys
import tempfile
import unittest
import urllib.parse

THIS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(THIS_DIR)))
WEB_SCRIPTS_DIR = os.path.join(REPO_ROOT, "deploy", "web", "scripts")

sys.path.insert(0, THIS_DIR)
sys.path.insert(0, WEB_SCRIPTS_DIR)

import ensure_admob  # noqa: E402
import ensure_ads  # noqa: E402
import google_oauth_setup  # noqa: E402
import manage_vip  # noqa: E402
import play_publish  # noqa: E402


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_args: object) -> None:
        return None


def _write_desktop_client_json(tmpdir: str, filename: str = "client_secret.json") -> str:
    path = os.path.join(tmpdir, filename)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(
            {
                "installed": {
                    "client_id": "123456-abc.apps.googleusercontent.com",
                    "client_secret": "GOCSPX-test-secret",
                    "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                    "token_uri": "https://oauth2.googleapis.com/token",
                }
            },
            handle,
        )
    return path


class GoogleOAuthSetupTests(unittest.TestCase):
    def test_load_desktop_and_web_and_reject_service_account(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            desktop_path = _write_desktop_client_json(tmpdir)
            parsed = google_oauth_setup.load_oauth_client_json(desktop_path)
            self.assertEqual(parsed["client_kind"], "installed")
            self.assertEqual(parsed["client_id"], "123456-abc.apps.googleusercontent.com")

            web_path = os.path.join(tmpdir, "web_client.json")
            with open(web_path, "w", encoding="utf-8") as handle:
                json.dump(
                    {
                        "web": {
                            "client_id": "999-web.apps.googleusercontent.com",
                            "client_secret": "GOCSPX-web",
                        }
                    },
                    handle,
                )
            parsed_web = google_oauth_setup.load_oauth_client_json(web_path)
            self.assertEqual(parsed_web["client_kind"], "web")
            self.assertEqual(parsed_web["token_uri"], google_oauth_setup.DEFAULT_TOKEN_URI)
            self.assertEqual(parsed_web["redirect_uris"], [])

            sa_path = os.path.join(tmpdir, "sa.json")
            with open(sa_path, "w", encoding="utf-8") as handle:
                json.dump({"type": "service_account", "client_email": "x@y.iam"}, handle)
            with self.assertRaises(ValueError) as ctx:
                google_oauth_setup.load_oauth_client_json(sa_path)
            self.assertIn("PLAY_SERVICE_ACCOUNT_JSON", str(ctx.exception))

            android_no_secret = os.path.join(tmpdir, "android_no_secret.json")
            with open(android_no_secret, "w", encoding="utf-8") as handle:
                json.dump(
                    {
                        "installed": {
                            "client_id": "777-mob.apps.googleusercontent.com",
                            "project_id": "demo-proj",
                        }
                    },
                    handle,
                )
            with self.assertRaises(ValueError) as ctx_secret:
                google_oauth_setup.load_oauth_client_json(android_no_secret)
            msg = str(ctx_secret.exception)
            self.assertIn("Desktop app", msg)
            self.assertIn("+ Add secret", msg)
            self.assertIn("project=demo-proj", msg)

            parsed_override = google_oauth_setup.load_oauth_client_json(
                android_no_secret, secret_override="GOCSPX-override"
            )
            self.assertEqual(parsed_override["client_secret"], "GOCSPX-override")
            self.assertEqual(parsed_override["project_id"], "demo-proj")

            flat_path = os.path.join(tmpdir, "flat.json")
            with open(flat_path, "w", encoding="utf-8") as handle:
                json.dump({"client_id": "888-flat.apps.googleusercontent.com"}, handle)
            with self.assertRaises(ValueError) as ctx_flat:
                google_oauth_setup.load_oauth_client_json(flat_path)
            self.assertIn("Desktop app", str(ctx_flat.exception))

    def test_resolve_loopback_target_handles_installed_and_web_clients(self) -> None:
        self.assertEqual(
            google_oauth_setup.resolve_loopback_target({"client_kind": "installed"}, 0),
            ("127.0.0.1", 0, "127.0.0.1", "/callback"),
        )
        self.assertEqual(
            google_oauth_setup.resolve_loopback_target(
                {
                    "client_kind": "web",
                    "redirect_uris": [
                        "https://wordle.wit4you.com/__/auth/handler",
                        "http://localhost:9123/oauth2callback",
                    ],
                },
                0,
            ),
            ("127.0.0.1", 9123, "localhost", "/oauth2callback"),
        )
        self.assertEqual(
            google_oauth_setup.resolve_loopback_target(
                {"client_kind": "web", "redirect_uris": ["https://wordle.wit4you.com/cb"]},
                0,
            ),
            ("127.0.0.1", 8765, "127.0.0.1", "/callback"),
        )
        self.assertEqual(
            google_oauth_setup.resolve_loopback_target(
                {
                    "client_kind": "web",
                    "redirect_uris": ["http://localhost:9123/oauth2callback"],
                },
                8080,
            ),
            ("127.0.0.1", 8080, "127.0.0.1", "/callback"),
        )

    def test_pkce_and_auth_url_contains_all_scopes(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            client_cfg = google_oauth_setup.load_oauth_client_json(
                _write_desktop_client_json(tmpdir)
            )
            verifier, challenge = google_oauth_setup.generate_pkce_pair()
            expected_challenge = (
                base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
                .rstrip(b"=")
                .decode("ascii")
            )
            self.assertEqual(challenge, expected_challenge)

            scopes = google_oauth_setup.resolve_scopes("all")
            url = google_oauth_setup.build_auth_url(
                client_cfg,
                redirect_uri="http://127.0.0.1:9000/callback",
                scopes=scopes,
                state="csrf-state",
                code_challenge=challenge,
            )
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            self.assertEqual(qs["code_challenge_method"], ["S256"])
            self.assertEqual(qs["access_type"], ["offline"])
            self.assertEqual(qs["prompt"], ["consent"])
            granted = set(qs["scope"][0].split())
            self.assertTrue(
                {
                    google_oauth_setup.SCOPE_PLAY,
                    google_oauth_setup.SCOPE_ADMOB,
                    google_oauth_setup.SCOPE_ADSENSE,
                    google_oauth_setup.SCOPE_FIRESTORE,
                    google_oauth_setup.SCOPE_FIREBASE,
                    google_oauth_setup.SCOPE_IDENTITYTOOLKIT,
                }.issubset(granted)
            )
            self.assertIn(
                google_oauth_setup.SCOPE_IDENTITYTOOLKIT,
                google_oauth_setup.resolve_scopes("web"),
            )
            self.assertIn(
                google_oauth_setup.SCOPE_IDENTITYTOOLKIT,
                google_oauth_setup.resolve_scopes("firebase"),
            )

    def test_token_exchange_and_env_upsert(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            client_cfg = google_oauth_setup.load_oauth_client_json(
                _write_desktop_client_json(tmpdir)
            )

            def fake_urlopen(req, timeout=20):  # type: ignore[no-untyped-def]
                body = urllib.parse.parse_qs(req.data.decode("utf-8"))
                self.assertEqual(body["grant_type"], ["authorization_code"])
                self.assertEqual(body["code"], ["auth-code-123"])
                self.assertEqual(body["code_verifier"], ["ver-1"])
                return _FakeResponse(
                    {
                        "access_token": "ya29.access",
                        "refresh_token": "1//refresh-xyz",
                        "scope": " ".join(google_oauth_setup.resolve_scopes("all")),
                    }
                )

            tokens = google_oauth_setup.exchange_code_for_tokens(
                client_cfg,
                code="auth-code-123",
                redirect_uri="http://127.0.0.1:9000/callback",
                code_verifier="ver-1",
                urlopen_fn=fake_urlopen,
            )
            self.assertEqual(tokens["refresh_token"], "1//refresh-xyz")

            tpl = os.path.join(tmpdir, ".env.example")
            with open(tpl, "w", encoding="utf-8") as handle:
                handle.write('PLAY_TRACK="internal"\nGOOGLE_OAUTH_CLIENT_JSON=""\n')
            env_out = os.path.join(tmpdir, ".env")
            google_oauth_setup.upsert_env_file(
                env_out,
                {
                    "GOOGLE_OAUTH_CLIENT_JSON": "/abs/client_secret.json",
                    "GOOGLE_OAUTH_REFRESH_TOKEN": "1//refresh-xyz",
                },
                template_path=tpl,
            )
            mode = stat.S_IMODE(os.stat(env_out).st_mode)
            self.assertEqual(mode, 0o600)
            with open(env_out, "r", encoding="utf-8") as handle:
                written = handle.read()
            self.assertIn('PLAY_TRACK="internal"', written)
            self.assertIn('GOOGLE_OAUTH_CLIENT_JSON="/abs/client_secret.json"', written)
            self.assertIn('GOOGLE_OAUTH_REFRESH_TOKEN="1//refresh-xyz"', written)

    def test_detect_firebase_setup_finds_word_le_earn(self) -> None:
        info = google_oauth_setup.detect_firebase_setup(REPO_ROOT)
        self.assertEqual(info["projectId"], "word-le-earn")
        self.assertTrue(info["hasFirebaseJson"])
        self.assertTrue(info["hasGoogleServicesJson"])
        self.assertTrue(info["hasFirestoreRules"])
        self.assertTrue(info["hasFirebaserc"])

    def test_unified_oauth_works_across_play_admob_adsense_and_vip(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            client_json = _write_desktop_client_json(tmpdir)
            aab_path = os.path.join(tmpdir, "app-release.aab")
            with open(aab_path, "wb") as handle:
                handle.write(b"PK\x03\x04aab")
            products_path = os.path.join(tmpdir, "products.json")
            with open(products_path, "w", encoding="utf-8") as handle:
                json.dump(
                    {
                        "products": [
                            {
                                "sku": "vip_lifetime",
                                "purchaseType": "managedUser",
                                "status": "active",
                                "defaultPrice": {"priceMicros": "9990000", "currency": "USD"},
                            }
                        ]
                    },
                    handle,
                )

            def fake_urlopen(req, timeout=120):  # type: ignore[no-untyped-def]
                url = req.full_url
                method = req.get_method()
                if url == "https://oauth2.googleapis.com/token":
                    return _FakeResponse({"access_token": "ya29.unified"})
                if url.endswith("/edits"):
                    return _FakeResponse({"id": "edit-oauth"})
                if "/bundles?" in url:
                    return _FakeResponse({"versionCode": 7})
                if method == "GET" and "/inappproducts" in url:
                    return _FakeResponse({"inappproduct": []})
                if "admob.googleapis.com" in url and method == "GET":
                    return _FakeResponse(
                        {
                            "adUnits": [
                                {
                                    "appId": "ca-app-pub-111~222",
                                    "adUnitId": "ca-app-pub-111/ban",
                                    "displayName": "Android Banner",
                                    "adFormat": "BANNER",
                                }
                            ]
                        }
                    )
                if "admob.googleapis.com" in url and method == "POST":
                    fmt = json.loads(req.data.decode("utf-8"))["adFormat"]
                    return _FakeResponse({"adUnitId": f"ca-app-pub-111/{fmt.lower()}"})
                if "adsense.googleapis.com" in url and method == "GET":
                    return _FakeResponse(
                        {
                            "adUnits": [
                                {
                                    "reportingDimensionId": "777",
                                    "displayName": "WordLearn Web Banner",
                                    "state": "ACTIVE",
                                },
                                {
                                    "reportingDimensionId": "888",
                                    "displayName": "WordLearn Web Detail",
                                    "state": "ACTIVE",
                                },
                            ]
                        }
                    )
                return _FakeResponse({})

            # 1. Play Console release + IAP SKU creation via unified OAuth
            play_res = play_publish.publish_to_play_console(
                package_name="com.wit4you.wordlearn",
                aab_path=aab_path,
                oauth_client_json=client_json,
                oauth_refresh_token="1//refresh",
                track="production",
                status="draft",
                products_path=products_path,
                sync_products=True,
                urlopen_fn=fake_urlopen,
            )
            self.assertTrue(play_res["committed"])
            self.assertEqual(play_res["products"]["created"], ["vip_lifetime"])

            # 2. AdMob unit resolution via GOOGLE_OAUTH_*
            admob_cfg, _ = ensure_admob.resolve_admob_config(
                {
                    "ADMOB_ANDROID_APP_ID": "ca-app-pub-111~222",
                    "GOOGLE_OAUTH_CLIENT_JSON": client_json,
                    "GOOGLE_OAUTH_REFRESH_TOKEN": "1//refresh",
                },
                urlopen_fn=fake_urlopen,
            )
            self.assertEqual(admob_cfg["units"]["banner"], "ca-app-pub-111/ban")
            self.assertEqual(admob_cfg["units"]["rewarded"], "ca-app-pub-111/rewarded")

            # 3. Web AdSense unit resolution via ADSENSE_OAUTH_CLIENT_JSON
            ads_cfg, _ = ensure_ads.resolve_ad_units(
                {
                    "ADSENSE_CLIENT_ID": "ca-pub-555",
                    "ADSENSE_BANNER_UNIT_NAME": "WordLearn Web Banner",
                    "ADSENSE_DETAIL_UNIT_NAME": "WordLearn Web Detail",
                    "ADSENSE_OAUTH_CLIENT_JSON": client_json,
                    "ADSENSE_OAUTH_REFRESH_TOKEN": "1//refresh",
                },
                urlopen_fn=fake_urlopen,
            )
            self.assertEqual(ads_cfg["slots"], {"banner": "777", "detail": "888"})

            # 4. Firestore VIP grant via OAuth + auto-detected word-le-earn project ID
            vip_res = manage_vip.execute_vip_action(
                action="grant",
                uid="user-abc",
                oauth_client_json=client_json,
                oauth_refresh_token="1//refresh",
                urlopen_fn=fake_urlopen,
            )
            self.assertTrue(vip_res["vip_entitlement"])

    def test_extract_root_domain_and_branding_helper(self) -> None:
        self.assertEqual(
            google_oauth_setup.extract_root_domain("https://wordle.wit4you.com"),
            "wit4you.com",
        )
        self.assertEqual(
            google_oauth_setup.extract_root_domain("sub.example.co.uk"),
            "example.co.uk",
        )
        self.assertEqual(
            google_oauth_setup.extract_root_domain("http://127.0.0.1:8765/callback"),
            "",
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            web_dir = os.path.join(tmpdir, "web", "icons")
            os.makedirs(web_dir, exist_ok=True)
            with open(os.path.join(tmpdir, "web", "privacy.html"), "w", encoding="utf-8") as f:
                f.write("<html>privacy</html>")
            with open(os.path.join(tmpdir, "web", "terms.html"), "w", encoding="utf-8") as f:
                f.write("<html>terms</html>")
            logo_file = os.path.join(web_dir, "oauth-logo-120.png")
            with open(logo_file, "wb") as f:
                f.write(b"png")
            with open(os.path.join(tmpdir, "web", "manifest.json"), "w", encoding="utf-8") as f:
                json.dump({"short_name": "Word-Le-Earn"}, f)

            web_env = os.path.join(tmpdir, "web.env")
            with open(web_env, "w", encoding="utf-8") as f:
                f.write(
                    "\n".join(
                        [
                            'WEB_URL="https://game.example.com"',
                            'FIREBASE_WEB_AUTH_DOMAIN="game.example.com"',
                            'SUPPORT_EMAIL="help@example.com"',
                        ]
                    )
                    + "\n"
                )

            info = google_oauth_setup.collect_branding_info(
                tmpdir,
                web_env_path=web_env,
                client_cfg={"client_id": "200712147136-abc.apps.googleusercontent.com"},
            )
            self.assertEqual(info["app_name"], "Word-Le-Earn")
            self.assertEqual(info["home_page"], "https://game.example.com/")
            self.assertEqual(info["privacy_policy_url"], "https://game.example.com/privacy.html")
            self.assertEqual(info["terms_of_service_url"], "https://game.example.com/terms.html")
            self.assertEqual(info["authorized_domains"], ["example.com"])
            self.assertEqual(info["support_email"], "help@example.com")
            self.assertEqual(info["logo_path"], logo_file)
            self.assertTrue(info["privacy_file_exists"])
            self.assertTrue(info["terms_file_exists"])
            self.assertEqual(
                info["branding_console_url"],
                "https://console.cloud.google.com/auth/branding?project=200712147136",
            )

        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            rc = google_oauth_setup.main(
                ["--branding", "--support-email", "ops@example.com"]
            )
        self.assertEqual(rc, 0)
        out = stdout.getvalue()
        self.assertIn("privacy.html", out)
        self.assertIn("terms.html", out)
        self.assertIn("ops@example.com", out)
        self.assertIn("https://console.cloud.google.com/auth/branding", out)

    def test_probe_api_access_and_prerequisites_diagnostics(self) -> None:
        import urllib.error

        def fake_urlopen(req, timeout=15):  # type: ignore[no-untyped-def]
            url = req.full_url
            if "androidpublisher.googleapis.com" in url:
                err = json.dumps({"error": {"code": 404, "message": "Edit 0 was not found."}}).encode("utf-8")
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(err))
            if "admob.googleapis.com" in url:
                err = json.dumps({"error": {"code": 403, "message": "AdMob API has not been used in project sudoku-39a24", "details": [{"reason": "SERVICE_DISABLED"}]}}).encode("utf-8")
                raise urllib.error.HTTPError(url, 403, "Forbidden", {}, io.BytesIO(err))
            if "adsense.googleapis.com" in url:
                err = json.dumps({"error": {"code": 403, "message": "The caller does not have permission"}}).encode("utf-8")
                raise urllib.error.HTTPError(url, 403, "Forbidden", {}, io.BytesIO(err))
            if "firestore.googleapis.com" in url:
                return _FakeResponse({"databases": []})
            if "identitytoolkit.googleapis.com" in url:
                err = json.dumps({"error": {"code": 404, "message": "CONFIGURATION_NOT_FOUND"}}).encode("utf-8")
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(err))
            return _FakeResponse({})

        scopes = google_oauth_setup.resolve_scopes("all")
        granted = [s for s in scopes if s != google_oauth_setup.SCOPE_FIREBASE]
        results = google_oauth_setup.probe_api_access(
            "ya29.test",
            scopes=scopes,
            project_id="sudoku-39a24",
            package_name="com.wit4you.sudoku",
            admob_publisher_id="ca-app-pub-8206163326690873~7929142390",
            granted_scopes=granted,
            urlopen_fn=fake_urlopen,
        )
        by_scope = {r["scope"]: r for r in results}
        self.assertEqual(by_scope[google_oauth_setup.SCOPE_PLAY]["status"], "OK")
        self.assertEqual(by_scope[google_oauth_setup.SCOPE_ADMOB]["status"], "API_DISABLED")
        self.assertEqual(by_scope[google_oauth_setup.SCOPE_ADSENSE]["status"], "PERMISSION_DENIED")
        self.assertEqual(by_scope[google_oauth_setup.SCOPE_FIRESTORE]["status"], "OK")
        self.assertEqual(by_scope[google_oauth_setup.SCOPE_FIREBASE]["status"], "MISSING_SCOPE")
        self.assertEqual(by_scope[google_oauth_setup.SCOPE_IDENTITYTOOLKIT]["status"], "NOT_INITIALIZED")

        # Without publisher/app ID, AdMob probe returns SKIPPED instead of hitting /v1/accounts
        skipped = google_oauth_setup.probe_api_access(
            "ya29.test",
            scopes=[google_oauth_setup.SCOPE_ADMOB],
            granted_scopes=scopes,
            urlopen_fn=fake_urlopen,
        )
        self.assertEqual(skipped[0]["status"], "SKIPPED")
        self.assertEqual(
            google_oauth_setup.normalize_admob_publisher_id("", "ca-app-pub-8206163326690873~7929142390"),
            "pub-8206163326690873",
        )

        buf = io.StringIO()
        google_oauth_setup.print_access_denied_help(
            {"client_id": "972618371517-x.apps.googleusercontent.com", "project_id": "sudoku-39a24"},
            scopes,
            project_id="sudoku-39a24",
            contact_email="wit4you.com@gmail.com",
            profile="all",
            error_reason="access_denied",
            stream=buf,
        )
        text = buf.getvalue()
        self.assertIn("access_denied", text)
        self.assertIn("wit4you.com@gmail.com", text)
        self.assertIn("https://console.cloud.google.com/auth/audience?project=sudoku-39a24", text)
        self.assertIn("https://console.cloud.google.com/auth/scopes?project=sudoku-39a24", text)
        self.assertIn("https://console.cloud.google.com/apis/library/androidpublisher.googleapis.com?project=sudoku-39a24", text)


if __name__ == "__main__":
    unittest.main()
