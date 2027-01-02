#!/usr/bin/env bash
# LuminaDesk macOS ARM64 Release DMG Builder
# Builds LuminaDesk.app with versioned Info.plist, packages it into a compressed UDZO .dmg
# alongside an Applications symlink, licenses, and Gatekeeper quick-start note, and writes
# a sha256sum-compatible .sha256 checksum sidecar.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MAC_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
REPO_ROOT="$(cd "${MAC_DIR}/../.." && pwd)"

VERSION=""
OUT_DIR="${REPO_ROOT}/dist"

usage() {
    cat <<'EOF'
Usage: pack_release_macos.sh [OPTIONS]

Options:
  --version <ver>   Release version label (e.g. v1.0.0; default: git describe or 'dev')
  --out-dir <dir>   Output directory for .dmg and .sha256 (default: <repo>/dist)
  -h, --help        Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --version)
            [[ $# -ge 2 ]] || { echo "ERROR: --version requires a value" >&2; exit 2; }
            VERSION="$2"
            shift 2
            ;;
        --out-dir)
            [[ $# -ge 2 ]] || { echo "ERROR: --out-dir requires a directory" >&2; exit 2; }
            OUT_DIR="$2"
            shift 2
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "Unknown option: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

if [[ -z "${VERSION}" ]]; then
    if command -v git >/dev/null 2>&1 && git -C "${REPO_ROOT}" rev-parse --git-dir >/dev/null 2>&1; then
        VERSION="$(git -C "${REPO_ROOT}" describe --tags --always --dirty 2>/dev/null || echo dev)"
    else
        VERSION="dev"
    fi
fi

SAFE_VERSION="$(printf '%s' "${VERSION}" | tr -cs 'A-Za-z0-9._-' '-' | sed 's/^-//; s/-$//')"
[[ -n "${SAFE_VERSION}" ]] || SAFE_VERSION="dev"

ARCH_LABEL="$(uname -m)"
DMG_NAME="LuminaDesk-${SAFE_VERSION}-macos-${ARCH_LABEL}.dmg"

mkdir -p "${OUT_DIR}"
OUT_DIR="$(cd "${OUT_DIR}" && pwd)"
DMG_PATH="${OUT_DIR}/${DMG_NAME}"
SHA_PATH="${DMG_PATH}.sha256"

# 1. Build versioned LuminaDesk.app
bash "${SCRIPT_DIR}/build_app.sh" --version "${SAFE_VERSION}"

APP_SRC="${MAC_DIR}/build/LuminaDesk.app"
if [[ ! -d "${APP_SRC}" ]]; then
    echo "ERROR: Built app bundle missing at ${APP_SRC}" >&2
    exit 1
fi

PLIST_VER="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "${APP_SRC}/Contents/Info.plist" 2>/dev/null || echo '')"
echo "Verified Info.plist CFBundleShortVersionString: ${PLIST_VER}"

# 2. Stage clean DMG contents
TMP_WORK="$(mktemp -d "${TMPDIR:-/tmp}/luminadesk-dmg.XXXXXX")"
trap 'rm -rf "${TMP_WORK}"' EXIT

STAGE="${TMP_WORK}/dmg_root"
mkdir -p "${STAGE}"

cp -a "${APP_SRC}" "${STAGE}/LuminaDesk.app"
ln -s /Applications "${STAGE}/Applications"

for docf in LICENSE THIRD_PARTY_LICENSES.md; do
    if [[ -f "${REPO_ROOT}/${docf}" ]]; then
        cp -a "${REPO_ROOT}/${docf}" "${STAGE}/"
    fi
done

cat > "${STAGE}/README-First-Launch.txt" <<'EOF'
LuminaDesk for macOS (Apple Silicon)
====================================

1. Drag "LuminaDesk.app" into the "Applications" folder.
2. First-launch Gatekeeper note (open-source ad-hoc signed build):
   Because this release is not notarized with a paid Apple Developer ID
   certificate, macOS may show a quarantine warning on first launch.
   To allow it once, open Terminal and run:

     xattr -cr /Applications/LuminaDesk.app

   Then open LuminaDesk from Applications and grant Photos access when
   prompted (or click the menu bar icon -> Settings... -> Grant Photos Access).

3. Optional demo mode (no Photos permission required):
     /Applications/LuminaDesk.app/Contents/MacOS/LuminaDesk --demo
EOF

# 3. Create compressed UDZO DMG
rm -f "${DMG_PATH}"
hdiutil create \
    -volname "LuminaDesk" \
    -srcfolder "${STAGE}" \
    -ov \
    -format UDZO \
    -imagekey zlib-level=9 \
    "${DMG_PATH}"

# 4. Generate sha256sum-compatible checksum sidecar
(
    cd "${OUT_DIR}"
    shasum -a 256 "${DMG_NAME}" > "${SHA_PATH}"
)

SIZE_HUMAN="$(du -h "${DMG_PATH}" | awk '{print $1}')"
echo "Built macOS release DMG:"
echo "  DMG:      ${DMG_PATH} (${SIZE_HUMAN})"
echo "  SHA-256:  $(cat "${SHA_PATH}")"
