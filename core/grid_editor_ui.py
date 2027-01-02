#!/usr/bin/env python3
"""LuminaDesk v2.0 Interactive Desktop Grid & Widget Arranger (Native Dark Tkinter Canvas).

Designed following docs/DESIGN.md, interaction-design (Hick/Fitts/Norman/Gestalt),
interfaces-that-feel (blame-free states), and apple-design (1:1 grab offset, Undo over confirm):
- 4 quiet 1-click presets: Left Quiet, Right Dock, Bottom Bar, Full-Bleed Memory Wall.
- Direct 1:1 drag with live snap-landing ghost & neighbor push-aside reflow preview.
- Photo Wall magnetic min_span boundary guard.
- Progressive-disclosure Add Widget drawer (Built-in Quiet Cards / Your Custom Widgets).
- Instant 1-click Undo stack + atomic layout.json write triggering live GPU spring reflow.

100% Python stdlib + Tkinter (Smart App Control compliant, zero WebView overhead).
"""
from __future__ import annotations

import copy
import ctypes
import json
import os
from pathlib import Path
import sys
import tkinter as tk
from tkinter import ttk
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "core") not in sys.path:
    sys.path.insert(0, str(ROOT / "core"))

import collector_win as col  # noqa: E402
import grid_solver as gs  # noqa: E402
import photoframe_win as pf  # noqa: E402
import widget_runtime as wr  # noqa: E402
import workspace_paths as wp  # noqa: E402


BG = "#15181E"
SURFACE = "#1E232C"
CARD_BG = "#252B36"
CARD_SEL = "#2F3A4D"
PW_BG = "#1D283A"
PW_BORDER = "#5A92D6"
GHOST_OK = "#60A5FA"
GHOST_WARN = "#F59E0B"
BORDER = "#303948"
FG = "#F2F5F8"
MUTED = "#9CA6B4"
ACCENT = "#74B9FF"
SUCCESS = "#6EE7B7"
WARN = "#FBBF24"


FRIENDLY_NAMES = {
    "builtin.clock": ("Clock", "Quiet time & date"),
    "builtin.weather": ("Weather", "Local temperature & air quality"),
    "builtin.system_telemetry": ("System", "CPU, RAM, GPU & 60s trend"),
    "builtin.photo_info": ("Photo", "Memory date, place & controls"),
    "builtin.now_playing": ("Now Playing", "Active media track"),
    "builtin.network": ("Network", "Live download & upload speed"),
}


def build_layout_preset(preset_name: str, grid: dict[str, Any]) -> dict[str, Any]:
    """Build a schema-valid monitor layout preset adapted to any (cols x rows) grid."""
    cols = max(4, int(grid["cols"]))
    rows = max(3, int(grid["rows"]))
    min_pw_w, min_pw_h = gs.compute_photo_wall_min_span(cols, rows)

    name = str(preset_name or "left_quiet").lower()
    if name == "full_bleed":
        return {
            "enabled": True,
            "grid_override": None,
            "reserved_zones": [],
            "photo_wall": {"enabled": True, "col": 0, "row": 0, "w": cols, "h": rows, "max_cards_override": None},
            "widgets": [],
        }

    if name == "bottom_bar" and rows >= 4:
        pw_h = max(min_pw_h, rows - 1)
        bar_row = rows - 1
        widgets: list[dict[str, Any]] = []
        slots = [
            ("clock_1", "builtin.clock", "medium"),
            ("weather_1", "builtin.weather", "medium"),
            ("sys_1", "builtin.system_telemetry", "medium"),
            ("photo_1", "builtin.photo_info", "medium"),
        ]
        c_ptr = 0
        for iid, wid, sz in slots:
            sw, _ = gs.STANDARD_WIDGET_SIZES[sz]
            if c_ptr + sw <= cols:
                widgets.append({"instance_id": iid, "widget_id": wid, "size": sz, "col": c_ptr, "row": bar_row})
                c_ptr += sw
        return {
            "enabled": True,
            "grid_override": None,
            "reserved_zones": [],
            "photo_wall": {"enabled": True, "col": 0, "row": 0, "w": cols, "h": pw_h, "max_cards_override": None},
            "widgets": widgets,
        }

    # Left Quiet or Right Dock (2-column calm sidebar alongside generous Photo Wall)
    side_w = 2 if cols - 2 >= min_pw_w else max(0, cols - min_pw_w)
    pw_w = cols - side_w
    if name == "right_dock" and side_w >= 2:
        pw_col = 0
        w_col = cols - side_w
    else:
        pw_col = side_w
        w_col = 0

    widgets = []
    if side_w >= 2:
        if rows >= 5:
            widgets = [
                {"instance_id": "clock_1", "widget_id": "builtin.clock", "size": "medium", "col": w_col, "row": 0},
                {"instance_id": "weather_1", "widget_id": "builtin.weather", "size": "medium", "col": w_col, "row": 1},
                {"instance_id": "sys_1", "widget_id": "builtin.system_telemetry", "size": "large", "col": w_col, "row": 2},
                {"instance_id": "photo_1", "widget_id": "builtin.photo_info", "size": "medium", "col": w_col, "row": 4},
            ]
        elif rows == 4:
            widgets = [
                {"instance_id": "clock_1", "widget_id": "builtin.clock", "size": "medium", "col": w_col, "row": 0},
                {"instance_id": "weather_1", "widget_id": "builtin.weather", "size": "medium", "col": w_col, "row": 1},
                {"instance_id": "sys_1", "widget_id": "builtin.system_telemetry", "size": "medium", "col": w_col, "row": 2},
                {"instance_id": "photo_1", "widget_id": "builtin.photo_info", "size": "medium", "col": w_col, "row": 3},
            ]
        else:
            widgets = [
                {"instance_id": "clock_1", "widget_id": "builtin.clock", "size": "medium", "col": w_col, "row": 0},
                {"instance_id": "weather_1", "widget_id": "builtin.weather", "size": "medium", "col": w_col, "row": 1},
                {"instance_id": "photo_1", "widget_id": "builtin.photo_info", "size": "medium", "col": w_col, "row": 2},
            ]
    elif side_w == 1:
        widgets = [
            {"instance_id": "clock_1", "widget_id": "builtin.clock", "size": "small", "col": w_col, "row": 0},
            {"instance_id": "weather_1", "widget_id": "builtin.weather", "size": "small", "col": w_col, "row": 1},
        ]

    return {
        "enabled": True,
        "grid_override": None,
        "reserved_zones": [],
        "photo_wall": {"enabled": True, "col": pw_col, "row": 0, "w": pw_w, "h": rows, "max_cards_override": None},
        "widgets": widgets,
    }


def _apply_dark_titlebar(win: tk.Misc) -> None:
    try:
        win.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id()) or win.winfo_id()
        dwm = ctypes.WinDLL("dwmapi")
        dark = ctypes.c_int(1)
        dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), 4)
        corner = ctypes.c_int(2)
        dwm.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(corner), 4)
    except Exception:
        pass


def _configure_dark_ttk_styles(win: tk.Misc) -> None:
    """Ensure crisp native dark button/combobox styling even when opened standalone."""
    style = ttk.Style(win)
    try:
        style.theme_use("clam")
    except Exception:
        pass
    style.configure("Accent.TButton", background="#2E6BE6", foreground="#FFFFFF", bordercolor="#2E6BE6", font=("Segoe UI Semibold", 9), padding=(12, 6))
    style.map("Accent.TButton", background=[("active", "#3D7BF2"), ("disabled", "#253042")], foreground=[("disabled", "#7A8699")])
    style.configure("Dark.TButton", background="#2B3240", foreground=FG, bordercolor="#3A4354", font=("Segoe UI", 9), padding=(10, 5))
    style.map("Dark.TButton", background=[("active", "#384152"), ("disabled", "#1F242D")], foreground=[("disabled", "#687385")])
    style.configure("TCombobox", fieldbackground="#2A303C", background="#2A303C", foreground=FG, arrowcolor=FG, bordercolor="#3B4558")
    style.map(
        "TCombobox",
        fieldbackground=[("readonly", "#2A303C"), ("active", "#323A4A")],
        background=[("readonly", "#2A303C"), ("active", "#323A4A")],
        foreground=[("readonly", FG), ("active", FG)],
        selectbackground=[("readonly", "#2A303C")],
        selectforeground=[("readonly", FG)],
    )
    win.option_add("*TCombobox*Listbox.background", "#252B36")
    win.option_add("*TCombobox*Listbox.foreground", FG)
    win.option_add("*TCombobox*Listbox.selectBackground", "#2E6BE6")
    win.option_add("*TCombobox*Listbox.selectForeground", "#FFFFFF")


def _next_instance_id(mon_cfg: dict[str, Any], widget_id: str) -> str:
    existing = {str(w.get("instance_id") or "") for w in (mon_cfg.get("widgets") or []) if isinstance(w, dict)}
    base = widget_id.split(".")[-1].replace("-", "_")[:16] or "widget"
    n = 1
    while f"{base}_{n}" in existing:
        n += 1
    return f"{base}_{n}"


def _widget_display_name(widget_id: str, registry: dict[str, dict[str, Any]]) -> str:
    if widget_id in FRIENDLY_NAMES:
        return FRIENDLY_NAMES[widget_id][0]
    reg = registry.get(widget_id)
    if reg and isinstance(reg.get("manifest"), dict) and reg["manifest"].get("name"):
        return str(reg["manifest"]["name"])
    return widget_id.split(".")[-1].replace("_", " ").title()


def open_grid_editor(
    parent: tk.Misc | None,
    *,
    config_dir: Path,
    cache_dir: Path,
    on_saved=None,
) -> tk.Toplevel | tk.Tk:
    """Open the interactive v2 Desktop Grid & Widget Arranger window."""
    if not (config_dir / "layout.json").is_file():
        wp.init_workspace(config_dir, os_name="windows")

    monitors = pf.query_all_monitors()
    prim = next((m for m in monitors if m["primary"]), monitors[0])
    dpi_scale = max(1.0, float(prim.get("scale") or 1.0))

    win: tk.Toplevel | tk.Tk = tk.Toplevel(parent) if parent is not None else tk.Tk()
    win.title("LuminaDesk — Arrange Grid & Widgets")
    win_w = min(int(round(980 * dpi_scale)), int(prim["physical_w"] * 0.90))
    win_h = min(int(round(650 * dpi_scale)), int(prim["physical_h"] * 0.86))
    win.geometry(f"{win_w}x{win_h}")
    win.minsize(int(round(780 * dpi_scale)), int(round(520 * dpi_scale)))
    win.configure(bg=BG)
    _configure_dark_ttk_styles(win)
    _apply_dark_titlebar(win)

    layout_path = config_dir / "layout.json"
    layout_doc = wp.read_json(layout_path)
    if not isinstance(layout_doc, dict) or layout_doc.get("schema_version") != 2:
        layout_doc = copy.deepcopy(wp.default_v2_layout())

    registry = wr.discover_widgets(config_dir, current_os="windows")
    undo_stack: list[dict[str, Any]] = []

    mon_by_conn = {m["connector"]: m for m in monitors}
    mon_choices = list(mon_by_conn.keys())
    cur_conn_var = tk.StringVar(value=prim["connector"])
    selected_iid: str | None = None
    drag_state: dict[str, Any] = {}
    status_var = tk.StringVar(value="Drag any card to reposition — neighbors glide aside automatically.")

    def _resolve_mon_key(conn: str) -> str:
        mons_map = layout_doc.setdefault("monitors", {})
        if conn in mons_map:
            return conn
        m_obj = mon_by_conn.get(conn)
        if m_obj and m_obj.get("primary") and "primary" in mons_map:
            return "primary"
        if m_obj and not m_obj.get("primary") and "secondary" in mons_map:
            return "secondary"
        grid = gs.compute_grid_metrics(mon_by_conn[conn], os_name="windows")
        mons_map[conn] = build_layout_preset("left_quiet" if (m_obj and m_obj.get("primary")) else "full_bleed", grid)
        return conn

    def _get_cur_mon_and_grid() -> tuple[dict[str, Any], dict[str, Any], str]:
        conn = cur_conn_var.get()
        mon = mon_by_conn[conn]
        mkey = _resolve_mon_key(conn)
        mcfg = layout_doc["monitors"][mkey]
        grid = gs.compute_grid_metrics(mon, os_name="windows", grid_override=mcfg.get("grid_override"))
        return mcfg, grid, mkey

    def _commit_layout(note: str, push_undo: bool = True, prev_snapshot: dict[str, Any] | None = None) -> None:
        if push_undo and prev_snapshot is not None:
            undo_stack.append(prev_snapshot)
            if len(undo_stack) > 25:
                undo_stack.pop(0)
        wp.atomic_write_json(layout_path, layout_doc)
        pf.send_control(cache_dir, "reload")
        col.atomic_write(cache_dir / "reload.req", f"{os.getpid()}\n")
        undo_btn.configure(state="normal" if undo_stack else "disabled")
        status_lbl.configure(fg=SUCCESS)
        status_var.set(f"{note} · Undo available" if undo_stack else note)
        if on_saved:
            on_saved()
        _redraw()
        _refresh_inspector()

    def _undo() -> None:
        nonlocal layout_doc, selected_iid
        if not undo_stack:
            return
        layout_doc = undo_stack.pop()
        selected_iid = None
        _commit_layout("Restored previous layout", push_undo=False)

    # ---- Top Toolbar ----
    top = tk.Frame(win, bg=SURFACE, padx=16, pady=10)
    top.pack(side="top", fill="x")

    tk.Label(top, text="Monitor", bg=SURFACE, fg=MUTED, font=("Segoe UI", 9)).pack(side="left", padx=(0, 6))
    mon_cb = ttk.Combobox(top, textvariable=cur_conn_var, values=mon_choices, state="readonly", width=13)
    mon_cb.pack(side="left", padx=(0, 14))

    tk.Label(top, text="Quiet Presets", bg=SURFACE, fg=MUTED, font=("Segoe UI", 9)).pack(side="left", padx=(0, 6))

    def _apply_preset(preset_id: str, label: str) -> None:
        nonlocal selected_iid
        prev = copy.deepcopy(layout_doc)
        _, grid, mkey = _get_cur_mon_and_grid()
        layout_doc["monitors"][mkey] = build_layout_preset(preset_id, grid)
        selected_iid = None
        _commit_layout(f"Applied '{label}' preset", push_undo=True, prev_snapshot=prev)

    for pid, plbl in (
        ("left_quiet", "Left Quiet"),
        ("right_dock", "Right Dock"),
        ("bottom_bar", "Bottom Bar"),
        ("full_bleed", "Full-Bleed Wall"),
    ):
        ttk.Button(top, text=plbl, style="Dark.TButton", command=lambda p=pid, l=plbl: _apply_preset(p, l)).pack(side="left", padx=3)

    undo_btn = ttk.Button(top, text="Undo", style="Dark.TButton", command=_undo, state="disabled")
    undo_btn.pack(side="right")

    tk.Frame(win, height=1, bg=BORDER).pack(side="top", fill="x")

    # ---- Main Body: Left Grid Canvas + Right Progressive Inspector ----
    body = tk.Frame(win, bg=BG)
    body.pack(side="top", fill="both", expand=True, padx=16, pady=14)

    left_wrap = tk.Frame(body, bg=BG)
    left_wrap.pack(side="left", fill="both", expand=True, padx=(0, 14))

    canvas = tk.Canvas(left_wrap, bg="#101319", highlightthickness=1, highlightbackground=BORDER, bd=0)
    canvas.pack(fill="both", expand=True)

    right_panel = tk.Frame(body, bg=SURFACE, width=int(round(275 * dpi_scale)), padx=14, pady=12)
    right_panel.pack(side="right", fill="y")
    right_panel.pack_propagate(False)

    # ---- Footer Status Bar ----
    tk.Frame(win, height=1, bg=BORDER).pack(side="bottom", fill="x")
    foot = tk.Frame(win, bg=SURFACE, padx=16, pady=8)
    foot.pack(side="bottom", fill="x")
    status_lbl = tk.Label(foot, textvariable=status_var, bg=SURFACE, fg=MUTED, font=("Segoe UI", 9), anchor="w")
    status_lbl.pack(side="left", fill="x", expand=True)
    ttk.Button(foot, text="Done", style="Accent.TButton", command=win.destroy).pack(side="right")

    # ---- Canvas Coordinate Helpers ----
    geom_cache: dict[str, float] = {"ox": 20.0, "oy": 20.0, "cw": 50.0, "ch": 50.0, "gap": 6.0, "cols": 10, "rows": 5}

    def _compute_canvas_geom(grid: dict[str, Any]) -> dict[str, float]:
        cw_tot = max(200.0, float(canvas.winfo_width() or 620))
        ch_tot = max(160.0, float(canvas.winfo_height() or 420))
        cols = int(grid["cols"])
        rows = int(grid["rows"])
        pad = 22.0
        gap = 7.0
        avail_w = max(80.0, cw_tot - pad * 2 - gap * (cols - 1))
        avail_h = max(80.0, ch_tot - pad * 2 - gap * (rows - 1))
        aspect = float(grid["cell_w_pt"]) / max(1.0, float(grid["cell_h_pt"]))
        cell_w = min(avail_w / cols, (avail_h / rows) * aspect)
        cell_h = cell_w / max(0.3, aspect)
        used_w = cols * cell_w + (cols - 1) * gap
        used_h = rows * cell_h + (rows - 1) * gap
        ox = (cw_tot - used_w) * 0.5
        oy = (ch_tot - used_h) * 0.5
        geom_cache.update({"ox": ox, "oy": oy, "cw": cell_w, "ch": cell_h, "gap": gap, "cols": cols, "rows": rows})
        return geom_cache

    def _cell_box(col_i: int, row_i: int, w_i: int, h_i: int) -> tuple[float, float, float, float]:
        g = geom_cache
        x0 = g["ox"] + col_i * (g["cw"] + g["gap"])
        y0 = g["oy"] + row_i * (g["ch"] + g["gap"])
        x1 = x0 + w_i * g["cw"] + (w_i - 1) * g["gap"]
        y1 = y0 + h_i * g["ch"] + (h_i - 1) * g["gap"]
        return (x0, y0, x1, y1)

    def _px_to_cell(x: float, y: float) -> tuple[int, int]:
        g = geom_cache
        step_x = g["cw"] + g["gap"]
        step_y = g["ch"] + g["gap"]
        c = int(round((x - g["ox"]) / max(1.0, step_x)))
        r = int(round((y - g["oy"]) / max(1.0, step_y)))
        return (max(0, min(int(g["cols"]) - 1, c)), max(0, min(int(g["rows"]) - 1, r)))

    def _draw_rounded(x0: float, y0: float, x1: float, y1: float, r: float, **kw) -> int:
        r = min(r, max(2.0, (x1 - x0) * 0.35), max(2.0, (y1 - y0) * 0.35))
        pts = [
            x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r,
            x1, y1 - r, x1, y1, x1 - r, y1, x0 + r, y1,
            x0, y1, x0, y1 - r, x0, y0 + r, x0, y0,
        ]
        return canvas.create_polygon(pts, smooth=True, **kw)

    def _redraw() -> None:
        canvas.delete("all")
        mcfg, grid, _ = _get_cur_mon_and_grid()
        g = _compute_canvas_geom(grid)
        cols, rows = int(g["cols"]), int(g["rows"])
        min_pw_w, min_pw_h = gs.compute_photo_wall_min_span(cols, rows)

        # 1. Subtle Grid Cells
        for r in range(rows):
            for c in range(cols):
                x0, y0, x1, y1 = _cell_box(c, r, 1, 1)
                _draw_rounded(x0, y0, x1, y1, 8.0, fill="#161A22", outline="#232A36", width=1)

        # 2. Reserved Zones
        for z in (mcfg.get("reserved_zones") or []):
            if not isinstance(z, dict):
                continue
            x0, y0, x1, y1 = _cell_box(int(z["col"]), int(z["row"]), int(z["w"]), int(z["h"]))
            _draw_rounded(x0, y0, x1, y1, 10.0, fill="#1B1F27", outline="#4B5563", width=1, dash=(4, 4))
            canvas.create_text((x0 + x1) * 0.5, (y0 + y1) * 0.5, text="Reserved", fill=MUTED, font=("Segoe UI", 9))

        # 3. Photo Wall Region
        pw = mcfg.get("photo_wall")
        if isinstance(pw, dict) and pw.get("enabled", True):
            pwc, pwr, pww, pwh = int(pw["col"]), int(pw["row"]), int(pw["w"]), int(pw["h"])
            x0, y0, x1, y1 = _cell_box(pwc, pwr, pww, pwh)
            _draw_rounded(x0, y0, x1, y1, 12.0, fill=PW_BG, outline=PW_BORDER, width=2)
            max_c = gs.compute_effective_max_cards(pww, pwh, cols, rows, pw.get("max_cards_override"))
            canvas.create_text(
                (x0 + x1) * 0.5, (y0 + y1) * 0.5 - 8,
                text="Photo Wall", fill=FG, font=("Segoe UI Semibold", 12),
            )
            canvas.create_text(
                (x0 + x1) * 0.5, (y0 + y1) * 0.5 + 12,
                text=f"{pww}×{pwh} cells · up to {max_c} photos · min {min_pw_w}×{min_pw_h}",
                fill=MUTED, font=("Segoe UI", 9),
            )

        # 4. Widgets (with live push-aside displacement preview while dragging!)
        preview = drag_state.get("preview")
        moving_iid = drag_state.get("iid")
        displaced_map: dict[str, tuple[int, int]] = {}
        if isinstance(preview, dict) and preview.get("valid"):
            for d in preview.get("displaced") or []:
                displaced_map[d["instance_id"]] = (int(d["to"][0]), int(d["to"][1]))

        for w in (mcfg.get("widgets") or []):
            if not isinstance(w, dict):
                continue
            iid = str(w.get("instance_id") or "")
            if iid == moving_iid:
                continue
            span = gs.resolve_widget_span(w)
            if span is None:
                continue
            sw, sh = span
            wc, wr_i = displaced_map.get(iid, (int(w["col"]), int(w["row"])))
            is_displaced = iid in displaced_map
            is_sel = (iid == selected_iid)
            x0, y0, x1, y1 = _cell_box(wc, wr_i, sw, sh)
            fill_c = CARD_SEL if is_sel else CARD_BG
            out_c = ACCENT if (is_sel or is_displaced) else "#3C4658"
            dash_arg = (4, 3) if is_displaced else ()
            _draw_rounded(x0, y0, x1, y1, 10.0, fill=fill_c, outline=out_c, width=2 if (is_sel or is_displaced) else 1, dash=dash_arg)
            label = _widget_display_name(str(w.get("widget_id") or ""), registry)
            canvas.create_text((x0 + x1) * 0.5, (y0 + y1) * 0.5 - 7, text=label, fill=FG, font=("Segoe UI Semibold", 10))
            sub_txt = f"{sw}×{sh} · yielding" if is_displaced else f"{sw}×{sh}"
            canvas.create_text((x0 + x1) * 0.5, (y0 + y1) * 0.5 + 10, text=sub_txt, fill=ACCENT if is_displaced else MUTED, font=("Segoe UI", 8))

        # 5. Snap Landing Ghost + Actively Dragged Card (1:1 grab tracking)
        if moving_iid:
            if isinstance(preview, dict) and preview.get("target"):
                t = preview["target"]
                gx0, gy0, gx1, gy1 = _cell_box(t["col"], t["row"], t["w"], t["h"])
                g_col = GHOST_OK if preview.get("valid") else GHOST_WARN
                _draw_rounded(gx0, gy0, gx1, gy1, 10.0, fill="", outline=g_col, width=2, dash=(5, 3))
            dx0, dy0 = drag_state["draw_x"], drag_state["draw_y"]
            dx1, dy1 = dx0 + drag_state["box_w"], dy0 + drag_state["box_h"]
            _draw_rounded(dx0, dy0, dx1, dy1, 10.0, fill="#334155", outline=ACCENT, width=2)
            canvas.create_text((dx0 + dx1) * 0.5, (dy0 + dy1) * 0.5, text=drag_state["label"], fill=FG, font=("Segoe UI Semibold", 10))

    # ---- Canvas Pointer Handlers (Apple 1:1 Grab Offset + Live Push-Aside Preview) ----
    def _on_press(e) -> None:
        nonlocal selected_iid
        mcfg, grid, _ = _get_cur_mon_and_grid()
        hit_w = None
        for w in reversed(mcfg.get("widgets") or []):
            span = gs.resolve_widget_span(w)
            if span is None:
                continue
            x0, y0, x1, y1 = _cell_box(int(w["col"]), int(w["row"]), span[0], span[1])
            if x0 <= e.x <= x1 and y0 <= e.y <= y1:
                hit_w = (w, span, x0, y0, x1 - x0, y1 - y0)
                break
        if hit_w is None:
            selected_iid = None
            drag_state.clear()
            _redraw()
            _refresh_inspector()
            return
        w, span, x0, y0, bw, bh = hit_w
        iid = str(w.get("instance_id") or "")
        selected_iid = iid
        drag_state.clear()
        drag_state.update({
            "iid": iid,
            "label": _widget_display_name(str(w.get("widget_id") or ""), registry),
            "grab_dx": e.x - x0,
            "grab_dy": e.y - y0,
            "box_w": bw,
            "box_h": bh,
            "draw_x": x0,
            "draw_y": y0,
            "start_col": int(w["col"]),
            "start_row": int(w["row"]),
            "preview": gs.preview_widget_drop(mcfg, grid, iid, int(w["col"]), int(w["row"])),
        })
        _redraw()
        _refresh_inspector()

    def _on_drag(e) -> None:
        if not drag_state.get("iid"):
            return
        mcfg, grid, _ = _get_cur_mon_and_grid()
        nx = e.x - drag_state["grab_dx"]
        ny = e.y - drag_state["grab_dy"]
        drag_state["draw_x"] = nx
        drag_state["draw_y"] = ny
        tc, tr = _px_to_cell(nx, ny)
        prev_res = gs.preview_widget_drop(mcfg, grid, drag_state["iid"], tc, tr)
        drag_state["preview"] = prev_res
        if not prev_res["valid"]:
            status_lbl.configure(fg=WARN)
            if prev_res["reason"] == "blocked_by_photo_wall_or_reserved":
                status_var.set("Photo Wall stays protected — drop in an open widget column or resize Photo Wall first.")
            else:
                status_var.set("Not enough room for neighboring cards to shift — try another open spot.")
        elif prev_res["displaced"]:
            status_lbl.configure(fg=ACCENT)
            status_var.set(f"Release to snap here · {len(prev_res['displaced'])} neighbor card(s) will glide aside.")
        else:
            status_lbl.configure(fg=MUTED)
            status_var.set(f"Release to snap to ({prev_res['target']['col']}, {prev_res['target']['row']}).")
        _redraw()

    def _on_release(_e) -> None:
        if not drag_state.get("iid"):
            return
        iid = drag_state["iid"]
        lbl = drag_state["label"]
        prev_res = drag_state.get("preview")
        sc, sr = drag_state["start_col"], drag_state["start_row"]
        drag_state.clear()
        if isinstance(prev_res, dict) and prev_res.get("valid"):
            t = prev_res["target"]
            if t["col"] != sc or t["row"] != sr or prev_res["displaced"]:
                prev_doc = copy.deepcopy(layout_doc)
                _, _, mkey = _get_cur_mon_and_grid()
                layout_doc["monitors"][mkey]["widgets"] = prev_res["widgets"]
                _commit_layout(f"Moved {lbl}", push_undo=True, prev_snapshot=prev_doc)
                return
        status_lbl.configure(fg=MUTED)
        status_var.set("Kept card in its current spot.")
        _redraw()

    canvas.bind("<ButtonPress-1>", _on_press)
    canvas.bind("<B1-Motion>", _on_drag)
    canvas.bind("<ButtonRelease-1>", _on_release)
    canvas.bind("<Configure>", lambda _e: _redraw())

    # ---- Right Inspector: Selected Card Controls + Progressive Add Widget ----
    sel_frame = tk.Frame(right_panel, bg=SURFACE)
    sel_frame.pack(side="top", fill="x", pady=(0, 12))

    tk.Frame(right_panel, height=1, bg=BORDER).pack(side="top", fill="x", pady=(0, 10))
    add_header = tk.Label(right_panel, text="ADD A QUIET WIDGET", bg=SURFACE, fg=ACCENT, font=("Segoe UI Semibold", 9), anchor="w")
    add_header.pack(side="top", fill="x", pady=(0, 6))

    add_mode_var = tk.StringVar(value="builtin")
    tab_row = tk.Frame(right_panel, bg=SURFACE)
    tab_row.pack(side="top", fill="x", pady=(0, 8))

    add_list_wrap = tk.Frame(right_panel, bg=SURFACE)
    add_list_wrap.pack(side="top", fill="both", expand=True)

    def _add_widget(widget_id: str) -> None:
        nonlocal selected_iid
        mcfg, grid, mkey = _get_cur_mon_and_grid()
        reg = registry.get(widget_id)
        if not reg or not reg["validation"]["ok"]:
            status_lbl.configure(fg=WARN)
            status_var.set(f"'{widget_id}' needs a quick check in widget.json before placing.")
            return
        man = reg["manifest"]
        sizes = [s for s in (man.get("supported_sizes") or ["medium"]) if s in gs.STANDARD_WIDGET_SIZES]
        chosen_sz = sizes[0] if sizes else "medium"
        sw, sh = gs.STANDARD_WIDGET_SIZES[chosen_sz]
        slot = gs.find_first_free_slot(mcfg, grid, sw, sh)
        if slot is None and len(sizes) > 1:
            # Try a smaller supported size automatically (Tesler's Law: system absorbs complexity)
            for alt_sz in sorted(sizes, key=lambda x: gs.STANDARD_WIDGET_SIZES[x][0] * gs.STANDARD_WIDGET_SIZES[x][1]):
                aw, ah = gs.STANDARD_WIDGET_SIZES[alt_sz]
                slot = gs.find_first_free_slot(mcfg, grid, aw, ah)
                if slot is not None:
                    chosen_sz = alt_sz
                    break
        if slot is None:
            status_lbl.configure(fg=WARN)
            status_var.set("No open space left on this grid — remove a card or try another preset.")
            return
        prev_doc = copy.deepcopy(layout_doc)
        new_iid = _next_instance_id(mcfg, widget_id)
        layout_doc["monitors"][mkey].setdefault("widgets", []).append({
            "instance_id": new_iid,
            "widget_id": widget_id,
            "size": chosen_sz,
            "col": slot[0],
            "row": slot[1],
        })
        selected_iid = new_iid
        _commit_layout(f"Added {_widget_display_name(widget_id, registry)}", push_undo=True, prev_snapshot=prev_doc)

    def _populate_add_list() -> None:
        for ch in add_list_wrap.winfo_children():
            ch.destroy()
        show_custom = (add_mode_var.get() == "custom")
        items = [
            (wid, info) for wid, info in registry.items()
            if (not info.get("is_builtin")) == show_custom
        ]
        if not items:
            msg = "No custom widgets yet.\nAsk your Coding Agent to read\nCUSTOMIZE.md in your workspace." if show_custom else "All built-in widgets loaded."
            tk.Label(add_list_wrap, text=msg, bg=SURFACE, fg=MUTED, font=("Segoe UI", 9), justify="left").pack(anchor="w", pady=8)
            return
        for wid, info in items:
            name = _widget_display_name(wid, registry)
            desc = FRIENDLY_NAMES.get(wid, (name, "Custom workspace widget"))[1]
            row_box = tk.Frame(add_list_wrap, bg=CARD_BG, padx=10, pady=7)
            row_box.pack(fill="x", pady=3)
            txt_col = tk.Frame(row_box, bg=CARD_BG)
            txt_col.pack(side="left", fill="x", expand=True)
            tk.Label(txt_col, text=name, bg=CARD_BG, fg=FG, font=("Segoe UI Semibold", 9), anchor="w").pack(fill="x")
            tk.Label(txt_col, text=desc, bg=CARD_BG, fg=MUTED, font=("Segoe UI", 8), anchor="w").pack(fill="x")
            ttk.Button(row_box, text="+ Add", style="Dark.TButton", command=lambda w=wid: _add_widget(w)).pack(side="right", padx=(6, 0))

    ttk.Button(tab_row, text="Built-in", style="Dark.TButton", command=lambda: (add_mode_var.set("builtin"), _populate_add_list())).pack(side="left", fill="x", expand=True, padx=(0, 4))
    ttk.Button(tab_row, text="Custom", style="Dark.TButton", command=lambda: (add_mode_var.set("custom"), _populate_add_list())).pack(side="left", fill="x", expand=True)

    def _refresh_inspector() -> None:
        for ch in sel_frame.winfo_children():
            ch.destroy()
        mcfg, grid, mkey = _get_cur_mon_and_grid()
        w_obj = next((w for w in (mcfg.get("widgets") or []) if str(w.get("instance_id") or "") == selected_iid), None)
        if w_obj is None:
            tk.Label(sel_frame, text="SELECTED CARD", bg=SURFACE, fg=ACCENT, font=("Segoe UI Semibold", 9), anchor="w").pack(fill="x")
            tk.Label(
                sel_frame,
                text="Click any card on the grid to resize or remove it, or drag it to a new slot.",
                bg=SURFACE, fg=MUTED, font=("Segoe UI", 9), wraplength=int(round(240 * dpi_scale)), justify="left", anchor="w",
            ).pack(fill="x", pady=(4, 0))
            return

        wid = str(w_obj.get("widget_id") or "")
        iid = str(w_obj.get("instance_id") or "")
        name = _widget_display_name(wid, registry)
        tk.Label(sel_frame, text=name, bg=SURFACE, fg=FG, font=("Segoe UI Semibold", 11), anchor="w").pack(fill="x")
        tk.Label(sel_frame, text=f"{wid} · ({w_obj['col']}, {w_obj['row']})", bg=SURFACE, fg=MUTED, font=("Segoe UI", 8), anchor="w").pack(fill="x", pady=(1, 8))

        reg = registry.get(wid) or {}
        man = reg.get("manifest") if isinstance(reg.get("manifest"), dict) else {}
        sup = [s for s in (man.get("supported_sizes") or ["small", "medium", "large"]) if s in gs.STANDARD_WIDGET_SIZES]
        sz_row = tk.Frame(sel_frame, bg=SURFACE)
        sz_row.pack(fill="x", pady=(0, 8))

        def _change_size(target_sz: str) -> None:
            res = gs.preview_widget_drop(mcfg, grid, iid, int(w_obj["col"]), int(w_obj["row"]), new_size=target_sz)
            if not res["valid"]:
                status_lbl.configure(fg=WARN)
                status_var.set(f"Not enough room to resize {name} to {target_sz} here.")
                return
            prev_doc = copy.deepcopy(layout_doc)
            layout_doc["monitors"][mkey]["widgets"] = res["widgets"]
            _commit_layout(f"Resized {name} to {target_sz}", push_undo=True, prev_snapshot=prev_doc)

        for s_opt in sup:
            sw, sh = gs.STANDARD_WIDGET_SIZES[s_opt]
            st = "Accent.TButton" if w_obj.get("size") == s_opt else "Dark.TButton"
            ttk.Button(sz_row, text=f"{sw}×{sh}", style=st, command=lambda so=s_opt: _change_size(so)).pack(side="left", padx=(0, 4))

        def _remove_selected() -> None:
            nonlocal selected_iid
            prev_doc = copy.deepcopy(layout_doc)
            layout_doc["monitors"][mkey]["widgets"] = [
                x for x in (mcfg.get("widgets") or []) if str(x.get("instance_id") or "") != iid
            ]
            selected_iid = None
            _commit_layout(f"Removed {name}", push_undo=True, prev_snapshot=prev_doc)

        ttk.Button(sel_frame, text="Remove from Grid", style="Dark.TButton", command=_remove_selected).pack(anchor="w")

    def _on_mon_change(_e=None) -> None:
        nonlocal selected_iid
        selected_iid = None
        drag_state.clear()
        _redraw()
        _refresh_inspector()

    mon_cb.bind("<<ComboboxSelected>>", _on_mon_change)

    _populate_add_list()
    _refresh_inspector()
    win.after(30, _redraw)
    return win


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser(description="LuminaDesk v2 Grid Arranger")
    p.add_argument("--config-dir", type=Path, default=None)
    p.add_argument("--cache", type=Path, default=None)
    args = p.parse_args()
    cfg_d = col.resolve_config_dir(ROOT, args.config_dir)
    cache_d = col.resolve_cache_dir(ROOT, args.cache)
    root_win = open_grid_editor(None, config_dir=cfg_d, cache_dir=cache_d)
    root_win.mainloop()
