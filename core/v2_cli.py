#!/usr/bin/env python3
"""LuminaDesk v2.0 Self-Check & Workspace Management CLI.

Implements docs/specs/v2-modular-widgets.md §9.3 & §10.1:
  - init-workspace   : Initialize clean v2 WORKSPACE_DIR (never overwrites existing v2 user files).
  - validate-layout  : Validate layout.json, check min_span/reserved_zones/conflicts, report grid sizes.
  - validate-widget  : Validate widget.json, dry-run source with timeout & secret redaction, validate output.
  - reload           : Signal running engine to hot-reload via CACHE_DIR/reload.req & ctrl/.

Usage:
  python -m core.v2_cli <subcommand> [options]
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time
from typing import Any

_CORE_DIR = Path(__file__).resolve().parent
if str(_CORE_DIR) not in sys.path:
    sys.path.insert(0, str(_CORE_DIR))

from widget_runtime import discover_widgets, run_widget_once  # noqa: E402
from widget_schema import (  # noqa: E402
    load_secrets,
    redact_secrets,
    validate_layout_doc,
    validate_widget_manifest,
    validate_widget_output,
)
from workspace_paths import (  # noqa: E402
    atomic_write_text,
    detect_os_name,
    init_workspace,
    read_json,
    resolve_cache_dir,
    resolve_workspace_dir,
)

DEFAULT_SIMULATED_MONITORS: list[dict[str, Any]] = [
    {"connector": "DISPLAY1", "primary": True, "physical_w": 2560, "physical_h": 1440, "scale": 1.25},
    {"connector": "DISPLAY2", "primary": False, "physical_w": 1920, "physical_h": 1080, "scale": 1.0},
]


def _emit(payload: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    status = "PASS" if payload.get("ok", True) else "FAIL"
    print(f"[{status}] {payload.get('command', 'luminadesk')}")
    if payload.get("summary"):
        print(f"  {payload['summary']}")
    for err in payload.get("errors") or []:
        print(f"  ERROR: {err}")
    for warn in payload.get("warnings") or []:
        print(f"  WARN : {warn}")


def cmd_init_workspace(args: argparse.Namespace) -> int:
    result = init_workspace(args.workspace, os_name=args.os, refresh_guide=not args.keep_guide)
    payload = {
        "command": "init-workspace",
        "ok": True,
        "summary": f"Workspace ready at {result['workspace_dir']} (created={result['created']}, preserved={result['preserved']})",
        **result,
    }
    _emit(payload, args.json)
    return 0


def cmd_validate_layout(args: argparse.Namespace) -> int:
    ws = resolve_workspace_dir(args.workspace, os_name=args.os)
    layout_path = ws / "layout.json"
    if not layout_path.is_file():
        payload = {
            "command": "validate-layout",
            "ok": False,
            "workspace_dir": str(ws),
            "errors": [f"layout.json not found at {layout_path}. Run 'init-workspace' first."],
            "warnings": [],
        }
        _emit(payload, args.json)
        return 1

    doc = read_json(layout_path)
    if doc is None:
        payload = {
            "command": "validate-layout",
            "ok": False,
            "workspace_dir": str(ws),
            "errors": [f"Failed to parse JSON in {layout_path}."],
            "warnings": [],
        }
        _emit(payload, args.json)
        return 1

    monitors = DEFAULT_SIMULATED_MONITORS
    if args.monitors_json:
        loaded_mons = read_json(Path(args.monitors_json))
        if isinstance(loaded_mons, list) and loaded_mons:
            monitors = loaded_mons

    res = validate_layout_doc(doc, monitors=monitors, os_name=args.os)
    mon_summaries = []
    if res["solved"]:
        for conn, m in res["solved"]["monitors"].items():
            g = m["grid"]
            pw = m.get("photo_wall")
            pw_desc = f"photo_wall={pw['w']}x{pw['h']}(max {pw['effective_max_cards']} cards)" if pw else "photo_wall=off"
            mon_summaries.append(
                f"{conn}: {g['cols']}x{g['rows']} grid, {pw_desc}, widgets={len(m['widgets'])} (hidden={len(m['hidden_widgets'])})"
            )

    payload = {
        "command": "validate-layout",
        "ok": res["ok"],
        "workspace_dir": str(ws),
        "summary": " | ".join(mon_summaries) if mon_summaries else "Schema checked.",
        "errors": res["errors"],
        "warnings": res["warnings"],
        "solved": res["solved"],
    }
    _emit(payload, args.json)
    return 0 if res["ok"] else 1


def cmd_validate_widget(args: argparse.Namespace) -> int:
    ws = resolve_workspace_dir(args.workspace, os_name=args.os)
    cache_dir = resolve_cache_dir(args.cache, os_name=args.os)
    target_os = detect_os_name(args.os) if args.os else detect_os_name()
    secrets = load_secrets(ws)
    registry = discover_widgets(ws, current_os=target_os)

    entry = registry.get(args.widget_id)
    if entry is None:
        # Also allow matching by directory name under workspace/widgets/<name>
        cand_dir = ws / "widgets" / args.widget_id
        if (cand_dir / "widget.json").is_file():
            man = read_json(cand_dir / "widget.json")
            entry = {
                "manifest": man,
                "widget_dir": cand_dir.resolve(),
                "is_builtin": False,
                "validation": validate_widget_manifest(man, widget_dir=cand_dir, current_os=target_os),
            }

    if entry is None:
        payload = {
            "command": "validate-widget",
            "widget_id": args.widget_id,
            "ok": False,
            "errors": [f"Widget '{args.widget_id}' not found in builtins or {ws / 'widgets'}."],
            "warnings": [],
        }
        _emit(payload, args.json)
        return 1

    man_val = entry["validation"]
    errors = list(man_val["errors"])
    warnings = list(man_val["warnings"])
    dry_run_output: dict[str, Any] | None = None

    if man_val["ok"] and not args.no_dry_run:
        dry_run_output = run_widget_once(
            entry["manifest"],
            widget_dir=entry["widget_dir"],
            cache_dir=cache_dir,
            secrets=secrets,
            context={},
            os_name=target_os,
        )
        out_val = validate_widget_output(
            dry_run_output,
            widget_dir=entry["widget_dir"],
            cache_dir=cache_dir,
        )
        errors.extend(out_val["errors"])
        warnings.extend(out_val["warnings"])
        if dry_run_output.get("status") == "error":
            err_body = ""
            for blk in dry_run_output.get("blocks") or []:
                if isinstance(blk, dict) and blk.get("body"):
                    err_body = str(blk["body"])
                    break
            errors.append(f"Dry-run returned error status: {err_body}")

    errors = [redact_secrets(e, secrets) for e in errors]
    warnings = [redact_secrets(w, secrets) for w in warnings]
    ok = len(errors) == 0

    payload = {
        "command": "validate-widget",
        "widget_id": args.widget_id,
        "ok": ok,
        "summary": f"Widget '{args.widget_id}' validated ({'dry-run skipped' if args.no_dry_run else 'with dry-run'}).",
        "errors": errors,
        "warnings": warnings,
        "output": dry_run_output,
    }
    _emit(payload, args.json)
    return 0 if ok else 1


def cmd_reload(args: argparse.Namespace) -> int:
    cache_dir = resolve_cache_dir(args.cache, os_name=args.os)
    cache_dir.mkdir(parents=True, exist_ok=True)
    ts_str = f"{time.time():.6f}"
    reload_req = cache_dir / "reload.req"
    ctrl_cmd = cache_dir / "ctrl" / f"cmd_{int(time.time() * 1000)}_reload.txt"
    atomic_write_text(reload_req, ts_str + "\n")
    atomic_write_text(ctrl_cmd, "reload\n")
    payload = {
        "command": "reload",
        "ok": True,
        "cache_dir": str(cache_dir),
        "reload_req": str(reload_req),
        "ctrl_cmd": str(ctrl_cmd),
        "summary": f"Hot-reload signaled in {cache_dir}.",
    }
    _emit(payload, args.json)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="luminadesk", description="LuminaDesk v2.0 Workspace & Widget CLI")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_init = sub.add_parser("init-workspace", help="Initialize clean v2.0 WORKSPACE_DIR defaults")
    p_init.add_argument("--workspace", default=None, help="Explicit WORKSPACE_DIR override")
    p_init.add_argument("--os", default=None, choices=["windows", "macos", "linux"], help="Target OS convention")
    p_init.add_argument("--keep-guide", action="store_true", help="Do not overwrite existing CUSTOMIZE.md")
    p_init.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    p_init.set_defaults(func=cmd_init_workspace)

    p_layout = sub.add_parser("validate-layout", help="Validate layout.json and check Grid constraints")
    p_layout.add_argument("--workspace", default=None, help="Explicit WORKSPACE_DIR override")
    p_layout.add_argument("--monitors-json", default=None, help="Optional JSON file listing connected monitors")
    p_layout.add_argument("--os", default=None, choices=["windows", "macos", "linux"], help="Target OS convention")
    p_layout.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    p_layout.set_defaults(func=cmd_validate_layout)

    p_widget = sub.add_parser("validate-widget", help="Validate widget.json and dry-run widget output")
    p_widget.add_argument("widget_id", help="Widget ID or folder name under widgets/")
    p_widget.add_argument("--workspace", default=None, help="Explicit WORKSPACE_DIR override")
    p_widget.add_argument("--cache", default=None, help="Explicit CACHE_DIR override")
    p_widget.add_argument("--os", default=None, choices=["windows", "macos", "linux"], help="Target OS convention")
    p_widget.add_argument("--no-dry-run", action="store_true", help="Validate manifest only without running source")
    p_widget.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    p_widget.set_defaults(func=cmd_validate_widget)

    p_reload = sub.add_parser("reload", help="Signal running LuminaDesk engine to hot-reload")
    p_reload.add_argument("--cache", default=None, help="Explicit CACHE_DIR override")
    p_reload.add_argument("--os", default=None, choices=["windows", "macos", "linux"], help="Target OS convention")
    p_reload.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    p_reload.set_defaults(func=cmd_reload)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
