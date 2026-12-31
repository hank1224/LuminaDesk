#!/usr/bin/env python3
"""LuminaDesk v3 Windows End-to-End Multi-Monitor Pipeline & GPU Verification."""
from __future__ import annotations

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
    cache = col.default_cache_dir()
    cache.mkdir(parents=True, exist_ok=True)
    print(f"=== LuminaDesk v3 Multi-Monitor Verification ({ROOT}) ===")

    # 1. Telemetry collector
    t0 = time.perf_counter()
    col.run(ROOT, cache, once=True)
    state = json.loads((cache / "state.json").read_text(encoding="utf-8"))
    print(
        f"[OK] state.json in {(time.perf_counter() - t0) * 1000:.0f} ms | "
        f"CPU={state['cpu']:.1f}% ({state['temperature'].get('clock_ghz')} GHz) "
        f"RAM={state['ram']['percent']:.1f}% "
        f"GPU={state['gpu']['percent']}% ({state['gpu']['celsius']}C) "
        f"CPU_Temp={state['temperature']['celsius']} ({state['temperature']['source']}) "
        f"Net={state['network']['interface']} Weather={state['weather']['temperature']}C"
    )

    # 2. Multi-monitor gallery frame bundles
    t1 = time.perf_counter()
    pf.run_daemon(ROOT, cache, once=True)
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
        [str(vpy), str(ROOT / "core" / "gpu_shell.py"), "--inspect", "--no-bg-threads"],
        timeout=45,
        check=False,
    )
    if proc.returncode != 0 or not verify_json.is_file():
        print(f"[FAIL] gpu_shell.py --inspect failed (rc={proc.returncode})")
        return 1

    summary = json.loads(verify_json.read_text(encoding="utf-8"))
    all_ok = bool(summary)
    for name, v in summary.items():
        print(
            f"[OK] GPU {name} [{v['layout_mode']}]: {v['width']}x{v['height']} @ {v['scale']}x | "
            f"HDR={v['hdr_active']} Peak={v['peak_nits']} nits | hud_rect={v['hud_rect_phys']} "
            f"items={v['items']} | Screenshot={v['screenshot_ok']} ({v['screenshot_path']})"
        )
        if not v.get("screenshot_ok"):
            all_ok = False
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
