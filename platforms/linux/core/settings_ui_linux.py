#!/usr/bin/env python3
"""LuminaDesk v4 Native Linux Dark Settings UI (GTK4 + Libadwaita, 100% English).

Feature parity with Windows & macOS Settings UI:
- Per-monitor layout modes with real GNOME Mutter HDR/SDR detection + Swap & Sync controls.
- Photo Folder browser (plus preserves optional read-only NTFS disk_uuid/relative_dir).
- Embedded Video-in-Collage toggle & probability slider + Boomerang toggle & max-duration slider.
- Liquid Glass style (regular / clear / frosted), HDR Output (auto / off), Rotate Interval & Crossfade.
- 1-6 Card Collage Weight Sliders with live auto-normalized percentages + 3 one-click presets.
- Telemetry toggles + systemd --user autostart toggle + Open Log + instant hot-reload.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT / "core") not in sys.path:
    sys.path.insert(0, str(ROOT / "core"))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from collage_core import (  # noqa: E402
    normalize_count_weights,
    normalize_percentages,
    resolve_monitor_modes,
)
import collector_linux as col  # noqa: E402
import photoframe_linux as pf  # noqa: E402

MODE_OPTIONS = [
    ("hud_and_gallery", "HUD + Photo Collage"),
    ("gallery_only", "Full-Bleed Collage Only (Zero HUD Whitespace)"),
    ("off", "Off (Keep Native Desktop Wallpaper)"),
]

GLASS_OPTIONS = [
    ("regular", "Balanced Regular (Recommended)"),
    ("clear", "Clear Luminous (More Translucent)"),
    ("frosted", "Frosted High-Contrast (Max Legibility)"),
]

HDR_OPTIONS = [
    ("auto", "Auto (Native 16-bit P3 PQ on HDR Displays)"),
    ("off", "Off (Force SDR Rendering on All Monitors)"),
]

HDR_VIDEO_OPTIONS = [
    ("auto", "Auto (Native 10-bit PQ HDR on HDR Displays)"),
    ("tonemap", "Canonical SDR Tonemap (sRGB)"),
]

TEMP_FB_OPTIONS = [
    ("clock", "Auto (Live hwmon Temp, Fallback to CPU Clock GHz)"),
    ("clock_only", "CPU Clock GHz Only"),
    ("temp_only", "Temperature Only (Show -- °C If Unavailable)"),
]

COUNT_PRESETS = [
    ("Balanced (1-6)", [20, 30, 22, 14, 9, 5]),
    ("Single Focus", [65, 25, 10, 0, 0, 0]),
    ("Gallery Wall (3-6)", [0, 10, 30, 25, 20, 15]),
]


def is_systemd_autostart_enabled() -> bool:
    try:
        r = subprocess.run(
            ["systemctl", "--user", "is-enabled", "luminadesk-gallery.service"],
            capture_output=True, text=True, timeout=3, check=False,
        )
        return r.returncode == 0 and "enabled" in r.stdout
    except (OSError, subprocess.SubprocessError):
        return False


def set_systemd_autostart(enabled: bool) -> None:
    action = "enable" if enabled else "disable"
    for unit in ("luminadesk-collector.service", "luminadesk-gallery.service"):
        subprocess.run(
            ["systemctl", "--user", action, unit],
            capture_output=True, text=True, timeout=5, check=False,
        )


def build_updated_settings(
    base_settings: dict,
    mon_modes: dict[str, str],
    sync_gallery: bool,
    source_dir: str,
    interval_seconds: int,
    crossfade_ms: int,
    include_videos: bool,
    video_probability: float,
    boomerang_enabled: bool,
    boomerang_max_seconds: float,
    count_weights: list[float],
    hdr_output: str,
    glass_style: str,
    temp_fallback: str,
    weather_enabled: bool,
    music_enabled: bool,
    hdr_video_mode: str = "auto",
) -> dict:
    """Pure helper that merges UI edits cleanly into settings.json (unit-testable headless)."""
    new_s = json.loads(json.dumps(base_settings or {}))
    mons_cfg = new_s.setdefault("monitors", {})
    for conn, mode in mon_modes.items():
        mons_cfg[conn] = {"mode": mode}
    mons_cfg["sync_gallery"] = bool(sync_gallery)

    pf_out = new_s.setdefault("photo_frame", {})
    pf_out["source_dir"] = source_dir.strip()
    pf_out["interval_seconds"] = max(15, min(7200, int(interval_seconds)))
    pf_out["crossfade_ms"] = max(300, min(4000, int(crossfade_ms)))
    pf_out["include_videos"] = bool(include_videos)
    pf_out["video_probability"] = round(max(0.0, min(1.0, float(video_probability))), 2)
    pf_out["boomerang_enabled"] = bool(boomerang_enabled)
    pf_out["boomerang_max_seconds"] = float(max(1, min(15, int(round(boomerang_max_seconds)))))
    pf_out["count_weights"] = [round(max(0.0, float(w)), 1) for w in count_weights[:6]]
    pf_out["hdr_output"] = hdr_output
    pf_out["hdr_video_mode"] = hdr_video_mode

    new_s.setdefault("glass", {})["style"] = glass_style
    new_s.setdefault("temperature", {})["fallback_metric"] = temp_fallback
    new_s.setdefault("weather", {})["enabled"] = bool(weather_enabled)
    new_s.setdefault("music", {})["enabled"] = bool(music_enabled)
    return new_s


def open_settings_window(
    root_dir: Path = ROOT,
    auto_close_ms: int = 0,
    config_dir: Path | None = None,
) -> int:
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gio, GLib, Gtk

    cfg_dir = col.resolve_config_dir(root_dir, config_dir)
    settings_path = cfg_dir / "settings.json"
    cache = pf.default_cache_dir()
    settings = col.load_settings(root_dir, config_dir=cfg_dir)
    monitors = pf.query_all_monitors()
    mon_modes = resolve_monitor_modes(settings, monitors)

    app = Adw.Application(application_id="dev.luminadesk.Settings", flags=Gio.ApplicationFlags.NON_UNIQUE)

    def _idx_of(options: list[tuple[str, str]], key: str) -> int:
        for i, (k, _lbl) in enumerate(options):
            if k == key:
                return i
        return 0

    def on_activate(application):
        nonlocal settings
        style_mgr = Adw.StyleManager.get_default()
        style_mgr.set_color_scheme(Adw.ColorScheme.FORCE_DARK)

        win = Adw.ApplicationWindow(application=application, title="LuminaDesk Settings")
        win.set_default_size(740, 820)
        win.set_size_request(560, 520)

        toolbar_view = Adw.ToolbarView()
        win.set_content(toolbar_view)

        header = Adw.HeaderBar()
        title_box = Adw.WindowTitle(title="LuminaDesk Settings", subtitle="Apple Liquid Glass · Multi-Monitor Native HDR")
        header.set_title_widget(title_box)
        toolbar_view.add_top_bar(header)

        # ---- Pinned Footer Bar ----
        footer_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        footer_box.set_margin_top(8)
        footer_box.set_margin_bottom(12)
        footer_box.set_margin_start(16)
        footer_box.set_margin_end(16)

        status_lbl = Gtk.Label(
            label="Click 'Apply & Save' or 'OK' to hot-reload changes immediately.",
            xalign=0.0,
        )
        status_lbl.add_css_class("dim-label")
        footer_box.append(status_lbl)

        btn_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        footer_box.append(btn_bar)
        toolbar_view.add_bottom_bar(footer_box)

        # ---- Scrollable Preferences Body ----
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vscrollbar_policy=Gtk.PolicyType.AUTOMATIC)
        clamp = Adw.Clamp(maximum_size=700, tightening_threshold=520)
        scroll.set_child(clamp)
        toolbar_view.set_content(scroll)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        body.set_margin_top(16)
        body.set_margin_bottom(20)
        body.set_margin_start(16)
        body.set_margin_end(16)
        clamp.set_child(body)

        # ---- Group 1: Multi-Monitor Layout ----
        grp_mon = Adw.PreferencesGroup(
            title="Multi-Monitor Layout",
            description="Configure each display independently. 'Full-Bleed Collage Only' removes the left HUD with zero whitespace.",
        )
        body.append(grp_mon)

        mon_combos: dict[str, Adw.ComboRow] = {}
        mode_labels = Gtk.StringList.new([lbl for _, lbl in MODE_OPTIONS])
        for m in monitors:
            conn = m["connector"]
            role = "Primary" if m["primary"] else "Secondary"
            hdr_tag = "HDR" if m.get("hdr_active") else "SDR"
            row = Adw.ComboRow(
                title=f"{conn} ({role})",
                subtitle=f"{m['physical_w']}×{m['physical_h']} · {m.get('refresh_hz', 60):.0f}Hz · {hdr_tag}",
                model=mode_labels,
            )
            row.set_selected(_idx_of(MODE_OPTIONS, mon_modes.get(conn, "off")))
            grp_mon.add(row)
            mon_combos[conn] = row

        sync_row = Adw.SwitchRow(
            title="Sync the same photo group across monitors",
            subtitle="Display matching moments on every active screen simultaneously",
            active=bool((settings.get("monitors") or {}).get("sync_gallery", False)),
        )
        grp_mon.add(sync_row)

        if len(monitors) >= 2:
            swap_row = Adw.ActionRow(
                title="Swap Monitor Modes",
                subtitle=f"Instantly exchange {monitors[0]['connector']} and {monitors[1]['connector']} layouts",
            )
            swap_btn = Gtk.Button(label="Swap", valign=Gtk.Align.CENTER)

            def _on_swap(_btn):
                c0, c1 = monitors[0]["connector"], monitors[1]["connector"]
                i0, i1 = mon_combos[c0].get_selected(), mon_combos[c1].get_selected()
                mon_combos[c0].set_selected(i1)
                mon_combos[c1].set_selected(i0)

            swap_btn.connect("clicked", _on_swap)
            swap_row.add_suffix(swap_btn)
            grp_mon.add(swap_row)

        # ---- Group 2: Photo Library, Live Videos & Liquid Glass ----
        pf_cfg = settings.get("photo_frame") or {}
        grp_gal = Adw.PreferencesGroup(title="Photo Library, Live Videos &amp; Liquid Glass")
        body.append(grp_gal)

        dir_row = Adw.EntryRow(title="Photo Folder", text=str(pf_cfg.get("source_dir") or ""))
        browse_btn = Gtk.Button(label="Browse…", valign=Gtk.Align.CENTER)

        def _on_browse(_btn):
            dlg = Gtk.FileDialog(title="Select Photo Folder")

            def _done(d, res):
                try:
                    folder = d.select_folder_finish(res)
                    if folder and folder.get_path():
                        dir_row.set_text(folder.get_path())
                except Exception:
                    pass

            dlg.select_folder(win, None, _done)

        browse_btn.connect("clicked", _on_browse)
        dir_row.add_suffix(browse_btn)
        grp_gal.add(dir_row)

        if pf_cfg.get("disk_uuid"):
            ntfs_row = Adw.ActionRow(
                title="Read-Only NTFS Partition Fallback Active",
                subtitle=f"UUID {pf_cfg['disk_uuid']} → {pf_cfg.get('relative_dir', '')} (leave Photo Folder empty to auto-mount RO)",
            )
            grp_gal.add(ntfs_row)

        cached_health = col.read_json(cache / "library_health.json")
        if isinstance(cached_health, dict) and cached_health.get("summary"):
            sev = str(cached_health.get("severity") or "ok")
            h_title = (
                "Library Warning (iCloud / Offline Sync)"
                if sev == "warning"
                else ("Library Hint" if sev == "info" else "Library Status")
            )
            health_row = Adw.ActionRow(
                title=h_title,
                subtitle=str(cached_health["summary"]),
            )
            if sev == "warning":
                health_row.add_css_class("warning")
            grp_gal.add(health_row)

        inc_vid_row = Adw.SwitchRow(
            title="Embed live video card inside collage",
            subtitle="Play .MOV / .MP4 / Live Photos directly inside a collage card (max 1 across all monitors)",
            active=bool(pf_cfg.get("include_videos", True)),
        )
        grp_gal.add(inc_vid_row)

        # Video Chance slider
        vid_prob_row = Adw.ActionRow(title="Video Chance", subtitle="Probability that a new group includes an animated video card")
        vid_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        vid_scale.set_size_request(210, -1)
        vid_scale.set_draw_value(False)
        vid_scale.set_value(round(max(0.0, min(100.0, float(pf_cfg.get("video_probability", 0.22)) * 100.0))))
        vid_val_lbl = Gtk.Label(label=f"{int(round(vid_scale.get_value()))}%", width_chars=5, xalign=1.0)
        vid_scale.connect("value-changed", lambda s: vid_val_lbl.set_label(f"{int(round(s.get_value()))}%"))
        vid_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, valign=Gtk.Align.CENTER)
        vid_box.append(vid_scale)
        vid_box.append(vid_val_lbl)
        vid_prob_row.add_suffix(vid_box)
        grp_gal.add(vid_prob_row)

        boom_row = Adw.SwitchRow(
            title="Boomerang ping-pong loop for short videos",
            subtitle="IG-style silent forward+reverse loop for short clips &amp; Live Photos",
            active=bool(pf_cfg.get("boomerang_enabled", True)),
        )
        grp_gal.add(boom_row)

        boom_sec_row = Adw.ActionRow(title="Boomerang Max Duration", subtitle="Clips at or below this length play as silent Boomerang loops")
        boom_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 1, 15, 1)
        boom_scale.set_size_request(210, -1)
        boom_scale.set_draw_value(False)
        boom_scale.set_value(max(1, min(15, int(round(float(pf_cfg.get("boomerang_max_seconds", 5.0)))))))
        boom_val_lbl = Gtk.Label(label=f"<= {int(round(boom_scale.get_value()))}s", width_chars=6, xalign=1.0)
        boom_scale.connect("value-changed", lambda s: boom_val_lbl.set_label(f"<= {int(round(s.get_value()))}s"))
        boom_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, valign=Gtk.Align.CENTER)
        boom_box.append(boom_scale)
        boom_box.append(boom_val_lbl)
        boom_sec_row.add_suffix(boom_box)
        grp_gal.add(boom_sec_row)

        glass_row = Adw.ComboRow(
            title="Liquid Glass Style",
            model=Gtk.StringList.new([lbl for _, lbl in GLASS_OPTIONS]),
        )
        glass_row.set_selected(_idx_of(GLASS_OPTIONS, str((settings.get("glass") or {}).get("style") or "regular")))
        grp_gal.add(glass_row)

        hdr_row = Adw.ComboRow(
            title="HDR Output",
            model=Gtk.StringList.new([lbl for _, lbl in HDR_OPTIONS]),
        )
        hdr_row.set_selected(_idx_of(HDR_OPTIONS, str(pf_cfg.get("hdr_output") or "auto").lower()))
        grp_gal.add(hdr_row)

        hdr_vid_row = Adw.ComboRow(
            title="HDR Video Playback",
            subtitle="Uses Wayland Vulkan 10-bit PQ on HDR monitors; always tonemaps on SDR monitors",
            model=Gtk.StringList.new([lbl for _, lbl in HDR_VIDEO_OPTIONS]),
        )
        cur_hvm = str(pf_cfg.get("hdr_video_mode") or "auto").lower()
        hdr_vid_row.set_selected(_idx_of(HDR_VIDEO_OPTIONS, "tonemap" if cur_hvm == "tonemap" else "auto"))
        grp_gal.add(hdr_vid_row)

        iv_row = Adw.SpinRow.new_with_range(15, 7200, 15)
        iv_row.set_title("Rotate Interval (seconds)")
        iv_row.set_subtitle("Default 600s (10 minutes); freezes automatically when covered or locked")
        iv_row.set_value(int(pf_cfg.get("interval_seconds", 600)))
        grp_gal.add(iv_row)

        fade_row = Adw.SpinRow.new_with_range(300, 4000, 100)
        fade_row.set_title("Crossfade Duration (ms)")
        fade_row.set_value(int(pf_cfg.get("crossfade_ms", 1400)))
        grp_gal.add(fade_row)

        # ---- Group 3: Collage Card Count Weights (1-6 Cards) ----
        grp_cnt = Adw.PreferencesGroup(
            title="Collage Card Count Weights (1–6 Cards)",
            description="Adjust relative weights freely — percentages always auto-normalize to 100%. Set to 0 to disable a layout.",
        )
        body.append(grp_cnt)

        init_weights = normalize_count_weights(pf_cfg.get("count_weights"))
        weight_scales: list[Gtk.Scale] = []
        pct_labels: list[Gtk.Label] = []

        def _refresh_pcts(*_args):
            raw = [s.get_value() for s in weight_scales]
            pcts = normalize_percentages(raw)
            for lbl, p in zip(pct_labels, pcts):
                lbl.set_label(f"{p:4.1f}%" if 0.0 < p < 10.0 else f"{round(p):3d}%")

        for idx in range(6):
            row_w = Adw.ActionRow(title="1 Card" if idx == 0 else f"{idx + 1} Cards")
            sc = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
            sc.set_size_request(240, -1)
            sc.set_draw_value(False)
            sc.set_value(float(init_weights[idx]))
            pl = Gtk.Label(label="0%", width_chars=6, xalign=1.0)
            sc.connect("value-changed", _refresh_pcts)
            box_w = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, valign=Gtk.Align.CENTER)
            box_w.append(sc)
            box_w.append(pl)
            row_w.add_suffix(box_w)
            grp_cnt.add(row_w)
            weight_scales.append(sc)
            pct_labels.append(pl)
        _refresh_pcts()

        preset_row = Adw.ActionRow(title="Quick Presets")
        preset_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, valign=Gtk.Align.CENTER)
        for pname, pvals in COUNT_PRESETS:
            pb = Gtk.Button(label=pname)

            def _apply_preset(_b, vals=pvals):
                for sc, v in zip(weight_scales, vals):
                    sc.set_value(float(v))
                _refresh_pcts()

            pb.connect("clicked", _apply_preset)
            preset_box.append(pb)
        preset_row.add_suffix(preset_box)
        grp_cnt.add(preset_row)

        # ---- Group 4: Telemetry & Startup ----
        grp_sys = Adw.PreferencesGroup(title="Telemetry &amp; Startup")
        body.append(grp_sys)

        auto_row = Adw.SwitchRow(
            title="Launch LuminaDesk automatically on login",
            subtitle="Manage systemd --user services (luminadesk-collector &amp; luminadesk-gallery)",
            active=is_systemd_autostart_enabled(),
        )
        grp_sys.add(auto_row)

        cpu_fb_row = Adw.ComboRow(
            title="CPU Secondary Metric",
            model=Gtk.StringList.new([lbl for _, lbl in TEMP_FB_OPTIONS]),
        )
        cpu_fb_row.set_selected(_idx_of(TEMP_FB_OPTIONS, str((settings.get("temperature") or {}).get("fallback_metric") or "clock")))
        grp_sys.add(cpu_fb_row)

        wx_row = Adw.SwitchRow(
            title="Show Weather &amp; Air Quality",
            active=bool((settings.get("weather") or {}).get("enabled", True)),
        )
        grp_sys.add(wx_row)

        mu_row = Adw.SwitchRow(
            title="Show Now Playing Music (MPRIS)",
            active=bool((settings.get("music") or {}).get("enabled", True)),
        )
        grp_sys.add(mu_row)

        # ---- Footer Buttons ----
        def _open_log(_btn):
            subprocess.Popen(["xdg-open", str(cache)], start_new_session=True)

        def _apply(close_after: bool = False):
            nonlocal settings
            raw_w = [round(s.get_value(), 1) for s in weight_scales]
            if sum(raw_w) <= 0.0:
                status_lbl.set_label("At least one card count slider (1–6 Cards) must be greater than 0.")
                return

            modes_out = {
                conn: MODE_OPTIONS[cb.get_selected()][0]
                for conn, cb in mon_combos.items()
            }
            new_s = build_updated_settings(
                base_settings=settings,
                mon_modes=modes_out,
                sync_gallery=sync_row.get_active(),
                source_dir=dir_row.get_text(),
                interval_seconds=int(iv_row.get_value()),
                crossfade_ms=int(fade_row.get_value()),
                include_videos=inc_vid_row.get_active(),
                video_probability=vid_scale.get_value() / 100.0,
                boomerang_enabled=boom_row.get_active(),
                boomerang_max_seconds=boom_scale.get_value(),
                count_weights=raw_w,
                hdr_output=HDR_OPTIONS[hdr_row.get_selected()][0],
                hdr_video_mode=HDR_VIDEO_OPTIONS[hdr_vid_row.get_selected()][0],
                glass_style=GLASS_OPTIONS[glass_row.get_selected()][0],
                temp_fallback=TEMP_FB_OPTIONS[cpu_fb_row.get_selected()][0],
                weather_enabled=wx_row.get_active(),
                music_enabled=mu_row.get_active(),
            )
            settings = new_s
            col.atomic_write(settings_path, json.dumps(new_s, ensure_ascii=False, indent=2) + "\n")
            set_systemd_autostart(auto_row.get_active())
            pf.send_control(cache, "reload")
            col.atomic_write(cache / "reload.req", f"{os.getpid()}\n")
            status_lbl.set_label("Saved and hot-reloaded into LuminaDesk.")
            if close_after:
                win.close()

        log_btn = Gtk.Button(label="Open Cache / Logs")
        log_btn.connect("clicked", _open_log)
        btn_bar.append(log_btn)

        spacer = Gtk.Box(hexpand=True)
        btn_bar.append(spacer)

        apply_btn = Gtk.Button(label="Apply & Save")
        apply_btn.add_css_class("suggested-action")
        apply_btn.connect("clicked", lambda _b: _apply(False))
        btn_bar.append(apply_btn)

        ok_btn = Gtk.Button(label="OK")
        ok_btn.connect("clicked", lambda _b: _apply(True))
        btn_bar.append(ok_btn)

        close_btn = Gtk.Button(label="Close")
        close_btn.connect("clicked", lambda _b: win.close())
        btn_bar.append(close_btn)

        if auto_close_ms > 0:
            GLib.timeout_add(auto_close_ms, lambda: (win.close(), False)[1])

        win.present()

    app.connect("activate", on_activate)
    return int(app.run([]))


def main() -> int:
    p = argparse.ArgumentParser(description="LuminaDesk Linux GTK4/Libadwaita Settings UI")
    p.add_argument("--root", type=Path, default=ROOT)
    p.add_argument("--config-dir", type=Path, default=None)
    p.add_argument("--auto-close-ms", type=int, default=0)
    args = p.parse_args()
    return open_settings_window(
        args.root.resolve(),
        auto_close_ms=args.auto_close_ms,
        config_dir=args.config_dir,
    )


if __name__ == "__main__":
    sys.exit(main())
