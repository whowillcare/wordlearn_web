#!/usr/bin/env python3
"""Render app-specific Helm Chart.yaml, values.yaml, and package.yaml into a staging dir.

Keeps tracked files under deploy/web/ 100% application-independent by deriving
app name, description, version, image repository, namespace, and Helm release
from .env overrides and the target project's manifest (pubspec.yaml for Flutter,
package.json / app.json for React Native, Expo, or generic web projects).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import sys
from typing import Any

DEFAULT_DESCRIPTION = "Web application release served via nginx and Cloudflare Tunnel"
DEFAULT_IMAGE_PROJECT = "library"
DEFAULT_APP_NAME = "web-app"
DEFAULT_VERSION = "0.1.0"

SUPPORTED_FRAMEWORKS = {"flutter", "expo", "react-native", "web"}
_FRAMEWORK_ALIASES = {
    "rn": "react-native",
    "react_native": "react-native",
    "reactnative": "react-native",
}


def slugify_k8s_name(raw: str) -> str:
    """Convert any project name into a DNS-1123 / Helm / Docker-safe slug."""
    text = raw.strip().lower().replace("_", "-")
    text = re.sub(r"[^a-z0-9-]+", "-", text)
    text = re.sub(r"-{2,}", "-", text).strip("-")
    if len(text) > 53:
        text = text[:53].rstrip("-")
    return text or DEFAULT_APP_NAME


def _unquote_yaml_scalar(raw: str) -> str:
    val = raw.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in {'"', "'"}:
        inner = val[1:-1]
        if val[0] == '"':
            return inner.replace('\\"', '"').replace("\\\\", "\\")
        return inner.replace("''", "'")
    return val


def parse_pubspec(pubspec_path: str) -> dict[str, str]:
    """Read top-level name, description, and version from pubspec.yaml without PyYAML."""
    meta = {"name": "", "description": "", "version": ""}
    if not pubspec_path or not os.path.isfile(pubspec_path):
        return meta

    with open(pubspec_path, "r", encoding="utf-8") as handle:
        for line in handle:
            if not line or line[0].isspace() or line.lstrip().startswith("#"):
                continue
            m = re.match(r"^(name|description|version)\s*:\s*(.*)$", line.rstrip("\r\n"))
            if not m:
                continue
            key, raw_val = m.group(1), m.group(2).strip()
            if not raw_val:
                continue
            meta[key] = _unquote_yaml_scalar(raw_val)
    return meta


def load_env_file(env_path: str | None) -> dict[str, str]:
    values: dict[str, str] = {}
    if not env_path or not os.path.isfile(env_path):
        return values
    with open(env_path, "r", encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[len("export ") :].strip()
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in {'"', "'"}:
                val = val[1:-1]
            values[key] = val
    return values


def _clean_version(raw: str) -> str:
    val = raw.strip()
    if not val:
        return ""
    # Strip build metadata (+123) for Helm/appVersion while keeping optional leading v off chart version
    val = val.split("+", 1)[0].strip()
    return val


def _read_json_file(path: str) -> dict[str, Any]:
    if not path or not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def parse_package_json(package_json_path: str) -> dict[str, str]:
    """Read name (stripping @scope/), description, and version from package.json."""
    meta = {"name": "", "description": "", "version": ""}
    data = _read_json_file(package_json_path)
    if not data:
        return meta
    raw_name = str(data.get("name") or "").strip()
    if raw_name.startswith("@") and "/" in raw_name:
        raw_name = raw_name.split("/", 1)[1].strip()
    meta["name"] = raw_name
    meta["description"] = str(data.get("description") or "").strip()
    meta["version"] = str(data.get("version") or "").strip()
    return meta


def parse_expo_app_json(app_json_path: str) -> dict[str, str]:
    """Read app metadata from Expo or bare React Native app.json."""
    meta = {"slug": "", "name": "", "description": "", "version": ""}
    data = _read_json_file(app_json_path)
    if not data:
        return meta
    expo = data.get("expo")
    if isinstance(expo, dict):
        meta["slug"] = str(expo.get("slug") or "").strip()
        meta["name"] = str(expo.get("name") or "").strip()
        meta["description"] = str(expo.get("description") or "").strip()
        meta["version"] = str(expo.get("version") or "").strip()
    else:
        meta["name"] = str(data.get("name") or data.get("displayName") or "").strip()
        meta["description"] = str(data.get("description") or "").strip()
    return meta


def detect_framework(project_dir: str, explicit: str = "") -> str:
    """Detect project framework: flutter, expo, react-native, or web."""
    raw = explicit.strip().lower()
    if raw and raw != "auto":
        normalized = _FRAMEWORK_ALIASES.get(raw, raw)
        if normalized not in SUPPORTED_FRAMEWORKS:
            allowed = ", ".join(sorted(SUPPORTED_FRAMEWORKS | {"auto"}))
            raise ValueError(f"Unsupported APP_FRAMEWORK '{explicit}'. Allowed: {allowed}")
        return normalized

    if not project_dir:
        return "web"

    if os.path.isfile(os.path.join(project_dir, "pubspec.yaml")):
        return "flutter"

    pkg_data = _read_json_file(os.path.join(project_dir, "package.json"))
    app_data = _read_json_file(os.path.join(project_dir, "app.json"))
    deps: dict[str, Any] = {}
    if isinstance(pkg_data.get("dependencies"), dict):
        deps.update(pkg_data["dependencies"])
    if isinstance(pkg_data.get("devDependencies"), dict):
        deps.update(pkg_data["devDependencies"])

    if "expo" in deps or isinstance(app_data.get("expo"), dict):
        return "expo"
    if "react-native" in deps:
        return "react-native"
    return "web"


def resolve_app_metadata(
    *,
    project_dir: str = "",
    flutter_dir: str = "",
    env: dict[str, str],
    cli_namespace: str = "",
    cli_hostname: str = "",
    version_file: str = "",
    framework: str = "",
) -> dict[str, str]:
    effective_dir = project_dir or flutter_dir
    app_framework = detect_framework(
        effective_dir,
        explicit=framework or env.get("APP_FRAMEWORK", ""),
    )

    if app_framework == "flutter":
        pubspec = parse_pubspec(os.path.join(effective_dir, "pubspec.yaml")) if effective_dir else {}
        raw_name = (
            env.get("APP_NAME", "").strip()
            or pubspec.get("name", "").strip()
            or DEFAULT_APP_NAME
        )
        app_description = (
            env.get("APP_DESCRIPTION", "").strip()
            or pubspec.get("description", "").strip()
            or DEFAULT_DESCRIPTION
        )
        manifest_version = _clean_version(pubspec.get("version", ""))
    else:
        pkg = parse_package_json(os.path.join(effective_dir, "package.json")) if effective_dir else {}
        app_json = parse_expo_app_json(os.path.join(effective_dir, "app.json")) if effective_dir else {}
        raw_name = (
            env.get("APP_NAME", "").strip()
            or app_json.get("slug", "").strip()
            or pkg.get("name", "").strip()
            or app_json.get("name", "").strip()
            or DEFAULT_APP_NAME
        )
        app_description = (
            env.get("APP_DESCRIPTION", "").strip()
            or pkg.get("description", "").strip()
            or app_json.get("description", "").strip()
            or DEFAULT_DESCRIPTION
        )
        manifest_version = _clean_version(pkg.get("version", "")) or _clean_version(
            app_json.get("version", "")
        )

    app_name = slugify_k8s_name(raw_name)

    version_from_file = ""
    if version_file and os.path.isfile(version_file):
        try:
            with open(version_file, "r", encoding="utf-8") as handle:
                version_from_file = handle.read().strip()
        except OSError:
            version_from_file = ""
    raw_version = version_from_file or manifest_version or DEFAULT_VERSION
    chart_version = raw_version.lstrip("vV") or DEFAULT_VERSION
    image_tag = raw_version if raw_version.startswith(("v", "V")) else f"v{raw_version}"

    image_project = env.get("IMAGE_PROJECT", "").strip() or DEFAULT_IMAGE_PROJECT
    image_name = slugify_k8s_name(env.get("IMAGE_NAME", "").strip() or app_name)
    image_repository = f"{image_project}/{image_name}" if image_project else image_name

    helm_release = slugify_k8s_name(env.get("HELM_RELEASE", "").strip() or app_name)
    namespace = slugify_k8s_name(
        cli_namespace.strip() or env.get("K8S_NAMESPACE", "").strip() or app_name
    )
    tunnel_hostname = cli_hostname.strip() or f"{app_name}.${{CF_DOMAIN}}"

    return {
        "app_name": app_name,
        "app_framework": app_framework,
        "app_description": app_description,
        "app_version": raw_version,
        "chart_version": chart_version,
        "image_tag": image_tag,
        "image_project": image_project,
        "image_name": image_name,
        "image_repository": image_repository,
        "helm_release": helm_release,
        "namespace": namespace,
        "tunnel_hostname": tunnel_hostname,
    }


def render_chart_yaml(meta: dict[str, str]) -> str:
    return (
        "apiVersion: v2\n"
        f"name: {meta['app_name']}\n"
        f"description: {json.dumps(meta['app_description'], ensure_ascii=False)}\n"
        "type: application\n"
        f"version: {meta['chart_version']}\n"
        f"appVersion: {json.dumps(meta['app_version'], ensure_ascii=False)}\n"
    )


def render_values_yaml(meta: dict[str, str]) -> str:
    return (
        "replicaCount: 1\n\n"
        "# Inherited automatically from ./config/nodes.env (REGISTRY_HOST:REGISTRY_PORT)\n"
        "# via `k8s-ctl deploy` (--set global.imageRegistry=...).\n"
        "global:\n"
        '  imageRegistry: ""\n\n'
        "image:\n"
        '  registry: ""\n'
        f"  repository: {meta['image_repository']}\n"
        f"  tag: {meta['image_tag']}\n"
        "  pullPolicy: IfNotPresent\n\n"
        "service:\n"
        "  type: ClusterIP\n"
        "  port: 80\n"
        "  targetPort: 8080\n\n"
        "resources:\n"
        "  requests:\n"
        "    cpu: 25m\n"
        "    memory: 32Mi\n"
        "  limits:\n"
        "    cpu: 200m\n"
        "    memory: 128Mi\n"
    )


def render_package_yaml(meta: dict[str, str]) -> str:
    service_url = f"http://{meta['helm_release']}.{meta['namespace']}.svc.cluster.local:80"
    return (
        "location: .\n"
        f"project: {meta['image_project']}\n\n"
        "build:\n"
        "  on_demand: true\n"
        "  bump: patch\n\n"
        "images:\n"
        f"  - name: {meta['image_name']}\n"
        "    path: .\n"
        "    helm_image_key: image\n\n"
        "deploy:\n"
        "  type: helm\n"
        f"  namespace: {meta['namespace']}\n"
        "  helm:\n"
        f"    release: {meta['helm_release']}\n"
        "    chart: ./chart\n"
        "    values:\n"
        "      - ./chart/values.yaml\n"
        "    create_namespace: true\n"
        "    wait: true\n"
        "    timeout: 5m\n\n"
        "tunnel:\n"
        "  enabled: true\n"
        "  namespace: cloudflared\n"
        "  replicas: 2\n"
        "  expose:\n"
        f"    - hostname: {json.dumps(meta['tunnel_hostname'])}\n"
        f"      service: {json.dumps(service_url)}\n"
    )


def render_staging_dir(
    *,
    web_dir: str,
    staging_dir: str,
    meta: dict[str, str],
    copy_dist: bool = False,
) -> dict[str, Any]:
    if os.path.isdir(staging_dir):
        shutil.rmtree(staging_dir)
    os.makedirs(os.path.join(staging_dir, "chart", "templates"), exist_ok=True)

    for rel in ("Dockerfile", ".dockerignore", "nginx.conf"):
        src = os.path.join(web_dir, rel)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(staging_dir, rel))

    src_tpl_dir = os.path.join(web_dir, "chart", "templates")
    if os.path.isdir(src_tpl_dir):
        for name in os.listdir(src_tpl_dir):
            src_file = os.path.join(src_tpl_dir, name)
            if os.path.isfile(src_file):
                shutil.copy2(src_file, os.path.join(staging_dir, "chart", "templates", name))

    with open(os.path.join(staging_dir, "chart", "Chart.yaml"), "w", encoding="utf-8") as f:
        f.write(render_chart_yaml(meta))
    with open(os.path.join(staging_dir, "chart", "values.yaml"), "w", encoding="utf-8") as f:
        f.write(render_values_yaml(meta))
    with open(os.path.join(staging_dir, "package.yaml"), "w", encoding="utf-8") as f:
        f.write(render_package_yaml(meta))

    if copy_dist:
        src_dist = os.path.join(web_dir, "dist")
        if os.path.isdir(src_dist):
            shutil.copytree(src_dist, os.path.join(staging_dir, "dist"))

    return {"stagingDir": staging_dir, **meta}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Render app-specific Helm chart & package.yaml into a staging directory."
    )
    parser.add_argument("--web-dir", required=True, help="Path to deploy/web template dir")
    parser.add_argument("--staging-dir", required=True, help="Path to output staging dir")
    parser.add_argument("--project-dir", default="", help="Path to target project root")
    parser.add_argument(
        "--flutter-dir",
        default="",
        help="Legacy alias for --project-dir",
    )
    parser.add_argument(
        "--framework",
        default="",
        help="Optional framework override: auto | flutter | expo | react-native | web",
    )
    parser.add_argument("--env-file", default="", help="Path to deploy/web/.env")
    parser.add_argument("--namespace", default="", help="Optional CLI namespace override")
    parser.add_argument("--hostname", default="", help="Optional CLI hostname override")
    parser.add_argument("--version-file", default="", help="Optional parent VERSION file path")
    parser.add_argument("--copy-dist", action="store_true", help="Copy dist/ into staging dir")
    parser.add_argument(
        "--shell-exports",
        action="store_true",
        help="Emit shell-safe variable assignments instead of JSON",
    )
    args = parser.parse_args(argv)

    env = load_env_file(args.env_file or None)
    # Allow explicit process env vars to override file values when non-empty
    for key in (
        "APP_NAME",
        "APP_DESCRIPTION",
        "APP_FRAMEWORK",
        "IMAGE_PROJECT",
        "IMAGE_NAME",
        "HELM_RELEASE",
        "K8S_NAMESPACE",
    ):
        val = os.environ.get(key)
        if val:
            env[key] = val

    meta = resolve_app_metadata(
        project_dir=args.project_dir,
        flutter_dir=args.flutter_dir,
        env=env,
        cli_namespace=args.namespace,
        cli_hostname=args.hostname,
        version_file=args.version_file,
        framework=args.framework,
    )
    result = render_staging_dir(
        web_dir=args.web_dir,
        staging_dir=args.staging_dir,
        meta=meta,
        copy_dist=args.copy_dist,
    )

    if args.shell_exports:
        for key, out_key in (
            ("app_name", "RESOLVED_APP_NAME"),
            ("app_framework", "RESOLVED_APP_FRAMEWORK"),
            ("app_description", "RESOLVED_APP_DESCRIPTION"),
            ("app_version", "RESOLVED_APP_VERSION"),
            ("image_project", "RESOLVED_IMAGE_PROJECT"),
            ("image_name", "RESOLVED_IMAGE_NAME"),
            ("image_repository", "RESOLVED_IMAGE_REPOSITORY"),
            ("helm_release", "RESOLVED_HELM_RELEASE"),
            ("namespace", "RESOLVED_K8S_NAMESPACE"),
            ("tunnel_hostname", "RESOLVED_TUNNEL_HOSTNAME"),
        ):
            print(f"{out_key}={shlex.quote(str(result[key]))}")
    else:
        print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
