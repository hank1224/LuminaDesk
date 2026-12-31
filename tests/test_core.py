"""Automated tests for LuminaDesk v3 (multi-monitor, PawnIO decoding, CPU clock, HLSL shaders, HUD)."""
from __future__ import annotations

import ctypes
from pathlib import Path
import sys
import time

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core"))

import collector_win as col  # noqa: E402
import pawnio_temp as pio  # noqa: E402
import photoframe_win as pf  # noqa: E402


def test_alert_hysteresis():
    st = col.AlertState({"warning": 80, "critical": 95, "hold_seconds": 3, "hysteresis": 5})
    assert st.update(50, 0.0) == "normal"
    assert st.update(85, 1.0) == "normal"
    assert st.update(85, 4.1) == "warning"
    assert st.update(77, 5.0) == "warning"
    assert st.update(74, 6.0) == "normal"
    assert st.update(None, 7.0) == "unknown"


def test_win32_telemetry_and_cpu_clock():
    cpu = col.CPU()
    net = col.Network("auto")
    net.sample(time.monotonic())
    time.sleep(0.15)
    c_val = cpu.sample()
    assert c_val is not None and 0.0 <= c_val <= 100.0

    clk = col.sample_cpu_clock_ghz()
    assert clk is not None and 0.5 <= clk <= 7.0

    ram = col.sample_memory()
    assert ram["total"] and ram["total"] > 1_000_000_000
    assert 0.0 < ram["percent"] < 100.0

    gpu = col.GPU()
    try:
        g_val = gpu.sample()
        assert g_val["vram_total"] and g_val["vram_total"] > 1_000_000_000
        assert g_val["celsius"] is not None and 10.0 <= g_val["celsius"] <= 110.0
    finally:
        gpu.close()


def test_pawnio_f17h_tctl_decoder():
    # Raw 50.0 C without adjust bit: 50 / 0.125 = 400 -> 400 << 21
    assert pio.decode_f17h_tctl(400 << 21) == 50.0
    # Raw with adjust bit (1 << 19): (800 << 21) | (1 << 19) -> 100 - 49 = 51.0 C
    assert pio.decode_f17h_tctl((800 << 21) | (1 << 19)) == 51.0
    assert pio.decode_f17h_tctl(0) is None
    assert (ROOT / "assets" / "pawnio" / "AMDFamily17.bin").is_file()


def test_mib_if_row2_size():
    assert ctypes.sizeof(col._MIB_IF_ROW2) == 1352


def test_query_all_monitors_and_gallery_only_zero_whitespace():
    mons = pf.query_all_monitors()
    assert len(mons) >= 1
    assert any(m["primary"] for m in mons)
    settings = col.load_settings(ROOT)

    m_sec = dict(connector="DISPLAY2", primary=False, x=-1920, y=0, scale=1.0, physical_w=1920, physical_h=1080, taskbar_h=48)
    hud_r, gal_r = pf.compute_layout_geometry(m_sec, settings, layout_mode="gallery_only")
    assert hud_r == (0, 0, 0, 0)
    assert gal_r[0] == 44 and gal_r[2] == 1920 - 88  # full width, zero HUD whitespace!

    img = Image.new("RGB", (400, 300), (24, 90, 140))
    grad, _theme = pf.compute_spatial_gradient_and_theme([img], [gal_r], m_sec, settings, layout_mode="gallery_only")
    assert grad["scrim_max_alpha"] == 0.0
    assert grad["hud_right_norm"] == 0.0


def test_collage_solver_all_counts():
    gallery = (44, 40, 1832, 952)
    for n in range(1, 6):
        items = [
            dict(
                srgb=Image.new("RGB", (3024 if i % 2 == 0 else 4032, 4032 if i % 2 == 0 else 3024), (40 + i * 30, 80, 140)),
                entry={"path": f"p{i}.heic"},
            )
            for i in range(n)
        ]
        ordered, slots = pf.solve_collage(items, gallery, gap=20)
        assert 1 <= len(ordered) <= n
        assert len(ordered) == len(slots)


def test_spatial_gradient_wcag_aa_contrast():
    monitor = dict(physical_w=2560, physical_h=1440, scale=1.25, connector="DISPLAY1", taskbar_h=60)
    settings = col.load_settings(ROOT)
    img1 = Image.new("RGB", (400, 300), (24, 60, 112))
    img2 = Image.new("RGB", (300, 400), (190, 95, 65))
    grad, theme = pf.compute_spatial_gradient_and_theme(
        [img1, img2], [(740, 120, 800, 1100), (1560, 120, 800, 1100)], monitor, settings
    )
    assert 2 <= len(grad["anchors"]) <= 8
    assert theme["text_contrast"] >= 4.5
    assert theme["accent_contrast"] >= 4.5


def test_live_heic_gainmap_from_configured_folder():
    cfg = col.load_settings(ROOT)
    raw_src = str((cfg.get("photo_frame") or {}).get("source_dir") or "assets/demo/photos")
    src = Path(raw_src)
    if not src.is_absolute():
        src = ROOT / src
    if not src.is_dir():
        pytest.skip("Configured photo folder not present")
    heics = list(src.glob("*.HEIC"))[:10] or list(src.glob("*.heic"))[:10]
    if not heics:
        # Verify demo JPEG decoding when no HEIC files are present (e.g. CI / fresh clone)
        jpgs = list(src.glob("*.jpg"))[:3]
        assert jpgs
        srgb, base, _gm, cs = pf.decode_photo_with_hdr(jpgs[0])
        assert srgb.width > 200 and base.size == srgb.size and cs in ("srgb", "display_p3")
        return
    decoded_ok = False
    for p in heics:
        try:
            srgb, base, _gm, cs = pf.decode_photo_with_hdr(p)
            assert srgb.width > 200 and srgb.height > 200
            assert base.size == srgb.size
            assert cs in ("srgb", "display_p3")
            decoded_ok = True
            break
        except Exception:
            continue
    assert decoded_ok


def test_hlsl_shaders_compile_via_d3dcompiler():
    d3dc = ctypes.WinDLL("d3dcompiler_47.dll")
    d3dc.D3DCompile.argtypes = [
        ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p,
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p,
        ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
    ]
    d3dc.D3DCompile.restype = ctypes.c_long
    src = (ROOT / "assets" / "shaders" / "luminadesk.hlsl").read_bytes()
    for entry, target in [
        (b"VSMain", b"vs_5_0"),
        (b"PSBakeGradient", b"ps_5_0"),
        (b"PSKawaseDown", b"ps_5_0"),
        (b"PSKawaseUp", b"ps_5_0"),
        (b"PSBackdropComposite", b"ps_5_0"),
        (b"VSCard", b"vs_5_0"),
        (b"PSCard", b"ps_5_0"),
        (b"VSGlass", b"vs_5_0"),
        (b"PSGlass", b"ps_5_0"),
        (b"VSHud", b"vs_5_0"),
        (b"PSHud", b"ps_5_0"),
    ]:
        blob = ctypes.c_void_p()
        err = ctypes.c_void_p()
        hr = d3dc.D3DCompile(src, len(src), b"luminadesk.hlsl", None, None, entry, target, 0, 0, ctypes.byref(blob), ctypes.byref(err))
        assert hr == 0 and blob.value, f"HLSL compile failed for {entry.decode()}"
        vtbl = ctypes.cast(ctypes.cast(blob.value, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
        ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[2])(blob.value)


def test_hud_canvas_renders_exact_dimensions():
    from hud_canvas import HudCanvasRenderer
    hud = HudCanvasRenderer(ROOT / "assets" / "fonts")
    settings = col.load_settings(ROOT)
    rgba = hud.render_premultiplied_rgba(
        600, 1180,
        settings=settings,
        state={"updated_at": time.time(), "cpu": 12.0, "temperature": {"celsius": None, "clock_ghz": 4.2}},
        music={"status": "Playing", "title": "Night Drive 夜行", "artist": "Test Artist", "album": "Test Album", "player": "Spotify"},
        frame=None,
    )
    assert len(rgba) == 600 * 1180 * 4


def test_smtc_utf8_base64_and_cross_monitor_photo_card():
    import base64
    import json
    import smtc_win as smtc
    import hud_canvas as hc

    payload = {
        "status": "Playing",
        "title": "晴天 · 夜に駆ける · 밤편지",
        "artist": "周杰倫 / YOASOBI / 아이유",
        "album": "葉惠美",
        "player": "SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify",
    }
    b64 = base64.b64encode(json.dumps(payload, ensure_ascii=False).encode("utf-8")).decode("ascii")
    dec = smtc.decode_smtc_line(f"B64:{b64}")
    assert dec is not None
    assert dec["title"] == payload["title"]
    assert dec["artist"] == payload["artist"]
    assert dec["player"] == "Spotify"

    renderer = hc.HudCanvasRenderer(ROOT / "assets" / "fonts")
    f_kr = renderer.fonts.get("YuPearl", 24, text="밤편지")
    f_jp = renderer.fonts.get("YuPearl", 24, text="夜に駆ける")
    assert f_kr is not None and f_jp is not None

    other_frame = {
        "items": [{
            "date": "25 Jan 2026", "time": "10:35", "weekday": "Sun",
            "location": "Taipei, Taiwan", "device": "iPhone 17 Pro Max",
            "specs": "24mm f/1.78", "format": "HEIC", "megapixels": "24MP",
            "resolution": "4284×5712", "file_size": "2.1 MB", "is_hdr": True,
        }]
    }
    rgba = renderer.render_premultiplied_rgba(
        600, 1180, settings={}, state=None, music=dec,
        frame={"theme": {"mode": "dark", "accent": "7392DB"}, "items": []},
        photo_frame=other_frame, selected_idx=0,
    )
    assert len(rgba) == 600 * 1180 * 4


def test_hdr_sdr_white_calibration_and_example_config():
    import gpu_shell as gs
    nits = gs.query_monitor_sdr_white_nits("DISPLAY1")
    assert 80.0 <= nits <= 600.0
    ex_cfg = col.read_json(ROOT / "config" / "settings.example.json")
    assert isinstance(ex_cfg, dict)
    assert ex_cfg["photo_frame"]["source_dir"] == "assets/demo/photos"
    ex_keys = col.read_json(ROOT / "config" / "api_keys.example.json")
    assert ex_keys["cwa_api_key"] == "" and ex_keys["moenv_api_key"] == ""
