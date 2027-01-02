#!/usr/bin/env bash
# LuminaDesk Linux Portable Release Tarball Builder
# Produces a lightweight (~2.8 MB) cross-distro tarball for GitHub Releases containing
# only Linux runtime files, GNOME Shell extension, demo photos, and top-level install/uninstall
# wrappers (never includes personal config/settings.json, config/api_keys.json, or Windows/macOS files).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
VERSION=""
OUT_DIR="${REPO_ROOT}/dist"

usage() {
    cat <<'EOF'
Usage: pack_release_linux.sh [OPTIONS]

Options:
  --version <ver>   Release version label (e.g. v1.0.0; default: git describe or 'dev')
  --out-dir <dir>   Output directory for .tar.gz and .sha256 (default: <repo>/dist)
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

# Sanitize version string for safe archive filenames
SAFE_VERSION="$(printf '%s' "${VERSION}" | tr -cs 'A-Za-z0-9._-' '-' | sed 's/^-//; s/-$//')"
[[ -n "${SAFE_VERSION}" ]] || SAFE_VERSION="dev"

PKG_NAME="LuminaDesk-${SAFE_VERSION}-linux-gnome"
ARCHIVE_NAME="${PKG_NAME}.tar.gz"
mkdir -p "${OUT_DIR}"
OUT_DIR="$(cd "${OUT_DIR}" && pwd)"
ARCHIVE_PATH="${OUT_DIR}/${ARCHIVE_NAME}"
SHA_PATH="${ARCHIVE_PATH}.sha256"

TMP_WORK="$(mktemp -d "${TMPDIR:-/tmp}/luminadesk-pack.XXXXXX")"
trap 'rm -rf "${TMP_WORK}"' EXIT

STAGE="${TMP_WORK}/${PKG_NAME}"
mkdir -p \
    "${STAGE}/core" \
    "${STAGE}/config" \
    "${STAGE}/assets/demo" \
    "${STAGE}/assets/shaders" \
    "${STAGE}/platforms/linux/core" \
    "${STAGE}/platforms/linux/gnome-extension" \
    "${STAGE}/platforms/linux/scripts"

# Legal & docs
for docf in LICENSE THIRD_PARTY_LICENSES.md; do
    if [[ -f "${REPO_ROOT}/${docf}" ]]; then
        cp -a "${REPO_ROOT}/${docf}" "${STAGE}/"
    fi
done
cp -a "${REPO_ROOT}/platforms/linux/README.md" "${STAGE}/platforms/linux/"

# Shared core modules used by Linux
cp -a "${REPO_ROOT}/core/color_spec.py" "${STAGE}/core/"
cp -a "${REPO_ROOT}/core/collage_core.py" "${STAGE}/core/"

# Template configs ONLY (strictly never copy local settings.json or api_keys.json)
cp -a "${REPO_ROOT}/config/settings.example.json" "${STAGE}/config/"
if [[ -f "${REPO_ROOT}/config/api_keys.example.json" ]]; then
    cp -a "${REPO_ROOT}/config/api_keys.example.json" "${STAGE}/config/"
fi

# Built-in demo photos & GLSL shader reference
cp -a "${REPO_ROOT}/assets/demo/photos" "${STAGE}/assets/demo/"
if [[ -f "${REPO_ROOT}/assets/shaders/luminadesk.glsl" ]]; then
    cp -a "${REPO_ROOT}/assets/shaders/luminadesk.glsl" "${STAGE}/assets/shaders/"
fi

# Linux runtime Python modules
for pyf in collector_linux.py photoframe_linux.py video_linux.py settings_ui_linux.py; do
    cp -a "${REPO_ROOT}/platforms/linux/core/${pyf}" "${STAGE}/platforms/linux/core/"
done

# GNOME Shell 46-50 extension
cp -a "${REPO_ROOT}/platforms/linux/gnome-extension/luminadesk@local" "${STAGE}/platforms/linux/gnome-extension/"

# Linux scripts
for scf in install_linux.sh start_linux.sh uninstall_linux.sh verify_linux.py; do
    cp -a "${REPO_ROOT}/platforms/linux/scripts/${scf}" "${STAGE}/platforms/linux/scripts/"
    chmod +x "${STAGE}/platforms/linux/scripts/${scf}"
done

# Strip any accidental Python bytecode or hidden temp files
find "${STAGE}" -name '__pycache__' -type d -exec rm -rf {} +
find "${STAGE}" -name '*.py[cod]' -delete

# Thin top-level wrappers for convenient 2-line tarball install/uninstall
cat > "${STAGE}/install.sh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec bash "${DIR}/platforms/linux/scripts/install_linux.sh" "$@"
EOF

cat > "${STAGE}/uninstall.sh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec bash "${DIR}/platforms/linux/scripts/uninstall_linux.sh" "$@"
EOF

chmod +x "${STAGE}/install.sh" "${STAGE}/uninstall.sh"

# Create portable gzip tarball
tar -C "${TMP_WORK}" -czf "${ARCHIVE_PATH}" "${PKG_NAME}"

# Generate SHA-256 checksum sidecar (relative filename for clean `sha256sum -c`)
(
    cd "${OUT_DIR}"
    sha256sum "${ARCHIVE_NAME}" > "${SHA_PATH}"
)

SIZE_HUMAN="$(du -h "${ARCHIVE_PATH}" | awk '{print $1}')"
echo "Built Linux release archive:"
echo "  Archive:  ${ARCHIVE_PATH} (${SIZE_HUMAN})"
echo "  SHA-256:  $(cat "${SHA_PATH}")"
