#!/usr/bin/env python3
"""Record LuminaDesk public showcase GIF & high-res screenshots using public demo photos.

Runs the real D3D11 + Apple Liquid Glass GPU renderer offscreen/hidden with ONLY
public photos from assets/demo/photos/ and clean synthetic telemetry/music state,
so zero personal data ever enters assets/demo/.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import math
from pathlib import Path
import shutil
import sys
import tempfile
import time

from PIL import Image, ImageGrab

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core"))

import collector_win as col  # noqa: E402
import gpu_shell as gs  # noqa: E402
import hud_canvas as hc  # noqa: E402
import photoframe_win as pf  # noqa: E402

DEMO_DIR = ROOT / "assets" / "demo"
DEMO_PHOTOS = DEMO_DIR / "photos"

DEMO_LOCATIONS = {
    "demo_01_kyoto.jpg": "Kyoto, Japan",
    "demo_02_alps.jpg": "Lauterbrunnen, Switzerland",
    "demo_03_coast.jpg": "Big Sur, California",
    "demo_04_forest.jpg": "Mount Fuji, Japan",
    "demo_05_sunset.jpg": "Reykjavik, Iceland",
    "demo_06_canyon.jpg": "Grand Canyon, Arizona",
    "demo_07_ocean.jpg": "Taipei, Taiwan",
    "demo_08_lake.jpg": "Chamonix, France",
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
        from PIL import ImageOps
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
        meta["is_hdr"] = (idx % 2 == 0)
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


def _create_hidden_hwnd(w: int, h: int) -> int:
    u32 = gs.u32
    k32 = gs.k32
    hinst = k32.GetModuleHandleW(None)
    cls = "LuminaDeskDemoCapture"
    cb = gs.WNDPROC(lambda hwnd, msg, wp, lp: u32.DefWindowProcW(hwnd, msg, wp, lp))
    _keep = cb
    u32.RegisterClassExW(ctypes.byref(gs.WNDCLASSEXW(
        cbSize=ctypes.sizeof(gs.WNDCLASSEXW), lpfnWndProc=cb, hInstance=hinst, lpszClassName=cls,
    )))
    hwnd = u32.CreateWindowExW(0x00200000 | 0x00000080, cls, "LuminaDeskDemo", 0x80000000, -4000, -4000, w, h, None, None, hinst, None)
    return hwnd, _keep


def record_gpu_demos() -> None:
    cfg = json.loads((ROOT / "config" / "settings.example.json").read_text(encoding="utf-8"))
    cfg["photo_frame"]["hdr_output"] = "off"  # Render clean 1:1 sRGB for web/GitHub GIF & PNGs
    fonts_dir = ROOT / "assets" / "fonts"
    state = _make_demo_state()
    music = _make_demo_music()

    with tempfile.TemporaryDirectory(prefix="luminadesk_demo_") as tmp:
        work = Path(tmp)

        # ---- 1. Primary Monitor (1920x1080 @ 1.0x -> 1600x900 PNG + 960x540 animated GIF) ----
        mon1 = dict(connector="DISPLAY1", primary=True, x=0, y=0, scale=1.0, physical_w=1920, physical_h=1080, logical_w=1920, logical_h=1080, taskbar_h=48, hdr_active=False)
        b1 = _build_bundle(["demo_02_alps.jpg", "demo_01_kyoto.jpg", "demo_03_coast.jpg", "demo_04_forest.jpg"], mon1, "hud_and_gallery", cfg, work, "g1")
        b2 = _build_bundle(["demo_06_canyon.jpg", "demo_05_sunset.jpg", "demo_08_lake.jpg"], mon1, "hud_and_gallery", cfg, work, "g2")

        hwnd1, _cb1 = _create_hidden_hwnd(1920, 1080)
        r1 = gs.D3D11LiquidRenderer(hwnd1, mon1, "hud_and_gallery", cfg, fonts_dir, override_size=(1920, 1080))
        r1.multi_monitor = True
        try:
            r1.apply_preloaded_frame(gs.AsyncFrameLoader.load_bundle_bytes(b1), animate=False)
            r1.set_selected_idx(0)
            for i, sp in enumerate(r1.card_select_springs):
                sp.snap(1.0 if i == 0 else 0.0)

            def sync_hud(bundle, sel_idx):
                _hx, _hy, hw, hh = r1.hud_rect
                rgba = r1.hud_worker.render_sync(hw, hh, settings=cfg, state=state, music=music, frame=bundle, photo_frame=bundle, selected_idx=sel_idx, video_muted=True)
                r1.upload_hud_bytes(hw, hh, rgba)

            sync_hud(b1, 0)

            # Save crisp static primary preview (1600x900)
            p_raw = work / "prim_full.png"
            rhx, rhy, rhw, rhh = r1.hud_rect
            hs = min(rhw / hc.DESIGN_W, rhh / hc.DESIGN_H)
            r1.cursor_x = r1.cursor_tx = rhx + 120.0 * hs
            r1.cursor_y = r1.cursor_ty = rhy + 895.0 * hs
            r1.glass_hover_springs["btn_next"].snap(0.65)
            r1.draw_frame(cfg, state, video_muted=True, capture_path=p_raw)
            with Image.open(p_raw) as im:
                im.resize((1600, 900), Image.Resampling.LANCZOS).save(DEMO_DIR / "preview_primary.png", "PNG", optimize=True)
            print("[OK] Saved assets/demo/preview_primary.png")

            # Record smooth animated GIF sequence (960x540 @ 15fps -> ~5.5s loop, ~80 frames)
            r1.glass_hover_springs["btn_next"].snap(0.0)
            gif_frames: list[Image.Image] = []
            gif_durations: list[int] = []
            cap_tmp = work / "f.png"
            fps_step = 1.0 / 15.0

            def capture_step(dur_ms: int = 66):
                # Advance springs deterministically by fps_step
                r1._last_step_t = time.monotonic() - fps_step
                r1.draw_frame(cfg, state, video_muted=True, capture_path=cap_tmp)
                with Image.open(cap_tmp) as im:
                    gif_frames.append(im.resize((800, 450), Image.Resampling.LANCZOS).convert("RGB"))
                    gif_durations.append(dur_ms)

            # Phase 1: Calm initial hold on Group 1 (10 frames)
            c1_sl = b1["items"][1]["slot_phys"]
            c1_cx = c1_sl["x"] + c1_sl["w"] * 0.5
            c1_cy = c1_sl["y"] + c1_sl["h"] * 0.5
            for i in range(10):
                t = i / 9.0
                r1.set_cursor_target(rhx + 240.0 * hs + (c1_cx - (rhx + 240.0 * hs)) * t, rhy + 420.0 * hs + (c1_cy - (rhy + 420.0 * hs)) * t)
                if i >= 6:
                    r1.set_hovered(1, None)
                capture_step(70)

            # Phase 2: Click card #1 -> Apple spring selection glow + Photo Card metadata switch (16 frames)
            r1.set_selected_idx(1)
            sync_hud(b1, 1)
            for i in range(16):
                capture_step(65)

            # Phase 3: Sweep cursor smoothly to "Next Photo" Liquid Glass button & hover glint (10 frames)
            btn_x = rhx + 121.0 * hs
            btn_y = rhy + 907.0 * hs
            for i in range(10):
                t = i / 9.0
                r1.set_cursor_target(c1_cx + (btn_x - c1_cx) * t, c1_cy + (btn_y - c1_cy) * t)
                if i >= 6:
                    r1.set_hovered(-1, "btn_next")
                capture_step(65)

            # Phase 4: Press "Next Photo" -> 1100ms linear-light spatial crossfade + staggered spring entrance into Group 2!
            r1.trigger_press("btn_next")
            capture_step(60)
            r1.apply_preloaded_frame(gs.AsyncFrameLoader.load_bundle_bytes(b2), animate=True)
            sync_hud(b2, 0)
            t_trans_base = time.monotonic()
            for i in range(24):
                # Drive transition elapsed time smoothly across 0..1400ms
                r1.transition_start = time.monotonic() - (i / 23.0) * 1.40
                if i == 5:
                    r1.set_hovered(-1, None)
                capture_step(65)
            r1.transition_start = None
            r1._release_frame_gpu(r1.prev_frame)
            r1.prev_frame = None
            r1.has_prev_bg = False

            # Phase 5: Hold on Group 2 + gentle cursor glint across HUD glass cards (14 frames)
            for i in range(14):
                t = i / 13.0
                r1.set_cursor_target(rhx + (80.0 + 300.0 * t) * hs, rhy + (340.0 + 180.0 * math.sin(t * math.pi)) * hs)
                capture_step(75)

            # Hold last frame briefly before loop
            gif_durations[-1] = 450

            # Quantize cleanly with 160-color adaptive palette for crisp gradients & GitHub-friendly < 6 MB size
            pal_frames = [f.quantize(colors=160, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.FLOYDSTEINBERG) for f in gif_frames]
            gif_path = DEMO_DIR / "demo.gif"
            pal_frames[0].save(
                gif_path,
                save_all=True,
                append_images=pal_frames[1:],
                duration=gif_durations,
                loop=0,
                optimize=True,
            )
            print(f"[OK] Saved assets/demo/demo.gif ({len(pal_frames)} frames, {gif_path.stat().st_size // 1024} KB)")
        finally:
            r1.close()
            gs.u32.DestroyWindow(hwnd1)

        # ---- 2. Secondary Monitor (1920x1080 gallery_only -> zero HUD, zero left whitespace) ----
        mon2 = dict(connector="DISPLAY2", primary=False, x=0, y=0, scale=1.0, physical_w=1920, physical_h=1080, logical_w=1920, logical_h=1080, taskbar_h=48, hdr_active=False)
        b_sec = _build_bundle(["demo_03_coast.jpg", "demo_07_ocean.jpg", "demo_05_sunset.jpg", "demo_01_kyoto.jpg"], mon2, "gallery_only", cfg, work, "sec")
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


def record_settings_preview() -> None:
    """Capture clean dark Settings UI screenshot pointing at public assets/demo/photos."""
    import settings_ui as su
    import tkinter as tk

    with tempfile.TemporaryDirectory(prefix="luminadesk_cfg_") as tmp:
        fake_root = Path(tmp)
        (fake_root / "config").mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / "config" / "settings.example.json", fake_root / "config" / "settings.json")

        orig_ml = tk.Tk.mainloop

        def _cap(self):
            def _do():
                self.update_idletasks()
                x = self.winfo_rootx()
                y = self.winfo_rooty()
                w = self.winfo_width()
                h = self.winfo_height()
                ImageGrab.grab(bbox=(max(0, x - 6), max(0, y - 36), x + w + 6, y + h + 6)).save(
                    DEMO_DIR / "preview_settings.png", "PNG", optimize=True
                )
                print("[OK] Saved assets/demo/preview_settings.png")
                self.destroy()
            self.after(550, _do)
            orig_ml(self)

        tk.Tk.mainloop = _cap
        try:
            su.open_settings_window(fake_root)
        finally:
            tk.Tk.mainloop = orig_ml


if __name__ == "__main__":
    record_gpu_demos()
    record_settings_preview()
