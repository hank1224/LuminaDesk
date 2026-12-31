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
    for n in range(1, 7):
        items = [
            dict(
                srgb=Image.new("RGB", (3024 if i % 2 == 0 else 4032, 4032 if i % 2 == 0 else 3024), (40 + i * 30, 80, 140)),
                entry={"path": f"p{i}.heic"},
            )
            for i in range(n)
        ]
        ordered, slots = pf.solve_collage(items, gallery, gap=20)
        assert len(ordered) == n, f"Expected all {n} items placed, got {len(ordered)}"
        assert len(ordered) == len(slots)
        gx, gy, gw, gh = gallery
        for sx, sy, sw, sh in slots:
            assert sw > 0 and sh > 0
            assert sx >= gx - 1 and sy >= gy - 1
            assert sx + sw <= gx + gw + 2 and sy + sh <= gy + gh + 2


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
        (b"PSVideoCard", b"ps_5_0"),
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
    assert len(ex_cfg["photo_frame"]["count_weights"]) == 6
    ex_keys = col.read_json(ROOT / "config" / "api_keys.example.json")
    assert ex_keys["cwa_api_key"] == "" and ex_keys["moenv_api_key"] == ""


def test_cwa_weather_english_translation_and_interface_normalization():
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
        ("多雲有霧", None, "Partly Cloudy, Fog"),
        ("晴有霾", None, "Clear, Haze"),
        ("陰有靄", None, "Cloudy, Mist"),
        ("陰有局部短暫陣雨", None, "Cloudy, Brief Showers"),
        ("-99", "04", "Partly Cloudy"),
        ("", "15", "Partly Cloudy, Thundershowers"),
        ("-99", None, "Fair"),
    ]
    for raw_zh, wx_code, expected in cases:
        out = col.translate_cwa_weather(raw_zh, wx_code=wx_code)
        assert out == expected, f"Expected {expected!r} for {raw_zh!r}/{wx_code!r}, got {out!r}"
        assert all(32 <= ord(c) <= 126 for c in out)

    # Cached Chinese weather.json must auto-translate on load
    cached = col.valid_weather_cache({
        "temperature": 23.5, "feels": 23.0, "humidity": 69.0,
        "rain": 0.0, "wind": 1.4, "fetched_at": time.time(),
        "description": "晴",
    })
    assert cached is not None and cached["description"] == "Clear"
    assert col._normalize_interface_name("乙太網路") == "Ethernet"
    assert col._normalize_interface_name("無線網路") == "Wi-Fi"


def test_output_aware_hdr_badge_only_on_hdr_display():
    import hud_canvas as hc

    renderer = hc.HudCanvasRenderer(ROOT / "assets" / "fonts")
    hdr_item = {
        "kind": "photo",
        "date": "31 Dec 2026", "time": "14:30", "weekday": "Thu",
        "location": "Taipei, Taiwan", "device": "iPhone 17 Pro Max",
        "specs": "24mm f/1.78", "format": "HEIC", "megapixels": "24MP",
        "resolution": "4284×5712", "file_size": "2.1 MB",
        "is_hdr": True, "gainmap_path": "C:/fake/card_0.gain",
    }
    sdr_video_item = dict(hdr_item, kind="video", is_hdr=True, gainmap_path="")
    frame = {"theme": {"mode": "dark", "accent": "FF83AB"}, "items": [hdr_item]}
    vframe = {"theme": {"mode": "dark", "accent": "FF83AB"}, "items": [sdr_video_item]}

    img_hdr = renderer.render_image(480, 944, settings={}, state=None, music=None, frame=frame, photo_display_hdr=True)
    img_sdr = renderer.render_image(480, 944, settings={}, state=None, music=None, frame=frame, photo_display_hdr=False)
    img_vid_on_hdr = renderer.render_image(480, 944, settings={}, state=None, music=None, frame=vframe, photo_display_hdr=True)
    img_vid_on_sdr = renderer.render_image(480, 944, settings={}, state=None, music=None, frame=vframe, photo_display_hdr=False)

    # Top-right tag area of Photo Info Card (y=720..750, x=350..460) MUST differ between HDR display and SDR display!
    hdr_crop = img_hdr.crop((350, 720, 460, 750)).tobytes()
    sdr_crop = img_sdr.crop((350, 720, 460, 750)).tobytes()
    assert hdr_crop != sdr_crop

    # Tonemapped SDR video must NEVER show HDR badge even on an HDR display!
    assert img_vid_on_hdr.crop((350, 720, 460, 750)).tobytes() == img_vid_on_sdr.crop((350, 720, 460, 750)).tobytes()


def test_rotation_scheduler_freezes_while_occluded_and_applies_grace():
    sched = pf.RotationScheduler(reveal_grace_seconds=15.0)
    # Initial tick triggers immediately
    due0 = sched.step(["DISPLAY1"], set(), interval=300.0, dt_sec=0.1)
    assert due0 == ["DISPLAY1"]
    sched.reset("DISPLAY1", 300.0)

    # Advance 298s while visible -> 2s remaining
    for _ in range(298):
        assert sched.step(["DISPLAY1"], set(), interval=300.0, dt_sec=1.0) == []
    assert pytest.approx(sched.remaining["DISPLAY1"], abs=0.01) == 2.0

    # Maximize window covering DISPLAY1 for 600s -> countdown MUST stay frozen at 2.0s!
    for _ in range(600):
        assert sched.step(["DISPLAY1"], {"DISPLAY1"}, interval=300.0, dt_sec=1.0) == []
    assert pytest.approx(sched.remaining["DISPLAY1"], abs=0.01) == 2.0

    # Minimize window -> reveal grace window lifts remaining from 2s to 15s so nothing snaps!
    assert sched.step(["DISPLAY1"], set(), interval=300.0, dt_sec=0.1) == []
    assert sched.remaining["DISPLAY1"] >= 15.0

    # Still does not switch for 14 seconds after reveal
    for _ in range(14):
        assert sched.step(["DISPLAY1"], set(), interval=300.0, dt_sec=1.0) == []
    # Switches cleanly after the 15s grace window elapses
    assert sched.step(["DISPLAY1"], set(), interval=300.0, dt_sec=1.5) == ["DISPLAY1"]


def test_count_weights_normalization_and_settings_percentages():
    import settings_ui as sui

    assert pf.normalize_count_weights([25, 35, 25, 10, 5]) == [25.0, 35.0, 25.0, 10.0, 5.0, 0.0]
    assert pf.normalize_count_weights([0, 0, 0, 0, 0, 0]) == pf.DEFAULT_COUNT_WEIGHTS
    pcts = sui.normalize_percentages([20, 30, 22, 14, 9, 5])
    assert pytest.approx(sum(pcts), abs=1e-6) == 100.0
    assert pcts[0] == pytest.approx(20.0)
    assert sui.normalize_percentages([10, 10, 0, 0, 0, 0]) == [50.0, 50.0, 0.0, 0.0, 0.0, 0.0]


def test_video_embedded_inside_multi_card_collage(tmp_path):
    cfg = col.load_settings(ROOT)
    raw_src = str((cfg.get("photo_frame") or {}).get("source_dir") or "assets/demo/photos")
    src = Path(raw_src)
    if not src.is_absolute():
        src = ROOT / src
    lib = pf.MediaLibrary()
    if not src.is_dir():
        pytest.skip("Photo source folder not present")
    lib.scan(src)
    if not lib.videos or not lib.photos:
        pytest.skip("Both photos and videos required for mixed-collage test")

    test_cfg = dict(cfg)
    test_cfg["photo_frame"] = dict(
        cfg.get("photo_frame") or {},
        include_videos=True,
        video_probability=1.0,
        count_weights=[0, 0, 100, 0, 0, 0],  # Force 3-card collage (2 photos + 1 live video!)
    )
    geo = pf.ReverseGeocoder(tmp_path / "geo.json")
    bundle = pf.prepare_next_frame(lib, geo, test_cfg, tmp_path)
    p = bundle["payload"]
    assert p["mode"] == "collage"
    assert len(p["items"]) == 3
    kinds = [it["kind"] for it in p["items"]]
    assert kinds.count("video") == 1
    assert kinds.count("photo") == 2
    vidx = p["video_slot_index"]
    assert vidx is not None and p["items"][vidx]["kind"] == "video"
    # Video item is SDR tonemapped -> must not be marked HDR
    assert p["items"][vidx]["is_hdr"] is False


def test_boomerang_sequence_and_short_clip_playback():
    import video_win as vw

    assert vw.build_boomerang_sequence(0) == []
    assert vw.build_boomerang_sequence(1) == [0]
    assert vw.build_boomerang_sequence(2) == [0, 1]
    assert vw.build_boomerang_sequence(5) == [0, 1, 2, 3, 4, 3, 2, 1]

    # Live Boomerang + odd-width (297x528) RGBA byte-exactness test on a real short clip if configured
    cfg = col.load_settings(ROOT)
    raw_src = str((cfg.get("photo_frame") or {}).get("source_dir") or "assets/demo/photos")
    src = Path(raw_src)
    if not src.is_absolute():
        src = ROOT / src
    if not src.is_dir():
        return
    short_clip = None
    for cand in list(src.glob("*.MOV"))[:40] + list(src.glob("*.mov"))[:40] + list(src.glob("*.mp4"))[:20]:
        try:
            if 200_000 < cand.stat().st_size < 12_000_000:
                vi = pf.probe_video_info(cand)
                if vi.get("width", 0) > 0 and 0.5 <= float(vi.get("duration") or 0.0) <= 6.0:
                    short_clip = (cand, vi)
                    break
        except Exception:
            continue
    if short_clip is None:
        return
    clip_path, vi = short_clip
    odd_w, odd_h = 297, 528
    vp = vw.AsyncVideoPlayer(
        clip_path, odd_w, odd_h, max_fps=18.0,
        transfer=vi.get("transfer", ""), boomerang=True, duration=vi["duration"],
    )
    try:
        frames = 0
        t0 = time.monotonic()
        while time.monotonic() - t0 < 2.2:
            fb = vp.pop_frame()
            if fb is not None:
                assert len(fb) == odd_w * odd_h * 4
                frames += 1
            time.sleep(0.02)
        assert frames >= 10, f"Expected >= 10 boomerang frames, got {frames}"
    finally:
        vp.stop()


def test_audio_button_states_and_wavehdr_struct_size():
    import hud_canvas as hc
    import video_win as vw

    # 64-bit Windows WAVEHDR must be 48 bytes (8+4+4+8+4+4+8+8)
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        assert ctypes.sizeof(vw._WAVEHDR) == 48
    assert ctypes.sizeof(vw._WAVEFORMATEX) == 18

    renderer = hc.HudCanvasRenderer(ROOT / "assets" / "fonts")
    photo_frame = {"theme": {"mode": "dark", "accent": "FF83AB"}, "items": [{"kind": "photo", "date": "31 Dec 2026"}]}
    img_no_aud = renderer.render_image(480, 944, settings={}, state=None, music=None, frame=photo_frame, has_audible_media=False, video_muted=True)
    img_muted = renderer.render_image(480, 944, settings={}, state=None, music=None, frame=photo_frame, has_audible_media=True, video_muted=True)
    img_unmuted = renderer.render_image(480, 944, settings={}, state=None, music=None, frame=photo_frame, has_audible_media=True, video_muted=False)

    # Bottom-right button area (BTN_AUDIO = 250..468, 882..932) must render distinct states for No Audible Media / Sound Off / Sound On
    b_no = img_no_aud.crop((250, 882, 468, 932)).tobytes()
    b_off = img_muted.crop((250, 882, 468, 932)).tobytes()
    b_on = img_unmuted.crop((250, 882, 468, 932)).tobytes()
    assert b_no != b_off and b_off != b_on and b_no != b_on


def test_fair_video_monitor_shuffle_bag_distribution():
    bag: list[str] = []
    mons = ["DISPLAY1", "DISPLAY2"]
    picks = [pf.pick_fair_video_monitor(mons, mons, bag) for _ in range(20)]
    assert picks.count("DISPLAY1") == 10
    assert picks.count("DISPLAY2") == 10
    # Never more than 2 consecutive hits on the same display
    for i in range(len(picks) - 2):
        assert not (picks[i] == picks[i + 1] == picks[i + 2])


def test_apple_video_loop_fade_cushion():
    import video_win as vw

    # Normal 10s video: full brightness in middle, 0.5s smooth dim at end, 0.4s fade-in on loop >= 1
    assert vw.compute_video_loop_dim(0.0, 10.0) == pytest.approx(1.0)
    assert vw.compute_video_loop_dim(5.0, 10.0) == pytest.approx(1.0)
    assert 0.28 < vw.compute_video_loop_dim(9.75, 10.0) < 0.99
    assert vw.compute_video_loop_dim(9.99, 10.0) == pytest.approx(0.28, abs=0.02)
    # Start of 2nd loop eases gently back up from 0.28 -> 1.0
    assert vw.compute_video_loop_dim(10.0, 10.0) == pytest.approx(0.28, abs=0.02)
    assert 0.28 < vw.compute_video_loop_dim(10.2, 10.0) < 0.99
    assert vw.compute_video_loop_dim(10.45, 10.0) == pytest.approx(1.0)


def test_hdr_video_sdr_tonemap_baseline_and_parity():
    """Enforce docs/hdr-sdr-spec.md invariants for HLG/PQ HDR -> SDR and SDR BT.709 video."""
    import array
    import shutil
    import subprocess
    import video_win as vw

    # 1. Single-source-of-truth canonical constants & filter string
    assert vw.HDR_TO_SDR_NPL == 130
    assert vw.HDR_TO_SDR_TONEMAP == "hable"
    assert vw.HDR_TO_SDR_DESAT == 0
    assert vw.HDR_TO_SDR_OUTPUT_TRC == "iec61966-2-1"
    assert vw.is_hdr_transfer("arib-std-b67") is True
    assert vw.is_hdr_transfer("smpte2084") is True
    assert vw.is_hdr_transfer("bt709") is False
    assert (ROOT / "docs" / "hdr-sdr-spec.md").is_file()

    vf_rgba = vw.build_hdr_to_sdr_tonemap_vf("rgba")
    vf_rgb24 = vw.build_hdr_to_sdr_tonemap_vf("rgb24")
    assert "npl=130" in vf_rgba and "tonemap=hable:desat=0" in vf_rgba
    assert "t=iec61966-2-1:m=gbr:r=pc" in vf_rgba
    assert vf_rgba.endswith("format=rgba") and vf_rgb24.endswith("format=rgb24")
    # Ensure AsyncVideoPlayer._build_ffmpeg_vf embeds the exact canonical chain
    dummy = vw.AsyncVideoPlayer.__new__(vw.AsyncVideoPlayer)
    dummy.target_w, dummy.target_h = 454, 806
    assert vf_rgba in dummy._build_ffmpeg_vf(30.0, tonemap=True)

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg not installed on PATH")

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
            input=raw,
            capture_output=True,
            check=False,
        )
        assert proc.returncode == 0 and len(proc.stdout) == w * h * 4
        return [proc.stdout[(20 * w + i * 100 + 50) * 4] for i in range(5)]

    # 2. HLG (arib-std-b67) reference curve: [0.00, 0.38, 0.50, 0.75, 1.00]
    raw_hlg = _make_yuv420p10([0.0, 0.38, 0.50, 0.75, 1.00])
    hlg_vf = f"setparams=color_primaries=bt2020:color_trc=arib-std-b67:colorspace=bt2020nc:range=tv,{vf_rgba}"
    hlg_out = _run_swatches("yuv420p10le", raw_hlg, hlg_vf)
    assert hlg_out[0] <= 2, f"HLG black crushed/lifted: {hlg_out}"
    assert 96 <= hlg_out[2] <= 118, f"HLG 0.50 mid-gray drifted (overexposed if >118): {hlg_out}"
    assert 165 <= hlg_out[3] <= 198, f"HLG 0.75 diffuse white drifted: {hlg_out}"
    assert 240 <= hlg_out[4] <= 255, f"HLG 1.00 peak highlight drifted: {hlg_out}"

    # 3. PQ (smpte2084) reference curve: [0, 18, 100, 203, 1000 nits]
    def _nits_to_pq(nits):
        L = nits / 10000.0
        m1, m2 = 2610.0 / 16384.0, 2523.0 / 32.0
        c1, c2, c3 = 3424.0 / 4096.0, 2413.0 / 128.0, 2392.0 / 128.0
        lm1 = L ** m1
        return ((c1 + c2 * lm1) / (1.0 + c3 * lm1)) ** m2

    raw_pq = _make_yuv420p10([_nits_to_pq(n) for n in (0.0, 18.0, 100.0, 203.0, 1000.0)])
    pq_vf = f"setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc:range=tv,{vf_rgba}"
    pq_out = _run_swatches("yuv420p10le", raw_pq, pq_vf)
    assert pq_out[0] <= 2
    assert 120 <= pq_out[2] <= 155, f"PQ 100-nit drifted: {pq_out}"
    assert 165 <= pq_out[3] <= 198, f"PQ 203-nit diffuse white drifted: {pq_out}"
    assert 240 <= pq_out[4] <= 255

    # 4. SDR BT.709 TV range [16..235] -> full-range sRGB [0..255]
    y8 = bytearray(w * h)
    for i, val in enumerate((16, 64, 126, 180, 235)):
        for r in range(h):
            off = r * w + i * 100
            y8[off: off + 100] = bytes([val]) * 100
    uv8 = bytes([128]) * ((w // 2) * (h // 2))
    sdr_vf = f"setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv,scale={w}:{h}:flags=lanczos+accurate_rnd+full_chroma_int,format=rgba"
    sdr_out = _run_swatches("yuv420p", bytes(y8) + uv8 + uv8, sdr_vf)
    assert sdr_out[0] <= 2 and 124 <= sdr_out[2] <= 132 and sdr_out[4] >= 253


def test_zero_copy_gpu_video_cover_uv_and_transfer_mode():
    import video_win as vw

    assert vw.transfer_to_shader_mode("arib-std-b67") == 1
    assert vw.transfer_to_shader_mode("smpte2084") == 2
    assert vw.transfer_to_shader_mode("bt709") == 0
    assert vw.transfer_to_shader_mode("") == 0

    # Landscape 1920x1080 rotated 90deg CW -> portrait 1080x1920 into 454x806 (~9:16) card
    u0, v0, u1, v1 = vw.compute_video_cover_uv_bounds(1920, 1080, 90, 454, 806)
    assert 0.0 <= u0 < u1 <= 1.0 and 0.0 <= v0 < v1 <= 1.0
    assert abs((u1 - u0) - 1.0) < 0.02 and abs((v1 - v0) - 1.0) < 0.02

    # Wide 16:9 video into square 1:1 card must center-crop horizontally
    u0, v0, u1, v1 = vw.compute_video_cover_uv_bounds(1920, 1080, 0, 500, 500)
    assert v0 == 0.0 and v1 == 1.0
    assert pytest.approx(u1 - u0, abs=1e-4) == 1080.0 / 1920.0
    assert pytest.approx(u0 + u1, abs=1e-6) == 1.0
