#!/usr/bin/env python3
"""LuminaDesk Canonical Color Pipeline, Video Timing, Weather & Alert Shared Spec.

Single Source of Truth (SSoT) imported by BOTH Windows (core/*_win.py) and
Linux (platforms/linux/core/*_linux.py) to guarantee strict adherence to
docs/hdr-sdr-spec.md with zero duplicated filter strings or translation tables.
"""
from __future__ import annotations

import math
import re

# ---------------------------------------------------------------------------
# Canonical HDR -> SDR Video Color Pipeline Constants (see docs/hdr-sdr-spec.md)
# ---------------------------------------------------------------------------
HDR_TRANSFER_FUNCTIONS = ("arib-std-b67", "smpte2084")
HDR_TO_SDR_NPL = 130
HDR_TO_SDR_TONEMAP = "hable"
HDR_TO_SDR_DESAT = 0
HDR_TO_SDR_OUTPUT_TRC = "iec61966-2-1"


def is_hdr_transfer(transfer: str | None) -> bool:
    """Return True if the video stream color_transfer represents HDR (HLG or PQ)."""
    return str(transfer or "").strip().lower() in HDR_TRANSFER_FUNCTIONS


def build_hdr_to_sdr_tonemap_vf(output_pix_fmt: str = "rgba") -> str:
    """Build the canonical FFmpeg HDR (HLG/PQ BT.2020) -> full-range sRGB SDR filter chain."""
    return (
        f"zscale=t=linear:npl={HDR_TO_SDR_NPL},"
        "format=gbrpf32le,"
        f"zscale=p=bt709,tonemap=tonemap={HDR_TO_SDR_TONEMAP}:desat={HDR_TO_SDR_DESAT},"
        f"zscale=t={HDR_TO_SDR_OUTPUT_TRC}:m=gbr:r=pc,"
        f"format={output_pix_fmt}"
    )


def transfer_to_shader_mode(transfer: str | None) -> int:
    """Map FFprobe/video color_transfer string to shader transfer_mode (0=SDR, 1=HLG, 2=PQ)."""
    tr = str(transfer or "").strip().lower()
    if tr == "arib-std-b67":
        return 1
    if tr == "smpte2084":
        return 2
    return 0


def build_boomerang_sequence(n_frames: int) -> list[int]:
    """Build seamless IG-style ping-pong frame index cycle without repeating turnaround endpoints.

    Example: n=4 -> [0, 1, 2, 3, 2, 1] (loops seamlessly back to 0).
    """
    n = int(n_frames)
    if n <= 0:
        return []
    if n == 1:
        return [0]
    if n == 2:
        return [0, 1]
    return list(range(n)) + list(range(n - 2, 0, -1))


def compute_video_loop_dim(
    elapsed_sec: float,
    duration_sec: float,
    fade_out: float = 0.5,
    fade_in: float = 0.4,
    min_brightness: float = 0.28,
) -> float:
    """Compute Apple-style smooth brightness cushion at the loop boundary of a normal video.

    Dims smoothly over the last `fade_out` seconds (0.5s) down to `min_brightness`,
    then eases back to 1.0 over the first `fade_in` seconds (0.4s) of each subsequent loop.
    """
    if duration_sec <= max(1.6, fade_out + fade_in + 0.4) or elapsed_sec < 0.0:
        return 1.0
    pos = elapsed_sec % duration_sec
    loop_idx = int(elapsed_sec // duration_sec)
    if pos >= duration_sec - fade_out:
        u = max(0.0, min(1.0, (pos - (duration_sec - fade_out)) / max(0.05, fade_out)))
        e = u * u * (3.0 - 2.0 * u)
        return 1.0 - (1.0 - min_brightness) * e
    if loop_idx >= 1 and pos < fade_in:
        u = max(0.0, min(1.0, pos / max(0.05, fade_in)))
        e = u * u * (3.0 - 2.0 * u)
        return min_brightness + (1.0 - min_brightness) * e
    return 1.0


# ---------------------------------------------------------------------------
# Basic Numeric / Text Utilities & Alert Hysteresis State Machine
# ---------------------------------------------------------------------------

def number(value):
    try:
        if isinstance(value, bool):
            return None
        n = float(value)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError):
        return None


def clean_text(value, limit: int = 512) -> str:
    if not isinstance(value, str):
        return ""
    return re.sub(r"[\x00-\x1f\x7f]", " ", value).strip()[:limit]


def normalize_interface_name(name: str) -> str:
    s = (name or "").strip()
    if not s:
        return "--"
    replacements = (
        ("乙太網路", "Ethernet"),
        ("區域連線", "LAN"),
        ("無線網路", "Wi-Fi"),
        ("藍牙網路連線", "Bluetooth"),
    )
    for zh, en in replacements:
        if zh in s:
            s = s.replace(zh, en)
    if any(ord(c) > 127 for c in s):
        s = re.sub(r"[^\x20-\x7E]+", "", s).strip() or "Network"
    return s


class AlertState:
    def __init__(self, cfg: dict):
        self.s = dict(
            warning=float(cfg.get("warning", 80)),
            critical=float(cfg.get("critical", 95)),
            hold_seconds=float(cfg.get("hold_seconds", 3)),
            hysteresis=float(cfg.get("hysteresis", 3)),
        )
        self.level = 0
        self.pending = 0
        self.since = 0.0

    def update(self, value, now: float) -> str:
        v = number(value)
        if v is None:
            self.level = 0
            self.pending = 0
            return "unknown"
        warn = self.s["warning"]
        crit = self.s["critical"]
        hyst = self.s["hysteresis"]
        if v >= crit:
            target = 2
        elif self.level == 2 and v >= crit - hyst:
            target = 2
        elif v >= warn:
            target = 1
        elif self.level >= 1 and v >= warn - hyst:
            target = 1
        else:
            target = 0

        if target == self.level:
            self.pending = target
            self.since = now
        elif target < self.level:
            self.level = target
            self.pending = target
            self.since = now
        else:
            if target != self.pending:
                self.pending = target
                self.since = now
            if now - self.since >= self.s["hold_seconds"]:
                self.level = target
        return ("normal", "warning", "critical")[self.level]


# ---------------------------------------------------------------------------
# Weather Code Tables & Taiwan CWA -> English Translation
# ---------------------------------------------------------------------------

WEATHER_CODES = {
    0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Fog", 48: "Rime fog", 51: "Light drizzle", 53: "Drizzle", 55: "Dense drizzle",
    56: "Freezing drizzle", 57: "Dense freezing drizzle", 61: "Light rain", 63: "Rain",
    65: "Heavy rain", 66: "Freezing rain", 67: "Heavy freezing rain", 71: "Light snow",
    73: "Snow", 75: "Heavy snow", 77: "Snow grains", 80: "Light showers", 81: "Showers",
    82: "Heavy showers", 85: "Snow showers", 86: "Heavy snow showers",
    95: "Thunderstorm", 96: "Thunderstorm with hail", 99: "Heavy thunderstorm with hail",
}

CWA_WX_CODE_EN = {
    "01": "Clear",
    "02": "Mostly Clear",
    "03": "Partly Clear",
    "04": "Partly Cloudy",
    "05": "Mostly Cloudy",
    "06": "Mostly Cloudy",
    "07": "Cloudy",
    "08": "Partly Cloudy, Brief Rain",
    "09": "Mostly Cloudy, Brief Rain",
    "10": "Cloudy, Brief Rain",
    "11": "Rain",
    "12": "Cloudy, Rain",
    "13": "Partly Cloudy, Brief Rain",
    "14": "Cloudy, Rain",
    "15": "Partly Cloudy, Thundershowers",
    "16": "Mostly Cloudy, Thundershowers",
    "17": "Cloudy, Thundershowers",
    "18": "Thundershowers",
    "19": "Clear, Brief Showers",
    "20": "Partly Cloudy, Brief Showers",
    "21": "Clear, Thundershowers",
    "22": "Partly Cloudy, Thundershowers",
    "23": "Rain and Snow",
    "24": "Clear, Fog",
    "25": "Mostly Clear, Fog",
    "26": "Partly Clear, Fog",
    "27": "Partly Cloudy, Fog",
    "28": "Cloudy, Fog",
    "29": "Partly Cloudy, Brief Rain",
    "30": "Cloudy, Brief Rain",
    "31": "Partly Cloudy, Fog & Rain",
    "32": "Cloudy, Fog & Rain",
    "33": "Partly Cloudy, Thundershowers",
    "34": "Cloudy, Thundershowers",
    "35": "Partly Cloudy, Fog & Thunder",
    "36": "Cloudy, Fog & Thunder",
    "37": "Fog, Rain",
    "38": "Fog, Brief Rain",
    "39": "Fog, Rain",
    "41": "Fog, Thundershowers",
    "42": "Snow",
}

CWA_EXACT_EN = {
    "晴": "Clear",
    "晴天": "Clear",
    "晴時多雲": "Mostly Clear",
    "多雲時晴": "Partly Clear",
    "多雲": "Partly Cloudy",
    "多雲時陰": "Mostly Cloudy",
    "陰時多雲": "Mostly Cloudy",
    "陰": "Cloudy",
    "陰天": "Cloudy",
    "晴有霧": "Clear, Fog",
    "晴有靄": "Clear, Mist",
    "晴有霾": "Clear, Haze",
    "晴有陣雨": "Clear, Showers",
    "多雲有霧": "Partly Cloudy, Fog",
    "多雲有靄": "Partly Cloudy, Mist",
    "多雲有霾": "Partly Cloudy, Haze",
    "多雲有雨": "Partly Cloudy, Rain",
    "多雲有陣雨": "Partly Cloudy, Showers",
    "多雲短暫雨": "Partly Cloudy, Brief Rain",
    "多雲短暫陣雨": "Partly Cloudy, Brief Showers",
    "多雲有雷雨": "Partly Cloudy, Thunderstorm",
    "多雲有雷陣雨": "Partly Cloudy, Thundershowers",
    "多雲陣雨或雷雨": "Partly Cloudy, Thundershowers",
    "陰有霧": "Cloudy, Fog",
    "陰有靄": "Cloudy, Mist",
    "陰有霾": "Cloudy, Haze",
    "陰有雨": "Cloudy, Rain",
    "陰雨": "Cloudy, Rain",
    "陰短暫雨": "Cloudy, Brief Rain",
    "陰有短暫雨": "Cloudy, Brief Rain",
    "陰有陣雨": "Cloudy, Showers",
    "陰有大雨": "Cloudy, Heavy Rain",
    "陰有豪雨": "Cloudy, Torrential Rain",
    "陰有毛毛雨": "Cloudy, Drizzle",
    "陰有雷雨": "Cloudy, Thunderstorm",
    "陰有雷陣雨": "Cloudy, Thundershowers",
    "雨": "Rain",
    "有雨": "Rain",
    "雨天": "Rain",
    "陣雨": "Showers",
    "大雨": "Heavy Rain",
    "豪雨": "Torrential Rain",
    "毛毛雨": "Drizzle",
    "雷雨": "Thunderstorm",
    "雷陣雨": "Thundershowers",
    "霧": "Fog",
    "靄": "Mist",
    "霾": "Haze",
    "雪": "Snow",
}

_CWA_SKY_PREFIXES = (
    ("晴時多雲", "Mostly Clear"),
    ("多雲時晴", "Partly Clear"),
    ("多雲時陰", "Mostly Cloudy"),
    ("陰時多雲", "Mostly Cloudy"),
    ("晴", "Clear"),
    ("多雲", "Partly Cloudy"),
    ("陰", "Cloudy"),
)

_CWA_PHENOMENA = (
    ("大雷雨", "Heavy Thunderstorm"),
    ("雷陣雨", "Thundershowers"),
    ("雷雨", "Thunderstorm"),
    ("大豪雨", "Torrential Rain"),
    ("豪雨", "Torrential Rain"),
    ("大雨", "Heavy Rain"),
    ("毛毛雨", "Drizzle"),
    ("短暫陣雨", "Brief Showers"),
    ("短暫雨", "Brief Rain"),
    ("陣雨雪", "Rain & Snow"),
    ("雨雪", "Rain & Snow"),
    ("陣雨", "Showers"),
    ("雨", "Rain"),
    ("冰雹", "Hail"),
    ("雪", "Snow"),
    ("霧", "Fog"),
    ("靄", "Mist"),
    ("霾", "Haze"),
    ("強陣風", "Gusty Wind"),
    ("閃電", "Lightning"),
    ("雷聲", "Thunder"),
)


def _is_ascii_text(text: str) -> bool:
    return bool(text) and all(32 <= ord(ch) <= 126 for ch in text)


def translate_cwa_weather(raw_zh: str, wx_code: str | None = None, om_fallback: str = "") -> str:
    """Translate Taiwan CWA Chinese weather observation/forecast text into clean English."""
    s = clean_text(raw_zh or "", limit=128).replace("　", " ").strip()
    if s in ("-99", "-998", "--"):
        s = ""
    if s and _is_ascii_text(s):
        return s

    if s in CWA_EXACT_EN:
        return CWA_EXACT_EN[s]

    if s:
        sky = ""
        rest = s
        for zh_sky, en_sky in _CWA_SKY_PREFIXES:
            if rest.startswith(zh_sky):
                sky = en_sky
                rest = rest[len(zh_sky):]
                break
        phenoms: list[str] = []
        scan = rest
        for zh_p, en_p in _CWA_PHENOMENA:
            if zh_p in scan:
                if en_p not in phenoms:
                    phenoms.append(en_p)
                scan = scan.replace(zh_p, "")
        if sky and phenoms:
            return f"{sky}, {' & '.join(phenoms[:2])}"
        if sky and not any(ord(c) > 127 for c in scan.replace("天", "").replace("有", "").strip()):
            return sky
        if phenoms:
            return " & ".join(phenoms[:2])
        if sky:
            return sky

    if wx_code:
        code_norm = str(wx_code).strip().zfill(2)
        if code_norm in CWA_WX_CODE_EN:
            return CWA_WX_CODE_EN[code_norm]

    fb = clean_text(om_fallback or "", limit=64)
    if fb and _is_ascii_text(fb):
        return fb
    return "Fair"


def wind_direction(value) -> str:
    angle = number(value)
    if angle is None:
        return "--"
    return ("N", "NE", "E", "SE", "S", "SW", "W", "NW")[int((angle % 360 + 22.5) // 45) % 8]
