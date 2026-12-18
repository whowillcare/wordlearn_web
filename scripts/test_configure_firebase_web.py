import contextlib
import io
import json
import os
import tempfile
import unittest
import urllib.error
from unittest import mock

import configure_firebase_web as cfg

SAMPLE_SW = """importScripts('https://www.gstatic.com/firebasejs/10.14.1/firebase-app-compat.js');
importScripts('https://www.gstatic.com/firebasejs/10.14.1/firebase-messaging-compat.js');

firebase.initializeApp({
  apiKey: 'OLD_API_KEY_12345',
  appId: '1:100:web:oldappid',
  messagingSenderId: '100',
  projectId: 'old-project',
  authDomain: 'old-project.firebaseapp.com',
  storageBucket: 'old-project.firebasestorage.app',
  measurementId: 'G-OLD11111',
});

const messaging = firebase.messaging();
"""


class _FakeHttpResponse:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class ConfigureFirebaseWebTests(unittest.TestCase):
    def test_noop_when_no_firebase_web_vars_set(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            sw_path = os.path.join(tmpdir, "firebase-messaging-sw.js")
            env_path = os.path.join(tmpdir, ".env")
            with open(sw_path, "w", encoding="utf-8") as f:
                f.write(SAMPLE_SW)
            with open(env_path, "w", encoding="utf-8") as f:
                f.write('WEB_URL="https://example.com"\n')

            with mock.patch.dict(os.environ, {}, clear=True):
                rc = cfg.main(["--dist-dir", tmpdir, "--env-file", env_path])
            self.assertEqual(rc, 0)
            with open(sw_path, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), SAMPLE_SW)
            self.assertFalse(os.path.exists(os.path.join(tmpdir, cfg.PROXY_FILENAME)))

    def test_full_override_rewrites_service_worker_with_all_seven_fields(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            sw_path = os.path.join(tmpdir, "firebase-messaging-sw.js")
            env_path = os.path.join(tmpdir, ".env")
            with open(sw_path, "w", encoding="utf-8") as f:
                f.write(SAMPLE_SW)
            with open(env_path, "w", encoding="utf-8") as f:
                f.write(
                    "\n".join(
                        [
                            'FIREBASE_WEB_API_KEY="AIzaNewKeyValue999"',
                            'FIREBASE_WEB_AUTH_DOMAIN="word-le-earn.firebaseapp.com"',
                            'FIREBASE_WEB_PROJECT_ID="word-le-earn"',
                            'FIREBASE_WEB_STORAGE_BUCKET="word-le-earn.firebasestorage.app"',
                            'FIREBASE_WEB_MESSAGING_SENDER_ID="818245526732"',
                            'FIREBASE_WEB_APP_ID="1:818245526732:web:newappid"',
                            'FIREBASE_WEB_MEASUREMENT_ID="G-NEWMEAS123"',
                        ]
                    )
                    + "\n"
                )

            with mock.patch.dict(os.environ, {}, clear=True):
                rc = cfg.main(["--dist-dir", tmpdir, "--env-file", env_path])
            self.assertEqual(rc, 0)

            with open(sw_path, "r", encoding="utf-8") as f:
                updated = f.read()

            self.assertIn('"apiKey": "AIzaNewKeyValue999"', updated)
            self.assertIn('"authDomain": "word-le-earn.firebaseapp.com"', updated)
            self.assertIn('"projectId": "word-le-earn"', updated)
            self.assertIn('"storageBucket": "word-le-earn.firebasestorage.app"', updated)
            self.assertIn('"messagingSenderId": "818245526732"', updated)
            self.assertIn('"appId": "1:818245526732:web:newappid"', updated)
            self.assertIn('"measurementId": "G-NEWMEAS123"', updated)
            self.assertNotIn("OLD_API_KEY_12345", updated)
            self.assertIn("const messaging = firebase.messaging();", updated)
            self.assertFalse(os.path.exists(os.path.join(tmpdir, cfg.PROXY_FILENAME)))

    def test_partial_override_preserves_existing_service_worker_fields(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            sw_path = os.path.join(tmpdir, "firebase-messaging-sw.js")
            env_path = os.path.join(tmpdir, ".env")
            with open(sw_path, "w", encoding="utf-8") as f:
                f.write(SAMPLE_SW)
            with open(env_path, "w", encoding="utf-8") as f:
                f.write('FIREBASE_WEB_MEASUREMENT_ID="G-PARTIAL99"\n')

            with mock.patch.dict(os.environ, {}, clear=True):
                rc = cfg.main(["--dist-dir", tmpdir, "--env-file", env_path])
            self.assertEqual(rc, 0)

            with open(sw_path, "r", encoding="utf-8") as f:
                updated = f.read()

            self.assertIn('"measurementId": "G-PARTIAL99"', updated)
            self.assertIn('"apiKey": "OLD_API_KEY_12345"', updated)
            self.assertIn('"appId": "1:100:web:oldappid"', updated)
            self.assertIn('"projectId": "old-project"', updated)

    def test_dry_run_does_not_modify_file_and_masks_api_key(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            sw_path = os.path.join(tmpdir, "firebase-messaging-sw.js")
            env_path = os.path.join(tmpdir, ".env")
            with open(sw_path, "w", encoding="utf-8") as f:
                f.write(SAMPLE_SW)
            with open(env_path, "w", encoding="utf-8") as f:
                f.write(
                    "\n".join(
                        [
                            'FIREBASE_WEB_API_KEY="AIzaSySecretFullApiKey"',
                            'FIREBASE_WEB_PROJECT_ID="word-le-earn"',
                            'FIREBASE_WEB_APP_ID="1:818245526732:web:newappid"',
                            'FIREBASE_WEB_MEASUREMENT_ID="G-NEWMEAS123"',
                        ]
                    )
                    + "\n"
                )

            stdout = io.StringIO()
            with mock.patch.dict(os.environ, {}, clear=True):
                with contextlib.redirect_stdout(stdout):
                    rc = cfg.main(
                        ["--dist-dir", tmpdir, "--env-file", env_path, "--dry-run"]
                    )
            self.assertEqual(rc, 0)
            output = stdout.getvalue()
            self.assertIn("apiKey=AIzaSy...", output)
            self.assertNotIn("AIzaSySecretFullApiKey", output)
            self.assertIn("measurementId=G-NEWMEAS123", output)

            with open(sw_path, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), SAMPLE_SW)

    def test_custom_auth_domain_writes_proxy_conf_and_prints_checklist(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            sw_path = os.path.join(tmpdir, "firebase-messaging-sw.js")
            env_path = os.path.join(tmpdir, ".env")
            with open(sw_path, "w", encoding="utf-8") as f:
                f.write(SAMPLE_SW)
            with open(env_path, "w", encoding="utf-8") as f:
                f.write(
                    "\n".join(
                        [
                            'FIREBASE_WEB_PROJECT_ID="word-le-earn"',
                            'FIREBASE_WEB_AUTH_DOMAIN="wordle.wit4you.com"',
                        ]
                    )
                    + "\n"
                )

            stdout = io.StringIO()
            with mock.patch.dict(os.environ, {}, clear=True):
                with contextlib.redirect_stdout(stdout):
                    rc = cfg.main(
                        [
                            "--dist-dir",
                            tmpdir,
                            "--env-file",
                            env_path,
                            "--web-origin",
                            "https://wordle.wit4you.com",
                        ]
                    )
            self.assertEqual(rc, 0)
            proxy_path = os.path.join(tmpdir, cfg.PROXY_FILENAME)
            self.assertTrue(os.path.isfile(proxy_path))
            with open(proxy_path, "r", encoding="utf-8") as f:
                proxy_conf = f.read()

            self.assertIn("location ^~ /__/auth/", proxy_conf)
            self.assertIn("location ^~ /__/firebase/", proxy_conf)
            self.assertIn("proxy_pass https://word-le-earn.firebaseapp.com;", proxy_conf)
            self.assertIn("proxy_set_header Host word-le-earn.firebaseapp.com;", proxy_conf)

            out = stdout.getvalue()
            self.assertIn("https://wordle.wit4you.com/__/auth/handler", out)
            self.assertIn("https://console.cloud.google.com/apis/credentials?project=word-le-earn", out)

    def test_standard_auth_domain_removes_stale_proxy_conf(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            sw_path = os.path.join(tmpdir, "firebase-messaging-sw.js")
            proxy_path = os.path.join(tmpdir, cfg.PROXY_FILENAME)
            env_path = os.path.join(tmpdir, ".env")
            with open(sw_path, "w", encoding="utf-8") as f:
                f.write(SAMPLE_SW)
            with open(proxy_path, "w", encoding="utf-8") as f:
                f.write("# stale\n")
            with open(env_path, "w", encoding="utf-8") as f:
                f.write(
                    "\n".join(
                        [
                            'FIREBASE_WEB_PROJECT_ID="word-le-earn"',
                            'FIREBASE_WEB_AUTH_DOMAIN="word-le-earn.firebaseapp.com"',
                        ]
                    )
                    + "\n"
                )

            with mock.patch.dict(os.environ, {}, clear=True):
                rc = cfg.main(["--dist-dir", tmpdir, "--env-file", env_path])
            self.assertEqual(rc, 0)
            self.assertFalse(os.path.exists(proxy_path))

    def test_sync_authorized_domains_patches_missing_and_skips_when_present(self):
        calls = []

        def fake_urlopen_patch(req, timeout=20):
            calls.append((req.get_method(), req.full_url, req.data))
            if req.get_method() == "GET":
                return _FakeHttpResponse(
                    {"authorizedDomains": ["localhost", "word-le-earn.firebaseapp.com"]}
                )
            body = json.loads(req.data.decode("utf-8"))
            self.assertEqual(
                body["authorizedDomains"],
                ["localhost", "word-le-earn.firebaseapp.com", "wordle.wit4you.com"],
            )
            return _FakeHttpResponse({"authorizedDomains": body["authorizedDomains"]})

        updated = cfg.sync_authorized_domains(
            "word-le-earn",
            ["https://wordle.wit4you.com"],
            {"FIREBASE_AUTH_API_TOKEN": "ya29.test"},
            urlopen_fn=fake_urlopen_patch,
        )
        self.assertTrue(updated)
        self.assertEqual([c[0] for c in calls], ["GET", "PATCH"])
        self.assertIn("updateMask=authorizedDomains", calls[1][1])

        calls.clear()

        def fake_urlopen_noop(req, timeout=20):
            calls.append((req.get_method(), req.full_url))
            return _FakeHttpResponse(
                {
                    "authorizedDomains": [
                        "localhost",
                        "word-le-earn.firebaseapp.com",
                        "wordle.wit4you.com",
                    ]
                }
            )

        already = cfg.sync_authorized_domains(
            "word-le-earn",
            ["wordle.wit4you.com"],
            {"FIREBASE_AUTH_API_TOKEN": "ya29.test"},
            urlopen_fn=fake_urlopen_noop,
        )
        self.assertTrue(already)
        self.assertEqual([c[0] for c in calls], ["GET"])

    def test_sync_authorized_domains_403_warns_unless_strict(self):
        def fake_403(req, timeout=20):
            raise urllib.error.HTTPError(
                req.full_url,
                403,
                "Forbidden",
                hdrs=None,
                fp=io.BytesIO(b'{"error":{"message":"PERMISSION_DENIED"}}'),
            )

        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            ok = cfg.sync_authorized_domains(
                "word-le-earn",
                ["wordle.wit4you.com"],
                {"FIREBASE_AUTH_API_TOKEN": "ya29.test"},
                strict=False,
                urlopen_fn=fake_403,
            )
        self.assertFalse(ok)
        self.assertIn("HTTP 403", stdout.getvalue())

        with self.assertRaises(RuntimeError):
            cfg.sync_authorized_domains(
                "word-le-earn",
                ["wordle.wit4you.com"],
                {"FIREBASE_AUTH_API_TOKEN": "ya29.test"},
                strict=True,
                urlopen_fn=fake_403,
            )


if __name__ == "__main__":
    unittest.main()
