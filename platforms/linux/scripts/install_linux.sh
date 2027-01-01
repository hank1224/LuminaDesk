#!/usr/bin/env bash
# LuminaDesk Linux Installer (GNOME Shell 46-50 Wayland + systemd --user)
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
EXT_UUID="luminadesk@local"
EXT_SRC="${REPO_ROOT}/platforms/linux/gnome-extension/${EXT_UUID}"
EXT_DST="${HOME}/.local/share/gnome-shell/extensions/${EXT_UUID}"
UNIT_DIR="${HOME}/.config/systemd/user"
CONF_DIR="${HOME}/.config/luminadesk"

ENABLE_AUTOSTART=1
DISABLE_GRAFFIAS=0

for arg in "$@"; do
    case "$arg" in
        --no-autostart) ENABLE_AUTOSTART=0 ;;
        --disable-graffias) DISABLE_GRAFFIAS=1 ;;
        *) echo "Unknown option: $arg" >&2; exit 2 ;;
    esac
done

echo "=== LuminaDesk Linux Setup ==="
echo "Repo root: ${REPO_ROOT}"

# 1. Dependency checks
for cmd in python3 ffmpeg ffprobe mpv; do
    if ! command -v "$cmd" >/dev/null 2>&1; then
        echo "ERROR: Missing required tool '$cmd'. Install it via apt/dnf/pacman." >&2
        exit 1
    fi
done

python3 -c "import PIL, gi; gi.require_version('Gtk', '4.0'); gi.require_version('Adw', '1')" || {
    echo "ERROR: Python Pillow or PyGObject GTK4/Libadwaita bindings missing." >&2
    echo "On Ubuntu/Debian: sudo apt install python3-pil python3-gi gir1.2-gtk-4.0 gir1.2-adw-1" >&2
    exit 1
}

# 2. Record repo root marker for GNOME Shell extension
mkdir -p "${CONF_DIR}"
printf '%s\n' "${REPO_ROOT}" > "${CONF_DIR}/repo_root"

# 3. Bootstrap config/settings.json if missing (never overwrites user config)
if [[ ! -f "${REPO_ROOT}/config/settings.json" ]]; then
    cp "${REPO_ROOT}/config/settings.example.json" "${REPO_ROOT}/config/settings.json"
    echo "Created local config/settings.json from template."
fi

# 4. Install GNOME Shell extension (safe copy so gnome-extensions uninstall never touches repo)
mkdir -p "$(dirname "${EXT_DST}")"
rm -rf "${EXT_DST}"
cp -a "${EXT_SRC}" "${EXT_DST}"
echo "Installed GNOME Shell extension: ${EXT_DST}"

# 5. Install systemd --user services
mkdir -p "${UNIT_DIR}"

cat > "${UNIT_DIR}/luminadesk-collector.service" <<EOF
[Unit]
Description=LuminaDesk Linux System & Weather Telemetry Collector
PartOf=graphical-session.target
After=graphical-session.target

[Service]
Type=simple
ExecStart=/usr/bin/python3 ${REPO_ROOT}/platforms/linux/core/collector_linux.py --root ${REPO_ROOT}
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
ExecStart=/usr/bin/python3 ${REPO_ROOT}/platforms/linux/core/photoframe_linux.py --root ${REPO_ROOT}
Restart=on-failure
RestartSec=4
Nice=15
IOSchedulingClass=idle

[Install]
WantedBy=graphical-session.target
EOF

systemctl --user daemon-reload

if [[ "${DISABLE_GRAFFIAS}" -eq 1 ]]; then
    echo "Stopping & disabling legacy Graffias 2.0 services (backup kept untouched)..."
    systemctl --user stop graffias-collector.service graffias-photoframe.service 2>/dev/null || true
    systemctl --user disable graffias-collector.service graffias-photoframe.service 2>/dev/null || true
    if command -v gnome-extensions >/dev/null 2>&1; then
        gnome-extensions disable graffias-wayland@local 2>/dev/null || true
    fi
fi

if [[ "${ENABLE_AUTOSTART}" -eq 1 ]]; then
    systemctl --user enable luminadesk-collector.service luminadesk-gallery.service
fi

# Pre-register luminadesk@local in GNOME Shell enabled-extensions so it activates on next login
if command -v gsettings >/dev/null 2>&1; then
    python3 - <<PY
import ast, subprocess
cur = subprocess.run(
    ["gsettings", "get", "org.gnome.shell", "enabled-extensions"],
    capture_output=True, text=True, check=False
).stdout.strip()
try:
    arr = list(ast.literal_eval(cur)) if cur.startswith("[") else []
except Exception:
    arr = []
if "${EXT_UUID}" not in arr:
    arr.append("${EXT_UUID}")
    val = "[" + ", ".join(repr(x) for x in arr) + "]"
    subprocess.run(["gsettings", "set", "org.gnome.shell", "enabled-extensions", val], check=False)
PY
fi

echo "Install complete. Run 'bash platforms/linux/scripts/start_linux.sh' to start services."
