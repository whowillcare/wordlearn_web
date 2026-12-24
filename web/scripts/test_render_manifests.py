#!/usr/bin/env python3
"""Unit tests for deploy/web/scripts/render_manifests.py."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import render_manifests  # noqa: E402


class RenderManifestsTests(unittest.TestCase):
    def _make_template_web_dir(self, root: str) -> str:
        web_dir = os.path.join(root, "web")
        os.makedirs(os.path.join(web_dir, "chart", "templates"), exist_ok=True)
        for name in ("Dockerfile", ".dockerignore", "nginx.conf"):
            with open(os.path.join(web_dir, name), "w", encoding="utf-8") as f:
                f.write(f"# {name}\n")
        with open(
            os.path.join(web_dir, "chart", "templates", "_helpers.tpl"),
            "w",
            encoding="utf-8",
        ) as f:
            f.write("{{- define \"flutter-web.name\" -}}{{- .Chart.Name -}}{{- end -}}\n")
        os.makedirs(os.path.join(web_dir, "dist"), exist_ok=True)
        with open(os.path.join(web_dir, "dist", "index.html"), "w", encoding="utf-8") as f:
            f.write("<html></html>\n")
        return web_dir

    def test_derives_defaults_from_pubspec_with_quoted_colon_description(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            flutter_dir = os.path.join(tmp, "app")
            os.makedirs(flutter_dir, exist_ok=True)
            with open(os.path.join(flutter_dir, "pubspec.yaml"), "w", encoding="utf-8") as f:
                f.write(
                    'name: my_awesome_app\n'
                    'description: "Awesome: A modern Flutter web app."\n'
                    'version: 1.2.3+45\n'
                )
            version_file = os.path.join(flutter_dir, "VERSION")
            with open(version_file, "w", encoding="utf-8") as f:
                f.write("v0.2.5\n")

            web_dir = self._make_template_web_dir(tmp)
            staging_dir = os.path.join(web_dir, ".deploy-staging")

            meta = render_manifests.resolve_app_metadata(
                flutter_dir=flutter_dir,
                env={},
                version_file=version_file,
            )
            self.assertEqual(meta["app_name"], "my-awesome-app")
            self.assertEqual(meta["app_description"], "Awesome: A modern Flutter web app.")
            self.assertEqual(meta["image_repository"], "library/my-awesome-app")
            self.assertEqual(meta["namespace"], "my-awesome-app")
            self.assertEqual(meta["helm_release"], "my-awesome-app")
            self.assertEqual(meta["chart_version"], "0.2.5")
            self.assertEqual(meta["image_tag"], "v0.2.5")

            render_manifests.render_staging_dir(
                web_dir=web_dir,
                staging_dir=staging_dir,
                meta=meta,
                copy_dist=True,
            )
            chart_yaml = open(
                os.path.join(staging_dir, "chart", "Chart.yaml"), encoding="utf-8"
            ).read()
            self.assertIn("name: my-awesome-app", chart_yaml)
            self.assertIn('description: "Awesome: A modern Flutter web app."', chart_yaml)
            self.assertIn('appVersion: "v0.2.5"', chart_yaml)

            values_yaml = open(
                os.path.join(staging_dir, "chart", "values.yaml"), encoding="utf-8"
            ).read()
            self.assertIn("repository: library/my-awesome-app", values_yaml)
            self.assertIn("tag: v0.2.5", values_yaml)

            pkg_yaml = open(os.path.join(staging_dir, "package.yaml"), encoding="utf-8").read()
            self.assertIn("name: my-awesome-app", pkg_yaml)
            self.assertIn("namespace: my-awesome-app", pkg_yaml)
            self.assertIn("release: my-awesome-app", pkg_yaml)
            self.assertTrue(os.path.isfile(os.path.join(staging_dir, "dist", "index.html")))

    def test_env_and_cli_overrides_take_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            flutter_dir = os.path.join(tmp, "app")
            os.makedirs(flutter_dir, exist_ok=True)
            with open(os.path.join(flutter_dir, "pubspec.yaml"), "w", encoding="utf-8") as f:
                f.write("name: ignored_name\ndescription: Ignored\nversion: 1.0.0+1\n")

            meta = render_manifests.resolve_app_metadata(
                flutter_dir=flutter_dir,
                env={
                    "APP_NAME": "Custom_App",
                    "APP_DESCRIPTION": "Custom Web App",
                    "IMAGE_PROJECT": "apps",
                    "IMAGE_NAME": "custom-img",
                    "HELM_RELEASE": "custom-rel",
                    "K8S_NAMESPACE": "env-ns",
                },
                cli_namespace="cli-ns",
                cli_hostname="play.example.com",
            )
            self.assertEqual(meta["app_name"], "custom-app")
            self.assertEqual(meta["app_framework"], "flutter")
            self.assertEqual(meta["app_description"], "Custom Web App")
            self.assertEqual(meta["image_repository"], "apps/custom-img")
            self.assertEqual(meta["helm_release"], "custom-rel")
            self.assertEqual(meta["namespace"], "cli-ns")
            self.assertEqual(meta["tunnel_hostname"], "play.example.com")

    def test_detects_expo_and_reads_package_and_app_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = os.path.join(tmp, "expo_app")
            os.makedirs(app_dir, exist_ok=True)
            with open(os.path.join(app_dir, "package.json"), "w", encoding="utf-8") as f:
                f.write(
                    '{"name": "@acme/expo-pkg", "version": "2.4.0", '
                    '"description": "Expo web app", "dependencies": {"expo": "~52.0.0"}}\n'
                )
            with open(os.path.join(app_dir, "app.json"), "w", encoding="utf-8") as f:
                f.write(
                    '{"expo": {"name": "My Expo", "slug": "my-expo-slug", '
                    '"version": "2.3.0", "description": "Fallback desc"}}\n'
                )

            meta = render_manifests.resolve_app_metadata(project_dir=app_dir, env={})
            self.assertEqual(meta["app_framework"], "expo")
            self.assertEqual(meta["app_name"], "my-expo-slug")
            self.assertEqual(meta["app_description"], "Expo web app")
            self.assertEqual(meta["chart_version"], "2.4.0")
            self.assertEqual(meta["image_tag"], "v2.4.0")

    def test_detects_bare_react_native_and_strips_npm_scope(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = os.path.join(tmp, "rn_app")
            os.makedirs(app_dir, exist_ok=True)
            with open(os.path.join(app_dir, "package.json"), "w", encoding="utf-8") as f:
                f.write(
                    '{"name": "@org/rn_sample_app", "version": "0.8.1", '
                    '"dependencies": {"react-native": "0.76.0"}}\n'
                )

            meta = render_manifests.resolve_app_metadata(project_dir=app_dir, env={})
            self.assertEqual(meta["app_framework"], "react-native")
            self.assertEqual(meta["app_name"], "rn-sample-app")
            self.assertEqual(meta["chart_version"], "0.8.1")

            # Explicit framework alias override ("rn" -> "react-native")
            self.assertEqual(
                render_manifests.detect_framework(app_dir, explicit="rn"),
                "react-native",
            )
            with self.assertRaises(ValueError):
                render_manifests.detect_framework(app_dir, explicit="invalid-fw")


if __name__ == "__main__":
    unittest.main()
