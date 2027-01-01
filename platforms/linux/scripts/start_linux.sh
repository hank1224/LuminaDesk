#!/usr/bin/env bash
# Start / Restart LuminaDesk Linux services and enable GNOME Shell extension
set -euo pipefail

EXT_UUID="luminadesk@local"

systemctl --user restart luminadesk-collector.service luminadesk-gallery.service

if command -v gnome-extensions >/dev/null 2>&1; then
    # Give GNOME Shell a moment to notice newly linked extension if needed
    gnome-extensions enable "${EXT_UUID}" 2>/dev/null || true
fi

systemctl --user --no-pager -l status luminadesk-collector.service luminadesk-gallery.service || true
