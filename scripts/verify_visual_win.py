#!/usr/bin/env python3
"""LuminaDesk Windows End-to-End Multi-Monitor Pipeline & GPU Verification."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core"))

import collector_win as col  # noqa: E402
import photoframe_win as pf  # noqa: E402


def main() -> int:
    p = argparse.ArgumentParser(description="LuminaDesk Windows End-to-End Verification")
    p.add_argument("--config-dir", type=Path, default=None)
    p.add_argument("--cache", type=Path, default=None)
    args = p.parse_args()

    cfg_dir = col.resolve_config_dir(ROOT, args.config_dir)
    cache = col.resolve_cache_dir(ROOT, args.cache)
    cache.mkdir(parents=True, exist_ok=True)
    print(f"=== LuminaDesk Multi-Monitor Verification ({ROOT}) ===")
    print(f"Config: {cfg_dir} | Cache: {cache}")

    # 1. Telemetry collector
    t0 = time.perf_counter()
    col.run(ROOT, cache, once=True, config_dir=cfg_dir)
    state = json.loads((cache / "state.json").read_text(encoding="utf-8"))
    wx = state.get("weather") or {}
    print(
        f"[OK] state.json in {(time.perf_counter() - t0) * 1000:.0f} ms | "
        f"CPU={state['cpu']:.1f}% ({state['temperature'].get('clock_ghz')} GHz) "
        f"RAM={state['ram']['percent']:.1f}% "
        f"GPU={state['gpu']['percent']}% ({state['gpu']['celsius']}C) "
        f"CPU_Temp={state['temperature']['celsius']} ({state['temperature']['source']}) "
        f"Net={state['network']['interface']} Weather={wx.get('temperature')}C"
    )

    # 2. Multi-monitor gallery frame bundles
    t1 = time.perf_counter()
    pf.run_daemon(ROOT, cache, once=True, config_dir=cfg_dir)
    mons = pf.query_all_monitors()
    print(f"[OK] photoframe_win in {(time.perf_counter() - t1) * 1000:.0f} ms across {len(mons)} monitors:")
    for m in mons:
        fp = pf.monitor_frame_path(cache, m["connector"])
        if not fp.is_file():
            print(f"  - {m['connector']}: (off / no frame)")
            continue
        fr = json.loads(fp.read_text(encoding="utf-8"))
        cs_list = [f"{it['format']}:{it['colorspace']}:HDR={it['is_hdr']}" for it in fr["items"]]
        print(
            f"  - {m['connector']} [{fr.get('layout_mode')}]: v{fr['version']} {fr['mode']} "
            f"{len(fr['items'])} items {cs_list} hud_rect={fr.get('hud_rect_phys')}"
        )

    # 3. Native D3D11 + DirectComposition Multi-Monitor GPU inspection & backbuffer capture
    vpy = ROOT / ".venv" / "Scripts" / "python.exe"
    verify_json = cache / "verify_state.json"
    verify_json.unlink(missing_ok=True)
    proc = subprocess.run(
        [
            str(vpy),
            str(ROOT / "core" / "gpu_shell.py"),
            "--inspect",
            "--no-bg-threads",
            "--config-dir",
            str(cfg_dir),
            "--cache",
            str(cache),
        ],
        timeout=45,
        check=False,
    )
    if proc.returncode != 0 or not verify_json.is_file():
        print(f"[FAIL] gpu_shell.py --inspect failed (rc={proc.returncode})")
        return 1

    summary = json.loads(verify_json.read_text(encoding="utf-8"))
    all_ok = bool(summary)
    for name, v in summary.items():
        v2_tag = f" | v2_widgets={v.get('widget_count', 0)} scrim={v.get('scrim_max_alpha', 0.0)}" if v.get("v2_mode") else ""
        print(
            f"[OK] GPU {name} [{v['layout_mode']}]: {v['width']}x{v['height']} @ {v['scale']}x | "
            f"HDR={v['hdr_active']} Peak={v['peak_nits']} nits | hud_rect={v['hud_rect_phys']} "
            f"items={v['items']}{v2_tag} | Screenshot={v['screenshot_ok']} ({v['screenshot_path']})"
        )
        if not v.get("screenshot_ok"):
            all_ok = False
        if v.get("v2_mode") and float(v.get("scrim_max_alpha", 0.0)) != 0.0:
            print(f"[FAIL] {name}: v2_mode must have scrim_max_alpha == 0.0 (got {v.get('scrim_max_alpha')})")
            all_ok = False

    zorder_path = cache / "verify_zorder.json"
    if zorder_path.is_file():
        zlist = json.loads(zorder_path.read_text(encoding="utf-8"))
        defview_z = next((item["z"] for item in zlist if item.get("cls") == "SHELLDLL_DefView"), None)
        hosts = [item for item in zlist if item.get("cls") == "LuminaDeskHost"]
        if defview_z is not None and hosts:
            bad_hosts = [h for h in hosts if h["z"] <= defview_z or not h.get("transparent")]
            if bad_hosts:
                print(f"[FAIL] Z-Order violation: defview_z={defview_z}, bad_hosts={bad_hosts}")
                all_ok = False
            else:
                print(f"[OK] Z-Order verified: SHELLDLL_DefView(Z={defview_z}) above {len(hosts)} transparent LuminaDeskHost surface(s)")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
