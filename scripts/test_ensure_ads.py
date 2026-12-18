#!/usr/bin/env python3
"""Unit tests for deploy/web/scripts/ensure_ads.py."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ensure_ads  # noqa: E402


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_args: object) -> None:
        return None


class EnsureAdsTests(unittest.TestCase):
    def _make_dist(self, tmpdir: str) -> str:
        dist_dir = os.path.join(tmpdir, "dist")
        os.makedirs(dist_dir, exist_ok=True)
        with open(os.path.join(dist_dir, "index.html"), "w", encoding="utf-8") as handle:
            handle.write("<!doctype html><html><head><title>App</title></head><body></body></html>\n")
        return dist_dir

    def test_explicit_slots_inject_idempotently(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            dist_dir = self._make_dist(tmpdir)
            cfg = {
                "ADS_ENABLED": "true",
                "ADSENSE_CLIENT_ID": "pub-1234567890123456",
                "ADSENSE_BANNER_SLOT": "1111111111",
                "ADSENSE_DETAIL_SLOT": "2222222222",
                "ADSENSE_TEST_MODE": "true",
            }
            ads_config, updates = ensure_ads.resolve_ad_units(cfg)
            self.assertEqual(updates, {})
            self.assertEqual(ads_config["clientId"], "ca-pub-1234567890123456")

            ensure_ads.inject_ads_into_dist(dist_dir, ads_config)
            ensure_ads.inject_ads_into_dist(dist_dir, ads_config)

            with open(os.path.join(dist_dir, "ads.txt"), "r", encoding="utf-8") as handle:
                self.assertEqual(
                    handle.read().strip(),
                    "google.com, pub-1234567890123456, DIRECT, f08c47fec0942fa0",
                )

            with open(os.path.join(dist_dir, "ads-config.json"), "r", encoding="utf-8") as handle:
                cfg_json = json.load(handle)
                self.assertEqual(
                    cfg_json,
                    {
                        "enabled": True,
                        "clientId": "ca-pub-1234567890123456",
                        "testMode": True,
                        "slots": {"banner": "1111111111", "detail": "2222222222"},
                    },
                )

            with open(os.path.join(dist_dir, "index.html"), "r", encoding="utf-8") as handle:
                html = handle.read()
                self.assertEqual(html.count(ensure_ads.ADS_MARKER_START), 1)
                self.assertEqual(html.count("adsbygoogle.js?client=ca-pub-1234567890123456"), 1)
                self.assertIn("window.__WORDLEARN_ADS__ =", html)

    def test_api_list_discovers_existing_units_without_create(self) -> None:
        calls: list[tuple[str, str]] = []

        def fake_urlopen(req, timeout=20):  # type: ignore[no-untyped-def]
            calls.append((req.get_method(), req.full_url))
            return _FakeResponse(
                {
                    "adUnits": [
                        {
                            "name": "accounts/pub-999/adclients/ca-pub-999/adunits/3333",
                            "reportingDimensionId": "3333",
                            "displayName": "WordLearn Web Banner",
                            "state": "ACTIVE",
                        },
                        {
                            "name": "accounts/pub-999/adclients/ca-pub-999/adunits/4444",
                            "reportingDimensionId": "4444",
                            "displayName": "WordLearn Web Detail",
                            "state": "ACTIVE",
                        },
                    ]
                }
            )

        cfg = {
            "ADSENSE_CLIENT_ID": "ca-pub-999",
            "ADSENSE_API_TOKEN": "token-abc",
        }
        ads_config, updates = ensure_ads.resolve_ad_units(cfg, urlopen_fn=fake_urlopen)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "GET")
        self.assertEqual(ads_config["slots"], {"banner": "3333", "detail": "4444"})
        self.assertEqual(
            updates,
            {"ADSENSE_BANNER_SLOT": "3333", "ADSENSE_DETAIL_SLOT": "4444"},
        )

    def test_api_auto_creates_missing_units(self) -> None:
        calls: list[tuple[str, str]] = []

        def fake_urlopen(req, timeout=20):  # type: ignore[no-untyped-def]
            method = req.get_method()
            calls.append((method, req.full_url))
            if method == "GET":
                return _FakeResponse(
                    {
                        "adUnits": [
                            {
                                "reportingDimensionId": "5555",
                                "displayName": "WordLearn Web Banner",
                                "state": "ACTIVE",
                            }
                        ]
                    }
                )
            body = json.loads(req.data.decode("utf-8"))
            self.assertEqual(body["displayName"], "WordLearn Web Detail")
            self.assertEqual(body["contentAdsSettings"]["type"], "DISPLAY")
            return _FakeResponse(
                {
                    "reportingDimensionId": "6666",
                    "displayName": "WordLearn Web Detail",
                    "state": "ACTIVE",
                }
            )

        cfg = {
            "ADSENSE_CLIENT_ID": "ca-pub-888",
            "ADSENSE_API_TOKEN": "token-xyz",
            "ADSENSE_AUTO_CREATE": "true",
        }
        ads_config, updates = ensure_ads.resolve_ad_units(cfg, urlopen_fn=fake_urlopen)
        self.assertEqual([c[0] for c in calls], ["GET", "POST"])
        self.assertEqual(ads_config["slots"], {"banner": "5555", "detail": "6666"})
        self.assertEqual(
            updates,
            {"ADSENSE_BANNER_SLOT": "5555", "ADSENSE_DETAIL_SLOT": "6666"},
        )

    def test_api_403_falls_back_gracefully_and_fails_in_strict_mode(self) -> None:
        def fake_urlopen(req, timeout=20):  # type: ignore[no-untyped-def]
            if req.get_method() == "GET":
                return _FakeResponse({"adUnits": []})
            raise urllib.error.HTTPError(
                req.full_url, 403, "Forbidden", {}, io.BytesIO(b'{"error":"restricted"}')
            )

        cfg = {
            "ADSENSE_CLIENT_ID": "ca-pub-777",
            "ADSENSE_API_TOKEN": "token-777",
            "ADSENSE_AUTO_CREATE": "true",
        }
        ads_config, updates = ensure_ads.resolve_ad_units(
            cfg, strict=False, urlopen_fn=fake_urlopen
        )
        self.assertTrue(ads_config["enabled"])
        self.assertEqual(ads_config["slots"], {})
        self.assertEqual(updates, {})

        with self.assertRaises(RuntimeError):
            ensure_ads.resolve_ad_units(cfg, strict=True, urlopen_fn=fake_urlopen)

    def test_disabled_or_missing_client_makes_no_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            dist_dir = self._make_dist(tmpdir)
            ads_config, _ = ensure_ads.resolve_ad_units({})
            self.assertFalse(ads_config["enabled"])
            ensure_ads.inject_ads_into_dist(dist_dir, ads_config)
            self.assertFalse(os.path.exists(os.path.join(dist_dir, "ads.txt")))
            self.assertFalse(os.path.exists(os.path.join(dist_dir, "ads-config.json")))

    def test_amp_auto_ads_injects_head_and_body_idempotently(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            dist_dir = self._make_dist(tmpdir)
            cfg = {
                "ADSENSE_CLIENT_ID": "ca-pub-1234567890123456",
                "ADSENSE_AMP_AUTO_ADS": "true",
            }
            ads_config, _ = ensure_ads.resolve_ad_units(cfg)
            self.assertTrue(ads_config["ampAutoAds"])

            ensure_ads.inject_ads_into_dist(dist_dir, ads_config)
            ensure_ads.inject_ads_into_dist(dist_dir, ads_config)

            index_path = os.path.join(dist_dir, "index.html")
            with open(index_path, "r", encoding="utf-8") as handle:
                html = handle.read()
                self.assertEqual(html.count("amp-auto-ads-0.1.js"), 1)
                self.assertEqual(html.count("<amp-auto-ads"), 1)
                self.assertIn('data-ad-client="ca-pub-1234567890123456"', html)
                self.assertLess(html.index("<body>"), html.index("<amp-auto-ads"))
                self.assertLess(html.index("amp-auto-ads-0.1.js"), html.index("</head>"))

            # Toggling ADSENSE_AMP_AUTO_ADS off removes both AMP script and body tag.
            cfg["ADSENSE_AMP_AUTO_ADS"] = "false"
            ads_config_off, _ = ensure_ads.resolve_ad_units(cfg)
            self.assertFalse(ads_config_off["ampAutoAds"])
            ensure_ads.inject_ads_into_dist(dist_dir, ads_config_off)
            with open(index_path, "r", encoding="utf-8") as handle:
                html_off = handle.read()
                self.assertNotIn("amp-auto-ads-0.1.js", html_off)
                self.assertNotIn("<amp-auto-ads", html_off)
                self.assertIn("adsbygoogle.js?client=ca-pub-1234567890123456", html_off)


if __name__ == "__main__":
    unittest.main()
