#!/usr/bin/env bash
# ==============================================================================
# WordLearn Web Release & Kubernetes Publish Script
# Uses `.env` (or CLI overrides) and delegates build/Helm/Cloudflare Tunnel
# rollout to `k8s-ctl` from the sibling k8s platform repository.
# ==============================================================================

set -euo pipefail

SUBMODULE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

ENV_FILE="${SUBMODULE_DIR}/.env"
CLI_URL=""
CLI_K8S_DIR=""
CLI_NAMESPACE=""
CLI_BASE_HREF=""
SKIP_FLUTTER_BUILD=false
BUILD_ONLY=false
DISABLE_TUNNEL=false
DRY_RUN=false
UNDEPLOY=false

show_usage() {
  cat << EOF
Usage: $(basename "$0") [options]

Build WordLearn for Web, prepare ./dist, rewrite SEO canonical URLs to match
WEB_URL, and publish to Kubernetes via k8s-ctl (Helm + Cloudflare Tunnel).

Options:
  --env-file <path>      Path to .env file (default: ./deploy/web/.env or ./.env)
  --url, --hostname <u>  Override WEB_URL (e.g. https://wordlearn.yourdomain.com)
  --k8s-dir <dir>        Override k8s repo path containing bin/k8s-ctl
  -n, --namespace <ns>   Override target Kubernetes namespace (default: wordlearn-web)
  --base-href <path>     Override Flutter --base-href (default: /)
  --skip-flutter-build   Reuse existing <flutter>/build/web without running flutter build
  --build-only           Prepare ./dist only; do not invoke k8s-ctl deploy
  --no-tunnel            Deploy without Cloudflare Tunnel exposure (ClusterIP only)
  --dry-run              Validate config/Helm chart and print resolved deploy command
  --undeploy             Tear down Helm release and Cloudflare Tunnel route via k8s-ctl
  -h, --help             Show this help message

Examples:
  cp .env.example .env && \$EDITOR .env
  ./publish.sh --dry-run
  ./publish.sh --url https://wordlearn.yourdomain.com
  ./publish.sh --skip-flutter-build --build-only --url https://wordlearn.example.com
  ./publish.sh --undeploy
EOF
}

log_info() { echo "[wordlearn-web] $*"; }
log_err() { echo "[wordlearn-web] ERROR: $*" >&2; }

parse_args() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --env-file)
        ENV_FILE="$2"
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
      --skip-flutter-build)
        SKIP_FLUTTER_BUILD=true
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

resolve_flutter_dir() {
  local configured="${FLUTTER_PROJECT_DIR:-}"
  local cand
  if [[ -n "${configured}" ]]; then
    cand="$(resolve_path_candidate "${configured}" "${SUBMODULE_DIR}" "${PWD}" || true)"
    if [[ -n "${cand}" && -f "${cand}/pubspec.yaml" ]]; then
      echo "${cand}"
      return 0
    fi
  fi
  for cand in \
    "${SUBMODULE_DIR}/../.." \
    "${SUBMODULE_DIR}/.." \
    "${PWD}" \
    "${PWD}/flutter"; do
    if [[ -f "${cand}/pubspec.yaml" ]]; then
      (cd "${cand}" && pwd)
      return 0
    fi
  done
  return 1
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

sync_dist_from_flutter() {
  local build_web_dir="$1"
  local dist_dir="${SUBMODULE_DIR}/dist"

  if [[ ! -d "${build_web_dir}" || ! -f "${build_web_dir}/index.html" ]]; then
    log_err "Flutter web build output not found at ${build_web_dir}. Run without --skip-flutter-build first."
    exit 1
  fi

  mkdir -p "${dist_dir}"
  if command -v rsync >/dev/null 2>&1; then
    rsync -a --delete --exclude 'assets/assets/dictionary.db' "${build_web_dir}/" "${dist_dir}/"
  else
    rm -rf "${dist_dir}"
    mkdir -p "${dist_dir}"
    cp -a "${build_web_dir}/." "${dist_dir}/"
    rm -f "${dist_dir}/assets/assets/dictionary.db"
  fi
  rm -f "${dist_dir}/assets/assets/dictionary.db"
}

rewrite_seo_urls() {
  local dist_dir="${SUBMODULE_DIR}/dist"
  local target_origin="$1"
  [[ -z "${target_origin}" ]] && return 0

  python3 -c '
import os, sys

dist_dir = sys.argv[1]
origin = sys.argv[2].rstrip("/")
old_origin = "https://word-le-earn.web.app"

for rel in ("index.html", "sitemap.xml", "robots.txt"):
    path = os.path.join(dist_dir, rel)
    if not os.path.isfile(path):
        continue
    with open(path, "r", encoding="utf-8") as f:
        content = f.read()
    updated = content.replace(old_origin, origin)
    if updated != content:
        with open(path, "w", encoding="utf-8") as f:
            f.write(updated)
' "${dist_dir}" "${target_origin}"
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
  local k8s_namespace="${CLI_NAMESPACE:-${K8S_NAMESPACE:-wordlearn-web}}"
  local enable_tunnel="${ENABLE_TUNNEL:-true}"
  [[ "${DISABLE_TUNNEL}" == "true" ]] && enable_tunnel="false"

  local parsed web_hostname web_origin base_href
  parsed="$(parse_web_url "${web_url}" "${effective_base_href}")"
  IFS='|' read -r web_hostname web_origin base_href <<< "${parsed}"
  base_href="${base_href:-/}"

  local flutter_dir=""
  flutter_dir="$(resolve_flutter_dir || true)"

  local k8s_dir="" k8s_ctl=""
  if [[ "${BUILD_ONLY}" != "true" ]]; then
    if ! k8s_dir="$(resolve_k8s_dir "${flutter_dir}")"; then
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

  if [[ "${UNDEPLOY}" == "true" ]]; then
    local undeploy_args=("${SUBMODULE_DIR}" --namespace "${k8s_namespace}")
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
    log_info "Undeploying ${k8s_namespace} via ${k8s_ctl}..."
    exec "${k8s_ctl}" undeploy "${undeploy_args[@]}"
  fi

  if [[ "${BUILD_ONLY}" != "true" && "${DRY_RUN}" != "true" && "${enable_tunnel}" == "true" ]]; then
    if [[ -z "${web_hostname}" || "${web_hostname}" == *.example.com || "${web_hostname}" == "example.com" ]]; then
      log_err "Set a real WEB_URL (not '${web_hostname:-empty}') in ${ENV_FILE} or pass --url <url>."
      exit 1
    fi
  fi

  if [[ -z "${flutter_dir}" ]]; then
    log_err "Could not locate Flutter project directory (pubspec.yaml). Set FLUTTER_PROJECT_DIR in .env."
    exit 1
  fi

  if [[ "${DRY_RUN}" != "true" ]]; then
    if [[ "${SKIP_FLUTTER_BUILD}" != "true" ]]; then
      if ! command -v flutter >/dev/null 2>&1; then
        log_err "flutter command not found on PATH."
        exit 1
      fi
      log_info "Building Flutter web release in ${flutter_dir} (--base-href ${base_href})..."
      (cd "${flutter_dir}" && flutter build web --release --base-href "${base_href}")
    else
      log_info "Skipping Flutter build (--skip-flutter-build); reusing ${flutter_dir}/build/web"
    fi

    log_info "Syncing web artifacts into ${SUBMODULE_DIR}/dist (excluding native dictionary.db)..."
    sync_dist_from_flutter "${flutter_dir}/build/web"
    if [[ -n "${web_origin}" ]]; then
      log_info "Rewriting SEO canonical/sitemap URLs to ${web_origin}..."
      rewrite_seo_urls "${web_origin}"
    fi
  fi

  if [[ "${BUILD_ONLY}" == "true" ]]; then
    log_info "Build-only preparation complete: ${SUBMODULE_DIR}/dist"
    exit 0
  fi

  local deploy_args=("${SUBMODULE_DIR}" --build --namespace "${k8s_namespace}")
  if [[ "${enable_tunnel}" == "true" && -n "${web_hostname}" ]]; then
    deploy_args+=(--tunnel --hostname "${web_hostname}")
  else
    deploy_args+=(--no-tunnel)
  fi
  if [[ -n "${k8s_dns_env_resolved}" ]]; then
    deploy_args+=(--env-file "${k8s_dns_env_resolved}")
  fi

  if [[ "${DRY_RUN}" == "true" ]]; then
    log_info "Resolved Configuration:"
    log_info "  Flutter Dir : ${flutter_dir}"
    log_info "  Submodule   : ${SUBMODULE_DIR}"
    log_info "  k8s-ctl     : ${k8s_ctl}"
    log_info "  Namespace   : ${k8s_namespace}"
    log_info "  WEB_URL     : ${web_url:-<unset>}"
    log_info "  Hostname    : ${web_hostname:-<unset>}"
    log_info "  Base Href   : ${base_href}"
    log_info "  Tunnel      : ${enable_tunnel}"
    if command -v helm >/dev/null 2>&1; then
      helm lint "${SUBMODULE_DIR}/chart"
    fi
    log_info "[dry-run] Would run: ${k8s_ctl} deploy ${deploy_args[*]}"
    exit 0
  fi

  log_info "Publishing WordLearn Web to Kubernetes via ${k8s_ctl}..."
  exec "${k8s_ctl}" deploy "${deploy_args[@]}"
}

main "$@"
