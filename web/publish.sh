#!/usr/bin/env bash
# ==============================================================================
# Generic Web Release & Kubernetes Publish Script
# Supports Flutter Web, Expo Web, React Native Web, and generic JS web projects.
# Uses `.env` (or CLI overrides) and parent project metadata (`pubspec.yaml` or
# `package.json` / `app.json`), renders app-specific Helm Chart.yaml / values.yaml
# / package.yaml into a gitignored staging directory, and delegates build/Helm/
# Cloudflare Tunnel rollout to `k8s-ctl` from the sibling k8s platform repository.
# ==============================================================================

set -euo pipefail

SUBMODULE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

ENV_FILE="${SUBMODULE_DIR}/.env"
CLI_PROJECT_DIR=""
CLI_FRAMEWORK=""
CLI_URL=""
CLI_K8S_DIR=""
CLI_NAMESPACE=""
CLI_BASE_HREF=""
SKIP_BUILD=false
BUILD_ONLY=false
DISABLE_TUNNEL=false
SKIP_ADS=false
STRICT_ADS=false
DRY_RUN=false
UNDEPLOY=false

show_usage() {
  cat << EOF
Usage: $(basename "$0") [options]

Build a Flutter, Expo, React Native, or JS project for Web, prepare ./dist,
render app-specific Helm and k8s-ctl manifests from .env + project metadata,
rewrite SEO canonical URLs to match WEB_URL, and publish to Kubernetes via
k8s-ctl (Helm + Cloudflare Tunnel).

Options:
  --env-file <path>      Path to .env file (default: ./deploy/web/.env or ./.env)
  --project-dir <dir>    Target project root containing pubspec.yaml or package.json
  --framework <fw>       Override framework: auto | flutter | expo | react-native | web
  --url, --hostname <u>  Override WEB_URL (e.g. https://app.yourdomain.com)
  --k8s-dir <dir>        Override k8s repo path containing bin/k8s-ctl
  -n, --namespace <ns>   Override target Kubernetes namespace (default: APP_NAME or manifest name)
  --base-href <path>     Override base href / public URL (default: /)
  --skip-build           Reuse existing build output without running build command
  --skip-flutter-build   Legacy alias for --skip-build
  --build-only           Prepare ./dist only; do not invoke k8s-ctl deploy
  --no-tunnel            Deploy without Cloudflare Tunnel exposure (ClusterIP only)
  --skip-ads             Skip AdSense ad-unit provisioning and HTML/ads.txt injection
  --strict-ads           Fail publish if AdSense API lookup/create returns an error
  --dry-run              Validate config/Helm chart and print resolved deploy command
  --undeploy             Tear down Helm release and Cloudflare Tunnel route via k8s-ctl
  -h, --help             Show this help message

Examples:
  cp .env.example .env && \$EDITOR .env
  ./publish.sh --dry-run
  ./publish.sh --url https://app.yourdomain.com
  ./publish.sh --skip-build --build-only --url https://app.example.com
  ./publish.sh --framework expo --project-dir ../my-expo-app --dry-run
  ./publish.sh --undeploy
EOF
}

log_info() { echo "[web-publish] $*"; }
log_err() { echo "[web-publish] ERROR: $*" >&2; }

parse_args() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --env-file)
        ENV_FILE="$2"
        shift 2
        ;;
      --project-dir)
        CLI_PROJECT_DIR="$2"
        shift 2
        ;;
      --framework)
        CLI_FRAMEWORK="$2"
        shift 2
        ;;
      --url|--hostname)
        CLI_URL="$2"
        shift 2
        ;;
      --k8s-dir)
        CLI_K8S_DIR="$2"
        shift 2
        ;;
      -n|--namespace)
        CLI_NAMESPACE="$2"
        shift 2
        ;;
      --base-href)
        CLI_BASE_HREF="$2"
        shift 2
        ;;
      --skip-build|--skip-flutter-build)
        SKIP_BUILD=true
        shift
        ;;
      --build-only)
        BUILD_ONLY=true
        shift
        ;;
      --no-tunnel)
        DISABLE_TUNNEL=true
        shift
        ;;
      --skip-ads)
        SKIP_ADS=true
        shift
        ;;
      --strict-ads)
        STRICT_ADS=true
        shift
        ;;
      --dry-run)
        DRY_RUN=true
        shift
        ;;
      --undeploy)
        UNDEPLOY=true
        shift
        ;;
      -h|--help)
        show_usage
        exit 0
        ;;
      *)
        log_err "Unknown option: $1"
        show_usage
        exit 1
        ;;
    esac
  done
}

resolve_path_candidate() {
  local raw="$1"
  local base_a="$2"
  local base_b="$3"
  [[ -z "${raw}" ]] && return 1
  if [[ -e "${raw}" ]]; then
    (cd "${raw}" 2>/dev/null && pwd) || echo "${raw}"
    return 0
  fi
  if [[ -n "${base_a}" && -e "${base_a}/${raw}" ]]; then
    (cd "${base_a}/${raw}" 2>/dev/null && pwd) || echo "${base_a}/${raw}"
    return 0
  fi
  if [[ -n "${base_b}" && -e "${base_b}/${raw}" ]]; then
    (cd "${base_b}/${raw}" 2>/dev/null && pwd) || echo "${base_b}/${raw}"
    return 0
  fi
  return 1
}

resolve_project_dir() {
  local configured="${CLI_PROJECT_DIR:-${PROJECT_DIR:-${FLUTTER_PROJECT_DIR:-}}}"
  local cand
  if [[ -n "${configured}" ]]; then
    cand="$(resolve_path_candidate "${configured}" "${SUBMODULE_DIR}" "${PWD}" || true)"
    if [[ -n "${cand}" && ( -f "${cand}/pubspec.yaml" || -f "${cand}/package.json" ) ]]; then
      echo "${cand}"
      return 0
    fi
  fi
  for cand in \
    "${SUBMODULE_DIR}/../.." \
    "${SUBMODULE_DIR}/.." \
    "${PWD}" \
    "${PWD}/flutter"; do
    if [[ -f "${cand}/pubspec.yaml" || -f "${cand}/package.json" ]]; then
      (cd "${cand}" && pwd)
      return 0
    fi
  done
  return 1
}

resolve_web_build_dir() {
  local project_dir="$1"
  local framework="$2"
  local override="${3:-}"
  if [[ -n "${override}" ]]; then
    if [[ "${override}" = /* ]]; then
      echo "${override}"
    else
      echo "${project_dir}/${override}"
    fi
    return 0
  fi
  if [[ "${framework}" == "flutter" ]]; then
    echo "${project_dir}/build/web"
    return 0
  fi
  local candidates=()
  if [[ "${framework}" == "expo" ]]; then
    candidates=("dist" "web-build")
  else
    candidates=("dist" "web-build" "build" "out")
  fi
  local rel
  for rel in "${candidates[@]}"; do
    if [[ -d "${project_dir}/${rel}" && -f "${project_dir}/${rel}/index.html" ]]; then
      echo "${project_dir}/${rel}"
      return 0
    fi
  done
  echo "${project_dir}/dist"
}

resolve_js_web_build_cmd() {
  local project_dir="$1"
  local framework="$2"
  local override="${3:-}"
  if [[ -n "${override}" ]]; then
    echo "${override}"
    return 0
  fi
  [[ -z "${project_dir}" ]] && return 0
  python3 -c '
import json, os, sys
project_dir, framework = sys.argv[1], sys.argv[2]
pkg_path = os.path.join(project_dir, "package.json")
scripts = {}
if os.path.isfile(pkg_path):
    try:
        data = json.load(open(pkg_path, "r", encoding="utf-8"))
        if isinstance(data.get("scripts"), dict):
            scripts = data["scripts"]
    except Exception:
        pass
if "build:web" in scripts:
    print("npm run build:web")
elif "web:build" in scripts:
    print("npm run web:build")
elif framework == "expo":
    print("npx expo export --platform web")
elif "build" in scripts:
    print("npm run build")
' "${project_dir}" "${framework}"
}

resolve_k8s_dir() {
  local configured="${CLI_K8S_DIR:-${K8S_DIR:-}}"
  local flutter_dir="$1"
  local cand
  if [[ -n "${configured}" ]]; then
    cand="$(resolve_path_candidate "${configured}" "${SUBMODULE_DIR}" "${flutter_dir}" || true)"
    if [[ -n "${cand}" && -x "${cand}/bin/k8s-ctl" ]]; then
      echo "${cand}"
      return 0
    fi
    log_err "Configured K8S_DIR does not contain an executable bin/k8s-ctl: ${configured}"
    return 1
  fi

  for cand in \
    "${SUBMODULE_DIR}/../../../k8s" \
    "${flutter_dir}/../k8s" \
    "${flutter_dir}/../../k8s" \
    "${HOME}/Projects/k8s"; do
    if [[ -x "${cand}/bin/k8s-ctl" ]]; then
      (cd "${cand}" && pwd)
      return 0
    fi
  done
  return 1
}

parse_web_url() {
  local raw_url="$1"
  local explicit_base_href="$2"
  python3 -c '
import sys
from urllib.parse import urlparse

raw = sys.argv[1].strip()
explicit_base = sys.argv[2].strip()
if not raw:
    print("||")
    sys.exit(0)

if "://" not in raw:
    raw = "https://" + raw

parsed = urlparse(raw)
scheme = parsed.scheme or "https"
host = parsed.hostname or ""
port = f":{parsed.port}" if parsed.port else ""
origin = f"{scheme}://{host}{port}" if host else ""
path = parsed.path or "/"
if not path.startswith("/"):
    path = "/" + path
if not path.endswith("/"):
    path = path + "/"

base_href = explicit_base if explicit_base else (path if path != "/" else "/")
print(f"{host}|{origin}|{base_href}")
' "${raw_url}" "${explicit_base_href}"
}

sync_dist_from_project() {
  local build_web_dir="$1"
  local exclude_csv="${2:-}"
  local dist_dir="${SUBMODULE_DIR}/dist"

  if [[ ! -d "${build_web_dir}" || ! -f "${build_web_dir}/index.html" ]]; then
    log_err "Web build output not found at ${build_web_dir}. Run without --skip-build first (or set WEB_BUILD_DIR)."
    exit 1
  fi

  local rsync_excludes=()
  local raw_item item
  if [[ -n "${exclude_csv}" ]]; then
    IFS=',' read -ra _ex_items <<< "${exclude_csv}"
    for raw_item in "${_ex_items[@]}"; do
      item="$(echo "${raw_item}" | xargs)"
      [[ -n "${item}" ]] && rsync_excludes+=(--exclude "${item}")
    done
  fi

  mkdir -p "${dist_dir}"
  if command -v rsync >/dev/null 2>&1; then
    rsync -a --delete --delete-excluded "${rsync_excludes[@]}" "${build_web_dir}/" "${dist_dir}/"
  else
    rm -rf "${dist_dir}"
    mkdir -p "${dist_dir}"
    cp -a "${build_web_dir}/." "${dist_dir}/"
    if [[ -n "${exclude_csv}" ]]; then
      IFS=',' read -ra _ex_items <<< "${exclude_csv}"
      for raw_item in "${_ex_items[@]}"; do
        item="$(echo "${raw_item}" | xargs)"
        [[ -n "${item}" ]] && rm -rf "${dist_dir:?}/${item}"
      done
    fi
  fi
}

rewrite_seo_urls() {
  local dist_dir="${SUBMODULE_DIR}/dist"
  local target_origin="$1"
  local support_email="${2:-}"
  local source_origin="${3:-}"
  local source_email="${4:-}"
  [[ -z "${target_origin}" && -z "${support_email}" ]] && return 0

  python3 -c '
import datetime, os, re, sys

dist_dir = sys.argv[1]
origin = sys.argv[2].rstrip("/")
support_email = sys.argv[3].strip()
old_origin = sys.argv[4].rstrip("/")
old_email = sys.argv[5].strip()
today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")

for rel in ("index.html", "privacy.html", "terms.html", "sitemap.xml", "robots.txt", "llms.txt", "llms-full.txt"):
    path = os.path.join(dist_dir, rel)
    if not os.path.isfile(path):
        continue
    with open(path, "r", encoding="utf-8") as f:
        content = f.read()
    updated = content
    if origin and old_origin:
        updated = updated.replace(old_origin, origin)
    if support_email and old_email:
        updated = updated.replace(old_email, support_email)
    if rel == "sitemap.xml":
        updated = re.sub(r"<lastmod>\d{4}-\d{2}-\d{2}</lastmod>", f"<lastmod>{today}</lastmod>", updated)
    if updated != content:
        with open(path, "w", encoding="utf-8") as f:
            f.write(updated)
' "${dist_dir}" "${target_origin}" "${support_email}" "${source_origin}" "${source_email}"
}

compute_target_web_version() {
  local version_file="$1"
  local fallback_version="$2"
  local will_bump="$3"
  python3 -c '
import os, re, sys

version_file = sys.argv[1]
fallback = sys.argv[2].strip()
will_bump = sys.argv[3] == "true"

def parse_semver(raw):
    text = raw.strip().lstrip("vV").split("+", 1)[0].split("-", 1)[0].strip()
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)$", text)
    if not m:
        return None
    return tuple(int(g) for g in m.groups())

if os.path.isfile(version_file):
    raw = open(version_file, "r", encoding="utf-8").read().strip()
    semver = parse_semver(raw)
    if semver is not None:
        major, minor, patch = semver
        if will_bump:
            patch += 1
        print(f"{major}.{minor}.{patch}")
        sys.exit(0)
    cleaned = raw.lstrip("vV").split("+", 1)[0].strip()
    if cleaned:
        print(cleaned)
        sys.exit(0)

semver = parse_semver(fallback)
if semver is not None:
    major, minor, patch = semver
    print(f"{major}.{minor}.{patch}")
else:
    print(fallback.lstrip("vV").split("+", 1)[0].strip() or "0.1.0")
' "${version_file}" "${fallback_version}" "${will_bump}"
}

stamp_web_version_and_cache_bust() {
  local dist_dir="${SUBMODULE_DIR}/dist"
  local target_version="$1"
  [[ -z "${target_version}" ]] && return 0
  python3 -c '
import json, os, re, sys

dist_dir = sys.argv[1]
version = sys.argv[2].strip()
image_tag = version if version.startswith(("v", "V")) else f"v{version}"

version_json_path = os.path.join(dist_dir, "version.json")
if os.path.isfile(version_json_path):
    try:
        with open(version_json_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            data = {}
    except (OSError, json.JSONDecodeError):
        data = {}
    data["version"] = version
    data["image_tag"] = image_tag
    with open(version_json_path, "w", encoding="utf-8") as f:
        json.dump(data, f, separators=(",", ":"))

bootstrap_path = os.path.join(dist_dir, "flutter_bootstrap.js")
if os.path.isfile(bootstrap_path):
    with open(bootstrap_path, "r", encoding="utf-8") as f:
        content = f.read()
    updated = re.sub(
        r"(\"mainJsPath\"\s*:\s*\")main\.dart\.js(\?[^\"]*)?(\")",
        rf"\1main.dart.js?v={version}\3",
        content,
    )
    updated = re.sub(
        r"(\"mainWasmPath\"\s*:\s*\")main\.dart\.wasm(\?[^\"]*)?(\")",
        rf"\1main.dart.wasm?v={version}\3",
        updated,
    )
    updated = re.sub(
        r"(\"jsSupportRuntimePath\"\s*:\s*\")main\.dart\.mjs(\?[^\"]*)?(\")",
        rf"\1main.dart.mjs?v={version}\3",
        updated,
    )
    if updated != content:
        with open(bootstrap_path, "w", encoding="utf-8") as f:
            f.write(updated)

index_path = os.path.join(dist_dir, "index.html")
if os.path.isfile(index_path):
    with open(index_path, "r", encoding="utf-8") as f:
        content = f.read()
    updated = re.sub(
        r"(src=\")flutter_bootstrap\.js(\?[^\"]*)?(\")",
        rf"\1flutter_bootstrap.js?v={version}\3",
        content,
    )
    updated = re.sub(
        r"(href=\")(favicon\.png|favicon\.ico|icons/apple-touch-icon\.png)(\?[^\"]*)?(\")",
        rf"\1\2?v={version}\4",
        updated,
    )
    if updated != content:
        with open(index_path, "w", encoding="utf-8") as f:
            f.write(updated)

manifest_path = os.path.join(dist_dir, "manifest.json")
if os.path.isfile(manifest_path):
    with open(manifest_path, "r", encoding="utf-8") as f:
        content = f.read()
    updated = re.sub(
        r"(\"src\"\s*:\s*\")(icons/Icon-[^\"]+\.png)(\?[^\"]*)?(\")",
        rf"\1\2?v={version}\4",
        content,
    )
    if updated != content:
        with open(manifest_path, "w", encoding="utf-8") as f:
            f.write(updated)
' "${dist_dir}" "${target_version}"
}

main() {
  parse_args "$@"

  if [[ -f "${ENV_FILE}" ]]; then
    log_info "Loading config from ${ENV_FILE}"
    set -a
    # shellcheck disable=SC1090
    source "${ENV_FILE}"
    set +a
  fi

  local web_url="${CLI_URL:-${WEB_URL:-}}"
  local env_base_href="${BASE_HREF:-}"
  local effective_base_href="${CLI_BASE_HREF:-${env_base_href}}"
  local enable_tunnel="${ENABLE_TUNNEL:-true}"
  [[ "${DISABLE_TUNNEL}" == "true" ]] && enable_tunnel="false"

  local parsed web_hostname web_origin base_href
  parsed="$(parse_web_url "${web_url}" "${effective_base_href}")"
  IFS='|' read -r web_hostname web_origin base_href <<< "${parsed}"
  base_href="${base_href:-/}"

  local project_dir=""
  project_dir="$(resolve_project_dir || true)"

  if [[ -z "${project_dir}" && "${DRY_RUN}" != "true" && "${UNDEPLOY}" != "true" ]]; then
    log_err "Could not locate project directory (pubspec.yaml or package.json). Set PROJECT_DIR in .env or pass --project-dir."
    exit 1
  fi

  local version_file="${WEB_VERSION_FILE:-${project_dir}/VERSION}"
  local staging_dir="${SUBMODULE_DIR}/.deploy-staging"
  local render_script="${SUBMODULE_DIR}/scripts/render_manifests.py"

  local k8s_dir="" k8s_ctl=""
  if [[ "${BUILD_ONLY}" != "true" ]]; then
    if ! k8s_dir="$(resolve_k8s_dir "${project_dir}")"; then
      log_err "Could not locate k8s repository containing bin/k8s-ctl. Set K8S_DIR in .env or pass --k8s-dir."
      exit 1
    fi
    k8s_ctl="${k8s_dir}/bin/k8s-ctl"
  fi

  local k8s_dns_env_resolved=""
  if [[ -n "${K8S_DNS_ENV:-}" ]]; then
    if [[ -f "${K8S_DNS_ENV}" ]]; then
      k8s_dns_env_resolved="${K8S_DNS_ENV}"
    elif [[ -f "${SUBMODULE_DIR}/${K8S_DNS_ENV}" ]]; then
      k8s_dns_env_resolved="${SUBMODULE_DIR}/${K8S_DNS_ENV}"
    elif [[ -n "${k8s_dir}" && -f "${k8s_dir}/${K8S_DNS_ENV}" ]]; then
      k8s_dns_env_resolved="${k8s_dir}/${K8S_DNS_ENV}"
    else
      log_err "K8S_DNS_ENV file not found: ${K8S_DNS_ENV}"
      exit 1
    fi
  fi

  local effective_framework="${CLI_FRAMEWORK:-${APP_FRAMEWORK:-}}"

  # Render app-specific Helm chart & package.yaml into gitignored staging directory
  local render_args=(
    --web-dir "${SUBMODULE_DIR}"
    --staging-dir "${staging_dir}"
    --project-dir "${project_dir}"
    --env-file "${ENV_FILE}"
    --version-file "${version_file}"
    --shell-exports
  )
  [[ -n "${effective_framework}" ]] && render_args+=(--framework "${effective_framework}")
  [[ -n "${CLI_NAMESPACE}" ]] && render_args+=(--namespace "${CLI_NAMESPACE}")
  [[ -n "${web_hostname}" ]] && render_args+=(--hostname "${web_hostname}")

  local RESOLVED_APP_NAME="" RESOLVED_APP_FRAMEWORK="" RESOLVED_APP_DESCRIPTION="" RESOLVED_APP_VERSION=""
  local RESOLVED_IMAGE_PROJECT="" RESOLVED_IMAGE_NAME="" RESOLVED_IMAGE_REPOSITORY=""
  local RESOLVED_HELM_RELEASE="" RESOLVED_K8S_NAMESPACE="" RESOLVED_TUNNEL_HOSTNAME=""
  eval "$(python3 "${render_script}" "${render_args[@]}")"

  local k8s_namespace="${RESOLVED_K8S_NAMESPACE}"
  local helm_release="${RESOLVED_HELM_RELEASE}"
  local will_bump_version="false"
  if [[ "${BUILD_ONLY}" != "true" && "${DRY_RUN}" != "true" && "${UNDEPLOY}" != "true" ]]; then
    will_bump_version="true"
  fi
  local target_web_version=""
  target_web_version="$(compute_target_web_version "${version_file}" "${RESOLVED_APP_VERSION}" "${will_bump_version}")"
  local js_build_cmd=""
  if [[ "${RESOLVED_APP_FRAMEWORK}" != "flutter" ]]; then
    js_build_cmd="$(resolve_js_web_build_cmd "${project_dir}" "${RESOLVED_APP_FRAMEWORK}" "${WEB_BUILD_CMD:-}")"
  fi

  if [[ "${UNDEPLOY}" == "true" ]]; then
    local undeploy_args=("${staging_dir}" --namespace "${k8s_namespace}")
    if [[ -n "${web_hostname}" ]]; then
      undeploy_args+=(--hostname "${web_hostname}")
    fi
    if [[ "${enable_tunnel}" != "true" ]]; then
      undeploy_args+=(--keep-tunnel)
    fi
    if [[ -n "${k8s_dns_env_resolved}" ]]; then
      undeploy_args+=(--env-file "${k8s_dns_env_resolved}")
    fi

    if [[ "${DRY_RUN}" == "true" ]]; then
      log_info "[dry-run] Would run: ${k8s_ctl} undeploy ${undeploy_args[*]}"
      exit 0
    fi
    log_info "Undeploying ${helm_release} in namespace ${k8s_namespace} via ${k8s_ctl}..."
    exec "${k8s_ctl}" undeploy "${undeploy_args[@]}"
  fi

  if [[ "${BUILD_ONLY}" != "true" && "${DRY_RUN}" != "true" && "${enable_tunnel}" == "true" ]]; then
    if [[ -z "${web_hostname}" || "${web_hostname}" == *.example.com || "${web_hostname}" == "example.com" ]]; then
      log_err "Set a real WEB_URL (not '${web_hostname:-empty}') in ${ENV_FILE} or pass --url <url>."
      exit 1
    fi
  fi

  local ads_script="${SUBMODULE_DIR}/scripts/ensure_ads.py"
  local ads_args=(--env-file "${ENV_FILE}")
  [[ "${STRICT_ADS}" == "true" ]] && ads_args+=(--strict)

  local firebase_script="${SUBMODULE_DIR}/scripts/configure_firebase_web.py"
  local firebase_has_overrides=false
  if [[ -n "${FIREBASE_WEB_API_KEY:-}" || -n "${FIREBASE_WEB_AUTH_DOMAIN:-}" || -n "${FIREBASE_WEB_PROJECT_ID:-}" || -n "${FIREBASE_WEB_STORAGE_BUCKET:-}" || -n "${FIREBASE_WEB_MESSAGING_SENDER_ID:-}" || -n "${FIREBASE_WEB_APP_ID:-}" || -n "${FIREBASE_WEB_MEASUREMENT_ID:-}" ]]; then
    firebase_has_overrides=true
  fi

  if [[ "${DRY_RUN}" != "true" ]]; then
    local web_build_dir=""
    if [[ "${SKIP_BUILD}" != "true" ]]; then
      if [[ "${RESOLVED_APP_FRAMEWORK}" == "flutter" ]]; then
        if ! command -v flutter >/dev/null 2>&1; then
          log_err "flutter command not found on PATH."
          exit 1
        fi
        local flutter_args=(build web --release --base-href "${base_href}" --build-name "${target_web_version}")
        if [[ "${SKIP_ADS}" != "true" ]]; then
          [[ -n "${ADSENSE_CLIENT_ID:-}" ]] && flutter_args+=(--dart-define="ADSENSE_CLIENT_ID=${ADSENSE_CLIENT_ID}")
          [[ -n "${ADSENSE_BANNER_SLOT:-}" ]] && flutter_args+=(--dart-define="ADSENSE_BANNER_SLOT=${ADSENSE_BANNER_SLOT}")
          [[ -n "${ADSENSE_DETAIL_SLOT:-}" ]] && flutter_args+=(--dart-define="ADSENSE_DETAIL_SLOT=${ADSENSE_DETAIL_SLOT}")
          [[ -n "${ADSENSE_TEST_MODE:-}" ]] && flutter_args+=(--dart-define="ADSENSE_TEST_MODE=${ADSENSE_TEST_MODE}")
        fi
        [[ -n "${FIREBASE_WEB_API_KEY:-}" ]] && flutter_args+=(--dart-define="FIREBASE_WEB_API_KEY=${FIREBASE_WEB_API_KEY}")
        [[ -n "${FIREBASE_WEB_AUTH_DOMAIN:-}" ]] && flutter_args+=(--dart-define="FIREBASE_WEB_AUTH_DOMAIN=${FIREBASE_WEB_AUTH_DOMAIN}")
        [[ -n "${FIREBASE_WEB_PROJECT_ID:-}" ]] && flutter_args+=(--dart-define="FIREBASE_WEB_PROJECT_ID=${FIREBASE_WEB_PROJECT_ID}")
        [[ -n "${FIREBASE_WEB_STORAGE_BUCKET:-}" ]] && flutter_args+=(--dart-define="FIREBASE_WEB_STORAGE_BUCKET=${FIREBASE_WEB_STORAGE_BUCKET}")
        [[ -n "${FIREBASE_WEB_MESSAGING_SENDER_ID:-}" ]] && flutter_args+=(--dart-define="FIREBASE_WEB_MESSAGING_SENDER_ID=${FIREBASE_WEB_MESSAGING_SENDER_ID}")
        [[ -n "${FIREBASE_WEB_APP_ID:-}" ]] && flutter_args+=(--dart-define="FIREBASE_WEB_APP_ID=${FIREBASE_WEB_APP_ID}")
        [[ -n "${FIREBASE_WEB_MEASUREMENT_ID:-}" ]] && flutter_args+=(--dart-define="FIREBASE_WEB_MEASUREMENT_ID=${FIREBASE_WEB_MEASUREMENT_ID}")
        log_info "Building Flutter web release in ${project_dir} (--base-href ${base_href})..."
        (cd "${project_dir}" && flutter "${flutter_args[@]}")
      else
        if [[ -z "${js_build_cmd}" ]]; then
          log_err "Could not determine web build command for framework '${RESOLVED_APP_FRAMEWORK}'. Set WEB_BUILD_CMD in ${ENV_FILE}."
          exit 1
        fi
        log_info "Building ${RESOLVED_APP_FRAMEWORK} web release in ${project_dir}: ${js_build_cmd}"
        (
          cd "${project_dir}"
          if [[ "${base_href}" != "/" ]]; then
            export PUBLIC_URL="${base_href}"
          fi
          local var_name var_val
          if [[ "${SKIP_ADS}" != "true" ]]; then
            for var_name in ADSENSE_CLIENT_ID ADSENSE_BANNER_SLOT ADSENSE_DETAIL_SLOT ADSENSE_TEST_MODE; do
              var_val="${!var_name:-}"
              if [[ -n "${var_val}" ]]; then
                export "${var_name}=${var_val}"
                export "EXPO_PUBLIC_${var_name}=${var_val}"
                export "REACT_APP_${var_name}=${var_val}"
                export "VITE_${var_name}=${var_val}"
              fi
            done
          fi
          for var_name in \
            FIREBASE_WEB_API_KEY \
            FIREBASE_WEB_AUTH_DOMAIN \
            FIREBASE_WEB_PROJECT_ID \
            FIREBASE_WEB_STORAGE_BUCKET \
            FIREBASE_WEB_MESSAGING_SENDER_ID \
            FIREBASE_WEB_APP_ID \
            FIREBASE_WEB_MEASUREMENT_ID; do
            var_val="${!var_name:-}"
            if [[ -n "${var_val}" ]]; then
              export "${var_name}=${var_val}"
              export "EXPO_PUBLIC_${var_name}=${var_val}"
              export "REACT_APP_${var_name}=${var_val}"
              export "VITE_${var_name}=${var_val}"
            fi
          done
          bash -c "${js_build_cmd}"
        )
      fi
    else
      web_build_dir="$(resolve_web_build_dir "${project_dir}" "${RESOLVED_APP_FRAMEWORK}" "${WEB_BUILD_DIR:-}")"
      log_info "Skipping build (--skip-build); reusing ${web_build_dir}"
      if [[ "${RESOLVED_APP_FRAMEWORK}" == "flutter" && "${firebase_has_overrides}" == "true" ]]; then
        log_info "Note: --skip-build is active; FIREBASE_WEB_* --dart-define overrides require a Flutter build to update main.dart.js (dist/firebase-messaging-sw.js will still be updated)."
      fi
    fi

    web_build_dir="$(resolve_web_build_dir "${project_dir}" "${RESOLVED_APP_FRAMEWORK}" "${WEB_BUILD_DIR:-}")"
    log_info "Syncing web artifacts from ${web_build_dir} into ${SUBMODULE_DIR}/dist..."
    sync_dist_from_project "${web_build_dir}" "${WEB_EXCLUDE_ASSETS:-}"
    log_info "Stamping web version.json and cache-busting query strings (v${target_web_version})..."
    stamp_web_version_and_cache_bust "${target_web_version}"
    if [[ -n "${web_origin}" || -n "${SUPPORT_EMAIL:-}" ]]; then
      log_info "Rewriting SEO canonical/sitemap/legal URLs (${web_origin:-default origin})..."
      rewrite_seo_urls "${web_origin}" "${SUPPORT_EMAIL:-}" "${SEO_SOURCE_ORIGIN:-}" "${SEO_SOURCE_EMAIL:-}"
    fi
    if [[ -f "${firebase_script}" ]]; then
      local firebase_args=(--dist-dir "${SUBMODULE_DIR}/dist" --env-file "${ENV_FILE}")
      [[ -n "${web_origin}" ]] && firebase_args+=(--web-origin "${web_origin}")
      log_info "Configuring Firebase Web settings in ${SUBMODULE_DIR}/dist..."
      python3 "${firebase_script}" "${firebase_args[@]}"
    fi
    if [[ "${SKIP_ADS}" != "true" && -f "${ads_script}" ]]; then
      log_info "Provisioning web AdSense configuration into ${SUBMODULE_DIR}/dist..."
      python3 "${ads_script}" --dist-dir "${SUBMODULE_DIR}/dist" "${ads_args[@]}"
    fi

    # Refresh staging dir with final dist/ for k8s-ctl Docker build
    python3 "${render_script}" "${render_args[@]}" --copy-dist >/dev/null
  fi

  if [[ "${BUILD_ONLY}" == "true" ]]; then
    log_info "Build-only preparation complete: ${SUBMODULE_DIR}/dist"
    exit 0
  fi

  local deploy_args=("${staging_dir}" --build --namespace "${k8s_namespace}" --no-tunnel)
  if [[ -n "${k8s_dns_env_resolved}" ]]; then
    deploy_args+=(--env-file "${k8s_dns_env_resolved}")
  fi

  local expose_args=()
  if [[ "${enable_tunnel}" == "true" && -n "${web_hostname}" ]]; then
    expose_args=("${helm_release}" "${web_hostname}" -n "${k8s_namespace}")
    if [[ -n "${k8s_dns_env_resolved}" ]]; then
      expose_args+=(--env-file "${k8s_dns_env_resolved}")
    fi
  fi

  if [[ "${DRY_RUN}" == "true" ]]; then
    local dry_build_dir
    dry_build_dir="$(resolve_web_build_dir "${project_dir}" "${RESOLVED_APP_FRAMEWORK}" "${WEB_BUILD_DIR:-}")"
    log_info "Resolved Configuration:"
    log_info "  Project Dir : ${project_dir:-<unset>}"
    log_info "  Framework   : ${RESOLVED_APP_FRAMEWORK}"
    log_info "  Build Dir   : ${dry_build_dir}"
    if [[ "${RESOLVED_APP_FRAMEWORK}" != "flutter" ]]; then
      log_info "  Build Cmd   : ${js_build_cmd:-<unset>}"
    fi
    log_info "  App Name    : ${RESOLVED_APP_NAME}"
    log_info "  Description : ${RESOLVED_APP_DESCRIPTION}"
    log_info "  Image Repo  : ${RESOLVED_IMAGE_REPOSITORY} (${RESOLVED_APP_VERSION})"
    log_info "  Web Version : ${target_web_version}"
    log_info "  Helm Release: ${helm_release}"
    log_info "  Namespace   : ${k8s_namespace}"
    log_info "  Staging Dir : ${staging_dir}"
    log_info "  Version File: ${version_file}"
    log_info "  k8s-ctl     : ${k8s_ctl}"
    log_info "  WEB_URL     : ${web_url:-<unset>}"
    log_info "  Hostname    : ${web_hostname:-<unset>}"
    log_info "  Base Href   : ${base_href}"
    log_info "  Tunnel      : ${enable_tunnel}"
    if command -v helm >/dev/null 2>&1; then
      helm lint "${staging_dir}/chart"
    fi
    if [[ -f "${firebase_script}" ]]; then
      local firebase_dry_args=(--dry-run --env-file "${ENV_FILE}")
      [[ -n "${web_origin}" ]] && firebase_dry_args+=(--web-origin "${web_origin}")
      python3 "${firebase_script}" "${firebase_dry_args[@]}"
    fi
    if [[ "${SKIP_ADS}" != "true" && -f "${ads_script}" ]]; then
      python3 "${ads_script}" --dry-run "${ads_args[@]}"
    fi
    log_info "[dry-run] Would run: ${k8s_ctl} deploy ${deploy_args[*]}"
    if [[ ${#expose_args[@]} -gt 0 ]]; then
      log_info "[dry-run] Would run: ${k8s_ctl} expose ${expose_args[*]}"
    fi
    exit 0
  fi

  _SYNC_VERSION_SRC="${version_file}"
  _SYNC_VERSION_CTX="${staging_dir}/VERSION"
  sync_back_version() {
    if [[ -n "${_SYNC_VERSION_CTX:-}" && -f "${_SYNC_VERSION_CTX}" ]]; then
      mkdir -p "$(dirname "${_SYNC_VERSION_SRC}")"
      cp "${_SYNC_VERSION_CTX}" "${_SYNC_VERSION_SRC}"
      rm -f "${_SYNC_VERSION_CTX}"
    fi
  }
  trap sync_back_version EXIT

  if [[ -f "${version_file}" ]]; then
    cp "${version_file}" "${_SYNC_VERSION_CTX}"
  fi

  log_info "Publishing ${RESOLVED_APP_NAME} (${RESOLVED_IMAGE_REPOSITORY}) to Kubernetes via ${k8s_ctl}..."
  "${k8s_ctl}" deploy "${deploy_args[@]}"
  sync_back_version
  trap - EXIT
  if [[ ${#expose_args[@]} -gt 0 ]]; then
    log_info "Exposing Service ${helm_release} in namespace '${k8s_namespace}' via Cloudflare Tunnel..."
    exec "${k8s_ctl}" expose "${expose_args[@]}"
  fi
}

main "$@"
