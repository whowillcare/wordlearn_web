#!/usr/bin/env python3
"""Inspect, version-bump, and verify signing for Flutter, React Native, and Expo Android projects.

Stdlib-only helper used by deploy/android/publish.sh.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
from typing import Any

SUPPORTED_FRAMEWORKS = {"flutter", "expo", "react-native"}
_FRAMEWORK_ALIASES = {
    "rn": "react-native",
    "react_native": "react-native",
    "reactnative": "react-native",
}
_STORE_FILE_KEYS = (
    "storeFile",
    "MYAPP_UPLOAD_STORE_FILE",
    "UPLOAD_STORE_FILE",
    "RELEASE_STORE_FILE",
)


def _read_json(path: str) -> dict[str, Any]:
    if not path or not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _write_json(path: str, data: dict[str, Any]) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False)
        handle.write("\n")


def detect_framework(project_dir: str, explicit: str = "") -> str:
    raw = explicit.strip().lower()
    if raw and raw != "auto":
        normalized = _FRAMEWORK_ALIASES.get(raw, raw)
        if normalized not in SUPPORTED_FRAMEWORKS:
            allowed = ", ".join(sorted(SUPPORTED_FRAMEWORKS | {"auto"}))
            raise ValueError(f"Unsupported APP_FRAMEWORK '{explicit}'. Allowed: {allowed}")
        return normalized

    if os.path.isfile(os.path.join(project_dir, "pubspec.yaml")):
        return "flutter"

    pkg = _read_json(os.path.join(project_dir, "package.json"))
    app = _read_json(os.path.join(project_dir, "app.json"))
    deps: dict[str, Any] = {}
    if isinstance(pkg.get("dependencies"), dict):
        deps.update(pkg["dependencies"])
    if isinstance(pkg.get("devDependencies"), dict):
        deps.update(pkg["devDependencies"])

    if "expo" in deps or isinstance(app.get("expo"), dict):
        return "expo"
    if "react-native" in deps:
        return "react-native"
    if pkg and os.path.isdir(os.path.join(project_dir, "android")):
        return "react-native"

    raise ValueError(
        f"Could not detect Android framework in {project_dir}. "
        "Expected pubspec.yaml (Flutter) or package.json with expo/react-native."
    )


def find_app_gradle(project_dir: str) -> str:
    for rel in ("android/app/build.gradle.kts", "android/app/build.gradle"):
        path = os.path.join(project_dir, rel)
        if os.path.isfile(path):
            return path
    return ""


def detect_package_name(project_dir: str) -> str:
    gradle_path = find_app_gradle(project_dir)
    if gradle_path:
        with open(gradle_path, "r", encoding="utf-8") as handle:
            text = handle.read()
        m = re.search(r"applicationId\s*(?:=|\s)\s*[\"\x27]([A-Za-z0-9_.]+)[\"\x27]", text)
        if m:
            return m.group(1)

    app = _read_json(os.path.join(project_dir, "app.json"))
    expo = app.get("expo") if isinstance(app.get("expo"), dict) else {}
    android = expo.get("android") if isinstance(expo.get("android"), dict) else {}
    pkg = str(android.get("package") or "").strip()
    if pkg:
        return pkg
    return ""


def default_aab_path(project_dir: str, framework: str) -> str:
    if framework == "flutter":
        return os.path.join(project_dir, "build", "app", "outputs", "bundle", "release", "app-release.aab")
    return os.path.join(
        project_dir, "android", "app", "outputs", "bundle", "release", "app-release.aab"
    )


def has_npm_test_script(project_dir: str) -> bool:
    pkg = _read_json(os.path.join(project_dir, "package.json"))
    scripts = pkg.get("scripts") if isinstance(pkg.get("scripts"), dict) else {}
    test_cmd = str(scripts.get("test") or "").strip()
    if not test_cmd:
        return False
    if "no test specified" in test_cmd.lower():
        return False
    return True


def detect_project(project_dir: str, explicit_framework: str = "") -> dict[str, Any]:
    root = os.path.abspath(project_dir)
    framework = detect_framework(root, explicit=explicit_framework)
    package_name = detect_package_name(root)
    aab_path = default_aab_path(root, framework)
    has_android_dir = os.path.isdir(os.path.join(root, "android"))
    has_test = has_npm_test_script(root) if framework != "flutter" else True
    return {
        "framework": framework,
        "package_name": package_name,
        "aab_path": aab_path,
        "has_android_dir": has_android_dir,
        "has_npm_test": has_test,
    }


def _bump_semver_and_code(ver_name: str, ver_code: int, bump_type: str) -> tuple[str, int]:
    parts = ver_name.strip().split(".")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        raise ValueError(f"Expected semantic version X.Y.Z, got '{ver_name}'")
    major, minor, patch = int(parts[0]), int(parts[1]), int(parts[2])
    code = int(ver_code)
    if bump_type == "major":
        return f"{major + 1}.0.0", code + 1
    if bump_type == "minor":
        return f"{major}.{minor + 1}.0", code + 1
    if bump_type == "patch":
        return f"{major}.{minor}.{patch + 1}", code + 1
    if bump_type == "build":
        return f"{major}.{minor}.{patch}", code + 1
    raise ValueError(f"Unsupported VERSION_BUMP: {bump_type}")


def read_version(project_dir: str, framework: str) -> tuple[str, int]:
    root = os.path.abspath(project_dir)
    if framework == "flutter":
        pubspec = os.path.join(root, "pubspec.yaml")
        if not os.path.isfile(pubspec):
            raise FileNotFoundError(f"pubspec.yaml not found at {pubspec}")
        raw = open(pubspec, "r", encoding="utf-8").read()
        m = re.search(r"^version:\s*([0-9]+\.[0-9]+\.[0-9]+)\+([0-9]+)\s*$", raw, re.M)
        if not m:
            raise ValueError("pubspec.yaml missing standard version: X.Y.Z+N")
        return m.group(1), int(m.group(2))

    gradle_path = find_app_gradle(root)
    if gradle_path:
        raw = open(gradle_path, "r", encoding="utf-8").read()
        m_name = re.search(r'\bversionName\s*(?:=|\s)\s*([\"\x27])([^\"\x27]+)\1', raw)
        m_code = re.search(r"\bversionCode\s*(?:=|\s)\s*([0-9]+)\b", raw)
        if m_name and m_code:
            return m_name.group(2).strip(), int(m_code.group(1))

    app = _read_json(os.path.join(root, "app.json"))
    expo = app.get("expo") if isinstance(app.get("expo"), dict) else {}
    android = expo.get("android") if isinstance(expo.get("android"), dict) else {}
    pkg = _read_json(os.path.join(root, "package.json"))

    ver_name = str(expo.get("version") or pkg.get("version") or "").strip()
    raw_code = android.get("versionCode")
    if raw_code is None:
        raw_code = 1
    if not ver_name:
        raise ValueError(
            "Could not determine versionName/versionCode from android/app/build.gradle(.kts), "
            "app.json, or package.json."
        )
    return ver_name, int(raw_code)


def bump_version(project_dir: str, framework: str, bump_type: str) -> tuple[str, int]:
    root = os.path.abspath(project_dir)
    if bump_type == "none":
        return read_version(root, framework)

    if framework == "flutter":
        pubspec = os.path.join(root, "pubspec.yaml")
        raw = open(pubspec, "r", encoding="utf-8").read()
        m = re.search(r"^(version:\s*)([0-9]+\.[0-9]+\.[0-9]+)\+([0-9]+)(\s*)$", raw, re.M)
        if not m:
            raise ValueError("pubspec.yaml missing standard version: X.Y.Z+N")
        new_name, new_code = _bump_semver_and_code(m.group(2), int(m.group(3)), bump_type)
        new_ver = f"{new_name}+{new_code}"
        updated = raw[: m.start()] + f"{m.group(1)}{new_ver}{m.group(4)}" + raw[m.end() :]
        with open(pubspec, "w", encoding="utf-8") as handle:
            handle.write(updated)
        return new_name, new_code

    cur_name, cur_code = read_version(root, framework)
    new_name, new_code = _bump_semver_and_code(cur_name, cur_code, bump_type)

    gradle_path = find_app_gradle(root)
    if gradle_path:
        raw = open(gradle_path, "r", encoding="utf-8").read()
        raw, name_count = re.subn(
            r'(\bversionName\s*(?:=|\s)\s*)([\"\x27])([^\"\x27]+)\2',
            lambda m: f"{m.group(1)}{m.group(2)}{new_name}{m.group(2)}",
            raw,
            count=1,
        )
        raw, code_count = re.subn(
            r"(\bversionCode\s*(?:=|\s)\s*)([0-9]+)\b",
            lambda m: f"{m.group(1)}{new_code}",
            raw,
            count=1,
        )
        if name_count and code_count:
            with open(gradle_path, "w", encoding="utf-8") as handle:
                handle.write(raw)

    app_path = os.path.join(root, "app.json")
    app = _read_json(app_path)
    if isinstance(app.get("expo"), dict):
        expo = app["expo"]
        changed = False
        android = expo.get("android")
        if isinstance(android, dict) and ("versionCode" in android or not gradle_path):
            android["versionCode"] = new_code
            changed = True
        elif not gradle_path:
            expo["android"] = {"versionCode": new_code}
            changed = True
        if bump_type != "build" and "version" in expo:
            expo["version"] = new_name
            changed = True
        if changed:
            _write_json(app_path, app)

    if bump_type != "build":
        pkg_path = os.path.join(root, "package.json")
        pkg = _read_json(pkg_path)
        if "version" in pkg:
            pkg["version"] = new_name
            _write_json(pkg_path, pkg)

    return new_name, new_code


def _read_props_store_file(props_path: str, allowed_keys: tuple[str, ...]) -> tuple[str, str]:
    if not os.path.isfile(props_path):
        return "", ""
    with open(props_path, "r", encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().rstrip("\r")
            if key in allowed_keys and val:
                return key, val
    return "", ""


def _resolve_store_file_path(store_file: str, props_path: str, project_dir: str) -> str:
    expanded = os.path.expanduser(store_file)
    candidates = [
        expanded,
        os.path.join(os.path.dirname(os.path.abspath(props_path)), expanded),
        os.path.join(project_dir, "android", expanded),
        os.path.join(project_dir, "android", "app", expanded),
        os.path.join(project_dir, expanded),
    ]
    for cand in candidates:
        if os.path.isfile(cand):
            return os.path.abspath(cand)
    return ""


def verify_signing(project_dir: str, framework: str, props_override: str = "") -> str:
    root = os.path.abspath(project_dir)
    if props_override:
        cand = os.path.expanduser(props_override)
        if not os.path.isfile(cand):
            rel_cand = os.path.join(root, props_override)
            cand = rel_cand if os.path.isfile(rel_cand) else cand
        if not os.path.isfile(cand):
            raise FileNotFoundError(f"ANDROID_KEYSTORE_PROPERTIES not found: {props_override}")
        key, store_file = _read_props_store_file(cand, _STORE_FILE_KEYS)
        if not store_file:
            raise ValueError(
                f"{cand} does not define any of: {', '.join(_STORE_FILE_KEYS)}"
            )
        if not _resolve_store_file_path(store_file, cand, root):
            raise FileNotFoundError(
                f"Referenced keystore {key}='{store_file}' in {cand} not found."
            )
        return os.path.abspath(cand)

    keystore_props = os.path.join(root, "android", "keystore.properties")
    if os.path.isfile(keystore_props):
        key, store_file = _read_props_store_file(keystore_props, _STORE_FILE_KEYS)
        if not store_file:
            raise ValueError(f"{keystore_props} does not define storeFile")
        if not _resolve_store_file_path(store_file, keystore_props, root):
            raise FileNotFoundError(
                f"Referenced keystore {key}='{store_file}' in {keystore_props} not found."
            )
        return os.path.abspath(keystore_props)

    if framework != "flutter":
        rn_candidates = [
            os.path.join(root, "android", "gradle.properties"),
            os.path.expanduser("~/.gradle/gradle.properties"),
        ]
        for cand in rn_candidates:
            if not os.path.isfile(cand):
                continue
            key, store_file = _read_props_store_file(cand, _STORE_FILE_KEYS)
            if not store_file:
                continue
            if not _resolve_store_file_path(store_file, cand, root):
                raise FileNotFoundError(
                    f"Referenced keystore {key}='{store_file}' in {cand} not found."
                )
            return os.path.abspath(cand)
        raise FileNotFoundError(
            f"Missing signing config. Provide {keystore_props}, or define "
            "MYAPP_UPLOAD_STORE_FILE / UPLOAD_STORE_FILE in android/gradle.properties "
            "or ~/.gradle/gradle.properties."
        )

    raise FileNotFoundError(f"Missing signing config at {keystore_props}.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Inspect, bump, and verify signing for Flutter/RN/Expo Android projects."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_det = sub.add_parser("detect")
    p_det.add_argument("--project-dir", required=True)
    p_det.add_argument("--framework", default="auto")
    p_det.add_argument("--shell-exports", action="store_true")

    p_read = sub.add_parser("read-version")
    p_read.add_argument("--project-dir", required=True)
    p_read.add_argument("--framework", required=True)

    p_bump = sub.add_parser("bump-version")
    p_bump.add_argument("--project-dir", required=True)
    p_bump.add_argument("--framework", required=True)
    p_bump.add_argument("--bump", required=True)

    p_sign = sub.add_parser("verify-signing")
    p_sign.add_argument("--project-dir", required=True)
    p_sign.add_argument("--framework", required=True)
    p_sign.add_argument("--props-override", default="")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "detect":
            info = detect_project(args.project_dir, explicit_framework=args.framework)
            if args.shell_exports:
                print(f"RESOLVED_APP_FRAMEWORK={shlex.quote(info['framework'])}")
                print(f"RESOLVED_PACKAGE_NAME={shlex.quote(info['package_name'])}")
                print(f"RESOLVED_AAB_PATH={shlex.quote(info['aab_path'])}")
                print(
                    f"RESOLVED_HAS_ANDROID_DIR={shlex.quote('true' if info['has_android_dir'] else 'false')}"
                )
                print(
                    f"RESOLVED_HAS_NPM_TEST={shlex.quote('true' if info['has_npm_test'] else 'false')}"
                )
            else:
                print(json.dumps(info, indent=2))
        elif args.cmd == "read-version":
            ver_name, ver_code = read_version(args.project_dir, args.framework)
            print(f"{ver_name}+{ver_code}|{ver_name}|{ver_code}")
        elif args.cmd == "bump-version":
            ver_name, ver_code = bump_version(args.project_dir, args.framework, args.bump)
            print(f"{ver_name}+{ver_code}")
        elif args.cmd == "verify-signing":
            print(verify_signing(args.project_dir, args.framework, args.props_override))
        return 0
    except Exception as exc:
        print(f"[android-project] ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
