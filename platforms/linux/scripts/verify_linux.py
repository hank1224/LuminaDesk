#!/usr/bin/env python3
"""LuminaDesk Linux End-to-End Telemetry, Dual-Monitor & Visual Verification Script.

Verifies:
1. Live Linux telemetry (CPU, RAM, hwmon temp / clock, NVML GPU/VRAM, Network, English weather).
2. Multi-monitor geometry + native HDR detection + per-monitor frame_<connector>.json contracts
   (including gallery_only zero HUD whitespace & Output-Aware HDR badge conditions).
3. If luminadesk@local is active in GNOME Shell, triggers Shell.Screenshot per-monitor visual
   capture (~/.cache/luminadesk/verify_<connector>.png + verify_state.json) and audits:
   - GPU GLSL shaders active (`gpu_shaders_active == True`)
   - 8 Liquid Glass HUD cards on hud_and_gallery monitors, 0 on gallery_only monitors
   - Native 16-bit P3 PQ Clutter.ColorStateParams on HDR display photo cards
   - Zero luminadesk warnings/errors in GNOME Shell journalctl logs.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "core"))
sys.path.insert(0, str(ROOT / "platforms" / "linux" / "core"))

from collage_core import resolve_monitor_modes  # noqa: E402
import collector_linux as col  # noqa: E402
import photoframe_linux as pf  # noqa: E402

RUNTIME_DIR = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
INSPECT_REQ = RUNTIME_DIR / "luminadesk-inspect.req"


def main() -> int:
    p = argparse.ArgumentParser(description="LuminaDesk Linux End-to-End Verification Script")
    p.add_argument("--root", type=Path, default=ROOT)
    p.add_argument("--config-dir", type=Path, default=None)
    args = p.parse_args()

    root = args.root.resolve()
    cfg_dir = col.resolve_config_dir(root, args.config_dir)
    cache = pf.default_cache_dir()
    settings = col.load_settings(root, config_dir=cfg_dir)
    monitors = pf.query_all_monitors()
    modes = resolve_monitor_modes(settings, monitors)

    print("=== 1. Monitors & Layout Modes ===")
    for m in monitors:
        conn = m["connector"]
        mode = modes.get(conn, "off")
        if m.get("hdr_active"):
            sdr_w, head = pf.resolve_hdr_photo_params(m, settings.get("photo_frame") or {})
            hdr_desc = f"HDR (ref={sdr_w:.0f}nits headroom={head:.2f}x)"
        else:
            hdr_desc = "SDR (1.00x)"
        print(
            f"  {conn}: {m['physical_w']}x{m['physical_h']}@{m.get('refresh_hz', 60):.0f}Hz "
            f"scale={m['scale']} {hdr_desc} -> mode={mode}"
        )

    print("\n=== 2. Telemetry State Check ===")
    state = col.read_json(cache / "state.json")
    if not state or abs(time.time() - float(state.get("updated_at") or 0)) > 10.0:
        state = col.run(root, cache, once=True, config_dir=cfg_dir)
    cpu = state.get("cpu")
    ram = state.get("ram") or {}
    gpu = state.get("gpu") or {}
    temp = state.get("temperature") or {}
    wx = state.get("weather") or {}
    vram_pct = gpu.get("vram_percent")
    vram_s = f"{vram_pct:.1f}%" if isinstance(vram_pct, (int, float)) else "--"
    print(f"  CPU: {cpu:.1f}% | Temp: {temp.get('celsius')}°C ({temp.get('label')}) | Clock: {temp.get('clock_ghz')} GHz")
    print(f"  RAM: {ram.get('percent'):.1f}% | GPU: {gpu.get('percent')}% ({gpu.get('celsius')}°C) | VRAM: {vram_s}")
    wx_desc = wx.get("description", "")
    print(f"  Weather: {wx.get('temperature')}°C | {wx_desc!r} | AQI={wx.get('aqi')} PM2.5={wx.get('pm25')}")
    assert all(32 <= ord(c) <= 126 for c in wx_desc), f"Non-ASCII weather description: {wx_desc!r}"

    print("\n=== 3. Per-Monitor Frame JSON Contract Check ===")
    active_mons = [m for m in monitors if modes.get(m["connector"], "off") != "off"]
    for m in active_mons:
        conn = m["connector"]
        mode = modes[conn]
        fpath = pf.monitor_frame_path(cache, conn)
        assert fpath.is_file(), f"Missing frame JSON for {conn}: {fpath}"
        fr = pf.read_json(fpath)
        assert isinstance(fr, dict) and fr.get("items"), f"Empty items in {fpath}"
        assert fr.get("layout_mode") == mode
        hud_r = fr.get("hud_rect_phys") or {}
        grad = fr.get("gradient") or {}
        if mode == "gallery_only":
            assert hud_r == {"x": 0, "y": 0, "w": 0, "h": 0}, f"gallery_only HUD rect not zero on {conn}: {hud_r}"
            assert grad.get("scrim_max_alpha") == 0.0, f"gallery_only scrim_max_alpha != 0 on {conn}"
        else:
            assert hud_r.get("w", 0) > 0 and hud_r.get("h", 0) > 0
            assert 2 <= len(grad.get("anchors") or []) <= 8
        n_hdr16 = sum(1 for it in fr["items"] if it.get("hdr_rgba16_path"))
        n_vid = sum(1 for it in fr["items"] if it.get("kind") == "video")
        print(
            f"  {conn} [{mode}]: {len(fr['items'])} cards ({n_vid} video, {n_hdr16} native 16-bit HDR), "
            f"anchors={len(grad.get('anchors') or [])}, theme={fr.get('theme', {}).get('mode')}/#{fr.get('theme', {}).get('accent')}"
        )

    print("\n=== 4. GNOME Shell Live Visual Inspection (Shell.Screenshot) ===")
    ext_state = ""
    try:
        ri = subprocess.run(["gnome-extensions", "info", "luminadesk@local"], capture_output=True, text=True, timeout=5, check=False)
        for ln in (ri.stdout or "").splitlines():
            if ln.strip().startswith("State:"):
                ext_state = ln.split(":", 1)[1].strip()
    except OSError:
        pass

    if not ext_state:
        print("  SKIP: luminadesk@local is not loaded in current GNOME Shell session.")
        return 0
    if ext_state.upper() == "ERROR":
        print("  FAIL: luminadesk@local is in State: ERROR! Recent gnome-shell logs:")
        jr = subprocess.run(
            ["journalctl", "--user", "-b", "/usr/bin/gnome-shell", "--since", "-5 min", "--no-pager"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        for ln in (jr.stdout or "").splitlines()[-25:]:
            if "luminadesk" in ln.lower() or "error" in ln.lower() or "stack" in ln.lower():
                print("   ", ln)
        return 1
    if ext_state.upper() not in ("ACTIVE", "ENABLED"):
        print(f"  SKIP: luminadesk@local state is {ext_state!r} (not active).")
        return 0

    verify_json = cache / "verify_state.json"
    prev_ts = float((pf.read_json(verify_json) or {}).get("captured_at") or 0.0)
    INSPECT_REQ.write_text(f"{time.time()}\n", encoding="utf-8")

    deadline = time.monotonic() + 8.0
    vstate = None
    while time.monotonic() < deadline:
        cur = pf.read_json(verify_json)
        if cur and float(cur.get("captured_at") or 0.0) > prev_ts:
            vstate = cur
            break
        time.sleep(0.25)

    assert vstate is not None, "Timed out waiting for GNOME Shell luminadesk@local inspect capture!"
    for conn, info in (vstate.get("monitors") or {}).items():
        print(
            f"  {conn} [{info['layout_mode']}]: screenshot_ok={info['screenshot_ok']} "
            f"gpu_shaders={info['gpu_shaders_active']} glass_cards={info['glass_cards_count']} "
            f"cards={len(info.get('cards') or [])} path={info.get('screenshot_path')}"
        )
        assert info["screenshot_ok"], f"Screenshot failed on {conn}: {info.get('screenshot_error')}"
        assert info["gpu_shaders_active"], f"GPU GLSL shaders not active on {conn}"
        if info["layout_mode"] == "hud_and_gallery":
            assert info["glass_cards_count"] == 8, f"Expected 8 Liquid Glass cards on {conn}"
        else:
            assert info["glass_cards_count"] == 0, f"Expected 0 HUD glass cards on gallery_only {conn}"
        for card in info.get("cards") or []:
            if card.get("hdr16"):
                cs = str(card.get("color_state") or "")
                print(f"    -> Card {card['idx']} Native 16-bit HDR ColorState: {cs}")
                assert "pq" in cs.lower(), f"Expected PQ ColorState on HDR card, got {cs!r}"
        if info.get("video_visible"):
            vcs = str(info.get("video_color_state") or "")
            vsz = info.get("video_surface_size")
            vmin = vstate.get("video_minimized")
            print(f"    -> Live Video: size={vsz} minimized={vmin} pq_bt2020={info.get('video_pq_bt2020')} ColorState={vcs}")
            if info.get("video_pq_bt2020"):
                assert "pq" in vcs.lower(), f"Expected PQ ColorState on native HDR video, got {vcs!r}"

    # Check GNOME Shell logs for any errors from luminadesk
    jr = subprocess.run(
        ["journalctl", "--user", "-b", "/usr/bin/gnome-shell", "--since", "-2 min", "--no-pager"],
        capture_output=True, text=True, timeout=5, check=False,
    )
    bad_lines = [
        ln for ln in (jr.stdout or "").splitlines()
        if "luminadesk" in ln.lower() and any(k in ln.lower() for k in ("error", "exception", "typeerror", "referenceerror", "failed"))
    ]
    if bad_lines:
        print("  WARNING: Found luminadesk error lines in gnome-shell log:")
        for ln in bad_lines[-10:]:
            print("   ", ln)
        return 1

    print("\nALL LINUX VERIFICATION CHECKS PASSED!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
