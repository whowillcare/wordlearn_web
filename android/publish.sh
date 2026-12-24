#!/usr/bin/env bash
# ==============================================================================
# Generic Android Release & Google Play Console Publish Script
# Supports Flutter, React Native (bare), and Expo projects.
# Loads `.env` (or CLI overrides), auto-detects the target project, framework &
# applicationId, bumps version, runs checks & signed AAB build, and uploads to
# Google Play Console via play_publish.py.
# ==============================================================================

set -euo pipefail

DEPLOY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT=""

ENV_FILE="${DEPLOY_DIR}/.env"
CLI_PROJECT_DIR=""
CLI_FRAMEWORK=""
CLI_METADATA_DIR=""
CLI_PRODUCTS_FILE=""
CLI_TRACK=""
CLI_STATUS=""
CLI_BUMP=""
CLI_SYNC_METADATA=""
CLI_SYNC_IMAGES=""
CLI_GENERATE_SCREENSHOTS=""
CLI_SYNC_PRODUCTS=""
PRODUCTS_ONLY=false
SKIP_TESTS=false
SKIP_BUILD=false
SKIP_ADMOB=false
STRICT_ADMOB=false
CLI_DEPLOY_FIREBASE_RULES=""
BUILD_ONLY=false
VALIDATE_ONLY=false
DRY_RUN=false
DOCTOR=false
SETUP=false

show_usage() {
  cat << EOF
Usage: $(basename "$0") [options]

Build a signed Android App Bundle (.aab) from a Flutter, React Native, or Expo
project and publish it to Google Play Console.

Options:
  --env-file <path>      Path to .env file (default: deploy/android/.env)
  --project-dir <dir>    Target project root (pubspec.yaml or package.json)
  --framework <fw>       Override framework: auto | flutter | react-native | expo
  --metadata-dir <dir>   Play Store metadata dir (default: <project>/store_metadata/google_play)
  --products-file <path> Managed IAP catalog JSON (default: <project>/store_metadata/google_play/products.json)
  --track <track>        Play track: internal | alpha | beta | production
  --status <status>      Release status: draft | completed | halted | inProgress
  --bump <type>          Version bump: build | patch | minor | major | none
  --sync-metadata        Upload localized listings from --metadata-dir
  --skip-images          Skip uploading Play Store icon/featureGraphic/screenshots
  --generate-screenshots Run <project>/tool/generate_store_screenshots.sh before upload
  --sync-products        Create/sync IAP SKUs from --products-file in Play Console
  --products-only        Only sync Play Console IAP SKUs without building/uploading AAB
  --skip-admob           Skip AdMob API resolution & build-time AdMob defines
  --strict-admob         Fail build if AdMob API lookup/create returns an error
  --deploy-firebase-rules Deploy firestore.rules via firebase CLI
  --skip-tests           Skip analyze/unit tests before build
  --skip-build           Reuse existing release .aab without building
  --skip-flutter-build   Legacy alias for --skip-build
  --build-only           Build signed AAB only; do not upload to Play Console
  --validate-only        Upload to Play Console edit and run :validate without committing
  --dry-run              Validate config/signing setup and print resolved release plan
  --doctor               Run 8-point build-to-publish readiness audit (via setup_wizard.py)
  --setup                Run guided end-to-end onboarding wizard (via setup_wizard.py)
  -h, --help             Show this help message

Examples:
  ./deploy/android/publish.sh --doctor
  ./deploy/android/publish.sh --setup
  cp deploy/android/.env.example deploy/android/.env && \$EDITOR deploy/android/.env
  ./deploy/android/publish.sh --dry-run
  ./deploy/android/publish.sh --framework react-native --project-dir ../my-rn-app --dry-run
  ./deploy/android/publish.sh --build-only --bump none
  ./deploy/android/publish.sh --products-only
  ./deploy/android/publish.sh --track internal --status draft --sync-products
  ./deploy/android/publish.sh --track production --status inProgress
EOF
}

log_info() { echo "[android-publish] $*"; }
log_err() { echo "[android-publish] ERROR: $*" >&2; }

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
      --metadata-dir)
        CLI_METADATA_DIR="$2"
        shift 2
        ;;
      --products-file)
        CLI_PRODUCTS_FILE="$2"
        shift 2
        ;;
      --track)
        CLI_TRACK="$2"
        shift 2
        ;;
      --status)
        CLI_STATUS="$2"
        shift 2
        ;;
      --bump)
        CLI_BUMP="$2"
        shift 2
        ;;
      --sync-metadata)
        CLI_SYNC_METADATA="true"
        shift
        ;;
      --skip-images)
        CLI_SYNC_IMAGES="false"
        shift
        ;;
      --generate-screenshots)
        CLI_GENERATE_SCREENSHOTS="true"
        shift
        ;;
      --sync-products)
        CLI_SYNC_PRODUCTS="true"
        shift
        ;;
      --products-only)
        PRODUCTS_ONLY=true
        shift
        ;;
      --skip-admob)
        SKIP_ADMOB=true
        shift
        ;;
      --strict-admob)
        STRICT_ADMOB=true
        shift
        ;;
      --deploy-firebase-rules)
        CLI_DEPLOY_FIREBASE_RULES="true"
        shift
        ;;
      --skip-tests)
        SKIP_TESTS=true
        shift
        ;;
      --skip-build|--skip-flutter-build)
        SKIP_BUILD=true
        shift
        ;;
      --build-only)
        BUILD_ONLY=true
        shift
        ;;
      --validate-only)
        VALIDATE_ONLY=true
        shift
        ;;
      --dry-run)
        DRY_RUN=true
        shift
        ;;
      --doctor)
        DOCTOR=true
        shift
        ;;
      --setup)
        SETUP=true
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

resolve_java_home() {
  local configured="${JAVA_HOME:-}"
  if [[ -n "${configured}" && -x "${configured}/bin/java" ]]; then
    echo "${configured}"
    return 0
  fi
  for cand in \
    /usr/lib/jvm/java-21-openjdk-amd64 \
    /usr/lib/jvm/java-17-openjdk-amd64 \
    /usr/lib/jvm/default-java; do
    if [[ -x "${cand}/bin/java" ]]; then
      echo "${cand}"
      return 0
    fi
  done
  return 1
}

resolve_project_root() {
  local configured="${CLI_PROJECT_DIR:-${PROJECT_DIR:-${FLUTTER_PROJECT_DIR:-}}}"
  local cand
  if [[ -n "${configured}" ]]; then
    if [[ -f "${configured}/pubspec.yaml" || -f "${configured}/package.json" ]]; then
      (cd "${configured}" && pwd)
      return 0
    fi
    if [[ -f "${DEPLOY_DIR}/${configured}/pubspec.yaml" || -f "${DEPLOY_DIR}/${configured}/package.json" ]]; then
      (cd "${DEPLOY_DIR}/${configured}" && pwd)
      return 0
    fi
    log_err "Configured project dir does not contain pubspec.yaml or package.json: ${configured}"
    return 1
  fi

  for cand in \
    "${DEPLOY_DIR}/../.." \
    "${DEPLOY_DIR}/.." \
    "${PWD}"; do
    if [[ -f "${cand}/pubspec.yaml" ]]; then
      (cd "${cand}" && pwd)
      return 0
    fi
    if [[ -f "${cand}/package.json" && ( -d "${cand}/android" || -f "${cand}/app.json" ) ]]; then
      (cd "${cand}" && pwd)
      return 0
    fi
  done
  return 1
}

resolve_path() {
  local raw="$1"
  [[ -z "${raw}" ]] && return 1
  if [[ -e "${raw}" ]]; then
    realpath "${raw}"
    return 0
  fi
  if [[ -n "${PROJECT_ROOT}" && -e "${PROJECT_ROOT}/${raw}" ]]; then
    realpath "${PROJECT_ROOT}/${raw}"
    return 0
  fi
  if [[ -e "${DEPLOY_DIR}/${raw}" ]]; then
    realpath "${DEPLOY_DIR}/${raw}"
    return 0
  fi
  return 1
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

  if ! PROJECT_ROOT="$(resolve_project_root)"; then
    log_err "Could not locate project root containing pubspec.yaml or package.json. Pass --project-dir or set PROJECT_DIR in .env."
    exit 1
  fi

  local effective_framework="${CLI_FRAMEWORK:-${APP_FRAMEWORK:-auto}}"
  local wizard_script="${DEPLOY_DIR}/scripts/setup_wizard.py"
  if [[ "${DOCTOR}" == "true" ]]; then
    exec python3 "${wizard_script}" doctor \
      --project-dir "${PROJECT_ROOT}" \
      --framework "${effective_framework}" \
      --env-file "${ENV_FILE}"
  fi
  if [[ "${SETUP}" == "true" ]]; then
    exec python3 "${wizard_script}" run \
      --project-dir "${PROJECT_ROOT}" \
      --framework "${effective_framework}" \
      --env-file "${ENV_FILE}"
  fi

  local project_helper="${DEPLOY_DIR}/scripts/android_project.py"
  local RESOLVED_APP_FRAMEWORK="" RESOLVED_PACKAGE_NAME="" RESOLVED_AAB_PATH=""
  local RESOLVED_HAS_ANDROID_DIR="false" RESOLVED_HAS_NPM_TEST="false"
  eval "$(python3 "${project_helper}" detect --project-dir "${PROJECT_ROOT}" --framework "${effective_framework}" --shell-exports)"

  local pkg_name="${PLAY_PACKAGE_NAME:-${RESOLVED_PACKAGE_NAME}}"
  if [[ -z "${pkg_name}" ]]; then
    log_err "Could not determine applicationId from android/app/build.gradle(.kts) or app.json. Set PLAY_PACKAGE_NAME in .env."
    exit 1
  fi
  local track="${CLI_TRACK:-${PLAY_TRACK:-internal}}"
  local status="${CLI_STATUS:-${PLAY_RELEASE_STATUS:-draft}}"
  local user_fraction="${PLAY_USER_FRACTION:-}"
  local bump="${CLI_BUMP:-${VERSION_BUMP:-build}}"
  local sync_meta="${CLI_SYNC_METADATA:-${PLAY_SYNC_METADATA:-false}}"
  local sync_images="${CLI_SYNC_IMAGES:-${PLAY_SYNC_IMAGES:-true}}"
  local generate_screenshots="${CLI_GENERATE_SCREENSHOTS:-${PLAY_GENERATE_SCREENSHOTS:-false}}"
  local contact_email="${PLAY_CONTACT_EMAIL:-}"
  local contact_website="${PLAY_CONTACT_WEBSITE:-}"
  local sync_products="${CLI_SYNC_PRODUCTS:-${PLAY_SYNC_PRODUCTS:-false}}"
  local update_existing_products="${PLAY_UPDATE_EXISTING_PRODUCTS:-false}"
  local metadata_raw="${CLI_METADATA_DIR:-${PLAY_METADATA_DIR:-store_metadata/google_play}}"
  local metadata_dir=""
  if metadata_dir="$(resolve_path "${metadata_raw}" || true)"; then
    :
  else
    metadata_dir="${PROJECT_ROOT}/${metadata_raw}"
  fi
  local products_raw="${CLI_PRODUCTS_FILE:-${PLAY_PRODUCTS_FILE:-store_metadata/google_play/products.json}}"
  local products_file=""
  if products_file="$(resolve_path "${products_raw}" || true)"; then
    :
  fi
  local run_tests="${RUN_TESTS:-true}"
  local obfuscate="${OBFUSCATE_DART:-false}"
  local aab_path="${ANDROID_AAB_PATH:-${RESOLVED_AAB_PATH}}"
  local admob_script="${DEPLOY_DIR}/scripts/ensure_admob.py"

  if resolved_java="$(resolve_java_home)"; then
    export JAVA_HOME="${resolved_java}"
  fi

  local release_notes="${PLAY_RELEASE_NOTES:-}"
  if [[ -n "${PLAY_RELEASE_NOTES_FILE:-}" ]]; then
    local notes_file
    if notes_file="$(resolve_path "${PLAY_RELEASE_NOTES_FILE}")"; then
      release_notes="$(cat "${notes_file}")"
    else
      log_err "PLAY_RELEASE_NOTES_FILE not found: ${PLAY_RELEASE_NOTES_FILE}"
      exit 1
    fi
  fi

  local sa_path=""
  if [[ -n "${PLAY_SERVICE_ACCOUNT_JSON:-}" ]]; then
    sa_path="$(resolve_path "${PLAY_SERVICE_ACCOUNT_JSON}" || true)"
  fi

  local oauth_json=""
  if [[ -n "${GOOGLE_OAUTH_CLIENT_JSON:-}" ]]; then
    oauth_json="$(resolve_path "${GOOGLE_OAUTH_CLIENT_JSON}" || true)"
  fi
  local oauth_refresh="${GOOGLE_OAUTH_REFRESH_TOKEN:-}"
  local deploy_rules="${CLI_DEPLOY_FIREBASE_RULES:-${FIREBASE_DEPLOY_RULES:-false}}"
  local firebase_project="${FIREBASE_PROJECT_ID:-}"
  if [[ -z "${firebase_project}" && -f "${PROJECT_ROOT}/.firebaserc" ]]; then
    firebase_project="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print((d.get("projects") or {}).get("default",""))' "${PROJECT_ROOT}/.firebaserc" 2>/dev/null || true)"
  fi

  local auth_label="<not configured>"
  if [[ -n "${sa_path}" ]]; then
    auth_label="service_account (${sa_path})"
  elif [[ -n "${oauth_json}" && -n "${oauth_refresh}" ]]; then
    auth_label="oauth_client (${oauth_json})"
  fi

  local props_file
  props_file="$(python3 "${project_helper}" verify-signing --project-dir "${PROJECT_ROOT}" --framework "${RESOLVED_APP_FRAMEWORK}" --props-override "${ANDROID_KEYSTORE_PROPERTIES:-}")"

  local ver_info full_ver ver_name ver_code
  ver_info="$(python3 "${project_helper}" read-version --project-dir "${PROJECT_ROOT}" --framework "${RESOLVED_APP_FRAMEWORK}")"
  IFS='|' read -r full_ver ver_name ver_code <<< "${ver_info}"

  local resolved_test_label="<skip (no npm test script)>"
  if [[ -n "${ANDROID_TEST_CMD:-}" ]]; then
    resolved_test_label="${ANDROID_TEST_CMD}"
  elif [[ "${RESOLVED_APP_FRAMEWORK}" == "flutter" ]]; then
    resolved_test_label="flutter analyze --no-fatal-infos && flutter test"
  elif [[ "${RESOLVED_HAS_NPM_TEST}" == "true" ]]; then
    resolved_test_label="npm test -- --watchAll=false"
  fi

  local resolved_build_label=""
  if [[ -n "${ANDROID_BUILD_CMD:-}" ]]; then
    resolved_build_label="${ANDROID_BUILD_CMD}"
  elif [[ "${RESOLVED_APP_FRAMEWORK}" == "flutter" ]]; then
    resolved_build_label="flutter build appbundle --release"
  else
    resolved_build_label="(cd android && ./gradlew bundleRelease)"
  fi

  if [[ "${DRY_RUN}" == "true" ]]; then
    log_info "Resolved Android Play Release Configuration:"
    log_info "  Project Root  : ${PROJECT_ROOT}"
    log_info "  Framework     : ${RESOLVED_APP_FRAMEWORK}"
    log_info "  JAVA_HOME     : ${JAVA_HOME:-<unset>}"
    log_info "  Package Name  : ${pkg_name}"
    log_info "  Current Ver   : ${full_ver} (bump: ${bump})"
    log_info "  Keystore Cfg  : ${props_file}"
    log_info "  Test Cmd      : ${resolved_test_label}"
    log_info "  Build Cmd     : ${resolved_build_label}"
    log_info "  Track         : ${track} (status: ${status})"
    log_info "  Sync Metadata : ${sync_meta} (${metadata_dir})"
    log_info "  Sync Images   : ${sync_images} (auto-gen: ${generate_screenshots})"
    log_info "  Contact Web   : ${contact_website:-<unset>}"
    log_info "  Sync Products : ${sync_products} (${products_file:-<missing>})"
    log_info "  Products Only : ${PRODUCTS_ONLY}"
    log_info "  Play Auth     : ${auth_label}"
    log_info "  Firebase Proj : ${firebase_project:-<unset>} (deploy rules: ${deploy_rules})"
    log_info "  Build Target  : ${aab_path}"
    if [[ "${SKIP_ADMOB}" != "true" && -f "${admob_script}" ]]; then
      local admob_dry_args=(--env-file "${ENV_FILE}" --dry-run)
      [[ "${STRICT_ADMOB}" == "true" ]] && admob_dry_args+=(--strict)
      python3 "${admob_script}" "${admob_dry_args[@]}"
    fi
    log_info "[dry-run] Ready."
    exit 0
  fi

  if [[ "${BUILD_ONLY}" != "true" && -z "${sa_path}" && ( -z "${oauth_json}" || -z "${oauth_refresh}" ) ]]; then
    log_err "Missing Play credentials. Run 'python3 deploy/android/scripts/google_oauth_setup.py --client-json <client_secret.json>' or set PLAY_SERVICE_ACCOUNT_JSON, or pass --build-only."
    exit 1
  fi

  local play_auth_args=()
  if [[ -n "${sa_path}" ]]; then
    play_auth_args+=(--service-account "${sa_path}")
  else
    play_auth_args+=(--oauth-client-json "${oauth_json}" --oauth-refresh-token "${oauth_refresh}")
  fi

  if [[ "${PRODUCTS_ONLY}" == "true" ]]; then
    if [[ -z "${products_file}" || ! -f "${products_file}" ]]; then
      log_err "PLAY_PRODUCTS_FILE not found: ${products_raw}"
      exit 1
    fi
    local prod_args=(
      --package-name "${pkg_name}"
      "${play_auth_args[@]}"
      --products-file "${products_file}"
      --products-only
    )
    [[ "${update_existing_products}" == "true" ]] && prod_args+=(--update-existing-products)
    log_info "Syncing Play Console IAP SKUs for ${pkg_name}..."
    exec python3 "${DEPLOY_DIR}/scripts/play_publish.py" "${prod_args[@]}"
  fi

  if [[ "${deploy_rules}" == "true" ]]; then
    if ! command -v firebase >/dev/null 2>&1; then
      log_err "firebase CLI not found on PATH; cannot deploy firestore.rules."
      exit 1
    fi
    log_info "Deploying firestore.rules to Firebase project '${firebase_project:-default}'..."
    (cd "${PROJECT_ROOT}" && firebase deploy --only firestore:rules ${firebase_project:+--project "${firebase_project}"})
  fi

  if [[ "${SKIP_ADMOB}" != "true" && -f "${admob_script}" ]]; then
    local admob_env_out
    admob_env_out="$(mktemp)"
    local admob_args=(--env-file "${ENV_FILE}" --write-env-out "${admob_env_out}")
    [[ "${STRICT_ADMOB}" == "true" ]] && admob_args+=(--strict)
    python3 "${admob_script}" "${admob_args[@]}"
    # shellcheck disable=SC1090
    source "${admob_env_out}"
    rm -f "${admob_env_out}"
  fi

  if [[ -n "${ADMOB_ANDROID_APP_ID:-}" ]]; then
    export ORG_GRADLE_PROJECT_ADMOB_ANDROID_APP_ID="${ADMOB_ANDROID_APP_ID}"
  fi

  if [[ "${SKIP_TESTS}" != "true" && "${run_tests}" == "true" ]]; then
    if [[ -n "${ANDROID_TEST_CMD:-}" ]]; then
      log_info "Running Android tests: ${ANDROID_TEST_CMD}"
      (cd "${PROJECT_ROOT}" && bash -c "${ANDROID_TEST_CMD}")
    elif [[ "${RESOLVED_APP_FRAMEWORK}" == "flutter" ]]; then
      log_info "Running static analysis and Flutter unit/widget tests..."
      (cd "${PROJECT_ROOT}" && flutter analyze --no-fatal-infos && flutter test)
    elif [[ "${RESOLVED_HAS_NPM_TEST}" == "true" ]]; then
      log_info "Running React Native/Expo tests (npm test -- --watchAll=false)..."
      (cd "${PROJECT_ROOT}" && npm test -- --watchAll=false)
    else
      log_info "No test script configured for ${RESOLVED_APP_FRAMEWORK}; skipping tests."
    fi
  fi

  if [[ "${SKIP_BUILD}" != "true" ]]; then
    if [[ "${bump}" != "none" ]]; then
      local bumped
      bumped="$(python3 "${project_helper}" bump-version --project-dir "${PROJECT_ROOT}" --framework "${RESOLVED_APP_FRAMEWORK}" --bump "${bump}")"
      log_info "Bumped ${RESOLVED_APP_FRAMEWORK} version from ${full_ver} to ${bumped}"
      ver_info="$(python3 "${project_helper}" read-version --project-dir "${PROJECT_ROOT}" --framework "${RESOLVED_APP_FRAMEWORK}")"
      IFS='|' read -r full_ver ver_name ver_code <<< "${ver_info}"
      if [[ "${RESOLVED_APP_FRAMEWORK}" == "flutter" ]]; then
        log_info "Refreshing packages after pubspec.yaml update..."
        (cd "${PROJECT_ROOT}" && flutter pub get >/dev/null)
      fi
    fi

    if [[ -n "${ANDROID_BUILD_CMD:-}" ]]; then
      log_info "Building signed release App Bundle (${full_ver}) via custom ANDROID_BUILD_CMD..."
      (
        cd "${PROJECT_ROOT}"
        if [[ "${SKIP_ADMOB}" != "true" ]]; then
          for var_name in ADMOB_ANDROID_APP_ID ADMOB_ANDROID_BANNER_UNIT_ID ADMOB_ANDROID_INTERSTITIAL_UNIT_ID ADMOB_ANDROID_REWARDED_UNIT_ID; do
            var_val="${!var_name:-}"
            if [[ -n "${var_val}" ]]; then
              export "${var_name}=${var_val}"
              export "EXPO_PUBLIC_${var_name}=${var_val}"
            fi
          done
        fi
        bash -c "${ANDROID_BUILD_CMD}"
      )
    elif [[ "${RESOLVED_APP_FRAMEWORK}" == "flutter" ]]; then
      local build_args=(build appbundle --release --build-name "${ver_name}" --build-number "${ver_code}")
      if [[ "${SKIP_ADMOB}" != "true" ]]; then
        [[ -n "${ADMOB_ANDROID_BANNER_UNIT_ID:-}" ]] && build_args+=(--dart-define="ADMOB_ANDROID_BANNER_UNIT_ID=${ADMOB_ANDROID_BANNER_UNIT_ID}")
        [[ -n "${ADMOB_ANDROID_INTERSTITIAL_UNIT_ID:-}" ]] && build_args+=(--dart-define="ADMOB_ANDROID_INTERSTITIAL_UNIT_ID=${ADMOB_ANDROID_INTERSTITIAL_UNIT_ID}")
        [[ -n "${ADMOB_ANDROID_REWARDED_UNIT_ID:-}" ]] && build_args+=(--dart-define="ADMOB_ANDROID_REWARDED_UNIT_ID=${ADMOB_ANDROID_REWARDED_UNIT_ID}")
      fi
      if [[ "${obfuscate}" == "true" ]]; then
        build_args+=(--obfuscate "--split-debug-info=${PROJECT_ROOT}/build/app/outputs/symbols")
      fi
      log_info "Building signed release App Bundle (${full_ver})..."
      (cd "${PROJECT_ROOT}" && flutter "${build_args[@]}")
    else
      if [[ "${RESOLVED_HAS_ANDROID_DIR}" != "true" ]]; then
        log_err "android/ directory not found in ${PROJECT_ROOT}. For Expo managed apps, run 'npx expo prebuild --platform android' first or set ANDROID_BUILD_CMD (e.g. EAS local build)."
        exit 1
      fi
      log_info "Building signed ${RESOLVED_APP_FRAMEWORK} App Bundle (${full_ver}) via Gradle..."
      (
        cd "${PROJECT_ROOT}/android"
        if [[ "${SKIP_ADMOB}" != "true" ]]; then
          for var_name in ADMOB_ANDROID_APP_ID ADMOB_ANDROID_BANNER_UNIT_ID ADMOB_ANDROID_INTERSTITIAL_UNIT_ID ADMOB_ANDROID_REWARDED_UNIT_ID; do
            var_val="${!var_name:-}"
            if [[ -n "${var_val}" ]]; then
              export "${var_name}=${var_val}"
              export "EXPO_PUBLIC_${var_name}=${var_val}"
            fi
          done
        fi
        if [[ -x "./gradlew" ]]; then
          ./gradlew bundleRelease
        else
          bash ./gradlew bundleRelease
        fi
      )
    fi
  else
    log_info "Skipping build (--skip-build); reusing ${aab_path}"
  fi

  if [[ ! -f "${aab_path}" ]]; then
    log_err "Expected App Bundle not found: ${aab_path}"
    exit 1
  fi
  log_info "Release AAB ready: ${aab_path}"

  if [[ "${BUILD_ONLY}" == "true" ]]; then
    log_info "Build-only finished cleanly."
    exit 0
  fi

  local screenshot_script="${PROJECT_ROOT}/tool/generate_store_screenshots.sh"
  if [[ "${sync_meta}" == "true" && "${sync_images}" != "false" && -x "${screenshot_script}" ]]; then
    local need_screenshots=false
    if [[ "${generate_screenshots}" == "true" ]]; then
      need_screenshots=true
    else
      local shot_dir shot_count
      for shot_dir in phoneScreenshots sevenInchScreenshots tenInchScreenshots; do
        shot_count=0
        if [[ -d "${metadata_dir}/images/${shot_dir}" ]]; then
          shot_count="$(find "${metadata_dir}/images/${shot_dir}" -maxdepth 1 -type f \( -iname '*.png' -o -iname '*.jpg' -o -iname '*.jpeg' \) | wc -l)"
        fi
        if [[ "${shot_count}" -lt 2 ]]; then
          need_screenshots=true
          break
        fi
      done
    fi
    if [[ "${need_screenshots}" == "true" ]]; then
      log_info "Generating Play Store phone & tablet screenshots via ${screenshot_script}..."
      (cd "${PROJECT_ROOT}" && bash "${screenshot_script}")
    fi
  fi

  local py_args=(
    --aab "${aab_path}"
    --package-name "${pkg_name}"
    "${play_auth_args[@]}"
    --track "${track}"
    --status "${status}"
    --release-name "${ver_name} (${ver_code})"
    --release-notes "${release_notes}"
    --metadata-dir "${metadata_dir}"
  )
  [[ -n "${user_fraction}" ]] && py_args+=(--user-fraction "${user_fraction}")
  [[ "${sync_meta}" == "true" ]] && py_args+=(--sync-metadata)
  [[ "${sync_images}" == "false" ]] && py_args+=(--skip-images)
  [[ -n "${contact_email}" ]] && py_args+=(--contact-email "${contact_email}")
  [[ -n "${contact_website}" ]] && py_args+=(--contact-website "${contact_website}")
  if [[ "${sync_products}" == "true" && -n "${products_file}" && -f "${products_file}" ]]; then
    py_args+=(--sync-products --products-file "${products_file}")
    [[ "${update_existing_products}" == "true" ]] && py_args+=(--update-existing-products)
  fi
  [[ "${VALIDATE_ONLY}" == "true" ]] && py_args+=(--validate-only)

  log_info "Publishing ${pkg_name} v${full_ver} to Play Console track '${track}' (${status})..."
  exec python3 "${DEPLOY_DIR}/scripts/play_publish.py" "${py_args[@]}"
}

main "$@"
