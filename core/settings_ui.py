#!/usr/bin/env python3
"""LuminaDesk v4 Native Dark Settings UI (100% English, DPI-Proof Scrollable Layout + Pinned Footer).

Launched from the System Tray icon ('Settings...' or tray double-click).
Features:
- Win11 DWMWA_USE_IMMERSIVE_DARK_MODE + rounded corners, pinned footer never clipped at any DPI.
- Per-monitor layout modes (with real DisplayConfig HDR/SDR detection) + Dual-monitor sync toggle.
- 1-6 Card Collage Weight Sliders with live auto-normalized percentages (no manual 100% math!).
- Video-in-Collage Probability Slider (0-100%) + Liquid Glass / HDR / Taskbar / Auto-Start controls.
- Atomic settings.json save + instant live hot-reload into running LuminaDesk.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
from pathlib import Path
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import winreg

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core"))

import collector_win as col  # noqa: E402
import grid_editor_ui as ge_ui  # noqa: E402
import photoframe_win as pf  # noqa: E402
import widget_runtime as wr  # noqa: E402
import workspace_paths as wp  # noqa: E402

RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "LuminaDesk"


def is_autostart_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ) as k:
            val, _ = winreg.QueryValueEx(k, RUN_VALUE_NAME)
            return bool(val and "gpu_shell.py" in str(val))
    except OSError:
        return False


def set_autostart(enabled: bool, root: Path = ROOT) -> None:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE) as k:
        if enabled:
            pyw = root / ".venv" / "Scripts" / "pythonw.exe"
            entry = root / "core" / "gpu_shell.py"
            cmd = f'"{pyw}" "{entry}"'
            winreg.SetValueEx(k, RUN_VALUE_NAME, 0, winreg.REG_SZ, cmd)
        else:
            try:
                winreg.DeleteValue(k, RUN_VALUE_NAME)
            except FileNotFoundError:
                pass


def _apply_win11_dark_titlebar(tk_root: tk.Tk) -> None:
    try:
        tk_root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(tk_root.winfo_id()) or tk_root.winfo_id()
        dwm = ctypes.WinDLL("dwmapi")
        dark = ctypes.c_int(1)
        dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), 4)  # DWMWA_USE_IMMERSIVE_DARK_MODE
        corner = ctypes.c_int(2)  # DWMWCP_ROUND
        dwm.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(corner), 4)
    except Exception:
        pass


def normalize_percentages(weights: list[float]) -> list[float]:
    """Convert raw non-negative slider weights into exact percentages summing to 100.0."""
    total = sum(max(0.0, float(w)) for w in weights)
    if total <= 0.0:
        return [0.0 for _ in weights]
    return [max(0.0, float(w)) * 100.0 / total for w in weights]


MODE_LABELS = {
    "hud_and_gallery": "HUD + Photo Collage",
    "gallery_only": "Full-Bleed Collage Only (Zero HUD Whitespace)",
    "off": "Off (Keep Native Windows Wallpaper)",
}
LABEL_TO_MODE = {v: k for k, v in MODE_LABELS.items()}

GLASS_LABELS = {
    "regular": "Balanced Regular (Recommended)",
    "clear": "Clear Luminous (More Translucent)",
    "frosted": "Frosted High-Contrast (Max Legibility)",
}
LABEL_TO_GLASS = {v: k for k, v in GLASS_LABELS.items()}

HDR_LABELS = {
    "auto": "Auto (Calibrated to Windows SDR Brightness Slider)",
    "off": "Off (Force SDR Rendering on All Monitors)",
}
LABEL_TO_HDR = {v: k for k, v in HDR_LABELS.items()}

TASKBAR_LABELS = {
    "default": "Windows Default (Use Store TranslucentTB for Clear)",
    "acrylic": "LuminaDesk Acrylic Glass (Win11 26H2 Verified)",
    "blur": "LuminaDesk Blur (Experimental)",
    "clear": "LuminaDesk Clear (May Be Overridden on Win11 26H2)",
}
LABEL_TO_TASKBAR = {v: k for k, v in TASKBAR_LABELS.items()}

TEMP_FALLBACK_LABELS = {
    "clock": "Auto (PawnIO Live Temp, Fallback to CPU Clock GHz)",
    "clock_only": "CPU Clock GHz Only (Zero Kernel Driver)",
    "temp_only": "Temperature Only (Show -- °C If Unavailable)",
}
LABEL_TO_TEMP_FB = {v: k for k, v in TEMP_FALLBACK_LABELS.items()}

COUNT_PRESETS = {
    "Balanced (1-6)": [20, 30, 22, 14, 9, 5],
    "Single Focus": [65, 25, 10, 0, 0, 0],
    "Gallery Wall (3-6)": [0, 10, 30, 25, 20, 15],
}


def open_settings_window(
    root_dir: Path = ROOT,
    auto_close_ms: int = 0,
    config_dir: Path | None = None,
    cache_dir: Path | None = None,
) -> None:
    try:
        ctypes.WinDLL("user32").SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        pass

    cfg_dir = col.resolve_config_dir(root_dir, config_dir)
    settings_path = cfg_dir / "settings.json"
    cache = col.resolve_cache_dir(root_dir, cache_dir)
    try:
        settings = col.load_settings(root_dir, cfg_dir)
    except ValueError:
        settings = {}
    monitors = pf.query_all_monitors()
    mon_modes = pf.resolve_monitor_modes(settings, monitors)

    prim = next((m for m in monitors if m["primary"]), monitors[0])
    dpi_scale = max(1.0, float(prim.get("scale") or 1.0))

    win = tk.Tk()
    win.title("LuminaDesk Settings")
    init_w = min(int(round(700 * dpi_scale)), int(prim["physical_w"] * 0.90))
    init_h = min(int(round(820 * dpi_scale)), int(prim["physical_h"] * 0.88))
    min_w = int(round(560 * dpi_scale))
    min_h = int(round(520 * dpi_scale))
    win.geometry(f"{init_w}x{init_h}")
    win.minsize(min_w, min_h)

    BG = "#16191F"
    CARD = "#20252E"
    FOOTER = "#1B2028"
    BORDER = "#2F3746"
    FG = "#F2F5F8"
    MUTED = "#9AA4B2"
    ACCENT = "#74B9FF"
    SUCCESS = "#6EE7B7"
    WARN = "#FBBF24"
    win.configure(bg=BG)
    _apply_win11_dark_titlebar(win)

    style = ttk.Style(win)
    style.theme_use("clam")
    style.configure("TFrame", background=BG)
    style.configure("Card.TFrame", background=CARD)
    style.configure("Footer.TFrame", background=FOOTER)
    style.configure("TLabel", background=BG, foreground=FG, font=("Segoe UI", 10))
    style.configure("Title.TLabel", background=BG, foreground=FG, font=("Segoe UI Semibold", 15))
    style.configure("Section.TLabel", background=CARD, foreground=ACCENT, font=("Segoe UI Semibold", 10))
    style.configure("Card.TLabel", background=CARD, foreground=FG, font=("Segoe UI", 10))
    style.configure("Muted.TLabel", background=CARD, foreground=MUTED, font=("Segoe UI", 9))
    style.configure("Pct.TLabel", background=CARD, foreground=ACCENT, font=("Segoe UI Semibold", 10))
    style.configure("Card.TCheckbutton", background=CARD, foreground=FG, font=("Segoe UI", 10))
    style.map("Card.TCheckbutton", background=[("active", CARD)])
    style.configure("Accent.TButton", background="#2E6BE6", foreground="#FFFFFF", font=("Segoe UI Semibold", 10), padding=(16, 8))
    style.map("Accent.TButton", background=[("active", "#3D7BF2")])
    style.configure("Dark.TButton", background="#2B3240", foreground=FG, font=("Segoe UI", 9), padding=(10, 6))
    style.map("Dark.TButton", background=[("active", "#374052")])
    style.configure("TCombobox", fieldbackground="#2A303C", background="#2A303C", foreground=FG, arrowcolor=FG, bordercolor="#3B4558")
    style.map(
        "TCombobox",
        fieldbackground=[("readonly", "#2A303C"), ("active", "#323A4A"), ("disabled", "#1E232C")],
        background=[("readonly", "#2A303C"), ("active", "#323A4A")],
        foreground=[("readonly", FG), ("active", FG)],
        selectbackground=[("readonly", "#2A303C")],
        selectforeground=[("readonly", FG)],
    )
    style.configure("TEntry", fieldbackground="#2A303C", foreground=FG, insertcolor=FG, bordercolor="#3B4558")
    style.configure(
        "Dark.Horizontal.TScale",
        background=CARD,
        troughcolor="#2E3645",
        bordercolor="#3B4558",
        lightcolor=ACCENT,
        darkcolor="#2E6BE6",
    )
    win.option_add("*TCombobox*Listbox.background", "#252B36")
    win.option_add("*TCombobox*Listbox.foreground", FG)
    win.option_add("*TCombobox*Listbox.selectBackground", "#2E6BE6")
    win.option_add("*TCombobox*Listbox.selectForeground", "#FFFFFF")
    win.after(10, lambda: _apply_win11_dark_titlebar(win))

    # ---- 1. PINNED HEADER ----
    header = ttk.Frame(win, padding=(18, 14, 18, 8))
    header.pack(side="top", fill="x")
    ttk.Label(header, text="LuminaDesk Settings", style="Title.TLabel").pack(side="left")
    ttk.Label(header, text="Apple Liquid Glass · Multi-Monitor HDR", background=BG, foreground=MUTED, font=("Segoe UI", 9)).pack(side="right", pady=4)

    # ---- 2. PINNED FOOTER ACTION BAR (packed BEFORE body so NEVER clipped at any DPI) ----
    tk.Frame(win, height=1, bg=BORDER).pack(side="bottom", fill="x")
    footer = ttk.Frame(win, style="Footer.TFrame", padding=(18, 10, 18, 12))
    footer.pack(side="bottom", fill="x")

    status_var = tk.StringVar(value="Click 'Apply & Save' or 'OK' to hot-reload changes immediately.")
    status_lbl = tk.Label(footer, textvariable=status_var, bg=FOOTER, fg=MUTED, font=("Segoe UI", 9), anchor="w")
    status_lbl.pack(fill="x", pady=(0, 8))

    btn_bar = ttk.Frame(footer, style="Footer.TFrame")
    btn_bar.pack(fill="x")

    # ---- 3. SCROLLABLE BODY ----
    body_wrap = ttk.Frame(win)
    body_wrap.pack(side="top", fill="both", expand=True)

    canvas = tk.Canvas(body_wrap, bg=BG, highlightthickness=0, bd=0)
    vscroll = ttk.Scrollbar(body_wrap, orient="vertical", command=canvas.yview)
    canvas.configure(yscrollcommand=vscroll.set)
    vscroll.pack(side="right", fill="y")
    canvas.pack(side="left", fill="both", expand=True)

    outer = ttk.Frame(canvas, padding=(18, 2, 14, 14))
    win_id = canvas.create_window((0, 0), window=outer, anchor="nw")

    def _on_frame_configure(_e=None):
        canvas.configure(scrollregion=canvas.bbox("all"))

    def _on_canvas_configure(e):
        canvas.itemconfigure(win_id, width=e.width)

    def _on_mousewheel(e):
        canvas.yview_scroll(int(-1 * (e.delta / 120)), "units")

    outer.bind("<Configure>", _on_frame_configure)
    canvas.bind("<Configure>", _on_canvas_configure)
    win.bind_all("<MouseWheel>", _on_mousewheel)

    def make_card(title: str) -> ttk.Frame:
        box = ttk.Frame(outer, style="Card.TFrame", padding=(14, 10))
        box.pack(fill="x", pady=6)
        ttk.Label(box, text=title, style="Section.TLabel").pack(anchor="w", pady=(0, 6))
        return box

    # --- Card 1: Displays ---
    c_mon = make_card("Multi-Monitor Layout")
    mon_vars: dict[str, tk.StringVar] = {}
    for m in monitors:
        name = m["connector"]
        role = "Primary" if m["primary"] else "Secondary"
        hdr_tag = " · HDR" if m.get("hdr_active") else " · SDR"
        row = ttk.Frame(c_mon, style="Card.TFrame")
        row.pack(fill="x", pady=3)
        ttk.Label(row, text=f"{name} ({role} · {m['physical_w']}×{m['physical_h']}{hdr_tag})", style="Card.TLabel", width=38).pack(side="left", padx=(0, 8))
        v = tk.StringVar(value=MODE_LABELS.get(mon_modes.get(name, "off"), MODE_LABELS["off"]))
        mon_vars[name] = v
        cb = ttk.Combobox(row, textvariable=v, values=list(MODE_LABELS.values()), state="readonly")
        cb.pack(side="right", fill="x", expand=True)

    mon_btn_row = ttk.Frame(c_mon, style="Card.TFrame")
    mon_btn_row.pack(fill="x", pady=(6, 0))
    sync_var = tk.BooleanVar(value=bool((settings.get("monitors") or {}).get("sync_gallery", False)))
    ttk.Checkbutton(mon_btn_row, text="Sync the same photo group across monitors", variable=sync_var, style="Card.TCheckbutton").pack(side="left")

    def swap_monitors():
        if len(monitors) >= 2:
            n0, n1 = monitors[0]["connector"], monitors[1]["connector"]
            v0, v1 = mon_vars[n0].get(), mon_vars[n1].get()
            mon_vars[n0].set(v1)
            mon_vars[n1].set(v0)

    if len(monitors) >= 2:
        ttk.Button(mon_btn_row, text="Swap Monitor Modes", style="Dark.TButton", command=swap_monitors).pack(side="right")

    # --- Card 2: Photo Wall, Live Video & Visual Style ---
    c_gal = make_card("Photo Library, Live Videos & Liquid Glass")
    pf_cfg = settings.get("photo_frame") or {}

    r_dir = ttk.Frame(c_gal, style="Card.TFrame")
    r_dir.pack(fill="x", pady=3)
    ttk.Label(r_dir, text="Photo Folder", style="Card.TLabel", width=17).pack(side="left", padx=(0, 6))
    src_var = tk.StringVar(value=str(pf_cfg.get("source_dir") or ""))
    ttk.Entry(r_dir, textvariable=src_var).pack(side="left", fill="x", expand=True, padx=(0, 6))

    health_var = tk.StringVar(value="Checking photo folder...")
    health_lbl = tk.Label(
        c_gal,
        textvariable=health_var,
        bg=CARD,
        fg=MUTED,
        font=("Segoe UI", 9),
        anchor="w",
        justify="left",
        wraplength=int(round(620 * dpi_scale)),
    )
    health_lbl.pack(fill="x", pady=(1, 4))

    health_seq = [0]

    def _apply_health_view(seq_id: int, health: dict) -> None:
        if seq_id != health_seq[0]:
            return
        sev = str(health.get("severity") or "ok")
        summary = str(health.get("summary") or "")
        color = WARN if sev == "warning" else (ACCENT if sev == "info" else SUCCESS)
        try:
            health_lbl.configure(fg=color)
            health_var.set(summary)
        except tk.TclError:
            pass

    def refresh_folder_health(use_cache: bool = False) -> None:
        health_seq[0] += 1
        seq_id = health_seq[0]
        raw_p = src_var.get().strip() or "assets/demo/photos"
        resolved = Path(raw_p)
        if not resolved.is_absolute():
            resolved = (root_dir / resolved).resolve()

        if use_cache:
            cached_h = col.read_json(cache / "library_health.json")
            if isinstance(cached_h, dict) and str(cached_h.get("source_dir") or "").lower() == str(resolved).lower():
                _apply_health_view(seq_id, cached_h)
                return

        health_lbl.configure(fg=MUTED)
        health_var.set("Checking photo folder...")

        def _worker():
            h = pf.inspect_library_folder(resolved)
            try:
                win.after(0, lambda: _apply_health_view(seq_id, h))
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True, name="luminadesk-health-probe").start()

    def browse_dir():
        cur = src_var.get().strip()
        init_dir = cur if (cur and Path(cur).is_dir() and cur.replace("\\", "/") != "assets/demo/photos") else ""
        if not init_dir:
            for cand in (
                Path.home() / "Pictures" / "iCloud Photos" / "Photos",
                Path("D:/Pictures/iCloud Photos/Photos"),
                Path("D:/Photos/iCloud Photos/Photos"),
                Path.home() / "Pictures",
            ):
                if cand.is_dir():
                    init_dir = str(cand)
                    break
        d = filedialog.askdirectory(initialdir=init_dir or str(Path.home()), title="Select Photo Folder")
        if d:
            src_var.set(d)
            refresh_folder_health(use_cache=False)

    ttk.Button(r_dir, text="Browse...", style="Dark.TButton", command=browse_dir).pack(side="right")
    refresh_folder_health(use_cache=True)

    r_vid_chk = ttk.Frame(c_gal, style="Card.TFrame")
    r_vid_chk.pack(fill="x", pady=(6, 2))
    inc_vid_var = tk.BooleanVar(value=bool(pf_cfg.get("include_videos", True)))
    ttk.Checkbutton(
        r_vid_chk,
        text="Embed live video card inside collage (.MOV / .MP4 / Live Photos, max 1 across all monitors)",
        variable=inc_vid_var,
        style="Card.TCheckbutton",
    ).pack(side="left")

    r_vid_sl = ttk.Frame(c_gal, style="Card.TFrame")
    r_vid_sl.pack(fill="x", pady=3)
    ttk.Label(r_vid_sl, text="Video Chance", style="Card.TLabel", width=17).pack(side="left", padx=(0, 6))
    vid_prob_var = tk.DoubleVar(value=round(max(0.0, min(100.0, float(pf_cfg.get("video_probability", 0.22)) * 100.0))))
    vid_pct_var = tk.StringVar(value=f"{int(round(vid_prob_var.get()))}%")

    def _on_vid_slide(_v=None):
        vid_pct_var.set(f"{int(round(vid_prob_var.get()))}%")

    ttk.Scale(
        r_vid_sl, from_=0, to=100, orient="horizontal",
        variable=vid_prob_var, style="Dark.Horizontal.TScale", command=_on_vid_slide,
    ).pack(side="left", fill="x", expand=True, padx=(0, 10))
    ttk.Label(r_vid_sl, textvariable=vid_pct_var, style="Pct.TLabel", width=6, anchor="e").pack(side="right")

    r_boom_chk = ttk.Frame(c_gal, style="Card.TFrame")
    r_boom_chk.pack(fill="x", pady=(4, 2))
    boom_var = tk.BooleanVar(value=bool(pf_cfg.get("boomerang_enabled", True)))
    ttk.Checkbutton(
        r_boom_chk,
        text="Boomerang ping-pong loop for short videos & Live Photos (IG-style)",
        variable=boom_var,
        style="Card.TCheckbutton",
    ).pack(side="left")

    r_boom_sl = ttk.Frame(c_gal, style="Card.TFrame")
    r_boom_sl.pack(fill="x", pady=2)
    ttk.Label(r_boom_sl, text="Boomerang Max", style="Card.TLabel", width=17).pack(side="left", padx=(0, 6))
    boom_sec_var = tk.DoubleVar(value=max(1.0, min(15.0, float(pf_cfg.get("boomerang_max_seconds", 5.0)))))
    boom_lbl_var = tk.StringVar(value=f"<= {boom_sec_var.get():.0f}s")

    def _on_boom_slide(_v=None):
        boom_lbl_var.set(f"<= {int(round(boom_sec_var.get()))}s")

    ttk.Scale(
        r_boom_sl, from_=1, to=15, orient="horizontal",
        variable=boom_sec_var, style="Dark.Horizontal.TScale", command=_on_boom_slide,
    ).pack(side="left", fill="x", expand=True, padx=(0, 10))
    ttk.Label(r_boom_sl, textvariable=boom_lbl_var, style="Pct.TLabel", width=6, anchor="e").pack(side="right")

    r_glass = ttk.Frame(c_gal, style="Card.TFrame")
    r_glass.pack(fill="x", pady=3)
    ttk.Label(r_glass, text="Liquid Glass", style="Card.TLabel", width=17).pack(side="left", padx=(0, 6))
    glass_cur = str((settings.get("glass") or {}).get("style") or "regular")
    glass_var = tk.StringVar(value=GLASS_LABELS.get(glass_cur, GLASS_LABELS["regular"]))
    ttk.Combobox(r_glass, textvariable=glass_var, values=list(GLASS_LABELS.values()), state="readonly").pack(side="right", fill="x", expand=True)

    r_hdr = ttk.Frame(c_gal, style="Card.TFrame")
    r_hdr.pack(fill="x", pady=3)
    ttk.Label(r_hdr, text="HDR Output", style="Card.TLabel", width=17).pack(side="left", padx=(0, 6))
    hdr_cur = str(pf_cfg.get("hdr_output") or "auto").lower()
    hdr_var = tk.StringVar(value=HDR_LABELS.get(hdr_cur, HDR_LABELS["auto"]))
    ttk.Combobox(r_hdr, textvariable=hdr_var, values=list(HDR_LABELS.values()), state="readonly").pack(side="right", fill="x", expand=True)

    r_timing = ttk.Frame(c_gal, style="Card.TFrame")
    r_timing.pack(fill="x", pady=3)
    ttk.Label(r_timing, text="Rotate Interval (s)", style="Card.TLabel", width=17).pack(side="left", padx=(0, 6))
    interval_var = tk.StringVar(value=str(int(pf_cfg.get("interval_seconds", 600))))
    ttk.Entry(r_timing, textvariable=interval_var, width=8).pack(side="left", padx=(0, 18))
    ttk.Label(r_timing, text="Crossfade (ms)", style="Card.TLabel").pack(side="left", padx=(0, 8))
    fade_var = tk.StringVar(value=str(int(pf_cfg.get("crossfade_ms", 1400))))
    ttk.Entry(r_timing, textvariable=fade_var, width=8).pack(side="left")

    # --- Card 3: Collage Card Count Distribution (1-6 Cards, Auto-Normalized Sliders!) ---
    c_cnt = make_card("Collage Card Count Weights (1-6 Cards · Auto-Normalized to 100%)")
    ttk.Label(
        c_cnt,
        text="Adjust relative weights freely — percentages always auto-normalize to 100%. Set to 0 to disable a layout.",
        style="Muted.TLabel",
    ).pack(anchor="w", pady=(0, 6))

    init_weights = pf.normalize_count_weights(pf_cfg.get("count_weights"))
    weight_vars: list[tk.DoubleVar] = []
    pct_vars: list[tk.StringVar] = []

    def _refresh_weight_pcts(_val=None):
        raw = [v.get() for v in weight_vars]
        pcts = normalize_percentages(raw)
        for pv, p in zip(pct_vars, pcts):
            pv.set(f"{p:4.1f}%" if 0.0 < p < 10.0 else f"{round(p):3d}%")

    for idx in range(6):
        r_w = ttk.Frame(c_cnt, style="Card.TFrame")
        r_w.pack(fill="x", pady=2)
        label_txt = "1 Card" if idx == 0 else f"{idx + 1} Cards"
        ttk.Label(r_w, text=label_txt, style="Card.TLabel", width=10).pack(side="left")
        wv = tk.DoubleVar(value=float(init_weights[idx]))
        pv = tk.StringVar(value="0%")
        weight_vars.append(wv)
        pct_vars.append(pv)
        ttk.Scale(
            r_w, from_=0, to=100, orient="horizontal",
            variable=wv, style="Dark.Horizontal.TScale", command=_refresh_weight_pcts,
        ).pack(side="left", fill="x", expand=True, padx=(0, 10))
        ttk.Label(r_w, textvariable=pv, style="Pct.TLabel", width=7, anchor="e").pack(side="right")

    _refresh_weight_pcts()

    r_presets = ttk.Frame(c_cnt, style="Card.TFrame")
    r_presets.pack(fill="x", pady=(6, 0))
    ttk.Label(r_presets, text="Presets:", style="Muted.TLabel").pack(side="left", padx=(0, 8))

    def _apply_preset(vals: list[int]):
        for wv, v in zip(weight_vars, vals):
            wv.set(float(v))
        _refresh_weight_pcts()

    for pname, pvals in COUNT_PRESETS.items():
        ttk.Button(r_presets, text=pname, style="Dark.TButton", command=lambda pv=pvals: _apply_preset(pv)).pack(side="left", padx=(0, 6))

    # --- Card 4: Taskbar ---
    c_tb = make_card("Windows 11 Taskbar Appearance")
    r_tb = ttk.Frame(c_tb, style="Card.TFrame")
    r_tb.pack(fill="x", pady=2)
    ttk.Label(r_tb, text="Taskbar Style", style="Card.TLabel", width=17).pack(side="left", padx=(0, 6))
    tb_cur = str((settings.get("taskbar") or {}).get("style") or "default")
    tb_var = tk.StringVar(value=TASKBAR_LABELS.get(tb_cur, TASKBAR_LABELS["default"]))
    ttk.Combobox(r_tb, textvariable=tb_var, values=list(TASKBAR_LABELS.values()), state="readonly").pack(side="right", fill="x", expand=True)

    # --- Card 5: System Telemetry & Startup ---
    c_sys = make_card("Telemetry & Startup")
    autostart_var = tk.BooleanVar(value=is_autostart_enabled())
    ttk.Checkbutton(c_sys, text="Launch LuminaDesk automatically on Windows sign-in (HKCU Run)", variable=autostart_var, style="Card.TCheckbutton").pack(anchor="w", pady=2)

    r_cpu = ttk.Frame(c_sys, style="Card.TFrame")
    r_cpu.pack(fill="x", pady=4)
    ttk.Label(r_cpu, text="CPU Secondary", style="Card.TLabel", width=17).pack(side="left", padx=(0, 6))
    fb_cur = str((settings.get("temperature") or {}).get("fallback_metric") or "clock")
    temp_fb_var = tk.StringVar(value=TEMP_FALLBACK_LABELS.get(fb_cur, TEMP_FALLBACK_LABELS["clock"]))
    ttk.Combobox(r_cpu, textvariable=temp_fb_var, values=list(TEMP_FALLBACK_LABELS.values()), state="readonly").pack(side="right", fill="x", expand=True)

    r_toggles = ttk.Frame(c_sys, style="Card.TFrame")
    r_toggles.pack(fill="x", pady=2)
    wx_var = tk.BooleanVar(value=bool((settings.get("weather") or {}).get("enabled", True)))
    mu_var = tk.BooleanVar(value=bool((settings.get("music") or {}).get("enabled", True)))
    ttk.Checkbutton(r_toggles, text="Show Weather & Air Quality", variable=wx_var, style="Card.TCheckbutton").pack(side="left", padx=(0, 18))
    ttk.Checkbutton(r_toggles, text="Show Now Playing Music (SMTC)", variable=mu_var, style="Card.TCheckbutton").pack(side="left")

    # --- Card 6: v2.0 Workspace & Modular Widgets ---
    c_v2 = make_card("v2.0 Workspace & Modular Widgets")
    ttk.Label(c_v2, text=f"Workspace: {cfg_dir}", style="Muted.TLabel").pack(anchor="w", pady=(0, 4))
    v2_status_var = tk.StringVar(value="")
    v2_status_lbl = tk.Label(c_v2, textvariable=v2_status_var, bg=CARD, fg=MUTED, font=("Segoe UI", 9), justify="left", wraplength=540, anchor="w")
    v2_status_lbl.pack(fill="x", pady=(0, 6))

    def _refresh_v2_summary():
        has_layout = (cfg_dir / "layout.json").is_file()
        reg = wr.discover_widgets(cfg_dir, current_os="windows")
        custom_ids = [wid for wid, info in reg.items() if not info.get("is_builtin")]
        bad_ids = [wid for wid in custom_ids if not reg[wid]["validation"]["ok"]]
        if not has_layout:
            v2_status_lbl.configure(fg=MUTED)
            v2_status_var.set("No layout.json detected (running legacy HUD). Click 'Init v2 Workspace' to enable modular Desktop Grid.")
        elif bad_ids:
            v2_status_lbl.configure(fg=WARN)
            v2_status_var.set(f"v2 Grid Active · {len(custom_ids)} custom widget(s), {len(bad_ids)} invalid: {', '.join(bad_ids[:3])}")
        else:
            v2_status_lbl.configure(fg=SUCCESS)
            v2_status_var.set(f"v2 Grid Active · layout.json ready · {len(custom_ids)} custom widget(s) valid + 6 built-in widgets")

    def _open_workspace_folder():
        cfg_dir.mkdir(parents=True, exist_ok=True)
        os.startfile(str(cfg_dir))

    def _init_v2_ws():
        wp.init_workspace(cfg_dir, os_name="windows")
        _refresh_v2_summary()
        pf.send_control(cache, "reload")
        col.atomic_write(cache / "reload.req", f"{os.getpid()}\n")
        status_lbl.configure(fg=SUCCESS)
        status_var.set("Initialized v2 workspace and signaled hot-reload.")

    def _reload_v2_now():
        _refresh_v2_summary()
        pf.send_control(cache, "reload")
        col.atomic_write(cache / "reload.req", f"{os.getpid()}\n")
        status_lbl.configure(fg=SUCCESS)
        status_var.set("Signaled hot-reload for layout.json & widgets.")

    def _open_grid_arranger():
        ge_ui.open_grid_editor(win, config_dir=cfg_dir, cache_dir=cache, on_saved=_refresh_v2_summary)

    r_v2_btns = ttk.Frame(c_v2, style="Card.TFrame")
    r_v2_btns.pack(fill="x", pady=(2, 0))
    ttk.Button(r_v2_btns, text="Arrange Grid & Widgets…", style="Accent.TButton", command=_open_grid_arranger).pack(side="left", padx=(0, 8))
    ttk.Button(r_v2_btns, text="Open Workspace", style="Dark.TButton", command=_open_workspace_folder).pack(side="left", padx=(0, 6))
    ttk.Button(r_v2_btns, text="Init v2 Workspace", style="Dark.TButton", command=_init_v2_ws).pack(side="left", padx=(0, 6))
    ttk.Button(r_v2_btns, text="Reload", style="Dark.TButton", command=_reload_v2_now).pack(side="left")
    _refresh_v2_summary()

    # ---- Footer Actions ----
    def open_log():
        log_f = cache / "luminadesk.log"
        if log_f.is_file():
            os.startfile(str(log_f))
        else:
            os.startfile(str(cache))

    def apply_settings(close_after: bool = False):
        nonlocal settings
        try:
            iv = max(15, min(7200, int(interval_var.get().strip())))
            fm = max(300, min(4000, int(fade_var.get().strip())))
        except ValueError:
            messagebox.showerror("Invalid Input", "Rotate Interval and Crossfade must be integer numbers.")
            return

        raw_w = [round(v.get(), 1) for v in weight_vars]
        if sum(raw_w) <= 0.0:
            status_lbl.configure(fg=WARN)
            status_var.set("At least one card count slider (1-6 Cards) must be greater than 0.")
            return

        vp = round(max(0.0, min(100.0, vid_prob_var.get())) / 100.0, 2)

        new_s = json.loads(json.dumps(settings))
        mons_cfg = new_s.setdefault("monitors", {})
        for name, v in mon_vars.items():
            mons_cfg[name] = {"mode": LABEL_TO_MODE.get(v.get(), "off")}
        mons_cfg["sync_gallery"] = bool(sync_var.get())

        pf_out = new_s.setdefault("photo_frame", {})
        pf_out["source_dir"] = src_var.get().strip()
        pf_out["interval_seconds"] = iv
        pf_out["crossfade_ms"] = fm
        pf_out["include_videos"] = bool(inc_vid_var.get())
        pf_out["video_probability"] = vp
        pf_out["boomerang_enabled"] = bool(boom_var.get())
        pf_out["boomerang_max_seconds"] = float(int(round(max(1.0, min(15.0, boom_sec_var.get())))))
        pf_out["count_weights"] = raw_w
        pf_out["hdr_output"] = LABEL_TO_HDR.get(hdr_var.get(), "auto")

        new_s.setdefault("glass", {})["style"] = LABEL_TO_GLASS.get(glass_var.get(), "regular")
        new_s.setdefault("taskbar", {})["style"] = LABEL_TO_TASKBAR.get(tb_var.get(), "default")
        new_s.setdefault("temperature", {})["fallback_metric"] = LABEL_TO_TEMP_FB.get(temp_fb_var.get(), "clock")
        new_s.setdefault("weather", {})["enabled"] = bool(wx_var.get())
        new_s.setdefault("music", {})["enabled"] = bool(mu_var.get())

        settings = new_s
        col.atomic_write(settings_path, json.dumps(new_s, ensure_ascii=False, indent=2) + "\n")
        try:
            set_autostart(bool(autostart_var.get()), root_dir)
        except OSError as err:
            messagebox.showwarning("Startup Warning", f"Could not update HKCU Run registry key: {err}")

        # Trigger live hot-reload in running LuminaDesk!
        pf.send_control(cache, "reload")
        col.atomic_write(cache / "reload.req", f"{os.getpid()}\n")
        refresh_folder_health(use_cache=False)
        status_lbl.configure(fg=SUCCESS)
        status_var.set("Saved and hot-reloaded into LuminaDesk.")
        if close_after:
            win.destroy()

    ttk.Button(btn_bar, text="Open Log", style="Dark.TButton", command=open_log).pack(side="left")
    ttk.Button(btn_bar, text="Close", style="Dark.TButton", command=win.destroy).pack(side="right", padx=(8, 0))
    ttk.Button(btn_bar, text="OK", style="Dark.TButton", command=lambda: apply_settings(True)).pack(side="right", padx=(8, 0))
    ttk.Button(btn_bar, text="Apply & Save", style="Accent.TButton", command=lambda: apply_settings(False)).pack(side="right")

    if auto_close_ms > 0:
        win.after(auto_close_ms, win.destroy)
    win.mainloop()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="LuminaDesk Settings UI")
    p.add_argument("--root", type=Path, default=ROOT)
    p.add_argument("--config-dir", type=Path, default=None)
    p.add_argument("--cache", type=Path, default=None)
    args = p.parse_args()
    open_settings_window(args.root.resolve(), config_dir=args.config_dir, cache_dir=args.cache)
