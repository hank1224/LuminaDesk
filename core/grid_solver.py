#!/usr/bin/env python3
"""LuminaDesk v2.0 Cross-Platform Desktop Grid Layout Solver.

Pure Python standard library implementation of docs/specs/v2-modular-widgets.md §3 & §4:
- macOS Desktop Widget-aligned grid proportions (cell_target_pt = 170.0, gutter_pt = 18.0).
- Exact safe_rect calculation per OS (Windows, macOS, Linux).
- Standard widget size families (small, medium, large, extraLarge, custom).
- Strict priority resolution: reserved_zones > photo_wall > widgets[] (in declaration order).
- Photo Wall min_span clamping & area-linked effective_max_cards (6 / 4 / 2).
- Never crashes on invalid or out-of-bounds layouts; emits structured warnings & safe fallbacks.
- Forces scrim_max_alpha = 0.0 (replaces v1 left-side scrim with per-card WCAG AA glass tint).

Shared directly by Windows and Linux; verified against tests/fixtures/v2_golden/ for Swift parity.
"""
from __future__ import annotations

import math
from typing import Any

from workspace_paths import detect_os_name

CELL_TARGET_PT = 170.0
GUTTER_PT = 18.0
MIN_COLS = 4
MAX_COLS = 14
MIN_ROWS = 3
MAX_ROWS = 10
MIN_CORNER_RADIUS_PT = 18.0
MAX_CORNER_RADIUS_PT = 26.0
CORNER_RADIUS_RATIO = 0.14

STANDARD_WIDGET_SIZES: dict[str, tuple[int, int]] = {
    "small": (1, 1),
    "medium": (2, 1),
    "large": (2, 2),
    "extraLarge": (4, 2),
}


def _clamp_int(val: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, int(val)))


def _clamp_float(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(val)))


def compute_safe_rect(monitor: dict[str, Any], os_name: str | None = None) -> dict[str, float]:
    """Compute logical-point safe_rect per docs/specs/v2-modular-widgets.md §3.1.

    Monitor input keys:
      - physical_w (int), physical_h (int), scale (float, default 1.0)
      - Optional OS bar heights in physical pixels or logical points:
          Windows: taskbar_h (phys px) or taskbar_pt (logical pt, default 48.0)
          macOS:   menu_bar_pt (default 25.0), dock_pt (default 70.0)
          Linux:   panel_pt (default 32.0), dock_pt (default 0.0)
    """
    target_os = detect_os_name(os_name) if os_name else detect_os_name()
    scale = float(monitor.get("scale") or 1.0)
    if not math.isfinite(scale) or scale <= 0.0:
        scale = 1.0
    phys_w = max(1, int(monitor["physical_w"]))
    phys_h = max(1, int(monitor["physical_h"]))
    logical_w = phys_w / scale
    logical_h = phys_h / scale

    if target_os == "windows":
        if "taskbar_pt" in monitor and monitor["taskbar_pt"] is not None:
            taskbar_pt = max(0.0, float(monitor["taskbar_pt"]))
        elif "taskbar_h" in monitor and monitor["taskbar_h"] is not None:
            taskbar_pt = max(0.0, float(monitor["taskbar_h"]) / scale)
        else:
            taskbar_pt = 48.0
        top_pt = 28.0
        left_pt = 32.0
        right_pt = 32.0
        bottom_pt = taskbar_pt + 28.0
    elif target_os == "macos":
        menu_bar_pt = max(0.0, float(monitor.get("menu_bar_pt", 25.0)))
        dock_pt = max(0.0, float(monitor.get("dock_pt", 70.0)))
        top_pt = menu_bar_pt + 20.0
        left_pt = 32.0
        right_pt = 32.0
        bottom_pt = dock_pt + 24.0
    else:  # linux (GNOME)
        if "panel_pt" in monitor and monitor["panel_pt"] is not None:
            panel_pt = max(0.0, float(monitor["panel_pt"]))
        elif "top_bar_h" in monitor and monitor["top_bar_h"] is not None:
            panel_pt = max(0.0, float(monitor["top_bar_h"]) / scale)
        else:
            panel_pt = 32.0
        if "dock_pt" in monitor and monitor["dock_pt"] is not None:
            dock_pt = max(0.0, float(monitor["dock_pt"]))
        elif "taskbar_h" in monitor and monitor["taskbar_h"] is not None:
            dock_pt = max(0.0, float(monitor["taskbar_h"]) / scale)
        else:
            dock_pt = 0.0
        top_pt = panel_pt + 20.0
        left_pt = 32.0
        right_pt = 32.0
        bottom_pt = dock_pt + 24.0

    safe_w = max(160.0, logical_w - left_pt - right_pt)
    safe_h = max(160.0, logical_h - top_pt - bottom_pt)
    return {
        "x_pt": round(left_pt, 4),
        "y_pt": round(top_pt, 4),
        "w_pt": round(safe_w, 4),
        "h_pt": round(safe_h, 4),
        "scale": scale,
        "logical_w_pt": round(logical_w, 4),
        "logical_h_pt": round(logical_h, 4),
    }


def compute_grid_metrics(
    monitor: dict[str, Any],
    os_name: str | None = None,
    grid_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute grid cols/rows, exact cell dimensions, and corner radius per spec §3.1."""
    safe = compute_safe_rect(monitor, os_name=os_name)
    safe_w = safe["w_pt"]
    safe_h = safe["h_pt"]
    scale = safe["scale"]

    cols = _clamp_int(
        math.floor((safe_w + GUTTER_PT) / (CELL_TARGET_PT + GUTTER_PT)),
        MIN_COLS,
        MAX_COLS,
    )
    rows = _clamp_int(
        math.floor((safe_h + GUTTER_PT) / (CELL_TARGET_PT + GUTTER_PT)),
        MIN_ROWS,
        MAX_ROWS,
    )

    if isinstance(grid_override, dict):
        ov_cols = grid_override.get("cols")
        ov_rows = grid_override.get("rows")
        if isinstance(ov_cols, int) and not isinstance(ov_cols, bool):
            cols = _clamp_int(ov_cols, MIN_COLS, MAX_COLS)
        if isinstance(ov_rows, int) and not isinstance(ov_rows, bool):
            rows = _clamp_int(ov_rows, MIN_ROWS, MAX_ROWS)

    cell_w_pt = (safe_w - GUTTER_PT * (cols - 1)) / cols
    cell_h_pt = (safe_h - GUTTER_PT * (rows - 1)) / rows
    corner_radius_pt = _clamp_float(
        min(cell_w_pt, cell_h_pt) * CORNER_RADIUS_RATIO,
        MIN_CORNER_RADIUS_PT,
        MAX_CORNER_RADIUS_PT,
    )

    return {
        "safe_rect_pt": {
            "x": safe["x_pt"],
            "y": safe["y_pt"],
            "w": safe["w_pt"],
            "h": safe["h_pt"],
        },
        "scale": scale,
        "cols": cols,
        "rows": rows,
        "gutter_pt": GUTTER_PT,
        "cell_w_pt": round(cell_w_pt, 4),
        "cell_h_pt": round(cell_h_pt, 4),
        "corner_radius_pt": round(corner_radius_pt, 4),
        "corner_radius_px": int(round(corner_radius_pt * scale)),
    }


def cell_rect_to_pt(grid: dict[str, Any], col: int, row: int, w: int, h: int) -> dict[str, float]:
    """Convert 0-indexed grid coordinates (col, row, w, h) to logical-point rectangle."""
    safe = grid["safe_rect_pt"]
    cw = grid["cell_w_pt"]
    ch = grid["cell_h_pt"]
    g = grid["gutter_pt"]
    x_pt = safe["x"] + col * (cw + g)
    y_pt = safe["y"] + row * (ch + g)
    w_pt = w * cw + (w - 1) * g
    h_pt = h * ch + (h - 1) * g
    return {
        "x": round(x_pt, 4),
        "y": round(y_pt, 4),
        "w": round(w_pt, 4),
        "h": round(h_pt, 4),
    }


def cell_rect_to_phys(grid: dict[str, Any], col: int, row: int, w: int, h: int) -> dict[str, int]:
    """Convert 0-indexed grid coordinates to physical pixel rectangle (exact integer edges)."""
    pt = cell_rect_to_pt(grid, col, row, w, h)
    s = grid["scale"]
    x0 = int(round(pt["x"] * s))
    y0 = int(round(pt["y"] * s))
    x1 = int(round((pt["x"] + pt["w"]) * s))
    y1 = int(round((pt["y"] + pt["h"]) * s))
    return {
        "x": x0,
        "y": y0,
        "w": max(1, x1 - x0),
        "h": max(1, y1 - y0),
    }


def compute_photo_wall_min_span(cols: int, rows: int) -> tuple[int, int]:
    """Return hard (min_w, min_h) for photo_wall per docs/specs/v2-modular-widgets.md §4.1."""
    min_w = min(cols, max(3, math.ceil(cols * 0.5)))
    min_h = min(rows, max(3, math.ceil(rows * 0.6)))
    return (min_w, min_h)


def compute_effective_max_cards(
    pw_w: int,
    pw_h: int,
    cols: int,
    rows: int,
    max_cards_override: int | None = None,
) -> int:
    """Compute area-linked photo collage card limit (6 / 4 / 2) per spec §4.2."""
    total = max(1, cols * rows)
    area_ratio = (max(0, pw_w) * max(0, pw_h)) / total
    if area_ratio >= 0.75 - 1e-9:
        base_limit = 6
    elif area_ratio >= 0.50 - 1e-9:
        base_limit = 4
    else:
        base_limit = 2

    if isinstance(max_cards_override, int) and not isinstance(max_cards_override, bool):
        return _clamp_int(min(base_limit, max_cards_override), 1, 6)
    return base_limit


def resolve_widget_span(entry: dict[str, Any]) -> tuple[int, int] | None:
    """Resolve widget (w, h) span from standard size name or explicit custom w/h."""
    size = str(entry.get("size", "")).strip()
    if size in STANDARD_WIDGET_SIZES:
        return STANDARD_WIDGET_SIZES[size]
    if size == "custom":
        w = entry.get("w")
        h = entry.get("h")
        if (
            isinstance(w, int)
            and not isinstance(w, bool)
            and isinstance(h, int)
            and not isinstance(h, bool)
            and w >= 1
            and h >= 1
        ):
            return (w, h)
    return None


def _rects_overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax < bx + bw and ax + aw > bx and ay < by + bh and ay + ah > by


def _cell_free(occupied: list[list[bool]], col: int, row: int, w: int, h: int, cols: int, rows: int) -> bool:
    if col < 0 or row < 0 or w <= 0 or h <= 0 or col + w > cols or row + h > rows:
        return False
    for r in range(row, row + h):
        for c in range(col, col + w):
            if occupied[r][c]:
                return False
    return True


def _mark_occupied(occupied: list[list[bool]], col: int, row: int, w: int, h: int) -> None:
    for r in range(row, row + h):
        for c in range(col, col + w):
            occupied[r][c] = True


def _find_largest_free_rect(
    occupied: list[list[bool]],
    cols: int,
    rows: int,
    preferred: tuple[int, int, int, int],
) -> tuple[int, int, int, int] | None:
    """Find largest non-overlapping grid rectangle (preferring proximity to preferred rect)."""
    pref_cx = preferred[0] + preferred[2] / 2.0
    pref_cy = preferred[1] + preferred[3] / 2.0
    best_key: tuple[int, float, int, int] | None = None
    best_rect: tuple[int, int, int, int] | None = None

    for r0 in range(rows):
        # Histogram of consecutive free cells upward/downward from r0
        col_blocked = [False] * cols
        for r1 in range(r0, rows):
            for c in range(cols):
                if occupied[r1][c]:
                    col_blocked[c] = True
            h = r1 - r0 + 1
            run_start = None
            for c in range(cols + 1):
                free = c < cols and not col_blocked[c]
                if free and run_start is None:
                    run_start = c
                elif not free and run_start is not None:
                    w = c - run_start
                    area = w * h
                    cx = run_start + w / 2.0
                    cy = r0 + h / 2.0
                    dist2 = (cx - pref_cx) ** 2 + (cy - pref_cy) ** 2
                    key = (area, -dist2, -run_start, -r0)
                    if best_key is None or key > best_key:
                        best_key = key
                        best_rect = (run_start, r0, w, h)
                    run_start = None
    return best_rect


def resolve_monitor_layout_config(
    layout_doc: dict[str, Any],
    monitors: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Map each connected monitor to its layout.json monitor entry.

    Supports exact connector keys (DISPLAY1, DP-2, HDMI-1, macOS Display UUID)
    as well as generic aliases ('primary', 'secondary', 'secondary_2', ...).
    """
    cfg_mons = layout_doc.get("monitors") if isinstance(layout_doc, dict) else {}
    if not isinstance(cfg_mons, dict):
        cfg_mons = {}

    resolved: dict[str, dict[str, Any]] = {}
    secondary_idx = 0
    for mon in monitors:
        conn = str(mon.get("connector") or mon.get("id") or "DISPLAY1")
        is_primary = bool(mon.get("primary"))

        exact = cfg_mons.get(conn)
        if isinstance(exact, dict):
            resolved[conn] = exact
            if not is_primary:
                secondary_idx += 1
            continue

        if is_primary:
            alias_entry = cfg_mons.get("primary") or cfg_mons.get("DISPLAY1")
            if isinstance(alias_entry, dict):
                resolved[conn] = alias_entry
                continue
            resolved[conn] = {
                "enabled": True,
                "reserved_zones": [],
                "photo_wall": {"enabled": True, "col": 0, "row": 0, "w": MAX_COLS, "h": MAX_ROWS},
                "widgets": [],
            }
        else:
            secondary_idx += 1
            alias_candidates = (
                ["secondary", f"DISPLAY{secondary_idx + 1}"]
                if secondary_idx == 1
                else [f"secondary_{secondary_idx}", "secondary", f"DISPLAY{secondary_idx + 1}"]
            )
            found = None
            for alias in alias_candidates:
                if isinstance(cfg_mons.get(alias), dict):
                    found = cfg_mons[alias]
                    break
            if found is not None:
                resolved[conn] = found
            else:
                resolved[conn] = {"enabled": False, "reserved_zones": [], "photo_wall": None, "widgets": []}
    return resolved


def solve_monitor_layout(
    monitor: dict[str, Any],
    monitor_cfg: dict[str, Any] | None,
    *,
    os_name: str | None = None,
    macos_desktop_mode: str = "full_stage",
) -> dict[str, Any]:
    """Solve one monitor's complete v2 Grid layout with priority conflict protection.

    Priority: reserved_zones > photo_wall > widgets[] (in declaration order).
    Never raises on malformed or out-of-bounds user config — clamps/hides and logs warnings.
    """
    target_os = detect_os_name(os_name) if os_name else detect_os_name()
    conn = str(monitor.get("connector") or monitor.get("id") or "DISPLAY1")
    cfg = monitor_cfg if isinstance(monitor_cfg, dict) else {}
    enabled = bool(cfg.get("enabled", True))
    grid = compute_grid_metrics(monitor, os_name=target_os, grid_override=cfg.get("grid_override"))
    cols = grid["cols"]
    rows = grid["rows"]
    warnings: list[dict[str, Any]] = []

    if not enabled:
        return {
            "connector": conn,
            "enabled": False,
            "os": target_os,
            "grid": grid,
            "scrim_max_alpha": 0.0,
            "reserved_zones": [],
            "photo_wall": None,
            "widgets": [],
            "hidden_widgets": [],
            "warnings": warnings,
        }

    occupied = [[False for _ in range(cols)] for _ in range(rows)]

    # 1. Reserved Zones (highest priority)
    resolved_reserved: list[dict[str, Any]] = []
    raw_zones = cfg.get("reserved_zones") or []
    if isinstance(raw_zones, list):
        for idx, z in enumerate(raw_zones):
            if not isinstance(z, dict):
                warnings.append({"code": "invalid_reserved_zone", "index": idx, "message": "Reserved zone must be an object."})
                continue
            zc = z.get("col")
            zr = z.get("row")
            zw = z.get("w")
            zh = z.get("h")
            if not all(isinstance(v, int) and not isinstance(v, bool) for v in (zc, zr, zw, zh)):
                warnings.append({"code": "invalid_reserved_zone", "index": idx, "message": "Reserved zone coordinates must be integers."})
                continue
            if zw <= 0 or zh <= 0:
                warnings.append({"code": "invalid_reserved_zone", "index": idx, "message": "Reserved zone w/h must be positive."})
                continue
            # Clamp partially out-of-bounds reserved zone to grid interior
            c0 = max(0, min(cols, zc))
            r0 = max(0, min(rows, zr))
            c1 = max(0, min(cols, zc + zw))
            r1 = max(0, min(rows, zr + zh))
            if c1 <= c0 or r1 <= r0:
                warnings.append({
                    "code": "reserved_zone_oob",
                    "index": idx,
                    "message": f"Reserved zone ({zc},{zr},{zw},{zh}) is completely outside {cols}x{rows} grid.",
                })
                continue
            cw, ch = c1 - c0, r1 - r0
            if (c0, r0, cw, ch) != (zc, zr, zw, zh):
                warnings.append({
                    "code": "reserved_zone_clamped",
                    "index": idx,
                    "message": f"Reserved zone clamped from ({zc},{zr},{zw},{zh}) to ({c0},{r0},{cw},{ch}).",
                })
            _mark_occupied(occupied, c0, r0, cw, ch)
            resolved_reserved.append({
                "col": c0,
                "row": r0,
                "w": cw,
                "h": ch,
                "reason": str(z.get("reason") or ""),
                "rect_pt": cell_rect_to_pt(grid, c0, r0, cw, ch),
                "rect_phys": cell_rect_to_phys(grid, c0, r0, cw, ch),
            })

    # 2. Photo Wall (second priority, protected by min_span)
    min_pw_w, min_pw_h = compute_photo_wall_min_span(cols, rows)
    resolved_pw: dict[str, Any] | None = None
    raw_pw = cfg.get("photo_wall")
    if isinstance(raw_pw, dict) and bool(raw_pw.get("enabled", True)):
        pw_c = raw_pw.get("col", 0)
        pw_r = raw_pw.get("row", 0)
        pw_w = raw_pw.get("w", cols)
        pw_h = raw_pw.get("h", rows)
        if not all(isinstance(v, int) and not isinstance(v, bool) for v in (pw_c, pw_r, pw_w, pw_h)):
            warnings.append({"code": "photo_wall_invalid_coords", "message": "photo_wall coordinates invalid; falling back to full free area."})
            pw_c, pw_r, pw_w, pw_h = 0, 0, cols, rows

        orig = (pw_c, pw_r, pw_w, pw_h)

        # Enforce min_span first, then clamp into grid
        if pw_w < min_pw_w or pw_h < min_pw_h:
            warnings.append({
                "code": "photo_wall_min_span_clamped",
                "message": f"photo_wall span ({pw_w}x{pw_h}) below min_span ({min_pw_w}x{min_pw_h}); expanded to min_span.",
            })
            pw_w = max(pw_w, min_pw_w)
            pw_h = max(pw_h, min_pw_h)

        pw_w = _clamp_int(pw_w, min_pw_w, cols)
        pw_h = _clamp_int(pw_h, min_pw_h, rows)
        pw_c = _clamp_int(pw_c, 0, cols - pw_w)
        pw_r = _clamp_int(pw_r, 0, rows - pw_h)

        if (pw_c, pw_r, pw_w, pw_h) != orig and not any(w["code"] == "photo_wall_min_span_clamped" for w in warnings):
            warnings.append({
                "code": "photo_wall_clamped",
                "message": f"photo_wall ({orig}) clamped to ({pw_c},{pw_r},{pw_w},{pw_h}) within {cols}x{rows} grid.",
            })

        # Ensure zero overlap with reserved_zones
        if not _cell_free(occupied, pw_c, pw_r, pw_w, pw_h, cols, rows):
            fallback = _find_largest_free_rect(occupied, cols, rows, (pw_c, pw_r, pw_w, pw_h))
            if fallback is None:
                warnings.append({
                    "code": "photo_wall_blocked_by_reserved",
                    "message": "No free grid cells remain after reserved_zones; photo_wall disabled on this monitor.",
                })
                resolved_pw = None
            else:
                fc, fr, fw, fh = fallback
                warnings.append({
                    "code": "photo_wall_relocated",
                    "message": f"photo_wall collided with reserved_zones; relocated to largest free rect ({fc},{fr},{fw},{fh}).",
                })
                pw_c, pw_r, pw_w, pw_h = fc, fr, fw, fh
                _mark_occupied(occupied, pw_c, pw_r, pw_w, pw_h)
                area_ratio = round((pw_w * pw_h) / (cols * rows), 4)
                resolved_pw = {
                    "enabled": True,
                    "col": pw_c,
                    "row": pw_r,
                    "w": pw_w,
                    "h": pw_h,
                    "min_span": {"w": min_pw_w, "h": min_pw_h},
                    "area_ratio": area_ratio,
                    "effective_max_cards": compute_effective_max_cards(
                        pw_w, pw_h, cols, rows, raw_pw.get("max_cards_override")
                    ),
                    "rect_pt": cell_rect_to_pt(grid, pw_c, pw_r, pw_w, pw_h),
                    "rect_phys": cell_rect_to_phys(grid, pw_c, pw_r, pw_w, pw_h),
                }
        else:
            _mark_occupied(occupied, pw_c, pw_r, pw_w, pw_h)
            area_ratio = round((pw_w * pw_h) / (cols * rows), 4)
            resolved_pw = {
                "enabled": True,
                "col": pw_c,
                "row": pw_r,
                "w": pw_w,
                "h": pw_h,
                "min_span": {"w": min_pw_w, "h": min_pw_h},
                "area_ratio": area_ratio,
                "effective_max_cards": compute_effective_max_cards(
                    pw_w, pw_h, cols, rows, raw_pw.get("max_cards_override")
                ),
                "rect_pt": cell_rect_to_pt(grid, pw_c, pw_r, pw_w, pw_h),
                "rect_phys": cell_rect_to_phys(grid, pw_c, pw_r, pw_w, pw_h),
            }

    # 3. Widgets (third priority; suppressed on macOS native_coexistence per spec §6.1 & §8.1)
    resolved_widgets: list[dict[str, Any]] = []
    hidden_widgets: list[dict[str, Any]] = []
    suppress_widgets = (target_os == "macos" and macos_desktop_mode == "native_coexistence")
    raw_widgets = cfg.get("widgets") or []
    seen_ids: set[str] = set()

    if isinstance(raw_widgets, list):
        for idx, entry in enumerate(raw_widgets):
            if not isinstance(entry, dict):
                warnings.append({"code": "invalid_widget_entry", "index": idx, "message": "Widget entry must be an object."})
                continue
            inst_id = str(entry.get("instance_id") or f"widget_{idx}").strip()
            widget_id = str(entry.get("widget_id") or "").strip()
            if inst_id in seen_ids:
                warnings.append({"code": "duplicate_instance_id", "instance_id": inst_id, "message": f"Duplicate instance_id '{inst_id}'; hidden."})
                hidden_widgets.append({"instance_id": inst_id, "widget_id": widget_id, "reason": "duplicate_instance_id"})
                continue
            seen_ids.add(inst_id)

            if suppress_widgets:
                hidden_widgets.append({"instance_id": inst_id, "widget_id": widget_id, "reason": "macos_native_coexistence"})
                continue

            span = resolve_widget_span(entry)
            wc = entry.get("col")
            wr = entry.get("row")
            if span is None or not (isinstance(wc, int) and not isinstance(wc, bool) and isinstance(wr, int) and not isinstance(wr, bool)):
                warnings.append({"code": "invalid_widget_geometry", "instance_id": inst_id, "message": f"Widget '{inst_id}' has invalid size or coordinates; hidden."})
                hidden_widgets.append({"instance_id": inst_id, "widget_id": widget_id, "reason": "invalid_geometry"})
                continue

            ww, wh = span
            if wc < 0 or wr < 0 or wc + ww > cols or wr + wh > rows:
                warnings.append({
                    "code": "widget_out_of_bounds",
                    "instance_id": inst_id,
                    "message": f"Widget '{inst_id}' ({wc},{wr},{ww},{wh}) exceeds {cols}x{rows} grid; hidden.",
                })
                hidden_widgets.append({"instance_id": inst_id, "widget_id": widget_id, "reason": "out_of_bounds"})
                continue

            if not _cell_free(occupied, wc, wr, ww, wh, cols, rows):
                warnings.append({
                    "code": "widget_overlap",
                    "instance_id": inst_id,
                    "message": f"Widget '{inst_id}' ({wc},{wr},{ww},{wh}) overlaps higher-priority zone or earlier widget; hidden.",
                })
                hidden_widgets.append({"instance_id": inst_id, "widget_id": widget_id, "reason": "overlap"})
                continue

            _mark_occupied(occupied, wc, wr, ww, wh)
            resolved_widgets.append({
                "instance_id": inst_id,
                "widget_id": widget_id,
                "size": str(entry.get("size")),
                "col": wc,
                "row": wr,
                "w": ww,
                "h": wh,
                "config": entry.get("config") if isinstance(entry.get("config"), dict) else {},
                "rect_pt": cell_rect_to_pt(grid, wc, wr, ww, wh),
                "rect_phys": cell_rect_to_phys(grid, wc, wr, ww, wh),
            })

    return {
        "connector": conn,
        "enabled": True,
        "os": target_os,
        "macos_desktop_mode": macos_desktop_mode if target_os == "macos" else None,
        "grid": grid,
        "scrim_max_alpha": 0.0,
        "reserved_zones": resolved_reserved,
        "photo_wall": resolved_pw,
        "widgets": resolved_widgets,
        "hidden_widgets": hidden_widgets,
        "warnings": warnings,
    }


def solve_layout(
    layout_doc: dict[str, Any],
    monitors: list[dict[str, Any]],
    *,
    os_name: str | None = None,
) -> dict[str, Any]:
    """Solve all connected monitors against layout.json."""
    target_os = detect_os_name(os_name) if os_name else detect_os_name()
    macos_cfg = layout_doc.get("macos") if isinstance(layout_doc, dict) else {}
    if not isinstance(macos_cfg, dict):
        macos_cfg = {}
    desktop_mode = str(macos_cfg.get("desktop_mode") or "full_stage")
    if desktop_mode not in ("full_stage", "native_coexistence"):
        desktop_mode = "full_stage"
    sync_wallpaper = True if desktop_mode == "native_coexistence" else bool(macos_cfg.get("sync_system_wallpaper", False))

    mapped = resolve_monitor_layout_config(layout_doc, monitors)
    results: dict[str, dict[str, Any]] = {}
    for mon in monitors:
        conn = str(mon.get("connector") or mon.get("id") or "DISPLAY1")
        results[conn] = solve_monitor_layout(
            mon,
            mapped.get(conn),
            os_name=target_os,
            macos_desktop_mode=desktop_mode,
        )

    return {
        "schema_version": 2,
        "os": target_os,
        "macos": {
            "desktop_mode": desktop_mode,
            "sync_system_wallpaper": sync_wallpaper,
        },
        "monitors": results,
    }
