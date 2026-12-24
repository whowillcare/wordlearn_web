#!/usr/bin/env python3
"""Unit tests for deploy/android/scripts/android_project.py."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import android_project  # noqa: E402


class AndroidProjectTests(unittest.TestCase):
    def test_flutter_detect_version_bump_and_signing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "android", "app"), exist_ok=True)
            with open(os.path.join(tmp, "pubspec.yaml"), "w", encoding="utf-8") as f:
                f.write("name: sample_app\nversion: 1.2.3+4\n")
            with open(
                os.path.join(tmp, "android", "app", "build.gradle.kts"),
                "w",
                encoding="utf-8",
            ) as f:
                f.write('defaultConfig {\n  applicationId = "com.example.sample"\n}\n')
            keystore = os.path.join(tmp, "android", "upload.jks")
            open(keystore, "wb").close()
            props = os.path.join(tmp, "android", "keystore.properties")
            with open(props, "w", encoding="utf-8") as f:
                f.write("storeFile=upload.jks\n")

            info = android_project.detect_project(tmp)
            self.assertEqual(info["framework"], "flutter")
            self.assertEqual(info["package_name"], "com.example.sample")
            self.assertTrue(info["aab_path"].endswith("build/app/outputs/bundle/release/app-release.aab"))

            self.assertEqual(android_project.read_version(tmp, "flutter"), ("1.2.3", 4))
            self.assertEqual(android_project.bump_version(tmp, "flutter", "patch"), ("1.2.4", 5))
            self.assertEqual(android_project.read_version(tmp, "flutter"), ("1.2.4", 5))
            self.assertEqual(android_project.verify_signing(tmp, "flutter"), os.path.abspath(props))

    def test_bare_react_native_groovy_gradle_and_gradle_properties_signing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "android", "app"), exist_ok=True)
            with open(os.path.join(tmp, "package.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "name": "rn-sample",
                        "version": "1.0.0",
                        "dependencies": {"react-native": "0.76.0"},
                        "scripts": {"test": "jest"},
                    },
                    f,
                )
            gradle = os.path.join(tmp, "android", "app", "build.gradle")
            with open(gradle, "w", encoding="utf-8") as f:
                f.write(
                    'android {\n'
                    '  defaultConfig {\n'
                    '    applicationId "com.example.rnsample"\n'
                    '    versionCode 7\n'
                    '    versionName "1.0.0"\n'
                    '  }\n'
                    '}\n'
                )
            keystore = os.path.join(tmp, "android", "app", "my-upload-key.keystore")
            open(keystore, "wb").close()
            gradle_props = os.path.join(tmp, "android", "gradle.properties")
            with open(gradle_props, "w", encoding="utf-8") as f:
                f.write("MYAPP_UPLOAD_STORE_FILE=my-upload-key.keystore\n")

            info = android_project.detect_project(tmp)
            self.assertEqual(info["framework"], "react-native")
            self.assertEqual(info["package_name"], "com.example.rnsample")
            self.assertTrue(info["has_npm_test"])
            self.assertTrue(
                info["aab_path"].endswith("android/app/outputs/bundle/release/app-release.aab")
            )

            self.assertEqual(android_project.read_version(tmp, "react-native"), ("1.0.0", 7))
            self.assertEqual(android_project.bump_version(tmp, "react-native", "minor"), ("1.1.0", 8))
            self.assertEqual(android_project.read_version(tmp, "react-native"), ("1.1.0", 8))
            pkg = json.load(open(os.path.join(tmp, "package.json"), encoding="utf-8"))
            self.assertEqual(pkg["version"], "1.1.0")
            self.assertEqual(
                android_project.verify_signing(tmp, "react-native"),
                os.path.abspath(gradle_props),
            )

    def test_expo_kotlin_dsl_and_app_json_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "package.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "name": "expo-sample",
                        "version": "2.0.0",
                        "dependencies": {"expo": "~52.0.0", "react-native": "0.76.0"},
                        "scripts": {"test": "echo \"Error: no test specified\" && exit 1"},
                    },
                    f,
                )
            with open(os.path.join(tmp, "app.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "expo": {
                            "name": "Expo Sample",
                            "version": "2.0.0",
                            "android": {"package": "com.example.exposample", "versionCode": 12},
                        }
                    },
                    f,
                )

            # Managed Expo project before prebuild
            info = android_project.detect_project(tmp)
            self.assertEqual(info["framework"], "expo")
            self.assertEqual(info["package_name"], "com.example.exposample")
            self.assertFalse(info["has_android_dir"])
            self.assertFalse(info["has_npm_test"])
            self.assertEqual(android_project.read_version(tmp, "expo"), ("2.0.0", 12))
            self.assertEqual(android_project.bump_version(tmp, "expo", "build"), ("2.0.0", 13))
            app = json.load(open(os.path.join(tmp, "app.json"), encoding="utf-8"))
            self.assertEqual(app["expo"]["android"]["versionCode"], 13)

            # After prebuild with Kotlin DSL build.gradle.kts
            os.makedirs(os.path.join(tmp, "android", "app"), exist_ok=True)
            gradle_kts = os.path.join(tmp, "android", "app", "build.gradle.kts")
            with open(gradle_kts, "w", encoding="utf-8") as f:
                f.write(
                    'defaultConfig {\n'
                    '  applicationId = "com.example.exposample"\n'
                    '  versionCode = 13\n'
                    '  versionName = "2.0.0"\n'
                    '}\n'
                )
            self.assertEqual(android_project.bump_version(tmp, "expo", "major"), ("3.0.0", 14))
            self.assertEqual(android_project.read_version(tmp, "expo"), ("3.0.0", 14))
            kts_text = open(gradle_kts, encoding="utf-8").read()
            self.assertIn('versionName = "3.0.0"', kts_text)
            self.assertIn("versionCode = 14", kts_text)


if __name__ == "__main__":
    unittest.main()
