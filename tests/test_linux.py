"""Automated test suite for LuminaDesk Linux Platform & Cross-Platform Shared Core.

Enforces docs/hdr-sdr-spec.md and docs/architecture.md invariants on Linux:
- Single Source of Truth HDR->SDR video tonemapping (npl=130, hable, desat=0, iec61966-2-1, m=gbr:r=pc)
- Live FFmpeg 10-bit HLG, 10-bit PQ, and 8-bit BT.709 SDR reference swatch verification
- 1-6 card collage solver & gallery_only zero-whitespace layout geometry
- Spatial RBF gradient anchors & Material You WCAG AA >= 4.5:1 contrast
- RotationScheduler occlusion freeze + 15s reveal grace
- Fair single-video shuffle-bag distribution across monitors
- Output-aware HDR badge contract (4 conditions strictly enforced)
- CWA Chinese -> English weather translation & cache auto-translation
- Live Linux telemetry (/proc/stat, /proc/meminfo, hwmon, cpufreq, NVML/sysfs)
- Direct libheif.so.1 HEIC Gain Map + 16-bit planar PQ composition (rgba64le)
- Boomerang ping-pong sequence & clip generation
- GLSL shader structure validation & GTK4 Settings UI logic
- Windows core modules syntax parity check (zero regressions)
"""
from __future__ import annotations

import array
import hashlib
import json
import os
from pathlib import Path
import py_compile
import shutil
import subprocess
import sys
import tarfile
import time

from PIL import Image
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core"))
sys.path.insert(0, str(ROOT / "platforms" / "linux" / "core"))

import collage_core as cc  # noqa: E402
import collector_linux as col  # noqa: E402
import color_spec as cs  # noqa: E402
import hud_canvas as hc  # noqa: E402
import photoframe_linux as pf  # noqa: E402
import settings_ui_linux as sui  # noqa: E402
import video_linux as vlin  # noqa: E402


def test_shared_core_syntax_including_windows_modules():
    """Ensure shared refactor introduces zero syntax regressions in Windows modules."""
    for rel in (
        "core/color_spec.py",
        "core/collage_core.py",
        "core/video_win.py",
        "core/collector_win.py",
        "core/photoframe_win.py",
        "core/hud_canvas.py",
        "platforms/linux/core/collector_linux.py",
        "platforms/linux/core/video_linux.py",
        "platforms/linux/core/photoframe_linux.py",
        "platforms/linux/core/settings_ui_linux.py",
        "platforms/linux/scripts/verify_linux.py",
    ):
        py_compile.compile(str(ROOT / rel), doraise=True)


def test_alert_hysteresis():
    st = cs.AlertState({"warning": 80, "critical": 95, "hold_seconds": 3, "hysteresis": 5})
    assert st.update(50, 0.0) == "normal"
    assert st.update(85, 1.0) == "normal"
    assert st.update(85, 4.1) == "warning"
    assert st.update(77, 5.0) == "warning"
    assert st.update(74, 6.0) == "normal"
    assert st.update(None, 7.0) == "unknown"


def test_cwa_weather_english_translation_and_cache():
    cases = [
        ("晴", None, "Clear"),
        ("晴時多雲", None, "Mostly Clear"),
        ("多雲時晴", None, "Partly Clear"),
        ("多雲", None, "Partly Cloudy"),
        ("多雲時陰", None, "Mostly Cloudy"),
        ("陰", None, "Cloudy"),
        ("陰有雨", None, "Cloudy, Rain"),
        ("陰有大雨", None, "Cloudy, Heavy Rain"),
        ("多雲有陣雨", None, "Partly Cloudy, Showers"),
        ("陰有雷陣雨", None, "Cloudy, Thundershowers"),
        ("-99", "04", "Partly Cloudy"),
        ("", "15", "Partly Cloudy, Thundershowers"),
        ("-99", None, "Fair"),
    ]
    for raw_zh, wx_code, expected in cases:
        out = cs.translate_cwa_weather(raw_zh, wx_code=wx_code)
        assert out == expected, f"Expected {expected!r} for {raw_zh!r}/{wx_code!r}, got {out!r}"
        assert all(32 <= ord(c) <= 126 for c in out)

    cached = col.valid_weather_cache({
        "temperature": 18.0, "feels": 17.0, "humidity": 65.0,
        "rain": 0.0, "wind": 3.0, "fetched_at": time.time(),
        "description": "陰", "direction": "E",
    })
    assert cached is not None and cached["description"] == "Cloudy"


def test_hdr_video_sdr_tonemap_ssot_and_ffmpeg_swatches():
    """Enforce docs/hdr-sdr-spec.md invariants on Linux with live FFmpeg 10-bit HLG/PQ/8-bit SDR swatches."""
    assert cs.HDR_TO_SDR_NPL == 130
    assert cs.HDR_TO_SDR_TONEMAP == "hable"
    assert cs.HDR_TO_SDR_DESAT == 0
    assert cs.HDR_TO_SDR_OUTPUT_TRC == "iec61966-2-1"
    assert vlin.build_hdr_to_sdr_tonemap_vf is cs.build_hdr_to_sdr_tonemap_vf

    vf_rgba = cs.build_hdr_to_sdr_tonemap_vf("rgba")
    vf_rgb24 = cs.build_hdr_to_sdr_tonemap_vf("rgb24")
    assert "npl=130" in vf_rgba and "tonemap=hable:desat=0" in vf_rgba
    assert "t=iec61966-2-1:m=gbr:r=pc" in vf_rgba
    assert vf_rgba.endswith("format=rgba") and vf_rgb24.endswith("format=rgb24")

    # Verify video_linux.py does NOT duplicate hardcoded zscale filter strings
    vlin_src = (ROOT / "platforms" / "linux" / "core" / "video_linux.py").read_text(encoding="utf-8")
    assert "zscale=t=linear" not in vlin_src
    assert "build_hdr_to_sdr_tonemap_vf" in vlin_src

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg not installed")

    w, h = 500, 40

    def _make_yuv420p10(signals):
        y = array.array("H", [0] * (w * h))
        for i, s in enumerate(signals):
            val = int(round(64 + s * 876))
            for r in range(h):
                off = r * w + i * 100
                for c in range(100):
                    y[off + c] = val
        uv = array.array("H", [512] * ((w // 2) * (h // 2)))
        return y.tobytes() + uv.tobytes() + uv.tobytes()

    def _run_swatches(pix_fmt, raw, vf):
        proc = subprocess.run(
            [
                ffmpeg, "-v", "error", "-f", "rawvideo", "-pix_fmt", pix_fmt,
                "-s", f"{w}x{h}", "-i", "pipe:0", "-vf", vf,
                "-f", "rawvideo", "-pix_fmt", "rgba", "pipe:1",
            ],
            input=raw, capture_output=True, check=False,
        )
        assert proc.returncode == 0 and len(proc.stdout) == w * h * 4
        return [proc.stdout[(20 * w + i * 100 + 50) * 4] for i in range(5)]

    raw_hlg = _make_yuv420p10([0.0, 0.38, 0.50, 0.75, 1.00])
    hlg_out = _run_swatches(
        "yuv420p10le", raw_hlg,
        f"setparams=color_primaries=bt2020:color_trc=arib-std-b67:colorspace=bt2020nc:range=tv,{vf_rgba}",
    )
    assert hlg_out[0] <= 2
    assert 96 <= hlg_out[2] <= 118
    assert 165 <= hlg_out[3] <= 198
    assert 240 <= hlg_out[4] <= 255

    def _nits_to_pq(nits):
        L = nits / 10000.0
        m1, m2 = 2610.0 / 16384.0, 2523.0 / 32.0
        c1, c2, c3 = 3424.0 / 4096.0, 2413.0 / 128.0, 2392.0 / 128.0
        lm1 = L ** m1
        return ((c1 + c2 * lm1) / (1.0 + c3 * lm1)) ** m2

    raw_pq = _make_yuv420p10([_nits_to_pq(n) for n in (0.0, 18.0, 100.0, 203.0, 1000.0)])
    pq_out = _run_swatches(
        "yuv420p10le", raw_pq,
        f"setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc:range=tv,{vf_rgba}",
    )
    assert pq_out[0] <= 2
    assert 120 <= pq_out[2] <= 155
    assert 165 <= pq_out[3] <= 198
    assert 240 <= pq_out[4] <= 255

    y8 = bytearray(w * h)
    for i, val in enumerate((16, 64, 126, 180, 235)):
        for r in range(h):
            off = r * w + i * 100
            y8[off:off + 100] = bytes([val]) * 100
    uv8 = bytes([128]) * ((w // 2) * (h // 2))
    sdr_out = _run_swatches(
        "yuv420p", bytes(y8) + uv8 + uv8,
        f"setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv,scale={w}:{h}:flags=lanczos+accurate_rnd+full_chroma_int,format=rgba",
    )
    assert sdr_out[0] <= 2 and 124 <= sdr_out[2] <= 132 and sdr_out[4] >= 253


def test_collage_1_to_6_and_gallery_only_zero_whitespace():
    settings = col.read_json(ROOT / "config" / "settings.example.json")
    mon_dp = dict(connector="DP-2", primary=True, x=1920, y=0, scale=1.25, physical_w=2560, physical_h=1440, taskbar_h=60, hdr_active=True)
    hud_r, gal_r = cc.compute_layout_geometry(mon_dp, settings, layout_mode="gallery_only")
    assert hud_r == (0, 0, 0, 0)
    assert gal_r[0] == round(44 * 1.25)

    img = Image.new("RGB", (400, 300), (24, 90, 140))
    grad, theme = cc.compute_spatial_gradient_and_theme([img], [gal_r], mon_dp, settings, layout_mode="gallery_only")
    assert grad["scrim_max_alpha"] == 0.0
    assert grad["hud_right_norm"] == 0.0
    assert theme["text_contrast"] >= 4.5
    assert theme["accent_contrast"] >= 4.5

    for n in range(1, 7):
        items = [
            dict(
                srgb=Image.new("RGB", (3024 if i % 2 == 0 else 4032, 4032 if i % 2 == 0 else 3024), (40 + i * 25, 80, 140)),
                entry={"path": f"p{i}.heic"},
            )
            for i in range(n)
        ]
        ordered, slots = cc.solve_collage(items, gal_r, gap=24)
        assert len(ordered) == n and len(slots) == n
        gx, gy, gw, gh = gal_r
        for sx, sy, sw, sh in slots:
            assert sw > 0 and sh > 0
            assert sx >= gx - 1 and sy >= gy - 1
            assert sx + sw <= gx + gw + 2 and sy + sh <= gy + gh + 2


def test_rotation_scheduler_and_fair_video_bag():
    sched = cc.RotationScheduler(reveal_grace_seconds=15.0)
    assert sched.step(["HDMI-1", "DP-2"], set(), interval=600.0, dt_sec=0.1) == ["HDMI-1", "DP-2"]
    sched.reset("HDMI-1", 600.0)
    sched.reset("DP-2", 600.0)

    for _ in range(598):
        assert sched.step(["HDMI-1"], set(), interval=600.0, dt_sec=1.0) == []
    # Occluded -> countdown completely frozen
    for _ in range(120):
        assert sched.step(["HDMI-1"], {"HDMI-1"}, interval=600.0, dt_sec=1.0) == []
    assert pytest.approx(sched.remaining["HDMI-1"], abs=0.05) == 2.0
    # Uncovered -> 15s grace window prevents abrupt jump
    assert sched.step(["HDMI-1"], set(), interval=600.0, dt_sec=0.1) == []
    assert sched.remaining["HDMI-1"] >= 15.0

    bag: list[str] = []
    mons = ["HDMI-1", "DP-2"]
    picks = [cc.pick_fair_video_monitor(mons, mons, bag) for _ in range(20)]
    assert picks.count("HDMI-1") == 10 and picks.count("DP-2") == 10


def test_output_aware_hdr_badge_contract():
    renderer = hc.HudCanvasRenderer(ROOT / "assets" / "fonts")
    hdr_item = {
        "kind": "photo", "date": "01 Jan 2027", "time": "14:30", "weekday": "Fri",
        "location": "Taipei, Taiwan", "device": "iPhone 17 Pro Max",
        "specs": "24mm f/1.78", "format": "HEIC", "megapixels": "24MP",
        "resolution": "4284×5712", "file_size": "2.1 MB",
        "is_hdr": True, "gainmap_path": "/tmp/fake/card_0.gain",
    }
    vid_item = dict(hdr_item, kind="video", is_hdr=False, gainmap_path="")
    frame_p = {"theme": {"mode": "dark", "accent": "FF83AB"}, "items": [hdr_item]}
    frame_v = {"theme": {"mode": "dark", "accent": "FF83AB"}, "items": [vid_item]}

    img_hdr = renderer.render_image(480, 944, settings={}, state=None, music=None, frame=frame_p, photo_display_hdr=True)
    img_sdr = renderer.render_image(480, 944, settings={}, state=None, music=None, frame=frame_p, photo_display_hdr=False)
    img_vh = renderer.render_image(480, 944, settings={}, state=None, music=None, frame=frame_v, photo_display_hdr=True)
    img_vs = renderer.render_image(480, 944, settings={}, state=None, music=None, frame=frame_v, photo_display_hdr=False)

    assert img_hdr.crop((350, 720, 460, 750)).tobytes() != img_sdr.crop((350, 720, 460, 750)).tobytes()
    assert img_vh.crop((350, 720, 460, 750)).tobytes() == img_vs.crop((350, 720, 460, 750)).tobytes()


def test_linux_telemetry_collector_live():
    cpu = col.CPU()
    net = col.Network("auto")
    net.sample(time.monotonic())
    time.sleep(0.15)
    c_val = cpu.sample()
    assert c_val is not None and 0.0 <= c_val <= 100.0

    ram = col.sample_memory()
    assert ram["total"] and ram["total"] > 1_000_000_000
    assert 0.0 < ram["percent"] < 100.0

    clk = col.sample_cpu_clock_ghz()
    assert clk is not None and 0.4 <= clk <= 7.5

    temp = col.CPUTemperature("auto").sample(time.monotonic())
    assert temp["clock_ghz"] is not None

    gpu = col.GPU()
    try:
        g_val = gpu.sample()
        if g_val["vram_total"] is not None:
            assert g_val["vram_total"] > 500_000_000
            assert g_val["celsius"] is not None and 10.0 <= g_val["celsius"] <= 115.0
    finally:
        gpu.close()


def test_linux_16bit_pq_hdr_pipeline_and_demo_bundle(tmp_path):
    # 1. Verify pure 16-bit planar FFmpeg PQ composition emits exact rgba64le size
    base = Image.new("RGB", (64, 48), (180, 140, 90))
    gain = Image.new("L", (64, 48), 220)
    mask = pf.make_rounded_mask((64, 48), 12)
    out_raw = tmp_path / "test_hdr.rgba16"
    ok = pf.compose_hdr_pq_raw(base, gain, mask, out_raw, sdr_white_nits=203.0, headroom=2.55)
    assert ok and out_raw.stat().st_size == 64 * 48 * 8

    # 2. Verify end-to-end prepare_next_frame on built-in demo photos for both modes
    demo_dir = ROOT / "assets" / "demo" / "photos"
    lib = pf.MediaLibrary()
    lib.scan(demo_dir)
    assert len(lib.photos) >= 1
    geo = pf.ReverseGeocoder(tmp_path / "geo.json")
    cfg = col.read_json(ROOT / "config" / "settings.example.json")

    mon_hud = dict(connector="HDMI-1", primary=False, x=0, y=0, scale=1.0, physical_w=1920, physical_h=1080, taskbar_h=48, hdr_active=False)
    b_hud = pf.prepare_next_frame(lib, geo, cfg, tmp_path, monitor=mon_hud, layout_mode="hud_and_gallery", allow_video=False)
    assert b_hud["payload"]["layout_mode"] == "hud_and_gallery"
    assert b_hud["payload"]["hud_rect_phys"]["w"] > 0
    assert Path(b_hud["payload"]["items"][0]["card_png_path"]).is_file()

    mon_wall = dict(connector="DP-2", primary=True, x=1920, y=0, scale=1.25, physical_w=2560, physical_h=1440, taskbar_h=60, hdr_active=True)
    b_wall = pf.prepare_next_frame(lib, geo, cfg, tmp_path, monitor=mon_wall, layout_mode="gallery_only", allow_video=False)
    assert b_wall["payload"]["layout_mode"] == "gallery_only"
    assert b_wall["payload"]["hud_rect_phys"] == {"x": 0, "y": 0, "w": 0, "h": 0}
    assert b_wall["payload"]["gradient"]["scrim_max_alpha"] == 0.0


def test_boomerang_sequence_and_glsl_shaders_and_settings_builder():
    assert cs.build_boomerang_sequence(0) == []
    assert cs.build_boomerang_sequence(5) == [0, 1, 2, 3, 4, 3, 2, 1]
    assert cs.compute_video_loop_dim(5.0, 10.0) == pytest.approx(1.0)
    assert 0.28 < cs.compute_video_loop_dim(9.75, 10.0) < 0.99

    glsl_src = (ROOT / "assets" / "shaders" / "luminadesk.glsl").read_text(encoding="utf-8")
    for sym in ("eval_spatial_rbf", "kawase_downsample", "kawase_upsample", "eval_liquid_glass_panel", "p3_linear_to_scrgb", "triangular_dither"):
        assert sym in glsl_src

    ext_dir = ROOT / "platforms" / "linux" / "gnome-extension" / "luminadesk@local"
    meta = json.loads((ext_dir / "metadata.json").read_text(encoding="utf-8"))
    assert meta["uuid"] == "luminadesk@local"
    assert "50" in meta["shell-version"]
    for js_file in ("extension.js", "monitorHost.js", "shaders.js", "hudPainter.js", "videoBridge.js", "panelMenu.js"):
        assert (ext_dir / js_file).is_file()

    # Settings UI builder & weight normalization
    pcts = cc.normalize_percentages([20, 30, 22, 14, 9, 5])
    assert pytest.approx(sum(pcts), abs=1e-6) == 100.0
    updated = sui.build_updated_settings(
        base_settings={"monitors": {}, "photo_frame": {}},
        mon_modes={"HDMI-1": "hud_and_gallery", "DP-2": "gallery_only"},
        sync_gallery=False,
        source_dir="assets/demo/photos",
        interval_seconds=600,
        crossfade_ms=1400,
        include_videos=True,
        video_probability=0.22,
        boomerang_enabled=True,
        boomerang_max_seconds=5.0,
        count_weights=[20, 30, 22, 14, 9, 5],
        hdr_output="auto",
        hdr_video_mode="auto",
        glass_style="regular",
        temp_fallback="clock",
        weather_enabled=True,
        music_enabled=True,
    )
    assert updated["monitors"]["HDMI-1"]["mode"] == "hud_and_gallery"
    assert updated["monitors"]["DP-2"]["mode"] == "gallery_only"
    assert updated["glass"]["style"] == "regular"
    assert updated["photo_frame"]["hdr_video_mode"] == "auto"


def test_native_hdr_video_argv_linear_loop_dim_and_10bit_boomerang(tmp_path):
    """Verify Wayland Vulkan 10-bit PQ HDR video argv, 1:1 HiDPI sizing, LINEAR loop dim, and 10-bit HDR Boomerang."""
    mon_hdr = dict(connector="DP-2", scale=1.25, hdr_active=True)
    mon_sdr = dict(connector="HDMI-1", scale=1.0, hdr_active=False)

    # 1. HDR video on HDR monitor (auto mode) -> Vulkan waylandvk 10-bit PQ + calibrated peak + 1:1 physical geometry
    argv_hdr, use_hdr, peak = vlin.build_mpv_argv(
        video_path="/tmp/test.mov",
        slot_logical=(44, 86, 523, 931),
        slot_phys=(55, 108, 654, 1164),
        duration=15.0,
        monitor=mon_hdr,
        pf_cfg={"hdr_output": "auto", "hdr_video_mode": "auto"},
        source_is_hdr=True,
        sdr_white_nits=203.0,
        headroom=2.55,
        cache_dir=tmp_path,
    )
    assert use_hdr is True
    assert peak == 518
    assert "--hidpi-window-scale=no" in argv_hdr
    assert "--geometry=654x1164" in argv_hdr
    assert "--gpu-api=vulkan" in argv_hdr
    assert "--gpu-context=waylandvk" in argv_hdr
    assert "--target-colorspace-hint=yes" in argv_hdr
    assert "--target-prim=bt.2020" in argv_hdr
    assert "--target-trc=pq" in argv_hdr
    assert "--target-peak=518" in argv_hdr
    assert "--hdr-reference-white=203" in argv_hdr
    assert "--dither-depth=10" in argv_hdr
    assert "--wayland-internal-vsync=yes" in argv_hdr
    assert "--scale=bilinear" in argv_hdr

    # 2. HDR video on SDR monitor -> canonical SDR tonemap (npl=130, bt.709, srgb, hint=no)
    argv_sdr, use_hdr_sdr, peak_sdr = vlin.build_mpv_argv(
        video_path="/tmp/test.mov",
        slot_logical=(44, 86, 523, 931),
        duration=15.0,
        monitor=mon_sdr,
        pf_cfg={"hdr_output": "auto", "hdr_video_mode": "auto"},
        source_is_hdr=True,
        cache_dir=tmp_path,
    )
    assert use_hdr_sdr is False and peak_sdr == 0
    assert "--target-colorspace-hint=no" in argv_sdr
    assert "--target-prim=bt.709" in argv_sdr
    assert "--target-trc=srgb" in argv_sdr
    assert f"--target-peak={cs.HDR_TO_SDR_NPL}" in argv_sdr

    # 3. HDR video on HDR monitor when user explicitly selects tonemap -> canonical SDR tonemap
    argv_tm, use_hdr_tm, _ = vlin.build_mpv_argv(
        video_path="/tmp/test.mov",
        slot_logical=(44, 86, 523, 931),
        duration=15.0,
        monitor=mon_hdr,
        pf_cfg={"hdr_output": "auto", "hdr_video_mode": "tonemap"},
        source_is_hdr=True,
        cache_dir=tmp_path,
    )
    assert use_hdr_tm is False
    assert "--target-colorspace-hint=no" in argv_tm and "--target-trc=srgb" in argv_tm

    # 4. SDR video on HDR monitor -> never forced into PQ
    argv_s_on_h, use_hdr_s, _ = vlin.build_mpv_argv(
        video_path="/tmp/sdr.mp4",
        slot_logical=(44, 86, 523, 931),
        duration=15.0,
        monitor=mon_hdr,
        pf_cfg={"hdr_output": "auto", "hdr_video_mode": "auto"},
        source_is_hdr=False,
        cache_dir=tmp_path,
    )
    assert use_hdr_s is False
    assert "--target-trc=srgb" in argv_s_on_h and "--target-trc=pq" not in argv_s_on_h

    # 5. loop_dim.glsl uses //!HOOK LINEAR with //!PARAM block first
    dim_glsl, dim_lua = vlin.ensure_loop_dim_assets(tmp_path)
    glsl_text = dim_glsl.read_text(encoding="utf-8")
    assert glsl_text.startswith("//!PARAM lum_dim")
    assert "//!HOOK LINEAR" in glsl_text
    assert dim_lua.is_file()

    # 6. 10-bit HDR Boomerang preserves BT.2020 HLG metadata when preserve_hdr=True
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        src_hlg = tmp_path / "src_hlg.mp4"
        mk = subprocess.run(
            [
                ffmpeg, "-y", "-v", "error",
                "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=30:duration=0.4",
                "-vf", "format=yuv420p10le,setparams=color_primaries=bt2020:color_trc=arib-std-b67:colorspace=bt2020nc:range=tv",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p10le",
                "-color_primaries", "bt2020", "-color_trc", "arib-std-b67", "-colorspace", "bt2020nc", "-color_range", "tv",
                str(src_hlg),
            ],
            capture_output=True, check=False,
        )
        assert mk.returncode == 0
        vinfo = vlin.probe_video_info(src_hlg)
        assert vinfo["transfer"] == "arib-std-b67"
        boom_hdr = vlin.build_boomerang_clip(src_hlg, vinfo, 160, 120, tmp_path, preserve_hdr=True)
        assert boom_hdr is not None and boom_hdr.is_file()
        b_info = vlin.probe_video_info(boom_hdr)
        assert b_info["transfer"] == "arib-std-b67"
        assert b_info["primaries"] == "bt2020"


def test_resolve_config_dir_precedence(tmp_path, monkeypatch):
    fake_xdg_cfg = tmp_path / "xdg_cfg"
    fake_xdg_data = tmp_path / "xdg_data"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(fake_xdg_cfg))
    monkeypatch.setenv("XDG_DATA_HOME", str(fake_xdg_data))
    monkeypatch.delenv("LUMINADESK_CONFIG_DIR", raising=False)

    # 1. Explicit config_dir takes top priority
    explicit = tmp_path / "explicit_cfg"
    assert col.resolve_config_dir(tmp_path / "any_root", explicit) == explicit.resolve()

    # 2. Standalone install dir automatically maps to XDG config dir
    standalone_root = fake_xdg_data / "luminadesk"
    assert col.resolve_config_dir(standalone_root) == (fake_xdg_cfg / "luminadesk").resolve()

    # 3. Custom test root maps to <root>/config
    custom_root = tmp_path / "custom_repo"
    assert col.resolve_config_dir(custom_root) == (custom_root / "config").resolve()

    # 4. LUMINADESK_CONFIG_DIR env override works
    env_cfg = tmp_path / "env_cfg"
    monkeypatch.setenv("LUMINADESK_CONFIG_DIR", str(env_cfg))
    assert col.resolve_config_dir(custom_root) == env_cfg.resolve()


def test_playerctl_and_libheif_graceful_degradation(tmp_path, monkeypatch):
    # 1. Missing playerctl degrades cleanly to Unavailable without spawning subprocesses
    real_which = shutil.which
    monkeypatch.setattr(col.shutil, "which", lambda cmd: None if cmd == "playerctl" else real_which(cmd))
    monkeypatch.setattr(col, "_PLAYERCTL_WARNED", False)
    music = col.sample_music({"enabled": True})
    assert music["status"] == "Unavailable"
    assert music["title"] == "No music playing"

    # 2. Missing libheif.so.1 gracefully skips .heic and renders .jpg photos in mixed library
    monkeypatch.setattr(pf, "_get_libheif", lambda: None)
    monkeypatch.setattr(pf, "HAS_PIXBUF", False)
    monkeypatch.setattr(pf, "HAS_PILLOW_HEIF", False)
    monkeypatch.setattr(pf, "_LIBHEIF_MISSING_WARNED", False)

    mixed_dir = tmp_path / "mixed"
    mixed_dir.mkdir()
    fake_heic = mixed_dir / "IMG_0001.HEIC"
    fake_heic.write_bytes(b"\x00\x00\x00\x18ftypheic" + b"\x00" * 8192)
    valid_jpg = mixed_dir / "IMG_0002.jpg"
    Image.new("RGB", (640, 480), (42, 118, 180)).save(valid_jpg, format="JPEG")

    with pytest.raises(RuntimeError, match="libheif1"):
        pf.decode_photo_with_hdr(fake_heic)

    lib = pf.MediaLibrary()
    lib.scan(mixed_dir)
    assert len(lib.photos) == 2
    geo = pf.ReverseGeocoder(tmp_path / "geo.json")
    cfg = col.read_json(ROOT / "config" / "settings.example.json")
    mon = dict(
        connector="HDMI-1", primary=True, x=0, y=0, scale=1.0,
        physical_w=1920, physical_h=1080, taskbar_h=48, hdr_active=False,
    )
    bundle = pf.prepare_next_frame(lib, geo, cfg, tmp_path / "cache", monitor=mon, layout_mode="hud_and_gallery", allow_video=False)
    assert len(bundle["payload"]["items"]) == 1
    assert bundle["payload"]["items"][0]["format"] == "JPG"

    # 3. HEIC-only folder without libheif1 emits a clear actionable error
    heic_only = tmp_path / "heic_only"
    heic_only.mkdir()
    (heic_only / "ONLY.HEIC").write_bytes(b"\x00\x00\x00\x18ftypheic" + b"\x00" * 8192)
    lib2 = pf.MediaLibrary()
    lib2.scan(heic_only)
    with pytest.raises(RuntimeError, match="libheif1"):
        pf.prepare_next_frame(lib2, geo, cfg, tmp_path / "cache2", monitor=mon, layout_mode="hud_and_gallery", allow_video=False)


def test_standalone_install_decoupled_from_repo_and_uninstall(tmp_path):
    """Verify install_linux.sh decouples REPO_ROOT and uninstall_linux.sh cleans all artifacts."""
    fake_home = tmp_path / "home"
    xdg_data = fake_home / ".local" / "share"
    xdg_cfg = fake_home / ".config"
    xdg_cache = fake_home / ".cache"
    xdg_run = tmp_path / "run"
    for d in (fake_home, xdg_data, xdg_cfg, xdg_cache, xdg_run):
        d.mkdir(parents=True, exist_ok=True)

    # Seed legacy repo_root marker to verify installer cleans it up
    legacy_conf = xdg_cfg / "luminadesk"
    legacy_conf.mkdir(parents=True, exist_ok=True)
    (legacy_conf / "repo_root").write_text("/nonexistent/legacy/repo\n", encoding="utf-8")

    env = dict(os.environ)
    env.update({
        "HOME": str(fake_home),
        "XDG_DATA_HOME": str(xdg_data),
        "XDG_CONFIG_HOME": str(xdg_cfg),
        "XDG_CACHE_HOME": str(xdg_cache),
        "XDG_RUNTIME_DIR": str(xdg_run),
        "GSETTINGS_BACKEND": "memory",
        "DBUS_SESSION_BUS_ADDRESS": "",
    })

    install_sh = ROOT / "platforms" / "linux" / "scripts" / "install_linux.sh"
    r_inst = subprocess.run(
        ["bash", str(install_sh), "--no-systemd"],
        env=env, capture_output=True, text=True, check=False,
    )
    assert r_inst.returncode == 0, f"install_linux.sh failed:\nSTDOUT:\n{r_inst.stdout}\nSTDERR:\n{r_inst.stderr}"

    install_dir = xdg_data / "luminadesk"
    conf_dir = xdg_cfg / "luminadesk"
    ext_dir = fake_home / ".local" / "share" / "gnome-shell" / "extensions" / "luminadesk@local"
    unit_dir = xdg_cfg / "systemd" / "user"

    assert (install_dir / "core" / "color_spec.py").is_file()
    assert (install_dir / "core" / "collage_core.py").is_file()
    assert (install_dir / "platforms" / "linux" / "core" / "collector_linux.py").is_file()
    assert (install_dir / "platforms" / "linux" / "core" / "photoframe_linux.py").is_file()
    assert (install_dir / "platforms" / "linux" / "scripts" / "uninstall_linux.sh").is_file()
    assert (install_dir / "assets" / "demo" / "photos").is_dir()
    assert (conf_dir / "settings.json").is_file()
    assert not (conf_dir / "repo_root").exists()

    # Extension must not hardcode developer repo path
    ext_js = (ext_dir / "extension.js").read_text(encoding="utf-8")
    assert "Codespace/LuminaDesk" not in ext_js
    assert "get_user_data_dir" in ext_js

    # Systemd units must point strictly to standalone INSTALL_DIR and CONF_DIR, never REPO_ROOT
    for unit_name in ("luminadesk-collector.service", "luminadesk-gallery.service"):
        unit_txt = (unit_dir / unit_name).read_text(encoding="utf-8")
        assert str(install_dir) in unit_txt
        assert str(conf_dir) in unit_txt
        assert str(ROOT) not in unit_txt

    # Force demo source_dir in isolated settings so standalone smoke test runs offline without user photos
    cfg_data = json.loads((conf_dir / "settings.json").read_text(encoding="utf-8"))
    cfg_data.setdefault("photo_frame", {})["source_dir"] = "assets/demo/photos"
    cfg_data.setdefault("weather", {})["enabled"] = False
    (conf_dir / "settings.json").write_text(json.dumps(cfg_data, indent=2) + "\n", encoding="utf-8")

    # Run installed collector_linux.py --once and photoframe_linux.py --once from standalone INSTALL_DIR
    r_col = subprocess.run(
        [
            sys.executable,
            str(install_dir / "platforms" / "linux" / "core" / "collector_linux.py"),
            "--root", str(install_dir),
            "--config-dir", str(conf_dir),
            "--cache", str(xdg_cache / "luminadesk"),
            "--once",
        ],
        env=env, capture_output=True, text=True, check=False,
    )
    assert r_col.returncode == 0, f"Standalone collector failed:\n{r_col.stderr}"
    assert (xdg_cache / "luminadesk" / "state.json").is_file()

    r_pf = subprocess.run(
        [
            sys.executable,
            str(install_dir / "platforms" / "linux" / "core" / "photoframe_linux.py"),
            "--root", str(install_dir),
            "--config-dir", str(conf_dir),
            "--cache", str(xdg_cache / "luminadesk"),
            "--once",
        ],
        env=env, capture_output=True, text=True, check=False,
    )
    assert r_pf.returncode == 0, f"Standalone photoframe failed:\n{r_pf.stderr}"
    assert (xdg_cache / "luminadesk" / "frame.json").is_file()

    # Verify cross-distro dependency hints are present in install_linux.sh
    inst_src = install_sh.read_text(encoding="utf-8")
    for token in ("apt install", "dnf install", "pacman -S", "libheif1", "playerctl"):
        assert token in inst_src

    # Run self-uninstall from installed copy (preserving user config by default)
    installed_uninstall = install_dir / "platforms" / "linux" / "scripts" / "uninstall_linux.sh"
    r_un = subprocess.run(
        ["bash", str(installed_uninstall), "--no-systemd"],
        env=env, capture_output=True, text=True, check=False,
    )
    assert r_un.returncode == 0, f"uninstall_linux.sh failed:\n{r_un.stderr}"
    assert not install_dir.exists()
    assert not ext_dir.exists()
    assert not (unit_dir / "luminadesk-collector.service").exists()
    assert not (unit_dir / "luminadesk-gallery.service").exists()
    assert not (xdg_cache / "luminadesk").exists()
    assert (conf_dir / "settings.json").is_file()  # Preserved unless --purge

    # Re-install and test --purge removes user config too
    r_inst2 = subprocess.run(["bash", str(install_sh), "--no-systemd"], env=env, capture_output=True, text=True, check=False)
    assert r_inst2.returncode == 0
    r_purge = subprocess.run(
        ["bash", str(install_dir / "platforms" / "linux" / "scripts" / "uninstall_linux.sh"), "--no-systemd", "--purge"],
        env=env, capture_output=True, text=True, check=False,
    )
    assert r_purge.returncode == 0
    assert not conf_dir.exists()


def test_pack_release_linux_tarball_extract_and_install(tmp_path):
    """Verify pack_release_linux.sh creates a clean portable tarball that installs & uninstalls standalone."""
    out_dir = tmp_path / "dist"
    pack_sh = ROOT / "platforms" / "linux" / "scripts" / "pack_release_linux.sh"
    r_pack = subprocess.run(
        ["bash", str(pack_sh), "--version", "v0.0.0-test", "--out-dir", str(out_dir)],
        capture_output=True, text=True, check=False,
    )
    assert r_pack.returncode == 0, f"pack_release_linux.sh failed:\n{r_pack.stderr}"

    archive = out_dir / "LuminaDesk-v0.0.0-test-linux-gnome.tar.gz"
    sha_file = out_dir / "LuminaDesk-v0.0.0-test-linux-gnome.tar.gz.sha256"
    assert archive.is_file() and sha_file.is_file()
    # Lightweight portable tarball (~2.5-3 MB, must never bloat with demo.gif or fonts)
    assert archive.stat().st_size < 6 * 1024 * 1024

    expected_sha = sha_file.read_text(encoding="utf-8").strip().split()[0]
    actual_sha = hashlib.sha256(archive.read_bytes()).hexdigest()
    assert actual_sha == expected_sha

    with tarfile.open(archive, "r:gz") as tf:
        names = tf.getnames()
    assert "LuminaDesk-v0.0.0-test-linux-gnome/install.sh" in names
    assert "LuminaDesk-v0.0.0-test-linux-gnome/uninstall.sh" in names
    assert "LuminaDesk-v0.0.0-test-linux-gnome/platforms/linux/gnome-extension/luminadesk@local/extension.js" in names
    # Never leak personal configs, bytecode, or unrelated platform artifacts
    for n in names:
        assert not n.endswith("config/settings.json")
        assert not n.endswith("config/api_keys.json")
        assert "__pycache__" not in n
        assert "demo.gif" not in n

    # Extract to a separate directory and run top-level ./install.sh -> collector --once -> ./uninstall.sh --purge
    extract_dir = tmp_path / "extracted"
    extract_dir.mkdir()
    with tarfile.open(archive, "r:gz") as tf:
        tf.extractall(extract_dir, filter="data")

    pkg_root = extract_dir / "LuminaDesk-v0.0.0-test-linux-gnome"
    fake_home = tmp_path / "rel_home"
    xdg_data = fake_home / ".local" / "share"
    xdg_cfg = fake_home / ".config"
    xdg_cache = fake_home / ".cache"
    xdg_run = tmp_path / "rel_run"
    for d in (fake_home, xdg_data, xdg_cfg, xdg_cache, xdg_run):
        d.mkdir(parents=True, exist_ok=True)

    env = dict(os.environ)
    env.update({
        "HOME": str(fake_home),
        "XDG_DATA_HOME": str(xdg_data),
        "XDG_CONFIG_HOME": str(xdg_cfg),
        "XDG_CACHE_HOME": str(xdg_cache),
        "XDG_RUNTIME_DIR": str(xdg_run),
        "GSETTINGS_BACKEND": "memory",
        "DBUS_SESSION_BUS_ADDRESS": "",
    })

    r_in = subprocess.run(["bash", str(pkg_root / "install.sh"), "--no-systemd"], env=env, capture_output=True, text=True, check=False)
    assert r_in.returncode == 0, f"Tarball install.sh failed:\n{r_in.stderr}"

    install_dir = xdg_data / "luminadesk"
    conf_dir = xdg_cfg / "luminadesk"
    assert (install_dir / "platforms" / "linux" / "core" / "collector_linux.py").is_file()
    assert (conf_dir / "settings.json").is_file()

    # Delete extracted folder before running installed collector to prove zero dependency on extract dir
    shutil.rmtree(pkg_root)

    cfg_data = json.loads((conf_dir / "settings.json").read_text(encoding="utf-8"))
    cfg_data.setdefault("weather", {})["enabled"] = False
    (conf_dir / "settings.json").write_text(json.dumps(cfg_data, indent=2) + "\n", encoding="utf-8")

    r_col = subprocess.run(
        [
            sys.executable,
            str(install_dir / "platforms" / "linux" / "core" / "collector_linux.py"),
            "--root", str(install_dir),
            "--config-dir", str(conf_dir),
            "--cache", str(xdg_cache / "luminadesk"),
            "--once",
        ],
        env=env, capture_output=True, text=True, check=False,
    )
    assert r_col.returncode == 0, f"Installed collector failed after deleting extracted tarball:\n{r_col.stderr}"

    r_un = subprocess.run(
        ["bash", str(install_dir / "platforms" / "linux" / "scripts" / "uninstall_linux.sh"), "--no-systemd", "--purge"],
        env=env, capture_output=True, text=True, check=False,
    )
    assert r_un.returncode == 0
    assert not install_dir.exists() and not conf_dir.exists()


def test_linux_ntfs_cloud_placeholder_guard_and_demo_fallback(tmp_path, monkeypatch):
    """Linux scanner must detect Windows NTFS cloud placeholders via system.ntfs_attrib and fall back gracefully."""
    import struct
    import collage_core as cc

    icloud_dir = tmp_path / "iCloud Photos" / "Photos"
    icloud_dir.mkdir(parents=True)
    p_cloud = icloud_dir / "IMG_CLOUD.HEIC"
    p_cloud.write_bytes(b"\x00" * 8192)
    p_local = icloud_dir / "IMG_LOCAL.jpg"
    Image.new("RGB", (640, 480), (40, 90, 150)).save(p_local, format="JPEG")

    def _fake_getxattr(path_str, attr_name):
        assert attr_name == "system.ntfs_attrib"
        if str(path_str).endswith("IMG_CLOUD.HEIC"):
            return struct.pack("<I", cc.WIN_ATTR_RECALL_ON_DATA_ACCESS | 0x20)
        return struct.pack("<I", 0x20)

    monkeypatch.setattr(os, "getxattr", _fake_getxattr, raising=False)

    assert pf.is_linux_ntfs_cloud_placeholder(p_cloud) is True
    assert pf.is_linux_ntfs_cloud_placeholder(p_local) is False
    assert pf.is_readable_media(p_cloud) is False
    assert pf.is_readable_media(p_local) is True

    # Mixed folder: skips cloud placeholder, indexes local photo, writes warning health
    cache_dir = tmp_path / "cache"
    lib = pf.MediaLibrary()
    health = lib.scan(icloud_dir, fallback_demo_dir=ROOT / "assets" / "demo" / "photos", cache=cache_dir)
    assert len(lib.photos) == 1
    assert lib.photos[0]["name"] == "IMG_LOCAL.jpg"
    assert lib.cloud_placeholder_count == 1
    assert lib.using_demo_fallback is False
    assert health["severity"] == "warning"
    assert (cache_dir / "library_health.json").is_file()

    # All-placeholder folder: falls back to built-in demo photos cleanly
    p_local.unlink()
    lib2 = pf.MediaLibrary()
    health2 = lib2.scan(icloud_dir, fallback_demo_dir=ROOT / "assets" / "demo" / "photos", cache=cache_dir)
    assert lib2.using_demo_fallback is True
    assert lib2.cloud_placeholder_count == 1
    assert len(lib2.photos) >= 1
    assert health2["using_demo_fallback"] is True


def test_linux_ntfs3g_eio_placeholder_and_icloud_jpeg_scenarios(tmp_path, monkeypatch):
    """Test Linux scenarios without ntfs3 xattr (e.g. ntfs-3g EIO placeholders), iCloud JPEG-only hint,
    regular JPEG no-false-positive, progressive recovery, and prepare_next_frame() fallback rendering."""
    import errno
    import collage_core as cc

    # 1. ntfs-3g mount (no system.ntfs_attrib xattr): placeholders fail open()/read() with EIO
    ntfs3g_dir = tmp_path / "iCloud Photos" / "Photos"
    ntfs3g_dir.mkdir(parents=True)
    stubs = []
    for i in range(4):
        p = ntfs3g_dir / f"IMG_STUB_{i}.HEIC"
        p.write_bytes(b"\x00" * 8192)
        stubs.append(p)

    def _no_xattr(_path_str, _attr):
        raise OSError(errno.EOPNOTSUPP, "Operation not supported")

    orig_open = Path.open

    def _eio_on_stubs(self, *args, **kwargs):
        if self in stubs:
            raise OSError(errno.EIO, "Input/output error (Windows cloud placeholder)")
        return orig_open(self, *args, **kwargs)

    monkeypatch.setattr(os, "getxattr", _no_xattr, raising=False)
    monkeypatch.setattr(Path, "open", _eio_on_stubs)

    cache_dir = tmp_path / "cache"
    demo_dir = ROOT / "assets" / "demo" / "photos"
    lib = pf.MediaLibrary()
    lib.scan(ntfs3g_dir, fallback_demo_dir=demo_dir, cache=cache_dir)
    assert len(lib.photos) == 4  # scanned without xattr
    picked = lib.pick_photos(2)
    assert picked == []
    assert lib.has_usable_media() is False
    assert lib.cloud_placeholder_count == 4

    # Recovery rescan immediately falls back to built-in demo photos instead of crashing
    h_fb = lib.scan(ntfs3g_dir, fallback_demo_dir=demo_dir, cache=cache_dir)
    assert lib.using_demo_fallback is True
    assert h_fb["using_demo_fallback"] is True
    assert h_fb["cloud_placeholders"] == 4
    assert h_fb["severity"] == "warning"
    assert len(lib.photos) >= 1

    geo = pf.ReverseGeocoder(cache_dir / "geo.json")
    cfg = col.read_json(ROOT / "config" / "settings.example.json")
    mon = dict(
        connector="HDMI-1", primary=True, x=0, y=0, scale=1.0,
        physical_w=1920, physical_h=1080, taskbar_h=48, hdr_active=False,
    )
    bundle = pf.prepare_next_frame(lib, geo, cfg, cache_dir, monitor=mon, layout_mode="hud_and_gallery", allow_video=False)
    assert len(bundle["payload"]["items"]) >= 1

    # 2. iCloud folder with 12 local JPEGs (High Efficiency OFF) -> info hint; regular folder -> ok (no false positive)
    monkeypatch.setattr(Path, "open", orig_open)
    icloud_jpg = tmp_path / "mnt" / "iCloud Photos" / "Photos"
    icloud_jpg.mkdir(parents=True)
    for i in range(12):
        Image.new("RGB", (640, 480), (40 + i * 10, 90, 150)).save(icloud_jpg / f"P_{i:02d}.jpg", format="JPEG")
    lib_jpg = pf.MediaLibrary()
    h_jpg = lib_jpg.scan(icloud_jpg, fallback_demo_dir=demo_dir, cache=cache_dir)
    assert h_jpg["severity"] == "info"
    assert h_jpg["local_photos"] == 12 and h_jpg["heic_count"] == 0
    assert any("Download High Efficiency" in w for w in h_jpg["warnings"])

    regular_jpg = tmp_path / "mnt" / "Wallpapers"
    regular_jpg.mkdir(parents=True)
    for i in range(12):
        Image.new("RGB", (640, 480), (40, 120, 90)).save(regular_jpg / f"W_{i:02d}.jpg", format="JPEG")
    lib_reg = pf.MediaLibrary()
    h_reg = lib_reg.scan(regular_jpg, fallback_demo_dir=demo_dir, cache=cache_dir)
    assert h_reg["severity"] == "ok"
    assert h_reg["warnings"] == []
    assert cc.build_library_health(str(regular_jpg), local_photos=12, jpg_count=12, platform_hint="linux")["severity"] == "ok"


