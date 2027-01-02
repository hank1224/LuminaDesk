#!/usr/bin/env bash
# LuminaDesk Linux Standalone Installer (GNOME Shell 46-50 Wayland + systemd --user)
# Installs immutable runtime files into ~/.local/share/luminadesk and user config into
# ~/.config/luminadesk so the original cloned/downloaded folder can be moved or deleted.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
EXT_UUID="luminadesk@local"
EXT_SRC="${REPO_ROOT}/platforms/linux/gnome-extension/${EXT_UUID}"
EXT_DST="${HOME}/.local/share/gnome-shell/extensions/${EXT_UUID}"
UNIT_DIR="${XDG_CONFIG_HOME:-${HOME}/.config}/systemd/user"
INSTALL_DIR="${XDG_DATA_HOME:-${HOME}/.local/share}/luminadesk"
CONF_DIR="${XDG_CONFIG_HOME:-${HOME}/.config}/luminadesk"

ENABLE_AUTOSTART=1
USE_SYSTEMD=1

usage() {
    cat <<'EOF'
Usage: install_linux.sh [OPTIONS]

Options:
  --prefix <dir>       Standalone runtime install directory (default: ~/.local/share/luminadesk)
  --config-dir <dir>   User config directory (default: ~/.config/luminadesk)
  --no-autostart       Install systemd --user units without enabling login autostart
  --no-systemd         Skip systemctl --user calls (for packaging / headless testing)
  -h, --help           Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --prefix)
            [[ $# -ge 2 ]] || { echo "ERROR: --prefix requires a directory argument" >&2; exit 2; }
            INSTALL_DIR="$2"
            shift 2
            ;;
        --config-dir)
            [[ $# -ge 2 ]] || { echo "ERROR: --config-dir requires a directory argument" >&2; exit 2; }
            CONF_DIR="$2"
            shift 2
            ;;
        --no-autostart)
            ENABLE_AUTOSTART=0
            shift
            ;;
        --no-systemd)
            USE_SYSTEMD=0
            shift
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

detect_distro_family() {
    local id="" id_like=""
    if [[ -r /etc/os-release ]]; then
        id="$(awk -F= '$1=="ID"{gsub(/"/,"",$2); print tolower($2)}' /etc/os-release | head -n1)"
        id_like="$(awk -F= '$1=="ID_LIKE"{gsub(/"/,"",$2); print tolower($2)}' /etc/os-release | head -n1)"
    fi
    local combined=" ${id} ${id_like} "
    if [[ "${combined}" == *" ubuntu "* || "${combined}" == *" debian "* || "${combined}" == *" pop "* || "${combined}" == *" linuxmint "* ]]; then
        echo "debian"
    elif [[ "${combined}" == *" fedora "* || "${combined}" == *" rhel "* || "${combined}" == *" centos "* ]]; then
        echo "fedora"
    elif [[ "${combined}" == *" arch "* || "${combined}" == *" manjaro "* || "${combined}" == *" endeavouros "* || "${combined}" == *" cachyos "* ]]; then
        echo "arch"
    else
        echo "unknown"
    fi
}

print_install_hints() {
    local scope="$1"
    local family="$2"
    case "${scope}" in
        required)
            case "${family}" in
                debian)
                    echo "  Ubuntu / Debian:" >&2
                    echo "    sudo apt install python3-pil python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 ffmpeg mpv libheif1 playerctl" >&2
                    ;;
                fedora)
                    echo "  Fedora (enable RPM Fusion Free if ffmpeg/mpv/HEVC are unavailable in base repos):" >&2
                    echo "    sudo dnf install python3-pillow python3-gobject gtk4 libadwaita ffmpeg mpv libheif playerctl" >&2
                    ;;
                arch)
                    echo "  Arch Linux / Manjaro / EndeavourOS:" >&2
                    echo "    sudo pacman -S --needed python-pillow python-gobject gtk4 libadwaita ffmpeg mpv libheif playerctl" >&2
                    ;;
                *)
                    echo "  Debian / Ubuntu: sudo apt install python3-pil python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 ffmpeg mpv libheif1 playerctl" >&2
                    echo "  Fedora:          sudo dnf install python3-pillow python3-gobject gtk4 libadwaita ffmpeg mpv libheif playerctl" >&2
                    echo "  Arch Linux:      sudo pacman -S --needed python-pillow python-gobject gtk4 libadwaita ffmpeg mpv libheif playerctl" >&2
                    ;;
            esac
            ;;
        playerctl)
            case "${family}" in
                debian) echo "  Install hint (Ubuntu/Debian): sudo apt install playerctl" >&2 ;;
                fedora) echo "  Install hint (Fedora):        sudo dnf install playerctl" >&2 ;;
                arch)   echo "  Install hint (Arch):          sudo pacman -S --needed playerctl" >&2 ;;
                *)      echo "  Install hint: apt install playerctl | dnf install playerctl | pacman -S playerctl" >&2 ;;
            esac
            ;;
        libheif)
            case "${family}" in
                debian) echo "  Install hint (Ubuntu/Debian): sudo apt install libheif1" >&2 ;;
                fedora) echo "  Install hint (Fedora):        sudo dnf install libheif libheif-freeworld" >&2 ;;
                arch)   echo "  Install hint (Arch):          sudo pacman -S --needed libheif" >&2 ;;
                *)      echo "  Install hint: apt install libheif1 | dnf install libheif | pacman -S libheif" >&2 ;;
            esac
            ;;
    esac
}

DISTRO_FAMILY="$(detect_distro_family)"

if [[ -z "${INSTALL_DIR}" || "${INSTALL_DIR}" == "/" || "${INSTALL_DIR}" == "${HOME}" ]]; then
    echo "ERROR: Refusing unsafe install directory: '${INSTALL_DIR}'" >&2
    exit 1
fi

echo "=== LuminaDesk Linux Standalone Setup ==="
echo "Source repo:   ${REPO_ROOT}"
echo "Install dir:   ${INSTALL_DIR}"
echo "Config dir:    ${CONF_DIR}"
echo "Distro family: ${DISTRO_FAMILY}"

# 1. Dependency checks (aggregate all missing required deps before exiting)
MISSING_ITEMS=()
for cmd in python3 ffmpeg ffprobe mpv; do
    if ! command -v "${cmd}" >/dev/null 2>&1; then
        MISSING_ITEMS+=("command:${cmd}")
    fi
done

PYTHON_BIN="/usr/bin/python3"
if [[ ! -x "${PYTHON_BIN}" ]]; then
    PYTHON_BIN="$(command -v python3 || true)"
fi

if [[ -n "${PYTHON_BIN}" ]]; then
    if ! "${PYTHON_BIN}" -c "import PIL" >/dev/null 2>&1; then
        MISSING_ITEMS+=("python:Pillow (PIL)")
    fi
    if ! "${PYTHON_BIN}" -c "import gi; gi.require_version('Gtk', '4.0'); gi.require_version('Adw', '1')" >/dev/null 2>&1; then
        MISSING_ITEMS+=("python:PyGObject GTK4/Libadwaita (gi, Gtk 4.0, Adw 1)")
    fi
fi

if [[ ${#MISSING_ITEMS[@]} -gt 0 ]]; then
    echo "ERROR: Missing required dependencies: ${MISSING_ITEMS[*]}" >&2
    print_install_hints required "${DISTRO_FAMILY}"
    exit 1
fi

# Optional dependencies (graceful degradation verified)
if ! command -v playerctl >/dev/null 2>&1; then
    echo "WARNING: 'playerctl' not found — Now Playing music telemetry will gracefully show 'Unavailable' until installed." >&2
    print_install_hints playerctl "${DISTRO_FAMILY}"
fi

if ! "${PYTHON_BIN}" -c "import ctypes; ctypes.CDLL('libheif.so.1')" >/dev/null 2>&1; then
    echo "WARNING: 'libheif.so.1' not found — Apple HEIC / HDR Gain Map photos will fall back to SDR decoders or be skipped (JPG/PNG/WebP/video unaffected)." >&2
    print_install_hints libheif "${DISTRO_FAMILY}"
fi

# 2. Install standalone runtime into INSTALL_DIR (decoupled from REPO_ROOT)
mkdir -p "$(dirname "${INSTALL_DIR}")"
STAGE_DIR="${INSTALL_DIR}.staging.$$"
rm -rf "${STAGE_DIR}"
trap 'rm -rf "${STAGE_DIR}"' EXIT

mkdir -p \
    "${STAGE_DIR}/core" \
    "${STAGE_DIR}/platforms/linux/core" \
    "${STAGE_DIR}/platforms/linux/scripts" \
    "${STAGE_DIR}/config" \
    "${STAGE_DIR}/assets/demo" \
    "${STAGE_DIR}/assets/shaders"

cp -a "${REPO_ROOT}/core/color_spec.py" "${STAGE_DIR}/core/"
cp -a "${REPO_ROOT}/core/collage_core.py" "${STAGE_DIR}/core/"

for pyf in collector_linux.py photoframe_linux.py video_linux.py settings_ui_linux.py; do
    cp -a "${REPO_ROOT}/platforms/linux/core/${pyf}" "${STAGE_DIR}/platforms/linux/core/"
done

for scf in start_linux.sh uninstall_linux.sh verify_linux.py; do
    if [[ -f "${REPO_ROOT}/platforms/linux/scripts/${scf}" ]]; then
        cp -a "${REPO_ROOT}/platforms/linux/scripts/${scf}" "${STAGE_DIR}/platforms/linux/scripts/"
        chmod +x "${STAGE_DIR}/platforms/linux/scripts/${scf}"
    fi
done

cp -a "${REPO_ROOT}/config/settings.example.json" "${STAGE_DIR}/config/"
if [[ -f "${REPO_ROOT}/config/api_keys.example.json" ]]; then
    cp -a "${REPO_ROOT}/config/api_keys.example.json" "${STAGE_DIR}/config/"
fi

if [[ -d "${REPO_ROOT}/assets/demo/photos" ]]; then
    cp -a "${REPO_ROOT}/assets/demo/photos" "${STAGE_DIR}/assets/demo/"
fi
if [[ -f "${REPO_ROOT}/assets/shaders/luminadesk.glsl" ]]; then
    cp -a "${REPO_ROOT}/assets/shaders/luminadesk.glsl" "${STAGE_DIR}/assets/shaders/"
fi

rm -rf "${INSTALL_DIR}"
mv "${STAGE_DIR}" "${INSTALL_DIR}"
trap - EXIT
echo "Installed standalone runtime: ${INSTALL_DIR}"

# 3. Initialize / migrate XDG user config (never overwrites existing user config)
mkdir -p "${CONF_DIR}"
rm -f "${CONF_DIR}/repo_root"

if [[ ! -f "${CONF_DIR}/settings.json" ]]; then
    if [[ -f "${REPO_ROOT}/config/settings.json" ]]; then
        cp "${REPO_ROOT}/config/settings.json" "${CONF_DIR}/settings.json"
        chmod 600 "${CONF_DIR}/settings.json"
        echo "Migrated existing repo config/settings.json -> ${CONF_DIR}/settings.json"
    else
        cp "${INSTALL_DIR}/config/settings.example.json" "${CONF_DIR}/settings.json"
        chmod 600 "${CONF_DIR}/settings.json"
        echo "Created ${CONF_DIR}/settings.json from template."
    fi
else
    echo "Preserved existing user config: ${CONF_DIR}/settings.json"
fi

if [[ ! -f "${CONF_DIR}/api_keys.json" && -f "${REPO_ROOT}/config/api_keys.json" ]]; then
    cp "${REPO_ROOT}/config/api_keys.json" "${CONF_DIR}/api_keys.json"
    chmod 600 "${CONF_DIR}/api_keys.json"
    echo "Migrated existing repo config/api_keys.json -> ${CONF_DIR}/api_keys.json"
fi

# 4. Install GNOME Shell extension (safe copy so gnome-extensions uninstall never touches repo)
mkdir -p "$(dirname "${EXT_DST}")"
rm -rf "${EXT_DST}"
cp -a "${EXT_SRC}" "${EXT_DST}"
echo "Installed GNOME Shell extension: ${EXT_DST}"

# 5. Install systemd --user services (pointing solely to INSTALL_DIR & CONF_DIR)
mkdir -p "${UNIT_DIR}"

cat > "${UNIT_DIR}/luminadesk-collector.service" <<EOF
[Unit]
Description=LuminaDesk Linux System & Weather Telemetry Collector
PartOf=graphical-session.target
After=graphical-session.target

[Service]
Type=simple
ExecStart=${PYTHON_BIN} "${INSTALL_DIR}/platforms/linux/core/collector_linux.py" --root "${INSTALL_DIR}" --config-dir "${CONF_DIR}"
Restart=on-failure
RestartSec=3
Nice=10

[Install]
WantedBy=graphical-session.target
EOF

cat > "${UNIT_DIR}/luminadesk-gallery.service" <<EOF
[Unit]
Description=LuminaDesk Linux Multi-Monitor Photo & Video Gallery Engine
PartOf=graphical-session.target
After=graphical-session.target

[Service]
Type=simple
Environment=MALLOC_ARENA_MAX=2
ExecStart=${PYTHON_BIN} "${INSTALL_DIR}/platforms/linux/core/photoframe_linux.py" --root "${INSTALL_DIR}" --config-dir "${CONF_DIR}"
Restart=on-failure
RestartSec=4
Nice=15
IOSchedulingClass=idle

[Install]
WantedBy=graphical-session.target
EOF

if [[ "${USE_SYSTEMD}" -eq 1 ]]; then
    systemctl --user daemon-reload
    if [[ "${ENABLE_AUTOSTART}" -eq 1 ]]; then
        systemctl --user enable luminadesk-collector.service luminadesk-gallery.service
    fi
fi

# 6. Pre-register luminadesk@local in GNOME Shell enabled-extensions so it activates on next login
if command -v gsettings >/dev/null 2>&1; then
    if gsettings list-schemas 2>/dev/null | grep -qx 'org.gnome.shell'; then
        "${PYTHON_BIN}" - "${EXT_UUID}" <<'PY'
import ast, subprocess, sys
uuid = sys.argv[1]
cur = subprocess.run(
    ["gsettings", "get", "org.gnome.shell", "enabled-extensions"],
    capture_output=True, text=True, check=False
).stdout.strip()
if cur.startswith("@as "):
    cur = cur[4:].strip()
try:
    arr = list(ast.literal_eval(cur)) if cur.startswith("[") else []
except Exception:
    arr = []
if uuid not in arr:
    arr.append(uuid)
    val = "[" + ", ".join(repr(x) for x in arr) + "]"
    subprocess.run(["gsettings", "set", "org.gnome.shell", "enabled-extensions", val], check=False)
PY
    fi
fi

echo ""
echo "Install complete! LuminaDesk now runs independently from ${INSTALL_DIR}."
echo "You may safely move or delete ${REPO_ROOT} at any time."
echo "Start services: bash \"${INSTALL_DIR}/platforms/linux/scripts/start_linux.sh\""
echo "Uninstall:      bash \"${INSTALL_DIR}/platforms/linux/scripts/uninstall_linux.sh\""
