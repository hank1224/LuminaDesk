#!/usr/bin/env python3
"""LuminaDesk v3 Native Dark Settings UI (DPI-Proof Scrollable Layout + Pinned Footer).

Launched from the System Tray icon ('Settings...' or tray double-click).
Uses Win11 DWMWA_USE_IMMERSIVE_DARK_MODE + rounded corners, pins the Apply/Save bar
to the bottom so it is NEVER clipped at 125%/150%/200% DPI scaling, edits settings.json
atomically, toggles HKCU\\...\\Run auto-startup directly, and hot-reloads LuminaDesk live.
"""
from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import sys
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import winreg

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core"))

import collector_win as col  # noqa: E402
import photoframe_win as pf  # noqa: E402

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


MODE_LABELS = {
    "hud_and_gallery": "HUD + 照片拼貼",
    "gallery_only": "純照片滿版（無監控、無留白）",
    "off": "關閉（維持 Windows 原生桌布）",
}
LABEL_TO_MODE = {v: k for k, v in MODE_LABELS.items()}

GLASS_LABELS = {
    "regular": "Balanced Regular（平衡易讀・推薦）",
    "clear": "Clear Luminous（更通透晶瑩）",
    "frosted": "Frosted High-Contrast（高對比毛玻璃）",
}
LABEL_TO_GLASS = {v: k for k, v in GLASS_LABELS.items()}

HDR_LABELS = {
    "auto": "自動偵測（HDR 螢幕依 Windows SDR 亮度滑桿校準）",
    "off": "關閉 HDR（強制以 SDR 渲染）",
}
LABEL_TO_HDR = {v: k for k, v in HDR_LABELS.items()}

TASKBAR_LABELS = {
    "default": "Windows 預設（欲全透明請搭配 Store 版 TranslucentTB）",
    "acrylic": "LuminaDesk 內建 Acrylic 毛玻璃（Win11 26H2 實測有效）",
    "blur": "LuminaDesk 內建 Blur 模糊（實驗性）",
    "clear": "LuminaDesk 內建 Clear 透明（Win11 26H2 可能被系統覆寫）",
}
LABEL_TO_TASKBAR = {v: k for k, v in TASKBAR_LABELS.items()}

TEMP_FALLBACK_LABELS = {
    "clock": "自動（優先 PawnIO 真實溫度，無感測器時顯示時脈 GHz）",
    "clock_only": "純顯示 CPU 時脈 GHz（零核心驅動）",
    "temp_only": "僅顯示溫度（無感測器時顯示 -- °C）",
}
LABEL_TO_TEMP_FB = {v: k for k, v in TEMP_FALLBACK_LABELS.items()}


def open_settings_window(root_dir: Path = ROOT, auto_close_ms: int = 0) -> None:
    try:
        ctypes.WinDLL("user32").SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        pass

    settings_path = root_dir / "config" / "settings.json"
    cache = col.default_cache_dir()
    settings = col.read_json(settings_path) or {}
    monitors = pf.query_all_monitors()
    mon_modes = pf.resolve_monitor_modes(settings, monitors)

    prim = next((m for m in monitors if m["primary"]), monitors[0])
    dpi_scale = max(1.0, float(prim.get("scale") or 1.0))

    win = tk.Tk()
    win.title("LuminaDesk Settings")
    init_w = min(int(round(680 * dpi_scale)), int(prim["physical_w"] * 0.90))
    init_h = min(int(round(780 * dpi_scale)), int(prim["physical_h"] * 0.86))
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
    style.configure("Card.TCheckbutton", background=CARD, foreground=FG, font=("Segoe UI", 10))
    style.map("Card.TCheckbutton", background=[("active", CARD)])
    style.configure("Accent.TButton", background="#2E6BE6", foreground="#FFFFFF", font=("Segoe UI Semibold", 10), padding=(16, 8))
    style.map("Accent.TButton", background=[("active", "#3D7BF2")])
    style.configure("Dark.TButton", background="#2B3240", foreground=FG, font=("Segoe UI", 9), padding=(12, 7))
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
    win.option_add("*TCombobox*Listbox.background", "#252B36")
    win.option_add("*TCombobox*Listbox.foreground", FG)
    win.option_add("*TCombobox*Listbox.selectBackground", "#2E6BE6")
    win.option_add("*TCombobox*Listbox.selectForeground", "#FFFFFF")
    win.after(10, lambda: _apply_win11_dark_titlebar(win))

    # ---- 1. PINNED HEADER (always visible at top) ----
    header = ttk.Frame(win, padding=(18, 14, 18, 8))
    header.pack(side="top", fill="x")
    ttk.Label(header, text="LuminaDesk Settings", style="Title.TLabel").pack(side="left")
    ttk.Label(header, text="Apple Liquid Glass · Multi-Monitor HDR", background=BG, foreground=MUTED, font=("Segoe UI", 9)).pack(side="right", pady=4)

    # ---- 2. PINNED FOOTER ACTION BAR (packed BEFORE body so NEVER clipped at any DPI!) ----
    tk.Frame(win, height=1, bg=BORDER).pack(side="bottom", fill="x")
    footer = ttk.Frame(win, style="Footer.TFrame", padding=(18, 10, 18, 12))
    footer.pack(side="bottom", fill="x")

    status_var = tk.StringVar(value="修改完成後請按「套用並儲存」或「確定」，系統會即時熱更新。")
    status_lbl = tk.Label(footer, textvariable=status_var, bg=FOOTER, fg=MUTED, font=("Segoe UI", 9), anchor="w")
    status_lbl.pack(fill="x", pady=(0, 8))

    btn_bar = ttk.Frame(footer, style="Footer.TFrame")
    btn_bar.pack(fill="x")

    # ---- 3. SCROLLABLE BODY (fills remaining middle space cleanly) ----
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

    # --- Card 1: Monitors ---
    c_mon = make_card("雙螢幕顯示配置（支援無留白全幅純照片）")
    mon_vars: dict[str, tk.StringVar] = {}
    for m in monitors:
        name = m["connector"]
        role = "主螢幕" if m["primary"] else "副螢幕"
        hdr_tag = " · HDR" if m.get("hdr_active") else " · SDR"
        row = ttk.Frame(c_mon, style="Card.TFrame")
        row.pack(fill="x", pady=3)
        ttk.Label(row, text=f"{name}（{role} · {m['physical_w']}×{m['physical_h']}{hdr_tag}）", style="Card.TLabel", width=34).pack(side="left")
        v = tk.StringVar(value=MODE_LABELS.get(mon_modes.get(name, "off"), MODE_LABELS["off"]))
        mon_vars[name] = v
        cb = ttk.Combobox(row, textvariable=v, values=list(MODE_LABELS.values()), state="readonly")
        cb.pack(side="right", fill="x", expand=True)

    mon_btn_row = ttk.Frame(c_mon, style="Card.TFrame")
    mon_btn_row.pack(fill="x", pady=(6, 0))
    sync_var = tk.BooleanVar(value=bool((settings.get("monitors") or {}).get("sync_gallery", False)))
    ttk.Checkbutton(mon_btn_row, text="雙螢幕同步顯示同一組照片（取消則各自獨立）", variable=sync_var, style="Card.TCheckbutton").pack(side="left")

    def swap_monitors():
        if len(monitors) >= 2:
            n0, n1 = monitors[0]["connector"], monitors[1]["connector"]
            v0, v1 = mon_vars[n0].get(), mon_vars[n1].get()
            mon_vars[n0].set(v1)
            mon_vars[n1].set(v0)

    if len(monitors) >= 2:
        ttk.Button(mon_btn_row, text="左右對調模式", style="Dark.TButton", command=swap_monitors).pack(side="right")

    # --- Card 2: Gallery, Videos & Liquid Glass ---
    c_gal = make_card("相簿、影片輪播與 Apple Liquid Glass 視覺")
    pf_cfg = settings.get("photo_frame") or {}

    r_dir = ttk.Frame(c_gal, style="Card.TFrame")
    r_dir.pack(fill="x", pady=3)
    ttk.Label(r_dir, text="相片資料夾", style="Card.TLabel", width=14).pack(side="left")
    src_var = tk.StringVar(value=str(pf_cfg.get("source_dir") or ""))
    ttk.Entry(r_dir, textvariable=src_var).pack(side="left", fill="x", expand=True, padx=(0, 6))

    def browse_dir():
        d = filedialog.askdirectory(initialdir=src_var.get() or str(Path.home()), title="選擇相片資料夾")
        if d:
            src_var.set(d)

    ttk.Button(r_dir, text="瀏覽...", style="Dark.TButton", command=browse_dir).pack(side="right")

    r_vid = ttk.Frame(c_gal, style="Card.TFrame")
    r_vid.pack(fill="x", pady=4)
    inc_vid_var = tk.BooleanVar(value=bool(pf_cfg.get("include_videos", True)))
    ttk.Checkbutton(r_vid, text="輪播包含動態影片 (.MOV / .MP4)", variable=inc_vid_var, style="Card.TCheckbutton").pack(side="left")
    ttk.Label(r_vid, text="影片機率 (%)", style="Card.TLabel").pack(side="left", padx=(18, 6))
    vid_prob_var = tk.StringVar(value=str(int(round(float(pf_cfg.get("video_probability", 0.18)) * 100))))
    ttk.Entry(r_vid, textvariable=vid_prob_var, width=6).pack(side="left")

    r_glass = ttk.Frame(c_gal, style="Card.TFrame")
    r_glass.pack(fill="x", pady=3)
    ttk.Label(r_glass, text="玻璃質感", style="Card.TLabel", width=14).pack(side="left")
    glass_cur = str((settings.get("glass") or {}).get("style") or "regular")
    glass_var = tk.StringVar(value=GLASS_LABELS.get(glass_cur, GLASS_LABELS["regular"]))
    ttk.Combobox(r_glass, textvariable=glass_var, values=list(GLASS_LABELS.values()), state="readonly").pack(side="right", fill="x", expand=True)

    r_hdr = ttk.Frame(c_gal, style="Card.TFrame")
    r_hdr.pack(fill="x", pady=3)
    ttk.Label(r_hdr, text="HDR 輸出", style="Card.TLabel", width=14).pack(side="left")
    hdr_cur = str(pf_cfg.get("hdr_output") or "auto").lower()
    hdr_var = tk.StringVar(value=HDR_LABELS.get(hdr_cur, HDR_LABELS["auto"]))
    ttk.Combobox(r_hdr, textvariable=hdr_var, values=list(HDR_LABELS.values()), state="readonly").pack(side="right", fill="x", expand=True)

    r_timing = ttk.Frame(c_gal, style="Card.TFrame")
    r_timing.pack(fill="x", pady=3)
    ttk.Label(r_timing, text="換組間隔 (秒)", style="Card.TLabel", width=14).pack(side="left")
    interval_var = tk.StringVar(value=str(int(pf_cfg.get("interval_seconds", 300))))
    ttk.Entry(r_timing, textvariable=interval_var, width=8).pack(side="left", padx=(0, 18))
    ttk.Label(r_timing, text="轉場時間 (ms)", style="Card.TLabel").pack(side="left", padx=(0, 8))
    fade_var = tk.StringVar(value=str(int(pf_cfg.get("crossfade_ms", 1400))))
    ttk.Entry(r_timing, textvariable=fade_var, width=8).pack(side="left")

    # --- Card 3: Taskbar ---
    c_tb = make_card("底部 Windows 11 工作列外觀")
    r_tb = ttk.Frame(c_tb, style="Card.TFrame")
    r_tb.pack(fill="x", pady=2)
    ttk.Label(r_tb, text="工作列樣式", style="Card.TLabel", width=14).pack(side="left")
    tb_cur = str((settings.get("taskbar") or {}).get("style") or "default")
    tb_var = tk.StringVar(value=TASKBAR_LABELS.get(tb_cur, TASKBAR_LABELS["default"]))
    ttk.Combobox(r_tb, textvariable=tb_var, values=list(TASKBAR_LABELS.values()), state="readonly").pack(side="right", fill="x", expand=True)

    # --- Card 4: System, CPU Temp & Startup ---
    c_sys = make_card("系統監控與開機自動啟動")
    autostart_var = tk.BooleanVar(value=is_autostart_enabled())
    ttk.Checkbutton(c_sys, text="開機登入 Windows 時自動啟動 LuminaDesk（HKCU Run）", variable=autostart_var, style="Card.TCheckbutton").pack(anchor="w", pady=2)

    r_cpu = ttk.Frame(c_sys, style="Card.TFrame")
    r_cpu.pack(fill="x", pady=4)
    ttk.Label(r_cpu, text="CPU 副指標", style="Card.TLabel", width=14).pack(side="left")
    fb_cur = str((settings.get("temperature") or {}).get("fallback_metric") or "clock")
    temp_fb_var = tk.StringVar(value=TEMP_FALLBACK_LABELS.get(fb_cur, TEMP_FALLBACK_LABELS["clock"]))
    ttk.Combobox(r_cpu, textvariable=temp_fb_var, values=list(TEMP_FALLBACK_LABELS.values()), state="readonly").pack(side="right", fill="x", expand=True)

    r_toggles = ttk.Frame(c_sys, style="Card.TFrame")
    r_toggles.pack(fill="x", pady=2)
    wx_var = tk.BooleanVar(value=bool((settings.get("weather") or {}).get("enabled", True)))
    mu_var = tk.BooleanVar(value=bool((settings.get("music") or {}).get("enabled", True)))
    ttk.Checkbutton(r_toggles, text="顯示天氣與空氣品質", variable=wx_var, style="Card.TCheckbutton").pack(side="left", padx=(0, 18))
    ttk.Checkbutton(r_toggles, text="顯示系統音樂 (SMTC)", variable=mu_var, style="Card.TCheckbutton").pack(side="left")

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
            vp = max(0, min(100, int(vid_prob_var.get().strip()))) / 100.0
        except ValueError:
            messagebox.showerror("格式錯誤", "換組間隔、轉場時間與影片機率必須為整數數字。")
            return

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
        pf_out["video_probability"] = round(vp, 2)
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
            messagebox.showwarning("自啟動設定提醒", f"無法寫入開機自啟動登錄檔：{err}")

        # Trigger live hot-reload in running LuminaDesk!
        pf.send_control(cache, "reload")
        col.atomic_write(cache / "reload.req", f"{os.getpid()}\n")
        status_lbl.configure(fg=SUCCESS)
        status_var.set("✓ 已儲存並即時熱更新至 LuminaDesk！")
        if close_after:
            win.destroy()

    ttk.Button(btn_bar, text="開啟執行日誌", style="Dark.TButton", command=open_log).pack(side="left")
    ttk.Button(btn_bar, text="關閉", style="Dark.TButton", command=win.destroy).pack(side="right", padx=(8, 0))
    ttk.Button(btn_bar, text="確定並關閉", style="Dark.TButton", command=lambda: apply_settings(True)).pack(side="right", padx=(8, 0))
    ttk.Button(btn_bar, text="套用並儲存", style="Accent.TButton", command=lambda: apply_settings(False)).pack(side="right")

    if auto_close_ms > 0:
        win.after(auto_close_ms, win.destroy)
    win.mainloop()


if __name__ == "__main__":
    open_settings_window(ROOT)
