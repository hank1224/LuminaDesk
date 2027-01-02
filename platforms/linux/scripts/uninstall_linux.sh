#!/usr/bin/env bash
# LuminaDesk Linux Uninstaller
# Cleanly stops & removes systemd --user services, GNOME Shell extension, gsettings entries,
# standalone runtime files (~/.local/share/luminadesk), runtime IPC sockets, and cache.
set -euo pipefail

main() {
    local EXT_UUID="luminadesk@local"
    local EXT_DST="${HOME}/.local/share/gnome-shell/extensions/${EXT_UUID}"
    local UNIT_DIR="${XDG_CONFIG_HOME:-${HOME}/.config}/systemd/user"
    local INSTALL_DIR="${XDG_DATA_HOME:-${HOME}/.local/share}/luminadesk"
    local CONF_DIR="${XDG_CONFIG_HOME:-${HOME}/.config}/luminadesk"
    local CACHE_DIR="${XDG_CACHE_HOME:-${HOME}/.cache}/luminadesk"
    local RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

    local PURGE_CONFIG=0
    local KEEP_CACHE=0
    local USE_SYSTEMD=1

    usage() {
        cat <<'EOF'
Usage: uninstall_linux.sh [OPTIONS]

Options:
  --purge              Also remove user configuration (~/.config/luminadesk)
  --keep-cache         Keep ~/.cache/luminadesk instead of deleting it
  --prefix <dir>       Standalone runtime install directory (default: ~/.local/share/luminadesk)
  --config-dir <dir>   User config directory (default: ~/.config/luminadesk)
  --cache-dir <dir>    Cache directory (default: ~/.cache/luminadesk)
  --no-systemd         Skip systemctl --user calls (for headless testing)
  -h, --help           Show this help message
EOF
    }

    while [[ $# -gt 0 ]]; do
        case "$1" in
            --purge)
                PURGE_CONFIG=1
                shift
                ;;
            --keep-cache)
                KEEP_CACHE=1
                shift
                ;;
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
            --cache-dir)
                [[ $# -ge 2 ]] || { echo "ERROR: --cache-dir requires a directory argument" >&2; exit 2; }
                CACHE_DIR="$2"
                shift 2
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

    safe_rm_dir() {
        local target="$1"
        if [[ -z "${target}" || "${target}" == "/" || "${target}" == "${HOME}" ]]; then
            echo "WARNING: Skipping unsafe removal target '${target}'" >&2
            return 0
        fi
        if [[ -e "${target}" ]]; then
            rm -rf "${target}"
            echo "Removed: ${target}"
        fi
    }

    echo "=== LuminaDesk Linux Uninstall ==="

    # 1. Stop, disable, and remove systemd --user services
    if [[ "${USE_SYSTEMD}" -eq 1 ]] && command -v systemctl >/dev/null 2>&1; then
        systemctl --user disable --now luminadesk-collector.service luminadesk-gallery.service 2>/dev/null || true
    fi

    for unit in luminadesk-collector.service luminadesk-gallery.service; do
        if [[ -e "${UNIT_DIR}/${unit}" ]]; then
            rm -f "${UNIT_DIR}/${unit}"
            echo "Removed systemd unit: ${UNIT_DIR}/${unit}"
        fi
    done

    if [[ "${USE_SYSTEMD}" -eq 1 ]] && command -v systemctl >/dev/null 2>&1; then
        systemctl --user daemon-reload 2>/dev/null || true
        systemctl --user reset-failed luminadesk-collector.service luminadesk-gallery.service 2>/dev/null || true
    fi

    # 2. Terminate any stray hidden mpv video player owned by LuminaDesk
    if [[ "${USE_SYSTEMD}" -eq 1 ]] && command -v pkill >/dev/null 2>&1; then
        pkill -f -- '--wayland-app-id=luminadesk-video' 2>/dev/null || true
    fi

    # 3. Disable GNOME Shell extension and scrub gsettings enabled/disabled lists
    if [[ "${USE_SYSTEMD}" -eq 1 ]] && command -v gnome-extensions >/dev/null 2>&1; then
        gnome-extensions disable "${EXT_UUID}" 2>/dev/null || true
    fi

    if command -v gsettings >/dev/null 2>&1 && command -v python3 >/dev/null 2>&1; then
        if gsettings list-schemas 2>/dev/null | grep -qx 'org.gnome.shell'; then
            python3 - "${EXT_UUID}" <<'PY'
import ast, subprocess, sys
uuid = sys.argv[1]
for key in ("enabled-extensions", "disabled-extensions"):
    cur = subprocess.run(
        ["gsettings", "get", "org.gnome.shell", key],
        capture_output=True, text=True, check=False
    ).stdout.strip()
    if cur.startswith("@as "):
        cur = cur[4:].strip()
    try:
        arr = list(ast.literal_eval(cur)) if cur.startswith("[") else []
    except Exception:
        arr = []
    if uuid in arr:
        arr = [x for x in arr if x != uuid]
        val = "[" + ", ".join(repr(x) for x in arr) + "]"
        subprocess.run(["gsettings", "set", "org.gnome.shell", key, val], check=False)
PY
            echo "Removed ${EXT_UUID} from org.gnome.shell gsettings lists."
        fi
    fi

    # 4. Remove GNOME Shell extension directory
    safe_rm_dir "${EXT_DST}"

    # 5. Remove runtime IPC sockets & inspect trigger
    rm -f "${RUNTIME_DIR}/luminadesk-video.sock" "${RUNTIME_DIR}/luminadesk-inspect.req"

    # 6. Remove standalone install directory
    safe_rm_dir "${INSTALL_DIR}"

    # 7. Remove cache directory (unless --keep-cache)
    if [[ "${KEEP_CACHE}" -eq 0 ]]; then
        safe_rm_dir "${CACHE_DIR}"
    else
        echo "Preserved cache directory: ${CACHE_DIR}"
    fi

    # 8. Remove legacy repo_root marker; preserve or purge user config
    rm -f "${CONF_DIR}/repo_root"
    if [[ "${PURGE_CONFIG}" -eq 1 ]]; then
        safe_rm_dir "${CONF_DIR}"
    else
        rmdir "${CONF_DIR}" 2>/dev/null || true
        if [[ -d "${CONF_DIR}" ]]; then
            echo "Preserved user config in ${CONF_DIR} (pass --purge to remove settings.json / api_keys.json)."
        fi
    fi

    echo "LuminaDesk Linux uninstall complete."
}

main "$@"
