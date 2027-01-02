#!/usr/bin/env python3
"""LuminaDesk v2.0 Widget Runtime, Built-in Widget Pack & Isolated Background Scheduler.

Implements docs/specs/v2-modular-widgets.md §6.2–§6.4, §7, §9, and §11:
- Built-in Widget Pack (6 widgets: clock, weather, system_telemetry, network, now_playing, photo_info)
  all emitting canonical Track A widget_output.json.
- Isolated HTTP source (urllib.request + ${secret:KEY} injection + simple JSONPath mapping).
- Isolated Command source (subprocess argv array, shell=False, locked cwd, hard timeout).
- WidgetScheduler: background ThreadPoolExecutor with per-widget refresh pacing, exponential
  backoff on failure, secret log redaction, and graceful error-card fallback so a failing widget
  never blocks the main render loop or Photo Wall.
"""
from __future__ import annotations

from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
import copy
import datetime as dt
import json
import math
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from typing import Any, Callable
import urllib.error
import urllib.request

from widget_schema import (
    load_secrets,
    redact_secrets,
    resolve_secrets_in_obj,
    validate_widget_manifest,
    validate_widget_output,
)
from workspace_paths import (
    ENGINE_VERSION,
    SCHEMA_VERSION,
    detect_os_name,
    read_json,
)

# ---------------------------------------------------------------------------
# Built-in Widget Manifests (Spec §7)
# ---------------------------------------------------------------------------

BUILTIN_MANIFESTS: dict[str, dict[str, Any]] = {
    "builtin.clock": {
        "schema_version": SCHEMA_VERSION,
        "id": "builtin.clock",
        "name": "Clock & Date",
        "version": ENGINE_VERSION,
        "author": "LuminaDesk",
        "min_engine_version": "2.0.0",
        "platforms": ["windows", "macos", "linux"],
        "supported_sizes": ["small", "medium"],
        "render_mode": "declarative",
        "refresh_seconds": 1,
        "timeout_seconds": 5,
        "source": {"type": "builtin", "stream": "clock"},
    },
    "builtin.weather": {
        "schema_version": SCHEMA_VERSION,
        "id": "builtin.weather",
        "name": "Weather & Air Quality",
        "version": ENGINE_VERSION,
        "author": "LuminaDesk",
        "min_engine_version": "2.0.0",
        "platforms": ["windows", "macos", "linux"],
        "supported_sizes": ["small", "medium"],
        "render_mode": "declarative",
        "refresh_seconds": 60,
        "timeout_seconds": 5,
        "source": {"type": "builtin", "stream": "weather"},
    },
    "builtin.system_telemetry": {
        "schema_version": SCHEMA_VERSION,
        "id": "builtin.system_telemetry",
        "name": "System Telemetry",
        "version": ENGINE_VERSION,
        "author": "LuminaDesk",
        "min_engine_version": "2.0.0",
        "platforms": ["windows", "macos", "linux"],
        "supported_sizes": ["small", "medium", "large"],
        "render_mode": "declarative",
        "refresh_seconds": 2,
        "timeout_seconds": 5,
        "source": {"type": "builtin", "stream": "telemetry"},
    },
    "builtin.network": {
        "schema_version": SCHEMA_VERSION,
        "id": "builtin.network",
        "name": "Network Throughput",
        "version": ENGINE_VERSION,
        "author": "LuminaDesk",
        "min_engine_version": "2.0.0",
        "platforms": ["windows", "macos", "linux"],
        "supported_sizes": ["small", "medium"],
        "render_mode": "declarative",
        "refresh_seconds": 2,
        "timeout_seconds": 5,
        "source": {"type": "builtin", "stream": "network"},
    },
    "builtin.now_playing": {
        "schema_version": SCHEMA_VERSION,
        "id": "builtin.now_playing",
        "name": "Now Playing",
        "version": ENGINE_VERSION,
        "author": "LuminaDesk",
        "min_engine_version": "2.0.0",
        "platforms": ["windows", "macos", "linux"],
        "supported_sizes": ["medium"],
        "render_mode": "declarative",
        "refresh_seconds": 2,
        "timeout_seconds": 5,
        "source": {"type": "builtin", "stream": "now_playing"},
    },
    "builtin.photo_info": {
        "schema_version": SCHEMA_VERSION,
        "id": "builtin.photo_info",
        "name": "Photo Info & Controls",
        "version": ENGINE_VERSION,
        "author": "LuminaDesk",
        "min_engine_version": "2.0.0",
        "platforms": ["windows", "macos", "linux"],
        "supported_sizes": ["medium", "large"],
        "render_mode": "declarative",
        "refresh_seconds": 2,
        "timeout_seconds": 5,
        "source": {"type": "builtin", "stream": "photo_focus"},
    },
}


# ---------------------------------------------------------------------------
# Formatting Helpers
# ---------------------------------------------------------------------------

def _fmt_num(val: Any, prec: int = 1) -> str:
    if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val):
        return f"{val:.{prec}f}"
    return "--"


def _fmt_pct_ratio(val: Any) -> float | None:
    if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val):
        return max(0.0, min(1.0, float(val) / 100.0))
    return None


def _fmt_gib(val: Any) -> str:
    if isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0:
        return f"{val / 1073741824.0:.1f}"
    return "--"


def _fmt_speed(val: Any) -> str:
    if not isinstance(val, (int, float)) or isinstance(val, bool) or not math.isfinite(val):
        return "--"
    v = max(0.0, float(val))
    if v >= 1073741824:
        return f"{v / 1073741824.0:.1f} GiB/s"
    if v >= 1048576:
        return f"{v / 1048576.0:.1f} MiB/s"
    if v >= 1024:
        return f"{v / 1024.0:.1f} KiB/s"
    return f"{v:.0f} B/s"


def _alert_to_tone(level: str | None) -> str:
    if level in ("warning", "critical"):
        return level
    return "normal"


def _norm_hex(val: Any, fallback: str) -> str:
    s = str(val or fallback).strip().lstrip("#")
    if len(s) == 6 and all(c in "0123456789abcdefABCDEF" for c in s):
        return "#" + s.upper()
    return "#" + fallback.lstrip("#").upper()


def build_design_token_env(
    card_meta: dict[str, Any] | None = None,
    theme: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Build read-only LUMINADESK_* design token env vars for Track B command widgets (DESIGN.md §5)."""
    cm = card_meta if isinstance(card_meta, dict) else {}
    th = theme if isinstance(theme, dict) else {}
    scale = float(cm.get("scale") or 1.0)
    w_px = int(cm.get("w") or round(360 * scale))
    h_px = int(cm.get("h") or round(180 * scale))
    corner_px = int(cm.get("corner_radius_px") or round(22 * scale))
    safe_pad = max(14, int(round(18 * scale)))
    mode = "light" if str(th.get("mode", "dark")).lower() == "light" else "dark"
    return {
        "LUMINADESK_CARD_W": str(max(48, w_px)),
        "LUMINADESK_CARD_H": str(max(48, h_px)),
        "LUMINADESK_SCALE": f"{scale:.3f}".rstrip("0").rstrip("."),
        "LUMINADESK_CORNER_RADIUS": str(max(8, corner_px)),
        "LUMINADESK_SAFE_PAD": str(safe_pad),
        "LUMINADESK_THEME_MODE": mode,
        "LUMINADESK_COLOR_TEXT": _norm_hex(th.get("text"), "FFFFFF" if mode == "dark" else "1A202C"),
        "LUMINADESK_COLOR_MUTED": _norm_hex(th.get("muted"), "CFD7DD" if mode == "dark" else "4A5568"),
        "LUMINADESK_COLOR_ACCENT": _norm_hex(th.get("accent"), "FF83AB"),
        "LUMINADESK_COLOR_WARNING": _norm_hex(th.get("warning"), "FFCF70"),
        "LUMINADESK_COLOR_CRITICAL": _norm_hex(th.get("critical"), "FF667D"),
    }


def make_error_output(title: str, message: str, *, updated_at: float | None = None) -> dict[str, Any]:
    """Return a valid, calm, non-blaming fallback card when a widget cannot refresh."""
    return {
        "schema_version": SCHEMA_VERSION,
        "render_mode": "declarative",
        "updated_at": round(time.time() if updated_at is None else updated_at, 3),
        "status": "error",
        "header": {
            "title": str(title or "WIDGET").upper()[:32],
            "badge": {"text": "WAITING", "tone": "muted"},
        },
        "blocks": [
            {
                "type": "text_block",
                "title": "Quietly paused",
                "body": str(message or "Waiting for fresh data; will retry shortly.")[:240],
                "tone": "muted",
            }
        ],
    }


# ---------------------------------------------------------------------------
# Built-in Widget Adapters (Spec §7 + docs/DESIGN.md Safety Rails)
# ---------------------------------------------------------------------------

def render_builtin_clock(
    *,
    now_ts: float | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ts = time.time() if now_ts is None else float(now_ts)
    cfg = config if isinstance(config, dict) else {}
    use_12h = bool(cfg.get("hour_12", False))
    now_dt = dt.datetime.fromtimestamp(ts)
    time_str = now_dt.strftime("%I:%M").lstrip("0") if use_12h else now_dt.strftime("%H:%M")
    ampm = now_dt.strftime("%p") if use_12h else ""
    date_str = now_dt.strftime("%a, %b %d")

    # Omit redundant "CLOCK" header and year line so time speaks cleanly on Liquid Glass.
    item: dict[str, Any] = {"label": date_str, "value": time_str, "tone": "normal"}
    if ampm:
        item["sub"] = ampm

    return {
        "schema_version": SCHEMA_VERSION,
        "render_mode": "declarative",
        "updated_at": round(ts, 3),
        "status": "ok",
        "blocks": [
            {
                "type": "metric_row",
                "items": [item],
            }
        ],
    }


def render_builtin_weather(
    state: dict[str, Any] | None,
    *,
    now_ts: float | None = None,
) -> dict[str, Any]:
    ts = time.time() if now_ts is None else float(now_ts)
    wx = (state or {}).get("weather") or {}
    temp = wx.get("temperature")
    feels = wx.get("feels")
    humidity = wx.get("humidity")
    aqi = wx.get("aqi")
    pm25 = wx.get("pm25")
    desc = str(wx.get("description") or wx.get("condition") or "Checking weather")

    temp_str = f"{_fmt_num(temp, 1)}°C" if temp is not None else "--°C"
    sub_parts = []
    if feels is not None:
        sub_parts.append(f"Feels {_fmt_num(feels, 0)}°")
    if humidity is not None:
        sub_parts.append(f"{_fmt_num(humidity, 0)}%")
    sub_text = " · ".join(sub_parts) if sub_parts else ("Checking local forecast" if temp is None else desc)

    rows: list[dict[str, Any]] = []
    if aqi is not None:
        aqi_tone = "critical" if float(aqi) >= 150 else ("warning" if float(aqi) >= 100 else "normal")
        rows.append({"key": "AQI", "value": _fmt_num(aqi, 0), "tone": aqi_tone})
    if pm25 is not None:
        rows.append({"key": "PM2.5", "value": f"{_fmt_num(pm25, 1)} ug/m3", "tone": "normal"})

    blocks: list[dict[str, Any]] = [
        {
            "type": "metric_row",
            "items": [{"label": desc[:24], "value": temp_str, "sub": sub_text, "tone": "normal"}],
        }
    ]
    if rows:
        blocks.append({"type": "key_value_list", "rows": rows[:6]})

    return {
        "schema_version": SCHEMA_VERSION,
        "render_mode": "declarative",
        "updated_at": round(ts, 3),
        "status": "ok" if temp is not None else "stale",
        "header": {"title": "WEATHER"},
        "blocks": blocks,
    }


def render_builtin_system_telemetry(
    state: dict[str, Any] | None,
    *,
    size: str = "large",
    os_name: str | None = None,
    now_ts: float | None = None,
    cpu_history: list[float] | None = None,
) -> dict[str, Any]:
    ts = time.time() if now_ts is None else float(now_ts)
    target_os = detect_os_name(os_name) if os_name else detect_os_name()
    st = state or {}
    alerts = st.get("alerts") or {}
    cpu = st.get("cpu")
    ram = st.get("ram") or {}
    gpu = st.get("gpu") or {}
    temp = st.get("temperature") or {}

    cpu_tone = _alert_to_tone(alerts.get("cpu"))
    ram_tone = _alert_to_tone(alerts.get("ram"))
    temp_tone = _alert_to_tone(alerts.get("temperature"))

    worst_tone = "normal"
    for t in (cpu_tone, ram_tone, temp_tone):
        if t == "critical":
            worst_tone = "critical"
            break
        if t == "warning":
            worst_tone = "warning"

    if temp.get("celsius") is not None:
        cpu_sub = f"{_fmt_num(temp.get('celsius'), 0)}°C"
    elif temp.get("clock_ghz") is not None:
        cpu_sub = f"{_fmt_num(temp.get('clock_ghz'), 2)} GHz"
    else:
        cpu_sub = "--"

    ram_pct = ram.get("percent")
    ram_sub = f"{_fmt_gib(ram.get('used'))} / {_fmt_gib(ram.get('total'))} GB"
    if target_os == "macos" and ram.get("pressure_level"):
        ram_sub = f"Pressure: {ram['pressure_level']}"

    cpu_item: dict[str, Any] = {
        "label": "CPU",
        "value": f"{_fmt_num(cpu, 0)}%" if cpu is not None else "--%",
        "sub": cpu_sub,
        "tone": cpu_tone,
    }
    cpu_prog = _fmt_pct_ratio(cpu)
    if cpu_prog is not None:
        cpu_item["progress"] = cpu_prog

    ram_item: dict[str, Any] = {
        "label": "RAM",
        "value": f"{_fmt_num(ram_pct, 0)}%" if ram_pct is not None else "--%",
        "sub": ram_sub,
        "tone": ram_tone,
    }
    ram_prog = _fmt_pct_ratio(ram_pct)
    if ram_prog is not None:
        ram_item["progress"] = ram_prog

    blocks: list[dict[str, Any]] = [
        {"type": "metric_row", "items": [cpu_item] if size == "small" else [cpu_item, ram_item]}
    ]

    if size != "small":
        rows: list[dict[str, Any]] = []
        gpu_pct = gpu.get("percent")
        gpu_temp = gpu.get("celsius")
        gpu_val = f"{_fmt_num(gpu_pct, 0)}%" if gpu_pct is not None else "--"
        if gpu_temp is not None:
            gpu_val = f"{gpu_val} · {_fmt_num(gpu_temp, 0)}°C"
        rows.append({"key": "GPU", "value": gpu_val, "tone": "normal"})

        if target_os == "macos":
            bat = st.get("battery") or {}
            if bat.get("present"):
                rows.append({"key": "BATTERY", "value": f"{_fmt_num(bat.get('percent'), 0)}%", "tone": "normal"})
            if temp.get("system_power_w") is not None:
                rows.append({"key": "POWER", "value": f"{_fmt_num(temp.get('system_power_w'), 1)} W", "tone": "normal"})
        else:
            vram_pct = gpu.get("vram_percent")
            if vram_pct is not None:
                rows.append({
                    "key": "VRAM",
                    "value": f"{_fmt_gib(gpu.get('vram_used'))} / {_fmt_gib(gpu.get('vram_total'))} GB",
                    "tone": "normal",
                })
        blocks.append({"type": "key_value_list", "rows": rows[:6]})

    # Large (2x2) cards include a quiet 60s CPU trend ribbon to balance vertical whitespace.
    if size in ("large", "extraLarge"):
        hist = [float(v) for v in (cpu_history or []) if isinstance(v, (int, float))]
        if len(hist) < 2 and isinstance(cpu, (int, float)):
            c_val = max(0.0, min(100.0, float(cpu)))
            hist = [c_val, c_val]
        if hist:
            blocks.append({
                "type": "sparkline",
                "label": "CPU Trend",
                "values": hist[-48:],
                "tone": cpu_tone if cpu_tone != "normal" else "accent",
            })

    # Quiet Signal Discipline: omit badge when nominal; raise only on HIGH / CRITICAL.
    header: dict[str, Any] = {"title": "SYSTEM"}
    if worst_tone == "critical":
        header["badge"] = {"text": "CRITICAL", "tone": "critical"}
    elif worst_tone == "warning":
        header["badge"] = {"text": "HIGH", "tone": "warning"}

    return {
        "schema_version": SCHEMA_VERSION,
        "render_mode": "declarative",
        "updated_at": round(ts, 3),
        "status": "ok" if st else "loading",
        "header": header,
        "blocks": blocks,
    }


def render_builtin_network(
    state: dict[str, Any] | None,
    *,
    now_ts: float | None = None,
) -> dict[str, Any]:
    ts = time.time() if now_ts is None else float(now_ts)
    net = (state or {}).get("network") or {}
    iface = str(net.get("interface") or "Network")
    up = bool(net.get("up", False))
    rx = _fmt_speed(net.get("rx"))
    tx = _fmt_speed(net.get("tx"))

    header: dict[str, Any] = {"title": iface[:20].upper()}
    if not up and net:
        header["badge"] = {"text": "OFFLINE", "tone": "muted"}

    return {
        "schema_version": SCHEMA_VERSION,
        "render_mode": "declarative",
        "updated_at": round(ts, 3),
        "status": "ok" if net else "loading",
        "header": header,
        "blocks": [
            {
                "type": "metric_row",
                "items": [
                    {"label": "DOWN", "value": rx, "tone": "normal"},
                    {"label": "UP", "value": tx, "tone": "muted"},
                ],
            }
        ],
    }


def render_builtin_now_playing(
    music: dict[str, Any] | None,
    *,
    now_ts: float | None = None,
) -> dict[str, Any]:
    ts = time.time() if now_ts is None else float(now_ts)
    m = music or {}
    title = str(m.get("title") or "").strip()
    artist = str(m.get("artist") or "").strip()
    playing = bool(m.get("playing", False))

    header: dict[str, Any] = {"title": "NOW PLAYING"}
    if playing:
        header["badge"] = {"text": "PLAYING", "tone": "accent"}
    elif title:
        header["badge"] = {"text": "PAUSED", "tone": "muted"}

    return {
        "schema_version": SCHEMA_VERSION,
        "render_mode": "declarative",
        "updated_at": round(ts, 3),
        "status": "ok",
        "header": header,
        "blocks": [
            {
                "type": "text_block",
                "title": title or "Quiet right now",
                "body": artist or "Music appears here when playing",
                "tone": "normal" if title else "muted",
            }
        ],
    }


def render_builtin_photo_info(
    photo_focus: dict[str, Any] | None,
    *,
    size: str = "medium",
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Render builtin.photo_info subscribing to photo_focus event stream.

    Strictly honors docs/hdr-sdr-spec.md §5: HDR badge appears ONLY when
    photo_focus['is_hdr_badge_visible'] is explicitly True.
    Context-aware buttons avoid false affordances when no audible video is playing.
    """
    ts = time.time() if now_ts is None else float(now_ts)
    pf = photo_focus or {}
    date_text = str(pf.get("date") or "Waiting for photos")
    rel_age = str(pf.get("relative_age") or "")
    location = str(pf.get("location") or "")
    camera = str(pf.get("camera") or "")
    is_hdr_visible = bool(pf.get("is_hdr_badge_visible") is True)
    is_video = bool(pf.get("is_video", False))
    has_audible = bool(pf.get("has_audible_media", False))
    is_muted = bool(pf.get("is_muted", True))
    is_paused = bool(pf.get("is_paused", False))
    video_state = str(pf.get("video_state") or "")
    media_quality = str(pf.get("media_quality") or "").lower()
    dl_progress = pf.get("download_progress")

    header: dict[str, Any] = {"title": "PHOTO"}
    if is_hdr_visible:
        header["badge"] = {"text": "HDR", "tone": "accent"}
    elif media_quality == "loading" and isinstance(dl_progress, (int, float)):
        header["badge"] = {"text": f"DL {int(round(dl_progress))}%", "tone": "muted"}
    elif media_quality in ("original", "cached", "stream", "loading"):
        header["badge"] = {"text": media_quality.upper(), "tone": "muted"}

    rows: list[dict[str, Any]] = []
    date_val = f"{date_text} ({rel_age})" if rel_age else date_text
    rows.append({"key": "DATE", "value": date_val, "tone": "normal"})
    if location:
        rows.append({"key": "PLACE", "value": location, "tone": "normal"})
    if camera and size == "large":
        rows.append({"key": "CAMERA", "value": camera, "tone": "muted"})

    buttons: list[dict[str, Any]] = [
        {"id": "next", "label": "Next Photo", "action": {"type": "core.photo_next"}},
    ]
    if is_video and video_state == "stream_ended":
        buttons.append({"id": "audio", "label": "Replay Video", "action": {"type": "core.photo_toggle_audio"}})
    elif is_video or has_audible:
        buttons.append({"id": "audio", "label": "Unmute" if is_muted else "Mute", "action": {"type": "core.photo_toggle_audio"}})
    else:
        buttons.append({"id": "pause", "label": "Resume" if is_paused else "Pause", "action": {"type": "core.photo_toggle_pause"}})

    blocks: list[dict[str, Any]] = [
        {"type": "key_value_list", "rows": rows[:6]},
        {"type": "action_row", "buttons": buttons},
    ]

    return {
        "schema_version": SCHEMA_VERSION,
        "render_mode": "declarative",
        "updated_at": round(ts, 3),
        "status": "ok" if pf else "loading",
        "header": header,
        "blocks": blocks,
    }


def render_builtin_library_health(
    health: dict[str, Any] | None,
    *,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Optional opt-in adapter for builtin 'library_health' stream (spec §4.4)."""
    ts = time.time() if now_ts is None else float(now_ts)
    h = health or {}
    severity = str(h.get("severity") or "ok").lower()
    tone = "warning" if severity == "warning" else ("accent" if severity == "info" else "normal")
    summary = str(h.get("summary") or "Library status unavailable")
    rows = [
        {"key": "LOCAL PHOTOS", "value": str(int(h.get("local_photos", 0))), "tone": "normal"},
        {"key": "LOCAL VIDEOS", "value": str(int(h.get("local_videos", 0))), "tone": "normal"},
        {"key": "PLACEHOLDERS", "value": str(int(h.get("cloud_placeholders", 0))), "tone": tone},
    ]
    return {
        "schema_version": SCHEMA_VERSION,
        "render_mode": "declarative",
        "updated_at": round(ts, 3),
        "status": "ok" if h else "loading",
        "header": {"title": "LIBRARY", "badge": {"text": severity.upper(), "tone": tone}},
        "blocks": [
            {"type": "text_block", "title": "Status", "body": summary[:160], "tone": tone},
            {"type": "key_value_list", "rows": rows},
        ],
    }


# ---------------------------------------------------------------------------
# Lightweight JSONPath Evaluator & HTTP / Command Executors
# ---------------------------------------------------------------------------

_SEGMENT_RE = re.compile(r"^([^\[\]]+)(?:\[(\d+)\])?$")


def evaluate_simple_jsonpath(payload: Any, expr: str) -> Any:
    """Evaluate safe subset of JSONPath ('$', '$.length', '$.a.b[0].c')."""
    if not isinstance(expr, str) or not expr.startswith("$"):
        return expr
    if expr == "$":
        return payload
    path = expr[1:]
    if path.startswith("."):
        path = path[1:]
    cur = payload
    for seg in path.split("."):
        if not seg:
            continue
        if seg == "length":
            if isinstance(cur, (list, dict, str)):
                cur = len(cur)
                continue
            return None
        m = _SEGMENT_RE.match(seg)
        if not m:
            return None
        key, idx_str = m.group(1), m.group(2)
        if isinstance(cur, dict) and key in cur:
            cur = cur[key]
        else:
            return None
        if idx_str is not None:
            idx = int(idx_str)
            if isinstance(cur, list) and 0 <= idx < len(cur):
                cur = cur[idx]
            else:
                return None
    return cur


def _default_http_fetcher(url: str, headers: dict[str, str], timeout_seconds: float) -> bytes:
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
        return resp.read(2 * 1024 * 1024)  # 2 MB cap on JSON response


def execute_http_source(
    manifest: dict[str, Any],
    *,
    secrets: dict[str, str] | None = None,
    fetcher: Callable[[str, dict[str, str], float], bytes] | None = None,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Execute an 'http' widget source with secret injection, redaction, and mapping."""
    sec = secrets or {}
    ts = time.time() if now_ts is None else float(now_ts)
    source = manifest.get("source") or {}
    timeout = float(manifest.get("timeout_seconds", 10))
    title = str(manifest.get("name") or manifest.get("id") or "HTTP")

    resolved_source, missing = resolve_secrets_in_obj(source, sec)
    if missing:
        return make_error_output(title, f"Missing secret(s) in secrets.json: {', '.join(missing)}", updated_at=ts)

    url = str(resolved_source.get("url") or "")
    headers = {str(k): str(v) for k, v in (resolved_source.get("headers") or {}).items()}
    http_fn = fetcher or _default_http_fetcher

    try:
        raw_bytes = http_fn(url, headers, timeout)
        payload = json.loads(raw_bytes.decode("utf-8"))
    except Exception as exc:
        safe_msg = redact_secrets(f"HTTP fetch failed: {exc}", sec)
        return make_error_output(title, safe_msg, updated_at=ts)

    # If the endpoint already returned a valid v2 widget_output document, pass through
    if isinstance(payload, dict) and payload.get("schema_version") == SCHEMA_VERSION and "render_mode" in payload:
        return payload

    mapping = resolved_source.get("mapping") or {}
    hdr_title = str(evaluate_simple_jsonpath(payload, mapping.get("title", title)) or title)
    primary_val = evaluate_simple_jsonpath(payload, mapping.get("primary_metric", "$"))
    subtitle = str(evaluate_simple_jsonpath(payload, mapping.get("subtitle", "")) or "")
    label = str(mapping.get("label") or hdr_title)

    return {
        "schema_version": SCHEMA_VERSION,
        "render_mode": "declarative",
        "updated_at": round(ts, 3),
        "status": "ok",
        "header": {"title": hdr_title[:28]},
        "blocks": [
            {
                "type": "metric_row",
                "items": [
                    {
                        "label": label[:24],
                        "value": str("--" if primary_val is None else primary_val)[:32],
                        "sub": subtitle[:48],
                        "tone": "normal",
                    }
                ],
            }
        ],
    }


def execute_command_source(
    manifest: dict[str, Any],
    *,
    widget_dir: Path,
    cache_dir: Path | None = None,
    secrets: dict[str, str] | None = None,
    design_tokens: dict[str, str] | None = None,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Execute a 'command' widget source safely (shell=False, locked cwd, hard timeout)."""
    sec = secrets or {}
    ts = time.time() if now_ts is None else float(now_ts)
    source = manifest.get("source") or {}
    timeout = float(manifest.get("timeout_seconds", 10))
    title = str(manifest.get("name") or manifest.get("id") or "COMMAND")

    resolved_source, missing = resolve_secrets_in_obj(source, sec)
    if missing:
        return make_error_output(title, f"Missing secret(s) in secrets.json: {', '.join(missing)}", updated_at=ts)

    argv = resolved_source.get("argv")
    if not isinstance(argv, list) or not argv:
        return make_error_output(title, "Invalid command argv.", updated_at=ts)

    env = os.environ.copy()
    env.update(build_design_token_env())
    if isinstance(design_tokens, dict):
        for k, v in design_tokens.items():
            if str(k).startswith("LUMINADESK_"):
                env[str(k)] = str(v)
    env["LUMINADESK_WIDGET_DIR"] = str(Path(widget_dir).resolve())
    if cache_dir is not None:
        env["LUMINADESK_CACHE_DIR"] = str(Path(cache_dir).resolve())

    try:
        proc = subprocess.run(
            argv,
            cwd=str(Path(widget_dir).resolve()),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            shell=False,
            env=env,
        )
    except subprocess.TimeoutExpired:
        return make_error_output(title, f"Command timed out after {timeout:.1f}s.", updated_at=ts)
    except Exception as exc:
        safe_msg = redact_secrets(f"Command failed to start: {exc}", sec)
        return make_error_output(title, safe_msg, updated_at=ts)

    if proc.returncode != 0:
        err_tail = redact_secrets((proc.stderr or proc.stdout or "").strip()[-180:], sec)
        return make_error_output(title, f"Command exited {proc.returncode}: {err_tail}", updated_at=ts)

    try:
        output = json.loads(proc.stdout)
    except ValueError as exc:
        safe_msg = redact_secrets(f"Invalid JSON on stdout: {exc}", sec)
        return make_error_output(title, safe_msg, updated_at=ts)

    check = validate_widget_output(output, widget_dir=widget_dir, cache_dir=cache_dir)
    if not check["ok"]:
        safe_msg = redact_secrets("; ".join(check["errors"][:2]), sec)
        return make_error_output(title, f"Output validation failed: {safe_msg}", updated_at=ts)
    return output


# ---------------------------------------------------------------------------
# Widget Discovery & Isolated Background Scheduler
# ---------------------------------------------------------------------------

def discover_widgets(workspace_dir: Path, *, current_os: str | None = None) -> dict[str, dict[str, Any]]:
    """Return registry mapping widget_id -> {manifest, widget_dir, is_builtin, validation}."""
    registry: dict[str, dict[str, Any]] = {}
    for wid, man in BUILTIN_MANIFESTS.items():
        registry[wid] = {
            "manifest": man,
            "widget_dir": None,
            "is_builtin": True,
            "validation": {"ok": True, "errors": [], "warnings": []},
        }

    widgets_root = Path(workspace_dir) / "widgets"
    if widgets_root.is_dir():
        for child in sorted(widgets_root.iterdir()):
            if not child.is_dir():
                continue
            man_path = child / "widget.json"
            if not man_path.is_file():
                continue
            man = read_json(man_path)
            val = validate_widget_manifest(man, widget_dir=child, current_os=current_os)
            wid = str(man.get("id")) if isinstance(man, dict) and man.get("id") else child.name
            registry[wid] = {
                "manifest": man,
                "widget_dir": child.resolve(),
                "is_builtin": False,
                "validation": val,
            }
    return registry


def run_widget_once(
    manifest: dict[str, Any],
    *,
    widget_dir: Path | None = None,
    cache_dir: Path | None = None,
    secrets: dict[str, str] | None = None,
    context: dict[str, Any] | None = None,
    size: str = "medium",
    instance_config: dict[str, Any] | None = None,
    os_name: str | None = None,
    http_fetcher: Callable[[str, dict[str, str], float], bytes] | None = None,
    design_tokens: dict[str, str] | None = None,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Execute one widget update synchronously and always return a schema-valid output."""
    ctx = context or {}
    source = manifest.get("source") or {}
    src_type = source.get("type")

    if src_type == "builtin":
        stream = source.get("stream")
        if stream == "clock":
            return render_builtin_clock(now_ts=now_ts, config=instance_config)
        if stream == "weather":
            return render_builtin_weather(ctx.get("state"), now_ts=now_ts)
        if stream == "telemetry":
            return render_builtin_system_telemetry(
                ctx.get("state"),
                size=size,
                os_name=os_name,
                now_ts=now_ts,
                cpu_history=ctx.get("cpu_history"),
            )
        if stream == "network":
            return render_builtin_network(ctx.get("state"), now_ts=now_ts)
        if stream == "now_playing":
            return render_builtin_now_playing(ctx.get("music"), now_ts=now_ts)
        if stream == "photo_focus":
            return render_builtin_photo_info(ctx.get("photo_focus"), size=size, now_ts=now_ts)
        if stream == "library_health":
            return render_builtin_library_health(ctx.get("library_health"), now_ts=now_ts)
        return make_error_output(str(manifest.get("id", "BUILTIN")), f"Unknown builtin stream '{stream}'.", updated_at=now_ts)

    if src_type == "http":
        return execute_http_source(manifest, secrets=secrets, fetcher=http_fetcher, now_ts=now_ts)

    if src_type == "command":
        if widget_dir is None:
            return make_error_output(str(manifest.get("id", "CMD")), "Command widget requires widget_dir.", updated_at=now_ts)
        return execute_command_source(
            manifest,
            widget_dir=widget_dir,
            cache_dir=cache_dir,
            secrets=secrets,
            design_tokens=design_tokens,
            now_ts=now_ts,
        )

    return make_error_output(str(manifest.get("id", "WIDGET")), f"Unsupported source type '{src_type}'.", updated_at=now_ts)


class WidgetScheduler:
    """Background isolated scheduler for active widget instances with exponential backoff."""

    def __init__(
        self,
        workspace_dir: Path,
        cache_dir: Path,
        *,
        max_workers: int = 4,
        os_name: str | None = None,
        http_fetcher: Callable[[str, dict[str, str], float], bytes] | None = None,
        max_backoff_seconds: float = 300.0,
    ) -> None:
        self.workspace_dir = Path(workspace_dir).resolve()
        self.cache_dir = Path(cache_dir).resolve()
        self.os_name = detect_os_name(os_name) if os_name else detect_os_name()
        self._http_fetcher = http_fetcher
        self._max_backoff = max_backoff_seconds
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="luminadesk-widget")
        self._lock = threading.Lock()
        self._registry = discover_widgets(self.workspace_dir, current_os=self.os_name)
        self._secrets = load_secrets(self.workspace_dir)
        self._instances: dict[str, dict[str, Any]] = {}
        self._outputs: dict[str, dict[str, Any]] = {}
        self._last_good: dict[str, dict[str, Any]] = {}
        self._cpu_history: deque[float] = deque(maxlen=48)
        self._next_due: dict[str, float] = {}
        self._failures: dict[str, int] = {}
        self._inflight: dict[str, Future] = {}

    def reload_registry(self) -> None:
        with self._lock:
            self._registry = discover_widgets(self.workspace_dir, current_os=self.os_name)
            self._secrets = load_secrets(self.workspace_dir)

    def register_instances(self, instances: list[dict[str, Any]]) -> None:
        """Set active widget instances (from solved layout)."""
        with self._lock:
            self._instances = {str(it["instance_id"]): dict(it) for it in instances}
            for inst_id in self._instances:
                self._next_due.setdefault(inst_id, 0.0)
                self._failures.setdefault(inst_id, 0)

    def request_refresh(self, instance_id: str) -> None:
        with self._lock:
            if instance_id in self._instances:
                self._next_due[instance_id] = 0.0

    def tick(self, context: dict[str, Any] | None = None, *, now: float | None = None) -> list[str]:
        """Dispatch due widget jobs without blocking; returns list of newly scheduled instance_ids."""
        now_t = time.monotonic() if now is None else float(now)
        scheduled: list[str] = []
        ctx_copy = dict(context or {})
        st_in = ctx_copy.get("state")
        if isinstance(st_in, dict) and isinstance(st_in.get("cpu"), (int, float)):
            cpu_val = max(0.0, min(100.0, float(st_in["cpu"])))
            with self._lock:
                self._cpu_history.append(cpu_val)
                if "cpu_history" not in ctx_copy:
                    ctx_copy["cpu_history"] = list(self._cpu_history)
        elif "cpu_history" not in ctx_copy:
            with self._lock:
                if self._cpu_history:
                    ctx_copy["cpu_history"] = list(self._cpu_history)

        card_tokens_map = ctx_copy.get("card_tokens") if isinstance(ctx_copy.get("card_tokens"), dict) else {}
        theme_ctx = ctx_copy.get("theme") if isinstance(ctx_copy.get("theme"), dict) else None

        with self._lock:
            # Harvest completed futures first
            done_ids = [iid for iid, fut in self._inflight.items() if fut.done()]
            for iid in done_ids:
                fut = self._inflight.pop(iid)
                inst = self._instances.get(iid)
                reg = self._registry.get(inst["widget_id"]) if inst else None
                base_refresh = float((reg["manifest"].get("refresh_seconds", 60)) if reg and isinstance(reg.get("manifest"), dict) else 60)
                try:
                    out = fut.result()
                except Exception as exc:
                    out = make_error_output(iid, redact_secrets(str(exc), self._secrets))
                if out.get("status") == "error":
                    self._failures[iid] = self._failures.get(iid, 0) + 1
                    delay = min(self._max_backoff, max(base_refresh, 5.0) * (2 ** (self._failures[iid] - 1)))
                    # Caring Degradation (DESIGN.md §4): keep last known good output as 'stale'
                    # on transient refresh errors instead of wiping the card into an error box.
                    prev_good = self._last_good.get(iid)
                    if prev_good is not None:
                        stale_out = copy.deepcopy(prev_good)
                        stale_out["status"] = "stale"
                        hdr = stale_out.get("header")
                        if isinstance(hdr, dict) and not hdr.get("badge"):
                            hdr["badge"] = {"text": "STALE", "tone": "muted"}
                        self._outputs[iid] = stale_out
                    else:
                        self._outputs[iid] = out
                else:
                    self._failures[iid] = 0
                    delay = max(1.0, base_refresh)
                    self._outputs[iid] = out
                    if out.get("status") == "ok":
                        self._last_good[iid] = copy.deepcopy(out)
                self._next_due[iid] = now_t + delay

            # Schedule any due instances not currently running
            for iid, inst in self._instances.items():
                if iid in self._inflight:
                    continue
                if now_t < self._next_due.get(iid, 0.0):
                    continue
                wid = inst["widget_id"]
                reg = self._registry.get(wid)
                if reg is None or not reg["validation"]["ok"]:
                    err_msg = f"Widget '{wid}' not found or invalid."
                    if reg and reg["validation"]["errors"]:
                        err_msg = reg["validation"]["errors"][0]
                    self._outputs[iid] = make_error_output(wid, err_msg)
                    self._failures[iid] = self._failures.get(iid, 0) + 1
                    self._next_due[iid] = now_t + min(self._max_backoff, 10.0 * (2 ** (self._failures[iid] - 1)))
                    continue

                inst_tokens = card_tokens_map.get(iid)
                if not isinstance(inst_tokens, dict):
                    inst_tokens = build_design_token_env(inst.get("card_meta"), theme_ctx)

                fut = self._pool.submit(
                    run_widget_once,
                    reg["manifest"],
                    widget_dir=reg["widget_dir"],
                    cache_dir=self.cache_dir,
                    secrets=dict(self._secrets),
                    context=ctx_copy,
                    size=str(inst.get("size", "medium")),
                    instance_config=inst.get("config"),
                    os_name=self.os_name,
                    http_fetcher=self._http_fetcher,
                    design_tokens=inst_tokens,
                )
                self._inflight[iid] = fut
                scheduled.append(iid)
        return scheduled

    def wait_inflight(self, timeout: float = 5.0) -> None:
        with self._lock:
            futs = list(self._inflight.values())
        for f in futs:
            f.result(timeout=timeout)
        self.tick()

    def snapshot(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {k: dict(v) for k, v in self._outputs.items()}

    def failure_counts(self) -> dict[str, int]:
        with self._lock:
            return dict(self._failures)

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)
