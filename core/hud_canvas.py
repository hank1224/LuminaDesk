#!/usr/bin/env python3
"""LuminaDesk 480x944 Borderless HUD Foreground Renderer (Apple Liquid Glass Ready).

When GPU Liquid Glass renders the translucent refracting glass panels (CPU, RAM, GPU,
VRAM, Network, Photo Info, Next Photo, Sound), this module renders ONLY the crisp
foreground typography, anti-aliased progress rings, vector arrows, and subtle legibility
text shadows on a dedicated background worker thread (0 ms GPU main-thread stall).
"""
from __future__ import annotations

import datetime as dt
import math
from pathlib import Path
import time

from PIL import Image, ImageChops, ImageDraw, ImageFont

DESIGN_W = 480
DESIGN_H = 944
BTN_NEXT = (12, 882, 218, 50)
BTN_AUDIO = (250, 882, 218, 50)

# Logical card coordinates shared between HUD foreground & GPU Liquid Glass shader
HUD_GLASS_CARDS = {
    "cpu": (12, 300, 218, 78, 22),
    "ram": (250, 300, 218, 78, 22),
    "gpu": (12, 388, 218, 78, 22),
    "vram": (250, 388, 218, 78, 22),
    "network": (12, 476, 456, 70, 22),
    "photo_info": (12, 716, 456, 150, 20),
    "btn_next": (12, 882, 218, 50, 18),
    "btn_audio": (250, 882, 218, 50, 18),
}

DEFAULT_THEME = {
    "mode": "dark",
    "accent": "FF83AB",
    "warning": "FFCF70",
    "critical": "FF667D",
    "text": "FFFFFF",
    "muted": "CFD7DD",
    "card_fill_alpha": 0.14,
    "card_stroke_alpha": 0.50,
}

LEVELS = {"normal": 0, "unknown": 0, "warning": 1, "critical": 2}


def _hex_rgba(hex_str: str, alpha: float = 1.0) -> tuple[int, int, int, int]:
    s = str(hex_str or "FFFFFF").strip().lstrip("#")
    try:
        val = int(s, 16)
    except ValueError:
        val = 0xFFFFFF
    return (
        (val >> 16) & 0xFF,
        (val >> 8) & 0xFF,
        val & 0xFF,
        max(0, min(255, int(round(alpha * 255.0)))),
    )


def _status_color(theme: dict, level: str, normal: str) -> str:
    if level == "critical":
        return theme.get("critical", DEFAULT_THEME["critical"])
    if level == "warning":
        return theme.get("warning", DEFAULT_THEME["warning"])
    if level == "unknown":
        return theme.get("muted", DEFAULT_THEME["muted"])
    return normal or theme.get("text", DEFAULT_THEME["text"])


def _fmt(val, prec: int = 1) -> str:
    if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val):
        return f"{val:.{prec}f}"
    return "--"


def _capacity_gib(val) -> str:
    if isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0:
        return f"{val / 1073741824.0:.1f}"
    return "--"


def _speed(val) -> str:
    if not isinstance(val, (int, float)) or isinstance(val, bool):
        return "--"
    if val >= 1073741824:
        return f"{val / 1073741824.0:.1f} GiB/s"
    if val >= 1048576:
        return f"{val / 1048576.0:.1f} MiB/s"
    if val >= 1024:
        return f"{val / 1024.0:.1f} KiB/s"
    return f"{max(0.0, val):.0f} B/s"


def _format_relative_age(taken_ts) -> str:
    if not isinstance(taken_ts, (int, float)) or taken_ts <= 0:
        return ""
    diff_days = int((time.time() - taken_ts) // 86400)
    if diff_days < 0:
        return ""
    if diff_days == 0:
        return "Today"
    if diff_days < 14:
        return f"{diff_days}d ago"
    if diff_days < 56:
        return f"{diff_days // 7}w ago"
    if diff_days < 365:
        return f"{max(1, round(diff_days / 30.4))}mo ago"
    years = diff_days / 365.25
    if years < 2.0:
        return f"{years:.1f}".rstrip("0").rstrip(".") + "y ago"
    return f"{round(years)}y ago"


def _has_cjk(text: str) -> bool:
    for ch in text:
        o = ord(ch)
        if 0x2E80 <= o <= 0x9FFF or 0xF900 <= o <= 0xFAFF or 0xFF00 <= o <= 0xFFEF:
            return True
    return False


def _has_hangul(text: str) -> bool:
    for ch in text:
        o = ord(ch)
        if 0xAC00 <= o <= 0xD7AF or 0x1100 <= o <= 0x11FF or 0x3130 <= o <= 0x318F:
            return True
    return False


def _premultiply_rgba_bytes(img: Image.Image) -> bytes:
    rgba = img.convert("RGBA")
    r, g, b, a = rgba.split()
    rp = ImageChops.multiply(r, a)
    gp = ImageChops.multiply(g, a)
    bp = ImageChops.multiply(b, a)
    return Image.merge("RGBA", (rp, gp, bp, a)).tobytes()


class FontBank:
    def __init__(self, fonts_dir: Path):
        self.fonts_dir = Path(fonts_dir)
        self._cache: dict[tuple[str, bool, int], ImageFont.FreeTypeFont] = {}
        win_fonts = Path(r"C:\Windows\Fonts")
        linux_noto_cjk = next(
            (p for p in (
                Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
                Path("/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc"),
                Path("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"),
            ) if p.is_file()),
            self.fonts_dir / "YuPearl-Medium.ttf",
        )
        linux_noto_cjk_bold = next(
            (p for p in (
                Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"),
                Path("/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc"),
                Path("/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc"),
            ) if p.is_file()),
            linux_noto_cjk,
        )
        self._files = {
            ("Metropolis", True): self.fonts_dir / "Metropolis Extra Bold.ttf",
            ("Metropolis", False): self.fonts_dir / "Metropolis Medium.ttf",
            ("Carlito", True): self.fonts_dir / "Carlito-Bold.ttf",
            ("Carlito", False): self.fonts_dir / "Carlito-Regular.ttf",
            ("YuPearl", True): self.fonts_dir / "YuPearl-SemiBold.ttf",
            ("YuPearl", False): self.fonts_dir / "YuPearl-Medium.ttf",
            ("League Spartan", True): self.fonts_dir / "league-spartan.bold.ttf",
            ("League Spartan", False): self.fonts_dir / "league-spartan.bold.ttf",
            ("Malgun", True): win_fonts / "malgunbd.ttf" if (win_fonts / "malgunbd.ttf").is_file() else linux_noto_cjk_bold,
            ("Malgun", False): win_fonts / "malgun.ttf" if (win_fonts / "malgun.ttf").is_file() else linux_noto_cjk,
            ("SegoeUI", True): win_fonts / "segoeuib.ttf" if (win_fonts / "segoeuib.ttf").is_file() else self.fonts_dir / "Carlito-Bold.ttf",
            ("SegoeUI", False): win_fonts / "segoeui.ttf" if (win_fonts / "segoeui.ttf").is_file() else self.fonts_dir / "Carlito-Regular.ttf",
        }
        self._fallback = self.fonts_dir / "YuPearl-Medium.ttf"

    def get(self, family: str, size_px: float, bold: bool = False, text: str = "") -> ImageFont.FreeTypeFont:
        fam = family
        if text:
            if _has_hangul(text):
                fam = "Malgun"
            elif _has_cjk(text):
                fam = "YuPearl"
            elif fam == "Metropolis" and ("°" in text or "μ" in text):
                fam = "Carlito"
            elif fam == "YuPearl" and not _has_cjk(text):
                fam = "Carlito"
        sz = max(8, int(round(size_px)))
        key = (fam, bool(bold), sz)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        path = self._files.get((fam, bool(bold))) or self._files.get((fam, False)) or self._fallback
        if not path.is_file():
            path = self._fallback
        try:
            font = ImageFont.truetype(str(path), sz)
        except OSError:
            font = ImageFont.load_default()
        self._cache[key] = font
        return font


class HudCanvasRenderer:
    def __init__(self, fonts_dir: Path):
        self.fonts = FontBank(fonts_dir)

    def render_image(
        self,
        width: int,
        height: int,
        settings: dict,
        state: dict | None,
        music: dict | None,
        frame: dict | None,
        selected_idx: int = 0,
        hovered_btn: str | None = None,
        pressed_btn: str | None = None,
        video_muted: bool = True,
        draw_card_backgrounds: bool = False,
        photo_frame: dict | None = None,
        photo_display_hdr: bool = False,
        has_audible_media: bool | None = None,
    ) -> Image.Image:
        # 1.5x supersampling gives crisp anti-aliased rings & typography at ~2.2x faster CPU speed
        ss = 1.5
        rw = max(64, int(round(width * ss)))
        rh = max(64, int(round(height * ss)))
        scale = min(rw / DESIGN_W, rh / DESIGN_H)

        img = Image.new("RGBA", (rw, rh), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img, "RGBA")

        pf_cfg = settings.get("photo_frame", {})
        adaptive = (
            frame.get("theme")
            if (frame and pf_cfg.get("enabled", True) and pf_cfg.get("adaptive_theme", True))
            else None
        )
        theme = {**DEFAULT_THEME, **(settings.get("theme") or {}), **(adaptive or {})}
        dark_mode = str(theme.get("mode", "dark")).lower() != "light"
        # Subtle Apple-grade legibility drop-shadow behind text over Liquid Glass
        shadow_rgba = (0, 0, 0, 92) if dark_mode else (255, 255, 255, 110)

        def sx(v: float) -> float:
            return v * scale

        def measure(text: str, font: ImageFont.FreeTypeFont) -> float:
            if not text:
                return 0.0
            return float(draw.textlength(text, font=font))

        def ellipsize(text: str, font: ImageFont.FreeTypeFont, max_w_px: float) -> str:
            if not text or measure(text, font) <= max_w_px:
                return text
            lo, hi = 0, len(text)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if measure(text[:mid] + "…", font) <= max_w_px:
                    lo = mid
                else:
                    hi = mid - 1
            return text[:lo] + "…"

        def draw_text(
            text: str,
            x: float,
            baseline_y: float,
            size: float,
            family: str,
            hex_col: str,
            max_w: float | None = None,
            bold: bool = False,
            alpha: float = 1.0,
        ) -> float:
            s = str(text or "")
            if not s:
                return 0.0
            f = self.fonts.get(family, sx(size), bold=bold, text=s)
            if max_w is not None:
                s = ellipsize(s, f, sx(max_w))
            sh_off = max(1.0, sx(1.0))
            if alpha >= 0.55:
                draw.text((sx(x), sx(baseline_y) + sh_off), s, font=f, fill=shadow_rgba, anchor="ls")
            draw.text((sx(x), sx(baseline_y)), s, font=f, fill=_hex_rgba(hex_col, alpha), anchor="ls")
            return measure(s, f) / scale

        def draw_text_right(
            text: str,
            right_x: float,
            baseline_y: float,
            size: float,
            family: str,
            hex_col: str,
            max_w: float | None = None,
            bold: bool = False,
            alpha: float = 1.0,
        ) -> float:
            s = str(text or "")
            if not s:
                return 0.0
            f = self.fonts.get(family, sx(size), bold=bold, text=s)
            if max_w is not None:
                s = ellipsize(s, f, sx(max_w))
            w_log = measure(s, f) / scale
            sh_off = max(1.0, sx(1.0))
            if alpha >= 0.55:
                draw.text((sx(right_x), sx(baseline_y) + sh_off), s, font=f, fill=shadow_rgba, anchor="rs")
            draw.text((sx(right_x), sx(baseline_y)), s, font=f, fill=_hex_rgba(hex_col, alpha), anchor="rs")
            return w_log

        def draw_fitted_text(
            text: str,
            x: float,
            baseline_y: float,
            size: float,
            family: str,
            max_w: float,
            hex_col: str,
        ) -> None:
            s = str(text or "")
            if not s:
                return
            f = self.fonts.get(family, sx(size), bold=True, text=s)
            w_log = measure(s, f) / scale
            final_sz = size
            if w_log > max_w and w_log > 0:
                final_sz = max(size * 0.75, size * max_w / w_log)
            draw_text(s, x, baseline_y, final_sz, family, hex_col, max_w=max_w, bold=True)

        def draw_card(x: float, y: float, w: float, h: float, tint: str, level: str = "normal", radius: float = 22.0):
            if not draw_card_backgrounds:
                return
            col = _status_color(theme, level, tint)
            fill_base = float(theme.get("card_fill_alpha", 0.14))
            stroke_base = float(theme.get("card_stroke_alpha", 0.50))
            fa = fill_base if level == "normal" else min(0.36, fill_base + 0.08)
            sa = stroke_base if level == "normal" else 0.85
            draw.rounded_rectangle(
                (sx(x), sx(y), sx(x + w), sx(y + h)),
                radius=sx(radius),
                fill=_hex_rgba(col, fa),
                outline=_hex_rgba(col, sa),
                width=max(1, round(sx(1.3))),
            )

        def draw_ring(cx: float, cy: float, value, hex_col: str):
            r = 15.5
            lw = max(2, round(sx(5.8)))
            bbox = (sx(cx - r), sx(cy - r), sx(cx + r), sx(cy + r))
            draw.ellipse(bbox, outline=_hex_rgba(theme["text"], 0.18), width=lw)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0.5:
                clamped = min(100.0, max(0.0, float(value)))
                sweep = (clamped / 100.0) * 360.0
                fg = _hex_rgba(hex_col, 1.0)
                if clamped >= 99.5:
                    draw.ellipse(bbox, outline=fg, width=lw)
                else:
                    draw.arc(bbox, start=-90.0, end=-90.0 + sweep, fill=fg, width=lw)
                    cap_r = lw * 0.5 - 0.5
                    r_mid = sx(r) - lw * 0.5
                    for ang_deg in (-90.0, -90.0 + sweep):
                        rad = math.radians(ang_deg)
                        px = sx(cx) + r_mid * math.cos(rad)
                        py = sx(cy) + r_mid * math.sin(rad)
                        draw.ellipse((px - cap_r, py - cap_r, px + cap_r, py + cap_r), fill=fg)

        def draw_arrow(x: float, y: float, direction: float, hex_col: str):
            col = _hex_rgba(hex_col, 1.0)
            lw = max(1, round(sx(1.8)))
            draw.line((sx(x), sx(y - 6 * direction), sx(x), sx(y + 6 * direction)), fill=col, width=lw)
            draw.line((sx(x - 4), sx(y + 2 * direction), sx(x), sx(y + 6 * direction)), fill=col, width=lw)
            draw.line((sx(x + 4), sx(y + 2 * direction), sx(x), sx(y + 6 * direction)), fill=col, width=lw)

        def draw_button(rect: tuple[int, int, int, int], label: str, bid: str, active: bool, highlighted: bool):
            bx, by, bw, bh = rect
            if draw_card_backgrounds:
                hov = active and hovered_btn == bid
                prs = active and pressed_btn == bid
                tint = theme["accent"] if highlighted else theme["text"]
                fa = 0.06 if not active else (0.34 if prs else (0.24 if hov else (0.22 if highlighted else 0.14)))
                sa = 0.22 if not active else (0.85 if (prs or hov or highlighted) else 0.48)
                draw.rounded_rectangle(
                    (sx(bx), sx(by), sx(bx + bw), sx(by + bh)),
                    radius=sx(18),
                    fill=_hex_rgba(tint, fa),
                    outline=_hex_rgba(tint, sa),
                    width=max(1, round(sx(1.6 if (hov or highlighted) else 1.2))),
                )
            f = self.fonts.get("Carlito", sx(16), bold=True, text=label)
            tcol = theme["accent"] if highlighted else theme["text"]
            if active:
                draw.text((sx(bx + bw * 0.5), sx(by + bh * 0.5) + max(1.0, sx(0.8))), label, font=f, fill=shadow_rgba, anchor="mm")
            draw.text(
                (sx(bx + bw * 0.5), sx(by + bh * 0.5)),
                label,
                font=f,
                fill=_hex_rgba(tcol, 1.0 if active else 0.42),
                anchor="mm",
            )

        # ---- Clock & Date ----
        st = state or {}
        now_sec = time.time()
        age = now_sec - float(st.get("updated_at") or 0.0)
        stale = age > 8.0 or age < -8.0

        now_dt = dt.datetime.now()
        days = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
        months = (
            "January", "February", "March", "April", "May", "June",
            "July", "August", "September", "October", "November", "December",
        )
        local_date = f"{days[now_dt.weekday()]}, {now_dt.day:02d} {months[now_dt.month - 1]} {now_dt.year}"
        clock_date = local_date if stale else ((st.get("clock") or {}).get("date") or local_date)
        draw_fitted_text(clock_date, 12, 28, 25, "Metropolis", 456, theme["text"])
        draw_fitted_text(now_dt.strftime("%H:%M:%S"), 12, 98, 60, "Metropolis", 456, theme["text"])

        # ---- Weather ----
        weather_cfg = settings.get("weather") or {"enabled": True, "stale_seconds": 1800}
        weather = st.get("weather")
        if isinstance(weather, dict):
            w_age = max(0.0, now_sec - float(weather.get("fetched_at") or 0.0))
            cached = w_age > float(weather_cfg.get("stale_seconds") or 1800)
            draw_fitted_text(
                f"{_fmt(weather.get('temperature'))}°C | {weather.get('description') or '--'}",
                12, 154, 23, "Metropolis", 456, theme["text"],
            )
            c1, c2, c3, c4 = 12, 104, 242, 330
            draw_text("Feels Like", c1, 184, 16, "Carlito", theme["muted"])
            draw_text(f"{_fmt(weather.get('feels'))} °C", c2, 184, 16, "Carlito", theme["text"])
            draw_text("Humidity", c1, 207, 16, "Carlito", theme["muted"])
            draw_text(f"{_fmt(weather.get('humidity'), 0)} %", c2, 207, 16, "Carlito", theme["text"])
            draw_text("Rainfall", c1, 230, 16, "Carlito", theme["muted"])
            draw_text(f"{_fmt(weather.get('rain'), 2)} mm", c2, 230, 16, "Carlito", theme["text"])
            draw_text("Rain Chance", c1, 253, 16, "Carlito", theme["muted"])
            draw_text(f"{weather.get('rain_prob') if weather.get('rain_prob') is not None else 0} %", c2, 253, 16, "Carlito", theme["text"])
            draw_text("Wind", c1, 276, 16, "Carlito", theme["muted"])
            draw_text(f"{_fmt(weather.get('wind'))} km/h {weather.get('direction') or ''}", c2, 276, 16, "Carlito", theme["text"])

            aqi_v = _fmt(weather.get("aqi"), 0)
            pm25_v = _fmt(weather.get("pm25"), 1)
            uv_v = _fmt(weather.get("uv_index"), 1)
            draw_text("Air Quality", c3, 184, 16, "Carlito", theme["muted"])
            draw_text(aqi_v, c4, 184, 16, "Carlito", theme["text"])
            draw_text("PM2.5", c3, 207, 16, "Carlito", theme["muted"])
            draw_text(f"{pm25_v} μg/m³", c4, 207, 16, "Carlito", theme["text"])
            draw_text("UV Index", c3, 230, 16, "Carlito", theme["muted"])
            draw_text(uv_v, c4, 230, 16, "Carlito", theme["text"])
            draw_text("Sunrise", c3, 253, 16, "Carlito", theme["muted"])
            draw_text(weather.get("sunrise") or "--:--", c4, 253, 16, "Carlito", theme["text"])
            draw_text("Sunset", c3, 276, 16, "Carlito", theme["muted"])
            draw_text(weather.get("sunset") or "--:--", c4, 276, 16, "Carlito", theme["text"])
            if cached:
                draw_text("Weather: cached / refresh unavailable", 12, 291, 11, "Carlito", theme["warning"], 456)
        else:
            msg = "Weather unavailable" if weather_cfg.get("enabled", True) else "Weather disabled"
            draw_text(msg, 12, 154, 23, "League Spartan", theme["muted"], 456, bold=True)
            draw_text("Waiting for a valid cached or online update", 12, 184, 16, "Carlito", theme["muted"], 456)

        # ---- System Metrics Cards ----
        alerts = (st.get("alerts") or {}) if not stale else {}
        cpu = st.get("cpu") if not stale else None
        ram = (st.get("ram") or {}) if not stale else {}
        temp = (st.get("temperature") or {}) if not stale else {}
        gpu = (st.get("gpu") or {}) if not stale else {}

        cpu_lvl = alerts.get("cpu") or "unknown"
        temp_lvl = alerts.get("temperature") or "unknown"
        ram_lvl = alerts.get("ram") or "unknown"
        cpu_card_lvl = temp_lvl if LEVELS.get(temp_lvl, 0) > LEVELS.get(cpu_lvl, 0) else cpu_lvl

        # ROW 1: CPU & RAM
        draw_card(12, 300, 218, 78, theme["accent"], cpu_card_lvl)
        draw_card(250, 300, 218, 78, theme["text"], ram_lvl)
        draw_ring(48, 339, cpu, _status_color(theme, cpu_card_lvl, theme["accent"]))
        draw_ring(286, 339, ram.get("percent"), _status_color(theme, ram_lvl, theme["text"]))

        draw_text("CPU", 84, 323, 12, "Carlito", theme["muted"], bold=True)
        draw_text(f"{_fmt(cpu, 0)}%", 84, 347, 23, "Metropolis", _status_color(theme, cpu_lvl, theme["text"]), 130, bold=True)
        temp_cfg = settings.get("temperature") or {}
        fb_metric = str(temp_cfg.get("fallback_metric") or "clock").lower()
        if temp.get("celsius") is not None and fb_metric != "clock_only":
            cpu_sub = f"Temp  {_fmt(temp.get('celsius'), 0)} °C"
            cpu_sub_col = _status_color(theme, temp_lvl, theme["muted"])
        elif temp.get("clock_ghz") is not None and fb_metric in ("clock", "clock_only"):
            cpu_sub = f"Clock  {_fmt(temp.get('clock_ghz'), 2)} GHz"
            cpu_sub_col = theme["muted"]
        else:
            cpu_sub = "Temp  -- °C"
            cpu_sub_col = theme["muted"]
        draw_text(cpu_sub, 84, 366, 13.5, "Carlito", cpu_sub_col, 130)

        draw_text("RAM", 322, 323, 12, "Carlito", theme["muted"], bold=True)
        draw_text(f"{_fmt(ram.get('percent'), 0)}%", 322, 347, 23, "Metropolis", _status_color(theme, ram_lvl, theme["text"]), 130, bold=True)
        draw_text(f"{_capacity_gib(ram.get('used'))} / {_capacity_gib(ram.get('total'))} GiB", 322, 366, 13, "Carlito", theme["muted"], 132)

        # ROW 2: GPU & VRAM
        draw_card(12, 388, 218, 78, theme["accent"], "normal")
        draw_card(250, 388, 218, 78, theme["text"], "normal")
        draw_ring(48, 427, gpu.get("percent"), theme["accent"])
        draw_ring(286, 427, gpu.get("vram_percent"), theme["text"])

        draw_text("GPU", 84, 411, 12, "Carlito", theme["muted"], bold=True)
        draw_text(f"{_fmt(gpu.get('percent'), 0)}%", 84, 435, 23, "Metropolis", theme["text"], 130, bold=True)
        draw_text(f"Temp  {_fmt(gpu.get('celsius'), 0)} °C", 84, 454, 13.5, "Carlito", theme["muted"], 130)

        draw_text("VRAM", 322, 411, 12, "Carlito", theme["muted"], bold=True)
        draw_text(f"{_fmt(gpu.get('vram_percent'), 0)}%", 322, 435, 23, "Metropolis", theme["text"], 130, bold=True)
        draw_text(f"{_capacity_gib(gpu.get('vram_used'))} / {_capacity_gib(gpu.get('vram_total'))} GiB", 322, 454, 13, "Carlito", theme["muted"], 132)

        # ROW 3: Network
        net = (st.get("network") or {}) if not stale else {}
        net_up = bool(net.get("up"))
        net_col = theme["text"] if net_up else theme["warning"]
        draw_card(12, 476, 456, 70, theme["text"], "normal" if net_up else "unknown")
        if_name = net.get("interface") or "--"
        draw_text(
            f"NETWORK  /  {if_name}{'' if net_up else '  /  link unavailable'}",
            28, 496, 11, "Carlito", net_col, 424, bold=True,
        )
        draw_arrow(32, 523, 1.0, theme["accent"])
        draw_arrow(263, 523, -1.0, theme["accent"])
        draw_text(_speed(net.get("rx")), 48, 529, 18, "Carlito", net_col, 176, bold=True)
        draw_text(_speed(net.get("tx")), 279, 529, 18, "Carlito", net_col, 169, bold=True)

        if stale:
            draw_text("Telemetry warming up...", 12, 562, 12, "Carlito", theme["warning"], 456)

        # ROW 4: Music (WinRT SMTC)
        music_cfg = settings.get("music") or {"enabled": True}
        m = music or {}
        m_status = (m.get("status") or "No player") if music_cfg.get("enabled", True) else "Disabled"
        m_player = m.get("player") or ""
        m_hdr = f"MUSIC  /  {m_status}" + (f" · {m_player}" if m_player else "")
        draw_text(m_hdr, 12, 582, 12, "Carlito", theme["muted"], 456, bold=True)
        draw_text(m.get("title") or "No music playing", 12, 616, 25, "YuPearl", theme["text"], 456, bold=True)
        draw_text(m.get("artist") or "", 12, 643, 17, "YuPearl", theme["muted"], 456)
        draw_text(m.get("album") or "", 12, 665, 14, "YuPearl", theme["muted"], 456)

        # Section Divider (y = 694)
        draw.line((sx(12), sx(694), sx(468), sx(694)), fill=_hex_rgba(theme["text"], 0.22), width=max(1, round(sx(1.0))))

        # ROW 5: Boxed PHOTO / VIDEO INFO Card (456x150) — shows focused photo/video from ANY monitor
        p_frame = photo_frame if photo_frame is not None else frame
        items = (p_frame or {}).get("items") or []
        sel_idx = max(0, min(selected_idx, max(0, len(items) - 1)))
        item = items[sel_idx] if items else None
        if item is not None:
            is_video = (str(item.get("kind") or "photo").lower() == "video")
        else:
            is_video = bool((p_frame or {}).get("video") and not (p_frame["video"].get("is_still")))

        draw_card(12, 716, 456, 150, theme["accent"], "normal", radius=20.0)
        is_boomerang = bool(is_video and item and item.get("boomerang"))
        badge = "VIDEO · BOOMERANG" if is_boomerang else ("VIDEO" if is_video else "PHOTO")
        draw_text(badge, 28, 740, 11, "Carlito", theme["accent"], 190, bold=True)

        if item:
            # Show HDR badge ONLY when the card is genuinely rendered in HDR on an HDR-active display
            show_hdr_badge = bool(
                photo_display_hdr
                and not is_video
                and item.get("is_hdr")
                and bool(item.get("gainmap_path"))
            )
            rx = 452.0
            if show_hdr_badge:
                hdr_w = draw_text_right("HDR", rx, 740, 11, "Metropolis", theme["accent"], 42, bold=True)
                rx -= hdr_w
            meta_tags = " · ".join(p for p in (item.get("megapixels"), item.get("format")) if p)
            if meta_tags:
                pref = f"{meta_tags} · " if show_hdr_badge else meta_tags
                draw_text_right(pref, rx, 740, 11, "Carlito", theme["muted"], 210, alpha=0.88)

            age_str = _format_relative_age(item.get("taken_ts"))
            right_date = " · ".join(p for p in (item.get("weekday"), age_str) if p)
            right_date_w = draw_text_right(right_date, 452, 772, 13, "Carlito", theme["muted"], 132, alpha=0.85) if right_date else 0.0
            time_date = " · ".join(p for p in (item.get("time"), item.get("date")) if p) or item.get("line1") or "--"
            draw_text(time_date, 28, 773, 20.5, "Metropolis", theme["text"], max(180.0, 424.0 - right_date_w - 12.0), bold=True)

            res_w = draw_text_right(item.get("resolution") or "", 452, 800, 12.5, "Carlito", theme["muted"], 112, alpha=0.82) if item.get("resolution") else 0.0
            loc_text = item.get("location") or "Location unavailable"
            draw_text(loc_text, 28, 801, 17.5, "Metropolis", theme["text"], max(180.0, 424.0 - res_w - 12.0), bold=True, alpha=1.0 if item.get("location") else 0.65)

            draw.line((sx(28), sx(818), sx(452), sx(818)), fill=_hex_rgba(theme["text"], 0.16), width=max(1, round(sx(1.0))))

            size_w = draw_text_right(item.get("file_size") or "", 452, 845, 12.5, "Carlito", theme["muted"], 78, alpha=0.82) if item.get("file_size") else 0.0
            dev_specs = " · ".join(p for p in (item.get("device"), item.get("specs") or item.get("line3")) if p) or "--"
            draw_text(dev_specs, 28, 845, 13, "Carlito", theme["muted"], max(200.0, 424.0 - size_w - 12.0))
        else:
            draw_text("Waiting for iCloud Gallery...", 28, 786, 17, "Carlito", theme["muted"], 424)

        # ROW 6: Minimalist 2-Button Control Bar Labels
        draw_button(BTN_NEXT, "Next Photo", "next", active=True, highlighted=False)
        if has_audible_media is None:
            can_play_audio = bool(is_video and not is_boomerang and (item.get("has_audio", True) if item else True))
        else:
            can_play_audio = bool(has_audible_media)
        audio_label = ("Sound Off" if video_muted else "Sound On") if can_play_audio else "No Audible Media"
        draw_button(BTN_AUDIO, audio_label, "audio", active=can_play_audio, highlighted=can_play_audio and not video_muted)

        return img.resize((max(64, width), max(64, height)), Image.Resampling.LANCZOS)

    def render_premultiplied_rgba(self, width: int, height: int, **kwargs) -> bytes:
        img = self.render_image(width, height, **kwargs)
        return _premultiply_rgba_bytes(img)
