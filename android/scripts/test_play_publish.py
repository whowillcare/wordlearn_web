#!/usr/bin/env python3
"""Unit tests for deploy/android/scripts/play_publish.py."""

from __future__ import annotations

import json
import io
import os
import sys
import tempfile
import unittest
import urllib.error

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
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


def _generate_test_sa(tmpdir: str) -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    sa_path = os.path.join(tmpdir, "sa.json")
    with open(sa_path, "w", encoding="utf-8") as handle:
        json.dump(
            {
                "client_email": "play-ci@example.iam.gserviceaccount.com",
                "private_key": pem,
                "private_key_id": "key-123",
                "token_uri": "https://oauth2.googleapis.com/token",
            },
            handle,
        )
    return sa_path


class PlayPublishTests(unittest.TestCase):
    def _make_aab(self, tmpdir: str) -> str:
        aab_path = os.path.join(tmpdir, "app-release.aab")
        with open(aab_path, "wb") as handle:
            handle.write(b"PK\x03\x04fake-aab-bundle")
        return aab_path

    def test_jwt_and_full_commit_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            sa_path = _generate_test_sa(tmpdir)
            aab_path = self._make_aab(tmpdir)
            calls: list[tuple[str, str, dict | None]] = []

            def fake_urlopen(req, timeout=120):  # type: ignore[no-untyped-def]
                url = req.full_url
                method = req.get_method()
                parsed_body = None
                if req.headers.get("Content-type") == "application/json" and req.data:
                    parsed_body = json.loads(req.data.decode("utf-8"))
                calls.append((method, url, parsed_body))

                if url == "https://oauth2.googleapis.com/token":
                    return _FakeResponse({"access_token": "oauth-token-1"})
                if url.endswith("/edits"):
                    return _FakeResponse({"id": "edit-42"})
                if "/bundles?" in url:
                    return _FakeResponse({"versionCode": 12})
                return _FakeResponse({})

            res = play_publish.publish_to_play_console(
                package_name="com.wit4you.wordlearn",
                aab_path=aab_path,
                service_account_path=sa_path,
                track="internal",
                status="draft",
                release_name="1.0.12 (12)",
                release_notes="Fixed VIP checks.",
                urlopen_fn=fake_urlopen,
            )

            self.assertTrue(res["committed"])
            self.assertEqual(res["versionCode"], 12)
            self.assertEqual(len(calls), 5)
            self.assertIn("/edits/edit-42:commit", calls[-1][1])
            track_payload = calls[3][2]
            assert track_payload is not None
            self.assertEqual(track_payload["releases"][0]["versionCodes"], ["12"])
            self.assertEqual(track_payload["releases"][0]["status"], "draft")

    def test_validate_only_and_sync_metadata_and_fraction(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            sa_path = _generate_test_sa(tmpdir)
            aab_path = self._make_aab(tmpdir)
            meta_en = os.path.join(tmpdir, "google_play", "en-US")
            os.makedirs(meta_en, exist_ok=True)
            with open(os.path.join(meta_en, "title.txt"), "w", encoding="utf-8") as h:
                h.write("WordLearn Title\n")
            with open(os.path.join(meta_en, "short_description.txt"), "w", encoding="utf-8") as h:
                h.write("Short desc\n")
            with open(os.path.join(meta_en, "full_description.txt"), "w", encoding="utf-8") as h:
                h.write("Full desc\n")

            urls: list[str] = []

            def fake_urlopen(req, timeout=120):  # type: ignore[no-untyped-def]
                urls.append(req.full_url)
                if req.full_url == "https://oauth2.googleapis.com/token":
                    return _FakeResponse({"access_token": "tok"})
                if req.full_url.endswith("/edits"):
                    return _FakeResponse({"id": "edit-99"})
                if "/bundles?" in req.full_url:
                    return _FakeResponse({"versionCode": 99})
                return _FakeResponse({})

            res = play_publish.publish_to_play_console(
                package_name="com.wit4you.wordlearn",
                aab_path=aab_path,
                service_account_path=sa_path,
                track="production",
                status="inProgress",
                user_fraction=0.25,
                metadata_dir=os.path.join(tmpdir, "google_play"),
                sync_metadata=True,
                validate_only=True,
                urlopen_fn=fake_urlopen,
            )

            self.assertFalse(res["committed"])
            self.assertEqual(res["listingLocales"], ["en-US"])
            self.assertTrue(any("/listings/en-US" in u for u in urls))
            self.assertTrue(any(u.endswith(":validate") for u in urls))
            self.assertFalse(any(u.endswith(":commit") for u in urls))

    def test_in_progress_requires_valid_user_fraction(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            sa_path = _generate_test_sa(tmpdir)
            aab_path = self._make_aab(tmpdir)
            with self.assertRaises(ValueError):
                play_publish.publish_to_play_console(
                    package_name="com.wit4you.wordlearn",
                    aab_path=aab_path,
                    service_account_path=sa_path,
                    track="production",
                    status="inProgress",
                    user_fraction=None,
                )

    def test_sync_in_app_products_creates_missing_and_updates_when_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            sa_path = _generate_test_sa(tmpdir)
            products_path = os.path.join(tmpdir, "products.json")
            with open(products_path, "w", encoding="utf-8") as handle:
                json.dump(
                    {
                        "products": [
                            {
                                "sku": "diamonds_500",
                                "purchaseType": "managedUser",
                                "status": "active",
                                "defaultPrice": {"priceMicros": "990000", "currency": "USD"},
                            },
                            {
                                "sku": "vip_lifetime",
                                "purchaseType": "managedUser",
                                "status": "active",
                                "defaultPrice": {"priceMicros": "9990000", "currency": "USD"},
                            },
                        ]
                    },
                    handle,
                )

            calls: list[tuple[str, str]] = []

            def fake_urlopen(req, timeout=120):  # type: ignore[no-untyped-def]
                method = req.get_method()
                calls.append((method, req.full_url))
                if req.full_url == "https://oauth2.googleapis.com/token":
                    return _FakeResponse({"access_token": "tok-iap"})
                if method == "GET" and "/inappproducts" in req.full_url:
                    return _FakeResponse({"inappproduct": [{"sku": "diamonds_500"}]})
                return _FakeResponse({"sku": "vip_lifetime"})

            res = play_publish.sync_in_app_products(
                package_name="com.wit4you.wordlearn",
                products_path=products_path,
                service_account_path=sa_path,
                update_existing=False,
                urlopen_fn=fake_urlopen,
            )
            self.assertEqual(res["created"], ["vip_lifetime"])
            self.assertEqual(res["skipped"], ["diamonds_500"])
            self.assertEqual(res["updated"], [])
            self.assertTrue(any(m == "POST" and "/inappproducts?" in u for m, u in calls))

            calls.clear()
            res2 = play_publish.sync_in_app_products(
                package_name="com.wit4you.wordlearn",
                products_path=products_path,
                service_account_path=sa_path,
                update_existing=True,
                urlopen_fn=fake_urlopen,
            )
            self.assertEqual(res2["updated"], ["diamonds_500"])
            self.assertEqual(res2["created"], ["vip_lifetime"])
            self.assertTrue(any(m == "PATCH" and "/inappproducts/diamonds_500" in u for m, u in calls))

    def test_validate_store_listings_limits_and_real_metadata(self) -> None:
        with self.assertRaises(ValueError) as ctx_title:
            play_publish.validate_store_listings(
                {"es-ES": {"title": "A" * 31, "shortDescription": "ok"}}
            )
        self.assertIn("es-ES.title", str(ctx_title.exception))

        with self.assertRaises(ValueError) as ctx_short:
            play_publish.validate_store_listings(
                {"es-ES": {"title": "ok", "shortDescription": "B" * 81}}
            )
        self.assertIn("es-ES.shortDescription", str(ctx_short.exception))

        repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
        meta_dir = os.path.join(repo_root, "store_metadata", "google_play")
        listings = play_publish.collect_store_listings(meta_dir)
        play_publish.validate_store_listings(listings)
        self.assertIn("en-US", listings)
        self.assertIn("es-ES", listings)
        images = play_publish.collect_store_images(meta_dir, sorted(listings.keys()))
        self.assertIn("icon", images["en-US"])
        self.assertIn("featureGraphic", images["en-US"])
        for shot_type in ("phoneScreenshots", "sevenInchScreenshots", "tenInchScreenshots"):
            self.assertIn(shot_type, images["en-US"])
            self.assertGreaterEqual(len(images["en-US"][shot_type]), 2)

    def test_sync_metadata_details_and_images_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            sa_path = _generate_test_sa(tmpdir)
            aab_path = self._make_aab(tmpdir)
            meta_root = os.path.join(tmpdir, "google_play")
            meta_en = os.path.join(meta_root, "en-US")
            shared_img = os.path.join(meta_root, "images")
            os.makedirs(meta_en, exist_ok=True)
            os.makedirs(shared_img, exist_ok=True)
            with open(os.path.join(meta_en, "title.txt"), "w", encoding="utf-8") as h:
                h.write("WordLearn\n")
            with open(os.path.join(meta_en, "short_description.txt"), "w", encoding="utf-8") as h:
                h.write("Learn words daily\n")
            with open(os.path.join(meta_en, "full_description.txt"), "w", encoding="utf-8") as h:
                h.write("Full description\n")
            with open(os.path.join(shared_img, "icon.png"), "wb") as h:
                h.write(b"\x89PNGicon")
            with open(os.path.join(shared_img, "featureGraphic.png"), "wb") as h:
                h.write(b"\x89PNGfeature")
            for shot_type in ("phoneScreenshots", "sevenInchScreenshots", "tenInchScreenshots"):
                shot_dir = os.path.join(shared_img, shot_type)
                os.makedirs(shot_dir, exist_ok=True)
                for idx in (1, 2):
                    with open(os.path.join(shot_dir, f"0{idx}.png"), "wb") as h:
                        h.write(b"\x89PNGshot")

            calls: list[tuple[str, str, dict | None]] = []

            def fake_urlopen(req, timeout=120):  # type: ignore[no-untyped-def]
                method = req.get_method()
                parsed_body = None
                if req.headers.get("Content-type") == "application/json" and req.data:
                    parsed_body = json.loads(req.data.decode("utf-8"))
                calls.append((method, req.full_url, parsed_body))
                if req.full_url == "https://oauth2.googleapis.com/token":
                    return _FakeResponse({"access_token": "tok"})
                if req.full_url.endswith("/edits"):
                    return _FakeResponse({"id": "edit-img"})
                if "/bundles?" in req.full_url:
                    return _FakeResponse({"versionCode": 5})
                if method == "DELETE" and req.full_url.endswith("/featureGraphic"):
                    raise urllib.error.HTTPError(
                        req.full_url, 404, "Not Found", {}, io.BytesIO(b"{}")
                    )
                return _FakeResponse({})

            res = play_publish.publish_to_play_console(
                package_name="com.wit4you.wordlearn",
                aab_path=aab_path,
                service_account_path=sa_path,
                track="internal",
                status="draft",
                metadata_dir=meta_root,
                sync_metadata=True,
                sync_images=True,
                contact_email="help@example.com",
                contact_website="https://example.com",
                urlopen_fn=fake_urlopen,
            )
            self.assertTrue(res["committed"])
            self.assertTrue(any(m == "PATCH" and u.endswith("/edits/edit-img/details") for m, u, _ in calls))
            self.assertTrue(any(m == "DELETE" and u.endswith("/listings/en-US/icon") for m, u, _ in calls))
            self.assertTrue(any(m == "POST" and "/listings/en-US/icon?uploadType=media" in u for m, u, _ in calls))
            self.assertTrue(any(m == "POST" and "/listings/en-US/featureGraphic?uploadType=media" in u for m, u, _ in calls))
            for shot_type in ("phoneScreenshots", "sevenInchScreenshots", "tenInchScreenshots"):
                self.assertTrue(
                    any(m == "DELETE" and u.endswith(f"/listings/en-US/{shot_type}") for m, u, _ in calls)
                )
                shot_posts = [
                    u for m, u, _ in calls if m == "POST" and f"/listings/en-US/{shot_type}?uploadType=media" in u
                ]
                self.assertEqual(len(shot_posts), 2)

            calls.clear()
            play_publish.publish_to_play_console(
                package_name="com.wit4you.wordlearn",
                aab_path=aab_path,
                service_account_path=sa_path,
                track="internal",
                status="draft",
                metadata_dir=meta_root,
                sync_metadata=True,
                sync_images=False,
                contact_email="",
                contact_website="https://example.com",
                urlopen_fn=fake_urlopen,
            )
            details_calls = [
                (m, body) for m, u, body in calls if u.endswith("/edits/edit-img/details")
            ]
            self.assertEqual(len(details_calls), 1)
            self.assertEqual(details_calls[0][0], "PATCH")
            assert details_calls[0][1] is not None
            self.assertNotIn("contactEmail", details_calls[0][1])
            self.assertEqual(details_calls[0][1].get("contactWebsite"), "https://example.com")

    def test_404_package_not_found_prints_bootstrap_guidance(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            sa_path = _generate_test_sa(tmpdir)
            aab_path = self._make_aab(tmpdir)

            def fake_urlopen(req, timeout=120):  # type: ignore[no-untyped-def]
                if req.full_url == "https://oauth2.googleapis.com/token":
                    return _FakeResponse({"access_token": "tok"})
                raise urllib.error.HTTPError(
                    req.full_url,
                    404,
                    "Not Found",
                    {},
                    io.BytesIO(b'{"error":{"code":404,"message":"Package not found: com.wit4you.wordlearn."}}'),
                )

            with self.assertRaises(RuntimeError) as ctx:
                play_publish.publish_to_play_console(
                    package_name="com.wit4you.wordlearn",
                    aab_path=aab_path,
                    service_account_path=sa_path,
                    urlopen_fn=fake_urlopen,
                )
            msg = str(ctx.exception)
            self.assertIn("cannot create brand-new public apps", msg)
            self.assertIn("https://play.google.com/console/", msg)
            self.assertIn(aab_path, msg)

    def test_http_request_retries_transient_503_and_does_not_retry_403(self) -> None:
        sleeps: list[float] = []
        attempts = 0

        def fake_urlopen_503(req, timeout=120):  # type: ignore[no-untyped-def]
            nonlocal attempts
            attempts += 1
            if attempts <= 2:
                raise urllib.error.HTTPError(
                    req.full_url,
                    503,
                    "Service Unavailable",
                    {},
                    io.BytesIO(b'{"error":{"code":503,"status":"UNAVAILABLE"}}'),
                )
            return _FakeResponse({"ok": True})

        res = play_publish._http_request(
            "https://androidpublisher.googleapis.com/test",
            method="PUT",
            sleep_fn=sleeps.append,
            urlopen_fn=fake_urlopen_503,
        )
        self.assertEqual(res, {"ok": True})
        self.assertEqual(attempts, 3)
        self.assertEqual(sleeps, [2.0, 4.0])

        sleeps.clear()
        attempts = 0

        def fake_urlopen_403(req, timeout=120):  # type: ignore[no-untyped-def]
            nonlocal attempts
            attempts += 1
            raise urllib.error.HTTPError(
                req.full_url,
                403,
                "Forbidden",
                {},
                io.BytesIO(b'{"error":{"code":403,"status":"PERMISSION_DENIED"}}'),
            )

        with self.assertRaises(RuntimeError) as ctx:
            play_publish._http_request(
                "https://androidpublisher.googleapis.com/test",
                method="POST",
                sleep_fn=sleeps.append,
                urlopen_fn=fake_urlopen_403,
            )
        self.assertIn("HTTP 403", str(ctx.exception))
        self.assertEqual(attempts, 1)
        self.assertEqual(sleeps, [])


if __name__ == "__main__":
    unittest.main()
