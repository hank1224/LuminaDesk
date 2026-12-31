#!/usr/bin/env python3
"""Record LuminaDesk public showcase GIF (Red -> Blue -> Green ambient loop) & PNG previews.

Uses the real D3D11 + Apple Liquid Glass GPU renderer with ONLY public photos in
assets/demo/photos/ and clean synthetic telemetry/music state (zero personal data).
Encodes the final GIF with FFmpeg two-pass palettegen/paletteuse for zero banding,
true-to-life exposure, and seamless Red -> Blue -> Green -> Red looping.
"""
from __future__ import annotations

import ctypes
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

from PIL import Image, ImageGrab, ImageOps

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core"))

import collector_win as col  # noqa: E402
import gpu_shell as gs  # noqa: E402
import hud_canvas as hc  # noqa: E402
import photoframe_win as pf  # noqa: E402

DEMO_DIR = ROOT / "assets" / "demo"
DEMO_PHOTOS = DEMO_DIR / "photos"

DEMO_LOCATIONS = {
    "red_01_autumn.jpg": "Kyoto, Japan",
    "red_02_sunset.jpg": "Tamsui, Taipei",
    "red_03_torii.jpg": "Fushimi Inari, Kyoto",
    "blue_01_ocean.jpg": "Okinawa, Japan",
    "blue_02_glacier.jpg": "Lauterbrunnen, Switzerland",
    "blue_03_night.jpg": "Paris, France",
    "green_01_forest.jpg": "Alishan, Taiwan",
    "green_02_falls.jpg": "Columbia River Gorge, USA",
    "green_03_tea.jpg": "Nantou, Taiwan",
}


def _build_bundle(photo_names: list[str], mon: dict, layout_mode: str, cfg: dict, work_dir: Path, tag: str) -> dict:
    mscale = mon["scale"]
    W, H = mon["physical_w"], mon["physical_h"]
    hud_rect, gallery_rect = pf.compute_layout_geometry(mon, cfg, layout_mode=layout_mode)
    gap_phys = max(14, round(20 * mscale))
    radius_phys = max(16, round(22 * mscale))
    bdir = work_dir / f"b_{tag}"
    bdir.mkdir(parents=True, exist_ok=True)
    geo = pf.ReverseGeocoder(work_dir / "geo.json")

    picked = []
    for name in photo_names:
        p = DEMO_PHOTOS / name
        srgb, base, gm, cs = pf.decode_photo_with_hdr(p)
        picked.append(dict(
            entry=dict(path=str(p), name=name),
            srgb=srgb, base=base, gainmap=gm, colorspace=cs,
            orig_size=base.size, aspect=base.size[0] / max(1, base.size[1]),
        ))

    ordered, slots = pf.solve_collage(picked, gallery_rect, gap_phys)
    gradient, theme = pf.compute_spatial_gradient_and_theme(
        [it["srgb"] for it in ordered], slots, mon, cfg, layout_mode=layout_mode
    )

    items_meta = []
    for idx, (it, (sx, sy, sw, sh)) in enumerate(zip(ordered, slots)):
        fitted = ImageOps.contain(it["base"], (sw, sh), Image.Resampling.LANCZOS).convert("RGBA")
        cw, ch = fitted.size
        px = sx + (sw - cw) // 2
        py = sy + (sh - ch) // 2
        braw = bdir / f"card_{idx}.rgba"
        braw.write_bytes(fitted.tobytes())
        meta = pf.extract_photo_metadata(
            Path(it["entry"]["path"]), geo, "en", allow_network=False, img_size=it["orig_size"], is_hdr=False
        )
        meta["location"] = DEMO_LOCATIONS.get(it["entry"]["name"], "Taipei, Taiwan")
        meta["is_hdr"] = True
        slot_phys = dict(x=px, y=py, w=cw, h=ch)
        slot_log = dict(x=round(px / mscale), y=round(py / mscale), w=round(cw / mscale), h=round(ch / mscale))
        meta.update(
            slot=slot_log, slot_phys=slot_phys,
            base_rgba_path=str(braw), base_w=cw, base_h=ch,
            colorspace=it["colorspace"], gainmap_path="",
        )
        items_meta.append(meta)

    return dict(
        version=5,
        bundle_id=f"demo_{tag}",
        updated_at=time.time(),
        mode="collage",
        layout_mode=layout_mode,
        monitor=mon["connector"],
        width=W, height=H, scale=mscale,
        hud_rect_phys=dict(x=hud_rect[0], y=hud_rect[1], w=hud_rect[2], h=hud_rect[3]),
        radius_phys=radius_phys,
        crossfade_ms=1100,
        gradient=gradient,
        theme=theme,
        video=None,
        items=items_meta,
    )


def _make_demo_state() -> dict:
    return {
        "updated_at": time.time(),
        "clock": {"date": "Thursday, 31 December 2026", "time": "10:30:00"},
        "cpu": 18.4,
        "gpu": {"percent": 24.0, "celsius": 46.0, "vram_used": 1_820_000_000, "vram_total": 8_589_934_592, "vram_percent": 21.2},
        "ram": {"used": 10_400_000_000, "total": 34_259_927_040, "percent": 30.4},
        "temperature": {"celsius": 51.2, "label": "Tctl", "source": "pawnio_bridge", "clock_ghz": 4.15},
        "network": {"interface": "Ethernet", "up": True, "rx": 1_480_000.0, "tx": 264_000.0},
        "alerts": {"cpu": "normal", "ram": "normal", "temperature": "normal"},
        "weather": {
            "temperature": 21.5, "feels": 20.8, "humidity": 68.0, "rain": 0.0,
            "wind": 9.4, "direction": "NE", "description": "晴時多雲",
            "uv_index": 3.0, "rain_prob": 10, "fetched_at": time.time(),
            "sunrise": "06:38", "sunset": "17:14", "aqi": 42.0, "pm25": 14.5,
        },
    }


def _make_demo_music() -> dict:
    return {
        "status": "Playing",
        "player": "Spotify",
        "title": "夜に駆ける · Racing Into The Night",
        "artist": "YOASOBI",
        "album": "THE BOOK",
    }


def _create_hidden_hwnd(w: int, h: int):
    u32 = gs.u32
    k32 = gs.k32
    hinst = k32.GetModuleHandleW(None)
    cls = "LuminaDeskDemoCapture"
    cb = gs.WNDPROC(lambda hwnd, msg, wp, lp: u32.DefWindowProcW(hwnd, msg, wp, lp))
    u32.RegisterClassExW(ctypes.byref(gs.WNDCLASSEXW(
        cbSize=ctypes.sizeof(gs.WNDCLASSEXW), lpfnWndProc=cb, hInstance=hinst, lpszClassName=cls,
    )))
    hwnd = u32.CreateWindowExW(0x00200000 | 0x00000080, cls, "LuminaDeskDemo", 0x80000000, -4000, -4000, w, h, None, None, hinst, None)
    return hwnd, cb


def record_gpu_demos() -> None:
    cfg = json.loads((ROOT / "config" / "settings.example.json").read_text(encoding="utf-8"))
    cfg["photo_frame"]["hdr_output"] = "off"  # Render exact sRGB for web/GitHub previews
    fonts_dir = ROOT / "assets" / "fonts"
    state = _make_demo_state()
    music = _make_demo_music()

    with tempfile.TemporaryDirectory(prefix="luminadesk_demo_") as tmp:
        work = Path(tmp)
        frames_dir = work / "gif_frames"
        frames_dir.mkdir(parents=True, exist_ok=True)

        mon1 = dict(connector="DISPLAY1", primary=True, x=0, y=0, scale=1.0, physical_w=1920, physical_h=1080, logical_w=1920, logical_h=1080, taskbar_h=48, hdr_active=False)
        b_red = _build_bundle(["red_03_torii.jpg", "red_02_sunset.jpg", "red_01_autumn.jpg"], mon1, "hud_and_gallery", cfg, work, "red")
        b_blue = _build_bundle(["blue_02_glacier.jpg", "blue_01_ocean.jpg", "blue_03_night.jpg"], mon1, "hud_and_gallery", cfg, work, "blue")
        b_green = _build_bundle(["green_02_falls.jpg", "green_01_forest.jpg", "green_03_tea.jpg"], mon1, "hud_and_gallery", cfg, work, "green")

        hwnd1, _cb1 = _create_hidden_hwnd(1920, 1080)
        r1 = gs.D3D11LiquidRenderer(hwnd1, mon1, "hud_and_gallery", cfg, fonts_dir, override_size=(1920, 1080))
        r1.multi_monitor = True
        try:
            def sync_hud(bundle, sel_idx):
                # Keep demo telemetry timestamps fresh so metrics never go stale mid-capture!
                state["updated_at"] = time.time()
                state["weather"]["fetched_at"] = time.time()
                _hx, _hy, hw, hh = r1.hud_rect
                rgba = r1.hud_worker.render_sync(
                    hw, hh, settings=cfg, state=state, music=music,
                    frame=bundle, photo_frame=bundle, selected_idx=sel_idx, video_muted=True,
                )
                r1.upload_hud_bytes(hw, hh, rgba)

            rhx, rhy, rhw, rhh = r1.hud_rect
            hs = min(rhw / hc.DESIGN_W, rhh / hc.DESIGN_H)
            btn_x = rhx + 121.0 * hs
            btn_y = rhy + 907.0 * hs
            fps = 14
            fps_step = 1.0 / fps
            frame_idx = 0
            cap_tmp = work / "cur.png"

            def capture_frame(save_preview: Path | None = None):
                nonlocal frame_idx
                r1._last_step_t = time.monotonic() - fps_step
                r1.draw_frame(cfg, state, video_muted=True, capture_path=cap_tmp)
                with Image.open(cap_tmp) as im:
                    if save_preview is not None:
                        im.resize((1600, 900), Image.Resampling.LANCZOS).save(save_preview, "PNG", optimize=True)
                    im.resize((960, 540), Image.Resampling.LANCZOS).save(frames_dir / f"f_{frame_idx:04d}.png", "PNG")
                frame_idx += 1

            def animate_group_cycle(cur_b: dict, next_b: dict, preview_out: Path | None = None):
                # 1. Hold briefly on card 0, sweep cursor & click card 1 to show focus glow + metadata update
                c1_sl = cur_b["items"][1]["slot_phys"]
                c1_cx = c1_sl["x"] + c1_sl["w"] * 0.5
                c1_cy = c1_sl["y"] + c1_sl["h"] * 0.5
                for i in range(6):
                    t = i / 5.0
                    r1.set_cursor_target(rhx + 240.0 * hs + (c1_cx - (rhx + 240.0 * hs)) * t, rhy + 420.0 * hs + (c1_cy - (rhy + 420.0 * hs)) * t)
                    if i >= 4:
                        r1.set_hovered(1, None)
                    capture_frame(save_preview=preview_out if i == 2 else None)

                # Click card #1
                r1.set_selected_idx(1)
                sync_hud(cur_b, 1)
                for i in range(10):
                    capture_frame()

                # Sweep to Next Photo button & press
                for i in range(5):
                    t = i / 4.0
                    r1.set_cursor_target(c1_cx + (btn_x - c1_cx) * t, c1_cy + (btn_y - c1_cy) * t)
                    if i >= 3:
                        r1.set_hovered(-1, "btn_next")
                    capture_frame()

                r1.trigger_press("btn_next")
                capture_frame()

                # Smooth linear-light crossfade to next color mood!
                r1.apply_preloaded_frame(gs.AsyncFrameLoader.load_bundle_bytes(next_b), animate=True)
                sync_hud(next_b, 0)
                for i in range(15):
                    r1.transition_start = time.monotonic() - (i / 14.0) * 1.38
                    if i == 3:
                        r1.set_hovered(-1, None)
                    capture_frame()
                r1.transition_start = None
                r1._release_frame_gpu(r1.prev_frame)
                r1.prev_frame = None
                r1.has_prev_bg = False
                for _ in range(3):
                    capture_frame()

            # Initialize on Group 1 (RED)
            r1.apply_preloaded_frame(gs.AsyncFrameLoader.load_bundle_bytes(b_red), animate=False)
            r1.set_selected_idx(0)
            for i, sp in enumerate(r1.card_select_springs):
                sp.snap(1.0 if i == 0 else 0.0)
            sync_hud(b_red, 0)

            # Seamless 3-Mood Loop: RED -> BLUE -> GREEN -> RED
            animate_group_cycle(b_red, b_blue, preview_out=DEMO_DIR / "preview_primary.png")
            animate_group_cycle(b_blue, b_green)
            animate_group_cycle(b_green, b_red)

            # Encode with FFmpeg two-pass palettegen for cinema-grade, non-overexposed GIF!
            ffmpeg = shutil.which("ffmpeg")
            gif_path = DEMO_DIR / "demo.gif"
            if ffmpeg:
                pal_path = work / "palette.png"
                subprocess.run(
                    [ffmpeg, "-y", "-v", "error", "-framerate", str(fps), "-i", str(frames_dir / "f_%04d.png"),
                     "-vf", "palettegen=max_colors=256:stats_mode=diff", str(pal_path)],
                    check=True,
                )
                subprocess.run(
                    [ffmpeg, "-y", "-v", "error", "-framerate", str(fps), "-i", str(frames_dir / "f_%04d.png"),
                     "-i", str(pal_path),
                     "-lavfi", "paletteuse=dither=sierra2_4a:diff_mode=rectangle", str(gif_path)],
                    check=True,
                )
                print(f"[OK] Encoded FFmpeg palettegen demo.gif ({frame_idx} frames, {gif_path.stat().st_size // 1024} KB)")
            else:
                # Single-pass Pillow fallback
                imgs = [Image.open(frames_dir / f"f_{i:04d}.png").convert("RGB").quantize(colors=256, method=Image.Quantize.MEDIANCUT) for i in range(frame_idx)]
                imgs[0].save(gif_path, save_all=True, append_images=imgs[1:], duration=int(1000 / fps), loop=0, optimize=True)
                print(f"[OK] Encoded Pillow demo.gif ({frame_idx} frames, {gif_path.stat().st_size // 1024} KB)")
        finally:
            r1.close()
            gs.u32.DestroyWindow(hwnd1)

        # ---- 2. Secondary Monitor (1920x1080 gallery_only -> Blue/Green rich collage, zero whitespace) ----
        mon2 = dict(connector="DISPLAY2", primary=False, x=0, y=0, scale=1.0, physical_w=1920, physical_h=1080, logical_w=1920, logical_h=1080, taskbar_h=48, hdr_active=False)
        b_sec = _build_bundle(["blue_02_glacier.jpg", "green_02_falls.jpg", "red_02_sunset.jpg", "green_03_tea.jpg"], mon2, "gallery_only", cfg, work, "sec")
        hwnd2, _cb2 = _create_hidden_hwnd(1920, 1080)
        r2 = gs.D3D11LiquidRenderer(hwnd2, mon2, "gallery_only", cfg, fonts_dir, override_size=(1920, 1080))
        try:
            r2.apply_preloaded_frame(gs.AsyncFrameLoader.load_bundle_bytes(b_sec), animate=False)
            p_sec = work / "sec_full.png"
            r2.draw_frame(cfg, state, video_muted=True, capture_path=p_sec)
            with Image.open(p_sec) as im:
                im.resize((1280, 720), Image.Resampling.LANCZOS).save(DEMO_DIR / "preview_secondary.png", "PNG", optimize=True)
            print("[OK] Saved assets/demo/preview_secondary.png")
        finally:
            r2.close()
            gs.u32.DestroyWindow(hwnd2)


if __name__ == "__main__":
    record_gpu_demos()
