#!/usr/bin/env python3
"""Unit tests for deploy/android/scripts/setup_wizard.py."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import setup_wizard  # noqa: E402


class SetupWizardTests(unittest.TestCase):
    def _make_flutter_project(self, root: str) -> None:
        os.makedirs(os.path.join(root, "android", "app"), exist_ok=True)
        with open(os.path.join(root, "pubspec.yaml"), "w", encoding="utf-8") as f:
            f.write('name: sample_app\ndescription: "Sample Android app"\nversion: 1.0.0+1\n')
        with open(os.path.join(root, "android", "app", "build.gradle.kts"), "w", encoding="utf-8") as f:
            f.write('defaultConfig {\n  applicationId = "com.example.sample"\n}\n')

    def _make_rn_project(self, root: str) -> None:
        os.makedirs(os.path.join(root, "android", "app"), exist_ok=True)
        with open(os.path.join(root, "package.json"), "w", encoding="utf-8") as f:
            json.dump(
                {
                    "name": "@acme/rn-demo",
                    "version": "1.2.0",
                    "description": "RN Demo App",
                    "dependencies": {"react-native": "0.76.0"},
                },
                f,
            )
        with open(os.path.join(root, "android", "app", "build.gradle"), "w", encoding="utf-8") as f:
            f.write(
                'defaultConfig {\n'
                '  applicationId "com.example.rndemo"\n'
                '  versionCode 2\n'
                '  versionName "1.2.0"\n'
                '}\n'
            )

    def test_init_env_creates_and_preserves_existing_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self._make_flutter_project(tmp)
            env_path = os.path.join(tmp, ".env")
            updates = setup_wizard.init_env(
                project_root=tmp,
                env_file=env_path,
                contact_email="dev@example.com",
            )
            self.assertEqual(updates["PLAY_PACKAGE_NAME"], "com.example.sample")
            self.assertEqual(updates["PLAY_CONTACT_EMAIL"], "dev@example.com")
            self.assertTrue(os.path.isfile(env_path))

            # Calling again must not overwrite existing non-empty values
            second = setup_wizard.init_env(
                project_root=tmp,
                env_file=env_path,
                contact_email="other@example.com",
            )
            self.assertEqual(second, {})
            text = open(env_path, encoding="utf-8").read()
            self.assertIn('PLAY_CONTACT_EMAIL="dev@example.com"', text)

    def test_init_metadata_idempotent_for_flutter_and_rn(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rn_root = os.path.join(tmp, "rn")
            self._make_rn_project(rn_root)
            meta_dir = os.path.join(rn_root, "store_metadata", "google_play")
            res = setup_wizard.init_metadata(project_root=rn_root, metadata_dir=meta_dir)
            self.assertIn(os.path.join(meta_dir, "en-US", "title.txt"), res["created"])
            self.assertIn(os.path.join(meta_dir, "en-US", "short_description.txt"), res["created"])
            self.assertIn(os.path.join(meta_dir, "en-US", "full_description.txt"), res["created"])
            self.assertIn(os.path.join(meta_dir, "products.json.example"), res["created"])
            self.assertEqual(
                open(os.path.join(meta_dir, "en-US", "title.txt"), encoding="utf-8").read().strip(),
                "rn-demo",
            )
            for shot_dir in setup_wizard.SCREENSHOT_DIRS:
                self.assertTrue(os.path.isdir(os.path.join(meta_dir, "images", shot_dir)))
            # Idempotent on rerun
            res2 = setup_wizard.init_metadata(project_root=rn_root, metadata_dir=meta_dir)
            self.assertEqual(res2["created"], [])

    def test_init_keystore_generates_cert_props_and_gitignore(self) -> None:
        if not shutil.which("keytool"):
            self.skipTest("keytool not available on PATH")
        with tempfile.TemporaryDirectory() as tmp:
            self._make_rn_project(tmp)
            result = setup_wizard.init_keystore(project_root=tmp, alias="upload")
            self.assertTrue(os.path.isfile(result["keystorePath"]))
            self.assertTrue(os.path.isfile(result["pemPath"]))
            self.assertTrue(os.path.isfile(result["propsPath"]))
            self.assertGreaterEqual(len(result["shas"]), 1)
            self.assertIn("MYAPP_UPLOAD_STORE_FILE=", result["rnGradleSnippet"])
            gi_text = open(os.path.join(tmp, ".gitignore"), encoding="utf-8").read()
            self.assertIn("*.jks", gi_text)
            self.assertIn("android/keystore.properties", gi_text)

            with self.assertRaises(FileExistsError):
                setup_wizard.init_keystore(project_root=tmp, alias="upload")

    def test_doctor_flags_missing_oauth_secret_and_passes_when_ready(self) -> None:
        if not shutil.which("keytool"):
            self.skipTest("keytool not available on PATH")
        with tempfile.TemporaryDirectory() as tmp:
            self._make_flutter_project(tmp)
            env_path = os.path.join(tmp, ".env")
            setup_wizard.init_env(
                project_root=tmp,
                env_file=env_path,
                contact_email="dev@example.com",
            )
            bad_oauth = os.path.join(tmp, "bad_client.json")
            with open(bad_oauth, "w", encoding="utf-8") as f:
                json.dump(
                    {"installed": {"client_id": "111.apps.googleusercontent.com", "project_id": "p1"}},
                    f,
                )
            with open(env_path, "a", encoding="utf-8") as f:
                f.write(f'GOOGLE_OAUTH_CLIENT_JSON="{bad_oauth}"\n')

            report_bad = setup_wizard.run_doctor(project_root=tmp, env_file=env_path)
            self.assertFalse(report_bad["ready"])
            auth_chk = next(c for c in report_bad["checks"] if c["name"] == "Google Play / Cloud Auth")
            self.assertEqual(auth_chk["status"], "FAIL")
            self.assertIn("client_secret", auth_chk["detail"])

            # Now configure keystore + valid OAuth client + refresh token
            setup_wizard.init_keystore(project_root=tmp)
            good_oauth = os.path.join(tmp, "good_client.json")
            with open(good_oauth, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "installed": {
                            "client_id": "111.apps.googleusercontent.com",
                            "client_secret": "GOCSPX-valid",
                            "project_id": "p1",
                        }
                    },
                    f,
                )
            with open(env_path, "w", encoding="utf-8") as f:
                f.write(
                    'PLAY_PACKAGE_NAME="com.example.sample"\n'
                    'PLAY_CONTACT_EMAIL="dev@example.com"\n'
                    f'GOOGLE_OAUTH_CLIENT_JSON="{good_oauth}"\n'
                    'GOOGLE_OAUTH_REFRESH_TOKEN="1//refresh-ok"\n'
                )
            report_ok = setup_wizard.run_doctor(
                project_root=tmp, env_file=env_path, probe_apis=False
            )
            self.assertTrue(report_ok["ready"], msg=json.dumps(report_ok["checks"], indent=2))
            self.assertEqual(report_ok["failCount"], 0)

    def test_doctor_warns_pre_oauth_and_probes_live_apis(self) -> None:
        if not shutil.which("keytool"):
            self.skipTest("keytool not available on PATH")
        import urllib.error
        import io as _io

        class _OkResp:
            def __init__(self, payload: dict) -> None:
                self._raw = json.dumps(payload).encode("utf-8")

            def read(self) -> bytes:
                return self._raw

            def __enter__(self) -> _OkResp:
                return self

            def __exit__(self, *_a: object) -> None:
                return None

        with tempfile.TemporaryDirectory() as tmp:
            self._make_flutter_project(tmp)
            setup_wizard.init_keystore(project_root=tmp)
            env_path = os.path.join(tmp, ".env")
            good_oauth = os.path.join(tmp, "good_client.json")
            with open(good_oauth, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "installed": {
                            "client_id": "111.apps.googleusercontent.com",
                            "client_secret": "GOCSPX-valid",
                            "project_id": "sudoku-39a24",
                        }
                    },
                    f,
                )
            # Pre-OAuth check warns about Test users + API enablement before user hits Error 403
            with open(env_path, "w", encoding="utf-8") as f:
                f.write(
                    'PLAY_PACKAGE_NAME="com.example.sample"\n'
                    'PLAY_CONTACT_EMAIL="owner@example.com"\n'
                    f'GOOGLE_OAUTH_CLIENT_JSON="{good_oauth}"\n'
                )
            pre = setup_wizard.run_doctor(project_root=tmp, env_file=env_path)
            api_pre = next(c for c in pre["checks"] if c["name"] == "Google APIs & OAuth Permissions")
            self.assertEqual(api_pre["status"], "WARN")
            self.assertIn("access_denied", api_pre["detail"])
            self.assertIn("auth/audience?project=sudoku-39a24", api_pre["fix"])
            self.assertIn("auth/scopes?project=sudoku-39a24", api_pre["fix"])

            # Post-OAuth live probe detects disabled API
            with open(env_path, "a", encoding="utf-8") as f:
                f.write(
                    'GOOGLE_OAUTH_REFRESH_TOKEN="1//refresh-ok"\n'
                    'ADMOB_ANDROID_APP_ID="ca-app-pub-8206163326690873~7929142390"\n'
                )

            def fake_urlopen_disabled(req, timeout=20):  # type: ignore[no-untyped-def]
                url = req.full_url
                if "oauth2.googleapis.com/tokeninfo" in url:
                    return _OkResp({"scope": " ".join(setup_wizard.google_oauth_setup.resolve_scopes("all"))})
                if "oauth2.googleapis.com/token" in url:
                    return _OkResp({"access_token": "ya29.tok"})
                if "admob.googleapis.com/v1beta/accounts/pub-8206163326690873/adUnits" in url:
                    err = json.dumps({"error": {"code": 403, "message": "AdMob API has not been used in project sudoku-39a24", "details": [{"reason": "SERVICE_DISABLED"}]}}).encode("utf-8")
                    raise urllib.error.HTTPError(url, 403, "Forbidden", {}, _io.BytesIO(err))
                return _OkResp({})

            post_fail = setup_wizard.run_doctor(
                project_root=tmp,
                env_file=env_path,
                probe_apis=True,
                urlopen_fn=fake_urlopen_disabled,
            )
            self.assertFalse(post_fail["ready"])
            api_fail = next(c for c in post_fail["checks"] if c["name"] == "Google APIs & OAuth Permissions")
            self.assertEqual(api_fail["status"], "FAIL")
            self.assertIn("admob.googleapis.com=API_DISABLED", api_fail["detail"])
            self.assertIn("apis/library/admob.googleapis.com?project=sudoku-39a24", api_fail["fix"])

            # Post-OAuth live probe passes when all APIs respond OK
            def fake_urlopen_ok(req, timeout=20):  # type: ignore[no-untyped-def]
                url = req.full_url
                if "oauth2.googleapis.com/tokeninfo" in url:
                    return _OkResp({"scope": " ".join(setup_wizard.google_oauth_setup.resolve_scopes("all"))})
                if "oauth2.googleapis.com/token" in url:
                    return _OkResp({"access_token": "ya29.tok"})
                return _OkResp({})

            post_ok = setup_wizard.run_doctor(
                project_root=tmp,
                env_file=env_path,
                probe_apis=True,
                urlopen_fn=fake_urlopen_ok,
            )
            self.assertTrue(post_ok["ready"])
            api_ok = next(c for c in post_ok["checks"] if c["name"] == "Google APIs & OAuth Permissions")
            self.assertEqual(api_ok["status"], "PASS")

    def test_enable_apis_plan_contains_project_scoped_command_and_links(self) -> None:
        plan = setup_wizard.build_enable_apis_plan("my-gcp-proj")
        self.assertIn("--project=my-gcp-proj", plan["gcloudCommand"])
        self.assertIn("androidpublisher.googleapis.com", plan["gcloudCommand"])
        self.assertIn("project=my-gcp-proj", plan["links"]["oauth_clients"])
        self.assertIn("project=my-gcp-proj", plan["links"]["oauth_scopes"])
        self.assertEqual(
            plan["apiLinks"]["admob.googleapis.com"],
            "https://console.cloud.google.com/apis/library/admob.googleapis.com?project=my-gcp-proj",
        )


if __name__ == "__main__":
    unittest.main()
