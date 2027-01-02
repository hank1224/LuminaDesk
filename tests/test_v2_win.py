#!/usr/bin/env python3
"""LuminaDesk v2.0 Stage 2 Windows Vertical Slice & Agent Dogfooding Tests.

Verifies:
- core/widget_renderer.py Track A (all 6 declarative blocks) & Track B (custom_image + guards)
- luminadesk.hlsl per-card WCAG AA >= 4.5:1 contrast math (with scrim_max_alpha = 0.0) & compile
- core/photoframe_win.py v2 Grid integration (photo_wall rect, effective_max_cards, zero scrim)
- core/gpu_shell.py photo_focus HDR badge contract & whitelisted action dispatcher
- End-to-end Coding Agent Dogfooding: authoring 1 Tier-1 HTTP widget + 1 Track-B custom_image
  command widget using ONLY WORKSPACE_DIR + v2_cli (zero core code changes)
"""
from __future__ import annotations

import ctypes
import json
from pathlib import Path
import sys

from PIL import Image
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core"))

import gpu_shell as gs_win  # noqa: E402
import grid_solver as gsolver  # noqa: E402
from hud_canvas import FontBank  # noqa: E402
import photoframe_win as pf  # noqa: E402
import v2_cli  # noqa: E402
import widget_renderer as wrend  # noqa: E402
import widget_runtime as wr  # noqa: E402
import workspace_paths as wp  # noqa: E402

FONTS_DIR = ROOT / "assets" / "fonts"
DEMO_DIR = ROOT / "assets" / "demo" / "photos"
SHADER_PATH = ROOT / "assets" / "shaders" / "luminadesk.hlsl"


def test_widget_renderer_all_6_declarative_blocks_and_action_hit_rects():
    fonts = FontBank(FONTS_DIR)
    payload = {
        "schema_version": 2,
        "render_mode": "declarative",
        "updated_at": 1798682935.7,
        "status": "ok",
        "header": {"title": "SYSTEM", "badge": {"text": "NORMAL", "tone": "accent"}},
        "blocks": [
            {
                "type": "metric_row",
                "items": [
                    {"label": "CPU", "value": "18%", "sub": "4.2 GHz", "progress": 0.18, "tone": "normal"},
                    {"label": "RAM", "value": "30%", "sub": "10.4 / 32 GB", "ring": 0.30, "tone": "accent"},
                ],
            },
            {"type": "progress_bar", "label": "DISK", "value_label": "62%", "progress": 0.62, "tone": "warning"},
            {"type": "sparkline", "label": "CPU 60s", "values": [12, 18, 22, 19, 25, 21, 18], "tone": "accent"},
            {
                "type": "key_value_list",
                "rows": [
                    {"key": "GPU", "value": "24% · 46°C", "tone": "normal"},
                    {"key": "NET", "value": "↓ 1.4 MiB/s", "tone": "muted"},
                ],
            },
            {"type": "text_block", "title": "Focus Session", "body": "Deep coding sprint in progress on LuminaDesk v2.", "tone": "normal"},
            {
                "type": "action_row",
                "buttons": [
                    {"id": "next", "label": "Next Photo", "action": {"type": "core.photo_next"}},
                    {"id": "mute", "label": "Mute", "action": {"type": "core.photo_toggle_audio"}},
                ],
            },
        ],
    }

    for w_px, h_px in ((210, 210), (440, 210), (440, 440), (880, 440)):
        rw, rh, rgba, rects = wrend.render_widget_card(
            w_px, h_px, payload, scale=1.25, corner_radius_px=24, fonts=fonts
        )
        assert (rw, rh) == (w_px, h_px)
        assert len(rgba) == w_px * h_px * 4
        assert any(b != 0 for b in rgba), "Rendered widget RGBA must not be blank"
        assert len(rects) == 2
        for r in rects:
            bx, by, bw, bh = r["rect"]
            assert 0 <= bx < w_px and 0 <= by < h_px
            assert bw > 20 and bh > 16
            assert bx + bw <= w_px and by + bh <= h_px


def test_widget_renderer_track_b_custom_image_and_guards(tmp_path):
    fonts = FontBank(FONTS_DIR)
    wdir = tmp_path / "widgets" / "user.chart"
    assets = wdir / "assets"
    assets.mkdir(parents=True)
    chart_png = assets / "chart.png"
    Image.new("RGBA", (300, 160), (64, 180, 255, 255)).save(chart_png)

    for fit in ("contain", "cover", "fill"):
        out_ok = {
            "schema_version": 2,
            "render_mode": "custom_image",
            "updated_at": 100.0,
            "status": "ok",
            "image": {"path": "assets/chart.png", "format": "png", "fit": fit, "padding_pt": 10},
        }
        w_px, h_px, rgba, rects = wrend.render_widget_card(
            360, 200, out_ok, scale=1.0, corner_radius_px=20, fonts=fonts, widget_dir=wdir
        )
        assert (w_px, h_px) == (360, 200)
        assert len(rgba) == 360 * 200 * 4
        assert any(b != 0 for b in rgba)
        assert rects == []

    # Path traversal MUST gracefully fall back to error card without raising
    out_bad = {
        "schema_version": 2,
        "render_mode": "custom_image",
        "updated_at": 100.0,
        "status": "ok",
        "image": {"path": "../../secrets.json", "format": "png", "fit": "contain", "padding_pt": 0},
    }
    w_px, h_px, rgba_err, _ = wrend.render_widget_card(
        360, 200, out_bad, scale=1.0, corner_radius_px=20, fonts=fonts, widget_dir=wdir
    )
    assert len(rgba_err) == w_px * h_px * 4
    assert any(b != 0 for b in rgba_err)


def test_hlsl_wcag_aa_contrast_floor_math_and_compile():
    """Verify exact HLSL PSGlass WCAG AA formula guarantees >= 4.5:1 across all backdrop luminances."""
    for dark_mode in (True, False):
        base_lin_lum = 0.007 if dark_mode else 0.92
        text_lin_lum = 1.0 if dark_mode else 0.008
        for step in range(0, 101, 5):
            bg_lin_lum = step / 100.0
            if dark_mode:
                wcag_floor = max(0.0, min(1.0, (bg_lin_lum - 0.165) / max(0.001, bg_lin_lum - base_lin_lum)))
            else:
                wcag_floor = max(0.0, min(1.0, (0.30 - bg_lin_lum) / max(0.001, base_lin_lum - bg_lin_lum)))
            # Test across all 3 Liquid Glass styles (regular=0, clear=1, frosted=2)
            for style_bias in (-0.14, 0.0, 0.16):
                if dark_mode:
                    t = max(0.0, min(1.0, (bg_lin_lum - 0.06) * 3.0))
                    adaptive = max(0.0, min(1.0, (0.32 + (0.54 - 0.32) * t) + style_bias))
                else:
                    t = max(0.0, min(1.0, (0.45 - bg_lin_lum) * 2.4))
                    adaptive = max(0.0, min(1.0, (0.46 + (0.64 - 0.46) * t) + style_bias))
                final_floor = max(adaptive, wcag_floor)
                out_lum = bg_lin_lum * (1.0 - final_floor) + base_lin_lum * final_floor
                hi = max(text_lin_lum, out_lum)
                lo = min(text_lin_lum, out_lum)
                contrast = (hi + 0.05) / (lo + 0.05)
                assert contrast >= 4.5, f"WCAG AA failed: dark={dark_mode} bg={bg_lin_lum} bias={style_bias} contrast={contrast:.2f}"

    # Verify modified HLSL still compiles cleanly via Microsoft d3dcompiler_47.dll
    d3dc = ctypes.WinDLL("d3dcompiler_47.dll")
    d3dc.D3DCompile.argtypes = [
        ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p,
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p,
        ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
    ]
    d3dc.D3DCompile.restype = ctypes.c_long
    src = SHADER_PATH.read_bytes()
    for entry, target in ((b"PSGlass", b"ps_5_0"), (b"PSBakeGradient", b"ps_5_0"), (b"PSHud", b"ps_5_0")):
        blob = ctypes.c_void_p()
        err = ctypes.c_void_p()
        hr = d3dc.D3DCompile(src, len(src), b"luminadesk.hlsl", None, None, entry, target, 0, 0, ctypes.byref(blob), ctypes.byref(err))
        assert hr == 0, f"HLSL compile failed for {entry.decode()}"


def test_photoframe_win_v2_grid_zero_scrim_and_effective_max_cards(tmp_path):
    cache = tmp_path / "cache"
    lib = pf.MediaLibrary()
    lib.scan(DEMO_DIR, cache=cache)
    geocoder = pf.ReverseGeocoder(cache / "geo.json")

    settings = wp.default_v2_settings()
    settings["photo_frame"]["source_dir"] = str(DEMO_DIR)
    settings["photo_frame"]["include_videos"] = False
    settings["photo_frame"]["count_weights"] = [0, 0, 0, 0, 50, 50]  # Force 5-6 cards if unclamped!

    # Compact photo_wall (3x3 inside 7x4 -> area_ratio = 9/28 = 0.32 < 0.50 -> effective_max_cards == 2)
    mon = {"connector": "DISPLAY1", "primary": True, "physical_w": 1920, "physical_h": 1080, "scale": 1.25, "taskbar_h": 60}
    mon_cfg = {
        "enabled": True,
        "reserved_zones": [],
        "photo_wall": {"enabled": True, "col": 2, "row": 0, "w": 4, "h": 3, "max_cards_override": None},
        "widgets": [{"instance_id": "clock_1", "widget_id": "builtin.clock", "size": "medium", "col": 0, "row": 0}],
    }
    solved_mon = gsolver.solve_monitor_layout(mon, mon_cfg, os_name="windows")
    max_cards = solved_mon["photo_wall"]["effective_max_cards"]
    assert max_cards in (2, 4)

    res = pf.prepare_next_frame(
        lib, geocoder, settings, cache,
        monitor=mon, layout_mode="v2_grid", allow_video=False, v2_mon_layout=solved_mon,
    )
    payload = res["payload"]
    assert payload["gradient"]["scrim_max_alpha"] == 0.0
    assert payload["hud_rect_phys"] == {"x": 0, "y": 0, "w": 0, "h": 0}
    assert payload["v2_grid"] is not None
    assert payload["v2_grid"]["scrim_max_alpha"] == 0.0
    assert 1 <= len(payload["items"]) <= max_cards

    pw_r = solved_mon["photo_wall"]["rect_phys"]
    for it in payload["items"]:
        sl = it["slot_phys"]
        assert sl["x"] >= pw_r["x"] - 1 and sl["y"] >= pw_r["y"] - 1
        assert sl["x"] + sl["w"] <= pw_r["x"] + pw_r["w"] + 2
        assert sl["y"] + sl["h"] <= pw_r["y"] + pw_r["h"] + 2


def test_photo_focus_event_strict_output_aware_hdr_badge_and_action_whitelist():
    frame = {
        "items": [
            {"kind": "photo", "is_hdr": True, "date_display": "Oct 12, 2026", "location": "Taipei", "camera": "iPhone 16 Pro"},
            {"kind": "photo", "is_hdr": False, "date_display": "Oct 13, 2026", "location": "Tokyo", "camera": "iPhone 16 Pro"},
        ]
    }
    ev_hdr_on_hdr = gs_win.build_photo_focus_event(frame, 0, display_hdr=True, video_muted=True, has_audible_media=False)
    ev_hdr_on_sdr = gs_win.build_photo_focus_event(frame, 0, display_hdr=False, video_muted=True, has_audible_media=False)
    ev_sdr_on_hdr = gs_win.build_photo_focus_event(frame, 1, display_hdr=True, video_muted=True, has_audible_media=False)
    assert ev_hdr_on_hdr["is_hdr_badge_visible"] is True
    assert ev_hdr_on_sdr["is_hdr_badge_visible"] is False
    assert ev_sdr_on_hdr["is_hdr_badge_visible"] is False

    # Action whitelist enforcement
    called = []
    assert gs_win.dispatch_whitelisted_action({"type": "core.photo_next"}, on_photo_next=lambda: called.append("next")) is True
    assert gs_win.dispatch_whitelisted_action({"type": "core.photo_toggle_audio"}, on_photo_toggle_audio=lambda: called.append("audio")) is True
    assert gs_win.dispatch_whitelisted_action({"type": "core.photo_toggle_pause"}, on_photo_toggle_pause=lambda: called.append("pause")) is True
    assert gs_win.dispatch_whitelisted_action({"type": "core.widget_refresh"}, instance_id="w1", on_widget_refresh=lambda i: called.append(f"ref:{i}")) is True
    assert gs_win.dispatch_whitelisted_action({"type": "core.open_url", "url": "https://github.com/hank1224"}, on_open_url=lambda u: called.append(u)) is True
    assert called == ["next", "audio", "pause", "ref:w1", "https://github.com/hank1224"]

    # Blocked unsafe actions
    assert gs_win.dispatch_whitelisted_action({"type": "core.open_url", "url": "javascript:alert(1)"}, on_open_url=lambda u: called.append(u)) is False
    assert gs_win.dispatch_whitelisted_action({"type": "shell.exec", "cmd": "calc.exe"}) is False


def test_agent_dogfooding_two_custom_widgets_end_to_end(tmp_path, capsys):
    """Dogfooding Gate (Spec §9 & Stage 2): Author 2 custom widgets inside WORKSPACE_DIR ONLY."""
    ws_dir = tmp_path / "workspace"
    cache_dir = tmp_path / "cache"
    fonts = FontBank(FONTS_DIR)

    # 1. Agent bootstraps clean v2 workspace & reads CUSTOMIZE.md
    assert v2_cli.main(["init-workspace", "--workspace", str(ws_dir), "--os", "windows", "--json"]) == 0
    capsys.readouterr()
    assert (ws_dir / "CUSTOMIZE.md").is_file()

    # 2. Agent adds secret into secrets.json
    wp.atomic_write_json(ws_dir / "secrets.json", {"DOGFOOD_API_KEY": "df_secret_token_4242"})

    # 3. Custom Widget #1: Tier 1 cross-platform HTTP + Declarative
    w1_dir = ws_dir / "widgets" / "user.sprint_pulse"
    w1_dir.mkdir(parents=True)
    wp.atomic_write_json(
        w1_dir / "widget.json",
        {
            "schema_version": 2,
            "id": "user.sprint_pulse",
            "name": "Sprint Pulse",
            "version": "1.0.0",
            "author": "agent-dogfood",
            "min_engine_version": "2.0.0",
            "platforms": ["windows", "macos", "linux"],
            "supported_sizes": ["medium"],
            "render_mode": "declarative",
            "refresh_seconds": 60,
            "timeout_seconds": 5,
            "source": {
                "type": "http",
                "url": "https://api.example.invalid/sprint",
                "headers": {"Authorization": "Bearer ${secret:DOGFOOD_API_KEY}"},
                "mapping": {"title": "SPRINT", "primary_metric": "$.open_tasks", "subtitle": "$.milestone"},
            },
            "actions": {"on_click": {"type": "core.open_url", "url": "https://github.com/hank1224/LuminaDesk"}},
        },
    )

    # 4. Custom Widget #2: Tier 2 Command + Track B custom_image (real Pillow chart)
    w2_dir = ws_dir / "widgets" / "user.focus_chart"
    (w2_dir / "assets").mkdir(parents=True)
    (w2_dir / "render_chart.py").write_text(
        "import json\n"
        "from pathlib import Path\n"
        "from PIL import Image, ImageDraw\n"
        "out_png = Path('assets') / 'focus.png'\n"
        "im = Image.new('RGBA', (360, 180), (16, 22, 34, 220))\n"
        "dr = ImageDraw.Draw(im)\n"
        "for i, h in enumerate((40, 85, 110, 72, 130, 95, 145)):\n"
        "    x0 = 24 + i * 46\n"
        "    dr.rounded_rectangle([x0, 160 - h, x0 + 30, 160], radius=6, fill=(255, 131, 171, 240))\n"
        "im.save(out_png)\n"
        "print(json.dumps({\n"
        "    'schema_version': 2,\n"
        "    'render_mode': 'custom_image',\n"
        "    'updated_at': 1798682935.0,\n"
        "    'status': 'ok',\n"
        "    'image': {'path': 'assets/focus.png', 'format': 'png', 'fit': 'contain', 'padding_pt': 8},\n"
        "    'accessibility_label': '7-day focus bar chart'\n"
        "}))\n",
        encoding="utf-8",
    )
    wp.atomic_write_json(
        w2_dir / "widget.json",
        {
            "schema_version": 2,
            "id": "user.focus_chart",
            "name": "Focus Chart",
            "version": "1.0.0",
            "author": "agent-dogfood",
            "min_engine_version": "2.0.0",
            "platforms": ["windows", "macos", "linux"],
            "supported_sizes": ["medium"],
            "render_mode": "custom_image",
            "refresh_seconds": 30,
            "timeout_seconds": 8,
            "source": {"type": "command", "argv": [sys.executable, "render_chart.py"]},
        },
    )

    # 5. Mount both custom widgets into layout.json alongside built-ins
    layout = wp.read_json(ws_dir / "layout.json")
    layout["monitors"]["primary"]["widgets"] = [
        {"instance_id": "clock_1", "widget_id": "builtin.clock", "size": "medium", "col": 0, "row": 0},
        {"instance_id": "sprint_1", "widget_id": "user.sprint_pulse", "size": "medium", "col": 0, "row": 1},
        {"instance_id": "chart_1", "widget_id": "user.focus_chart", "size": "medium", "col": 0, "row": 2},
        {"instance_id": "photo_1", "widget_id": "builtin.photo_info", "size": "large", "col": 0, "row": 3},
    ]
    wp.atomic_write_json(ws_dir / "layout.json", layout)

    # 6. Run mandatory self-check CLI commands
    assert v2_cli.main(["validate-layout", "--workspace", str(ws_dir), "--os", "windows", "--json"]) == 0
    lay_res = json.loads(capsys.readouterr().out)
    assert lay_res["ok"] is True and lay_res["warnings"] == []

    # Validate Tier 1 manifest (--no-dry-run since api.example.invalid is offline) + Track B full dry-run!
    assert v2_cli.main(["validate-widget", "user.sprint_pulse", "--workspace", str(ws_dir), "--no-dry-run", "--json"]) == 0
    capsys.readouterr()
    assert v2_cli.main(["validate-widget", "user.focus_chart", "--workspace", str(ws_dir), "--cache", str(cache_dir), "--json"]) == 0
    w2_res = json.loads(capsys.readouterr().out)
    assert w2_res["ok"] is True and (w2_dir / "assets" / "focus.png").is_file()

    # 7. Run WidgetScheduler + WidgetRenderer end-to-end with mocked HTTP fetcher
    def mock_http(url, headers, timeout):
        assert headers["Authorization"] == "Bearer df_secret_token_4242"
        return json.dumps({"open_tasks": 7, "milestone": "v2.0 Stage 2"}).encode("utf-8")

    sched = wr.WidgetScheduler(ws_dir, cache_dir, os_name="windows", http_fetcher=mock_http)
    try:
        sched.register_instances(layout["monitors"]["primary"]["widgets"])
        sched.tick(context={"photo_focus": {"date": "Jan 2, 2027", "is_hdr_badge_visible": True}}, now=0.0)
        sched.wait_inflight(timeout=8.0)
        snap = sched.snapshot()
        assert snap["sprint_1"]["status"] == "ok"
        assert snap["sprint_1"]["blocks"][0]["items"][0]["value"] == "7"
        assert snap["chart_1"]["status"] == "ok"
        assert snap["chart_1"]["render_mode"] == "custom_image"

        # Render both custom widgets to premultiplied RGBA buffers
        w1, h1, rgba1, _ = wrend.render_widget_card(400, 190, snap["sprint_1"], scale=1.25, fonts=fonts)
        w2, h2, rgba2, _ = wrend.render_widget_card(400, 190, snap["chart_1"], scale=1.25, fonts=fonts, widget_dir=w2_dir, cache_dir=cache_dir)
        assert len(rgba1) == w1 * h1 * 4 and any(b != 0 for b in rgba1)
        assert len(rgba2) == w2 * h2 * 4 and any(b != 0 for b in rgba2)
    finally:
        sched.shutdown()

    # 8. Signal hot-reload
    assert v2_cli.main(["reload", "--cache", str(cache_dir), "--json"]) == 0
    capsys.readouterr()
    assert (cache_dir / "reload.req").is_file()


def test_honest_affordance_and_grid_editor_presets():
    import grid_editor_ui as ge_ui

    # Honest Affordance Guard: passive display cards never lift; clickable cards do
    assert gs_win._is_v2_widget_interactive({"on_click": None, "action_rects": []}) is False
    assert gs_win._is_v2_widget_interactive({"on_click": {"type": "core.open_url"}, "action_rects": []}) is True
    assert gs_win._is_v2_widget_interactive({"on_click": None, "action_rects": [{"id": "next"}]}) is True

    # All 4 quiet layout presets solve with zero warnings across multiple real monitor dimensions
    monitors = [
        {"connector": "DISPLAY1", "primary": True, "physical_w": 2560, "physical_h": 1440, "scale": 1.25, "taskbar_h": 60},
        {"connector": "DISPLAY2", "primary": False, "physical_w": 1920, "physical_h": 1080, "scale": 1.0, "taskbar_h": 48},
        {"connector": "LAPTOP", "primary": True, "physical_w": 1920, "physical_h": 1080, "scale": 1.25, "taskbar_h": 60},
    ]
    for mon in monitors:
        grid = gsolver.compute_grid_metrics(mon, os_name="windows")
        for preset in ("left_quiet", "right_dock", "bottom_bar", "full_bleed"):
            mcfg = ge_ui.build_layout_preset(preset, grid)
            solved = gsolver.solve_monitor_layout(mon, mcfg, os_name="windows")
            assert solved["warnings"] == [], f"{mon['connector']} {preset}: {solved['warnings']}"
            assert solved["scrim_max_alpha"] == 0.0
