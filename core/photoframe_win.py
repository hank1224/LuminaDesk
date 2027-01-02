#!/usr/bin/env python3
"""LuminaDesk Windows Gallery Engine (Shared Core v5).

Features:
- Reads local iCloud Photos NTFS folder directly (no library deduplication).
- Weighted random 1-5 photo collage solver tuned for iOS aspect ratios + 64-bit dHash anti-burst guard.
- Pure-Python EXIF/GPS parser + pillow-heif Display P3 & Apple HDR Gain Map extraction.
- GPU-ready Spatial Gradient color anchors (evaluated in 32-bit float HLSL Pixel Shader on D3D11 scRGB).
- Material You WCAG AA adaptive color palette (contrast >= 4.6:1).
- Async Nominatim reverse geocoding with persistent ~1.1 km local grid cache.
- Single-slot background FramePrefetcher for near-instant Next Photo switches.
- Control channel via lightweight command queue directory (%LOCALAPPDATA%\\LuminaDesk\\cache\\ctrl)
  for zero-dependency cross-process IPC with gpu_shell.py.
"""
from __future__ import annotations

import argparse
import colorsys
from concurrent.futures import ThreadPoolExecutor
import ctypes
from ctypes import wintypes
import datetime as dt
from io import BytesIO
import json
import logging
import math
import os
from pathlib import Path
import random
import re
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request

from PIL import Image, ImageCms, ImageOps

try:
    import pillow_heif
    pillow_heif.register_heif_opener()
    HAS_HEIF = True
except ImportError:
    pillow_heif = None
    HAS_HEIF = False

LOG = logging.getLogger("luminadesk.gallery")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "core") not in sys.path:
    sys.path.insert(0, str(ROOT / "core"))

import collector_win as col  # noqa: E402
from collage_core import (  # noqa: E402
    WIN_CLOUD_PLACEHOLDER_MASK,
    build_library_health,
)
import grid_solver as gs  # noqa: E402
import workspace_paths as wp  # noqa: E402
DESIGN_W, DESIGN_H = 480, 944
IMAGE_EXTS = {".heic", ".heif", ".jpg", ".jpeg", ".png", ".webp", ".avif"}
VIDEO_EXTS = {".mov", ".mp4", ".m4v"}
MIN_FILE_BYTES = 4096
MONTHS_SHORT = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_SRGB_PROFILE = ImageCms.createProfile("sRGB")


def default_cache_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "LuminaDesk" / "cache"


def read_json(path: Path, fallback=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return fallback


def atomic_write(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(text)
        for attempt in range(6):
            try:
                os.replace(name, path)
                return
            except PermissionError:
                if attempt == 5:
                    raise
                time.sleep(0.015 * (attempt + 1))
    finally:
        try:
            os.unlink(name)
        except FileNotFoundError:
            pass


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        for attempt in range(6):
            try:
                os.replace(name, path)
                return
            except PermissionError:
                if attempt == 5:
                    raise
                time.sleep(0.015 * (attempt + 1))
    finally:
        try:
            os.unlink(name)
        except FileNotFoundError:
            pass


def find_tool(name: str) -> str | None:
    local = ROOT / "bin" / f"{name}.exe"
    if local.exists():
        return str(local)
    local_sub = ROOT / "bin" / name / f"{name}.exe"
    if local_sub.exists():
        return str(local_sub)
    return shutil.which(name)


def _format_file_size(num_bytes: int) -> str:
    if num_bytes <= 0:
        return ""
    if num_bytes >= 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.1f} MB"
    return f"{max(1, round(num_bytes / 1024))} KB"


def _format_megapixels(w: int, h: int) -> str:
    if w <= 0 or h <= 0:
        return ""
    mp = (w * h) / 1_000_000.0
    if mp >= 10.0:
        return f"{round(mp)}MP"
    return f"{mp:.1f}MP"


# ---------------------------------------------------------------------------
# Windows Multi-Monitor Geometry & DPI Scale Detection (EnumDisplayMonitors)
# ---------------------------------------------------------------------------

class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


class _LUID(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


class _DISPLAYCONFIG_DEVICE_INFO_HEADER(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_uint),
        ("size", ctypes.c_uint),
        ("adapterId", _LUID),
        ("id", ctypes.c_uint),
    ]


class _DISPLAYCONFIG_SOURCE_DEVICE_NAME(ctypes.Structure):
    _fields_ = [
        ("header", _DISPLAYCONFIG_DEVICE_INFO_HEADER),
        ("viewGdiDeviceName", ctypes.c_wchar * 32),
    ]


class _DISPLAYCONFIG_GET_ADVANCED_COLOR_INFO(ctypes.Structure):
    _fields_ = [
        ("header", _DISPLAYCONFIG_DEVICE_INFO_HEADER),
        ("value", ctypes.c_uint),
        ("colorEncoding", ctypes.c_uint),
        ("bitsPerColorChannel", ctypes.c_uint),
    ]


def _query_monitors_hdr_map() -> dict[str, bool]:
    """Query exact per-monitor Windows HDR (Advanced Color Enabled) state via DisplayConfig."""
    hdr_map: dict[str, bool] = {}
    try:
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        qdc_active = 2
        n_paths = ctypes.c_uint(0)
        n_modes = ctypes.c_uint(0)
        if u32.GetDisplayConfigBufferSizes(qdc_active, ctypes.byref(n_paths), ctypes.byref(n_modes)) != 0:
            return hdr_map
        paths_buf = (ctypes.c_ubyte * (72 * n_paths.value))()
        modes_buf = (ctypes.c_ubyte * (64 * n_modes.value))()
        if u32.QueryDisplayConfig(
            qdc_active, ctypes.byref(n_paths), paths_buf, ctypes.byref(n_modes), modes_buf, None
        ) != 0:
            return hdr_map
        for i in range(n_paths.value):
            off = i * 72
            src_low, src_high, sid = struct.unpack_from("<IlI", paths_buf, off)
            tgt_low, tgt_high, tid = struct.unpack_from("<IlI", paths_buf, off + 20)
            sn = _DISPLAYCONFIG_SOURCE_DEVICE_NAME()
            sn.header.type = 1  # DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME
            sn.header.size = ctypes.sizeof(_DISPLAYCONFIG_SOURCE_DEVICE_NAME)
            sn.header.adapterId = _LUID(src_low, src_high)
            sn.header.id = sid
            if u32.DisplayConfigGetDeviceInfo(ctypes.byref(sn)) != 0:
                continue
            dev = sn.viewGdiDeviceName.replace("\\\\.\\", "").strip().upper()
            if not dev:
                continue
            ac = _DISPLAYCONFIG_GET_ADVANCED_COLOR_INFO()
            ac.header.type = 9  # DISPLAYCONFIG_DEVICE_INFO_GET_ADVANCED_COLOR_INFO
            ac.header.size = ctypes.sizeof(_DISPLAYCONFIG_GET_ADVANCED_COLOR_INFO)
            ac.header.adapterId = _LUID(tgt_low, tgt_high)
            ac.header.id = tid
            if u32.DisplayConfigGetDeviceInfo(ctypes.byref(ac)) == 0:
                # Bit 1 = advancedColorEnabled (HDR active on this output)
                hdr_map[dev] = bool(ac.value & 0x2)
    except Exception:
        pass
    return hdr_map


def query_all_monitors() -> list[dict]:
    """Enumerate all connected Windows displays with physical bounds, work area, and per-monitor DPI."""
    mons: list[dict] = []
    hdr_map = _query_monitors_hdr_map()
    try:
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        try:
            u32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except Exception:
            pass
        shcore = None
        try:
            shcore = ctypes.WinDLL("shcore", use_last_error=True)
            shcore.GetDpiForMonitor.argtypes = [
                wintypes.HMONITOR, ctypes.c_uint,
                ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint),
            ]
            shcore.GetDpiForMonitor.restype = ctypes.c_long
        except Exception:
            shcore = None

        MONENUMPROC = ctypes.WINFUNCTYPE(
            wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM
        )

        def _cb(hmon, _hdc, _lprect, _lparam):
            mi = _MONITORINFOEXW()
            mi.cbSize = ctypes.sizeof(_MONITORINFOEXW)
            if u32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                r = mi.rcMonitor
                w_r = mi.rcWork
                pw = max(640, r.right - r.left)
                ph = max(480, r.bottom - r.top)
                scale = 1.0
                if shcore is not None:
                    dx = ctypes.c_uint(96)
                    dy = ctypes.c_uint(96)
                    if shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dx), ctypes.byref(dy)) == 0 and dx.value >= 96:
                        scale = round(dx.value / 96.0, 3)
                dev = mi.szDevice.replace("\\\\.\\", "").strip() or f"DISPLAY{len(mons) + 1}"
                taskbar_h = max(0, r.bottom - w_r.bottom)
                mons.append(dict(
                    connector=dev,
                    primary=bool(mi.dwFlags & 1),
                    x=int(r.left),
                    y=int(r.top),
                    scale=scale,
                    physical_w=pw,
                    physical_h=ph,
                    logical_w=round(pw / scale),
                    logical_h=round(ph / scale),
                    taskbar_h=taskbar_h if taskbar_h > 0 else round(48 * scale),
                    hdr_active=bool(hdr_map.get(dev.upper(), False)),
                ))
            return True

        u32.EnumDisplayMonitors(None, None, MONENUMPROC(_cb), 0)
    except Exception:
        pass

    if not mons:
        mons.append(dict(
            connector="DISPLAY1", primary=True, x=0, y=0, scale=1.25,
            physical_w=2560, physical_h=1440, logical_w=2048, logical_h=1152,
            taskbar_h=60, hdr_active=True,
        ))
    # Sort so primary is first, then left-to-right by connector name
    mons.sort(key=lambda m: (not m["primary"], m["connector"]))
    return mons


def query_primary_monitor() -> dict:
    """Query primary Windows display physical resolution and DPI scale."""
    mons = query_all_monitors()
    return next((m for m in mons if m["primary"]), mons[0])


def compute_layout_geometry(
    monitor: dict,
    settings: dict,
    layout_mode: str = "hud_and_gallery",
) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int]]:
    """Return (hud_rect_phys, gallery_rect_phys) top-and-bottom aligned above the taskbar.

    - 'hud_and_gallery': Left 480x944 borderless HUD + Right 1-5 photo collage.
    - 'gallery_only': Full-bleed 1-5 photo collage spanning the ENTIRE screen width (ZERO HUD whitespace!).
    """
    W, H = monitor["physical_w"], monitor["physical_h"]
    mscale = monitor["scale"]
    display_cfg = settings.get("display", {})
    gap_x = display_cfg.get("gap_x", 60)

    taskbar_h = int(monitor.get("taskbar_h") or round(48 * mscale))
    margin_t = round(40 * mscale)
    margin_b = taskbar_h + round(40 * mscale)
    usable_h = max(360, H - margin_t - margin_b)

    if layout_mode == "gallery_only":
        margin_x = round(44 * mscale)
        gallery_rect = (margin_x, margin_t, max(320, W - margin_x * 2), usable_h)
        return (0, 0, 0, 0), gallery_rect

    hud_scale = min(usable_h / (DESIGN_H * mscale), 1.0)
    hud_w = round(DESIGN_W * hud_scale * mscale)
    hud_h = round(DESIGN_H * hud_scale * mscale)
    hud_x = round(gap_x * mscale)
    hud_y = margin_t + (usable_h - hud_h) // 2

    margin_r = round(52 * mscale)
    gallery_x = hud_x + hud_w + round(48 * mscale)
    gallery_w = max(320, W - gallery_x - margin_r)
    gallery_y = hud_y
    gallery_h = hud_h
    return (hud_x, hud_y, hud_w, hud_h), (gallery_x, gallery_y, gallery_w, gallery_h)


# ---------------------------------------------------------------------------
# EXIF, Video Metadata & Async Nominatim Reverse Geocoding (~1.1 km cache)
# ---------------------------------------------------------------------------

def _to_float(val) -> float | None:
    try:
        if val is None:
            return None
        return float(val)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _dms_to_deg(dms, ref: str | None) -> float | None:
    try:
        d, m, s = [float(x) for x in dms]
        deg = d + m / 60.0 + s / 3600.0
        if ref and str(ref).strip().upper() in ("S", "W"):
            deg = -deg
        return deg if math.isfinite(deg) else None
    except Exception:
        return None


def _format_exposure(exp_val) -> str:
    f = _to_float(exp_val)
    if not f or f <= 0:
        return ""
    if f >= 0.5:
        return f"{f:.1f}s".replace(".0s", "s")
    denom = round(1.0 / f)
    return f"1/{denom}s" if denom >= 1 else f"{f:.2f}s"


def _format_fnumber(fn_val) -> str:
    f = _to_float(fn_val)
    if not f or f <= 0:
        return ""
    s = f"{f:.2f}".rstrip("0").rstrip(".")
    return f"f/{s}"


def _format_date_time(dt_obj: dt.datetime | None) -> tuple[str, str]:
    if dt_obj is None:
        return ("", "")
    date_str = f"{dt_obj.day:02d} {MONTHS_SHORT[dt_obj.month - 1]} {dt_obj.year}"
    time_str = dt_obj.strftime("%H:%M")
    return (date_str, time_str)


def _read_exif_from_file(path: Path) -> Image.Exif | None:
    try:
        with Image.open(path) as im:
            ex = im.getexif()
            if ex:
                return ex
    except Exception:
        pass
    try:
        with path.open("rb") as f:
            data = f.read(262144)
        for marker in (b"Exif\x00\x00MM\x00\x2a", b"Exif\x00\x00II\x2a\x00"):
            idx = data.find(marker)
            if idx >= 0:
                ex = Image.Exif()
                ex.load(data[idx:])
                return ex
    except Exception:
        pass
    return None


class ReverseGeocoder:
    def __init__(self, cache_path: Path):
        self.cache_path = cache_path
        self.data: dict[str, str] = read_json(cache_path, {}) or {}
        self._last_net = 0.0
        self._lock = threading.Lock()
        self._inflight: set[str] = set()

    def _key(self, lat: float, lon: float, lang: str) -> str:
        return f"{lang}:{lat:.2f},{lon:.2f}"

    def _coord_fallback(self, lat: float, lon: float) -> str:
        return f"{abs(lat):.2f}°{'N' if lat >= 0 else 'S'}, {abs(lon):.2f}°{'E' if lon >= 0 else 'W'}"

    def _fetch_network(self, lat: float, lon: float, lang: str, key: str) -> str | None:
        try:
            with self._lock:
                wait = 1.1 - (time.monotonic() - self._last_net)
                if wait > 0:
                    time.sleep(wait)
                self._last_net = time.monotonic()
            params = urllib.parse.urlencode({
                "format": "jsonv2",
                "lat": f"{lat:.4f}",
                "lon": f"{lon:.4f}",
                "zoom": "10",
                "addressdetails": "1",
                "accept-language": lang,
            })
            req = urllib.request.Request(
                f"https://nominatim.openstreetmap.org/reverse?{params}",
                headers={"User-Agent": "LuminaDesk/1.0 (personal-desktop)"},
            )
            with urllib.request.urlopen(req, timeout=4) as resp:
                payload = json.loads(resp.read(65536))
            addr = payload.get("address") or {}
            city = (
                addr.get("city")
                or addr.get("town")
                or addr.get("municipality")
                or addr.get("county")
                or addr.get("state")
                or addr.get("village")
                or ""
            )
            country = addr.get("country") or ""
            place = ", ".join(p for p in (city, country) if p) or payload.get("name") or self._coord_fallback(lat, lon)
            with self._lock:
                self.data[key] = place
                atomic_write(self.cache_path, json.dumps(self.data, ensure_ascii=False, indent=2) + "\n")
            return place
        except Exception as err:
            LOG.debug("Geocode failed for %s: %s", key, err)
            return None

    def lookup(
        self,
        lat: float | None,
        lon: float | None,
        lang: str = "en",
        allow_network: bool = True,
        on_resolved=None,
    ) -> str:
        if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return ""
        key = self._key(lat, lon, lang)
        with self._lock:
            if key in self.data:
                return self.data[key]

        fallback = self._coord_fallback(lat, lon)
        if not allow_network:
            with self._lock:
                should_spawn = key not in self._inflight
                if should_spawn:
                    self._inflight.add(key)
            if should_spawn:
                def _bg():
                    try:
                        place = self._fetch_network(lat, lon, lang, key)
                        if place and on_resolved:
                            on_resolved(key, place)
                    finally:
                        with self._lock:
                            self._inflight.discard(key)
                threading.Thread(target=_bg, daemon=True, name="luminadesk-geo").start()
            return fallback

        place = self._fetch_network(lat, lon, lang, key)
        return place or fallback


def extract_photo_metadata(
    path: Path,
    geocoder: ReverseGeocoder,
    lang: str = "en",
    allow_network: bool = False,
    on_geo_resolved=None,
    img_size: tuple[int, int] | None = None,
    is_hdr: bool = False,
) -> dict:
    ex = _read_exif_from_file(path)
    dt_obj = None
    model = ""
    specs_parts: list[str] = []
    lat = lon = None

    if ex:
        try:
            sub = ex.get_ifd(0x8769) or {}
            gps = ex.get_ifd(0x8825) or {}
        except Exception:
            sub, gps = {}, {}
        raw_dt = sub.get(36867) or ex.get(306) or sub.get(36868)
        if isinstance(raw_dt, str):
            m = re.match(r"(\d{4}):(\d{2}):(\d{2})\s+(\d{2}):(\d{2})", raw_dt.strip())
            if m:
                try:
                    dt_obj = dt.datetime(*map(int, m.groups()))
                except ValueError:
                    pass
        raw_model = ex.get(272)
        if isinstance(raw_model, str):
            model = raw_model.strip()

        fl35 = sub.get(41989)
        fl = _to_float(sub.get(37386))
        if fl35 and int(_to_float(fl35) or 0) > 0:
            specs_parts.append(f"{int(round(float(fl35)))}mm")
        elif fl and fl > 0:
            specs_parts.append(f"{fl:.0f}mm")

        fn = _format_fnumber(sub.get(33437))
        if fn:
            specs_parts.append(fn)
        exp = _format_exposure(sub.get(33434))
        if exp:
            specs_parts.append(exp)
        iso = sub.get(34855)
        if isinstance(iso, (tuple, list)) and iso:
            iso = iso[0]
        if iso and int(_to_float(iso) or 0) > 0:
            specs_parts.append(f"ISO {int(float(iso))}")

        if 2 in gps and 4 in gps:
            lat = _dms_to_deg(gps.get(2), gps.get(1))
            lon = _dms_to_deg(gps.get(4), gps.get(3))

    if dt_obj is None:
        try:
            dt_obj = dt.datetime.fromtimestamp(path.stat().st_mtime)
        except OSError:
            pass

    date_str, time_str = _format_date_time(dt_obj)
    weekday_str = dt_obj.strftime("%a") if dt_obj is not None else ""
    taken_ts = int(dt_obj.timestamp()) if dt_obj is not None else 0
    geo_key = geocoder._key(lat, lon, lang) if (lat is not None and lon is not None) else ""
    location = (
        geocoder.lookup(lat, lon, lang, allow_network=allow_network, on_resolved=on_geo_resolved)
        if (lat is not None and lon is not None)
        else ""
    )
    try:
        file_bytes = path.stat().st_size
    except OSError:
        file_bytes = 0
    ext_label = path.suffix.lstrip(".").upper()
    if ext_label == "JPEG":
        ext_label = "JPG"
    pw, ph = img_size if img_size else (0, 0)
    res_str = f"{pw}×{ph}" if (pw > 0 and ph > 0) else ""
    mp_str = _format_megapixels(pw, ph)
    size_str = _format_file_size(file_bytes)

    line1 = " · ".join(p for p in (date_str, location) if p) or path.stem
    line2 = " · ".join(p for p in (time_str, model) if p) or path.name
    line3 = "  ".join(specs_parts) or "Photo"
    return dict(
        path=str(path),
        kind="photo",
        date=date_str,
        time=time_str,
        weekday=weekday_str,
        taken_ts=taken_ts,
        location=location,
        geo_key=geo_key,
        device=model,
        specs=line3,
        line1=line1,
        line2=line2,
        line3=line3,
        format=ext_label,
        megapixels=mp_str,
        resolution=res_str,
        file_size=size_str,
        is_hdr=is_hdr,
    )


def probe_video_info(path: Path) -> dict:
    info = dict(
        duration=0.0, width=0, height=0, fps=0.0, transfer="",
        creation_time="", iso6709="", model="", rotation=0, has_audio=False,
    )
    ffprobe = find_tool("ffprobe")
    if ffprobe:
        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.run(
                [
                    ffprobe, "-v", "error", "-print_format", "json",
                    "-show_format", "-show_streams", str(path),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
                creationflags=creationflags,
            )
            if proc.returncode == 0 and proc.stdout:
                data = json.loads(proc.stdout.decode("utf-8", errors="replace"))
                fmt = data.get("format") or {}
                ftags = {k.lower(): v for k, v in (fmt.get("tags") or {}).items()}
                info["duration"] = float(fmt.get("duration") or 0.0)
                info["creation_time"] = ftags.get("creation_time") or ftags.get("com.apple.quicktime.creationdate") or ""
                info["iso6709"] = ftags.get("com.apple.quicktime.location.iso6709") or ftags.get("location") or ""
                info["model"] = ftags.get("com.apple.quicktime.model") or ""
                streams = data.get("streams") or []
                v_streams = [s for s in streams if s.get("codec_type") == "video"]
                info["has_audio"] = any(s.get("codec_type") == "audio" for s in streams)
                if v_streams:
                    st = v_streams[0]
                    info["width"] = int(st.get("width") or 0)
                    info["height"] = int(st.get("height") or 0)
                    info["transfer"] = str(st.get("color_transfer") or "").lower()
                    rfr = str(st.get("avg_frame_rate") or st.get("r_frame_rate") or "0/1")
                    if "/" in rfr:
                        num, den = rfr.split("/", 1)
                        if float(den) > 0:
                            info["fps"] = float(num) / float(den)
                    for sd in st.get("side_data_list") or []:
                        if "rotation" in sd:
                            info["rotation"] = abs(int(sd["rotation"]))
                if info["width"] > 0:
                    return info
        except Exception as err:
            LOG.warning("ffprobe failed for %s: %s", path.name, err)

    try:
        import video_win as vw
        return vw.probe_video_mf(path)
    except Exception as err:
        LOG.warning("MF probe failed for %s: %s", path.name, err)
        return info


def extract_video_frame(path: Path, vinfo: dict) -> Image.Image:
    import video_win as vw

    ffmpeg = find_tool("ffmpeg")
    if ffmpeg:
        dur = vinfo.get("duration") or 0.0
        seek = min(dur * 0.2, 4.0) if dur > 1.2 else 0.0
        is_hdr = vw.is_hdr_transfer(vinfo.get("transfer"))
        vf = "thumbnail=24"
        if is_hdr:
            vf = f"thumbnail=24,{vw.build_hdr_to_sdr_tonemap_vf('rgb24')}"
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        cmd = [ffmpeg, "-v", "error"]
        if seek > 0:
            cmd += ["-ss", f"{seek:.2f}"]
        cmd += ["-i", str(path), "-vf", vf, "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"]
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=25, check=False, creationflags=creationflags)
        if proc.returncode != 0 or not proc.stdout:
            cmd_fb = [ffmpeg, "-v", "error", "-i", str(path), "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"]
            proc = subprocess.run(cmd_fb, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20, check=False, creationflags=creationflags)
        if proc.returncode == 0 and proc.stdout:
            return Image.open(BytesIO(proc.stdout)).convert("RGB")
        LOG.warning("ffmpeg frame extract failed for %s, falling back to Media Foundation", path.name)
    return vw.extract_video_frame_mf(path, vinfo)


def extract_video_metadata(
    path: Path,
    vinfo: dict,
    geocoder: ReverseGeocoder,
    lang: str = "en",
    allow_network: bool = False,
    on_geo_resolved=None,
) -> dict:
    dt_obj = None
    raw_ct = vinfo.get("creation_time") or ""
    if raw_ct:
        try:
            iso = raw_ct.replace("Z", "+00:00")
            dt_obj = dt.datetime.fromisoformat(iso).astimezone().replace(tzinfo=None)
        except ValueError:
            pass
    if dt_obj is None:
        try:
            dt_obj = dt.datetime.fromtimestamp(path.stat().st_mtime)
        except OSError:
            pass

    lat = lon = None
    iso_loc = vinfo.get("iso6709") or ""
    m = re.match(r"([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)", iso_loc.strip())
    if m:
        lat, lon = float(m.group(1)), float(m.group(2))

    date_str, time_str = _format_date_time(dt_obj)
    weekday_str = dt_obj.strftime("%a") if dt_obj is not None else ""
    taken_ts = int(dt_obj.timestamp()) if dt_obj is not None else 0
    geo_key = geocoder._key(lat, lon, lang) if (lat is not None and lon is not None) else ""
    location = (
        geocoder.lookup(lat, lon, lang, allow_network=allow_network, on_resolved=on_geo_resolved)
        if (lat is not None and lon is not None)
        else ""
    )
    device = vinfo.get("model") or "iOS Video"
    try:
        file_bytes = path.stat().st_size
    except OSError:
        file_bytes = 0
    ext_label = path.suffix.lstrip(".").upper()

    w, h = vinfo.get("width", 0), vinfo.get("height", 0)
    rot = vinfo.get("rotation", 0)
    disp_w, disp_h = (h, w) if rot in (90, 270) else (w, h)
    res_str = f"{disp_w}×{disp_h}" if (disp_w > 0 and disp_h > 0) else ""
    short_side = min(w, h) if (w and h) else 0
    res_label = "4K" if short_side >= 2000 else ("1080p" if short_side >= 1000 else (f"{short_side}p" if short_side else "Video"))
    fps = round(vinfo.get("fps") or 0)
    dur = vinfo.get("duration") or 0.0
    dur_str = f"{int(dur // 60)}:{int(dur % 60):02d}" if dur > 0 else ""
    import video_win as vw
    source_is_hdr = vw.is_hdr_transfer(vinfo.get("transfer"))

    parts = [res_label]
    if fps > 0:
        parts.append(f"{fps}fps")
    if dur_str:
        parts.append(dur_str)

    line1 = " · ".join(p for p in (date_str, location) if p) or path.stem
    line2 = " · ".join(p for p in (time_str, device) if p)
    line3 = "  ".join(parts)
    return dict(
        path=str(path),
        kind="video",
        video_path=str(path),
        video_transfer=str(vinfo.get("transfer") or "").lower(),
        date=date_str,
        time=time_str,
        weekday=weekday_str,
        taken_ts=taken_ts,
        location=location,
        geo_key=geo_key,
        device=device,
        specs=line3,
        line1=line1,
        line2=line2,
        line3=line3,
        format=ext_label,
        megapixels=res_label,
        resolution=res_str,
        file_size=_format_file_size(file_bytes),
        duration=dur,
        fps=round(float(vinfo.get("fps") or 0.0), 2),
        has_audio=bool(vinfo.get("has_audio", False)),
        source_is_hdr=source_is_hdr,
        # Videos are tonemapped to 8-bit SDR RGBA frames, so never falsely badge as HDR output
        is_hdr=False,
    )


# ---------------------------------------------------------------------------
# Decoding + Display P3 Detection + Apple HDR Gain Map Extraction (pillow-heif)
# ---------------------------------------------------------------------------

def is_win_cloud_placeholder(st: os.stat_result) -> bool:
    """Return True if a Windows file is a Cloud Filter placeholder not yet hydrated locally."""
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & WIN_CLOUD_PLACEHOLDER_MASK)


def is_readable_media(path: Path) -> bool:
    try:
        st = path.stat()
        if is_win_cloud_placeholder(st):
            return False
        if st.st_size < MIN_FILE_BYTES:
            return False
        with path.open("rb") as f:
            return len(f.read(32)) >= 12
    except OSError:
        return False


def _is_display_p3_icc(icc_bytes: bytes | None, nclx: dict | None = None) -> bool:
    if isinstance(nclx, dict) and nclx.get("color_primaries") == 12:
        return True
    if not icc_bytes:
        return False
    try:
        desc = ImageCms.getProfileDescription(ImageCms.ImageCmsProfile(BytesIO(icc_bytes))) or ""
        dl = desc.lower()
        if "display p3" in dl or "p3" in dl:
            return True
    except Exception:
        pass
    low = icc_bytes.lower()
    return (b"display p3" in low) or (b"p3d65" in low) or (b"dcip3" in low)


def _apply_icc_to_srgb(img: Image.Image, icc_bytes: bytes | None) -> Image.Image:
    if not icc_bytes:
        return img
    try:
        src_profile = ImageCms.ImageCmsProfile(BytesIO(icc_bytes))
        return ImageCms.profileToProfile(img, src_profile, _SRGB_PROFILE, outputMode="RGB")
    except Exception:
        return img


def decode_photo_with_hdr(path: Path) -> tuple[Image.Image, Image.Image, Image.Image | None, str]:
    """Decode photo, returning (srgb_for_analysis, gpu_base_rgb, gainmap_L_or_None, colorspace).

    - colorspace is 'display_p3' if the photo carries a Display P3 ICC profile (preserved intact for
      D3D11 scRGB GPU rendering so wide gamut is never clipped!), else 'srgb'.
    - gainmap_L is the oriented 8-bit Apple HDR Gain Map when present inside HEIC/HEIF.
    """
    ext = path.suffix.lower()
    gainmap: Image.Image | None = None
    colorspace = "srgb"
    icc: bytes | None = None
    nclx: dict | None = None

    if ext in (".heic", ".heif") and HAS_HEIF:
        hf = pillow_heif.open_heif(str(path), convert_hdr_to_8bit=True)
        icc = hf.info.get("icc_profile")
        nclx = hf.info.get("nclx_profile")
        raw = hf.to_pillow()
        # Extract Apple HDR Gain Map auxiliary image if present
        try:
            aux_dict = hf.info.get("aux") or {}
            for aux_type, aux_ids in aux_dict.items():
                if "hdrgainmap" in str(aux_type).lower() and aux_ids:
                    aux_img = hf.get_aux_image(aux_ids[0]).to_pillow().convert("L")
                    gainmap = aux_img
                    break
        except Exception as err:
            LOG.debug("Gain map extraction skipped for %s: %s", path.name, err)
        im = ImageOps.exif_transpose(raw)
    else:
        with Image.open(path) as raw:
            icc = raw.info.get("icc_profile")
            im = ImageOps.exif_transpose(raw)

    if im.mode == "RGBA":
        bg = Image.new("RGB", im.size, (16, 18, 22))
        bg.paste(im, mask=im.split()[3])
        im = bg
    else:
        im = im.convert("RGB")

    if gainmap is not None:
        ew, eh = im.size
        gw, gh = gainmap.size
        if (ew > eh) != (gw > gh) and abs(ew - eh) > 16 and abs(gw - gh) > 16:
            gainmap = gainmap.transpose(Image.Transpose.ROTATE_270)

    if _is_display_p3_icc(icc, nclx):
        colorspace = "display_p3"
        srgb_img = _apply_icc_to_srgb(im, icc)
        return srgb_img, im, gainmap, colorspace

    srgb_img = _apply_icc_to_srgb(im, icc)
    return srgb_img, srgb_img, gainmap, "srgb"


def _image_pixels(img: Image.Image) -> list:
    fn = getattr(img, "get_flattened_data", None)
    return list(fn()) if fn else list(img.getdata())


def compute_dhash(img: Image.Image) -> int:
    small = img.convert("L").resize((9, 8), Image.Resampling.BILINEAR)
    px = _image_pixels(small)
    bits = 0
    for r in range(8):
        row = r * 9
        for c in range(8):
            bits = (bits << 1) | (1 if px[row + c] > px[row + c + 1] else 0)
    return bits


def hamming(a: int, b: int) -> int:
    return (a ^ b).bit_count()


# ---------------------------------------------------------------------------
# Media Library (NO deduplication — keeps every photo and video)
# ---------------------------------------------------------------------------

def _scan_dir_entries_win(
    source_dir: Path,
    *,
    bad_paths: set[str] | None = None,
    max_entries: int | None = None,
) -> tuple[list[dict], list[dict], int, int, int, bool]:
    """Fast scandir walk that skips Windows Cloud Filter placeholders without triggering hydration."""
    photos: list[dict] = []
    videos: list[dict] = []
    cloud_placeholders = 0
    heic_count = 0
    jpg_count = 0
    seen = 0
    truncated = False
    skip_set = bad_paths or set()
    stack: list[Path] = [Path(source_dir)]

    while stack:
        cur_dir = stack.pop()
        try:
            with os.scandir(cur_dir) as it:
                for entry in it:
                    fname = entry.name
                    if fname.startswith(".") or fname.startswith("._"):
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                            continue
                        if not entry.is_file(follow_symlinks=False):
                            continue
                    except OSError:
                        continue

                    ext = Path(fname).suffix.lower()
                    if ext not in IMAGE_EXTS and ext not in VIDEO_EXTS:
                        continue

                    seen += 1
                    if max_entries is not None and seen > max_entries:
                        truncated = True
                        return photos, videos, cloud_placeholders, heic_count, jpg_count, truncated

                    full = entry.path
                    if full in skip_set:
                        continue
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if is_win_cloud_placeholder(st):
                        cloud_placeholders += 1
                        continue
                    if ext in IMAGE_EXTS:
                        photos.append(dict(path=full, kind="photo", name=fname))
                        if ext in (".heic", ".heif"):
                            heic_count += 1
                        elif ext in (".jpg", ".jpeg"):
                            jpg_count += 1
                    elif ext in VIDEO_EXTS:
                        videos.append(dict(path=full, kind="video", name=fname))
        except OSError:
            continue

    return photos, videos, cloud_placeholders, heic_count, jpg_count, truncated


def inspect_library_folder(source_dir: Path, max_entries: int = 50000) -> dict:
    """Fast read-only folder health probe for Settings UI (never triggers iCloud downloads)."""
    p = Path(source_dir)
    if not p.is_dir():
        return build_library_health(
            str(p),
            folder_exists=False,
            using_demo_fallback=True,
            platform_hint="windows",
        )
    photos, videos, cloud_n, heic_n, jpg_n, truncated = _scan_dir_entries_win(
        p, max_entries=max_entries,
    )
    return build_library_health(
        str(p),
        folder_exists=True,
        local_photos=len(photos),
        local_videos=len(videos),
        cloud_placeholders=cloud_n,
        heic_count=heic_n,
        jpg_count=jpg_n,
        using_demo_fallback=(len(photos) == 0 and len(videos) == 0),
        platform_hint="windows",
        truncated=truncated,
    )


class MediaLibrary:
    def __init__(self):
        self.photos: list[dict] = []
        self.videos: list[dict] = []
        self.photo_bag: list[int] = []
        self.video_bag: list[int] = []
        self.bad_paths: set[str] = set()
        self.source_dir: Path | None = None
        self.configured_source_dir: Path | None = None
        self.cloud_placeholder_count: int = 0
        self.heic_count: int = 0
        self.jpg_count: int = 0
        self.using_demo_fallback: bool = False
        self.last_scan_mono: float = 0.0
        self.last_health: dict | None = None
        self._warned_sig: tuple | None = None

    def has_usable_media(self) -> bool:
        return any(e["path"] not in self.bad_paths for e in self.photos) or any(
            e["path"] not in self.bad_paths for e in self.videos
        )

    def scan(
        self,
        source_dir: Path,
        *,
        fallback_demo_dir: Path | None = None,
        cache: Path | None = None,
        clear_bad_paths: bool = False,
    ) -> dict:
        src = Path(source_dir)
        if clear_bad_paths or (self.configured_source_dir is not None and self.configured_source_dir != src):
            self.bad_paths.clear()
        folder_exists = src.is_dir()
        if folder_exists:
            photos, videos, cloud_n, heic_n, jpg_n, _ = _scan_dir_entries_win(src, bad_paths=self.bad_paths)
        else:
            photos, videos, cloud_n, heic_n, jpg_n = [], [], 0, 0, 0

        local_photo_n = len(photos)
        local_video_n = len(videos)
        using_fallback = False
        effective_dir = src

        if (
            local_photo_n == 0
            and local_video_n == 0
            and fallback_demo_dir is not None
            and Path(fallback_demo_dir).is_dir()
        ):
            fb = Path(fallback_demo_dir).resolve()
            if not folder_exists or fb != src.resolve():
                fb_photos, fb_videos, _, _, _, _ = _scan_dir_entries_win(fb)
                if fb_photos or fb_videos:
                    photos = fb_photos
                    videos = fb_videos
                    effective_dir = fb
                    using_fallback = True

        self.photos = photos
        self.videos = videos
        self.source_dir = effective_dir
        self.configured_source_dir = src
        self.cloud_placeholder_count = cloud_n
        self.heic_count = heic_n
        self.jpg_count = jpg_n
        self.using_demo_fallback = using_fallback
        self.last_scan_mono = time.monotonic()
        self._refill_photos()
        self._refill_videos()

        health = build_library_health(
            str(src),
            folder_exists=folder_exists,
            local_photos=local_photo_n,
            local_videos=local_video_n,
            cloud_placeholders=cloud_n,
            heic_count=heic_n,
            jpg_count=jpg_n,
            using_demo_fallback=using_fallback,
            platform_hint="windows",
        )
        self.last_health = health
        if cache is not None:
            try:
                atomic_write(Path(cache) / "library_health.json", json.dumps(health, ensure_ascii=False, indent=2) + "\n")
            except OSError:
                pass

        LOG.info(
            "Indexed %d local photos (%d HEIC) + %d videos from %s (cloud_placeholders=%d fallback=%s)",
            local_photo_n, heic_n, local_video_n, src, cloud_n, using_fallback,
        )
        warn_sig = (str(src), cloud_n > 0, using_fallback, tuple(health["warnings"]))
        if health["warnings"] and warn_sig != self._warned_sig:
            self._warned_sig = warn_sig
            for w in health["warnings"]:
                LOG.warning("Library health: %s", w)
        elif not health["warnings"]:
            self._warned_sig = None
        return health

    def _refill_photos(self) -> None:
        self.photo_bag = list(range(len(self.photos)))
        random.shuffle(self.photo_bag)

    def _refill_videos(self) -> None:
        self.video_bag = list(range(len(self.videos)))
        random.shuffle(self.video_bag)

    def pick_video(self) -> tuple[dict, dict, Image.Image] | None:
        if not self.videos:
            return None
        for _ in range(min(15, len(self.videos))):
            if not self.video_bag:
                self._refill_videos()
            entry = self.videos[self.video_bag.pop()]
            path = Path(entry["path"])
            if entry["path"] in self.bad_paths or not is_readable_media(path):
                self.bad_paths.add(entry["path"])
                continue
            try:
                vinfo = probe_video_info(path)
                dur = float(vinfo.get("duration") or 0.0)
                if not vinfo.get("width") or (dur > 0.0 and dur < 0.4):
                    continue
                still = extract_video_frame(path, vinfo)
                return entry, vinfo, still
            except Exception as err:
                LOG.warning("Skipping video %s: %s", entry["name"], err)
                self.bad_paths.add(entry["path"])
        return None

    def pick_photos(self, count: int) -> list[dict]:
        if not self.photos:
            return []
        selected: list[dict] = []
        hashes: list[int] = []
        attempts = 0
        max_attempts = max(25, count * 10)

        def _decode_one(entry: dict):
            path = Path(entry["path"])
            if entry["path"] in self.bad_paths or not is_readable_media(path):
                return entry, None, "unreadable"
            try:
                srgb, base, gainmap, cs = decode_photo_with_hdr(path)
                w, h = srgb.size
                if w < 240 or h < 240:
                    return entry, None, "small"
                ratio = w / h
                if count >= 2 and (ratio < 0.42 or ratio > 2.4):
                    return entry, None, "ratio"
                return entry, dict(
                    entry=entry,
                    srgb=srgb,
                    base=base,
                    gainmap=gainmap,
                    colorspace=cs,
                    dhash=compute_dhash(srgb),
                    orig_size=(w, h),
                ), None
            except Exception as err:
                LOG.debug("Skipping photo %s: %s", entry["name"], err)
                return entry, None, "bad"

        workers = min(4, max(1, count))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            while len(selected) < count and attempts < max_attempts:
                need = count - len(selected)
                batch_n = min(need, max_attempts - attempts)
                batch = []
                for _ in range(batch_n):
                    if not self.photo_bag:
                        self._refill_photos()
                    batch.append(self.photos[self.photo_bag.pop()])
                    attempts += 1
                results = list(pool.map(_decode_one, batch)) if len(batch) > 1 else [_decode_one(batch[0])]
                for entry, item, err_kind in results:
                    if err_kind in ("unreadable", "bad"):
                        self.bad_paths.add(entry["path"])
                        continue
                    if item is None:
                        continue
                    if any(hamming(item["dhash"], prev) < 12 for prev in hashes):
                        continue
                    selected.append(item)
                    hashes.append(item["dhash"])
                    if len(selected) >= count:
                        break
        return selected


# ---------------------------------------------------------------------------
# 1-5 Photo iOS-Ratio Dynamic Collage Solver
# ---------------------------------------------------------------------------

def _contain_size(ratio: float, sw: int, sh: int) -> tuple[int, int]:
    if sw <= 0 or sh <= 0:
        return (0, 0)
    if sw / sh >= ratio:
        h = sh
        w = max(1, int(round(h * ratio)))
    else:
        w = sw
        h = max(1, int(round(w / ratio)))
    return (w, h)


def _split_row(x: int, y: int, w: int, h: int, ratios: list[float], gap: int) -> list[tuple[int, int, int, int]]:
    n = len(ratios)
    avail_w = w - gap * (n - 1)
    total_r = sum(ratios) or 1.0
    slots = []
    cur_x = x
    for i, r in enumerate(ratios):
        sw = avail_w - (cur_x - x - gap * i) if i == n - 1 else max(60, int(round(avail_w * (r / total_r))))
        slots.append((cur_x, y, sw, h))
        cur_x += sw + gap
    return slots


def _split_col(x: int, y: int, w: int, h: int, ratios: list[float], gap: int) -> list[tuple[int, int, int, int]]:
    n = len(ratios)
    avail_h = h - gap * (n - 1)
    inv = [1.0 / max(0.25, r) for r in ratios]
    total_inv = sum(inv) or 1.0
    slots = []
    cur_y = y
    for i, iv in enumerate(inv):
        sh = avail_h - (cur_y - y - gap * i) if i == n - 1 else max(60, int(round(avail_h * (iv / total_inv))))
        slots.append((x, cur_y, w, sh))
        cur_y += sh + gap
    return slots


def _candidate_layouts(ratios: list[float], rect: tuple[int, int, int, int], gap: int):
    x, y, w, h = rect
    n = len(ratios)
    if n == 1:
        yield [0], [(x, y, w, h)]
        return
    if n == 2:
        yield [0, 1], _split_row(x, y, w, h, [ratios[0], ratios[1]], gap)
        yield [0, 1], _split_col(x, y, w, h, [ratios[0], ratios[1]], gap)
        return
    if n == 3:
        yield [0, 1, 2], _split_row(x, y, w, h, ratios, gap)
        for hero in range(3):
            others = [i for i in range(3) if i != hero]
            order = [hero, others[0], others[1]]
            rh = ratios[hero]
            ro = [ratios[others[0]], ratios[others[1]]]
            left_frac = max(0.34, min(0.56, rh / (rh + (ro[0] + ro[1]) / 2.6)))
            lw = int(round((w - gap) * left_frac))
            rw = w - gap - lw
            yield order, [(x, y, lw, h)] + _split_col(x + lw + gap, y, rw, h, ro, gap)
            yield [others[0], others[1], hero], _split_col(x, y, rw, h, ro, gap) + [(x + rw + gap, y, lw, h)]
            top_frac = max(0.38, min(0.58, (1.0 / rh) / ((1.0 / rh) + 1.0 / (ro[0] + ro[1]))))
            th = int(round((h - gap) * top_frac))
            bh = h - gap - th
            yield order, [(x, y, w, th)] + _split_row(x, y + th + gap, w, bh, ro, gap)
        return
    if n == 4:
        for perm in ((0, 1, 2, 3), (0, 2, 1, 3), (0, 3, 1, 2)):
            th = int(round((h - gap) * 0.5))
            bh = h - gap - th
            slots = (
                _split_row(x, y, w, th, [ratios[perm[0]], ratios[perm[1]]], gap)
                + _split_row(x, y + th + gap, w, bh, [ratios[perm[2]], ratios[perm[3]]], gap)
            )
            yield list(perm), slots
        for hero in range(4):
            others = [i for i in range(4) if i != hero]
            lw = int(round((w - gap) * 0.36))
            rw = w - gap - lw
            th = int(round((h - gap) * 0.48))
            bh = h - gap - th
            slots = (
                [(x, y, lw, h), (x + lw + gap, y, rw, th)]
                + _split_row(x + lw + gap, y + th + gap, rw, bh, [ratios[others[1]], ratios[others[2]]], gap)
            )
            yield [hero, others[0], others[1], others[2]], slots
        return
    if n == 5:
        for shift in range(5):
            perm = [(i + shift) % 5 for i in range(5)]
            th = int(round((h - gap) * 0.50))
            bh = h - gap - th
            yield perm, (
                _split_row(x, y, w, th, [ratios[perm[0]], ratios[perm[1]]], gap)
                + _split_row(x, y + th + gap, w, bh, [ratios[perm[2]], ratios[perm[3]], ratios[perm[4]]], gap)
            )
            lw = int(round((w - gap) * 0.35))
            rw = w - gap - lw
            yield perm, (
                [(x, y, lw, h)]
                + _split_row(x + lw + gap, y, rw, th, [ratios[perm[1]], ratios[perm[2]]], gap)
                + _split_row(x + lw + gap, y + th + gap, rw, bh, [ratios[perm[3]], ratios[perm[4]]], gap)
            )
        return
    if n == 6:
        # 3x2 dual proportional rows (great for landscape & wide gallery_only screens)
        for perm in (
            [0, 1, 2, 3, 4, 5],
            [0, 2, 4, 1, 3, 5],
            [0, 3, 1, 4, 2, 5],
            [1, 3, 5, 0, 2, 4],
        ):
            th = int(round((h - gap) * 0.50))
            bh = h - gap - th
            yield perm, (
                _split_row(x, y, w, th, [ratios[perm[0]], ratios[perm[1]], ratios[perm[2]]], gap)
                + _split_row(x, y + th + gap, w, bh, [ratios[perm[3]], ratios[perm[4]], ratios[perm[5]]], gap)
            )
        # 2x3 triple proportional rows (great for portrait-heavy sets)
        r1 = int(round((h - 2 * gap) / 3.0))
        r2 = r1
        r3 = h - 2 * gap - r1 - r2
        for perm in ([0, 1, 2, 3, 4, 5], [0, 3, 1, 4, 2, 5]):
            yield perm, (
                _split_row(x, y, w, r1, [ratios[perm[0]], ratios[perm[1]]], gap)
                + _split_row(x, y + r1 + gap, w, r2, [ratios[perm[2]], ratios[perm[3]]], gap)
                + _split_row(x, y + r1 + r2 + 2 * gap, w, r3, [ratios[perm[4]], ratios[perm[5]]], gap)
            )
        # Magazine asymmetric hero left + 2 top + 3 bottom on right
        lw = int(round((w - gap) * 0.34))
        rw = w - gap - lw
        th = int(round((h - gap) * 0.50))
        bh = h - gap - th
        for hero in range(6):
            others = [i for i in range(6) if i != hero]
            perm = [hero] + others
            yield perm, (
                [(x, y, lw, h)]
                + _split_row(x + lw + gap, y, rw, th, [ratios[others[0]], ratios[others[1]]], gap)
                + _split_row(x + lw + gap, y + th + gap, rw, bh, [ratios[others[2]], ratios[others[3]], ratios[others[4]]], gap)
            )


def solve_collage(
    items: list[dict],
    gallery_rect: tuple[int, int, int, int],
    gap: int,
) -> tuple[list[dict], list[tuple[int, int, int, int]]]:
    cur = list(items)
    gx, gy, gw, gh = gallery_rect
    total_area = float(gw * gh)

    while len(cur) >= 1:
        ratios = [it["srgb"].width / it["srgb"].height for it in cur]
        best_score = -1.0
        best_order = None
        best_slots = None
        min_frac = 0.17 if len(cur) >= 6 else (0.21 if len(cur) == 5 else 0.24)
        for order, slots in _candidate_layouts(ratios, gallery_rect, gap):
            areas = []
            min_dim = 10**9
            for idx, (_sx, _sy, sw, sh) in zip(order, slots):
                cw, ch = _contain_size(ratios[idx], sw, sh)
                areas.append(cw * ch)
                min_dim = min(min_dim, cw, ch)
            if len(cur) >= 3 and min_dim < min(gw, gh) * min_frac:
                continue
            coverage = sum(areas) / total_area
            balance = (min(areas) / max(areas)) if max(areas) > 0 else 0.0
            score = coverage * (0.78 + 0.22 * balance)
            if score > best_score:
                best_score = score
                best_order = order
                best_slots = slots
        if best_order is not None and best_slots is not None:
            return [cur[i] for i in best_order], best_slots
        cur.pop()

    return items[:1], [gallery_rect]


# ---------------------------------------------------------------------------
# Spatial Gradient Control Points + Material You WCAG AA Theme Engine
# ---------------------------------------------------------------------------

def _srgb_to_lin(c: float) -> float:
    c = max(0.0, min(1.0, c / 255.0))
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def relative_luminance(rgb: tuple[float, float, float]) -> float:
    return 0.2126 * _srgb_to_lin(rgb[0]) + 0.7152 * _srgb_to_lin(rgb[1]) + 0.0722 * _srgb_to_lin(rgb[2])


def contrast_ratio(l1: float, l2: float) -> float:
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    return f"{max(0, min(255, int(rgb[0]))):02X}{max(0, min(255, int(rgb[1]))):02X}{max(0, min(255, int(rgb[2]))):02X}"


def hex_to_rgb(hex_str: str) -> tuple[int, int, int]:
    h = hex_str.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _hue_dist(h1: float, h2: float) -> float:
    d = abs(h1 - h2) % 1.0
    return min(d, 1.0 - d)


def _hue_lerp(h1: float, h2: float, t: float) -> float:
    diff = ((h2 - h1 + 0.5) % 1.0) - 0.5
    return (h1 + diff * t) % 1.0


def _extract_ambient_tones(img: Image.Image) -> list[tuple[float, float, float]]:
    small = img.resize((56, 56), Image.Resampling.BILINEAR).convert("RGB")
    quant = small.quantize(colors=10, method=Image.Quantize.MEDIANCUT)
    palette = quant.getpalette() or []
    counts = quant.getcolors() or []
    total = sum(c for c, _ in counts) or 1
    scored = []
    for count, idx in counts:
        r, g, b = palette[idx * 3: idx * 3 + 3]
        h, l, s = colorsys.rgb_to_hls(r / 255.0, g / 255.0, b / 255.0)
        frac = count / total
        if frac < 0.03 or l < 0.03 or l > 0.97:
            continue
        sat_boost = 0.20 + 0.80 * (min(s, 0.90) ** 0.72)
        lum_weight = 1.0 - abs(l - 0.50) * 0.65
        score = (0.20 + 0.80 * math.sqrt(frac)) * sat_boost * lum_weight
        scored.append((score, (h, l, s)))
    scored.sort(key=lambda x: x[0], reverse=True)
    if not scored:
        return [(0.60, 0.28, 0.30)]
    distinct = []
    for _, hls in scored:
        if all(_hue_dist(hls[0], prev[0]) > 0.07 or abs(hls[1] - prev[1]) > 0.22 for prev in distinct):
            distinct.append(hls)
        if len(distinct) >= 4:
            break
    return distinct or [scored[0][1]]


def _pick_distinct_tone(candidates: list[tuple[float, float, float]], existing_hues: list[float]):
    if not existing_hues or len(candidates) <= 1:
        return candidates[0]
    top = candidates[0]
    if all(_hue_dist(top[0], eh) >= 0.09 for eh in existing_hues):
        return top
    for cand in candidates[1:]:
        if cand[2] >= 0.12 and all(_hue_dist(cand[0], eh) >= 0.11 for eh in existing_hues):
            return cand
    return top


def _harmonize_hls(hls, anchor_hls, dark_mode: bool, pull_strength: float = 0.08) -> tuple[float, float, float]:
    h, l, s = hls
    ah, al, _ = anchor_hls
    h_out = _hue_lerp(h, ah, pull_strength)
    s_out = max(0.28 if dark_mode else 0.26, min(0.66 if dark_mode else 0.52, s * 0.92 + 0.18))
    if dark_mode:
        l_target = max(0.18, min(0.42, 0.17 + l * 0.28))
    else:
        l_target = max(0.58, min(0.82, 0.58 + l * 0.24))
    l_out = l_target * (1.0 - pull_strength * 0.3) + al * (pull_strength * 0.3)
    r, g, b = colorsys.hls_to_rgb(h_out, l_out, s_out)
    return (r * 255.0, g * 255.0, b * 255.0)


def extract_dominant_accent(img: Image.Image, fallback_hex: str = "FF83AB") -> tuple[int, int, int]:
    small = img.resize((64, 64), Image.Resampling.BILINEAR).convert("RGB")
    quant = small.quantize(colors=10, method=Image.Quantize.MEDIANCUT)
    palette = quant.getpalette() or []
    counts = quant.getcolors() or []
    total = sum(c for c, _ in counts) or 1
    best_score = -1.0
    best_rgb = None
    for count, idx in counts:
        r, g, b = palette[idx * 3: idx * 3 + 3]
        _h, l, s = colorsys.rgb_to_hls(r / 255.0, g / 255.0, b / 255.0)
        if s < 0.18 or l < 0.10 or l > 0.92:
            continue
        frac = count / total
        score = (s ** 1.4) * (0.25 + 0.75 * math.sqrt(frac)) * (1.0 - abs(l - 0.52))
        if score > best_score:
            best_score = score
            best_rgb = (r, g, b)
    return best_rgb if best_rgb is not None else hex_to_rgb(fallback_hex)


def tune_accent_for_contrast(rgb: tuple[int, int, int], bg_lum: float, dark_mode: bool, min_ratio: float = 4.6) -> str:
    h, l, s = colorsys.rgb_to_hls(rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0)
    s = max(0.45, min(0.88, s))
    step = 0.025 if dark_mode else -0.025
    cur_l = max(0.58, l) if dark_mode else min(0.42, l)
    for _ in range(36):
        rr, gg, bb = colorsys.hls_to_rgb(h, cur_l, s)
        cand = (round(rr * 255), round(gg * 255), round(bb * 255))
        if contrast_ratio(relative_luminance(cand), bg_lum) >= min_ratio:
            return rgb_to_hex(cand)
        cur_l = max(0.08, min(0.95, cur_l + step))
    rr, gg, bb = colorsys.hls_to_rgb(h, cur_l, s)
    return rgb_to_hex((round(rr * 255), round(gg * 255), round(bb * 255)))


def compute_spatial_gradient_and_theme(
    srgb_images: list[Image.Image],
    slots_phys: list[tuple[int, int, int, int]],
    monitor: dict,
    settings: dict,
    layout_mode: str = "hud_and_gallery",
) -> tuple[dict, dict]:
    """Compute GPU spatial gradient control points (max 8 anchors) and WCAG AA adaptive theme."""
    W, H = monitor["physical_w"], monitor["physical_h"]
    hud_rect, gallery_rect = compute_layout_geometry(monitor, settings, layout_mode=layout_mode)
    has_hud = (layout_mode != "gallery_only" and hud_rect[2] > 0)

    lums = []
    for img in srgb_images[:3]:
        tiny = img.resize((24, 24), Image.Resampling.BILINEAR).convert("RGB")
        px = _image_pixels(tiny)
        avg = (sum(p[0] for p in px) / len(px), sum(p[1] for p in px) / len(px), sum(p[2] for p in px) / len(px))
        lums.append(relative_luminance(avg))
    avg_lum = sum(lums) / max(1, len(lums))
    dark_mode = avg_lum <= 0.44

    raw_anchors = []
    used_hues: list[float] = []

    def _add_anchor(crop: Image.Image, nx: float, ny: float, weight: float):
        cands = _extract_ambient_tones(crop)
        chosen = _pick_distinct_tone(cands, used_hues)
        used_hues.append(chosen[0])
        raw_anchors.append((nx, ny, chosen, weight))

    if len(srgb_images) == 1:
        img = srgb_images[0]
        sx, sy, sw, sh = slots_phys[0]
        iw, ih = img.size
        zones = [
            (img.crop((0, 0, iw // 2, ih // 2)), (sx + sw * 0.20) / W, (sy + sh * 0.18) / H, 1.15),
            (img.crop((iw // 2, 0, iw, ih // 2)), (sx + sw * 0.85) / W, (sy + sh * 0.20) / H, 1.15),
            (img.crop((0, ih // 2, iw // 2, ih)), (sx + sw * 0.20) / W, (sy + sh * 0.84) / H, 1.10),
            (img.crop((iw // 2, ih // 2, iw, ih)), (sx + sw * 0.85) / W, (sy + sh * 0.84) / H, 1.10),
        ]
        for crop, nx, ny, weight in zones:
            _add_anchor(crop, nx, ny, weight)
    elif len(srgb_images) == 2:
        for img, (sx, sy, sw, sh) in zip(srgb_images, slots_phys):
            iw, ih = img.size
            nx = (sx + sw * 0.5) / W
            _add_anchor(img.crop((0, 0, iw, ih // 2)), nx, (sy + sh * 0.18) / H, 1.20)
            _add_anchor(img.crop((0, ih // 2, iw, ih)), nx, (sy + sh * 0.84) / H, 1.15)
    else:
        for img, (sx, sy, sw, sh) in zip(srgb_images, slots_phys):
            nx = (sx + sw * 0.5) / W
            ny = (sy + sh * 0.5) / H
            area_w = max(0.85, min(1.45, math.sqrt((sw * sh) / max(1.0, gallery_rect[2] * gallery_rect[3])) * 1.7))
            _add_anchor(img, nx, ny, area_w)

    ah, al, asat = raw_anchors[0][2]
    base_l = max(0.20, min(0.34, 0.20 + al * 0.16)) if dark_mode else max(0.62, min(0.79, 0.60 + al * 0.18))
    anchor_ref = (ah, base_l, max(0.30, min(0.55, asat * 0.88 + 0.12)))

    points = []
    for idx, (nx, ny, hls, w_pt) in enumerate(raw_anchors[:5]):
        r, g, b = _harmonize_hls(hls, anchor_ref, dark_mode, pull_strength=0.04 if idx == 0 else 0.08)
        points.append(dict(x=round(nx, 4), y=round(ny, 4), r=round(r / 255.0, 5), g=round(g / 255.0, 5), b=round(b / 255.0, 5), w=round(w_pt, 4)))

    if has_hud:
        hud_cx = (hud_rect[0] + hud_rect[2] * 0.36) / W
        hud_top_hls = raw_anchors[0][2]
        hud_bot_hls = raw_anchors[1][2] if len(raw_anchors) > 1 else raw_anchors[-1][2]
        for hy_pos, src_hls in ((0.22, hud_top_hls), (0.82, hud_bot_hls)):
            sh, _sl, ss = src_hls
            hl_t = max(0.13, min(0.25, base_l - 0.05)) if dark_mode else min(0.83, base_l + 0.05)
            hs_t = max(0.24, min(0.48, ss * 0.80 + 0.14))
            hr, hg, hb = colorsys.hls_to_rgb(sh, hl_t, hs_t)
            points.append(dict(x=round(hud_cx, 4), y=hy_pos, r=round(hr, 5), g=round(hg, 5), b=round(hb, 5), w=1.05))

    # Evaluate effective HUD luminance analytically matching the HLSL RBF + left scrim
    hud_right = (hud_rect[0] + hud_rect[2]) if has_hud else 0
    fade_end = min(W, hud_right + max(180, int(W * 0.12))) if has_hud else 0
    scrim_strength = 0.62 if has_hud else 0.0
    max_a = ((0.44 if dark_mode else 0.50) * scrim_strength) if has_hud else 0.0
    tint_rgb = (8.0, 12.0, 18.0) if dark_mode else (255.0, 255.0, 255.0)
    aspect = W / max(1, H)
    inv_2sig2 = 1.0 / (2.0 * 0.36 * 0.36)

    eval_rect = hud_rect if has_hud else gallery_rect
    samples = []
    for sy_i in range(6):
        ny = (eval_rect[1] + eval_rect[3] * (sy_i + 0.5) / 6.0) / H
        for sx_i in range(4):
            px_x = eval_rect[0] + eval_rect[2] * (sx_i + 0.5) / 4.0
            nx = px_x / W
            sr = sg = sb = sw_sum = 0.0
            for pt in points:
                dx = (nx - pt["x"]) * aspect
                dy = ny - pt["y"]
                wv = pt["w"] * math.exp(-(dx * dx + dy * dy) * inv_2sig2) + 1e-6
                sr += pt["r"] * 255.0 * wv
                sg += pt["g"] * 255.0 * wv
                sb += pt["b"] * 255.0 * wv
                sw_sum += wv
            cr, cg, cb = sr / sw_sum, sg / sw_sum, sb / sw_sum
            if px_x <= hud_right * 0.72:
                a = max_a
            else:
                u = (px_x - hud_right * 0.72) / max(1.0, fade_end - hud_right * 0.72)
                smooth = 1.0 - (3.0 * u * u - 2.0 * u * u * u)
                a = max_a * max(0.0, smooth)
            samples.append((
                cr * (1.0 - a) + tint_rgb[0] * a,
                cg * (1.0 - a) + tint_rgb[1] * a,
                cb * (1.0 - a) + tint_rgb[2] * a,
            ))
    avg_hud_rgb = (
        sum(p[0] for p in samples) / len(samples),
        sum(p[1] for p in samples) / len(samples),
        sum(p[2] for p in samples) / len(samples),
    )
    eff_lum = relative_luminance(avg_hud_rgb)

    if dark_mode:
        text_hex, muted_hex = "FFFFFF", "D6DFE8"
        warning_hex, critical_hex = "FFCF70", "FF667D"
        card_fill_alpha, card_stroke_alpha = 0.14, 0.52
    else:
        text_hex, muted_hex = "141A21", "384450"
        warning_hex, critical_hex = "A15C00", "BE123C"
        card_fill_alpha, card_stroke_alpha = 0.24, 0.44

    fallback_theme = settings.get("theme", {})
    raw_accent = extract_dominant_accent(srgb_images[0], fallback_theme.get("accent", "FF83AB"))
    accent_hex = tune_accent_for_contrast(raw_accent, eff_lum, dark_mode)
    text_cr = contrast_ratio(relative_luminance(hex_to_rgb(text_hex)), eff_lum)
    accent_cr = contrast_ratio(relative_luminance(hex_to_rgb(accent_hex)), eff_lum)

    gradient = dict(
        dark_mode=dark_mode,
        sigma=0.36,
        hud_right_norm=round(hud_right / W, 5),
        fade_end_norm=round(fade_end / W, 5),
        scrim_max_alpha=round(max_a, 5),
        anchors=points,
    )
    theme = dict(
        mode="dark" if dark_mode else "light",
        accent=accent_hex,
        text=text_hex,
        muted=muted_hex,
        warning=warning_hex,
        critical=critical_hex,
        card_fill_alpha=card_fill_alpha,
        card_stroke_alpha=card_stroke_alpha,
        luminance=round(eff_lum, 4),
        text_contrast=round(text_cr, 2),
        accent_contrast=round(accent_cr, 2),
    )
    return gradient, theme


# ---------------------------------------------------------------------------
# Frame Preparation, Disk Asset Emission & Single-Slot Background Prefetcher
# ---------------------------------------------------------------------------

def cleanup_old_bundles(frames_dir: Path, keep: int = 8) -> None:
    if not frames_dir.is_dir():
        return
    dirs = sorted(
        (p for p in frames_dir.iterdir() if p.is_dir() and p.name.startswith("b_")),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for stale in dirs[keep:]:
        shutil.rmtree(stale, ignore_errors=True)


DEFAULT_COUNT_WEIGHTS = [20.0, 30.0, 22.0, 14.0, 9.0, 5.0]
MAX_COLLAGE_CARDS = 6


def normalize_count_weights(raw_weights) -> list[float]:
    """Return a validated 6-element non-negative weight vector for 1..6 cards."""
    if isinstance(raw_weights, (list, tuple)) and len(raw_weights) >= 1:
        cleaned = []
        for i in range(MAX_COLLAGE_CARDS):
            if i < len(raw_weights):
                try:
                    v = float(raw_weights[i])
                    cleaned.append(max(0.0, v) if math.isfinite(v) else 0.0)
                except (TypeError, ValueError):
                    cleaned.append(0.0)
            else:
                cleaned.append(0.0)
        if sum(cleaned) > 0.0:
            return cleaned
    return list(DEFAULT_COUNT_WEIGHTS)


def apply_effective_max_cards(weights: list[float], max_cards: int) -> list[float]:
    """Clamp 1..6 card count weights to photo_wall effective_max_cards per spec §4.2."""
    limit = max(1, min(6, int(max_cards)))
    clamped = [w if idx < limit else 0.0 for idx, w in enumerate(weights)]
    if sum(clamped) <= 0.0:
        clamped = [1.0 if idx < limit else 0.0 for idx in range(6)]
    return clamped


def load_v2_layout(cfg_dir: Path) -> dict | None:
    """Load v2 layout.json from cfg_dir when present and schema_version == 2."""
    doc = read_json(Path(cfg_dir) / "layout.json")
    if isinstance(doc, dict) and doc.get("schema_version") == wp.SCHEMA_VERSION and isinstance(doc.get("monitors"), dict):
        return doc
    return None


def prepare_next_frame(
    lib: MediaLibrary,
    geocoder: ReverseGeocoder,
    settings: dict,
    cache: Path,
    on_geo_resolved=None,
    monitor: dict | None = None,
    layout_mode: str = "hud_and_gallery",
    allow_video: bool = True,
    force_video: bool = False,
    v2_mon_layout: dict | None = None,
) -> dict:
    t_start = time.perf_counter()
    pf_cfg = settings.get("photo_frame", {})
    if monitor is None:
        monitor = query_primary_monitor()
    mscale = monitor["scale"]
    W, H = monitor["physical_w"], monitor["physical_h"]

    v2_grid_payload = None
    effective_max_cards = 6
    if isinstance(v2_mon_layout, dict) and v2_mon_layout.get("enabled"):
        pw_info = v2_mon_layout.get("photo_wall")
        if isinstance(pw_info, dict) and isinstance(pw_info.get("rect_phys"), dict):
            rp = pw_info["rect_phys"]
            gallery_rect = (int(rp["x"]), int(rp["y"]), int(rp["w"]), int(rp["h"]))
            effective_max_cards = int(pw_info.get("effective_max_cards") or 6)
        else:
            _, gallery_rect = compute_layout_geometry(monitor, settings, layout_mode="gallery_only")
        hud_rect = (0, 0, 0, 0)
        grid_info = v2_mon_layout.get("grid") or {}
        radius_phys = max(16, int(grid_info.get("corner_radius_px") or round(22 * mscale)))
        v2_grid_payload = dict(
            grid=grid_info,
            photo_wall=pw_info,
            widgets=v2_mon_layout.get("widgets") or [],
            reserved_zones=v2_mon_layout.get("reserved_zones") or [],
            scrim_max_alpha=0.0,
            corner_radius_px=radius_phys,
        )
    else:
        hud_rect, gallery_rect = compute_layout_geometry(monitor, settings, layout_mode=layout_mode)
        radius_phys = max(16, round(22 * mscale))
    lang = str(pf_cfg.get("geocode_language") or "en")
    include_videos = bool(pf_cfg.get("include_videos", True)) and bool(allow_video)
    video_prob = max(0.0, min(1.0, float(pf_cfg.get("video_probability", 0.22))))
    boomerang_enabled = bool(pf_cfg.get("boomerang_enabled", True))
    boomerang_max_sec = max(1.0, min(30.0, float(pf_cfg.get("boomerang_max_seconds", 5.0))))
    mon_tag = re.sub(r"[^A-Za-z0-9]", "", monitor.get("connector", "D1"))
    bundle_id = f"b_{mon_tag}_{int(time.time() * 1000)}_{random.randint(100, 999)}"
    bundle_dir = cache / "frames" / bundle_id
    bundle_dir.mkdir(parents=True, exist_ok=True)

    weights = apply_effective_max_cards(normalize_count_weights(pf_cfg.get("count_weights")), effective_max_cards)
    count = random.choices([1, 2, 3, 4, 5, 6], weights=weights, k=1)[0]

    # Unified Video-in-Collage: at most 1 live video card across ALL monitors!
    want_video = include_videos and bool(lib.videos) and (force_video or not lib.photos or random.random() < video_prob)
    combined: list[dict] = []
    if want_video:
        picked_v = lib.pick_video()
        if picked_v is not None:
            v_entry, v_info, v_still = picked_v
            combined.append(dict(
                kind="video",
                entry=v_entry,
                vinfo=v_info,
                srgb=v_still,
                base=v_still,
                gainmap=None,
                colorspace="srgb",
                orig_size=v_still.size,
            ))

    need_photos = max(0, count - len(combined))
    if need_photos > 0 and lib.photos:
        for p_item in lib.pick_photos(need_photos):
            p_item["kind"] = "photo"
            combined.append(p_item)

    if not combined and include_videos and lib.videos:
        picked_v = lib.pick_video()
        if picked_v is not None:
            v_entry, v_info, v_still = picked_v
            combined.append(dict(
                kind="video",
                entry=v_entry,
                vinfo=v_info,
                srgb=v_still,
                base=v_still,
                gainmap=None,
                colorspace="srgb",
                orig_size=v_still.size,
            ))

    if not combined:
        raise RuntimeError("No readable photos or videos found in source directory")

    # Randomize slot order before solving so the video card is not always stuck in slot 0
    if len(combined) > 1:
        random.shuffle(combined)

    gap_phys = max(14, round(20 * mscale))
    ordered, slots = solve_collage(combined, gallery_rect, gap_phys)
    grad_mode = "gallery_only" if v2_grid_payload is not None else layout_mode
    gradient, theme = compute_spatial_gradient_and_theme(
        [it["srgb"] for it in ordered], slots, monitor, settings, layout_mode=grad_mode
    )
    if v2_grid_payload is not None:
        gradient["scrim_max_alpha"] = 0.0
        gradient["hud_right_norm"] = 0.0
        gradient["fade_end_norm"] = 0.0

    items_meta = []
    video_slot_index: int | None = None
    video_payload = None

    for idx, (it, (sx, sy, sw, sh)) in enumerate(zip(ordered, slots)):
        fitted = ImageOps.contain(it["base"], (sw, sh), Image.Resampling.LANCZOS).convert("RGBA")
        cw, ch = fitted.size
        if it.get("kind") == "video":
            # Ensure even pixel dimensions for hardware/YUV video decoders
            ew = max(16, cw & ~1)
            eh = max(16, ch & ~1)
            if (ew, eh) != (cw, ch):
                fitted = fitted.resize((ew, eh), Image.Resampling.LANCZOS)
                cw, ch = ew, eh
        px = sx + (sw - cw) // 2
        py = sy + (sh - ch) // 2

        base_raw = bundle_dir / f"card_{idx}.rgba"
        atomic_write_bytes(base_raw, fitted.tobytes())

        slot_phys = dict(x=px, y=py, w=cw, h=ch)
        slot_logical = dict(x=round(px / mscale), y=round(py / mscale), w=round(cw / mscale), h=round(ch / mscale))

        if it.get("kind") == "video":
            meta = extract_video_metadata(
                Path(it["entry"]["path"]),
                it["vinfo"],
                geocoder,
                lang,
                allow_network=False,
                on_geo_resolved=on_geo_resolved,
            )
            meta["slot"] = slot_logical
            meta["slot_phys"] = slot_phys
            meta["base_rgba_path"] = str(base_raw)
            meta["base_w"] = cw
            meta["base_h"] = ch
            meta["colorspace"] = "srgb"
            meta["gainmap_path"] = ""
            vid_dur = float(meta.get("duration") or 0.0)
            is_boom = bool(boomerang_enabled and 0.0 < vid_dur <= boomerang_max_sec)
            meta["boomerang"] = is_boom
            if video_slot_index is None:
                video_slot_index = idx
                video_payload = dict(
                    path=it["entry"]["path"],
                    slot_index=idx,
                    transfer=meta.get("video_transfer") or "",
                    boomerang=is_boom,
                    is_still=False,
                    muted=True,
                    duration=vid_dur,
                    slot=slot_logical,
                    slot_phys=slot_phys,
                    radius=round(radius_phys / mscale),
                    hdr_video_mode=str(pf_cfg.get("hdr_video_mode") or "tonemap"),
                )
        else:
            gm_path_str = ""
            is_hdr = False
            if it.get("gainmap") is not None:
                gm_resized = it["gainmap"].convert("L").resize((cw, ch), Image.Resampling.LANCZOS)
                gm_raw = bundle_dir / f"card_{idx}.gain"
                atomic_write_bytes(gm_raw, gm_resized.tobytes())
                gm_path_str = str(gm_raw)
                is_hdr = True

            meta = extract_photo_metadata(
                Path(it["entry"]["path"]),
                geocoder,
                lang,
                allow_network=False,
                on_geo_resolved=on_geo_resolved,
                img_size=it["orig_size"],
                is_hdr=is_hdr,
            )
            meta["slot"] = slot_logical
            meta["slot_phys"] = slot_phys
            meta["base_rgba_path"] = str(base_raw)
            meta["base_w"] = cw
            meta["base_h"] = ch
            meta["colorspace"] = it["colorspace"]
            meta["gainmap_path"] = gm_path_str

        items_meta.append(meta)

    payload = dict(
        version=6,
        bundle_id=bundle_id,
        updated_at=0.0,
        mode="video" if (len(items_meta) == 1 and video_slot_index == 0) else "collage",
        layout_mode=layout_mode,
        monitor=monitor["connector"],
        width=W,
        height=H,
        scale=mscale,
        hud_rect_phys=dict(x=hud_rect[0], y=hud_rect[1], w=hud_rect[2], h=hud_rect[3]),
        radius_phys=radius_phys,
        crossfade_ms=int(pf_cfg.get("crossfade_ms", 1400)),
        gradient=gradient,
        theme=theme,
        video=video_payload,
        video_slot_index=video_slot_index,
        items=items_meta,
        v2_grid=v2_grid_payload,
    )
    return dict(payload=payload, prep_ms=round((time.perf_counter() - t_start) * 1000.0, 1))


class FramePrefetcher:
    def __init__(self, lib: MediaLibrary, geocoder: ReverseGeocoder, cache: Path, on_geo_resolved, monitor: dict, layout_mode: str, v2_mon_layout: dict | None = None):
        self.lib = lib
        self.geocoder = geocoder
        self.cache = cache
        self.on_geo_resolved = on_geo_resolved
        self.monitor = monitor
        self.layout_mode = layout_mode
        self.v2_mon_layout = v2_mon_layout
        self._lock = threading.Lock()
        self._ready: dict | None = None
        self._thread: threading.Thread | None = None

    def configure(self, monitor: dict, layout_mode: str, v2_mon_layout: dict | None = None) -> None:
        with self._lock:
            if (
                monitor["connector"] != self.monitor["connector"]
                or layout_mode != self.layout_mode
                or monitor["physical_w"] != self.monitor["physical_w"]
                or v2_mon_layout != self.v2_mon_layout
            ):
                self.monitor = monitor
                self.layout_mode = layout_mode
                self.v2_mon_layout = v2_mon_layout
                self._ready = None

    def start(self, settings: dict, allow_video: bool = True) -> None:
        with self._lock:
            if self._ready is not None or (self._thread and self._thread.is_alive()):
                return
            snap = json.loads(json.dumps(settings))
            mon = dict(self.monitor)
            lmode = self.layout_mode
            v2_ml = json.loads(json.dumps(self.v2_mon_layout)) if self.v2_mon_layout is not None else None
            t = threading.Thread(
                target=self._worker, args=(snap, mon, lmode, allow_video, v2_ml),
                daemon=True, name=f"luminadesk-prefetch-{mon['connector']}",
            )
            self._thread = t
            t.start()

    def _worker(self, settings: dict, mon: dict, lmode: str, allow_video: bool, v2_ml: dict | None = None) -> None:
        try:
            bundle = prepare_next_frame(
                self.lib, self.geocoder, settings, self.cache,
                on_geo_resolved=self.on_geo_resolved, monitor=mon, layout_mode=lmode,
                allow_video=allow_video, v2_mon_layout=v2_ml,
            )
            with self._lock:
                if self.layout_mode == lmode and self.monitor["connector"] == mon["connector"]:
                    self._ready = bundle
            LOG.info("Prefetched %s (%s) in %.1f ms", mon["connector"], lmode, bundle["prep_ms"])
        except Exception as err:
            LOG.debug("Prefetch failed for %s: %s", mon["connector"], err)

    def take(self, settings: dict, allow_video: bool = True, force_video: bool = False) -> dict:
        with self._lock:
            ready = self._ready
            self._ready = None
            t = self._thread
            mon = dict(self.monitor)
            lmode = self.layout_mode
            v2_ml = json.loads(json.dumps(self.v2_mon_layout)) if self.v2_mon_layout is not None else None
        if ready is None and t and t.is_alive():
            t.join(timeout=8.0)
            with self._lock:
                ready = self._ready
                self._ready = None
        if ready is not None:
            has_vid = any(it.get("kind") == "video" for it in (ready["payload"].get("items") or []))
            if (allow_video or not has_vid) and (not force_video or has_vid):
                return ready
        return prepare_next_frame(
            self.lib, self.geocoder, settings, self.cache,
            on_geo_resolved=self.on_geo_resolved, monitor=mon, layout_mode=lmode,
            allow_video=allow_video, force_video=force_video, v2_mon_layout=v2_ml,
        )


def monitor_frame_path(cache: Path, connector: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_-]", "", connector) or "DISPLAY1"
    return cache / f"frame_{safe}.json"


def resolve_monitor_modes(settings: dict, monitors: list[dict]) -> dict[str, str]:
    cfg_mons = settings.get("monitors") or {}
    modes: dict[str, str] = {}
    for m in monitors:
        name = m["connector"]
        entry = cfg_mons.get(name)
        if isinstance(entry, dict) and entry.get("mode") in ("hud_and_gallery", "gallery_only", "off"):
            modes[name] = entry["mode"]
        else:
            modes[name] = "hud_and_gallery" if m["primary"] else "off"
    return modes


def _poll_ctrl_commands(ctrl_dir: Path) -> list[str]:
    cmds = []
    if not ctrl_dir.is_dir():
        return cmds
    for p in sorted(ctrl_dir.glob("cmd_*.txt")):
        try:
            txt = p.read_text(encoding="utf-8").strip()
            p.unlink(missing_ok=True)
            if txt:
                cmds.append(txt)
        except OSError:
            pass
    return cmds


def send_control(cache: Path, cmd: str) -> int:
    ctrl_dir = cache / "ctrl"
    ctrl_dir.mkdir(parents=True, exist_ok=True)
    target = ctrl_dir / f"cmd_{int(time.time() * 1000)}_{random.randint(100, 999)}.txt"
    atomic_write(target, cmd.strip() + "\n")
    return 0


class RotationScheduler:
    """Per-monitor countdown timer that freezes while occluded/paused and adds a calm reveal grace window."""

    def __init__(self, reveal_grace_seconds: float = 15.0):
        self.reveal_grace_seconds = float(reveal_grace_seconds)
        self.remaining: dict[str, float] = {}
        self.was_paused: dict[str, bool] = {}

    def trigger_now(self, monitor_name: str) -> None:
        self.remaining[monitor_name] = 0.0

    def reset(self, monitor_name: str, interval: float) -> None:
        self.remaining[monitor_name] = max(1.0, float(interval))

    def step(self, active_names: list[str], paused_names: set[str], interval: float, dt_sec: float) -> list[str]:
        due: list[str] = []
        dt_clamped = max(0.0, min(float(dt_sec), 5.0))
        grace = min(self.reveal_grace_seconds, max(1.0, float(interval)))
        for name in active_names:
            is_paused = name in paused_names
            if name not in self.remaining:
                self.remaining[name] = 0.0
                self.was_paused[name] = is_paused
                due.append(name)
                continue
            prev_paused = self.was_paused.get(name, False)
            self.was_paused[name] = is_paused
            if is_paused:
                # Freeze countdown completely while covered, locked, or paused
                continue
            if prev_paused and self.remaining[name] > 0.0:
                # Calm grace window after uncovering a maximized window so wallpaper never snaps abruptly
                self.remaining[name] = max(self.remaining[name], grace)
                continue
            self.remaining[name] -= dt_clamped
            if self.remaining[name] <= 0.0:
                due.append(name)
        return due


def pick_fair_video_monitor(due_names: list[str], all_active_names: list[str], bag: list[str]) -> str | None:
    """Fair shuffle-bag monitor picker so videos distribute evenly across all active displays.

    Guarantees no monitor suffers long streaks while keeping order natural and non-robotic.
    """
    if not due_names:
        return None
    active_set = set(all_active_names)
    bag[:] = [m for m in bag if m in active_set]
    due_set = set(due_names)
    for idx, m in enumerate(bag):
        if m in due_set:
            return bag.pop(idx)
    # Refill bag with all active monitors in shuffled order
    refill = list(all_active_names)
    random.shuffle(refill)
    bag.extend(refill)
    for idx, m in enumerate(bag):
        if m in due_set:
            return bag.pop(idx)
    return random.choice(due_names)


def run_daemon(
    root: Path,
    cache: Path,
    once: bool = False,
    get_paused_monitors=None,
    config_dir: Path | None = None,
) -> None:
    cache.mkdir(parents=True, exist_ok=True)
    ctrl_dir = cache / "ctrl"
    ctrl_dir.mkdir(parents=True, exist_ok=True)
    cfg_dir = col.resolve_config_dir(root, config_dir)
    settings_path = cfg_dir / "settings.json"
    geocoder = ReverseGeocoder(cache / "geocode_cache.json")
    lib = MediaLibrary()

    payload_lock = threading.Lock()
    current_payloads: dict[str, dict] = {}
    prefetchers: dict[str, FramePrefetcher] = {}
    scheduler = RotationScheduler(reveal_grace_seconds=15.0)
    video_mon_bag: list[str] = []
    stopped = False

    def stop(*_):
        nonlocal stopped
        stopped = True

    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)

    def make_geo_cb(mon_name: str, is_primary: bool):
        def _cb(geo_key: str, place: str):
            with payload_lock:
                cur = current_payloads.get(mon_name)
                if not cur:
                    return
                changed = False
                for it in cur.get("items") or []:
                    if it.get("geo_key") == geo_key and it.get("location") != place:
                        it["location"] = place
                        changed = True
                if changed:
                    txt = json.dumps(cur, ensure_ascii=False, indent=2) + "\n"
                    atomic_write(monitor_frame_path(cache, mon_name), txt)
                    if is_primary:
                        atomic_write(cache / "frame.json", txt)
        return _cb

    last_settings_mt = 0.0
    last_layout_mt = 0.0
    layout_path = cfg_dir / "layout.json"
    settings = col.load_settings(root, cfg_dir)
    monitors = query_all_monitors()

    def _resolve_active_layouts(cfg: dict, mons: list[dict]) -> tuple[dict[str, str], dict[str, dict | None]]:
        v2_doc = load_v2_layout(cfg_dir)
        if v2_doc is not None:
            solved = gs.solve_layout(v2_doc, mons, os_name="windows")
            out_modes: dict[str, str] = {}
            out_v2: dict[str, dict | None] = {}
            for m_item in mons:
                cname = m_item["connector"]
                mres = solved["monitors"].get(cname)
                if not mres or not mres.get("enabled"):
                    out_modes[cname] = "off"
                    out_v2[cname] = None
                else:
                    out_modes[cname] = "v2_grid" if (mres.get("widgets") or []) else "gallery_only"
                    out_v2[cname] = mres
            return out_modes, out_v2
        base_modes = resolve_monitor_modes(cfg, mons)
        return base_modes, {m_item["connector"]: None for m_item in mons}

    modes, v2_mon_layouts = _resolve_active_layouts(settings, monitors)
    if layout_path.is_file():
        last_layout_mt = layout_path.stat().st_mtime

    def _payload_has_video(payload: dict | None) -> bool:
        return bool(payload and any(it.get("kind") == "video" for it in (payload.get("items") or [])))

    def _other_monitor_has_video(exclude_name: str, active_list: list[dict]) -> bool:
        with payload_lock:
            for m_other in active_list:
                oname = m_other["connector"]
                if oname != exclude_name and _payload_has_video(current_payloads.get(oname)):
                    return True
        return False

    def _commit_monitor(
        mon: dict,
        lmode: str,
        cfg: dict,
        allow_video: bool = True,
        force_video: bool = False,
        prefetch_allow_video: bool | None = None,
    ) -> bool:
        name = mon["connector"]
        v2_ml = v2_mon_layouts.get(name)
        pf_inst = prefetchers.get(name)
        if pf_inst is None:
            pf_inst = FramePrefetcher(lib, geocoder, cache, make_geo_cb(name, mon["primary"]), mon, lmode, v2_mon_layout=v2_ml)
            prefetchers[name] = pf_inst
        else:
            pf_inst.configure(mon, lmode, v2_mon_layout=v2_ml)

        t_c = time.perf_counter()
        bundle = pf_inst.take(cfg, allow_video=allow_video, force_video=force_video)
        payload = bundle["payload"]
        payload["updated_at"] = time.time()
        txt = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        with payload_lock:
            current_payloads[name] = payload
            atomic_write(monitor_frame_path(cache, name), txt)
            if mon["primary"]:
                atomic_write(cache / "frame.json", txt)
        cleanup_old_bundles(cache / "frames", keep=10)
        n_vid = sum(1 for it in payload["items"] if it.get("kind") == "video")
        n_pho = len(payload["items"]) - n_vid
        LOG.info(
            "Committed %s [%s] (%d photo + %d video, HDR=%s) in %.1f ms (prep %.1f ms)",
            name, lmode, n_pho, n_vid,
            any(it.get("is_hdr") for it in payload["items"]),
            (time.perf_counter() - t_c) * 1000.0, bundle["prep_ms"],
        )
        if not once:
            pf_allow = allow_video if prefetch_allow_video is None else prefetch_allow_video
            pf_inst.start(cfg, allow_video=pf_allow)
        return n_vid > 0

    def _commit_synced(active_mons: list[dict], cfg: dict):
        """Generate ONE shared media group (photos + optional live video) and lay it out for every active monitor."""
        if not active_mons:
            return
        prim = next((m for m in active_mons if m["primary"]), active_mons[0])
        prim_name = prim["connector"]
        prim_mode = modes.get(prim_name, "hud_and_gallery")
        _commit_monitor(prim, prim_mode, cfg)
        base_payload = current_payloads.get(prim_name)
        if not base_payload:
            return
        base_items = base_payload.get("items") or []
        for m in active_mons:
            name = m["connector"]
            if name == prim_name:
                continue
            lmode = modes.get(name, "gallery_only")
            try:
                W, H = m["physical_w"], m["physical_h"]
                mscale = m["scale"]
                v2_ml = v2_mon_layouts.get(name)
                v2_grid_payload = None
                if isinstance(v2_ml, dict) and v2_ml.get("enabled"):
                    pw_info = v2_ml.get("photo_wall")
                    if isinstance(pw_info, dict) and isinstance(pw_info.get("rect_phys"), dict):
                        rp = pw_info["rect_phys"]
                        gallery_rect = (int(rp["x"]), int(rp["y"]), int(rp["w"]), int(rp["h"]))
                    else:
                        _, gallery_rect = compute_layout_geometry(m, cfg, layout_mode="gallery_only")
                    hud_rect = (0, 0, 0, 0)
                    grid_info = v2_ml.get("grid") or {}
                    radius_phys = max(16, int(grid_info.get("corner_radius_px") or round(22 * mscale)))
                    v2_grid_payload = dict(
                        grid=grid_info,
                        photo_wall=pw_info,
                        widgets=v2_ml.get("widgets") or [],
                        reserved_zones=v2_ml.get("reserved_zones") or [],
                        scrim_max_alpha=0.0,
                        corner_radius_px=radius_phys,
                    )
                else:
                    hud_rect, gallery_rect = compute_layout_geometry(m, cfg, layout_mode=lmode)
                    radius_phys = max(16, round(22 * mscale))
                mon_tag = re.sub(r"[^A-Za-z0-9]", "", name)
                bid = f"b_{mon_tag}_{int(time.time() * 1000)}_{random.randint(100, 999)}"
                bdir = cache / "frames" / bid
                bdir.mkdir(parents=True, exist_ok=True)
                decoded = []
                for bi in base_items:
                    p = Path(bi["path"])
                    if bi.get("kind") == "video":
                        vinfo = probe_video_info(p)
                        still = extract_video_frame(p, vinfo)
                        decoded.append(dict(
                            kind="video", entry={"path": str(p)}, vinfo=vinfo,
                            srgb=still, base=still, gainmap=None, colorspace="srgb",
                            orig_size=still.size, orig_meta=bi,
                        ))
                    else:
                        srgb_img, base_img, gm, cs = decode_photo_with_hdr(p)
                        decoded.append(dict(
                            kind="photo", entry={"path": str(p)},
                            srgb=srgb_img, base=base_img, gainmap=gm, colorspace=cs,
                            orig_size=base_img.size, orig_meta=bi,
                        ))
                if not decoded:
                    continue
                gap_phys = max(14, round(20 * mscale))
                ordered, slots = solve_collage(decoded, gallery_rect, gap_phys)
                grad_mode = "gallery_only" if v2_grid_payload is not None else lmode
                gradient, theme = compute_spatial_gradient_and_theme([it["srgb"] for it in ordered], slots, m, cfg, layout_mode=grad_mode)
                if v2_grid_payload is not None:
                    gradient["scrim_max_alpha"] = 0.0
                    gradient["hud_right_norm"] = 0.0
                    gradient["fade_end_norm"] = 0.0
                items_meta = []
                v_slot_idx = None
                vid_obj = None
                for idx_i, (it, (sx, sy, sw, sh)) in enumerate(zip(ordered, slots)):
                    fitted = ImageOps.contain(it["base"], (sw, sh), Image.Resampling.LANCZOS).convert("RGBA")
                    cw, ch = fitted.size
                    if it.get("kind") == "video":
                        ew = max(16, cw & ~1)
                        eh = max(16, ch & ~1)
                        if (ew, eh) != (cw, ch):
                            fitted = fitted.resize((ew, eh), Image.Resampling.LANCZOS)
                            cw, ch = ew, eh
                    px = sx + (sw - cw) // 2
                    py = sy + (sh - ch) // 2
                    braw = bdir / f"card_{idx_i}.rgba"
                    atomic_write_bytes(braw, fitted.tobytes())
                    gm_str = ""
                    if it.get("gainmap") is not None:
                        graw = bdir / f"card_{idx_i}.gain"
                        atomic_write_bytes(graw, it["gainmap"].convert("L").resize((cw, ch), Image.Resampling.LANCZOS).tobytes())
                        gm_str = str(graw)
                    meta = dict(it["orig_meta"])
                    slot_phys = dict(x=px, y=py, w=cw, h=ch)
                    slot_log = dict(x=round(px / mscale), y=round(py / mscale), w=round(cw / mscale), h=round(ch / mscale))
                    meta.update(slot=slot_log, slot_phys=slot_phys, base_rgba_path=str(braw), base_w=cw, base_h=ch, gainmap_path=gm_str)
                    items_meta.append(meta)
                    if it.get("kind") == "video" and v_slot_idx is None:
                        v_slot_idx = idx_i
                        vid_obj = dict(
                            path=it["entry"]["path"],
                            slot_index=idx_i,
                            transfer=meta.get("video_transfer") or "",
                            boomerang=bool(meta.get("boomerang", False)),
                            is_still=False,
                            muted=True,
                            duration=float(meta.get("duration") or 0.0),
                            slot=slot_log,
                            slot_phys=slot_phys,
                            radius=round(radius_phys / mscale),
                            hdr_video_mode=str(cfg.get("photo_frame", {}).get("hdr_video_mode") or "tonemap"),
                        )
                payload = dict(
                    base_payload, bundle_id=bid, updated_at=time.time(), layout_mode=lmode,
                    monitor=name, width=W, height=H, scale=mscale,
                    hud_rect_phys=dict(x=hud_rect[0], y=hud_rect[1], w=hud_rect[2], h=hud_rect[3]),
                    radius_phys=radius_phys, gradient=gradient, theme=theme,
                    video=vid_obj, video_slot_index=v_slot_idx, items=items_meta,
                    v2_grid=v2_grid_payload,
                )
                txt = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
                with payload_lock:
                    current_payloads[name] = payload
                    atomic_write(monitor_frame_path(cache, name), txt)
            except Exception as err:
                LOG.error("Failed synced frame for %s: %s", name, err)

    prev_tick = time.monotonic()
    while not stopped:
        layout_changed = False
        if layout_path.is_file():
            lmt = layout_path.stat().st_mtime
            if lmt != last_layout_mt:
                last_layout_mt = lmt
                layout_changed = True
        elif last_layout_mt != 0.0:
            last_layout_mt = 0.0
            layout_changed = True

        settings_changed = False
        if settings_path.is_file():
            mt = settings_path.stat().st_mtime
            if mt != last_settings_mt:
                last_settings_mt = mt
                new_s = read_json(settings_path)
                if isinstance(new_s, dict):
                    settings = new_s
                    settings_changed = True

        if settings_changed or layout_changed:
            monitors = query_all_monitors()
            new_modes, new_v2 = _resolve_active_layouts(settings, monitors)
            for m in monitors:
                mn = m["connector"]
                if layout_changed or new_modes.get(mn) != modes.get(mn) or new_v2.get(mn) != v2_mon_layouts.get(mn):
                    scheduler.trigger_now(mn)
            modes = new_modes
            v2_mon_layouts = new_v2
            for pf_inst in prefetchers.values():
                with pf_inst._lock:
                    pf_inst._ready = None

        pf_cfg = settings.get("photo_frame", {})
        raw_src = str(pf_cfg.get("source_dir") or "assets/demo/photos")
        src = Path(raw_src)
        if not src.is_absolute():
            src = (root / src).resolve()
        demo_dir = (root / "assets" / "demo" / "photos").resolve()

        if not src.is_dir() and once:
            LOG.warning("Source directory not found: %s", src)
            raise RuntimeError(f"Source directory not found: {src}")

        now = time.monotonic()
        periodic_recovery = (lib.cloud_placeholder_count > 0 or lib.using_demo_fallback) and (now - lib.last_scan_mono) >= 60.0
        need_rescan = (
            lib.configured_source_dir != src
            or not lib.has_usable_media()
            or periodic_recovery
        )
        if need_rescan:
            was_fallback = lib.using_demo_fallback
            lib.scan(src, fallback_demo_dir=demo_dir, cache=cache, clear_bad_paths=periodic_recovery)
            if was_fallback and not lib.using_demo_fallback:
                LOG.info("Local media is now available in %s; switching back from demo fallback.", src)
                for pf_inst in prefetchers.values():
                    with pf_inst._lock:
                        pf_inst._ready = None
                for m in monitors:
                    if modes.get(m["connector"]) != "off":
                        scheduler.trigger_now(m["connector"])
            if not lib.photos and not lib.videos:
                if once:
                    raise RuntimeError(f"No readable photos or videos found in: {src}")
                time.sleep(5)
                prev_tick = time.monotonic()
                continue

        interval = max(15.0, float(pf_cfg.get("interval_seconds", 600)))
        dt_sec = max(0.0, now - prev_tick)
        prev_tick = now

        manual_triggers: set[str] = set()
        # Process control commands (next [MONITOR] / reload)
        for raw in _poll_ctrl_commands(ctrl_dir):
            parts = raw.split()
            cmd = parts[0] if parts else ""
            if cmd == "next":
                if len(parts) >= 2:
                    scheduler.trigger_now(parts[1])
                    manual_triggers.add(parts[1])
                else:
                    for m in monitors:
                        if modes.get(m["connector"]) != "off":
                            scheduler.trigger_now(m["connector"])
                            manual_triggers.add(m["connector"])
            elif cmd == "reload":
                last_settings_mt = 0.0
                last_layout_mt = 0.0
                for pf_inst in prefetchers.values():
                    with pf_inst._lock:
                        pf_inst._ready = None
                for m in monitors:
                    if modes.get(m["connector"]) != "off":
                        scheduler.trigger_now(m["connector"])
                        manual_triggers.add(m["connector"])

        sync_gallery = bool(
            (settings.get("photo_frame") or {}).get("sync_gallery", False)
            or (settings.get("monitors") or {}).get("sync_gallery", False)
        )
        active_mons = [m for m in monitors if modes.get(m["connector"], "off") != "off"]
        active_names = [m["connector"] for m in active_mons]
        paused_names = set(get_paused_monitors()) if (get_paused_monitors is not None and not once) else set()
        # Manual user clicks ('Next Photo' / 'reload') always execute immediately even if a monitor is paused
        effective_paused = paused_names - manual_triggers
        due_names = set(active_names) if once else set(scheduler.step(active_names, effective_paused, interval, dt_sec))

        if sync_gallery and len(active_mons) > 1:
            if once or bool(due_names):
                try:
                    _commit_synced(active_mons, settings)
                except Exception as err:
                    LOG.error("Failed synced compose: %s", err)
                for m in active_mons:
                    scheduler.reset(m["connector"], interval)
        else:
            due_mons = [m for m in active_mons if once or m["connector"] in due_names]
            if due_mons:
                inc_vid = bool(pf_cfg.get("include_videos", True)) and bool(lib.videos)
                vid_prob = max(0.0, min(1.0, float(pf_cfg.get("video_probability", 0.22))))
                # Global Single-Video Exclusivity across ALL monitors!
                # Check if any non-due (still-visible) monitor is ALREADY playing a video.
                due_set = {m["connector"] for m in due_mons}
                other_active_has_vid = any(
                    _payload_has_video(current_payloads.get(m["connector"]))
                    for m in active_mons
                    if m["connector"] not in due_set
                )
                video_winner: str | None = None
                if inc_vid and not other_active_has_vid and (not lib.photos or random.random() < vid_prob):
                    video_winner = pick_fair_video_monitor(
                        [m["connector"] for m in due_mons],
                        active_names,
                        video_mon_bag,
                    )

                for m in due_mons:
                    mn = m["connector"]
                    lmode = modes.get(mn, "off")
                    is_winner = (mn == video_winner)
                    try:
                        _commit_monitor(
                            m, lmode, settings,
                            allow_video=is_winner,
                            force_video=is_winner,
                            prefetch_allow_video=(len(active_mons) == 1),
                        )
                    except Exception as err:
                        LOG.error("Failed to compose frame for %s: %s", mn, err)
                    scheduler.reset(mn, interval)

        if once:
            return
        time.sleep(0.12)


def main() -> int:
    p = argparse.ArgumentParser(description="LuminaDesk Windows Gallery Engine")
    p.add_argument("--root", type=Path, default=ROOT)
    p.add_argument("--config-dir", type=Path, default=None)
    p.add_argument("--cache", type=Path, default=None)
    group = p.add_mutually_exclusive_group()
    group.add_argument("--once", action="store_true", help="Generate one frame bundle and exit")
    group.add_argument("--next", action="store_true", help="Advance running daemon to next group")
    args = p.parse_args()

    root_res = args.root.resolve()
    cache_res = col.resolve_cache_dir(root_res, args.cache)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        if args.next:
            return send_control(cache_res, "next")
        run_daemon(root_res, cache_res, once=args.once, config_dir=args.config_dir)
        return 0
    except Exception as err:
        LOG.error("%s", err)
        return 1


if __name__ == "__main__":
    sys.exit(main())
