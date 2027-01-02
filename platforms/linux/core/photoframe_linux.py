#!/usr/bin/env python3
"""LuminaDesk Linux Multi-Monitor Gallery Engine (v4 Shared Core).

Features:
- Per-monitor layout modes ('hud_and_gallery', 'gallery_only' zero-whitespace, 'off')
  plus optional dual-monitor 'sync_gallery'.
- Direct GNOME Mutter DisplayConfig D-Bus monitor geometry + native HDR ('color-mode')
  + sysfs CTA-861 EDID peak-luminance calibration (203 nits BT.2408 PQ reference white).
- 1-6 card weighted collage solver + 64-bit dHash anti-burst guard (via core/collage_core.py).
- Unified Video-in-Collage (max 1 live video across all monitors via Fair Shuffle-Bag)
  + IG-style Boomerang ping-pong loop for short clips & Live Photos.
- Direct ctypes libheif.so.1 Apple HEIC Display P3 + HDR Gain Map decoding (zero pip deps)
  + pure 16-bit planar FFmpeg PQ composition (gbrp16le -> rgba64le) per HDR photo card.
- GPU-ready Spatial RBF gradient anchors (<= 8 points) + Material You WCAG AA palette.
- Occlusion-aware RotationScheduler (freezes on fullscreen/maximized/lock + 15s reveal grace).
- Canonical control queue (~/.cache/luminadesk/ctrl/cmd_*.txt) & per-monitor FramePrefetcher.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import ctypes
import datetime as dt
import fcntl
import gc
import glob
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

from PIL import Image, ImageCms, ImageDraw, ImageOps

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT / "core") not in sys.path:
    sys.path.insert(0, str(ROOT / "core"))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from collage_core import (  # noqa: E402
    DEFAULT_COUNT_WEIGHTS,
    DESIGN_H,
    DESIGN_W,
    MAX_COLLAGE_CARDS,
    WIN_CLOUD_PLACEHOLDER_MASK,
    RotationScheduler,
    build_library_health,
    compute_dhash,
    compute_layout_geometry,
    compute_spatial_gradient_and_theme,
    hamming,
    normalize_count_weights,
    pick_fair_video_monitor,
    resolve_monitor_modes,
    solve_collage,
)
from color_spec import is_hdr_transfer  # noqa: E402
import collector_linux as col  # noqa: E402
import video_linux as vlin  # noqa: E402

try:
    import gi
    gi.require_version("Gio", "2.0")
    from gi.repository import Gio
    HAS_GIO = True
except Exception:
    Gio = None
    HAS_GIO = False

try:
    import gi as _gi_pb
    _gi_pb.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf
    HAS_PIXBUF = True
except Exception:
    GdkPixbuf = None
    HAS_PIXBUF = False

try:
    import pillow_heif
    pillow_heif.register_heif_opener()
    HAS_PILLOW_HEIF = True
except ImportError:
    pillow_heif = None
    HAS_PILLOW_HEIF = False

LOG = logging.getLogger("luminadesk.gallery.linux")
IMAGE_EXTS = {".heic", ".heif", ".jpg", ".jpeg", ".png", ".webp", ".avif"}
VIDEO_EXTS = {".mov", ".mp4", ".m4v"}
MIN_FILE_BYTES = 4096
MONTHS_SHORT = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_SRGB_PROFILE = ImageCms.createProfile("sRGB")
MAX_DECODE_DIM = 2600

try:
    _LIBC = ctypes.CDLL("libc.so.6")
    _LIBC.malloc_trim.argtypes = [ctypes.c_size_t]
    _LIBC.malloc_trim.restype = ctypes.c_int
except Exception:
    _LIBC = None


def _trim_memory() -> None:
    gc.collect()
    if _LIBC is not None:
        try:
            _LIBC.malloc_trim(0)
        except Exception:
            pass


def _cap_image_dim(img: Image.Image, max_dim: int = MAX_DECODE_DIM) -> Image.Image:
    if max(img.size) <= max_dim:
        return img
    return ImageOps.contain(img, (max_dim, max_dim), Image.Resampling.LANCZOS)


def default_cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "luminadesk"


def read_json(path: Path, fallback=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return fallback


def atomic_write(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(text)
        os.replace(name, path)
    finally:
        try:
            os.unlink(name)
        except FileNotFoundError:
            pass


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        os.replace(name, path)
    finally:
        try:
            os.unlink(name)
        except FileNotFoundError:
            pass


def atomic_save_png(img: Image.Image, path: Path, compress_level: int = 1) -> None:
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".tmp-", suffix=".png", dir=path.parent)
    os.close(fd)
    try:
        img.save(name, format="PNG", compress_level=compress_level)
        os.replace(name, path)
    finally:
        try:
            os.unlink(name)
        except FileNotFoundError:
            pass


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
# Source Directory Resolution (Direct folder or optional read-only NTFS UUID)
# ---------------------------------------------------------------------------

def find_mountpoint_by_uuid(uuid: str) -> Path | None:
    if not uuid:
        return None
    try:
        r = subprocess.run(
            ["findmnt", "-n", "-o", "TARGET", f"UUID={uuid}"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        target = r.stdout.strip().splitlines()[0] if r.stdout.strip() else ""
        return Path(target) if target and Path(target).is_dir() else None
    except (OSError, subprocess.SubprocessError):
        return None


def resolve_source_dir(pf_cfg: dict, root: Path = ROOT) -> Path | None:
    explicit = str(pf_cfg.get("source_dir") or "").strip()
    if explicit:
        p = Path(explicit).expanduser()
        if not p.is_absolute():
            p = (root / p).resolve()
        if p.is_dir():
            return p

    uuid = str(pf_cfg.get("disk_uuid") or "").strip()
    rel = str(pf_cfg.get("relative_dir") or "").strip().lstrip("/")
    if uuid:
        mount = find_mountpoint_by_uuid(uuid)
        if mount is None:
            dev = f"/dev/disk/by-uuid/{uuid}"
            if Path(dev).exists():
                LOG.info("Mounting %s read-only via udisksctl", dev)
                subprocess.run(
                    ["udisksctl", "mount", "-b", dev, "-o", "ro", "--no-user-interaction"],
                    capture_output=True, text=True, timeout=15, check=False,
                )
                mount = find_mountpoint_by_uuid(uuid)
        if mount is not None:
            cand = mount / rel if rel else mount
            if cand.is_dir():
                return cand

    demo = (root / "assets" / "demo" / "photos").resolve()
    return demo if demo.is_dir() else None


# ---------------------------------------------------------------------------
# Multi-Monitor Geometry + GNOME 48+/50 Native HDR Detection + EDID Caps
# ---------------------------------------------------------------------------

def query_all_monitors() -> list[dict]:
    """Query all active Linux displays via GNOME Mutter DisplayConfig D-Bus."""
    mons: list[dict] = []
    if HAS_GIO and Gio is not None:
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            res = bus.call_sync(
                "org.gnome.Mutter.DisplayConfig",
                "/org/gnome/Mutter/DisplayConfig",
                "org.gnome.Mutter.DisplayConfig",
                "GetCurrentState",
                None, None, Gio.DBusCallFlags.NONE, 2000, None,
            ).unpack()
            _serial, raw_monitors, logical, props = res
            physical_layout = props.get("layout-mode", 1) == 2
            modes: dict[str, tuple[int, int, float]] = {}
            hdr_by_conn: dict[str, bool] = {}
            name_by_conn: dict[str, str] = {}
            for spec, mode_list, mprops in raw_monitors:
                conn = spec[0]
                color_mode = mprops.get("color-mode", 0) if isinstance(mprops, dict) else 0
                hdr_by_conn[conn] = bool(color_mode == 1 or str(color_mode).lower() in ("bt2100", "hdr"))
                name_by_conn[conn] = str((mprops or {}).get("display-name") or spec[2] or conn)
                for _mid, w, h, rate, _pref, _scales, mode_props in mode_list:
                    if mode_props.get("is-current"):
                        modes[conn] = (int(w), int(h), float(rate))
            for x, y, scale, transform, primary, specs, _lprops in logical:
                conn = specs[0][0] if specs else "?"
                pw, ph, rate = modes.get(conn, (1920, 1080, 60.0))
                if transform in (1, 3, 5, 7):
                    pw, ph = ph, pw
                sc = float(scale) if scale and scale > 0 else 1.0
                lw, lh = (pw, ph) if physical_layout else (round(pw / sc), round(ph / sc))
                mons.append(dict(
                    connector=conn,
                    display_name=name_by_conn.get(conn, conn),
                    primary=bool(primary),
                    x=int(x),
                    y=int(y),
                    scale=sc,
                    refresh_hz=round(rate, 2),
                    physical_w=pw,
                    physical_h=ph,
                    logical_w=lw,
                    logical_h=lh,
                    taskbar_h=round(48 * sc),
                    hdr_active=hdr_by_conn.get(conn, False),
                ))
        except Exception as err:
            LOG.debug("Mutter DisplayConfig query failed: %s", err)

    if not mons:
        mons.append(dict(
            connector="DP-1",
            display_name="Primary Display",
            primary=True,
            x=0,
            y=0,
            scale=1.0,
            refresh_hz=60.0,
            physical_w=1920,
            physical_h=1080,
            logical_w=1920,
            logical_h=1080,
            taskbar_h=48,
            hdr_active=False,
        ))
    mons.sort(key=lambda m: (not m["primary"], m["connector"]))
    return mons


_EDID_HDR_CACHE: dict[str, dict | None] = {}


def read_edid_hdr_caps(connector: str) -> dict | None:
    """Parse CTA-861 HDR Static Metadata Data Block from /sys/class/drm/card*-<connector>/edid."""
    if not connector:
        return None
    if connector in _EDID_HDR_CACHE:
        return _EDID_HDR_CACHE[connector]
    caps = None
    try:
        for path in sorted(glob.glob(f"/sys/class/drm/card*-{connector}/edid")):
            data = Path(path).read_bytes()
            if len(data) < 256:
                continue
            for blk in range(1, len(data) // 128):
                b = data[blk * 128:(blk + 1) * 128]
                if b[0] != 0x02:
                    continue
                dtd_off = b[2]
                idx = 4
                while idx < dtd_off and idx + 1 < 128:
                    tag = (b[idx] >> 5) & 0x07
                    length = b[idx] & 0x1F
                    if tag == 7 and length >= 2 and b[idx + 1] == 0x06:
                        payload = b[idx + 2:idx + 1 + length]
                        max_cv = payload[2] if len(payload) > 2 else 0
                        max_fa = payload[3] if len(payload) > 3 else 0
                        min_cv = payload[4] if len(payload) > 4 else 0
                        max_peak = 50.0 * (2.0 ** (max_cv / 32.0)) if max_cv else 0.0
                        max_fall = 50.0 * (2.0 ** (max_fa / 32.0)) if max_fa else 0.0
                        min_luma = max_peak * ((min_cv / 255.0) ** 2) / 100.0 if (min_cv and max_peak) else 0.0
                        if max_peak > 100.0:
                            caps = dict(max_peak=max_peak, max_fall=max_fall, min_luma=min_luma)
                            break
                    idx += 1 + length
                if caps:
                    break
            if caps:
                break
    except OSError:
        caps = None
    _EDID_HDR_CACHE[connector] = caps
    return caps


def resolve_hdr_photo_params(monitor: dict, pf_cfg: dict) -> tuple[float, float]:
    """Compute display-calibrated (sdr_white_nits, headroom) aligned to Mutter 50 BT.2408 PQ (203 nits)."""
    caps = read_edid_hdr_caps(monitor.get("connector", ""))
    cfg_white = pf_cfg.get("hdr_sdr_white_nits", "auto")
    cfg_headroom = pf_cfg.get("hdr_photo_headroom", "auto")

    if isinstance(cfg_white, (int, float)) and cfg_white >= 80:
        sdr_white = float(cfg_white)
    else:
        sdr_white = 203.0

    if isinstance(cfg_headroom, (int, float)) and cfg_headroom >= 1.2:
        headroom = float(cfg_headroom)
    elif caps and caps.get("max_peak", 0.0) > sdr_white * 1.2:
        headroom = max(1.25, min(2.55, round((caps["max_peak"] * 0.975) / sdr_white, 3)))
    else:
        headroom = 2.2
    return sdr_white, headroom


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
    return (f"{dt_obj.day:02d} {MONTHS_SHORT[dt_obj.month - 1]} {dt_obj.year}", dt_obj.strftime("%H:%M"))


def _read_exif_from_file(path: Path) -> Image.Exif | None:
    ext = path.suffix.lower()
    if ext in (".jpg", ".jpeg", ".webp", ".png", ".tif", ".tiff"):
        try:
            with Image.open(path) as im:
                return im.getexif()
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
                headers={"User-Agent": "LuminaDesk/4.0 (linux-desktop)"},
            )
            with urllib.request.urlopen(req, timeout=4) as resp:
                payload = json.loads(resp.read(65536))
            addr = payload.get("address") or {}
            city = (
                addr.get("city") or addr.get("town") or addr.get("municipality")
                or addr.get("county") or addr.get("state") or addr.get("village") or ""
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
        return self._fetch_network(lat, lon, lang, key) or fallback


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
    device = ""
    specs_parts: list[str] = []
    lat = lon = None
    geo_key = ""

    if ex:
        exif_ifd = ex.get_ifd(0x8769) if hasattr(ex, "get_ifd") else {}
        gps_ifd = ex.get_ifd(0x8825) if hasattr(ex, "get_ifd") else {}
        raw_dt = exif_ifd.get(0x9003) or exif_ifd.get(0x9004) or ex.get(0x0132)
        if isinstance(raw_dt, bytes):
            raw_dt = raw_dt.decode("utf-8", errors="ignore")
        if isinstance(raw_dt, str):
            m = re.match(r"(\d{4}):(\d{2}):(\d{2})\s+(\d{2}):(\d{2}):(\d{2})", raw_dt.strip())
            if m:
                try:
                    dt_obj = dt.datetime(*map(int, m.groups()))
                except ValueError:
                    dt_obj = None

        model = str(ex.get(0x0110) or "").strip().strip("\x00")
        make = str(ex.get(0x010F) or "").strip().strip("\x00")
        if model:
            device = model if (not make or make.lower() in model.lower() or "iphone" in model.lower()) else f"{make} {model}"

        fl35 = _to_float(exif_ifd.get(0xA405))
        fl = _to_float(exif_ifd.get(0x920A))
        if fl35 and fl35 > 0:
            specs_parts.append(f"{round(fl35)}mm")
        elif fl and fl > 0:
            specs_parts.append(f"{fl:.0f}mm")

        fn = _format_fnumber(exif_ifd.get(0x829D))
        if fn:
            specs_parts.append(fn)
        exp = _format_exposure(exif_ifd.get(0x829A))
        if exp:
            specs_parts.append(exp)
        iso = exif_ifd.get(0x8827)
        if isinstance(iso, (list, tuple)) and iso:
            iso = iso[0]
        if isinstance(iso, (int, float)) and iso > 0:
            specs_parts.append(f"ISO {int(iso)}")

        if gps_ifd:
            lat = _dms_to_deg(gps_ifd.get(2), gps_ifd.get(1))
            lon = _dms_to_deg(gps_ifd.get(4), gps_ifd.get(3))

    if dt_obj is None:
        try:
            dt_obj = dt.datetime.fromtimestamp(path.stat().st_mtime)
        except OSError:
            dt_obj = None

    date_str, time_str = _format_date_time(dt_obj)
    weekday = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")[dt_obj.weekday()] if dt_obj else ""
    taken_ts = int(dt_obj.timestamp()) if dt_obj else 0
    location = ""
    if lat is not None and lon is not None:
        geo_key = geocoder._key(lat, lon, lang)
        location = geocoder.lookup(lat, lon, lang, allow_network=allow_network, on_resolved=on_geo_resolved)

    specs = "  ".join(specs_parts)
    try:
        file_bytes = path.stat().st_size
    except OSError:
        file_bytes = 0
    ext_label = path.suffix.lstrip(".").upper()
    if ext_label == "JPEG":
        ext_label = "JPG"
    w0, h0 = img_size or (0, 0)
    return dict(
        path=str(path),
        kind="photo",
        date=date_str,
        time=time_str,
        weekday=weekday,
        taken_ts=taken_ts,
        location=location,
        geo_key=geo_key,
        device=device,
        specs=specs,
        line1=" · ".join(p for p in (date_str, location) if p) or path.stem,
        line2=" · ".join(p for p in (time_str, device) if p),
        line3=specs,
        format=ext_label,
        megapixels=_format_megapixels(w0, h0),
        resolution=f"{w0}×{h0}" if (w0 > 0 and h0 > 0) else "",
        file_size=_format_file_size(file_bytes),
        is_hdr=bool(is_hdr),
    )


def extract_video_metadata(
    path: Path,
    vinfo: dict,
    geocoder: ReverseGeocoder,
    lang: str = "en",
    allow_network: bool = False,
    on_geo_resolved=None,
) -> dict:
    tags = {str(k).lower(): str(v) for k, v in (vinfo.get("tags") or {}).items()}
    dt_obj = None
    raw_ct = tags.get("com.apple.quicktime.creationdate") or tags.get("creation_time") or ""
    if raw_ct:
        try:
            iso = raw_ct.strip().replace("Z", "+00:00")
            dt_obj = dt.datetime.fromisoformat(iso)
            if dt_obj.tzinfo is not None:
                dt_obj = dt_obj.astimezone().replace(tzinfo=None)
        except ValueError:
            dt_obj = None
    if dt_obj is None:
        try:
            dt_obj = dt.datetime.fromtimestamp(path.stat().st_mtime)
        except OSError:
            dt_obj = None

    date_str, time_str = _format_date_time(dt_obj)
    weekday = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")[dt_obj.weekday()] if dt_obj else ""
    taken_ts = int(dt_obj.timestamp()) if dt_obj else 0

    lat = lon = None
    geo_key = ""
    loc_tag = tags.get("com.apple.quicktime.location.iso6709") or tags.get("location") or ""
    m = re.match(r"([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)", loc_tag.strip())
    if m:
        lat, lon = float(m.group(1)), float(m.group(2))
    location = ""
    if lat is not None and lon is not None:
        geo_key = geocoder._key(lat, lon, lang)
        location = geocoder.lookup(lat, lon, lang, allow_network=allow_network, on_resolved=on_geo_resolved)

    device = (tags.get("com.apple.quicktime.model") or "").strip()
    w, h = int(vinfo.get("width") or 0), int(vinfo.get("height") or 0)
    short_side = min(w, h)
    res_tag = "4K" if short_side >= 2000 else ("1080p" if short_side >= 1000 else (f"{short_side}p" if short_side else ""))
    fps = round(float(vinfo.get("fps") or 30.0))
    dur = float(vinfo.get("duration") or 0.0)
    dur_str = f"{int(dur // 60)}:{int(dur % 60):02d}" if dur >= 60 else f"{max(1, round(dur))}s"
    source_is_hdr = is_hdr_transfer(vinfo.get("transfer"))
    specs = " · ".join(p for p in (f"{fps}fps" if fps else "", dur_str) if p)
    try:
        file_bytes = path.stat().st_size
    except OSError:
        file_bytes = 0

    return dict(
        path=str(path),
        kind="video",
        date=date_str,
        time=time_str,
        weekday=weekday,
        taken_ts=taken_ts,
        location=location,
        geo_key=geo_key,
        device=device,
        specs=specs,
        line1=" · ".join(p for p in (date_str, location) if p) or path.stem,
        line2=" · ".join(p for p in (time_str, device) if p),
        line3=specs,
        format=path.suffix.lstrip(".").upper(),
        megapixels=res_tag,
        resolution=f"{w}×{h}" if (w > 0 and h > 0) else "",
        file_size=_format_file_size(file_bytes),
        # Canonical docs/hdr-sdr-spec.md §5: tonemapped SDR videos must NOT claim is_hdr=True
        is_hdr=False,
        source_is_hdr=bool(source_is_hdr),
        video_transfer=str(vinfo.get("transfer") or ""),
        has_audio=bool(vinfo.get("has_audio", False)),
        duration=dur,
    )


# ---------------------------------------------------------------------------
# Direct ctypes libheif.so.1 Decoder (Display P3 + Apple HDR Gain Map)
# ---------------------------------------------------------------------------

class _HeifError(ctypes.Structure):
    _fields_ = [("code", ctypes.c_int), ("subcode", ctypes.c_int), ("message", ctypes.c_char_p)]


_LIBHEIF = None
_LIBHEIF_LOADED = False
_LIBHEIF_MISSING_WARNED = False


def _get_libheif():
    global _LIBHEIF, _LIBHEIF_LOADED
    if _LIBHEIF_LOADED:
        return _LIBHEIF
    _LIBHEIF_LOADED = True
    try:
        lib = ctypes.CDLL("libheif.so.1")
        lib.heif_context_alloc.restype = ctypes.c_void_p
        lib.heif_context_free.argtypes = [ctypes.c_void_p]
        lib.heif_context_read_from_file.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_void_p]
        lib.heif_context_read_from_file.restype = _HeifError
        lib.heif_context_get_primary_image_handle.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        lib.heif_context_get_primary_image_handle.restype = _HeifError
        lib.heif_image_handle_get_number_of_auxiliary_images.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.heif_image_handle_get_number_of_auxiliary_images.restype = ctypes.c_int
        lib.heif_image_handle_get_list_of_auxiliary_image_IDs.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_uint32), ctypes.c_int,
        ]
        lib.heif_image_handle_get_list_of_auxiliary_image_IDs.restype = ctypes.c_int
        lib.heif_image_handle_get_auxiliary_image_handle.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p),
        ]
        lib.heif_image_handle_get_auxiliary_image_handle.restype = _HeifError
        lib.heif_image_handle_get_auxiliary_type.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_char_p)]
        lib.heif_image_handle_get_auxiliary_type.restype = _HeifError
        lib.heif_image_handle_release.argtypes = [ctypes.c_void_p]
        lib.heif_decode_image.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
        ]
        lib.heif_decode_image.restype = _HeifError
        lib.heif_image_get_width.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.heif_image_get_width.restype = ctypes.c_int
        lib.heif_image_get_height.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.heif_image_get_height.restype = ctypes.c_int
        lib.heif_image_get_plane_readonly.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
        lib.heif_image_get_plane_readonly.restype = ctypes.c_void_p
        lib.heif_image_release.argtypes = [ctypes.c_void_p]
        if hasattr(lib, "heif_context_set_max_decoding_threads"):
            lib.heif_context_set_max_decoding_threads.argtypes = [ctypes.c_void_p, ctypes.c_int]
        if hasattr(lib, "heif_image_handle_release_auxiliary_type"):
            lib.heif_image_handle_release_auxiliary_type.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_char_p)]
        # Optional ICC profile inspection for Display P3 detection
        if hasattr(lib, "heif_image_handle_get_raw_color_profile_size"):
            lib.heif_image_handle_get_raw_color_profile_size.argtypes = [ctypes.c_void_p]
            lib.heif_image_handle_get_raw_color_profile_size.restype = ctypes.c_size_t
            lib.heif_image_handle_get_raw_color_profile.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            lib.heif_image_handle_get_raw_color_profile.restype = _HeifError
        _LIBHEIF = lib
    except Exception as err:
        LOG.debug("libheif.so.1 unavailable: %s", err)
        _LIBHEIF = None
    return _LIBHEIF


def _convert_icc_to_srgb(img: Image.Image, icc: bytes | None) -> tuple[Image.Image, str]:
    """Return (srgb_img, source_colorspace_name) where source_colorspace_name is 'display_p3' or 'srgb'."""
    if not icc:
        return img.convert("RGB"), "srgb"
    cs_name = "srgb"
    try:
        src_prof = ImageCms.ImageCmsProfile(BytesIO(icc))
        desc = (ImageCms.getProfileDescription(src_prof) or "").lower()
        if "display p3" in desc or "dci-p3" in desc or "p3" in desc:
            cs_name = "display_p3"
        elif "2020" in desc:
            cs_name = "bt2020"
        srgb_img = ImageCms.profileToProfile(img.convert("RGB"), src_prof, _SRGB_PROFILE, outputMode="RGB")
        return srgb_img, cs_name
    except Exception:
        if b"Display P3" in icc or b"display p3" in icc.lower() or b"D\x00i\x00s\x00p\x00l\x00a\x00y\x00 \x00P\x003" in icc:
            cs_name = "display_p3"
        return img.convert("RGB"), cs_name


def _decode_heic_libheif(path: Path) -> tuple[Image.Image, Image.Image, Image.Image | None, str]:
    """Decode primary RGB, Display P3/sRGB base, and optional 8-bit Apple HDR Gain Map via libheif.so.1."""
    lib = _get_libheif()
    if lib is None:
        raise RuntimeError("libheif.so.1 not available")

    ctx = lib.heif_context_alloc()
    if not ctx:
        raise RuntimeError("heif_context_alloc failed")
    # Cap at 2 decode threads (paired with MALLOC_ARENA_MAX=2 in systemd service: 1.6x faster HEIC decode, -40% RSS)
    if hasattr(lib, "heif_context_set_max_decoding_threads"):
        lib.heif_context_set_max_decoding_threads(ctx, 2)
    handle = ctypes.c_void_p()
    aux_handle = ctypes.c_void_p()
    decoded_prim = ctypes.c_void_p()
    decoded_aux = ctypes.c_void_p()
    try:
        err = lib.heif_context_read_from_file(ctx, os.fsencode(path), None)
        if err.code != 0:
            raise RuntimeError(f"heif_context_read_from_file failed ({err.code})")
        err = lib.heif_context_get_primary_image_handle(ctx, ctypes.byref(handle))
        if err.code != 0 or not handle.value:
            raise RuntimeError("heif_context_get_primary_image_handle failed")

        # Read ICC profile if present
        icc_bytes = None
        if hasattr(lib, "heif_image_handle_get_raw_color_profile_size"):
            sz = int(lib.heif_image_handle_get_raw_color_profile_size(handle))
            if 32 <= sz <= 2_000_000:
                buf = ctypes.create_string_buffer(sz)
                if lib.heif_image_handle_get_raw_color_profile(handle, buf).code == 0:
                    icc_bytes = buf.raw

        # heif_colorspace_RGB = 1, heif_chroma_interleaved_RGB = 10, heif_channel_interleaved = 10
        err = lib.heif_decode_image(handle, ctypes.byref(decoded_prim), 1, 10, None)
        if err.code != 0 or not decoded_prim.value:
            raise RuntimeError(f"heif_decode_image primary failed ({err.code})")
        pw = lib.heif_image_get_width(decoded_prim, 10)
        ph = lib.heif_image_get_height(decoded_prim, 10)
        stride = ctypes.c_int()
        ptr = lib.heif_image_get_plane_readonly(decoded_prim, 10, ctypes.byref(stride))
        if not ptr or pw <= 0 or ph <= 0 or stride.value < pw * 3:
            raise RuntimeError("Invalid decoded primary HEIC plane")
        raw_rgb = ctypes.string_at(ptr, stride.value * ph)
        base_img = Image.frombytes("RGB", (pw, ph), raw_rgb, "raw", "RGB", stride.value, 1)
        del raw_rgb
        base_img = _cap_image_dim(base_img)
        srgb_img, cs_name = _convert_icc_to_srgb(base_img, icc_bytes)
        if cs_name == "srgb":
            base_img = srgb_img

        # Extract Apple HDR Gain Map auxiliary image if present
        gainmap: Image.Image | None = None
        n_aux = lib.heif_image_handle_get_number_of_auxiliary_images(handle, 0)
        if n_aux > 0:
            ids = (ctypes.c_uint32 * n_aux)()
            count = lib.heif_image_handle_get_list_of_auxiliary_image_IDs(handle, 0, ids, n_aux)
            for i in range(count):
                ah = ctypes.c_void_p()
                if lib.heif_image_handle_get_auxiliary_image_handle(handle, ids[i], ctypes.byref(ah)).code != 0:
                    continue
                atype = ctypes.c_char_p()
                e2 = lib.heif_image_handle_get_auxiliary_type(ah, ctypes.byref(atype))
                is_gm = bool(e2.code == 0 and atype.value and b"hdrgainmap" in atype.value.lower())
                if e2.code == 0 and atype.value and hasattr(lib, "heif_image_handle_release_auxiliary_type"):
                    lib.heif_image_handle_release_auxiliary_type(ah, ctypes.byref(atype))
                if is_gm:
                    aux_handle = ah
                    break
                lib.heif_image_handle_release(ah)
        if aux_handle.value:
            # heif_colorspace_monochrome = 2, heif_chroma_monochrome = 0, heif_channel_Y = 0
            if lib.heif_decode_image(aux_handle, ctypes.byref(decoded_aux), 2, 0, None).code == 0 and decoded_aux.value:
                gw = lib.heif_image_get_width(decoded_aux, 0)
                gh = lib.heif_image_get_height(decoded_aux, 0)
                gstride = ctypes.c_int()
                gptr = lib.heif_image_get_plane_readonly(decoded_aux, 0, ctypes.byref(gstride))
                if gptr and gw > 0 and gh > 0 and gstride.value >= gw:
                    graw = ctypes.string_at(gptr, gstride.value * gh)
                    gimg = Image.frombytes("L", (gw, gh), graw, "raw", "L", gstride.value, 1)
                    del graw
                    if (pw > ph) != (gw > gh) and abs(pw - ph) > 16 and abs(gw - gh) > 16:
                        gimg = gimg.transpose(Image.Transpose.ROTATE_270)
                    gainmap = _cap_image_dim(gimg)

        srgb_img.info["orig_size"] = (pw, ph)
        return srgb_img, base_img, gainmap, cs_name
    finally:
        if decoded_aux.value:
            lib.heif_image_release(decoded_aux)
        if decoded_prim.value:
            lib.heif_image_release(decoded_prim)
        if aux_handle.value:
            lib.heif_image_handle_release(aux_handle)
        if handle.value:
            lib.heif_image_handle_release(handle)
        lib.heif_context_free(ctx)


def decode_photo_with_hdr(path: Path) -> tuple[Image.Image, Image.Image, Image.Image | None, str]:
    """Return (srgb_img, native_base_img, gainmap_L_or_None, colorspace)."""
    global _LIBHEIF_MISSING_WARNED
    ext = path.suffix.lower()
    if ext in (".heic", ".heif"):
        try:
            return _decode_heic_libheif(path)
        except Exception as err:
            if _get_libheif() is None and not _LIBHEIF_MISSING_WARNED:
                LOG.warning(
                    "libheif.so.1 not available; Apple HEIC / HDR Gain Map decoding requires "
                    "libheif1 (Debian/Ubuntu) or libheif (Fedora/Arch). Falling back to SDR decoders "
                    "or skipping HEIC photos."
                )
                _LIBHEIF_MISSING_WARNED = True
            LOG.debug("libheif decode fallback for %s: %s", path.name, err)
            if HAS_PIXBUF and GdkPixbuf is not None:
                try:
                    pb = GdkPixbuf.Pixbuf.new_from_file(str(path))
                    if pb is not None:
                        pb = pb.apply_embedded_orientation()
                        orig_sz = (pb.get_width(), pb.get_height())
                        mode = "RGBA" if pb.get_has_alpha() else "RGB"
                        img = Image.frombytes(
                            mode, orig_sz, pb.get_pixels(), "raw", mode, pb.get_rowstride(), 1
                        ).convert("RGB")
                        img = _cap_image_dim(img)
                        img.info["orig_size"] = orig_sz
                        return img, img, None, "srgb"
                except Exception as pb_err:
                    LOG.debug("GdkPixbuf HEIC fallback failed for %s: %s", path.name, pb_err)
            if not HAS_PILLOW_HEIF:
                raise RuntimeError(
                    f"HEIC decoding unavailable for {path.name} (install libheif1 / libheif)"
                ) from err

    with Image.open(path) as im:
        icc = im.info.get("icc_profile")
        im_ori = ImageOps.exif_transpose(im)
        orig_sz = im_ori.size
        im_ori = _cap_image_dim(im_ori)
        if im_ori.mode == "RGBA":
            bg = Image.new("RGB", im_ori.size, (16, 18, 22))
            bg.paste(im_ori, mask=im_ori.split()[3])
            base_img = bg
        else:
            base_img = im_ori.convert("RGB")
        srgb_img, cs_name = _convert_icc_to_srgb(base_img, icc)
        if cs_name == "srgb":
            base_img = srgb_img
        srgb_img.info["orig_size"] = orig_sz
        return srgb_img, base_img, None, cs_name


def make_rounded_mask(size: tuple[int, int], radius: int) -> Image.Image:
    w, h = size
    s = 2
    r = min(radius, w // 4, h // 4)
    mask = Image.new("L", (w * s, h * s), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w * s - 1, h * s - 1), radius=r * s, fill=255)
    return mask.resize((w, h), Image.Resampling.LANCZOS)


def compose_hdr_pq_raw(
    base_rgb: Image.Image,
    gain_map_l: Image.Image,
    alpha_mask_l: Image.Image,
    out_path: Path,
    sdr_white_nits: float = 203.0,
    headroom: float = 2.55,
) -> bool:
    """Apply Apple HDR Gain Map in 16-bit linear space via ffmpeg -> premultiplied rgba64le Display P3 PQ.

    Strictly uses gbrp16le + mergeplanes=0x00010210:gbrap16le,premultiply=inplace=1
    (NEVER rgb48le or alphamerge, which silently auto_scale to 8-bit and band dark skies).
    """
    w, h = base_rgb.size
    H = max(1.2, min(4.0, float(headroom)))
    white_nits = max(80.0, min(400.0, float(sdr_white_nits)))
    s2l = "if(lte(val/maxval,0.04045),(val/maxval)/12.92,pow((val/maxval+0.055)/1.055,2.4))"
    lin_expr = f"({s2l})*maxval"
    gain_expr = f"((1.0+({H}-1.0)*{s2l})/{H})*maxval"
    y_norm = f"clip((val/maxval)*{H * white_nits / 10000.0:.8f},0,1)"
    m1 = 2610.0 / 16384.0
    m2 = 2523.0 / 32.0
    c1 = 3424.0 / 4096.0
    c2 = 2413.0 / 128.0
    c3 = 2392.0 / 128.0
    pq_expr = f"pow(({c1}+{c2}*pow({y_norm},{m1}))/(1+{c3}*pow({y_norm},{m1})),{m2})*maxval"

    out_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="luminadesk-hdr-", dir=out_path.parent) as td:
        base_tmp = Path(td) / "base.raw"
        gain_tmp = Path(td) / "gain.raw"
        alpha_tmp = Path(td) / "alpha.raw"
        out_tmp = Path(td) / "hdr.rgba16"
        base_tmp.write_bytes(base_rgb.convert("RGB").tobytes())
        gain_tmp.write_bytes(gain_map_l.convert("L").tobytes())
        alpha_tmp.write_bytes(alpha_mask_l.convert("L").tobytes())

        size_str = f"{w}x{h}"
        cmd = [
            "ffmpeg", "-y", "-v", "error",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", size_str, "-i", str(base_tmp),
            "-f", "rawvideo", "-pix_fmt", "gray", "-s", size_str, "-i", str(gain_tmp),
            "-f", "rawvideo", "-pix_fmt", "gray", "-s", size_str, "-i", str(alpha_tmp),
            "-filter_complex",
            f"[0:v]format=gbrp16le,lutrgb=r='{lin_expr}':g='{lin_expr}':b='{lin_expr}'[b];"
            f"[1:v]format=gbrp16le,lutrgb=r='{gain_expr}':g='{gain_expr}':b='{gain_expr}'[g];"
            f"[b][g]blend=all_mode=multiply,lutrgb=r='{pq_expr}':g='{pq_expr}':b='{pq_expr}'[pq];"
            f"[2:v]format=gray16le,lut=c0='min(65535,val+trunc(val/256))'[a];"
            f"[pq][a]mergeplanes=0x00010210:gbrap16le,premultiply=inplace=1[out]",
            "-map", "[out]", "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgba64le",
            str(out_tmp),
        ]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False)
        expected = w * h * 8
        if r.returncode != 0 or not out_tmp.exists() or out_tmp.stat().st_size != expected:
            LOG.warning("HDR PQ raw composition failed (rc=%s): %s", r.returncode, (r.stderr or "").strip())
            return False
        os.replace(out_tmp, out_path)
        return True


def is_linux_ntfs_cloud_placeholder(path: Path) -> bool:
    """Detect Windows Cloud Filter placeholders on Linux ntfs3 via read-only system.ntfs_attrib xattr."""
    getxattr = getattr(os, "getxattr", None)
    if getxattr is None:
        return False
    try:
        raw = getxattr(str(path), "system.ntfs_attrib")
        if len(raw) >= 4:
            attrs = struct.unpack("<I", raw[:4])[0]
            return bool(attrs & WIN_CLOUD_PLACEHOLDER_MASK)
    except OSError:
        return False
    return False


def is_readable_media(path: Path) -> bool:
    try:
        st = path.stat()
        if st.st_size < MIN_FILE_BYTES:
            return False
        if is_linux_ntfs_cloud_placeholder(path):
            return False
        with path.open("rb") as f:
            return len(f.read(16)) >= 12
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Media Library (NO deduplication — keeps every photo and video)
# ---------------------------------------------------------------------------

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
        self.unreadable_paths: set[str] = set()
        self.heic_count: int = 0
        self.jpg_count: int = 0
        self.using_demo_fallback: bool = False
        self.last_scan: float = 0.0
        self.last_health: dict | None = None
        self._warned_sig: tuple | None = None
        self._cache_dir: Path | None = None

    def has_usable_media(self) -> bool:
        return any(e["path"] not in self.bad_paths for e in self.photos) or any(
            e["path"] not in self.bad_paths for e in self.videos
        )

    def _record_runtime_unreadable(self, path_str: str) -> None:
        if path_str in self.unreadable_paths:
            return
        self.unreadable_paths.add(path_str)
        self.cloud_placeholder_count += 1
        usable_p = sum(1 for e in self.photos if e["path"] not in self.bad_paths and e["path"] != path_str)
        usable_v = sum(1 for e in self.videos if e["path"] not in self.bad_paths and e["path"] != path_str)
        self._emit_health(True, usable_p, usable_v)

    def _emit_health(self, folder_exists: bool, local_photos: int, local_videos: int) -> dict:
        health = build_library_health(
            str(self.configured_source_dir or self.source_dir or ""),
            folder_exists=folder_exists,
            local_photos=local_photos,
            local_videos=local_videos,
            cloud_placeholders=self.cloud_placeholder_count,
            heic_count=self.heic_count,
            jpg_count=self.jpg_count,
            using_demo_fallback=self.using_demo_fallback,
            platform_hint="linux",
        )
        self.last_health = health
        if self._cache_dir is not None:
            try:
                atomic_write(
                    self._cache_dir / "library_health.json",
                    json.dumps(health, ensure_ascii=False, indent=2) + "\n",
                )
            except OSError:
                pass
        warn_sig = (
            str(self.configured_source_dir or ""),
            self.cloud_placeholder_count > 0,
            self.using_demo_fallback,
            tuple(health["warnings"]),
        )
        if health["warnings"] and warn_sig != self._warned_sig:
            self._warned_sig = warn_sig
            for w in health["warnings"]:
                LOG.warning("Library health: %s", w)
        elif not health["warnings"]:
            self._warned_sig = None
        return health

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
            self.unreadable_paths.clear()
        self._cache_dir = Path(cache) if cache is not None else self._cache_dir
        folder_exists = src.is_dir()
        photos: list[dict] = []
        videos: list[dict] = []
        cloud_n = len(self.unreadable_paths)
        heic_n = 0
        jpg_n = 0

        if folder_exists:
            getxattr = getattr(os, "getxattr", None)
            xattr_mode: str = "probe" if getxattr is not None else "off"
            for dirpath, _dirnames, filenames in os.walk(src):
                for fname in filenames:
                    if fname.startswith(".") or fname.startswith("._"):
                        continue
                    ext = Path(fname).suffix.lower()
                    if ext not in IMAGE_EXTS and ext not in VIDEO_EXTS:
                        continue
                    full = os.path.join(dirpath, fname)
                    if full in self.bad_paths:
                        continue
                    if xattr_mode != "off" and getxattr is not None:
                        try:
                            raw_attr = getxattr(full, "system.ntfs_attrib")
                            xattr_mode = "on"
                            if len(raw_attr) >= 4 and (struct.unpack("<I", raw_attr[:4])[0] & WIN_CLOUD_PLACEHOLDER_MASK):
                                cloud_n += 1
                                continue
                        except OSError:
                            if xattr_mode == "probe":
                                xattr_mode = "off"
                    if ext in IMAGE_EXTS:
                        photos.append(dict(path=full, kind="photo", name=fname))
                        if ext in (".heic", ".heif"):
                            heic_n += 1
                        elif ext in (".jpg", ".jpeg"):
                            jpg_n += 1
                    elif ext in VIDEO_EXTS:
                        videos.append(dict(path=full, kind="video", name=fname))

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
                for dirpath, _dirnames, filenames in os.walk(fb):
                    for fname in filenames:
                        if fname.startswith(".") or fname.startswith("._"):
                            continue
                        ext = Path(fname).suffix.lower()
                        full = os.path.join(dirpath, fname)
                        if ext in IMAGE_EXTS:
                            photos.append(dict(path=full, kind="photo", name=fname))
                        elif ext in VIDEO_EXTS:
                            videos.append(dict(path=full, kind="video", name=fname))
                if photos or videos:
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
        self.last_scan = time.monotonic()
        self._refill_photos()
        self._refill_videos()
        LOG.info(
            "Indexed %d local photos (%d HEIC) + %d videos from %s (cloud_placeholders=%d fallback=%s)",
            local_photo_n, heic_n, local_video_n, src, cloud_n, using_fallback,
        )
        return self._emit_health(folder_exists, local_photo_n, local_video_n)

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
                self._record_runtime_unreadable(entry["path"])
                continue
            try:
                vinfo = vlin.probe_video_info(path)
                dur = float(vinfo.get("duration") or 0.0)
                if not vinfo.get("width") or (dur > 0.0 and dur < 0.4):
                    continue
                still = vlin.extract_video_frame(path, vinfo)
                return entry, vinfo, still
            except Exception as err:
                LOG.debug("Skipping video %s: %s", entry["name"], err)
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
                w, h = srgb.info.get("orig_size") or srgb.size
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

        # Sequential decode avoids per-thread glibc malloc arena growth while staying fast (~150ms/photo)
        while len(selected) < count and attempts < max_attempts:
            if not self.photo_bag:
                self._refill_photos()
            entry = self.photos[self.photo_bag.pop()]
            attempts += 1
            entry, item, err_kind = _decode_one(entry)
            if err_kind in ("unreadable", "bad"):
                self.bad_paths.add(entry["path"])
                if err_kind == "unreadable":
                    self._record_runtime_unreadable(entry["path"])
                continue
            if item is None:
                continue
            if any(hamming(item["dhash"], prev) < 12 for prev in hashes):
                continue
            selected.append(item)
            hashes.append(item["dhash"])
        return selected


# ---------------------------------------------------------------------------
# Frame Bundle Preparation (Per-Card 16-bit HDR PQ / SDR + Video-in-Collage)
# ---------------------------------------------------------------------------

def cleanup_old_bundles(frames_dir: Path, keep: int = 10) -> None:
    if not frames_dir.is_dir():
        return
    dirs = sorted(
        (p for p in frames_dir.iterdir() if p.is_dir() and p.name.startswith("b_")),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for stale in dirs[keep:]:
        shutil.rmtree(stale, ignore_errors=True)


def monitor_frame_path(cache: Path, connector: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_-]", "", connector) or "DP-1"
    return cache / f"frame_{safe}.json"


def _emit_cards_for_monitor(
    ordered: list[dict],
    slots: list[tuple[int, int, int, int]],
    monitor: dict,
    settings: dict,
    bundle_dir: Path,
    cache: Path,
    geocoder: ReverseGeocoder,
    on_geo_resolved=None,
) -> tuple[list[dict], int | None, dict | None, dict | None]:
    pf_cfg = settings.get("photo_frame") or {}
    mscale = float(monitor["scale"])
    lang = str(pf_cfg.get("geocode_language") or "en")
    boomerang_enabled = bool(pf_cfg.get("boomerang_enabled", True))
    boomerang_max_sec = max(1.0, min(30.0, float(pf_cfg.get("boomerang_max_seconds", 5.0))))
    radius_phys = max(16, round(22 * mscale))

    hdr_mode = str(pf_cfg.get("hdr_output") or "auto").lower()
    mon_hdr_active = bool(monitor.get("hdr_active", False)) and hdr_mode != "off"
    sdr_white, headroom = resolve_hdr_photo_params(monitor, pf_cfg)

    items_meta: list[dict] = []
    video_slot_index: int | None = None
    video_payload: dict | None = None
    video_launch: dict | None = None

    for idx, (it, (sx, sy, sw, sh)) in enumerate(zip(ordered, slots)):
        # For SDR display always use sRGB converted image; for HDR display preserve native P3/sRGB base
        src_img = it["base"] if (mon_hdr_active and it.get("gainmap") is not None) else it["srgb"]
        fitted_rgb = ImageOps.contain(src_img, (sw, sh), Image.Resampling.LANCZOS).convert("RGB")
        cw, ch = fitted_rgb.size
        if it.get("kind") == "video":
            ew = max(16, cw & ~1)
            eh = max(16, ch & ~1)
            if (ew, eh) != (cw, ch):
                fitted_rgb = fitted_rgb.resize((ew, eh), Image.Resampling.LANCZOS)
                cw, ch = ew, eh
        px = sx + (sw - cw) // 2
        py = sy + (sh - ch) // 2

        mask = make_rounded_mask((cw, ch), radius_phys)
        card_rgba = fitted_rgb.convert("RGBA")
        card_rgba.putalpha(mask)
        card_png = bundle_dir / f"card_{idx}.png"
        atomic_save_png(card_rgba, card_png, compress_level=1)
        card_rgba.close()

        slot_phys = dict(x=px, y=py, w=cw, h=ch)
        slot_logical = dict(
            x=round(px / mscale), y=round(py / mscale),
            w=round(cw / mscale), h=round(ch / mscale),
        )

        if it.get("kind") == "video":
            meta = dict(it["orig_meta"]) if it.get("orig_meta") else extract_video_metadata(
                Path(it["entry"]["path"]),
                it["vinfo"],
                geocoder,
                lang,
                allow_network=False,
                on_geo_resolved=on_geo_resolved,
            )
            vid_dur = float(meta.get("duration") or 0.0)
            is_boom = bool(boomerang_enabled and 0.0 < vid_dur <= boomerang_max_sec)
            hdr_video_mode = str(pf_cfg.get("hdr_video_mode") or "auto").lower()
            source_is_hdr = bool(meta.get("source_is_hdr"))
            want_native_hdr_vid = bool(
                source_is_hdr
                and mon_hdr_active
                and hdr_video_mode in ("auto", "native", "pq", "pq_override")
            )
            meta["slot"] = slot_logical
            meta["slot_phys"] = slot_phys
            meta["card_png_path"] = str(card_png)
            meta["hdr_rgba16_path"] = ""
            meta["gainmap_path"] = ""
            meta["colorspace"] = "srgb"
            meta["is_hdr"] = False
            meta["native_hdr_video"] = False
            meta["boomerang"] = is_boom
            if video_slot_index is None:
                video_slot_index = idx
                playback_path = it["entry"]["path"]
                playback_is_hdr = source_is_hdr
                if is_boom:
                    boom_clip = vlin.build_boomerang_clip(
                        Path(playback_path), it["vinfo"], cw, ch, cache,
                        preserve_hdr=want_native_hdr_vid,
                    )
                    if boom_clip is not None:
                        playback_path = str(boom_clip)
                        if want_native_hdr_vid:
                            b_info = vlin.probe_video_info(boom_clip)
                            playback_is_hdr = is_hdr_transfer(b_info.get("transfer"))
                        else:
                            playback_is_hdr = False
                    else:
                        is_boom = False
                        meta["boomerang"] = False
                radius_log = round(radius_phys / mscale)
                shader_path = vlin.ensure_rounded_shader(radius_log, slot_logical["w"], slot_logical["h"], cache)
                video_payload = dict(
                    path=it["entry"]["path"],
                    playback_path=playback_path,
                    app_id=vlin.VIDEO_APP_ID,
                    monitor=monitor["connector"],
                    slot_index=idx,
                    transfer=meta.get("video_transfer") or "",
                    source_is_hdr=bool(playback_is_hdr),
                    boomerang=is_boom,
                    has_audio=bool(meta.get("has_audio", False) and not is_boom),
                    is_still=False,
                    pq_bt2020=False,
                    hdr_peak_nits=0,
                    muted=True,
                    duration=vid_dur,
                    slot=slot_logical,
                    slot_phys=slot_phys,
                    radius=radius_log,
                    fade="in",
                    fade_seq=0,
                    hdr_video_mode=hdr_video_mode,
                )
                video_launch = dict(
                    playback_path=playback_path,
                    slot_logical=(slot_logical["x"], slot_logical["y"], slot_logical["w"], slot_logical["h"]),
                    slot_phys=(slot_phys["x"], slot_phys["y"], slot_phys["w"], slot_phys["h"]),
                    duration=vid_dur,
                    monitor=monitor,
                    pf_cfg=pf_cfg,
                    shader_path=shader_path,
                    boomerang=is_boom,
                    has_audio=bool(meta.get("has_audio", False)),
                    source_is_hdr=bool(playback_is_hdr),
                    sdr_white_nits=sdr_white,
                    headroom=headroom,
                )
        else:
            gm_path_str = ""
            hdr_raw_str = ""
            has_gainmap = it.get("gainmap") is not None
            if has_gainmap:
                gm_resized = it["gainmap"].convert("L").resize((cw, ch), Image.Resampling.LANCZOS)
                gm_raw = bundle_dir / f"card_{idx}.gain"
                atomic_write_bytes(gm_raw, gm_resized.tobytes())
                gm_path_str = str(gm_raw)
                if mon_hdr_active:
                    hdr_out = bundle_dir / f"card_{idx}_hdr.rgba16"
                    if compose_hdr_pq_raw(
                        fitted_rgb, gm_resized, mask, hdr_out,
                        sdr_white_nits=sdr_white, headroom=headroom,
                    ):
                        hdr_raw_str = str(hdr_out)
                gm_resized.close()

            meta = dict(it["orig_meta"]) if it.get("orig_meta") else extract_photo_metadata(
                Path(it["entry"]["path"]),
                geocoder,
                lang,
                allow_network=False,
                on_geo_resolved=on_geo_resolved,
                img_size=it["orig_size"],
                is_hdr=has_gainmap,
            )
            meta["is_hdr"] = bool(has_gainmap)
            meta["slot"] = slot_logical
            meta["slot_phys"] = slot_phys
            meta["card_png_path"] = str(card_png)
            meta["hdr_rgba16_path"] = hdr_raw_str
            meta["hdr_phys_w"] = cw if hdr_raw_str else 0
            meta["hdr_phys_h"] = ch if hdr_raw_str else 0
            meta["hdr_colorspace"] = "p3" if it.get("colorspace") == "display_p3" else "srgb"
            meta["hdr_sdr_white_nits"] = sdr_white if hdr_raw_str else 0.0
            meta["hdr_peak_nits"] = round(sdr_white * headroom, 1) if hdr_raw_str else 0.0
            meta["colorspace"] = it.get("colorspace", "srgb")
            meta["gainmap_path"] = gm_path_str

        mask.close()
        fitted_rgb.close()
        items_meta.append(meta)

    return items_meta, video_slot_index, video_payload, video_launch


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
) -> dict:
    t_start = time.perf_counter()
    pf_cfg = settings.get("photo_frame") or {}
    if monitor is None:
        mons = query_all_monitors()
        monitor = next((m for m in mons if m["primary"]), mons[0])
    mscale = float(monitor["scale"])
    W, H = monitor["physical_w"], monitor["physical_h"]
    hud_rect, gallery_rect = compute_layout_geometry(monitor, settings, layout_mode=layout_mode)
    include_videos = bool(pf_cfg.get("include_videos", True)) and bool(allow_video)
    video_prob = max(0.0, min(1.0, float(pf_cfg.get("video_probability", 0.22))))
    radius_phys = max(16, round(22 * mscale))
    hdr_mode = str(pf_cfg.get("hdr_output") or "auto").lower()
    mon_hdr_active = bool(monitor.get("hdr_active", False)) and hdr_mode != "off"

    mon_tag = re.sub(r"[^A-Za-z0-9]", "", monitor.get("connector", "DP1"))
    bundle_id = f"b_{mon_tag}_{int(time.time() * 1000)}_{random.randint(100, 999)}"
    bundle_dir = cache / "frames" / bundle_id
    bundle_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

    weights = normalize_count_weights(pf_cfg.get("count_weights"))
    count = random.choices([1, 2, 3, 4, 5, 6], weights=weights, k=1)[0]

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
        has_heic = any(Path(e["path"]).suffix.lower() in (".heic", ".heif") for e in lib.photos)
        if has_heic and _get_libheif() is None:
            raise RuntimeError(
                "No readable photos or videos found (HEIC photos were skipped because libheif.so.1 is missing; "
                "install libheif1 on Debian/Ubuntu or libheif on Fedora/Arch)"
            )
        raise RuntimeError("No readable photos or videos found in source directory")

    if len(combined) > 1:
        random.shuffle(combined)

    gap_phys = max(14, round(20 * mscale))
    ordered, slots = solve_collage(combined, gallery_rect, gap_phys)
    gradient, theme = compute_spatial_gradient_and_theme(
        [it["srgb"] for it in ordered], slots, monitor, settings, layout_mode=layout_mode
    )

    items_meta, video_slot_index, video_payload, video_launch = _emit_cards_for_monitor(
        ordered, slots, monitor, settings, bundle_dir, cache, geocoder, on_geo_resolved=on_geo_resolved
    )
    for it in ordered:
        for k in ("srgb", "base", "gainmap"):
            im_obj = it.get(k)
            if im_obj is not None:
                try:
                    im_obj.close()
                except Exception:
                    pass
    ordered.clear()
    combined.clear()
    _trim_memory()

    payload = dict(
        version=6,
        bundle_id=bundle_id,
        updated_at=0.0,
        mode="video" if (len(items_meta) == 1 and video_slot_index == 0) else "collage",
        layout_mode=layout_mode,
        monitor=monitor["connector"],
        monitor_hdr_active=mon_hdr_active,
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
    )
    return dict(
        payload=payload,
        video_launch=video_launch,
        prep_ms=round((time.perf_counter() - t_start) * 1000.0, 1),
    )


class FramePrefetcher:
    def __init__(self, lib: MediaLibrary, geocoder: ReverseGeocoder, cache: Path, on_geo_resolved, monitor: dict, layout_mode: str):
        self.lib = lib
        self.geocoder = geocoder
        self.cache = cache
        self.on_geo_resolved = on_geo_resolved
        self.monitor = monitor
        self.layout_mode = layout_mode
        self._lock = threading.Lock()
        self._ready: dict | None = None
        self._thread: threading.Thread | None = None

    def configure(self, monitor: dict, layout_mode: str) -> None:
        with self._lock:
            if (
                monitor["connector"] != self.monitor["connector"]
                or layout_mode != self.layout_mode
                or monitor["physical_w"] != self.monitor["physical_w"]
                or monitor.get("hdr_active") != self.monitor.get("hdr_active")
            ):
                self.monitor = monitor
                self.layout_mode = layout_mode
                self._ready = None

    def invalidate(self) -> None:
        with self._lock:
            self._ready = None

    def start(self, settings: dict, allow_video: bool = True) -> None:
        with self._lock:
            if self._ready is not None or (self._thread and self._thread.is_alive()):
                return
            snap = json.loads(json.dumps(settings))
            mon = dict(self.monitor)
            lmode = self.layout_mode
            t = threading.Thread(
                target=self._worker, args=(snap, mon, lmode, allow_video),
                daemon=True, name=f"luminadesk-prefetch-{mon['connector']}",
            )
            self._thread = t
            t.start()

    def _worker(self, settings: dict, mon: dict, lmode: str, allow_video: bool) -> None:
        try:
            bundle = prepare_next_frame(
                self.lib, self.geocoder, settings, self.cache,
                on_geo_resolved=self.on_geo_resolved, monitor=mon, layout_mode=lmode,
                allow_video=allow_video,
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
            allow_video=allow_video, force_video=force_video,
        )


# ---------------------------------------------------------------------------
# Control Channel (ctrl/cmd_*.txt) & Occlusion State
# ---------------------------------------------------------------------------

def send_control(cache: Path, cmd: str) -> int:
    ctrl_dir = cache / "ctrl"
    ctrl_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = ctrl_dir / f"cmd_{int(time.time() * 1000)}_{random.randint(100, 999)}.txt"
    atomic_write(target, cmd.strip() + "\n")
    return 0


def _poll_ctrl_commands(ctrl_dir: Path) -> list[str]:
    cmds: list[str] = []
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


def _is_shell_host_alive(cache: Path) -> bool:
    """Return True only when the GNOME Shell extension is actively running (fresh heartbeat)."""
    data = read_json(cache / "paused_monitors.json")
    if isinstance(data, dict):
        ts = float(data.get("updated_at") or 0.0)
        if time.time() - ts <= 20.0:
            return True
    return False


def _read_paused_monitors(cache: Path, manual_paused: bool) -> set[str]:
    data = read_json(cache / "paused_monitors.json")
    out: set[str] = set()
    if isinstance(data, dict):
        # Ignore stale files older than 20s (e.g. after shell restart)
        ts = float(data.get("updated_at") or 0.0)
        if time.time() - ts <= 20.0:
            for name in data.get("paused") or []:
                if isinstance(name, str) and name:
                    out.add(name)
            if data.get("locked"):
                out.add("__ALL__")
    if manual_paused:
        out.add("__ALL__")
    return out


# ---------------------------------------------------------------------------
# Main Multi-Monitor Daemon Loop
# ---------------------------------------------------------------------------

def run_daemon(root: Path, cache: Path, once: bool = False, config_dir: Path | None = None) -> None:
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    ctrl_dir = cache / "ctrl"
    ctrl_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    cfg_dir = col.resolve_config_dir(root, config_dir)
    settings_path = cfg_dir / "settings.json"
    geocoder = ReverseGeocoder(cache / "geocode_cache.json")
    lib = MediaLibrary()
    player = vlin.LinuxVideoPlayer()

    lock_f = (cache / "gallery.lock").open("a")
    if not once:
        try:
            fcntl.flock(lock_f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock_f.close()
            raise RuntimeError("A LuminaDesk Linux gallery daemon is already running")

    payload_lock = threading.Lock()
    current_payloads: dict[str, dict] = {}
    deferred_videos: dict[str, dict] = {}
    prefetchers: dict[str, FramePrefetcher] = {}
    scheduler = RotationScheduler(reveal_grace_seconds=15.0)
    video_mon_bag: list[str] = []
    manual_paused = False
    stopped = False

    def _stop(*_):
        nonlocal stopped
        stopped = True

    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)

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
    settings = read_json(settings_path) or read_json(root / "config" / "settings.example.json") or {}
    monitors = query_all_monitors()
    modes = resolve_monitor_modes(settings, monitors)

    def _payload_has_video(payload: dict | None) -> bool:
        return bool(payload and any(it.get("kind") == "video" for it in (payload.get("items") or [])))

    def _write_payload(mon: dict, payload: dict) -> None:
        name = mon["connector"]
        txt = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        with payload_lock:
            current_payloads[name] = payload
            atomic_write(monitor_frame_path(cache, name), txt)
            if mon.get("primary"):
                atomic_write(cache / "frame.json", txt)

    def _commit_monitor(
        mon: dict,
        lmode: str,
        cfg: dict,
        allow_video: bool = True,
        force_video: bool = False,
        prefetch_allow_video: bool | None = None,
    ) -> bool:
        name = mon["connector"]
        pf_inst = prefetchers.get(name)
        if pf_inst is None:
            pf_inst = FramePrefetcher(lib, geocoder, cache, make_geo_cb(name, mon["primary"]), mon, lmode)
            prefetchers[name] = pf_inst
        else:
            pf_inst.configure(mon, lmode)

        t_c = time.perf_counter()
        bundle = pf_inst.take(cfg, allow_video=allow_video, force_video=force_video)
        payload = bundle["payload"]
        payload["updated_at"] = time.time()

        # Stop previous mpv if it belonged to this monitor or if a new video is launching
        vlaunch = bundle.get("video_launch")
        deferred_videos.pop(name, None)
        if vlaunch is not None:
            if not once and _is_shell_host_alive(cache):
                pq_flag = player.start(
                    vlaunch["playback_path"],
                    vlaunch["slot_logical"],
                    vlaunch["duration"],
                    vlaunch["monitor"],
                    vlaunch["pf_cfg"],
                    shader_path=vlaunch["shader_path"],
                    boomerang=vlaunch["boomerang"],
                    has_audio=vlaunch["has_audio"],
                    slot_phys=vlaunch.get("slot_phys"),
                    source_is_hdr=bool(vlaunch.get("source_is_hdr", False)),
                    sdr_white_nits=float(vlaunch.get("sdr_white_nits", 203.0)),
                    headroom=float(vlaunch.get("headroom", 2.2)),
                )
                if payload.get("video"):
                    payload["video"]["pq_bt2020"] = bool(pq_flag)
                    payload["video"]["hdr_peak_nits"] = int(player.hdr_peak_nits)
                    payload["video"]["muted"] = player.muted
                    payload["video"]["fade_seq"] = player.fade_seq
                    v_idx = payload["video"].get("slot_index")
                    if isinstance(v_idx, int) and 0 <= v_idx < len(payload["items"]):
                        payload["items"][v_idx]["native_hdr_video"] = bool(pq_flag)
            else:
                player.stop()
                if payload.get("video"):
                    payload["video"]["is_still"] = True
                if not once:
                    deferred_videos[name] = vlaunch
        elif player.monitor == name:
            player.stop()

        _write_payload(mon, payload)
        cleanup_old_bundles(cache / "frames", keep=12)
        n_vid = sum(1 for it in payload["items"] if it.get("kind") == "video")
        n_pho = len(payload["items"]) - n_vid
        n_hdr = sum(1 for it in payload["items"] if it.get("hdr_rgba16_path"))
        LOG.info(
            "Committed %s [%s] (%d photo + %d video, native_16bit_hdr=%d) in %.1f ms (prep %.1f ms)",
            name, lmode, n_pho, n_vid, n_hdr,
            (time.perf_counter() - t_c) * 1000.0, bundle["prep_ms"],
        )
        if not once:
            pf_allow = allow_video if prefetch_allow_video is None else prefetch_allow_video
            pf_inst.start(cfg, allow_video=pf_allow)
        return n_vid > 0

    def _commit_synced(active_mons: list[dict], cfg: dict) -> None:
        if not active_mons:
            return
        prim = next((m for m in active_mons if m["primary"]), active_mons[0])
        prim_name = prim["connector"]
        _commit_monitor(prim, modes.get(prim_name, "hud_and_gallery"), cfg, allow_video=True)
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
                mscale = float(m["scale"])
                hud_rect, gallery_rect = compute_layout_geometry(m, cfg, layout_mode=lmode)
                radius_phys = max(16, round(22 * mscale))
                mon_tag = re.sub(r"[^A-Za-z0-9]", "", name)
                bid = f"b_{mon_tag}_{int(time.time() * 1000)}_{random.randint(100, 999)}"
                bdir = cache / "frames" / bid
                bdir.mkdir(mode=0o700, parents=True, exist_ok=True)
                decoded = []
                for bi in base_items:
                    p = Path(bi["path"])
                    if bi.get("kind") == "video":
                        # Secondary synced monitor shows crisp still poster so only 1 live mpv plays globally
                        vinfo = vlin.probe_video_info(p)
                        still = vlin.extract_video_frame(p, vinfo)
                        decoded.append(dict(
                            kind="photo", entry={"path": str(p)},
                            srgb=still, base=still, gainmap=None, colorspace="srgb",
                            orig_size=still.size, orig_meta=dict(bi, kind="photo"),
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
                gradient, theme = compute_spatial_gradient_and_theme([it["srgb"] for it in ordered], slots, m, cfg, layout_mode=lmode)
                items_meta, _, _, _ = _emit_cards_for_monitor(ordered, slots, m, cfg, bdir, cache, geocoder)
                hdr_mode = str((cfg.get("photo_frame") or {}).get("hdr_output") or "auto").lower()
                mon_hdr_active = bool(m.get("hdr_active", False)) and hdr_mode != "off"
                payload = dict(
                    base_payload, bundle_id=bid, updated_at=time.time(), layout_mode=lmode,
                    monitor=name, monitor_hdr_active=mon_hdr_active, width=W, height=H, scale=mscale,
                    hud_rect_phys=dict(x=hud_rect[0], y=hud_rect[1], w=hud_rect[2], h=hud_rect[3]),
                    radius_phys=radius_phys, gradient=gradient, theme=theme,
                    video=None, video_slot_index=None, items=items_meta,
                )
                _write_payload(m, payload)
            except Exception as err:
                LOG.error("Failed synced frame for %s: %s", name, err)

    prev_tick = time.monotonic()
    next_video_poll = time.monotonic() + 0.35
    try:
        while not stopped:
            if settings_path.is_file():
                mt = settings_path.stat().st_mtime
                if mt != last_settings_mt:
                    last_settings_mt = mt
                    new_s = read_json(settings_path)
                    if isinstance(new_s, dict):
                        settings = new_s
                        monitors = query_all_monitors()
                        new_modes = resolve_monitor_modes(settings, monitors)
                        for m in monitors:
                            mn = m["connector"]
                            if new_modes.get(mn) != modes.get(mn):
                                scheduler.trigger_now(mn)
                                if new_modes.get(mn) == "off" and player.monitor == mn:
                                    player.stop()
                        modes = new_modes
                        for pf_inst in prefetchers.values():
                            pf_inst.invalidate()

            pf_cfg = settings.get("photo_frame") or {}
            if not pf_cfg.get("enabled", True):
                player.stop()
                if once:
                    return
                time.sleep(2.0)
                prev_tick = time.monotonic()
                continue

            src = resolve_source_dir(pf_cfg, root=root)
            demo_dir = (root / "assets" / "demo" / "photos").resolve()
            if src is None:
                if once:
                    LOG.warning("Source directory unavailable")
                    raise RuntimeError("Source directory unavailable")
                src = demo_dir

            now = time.monotonic()
            rescan_interval = 120.0 if (lib.cloud_placeholder_count > 0 or lib.using_demo_fallback) else 1800.0
            periodic_recovery = (now - lib.last_scan) > rescan_interval
            if lib.configured_source_dir != src or periodic_recovery or not lib.has_usable_media():
                was_fallback = lib.using_demo_fallback
                lib.scan(src, fallback_demo_dir=demo_dir, cache=cache, clear_bad_paths=periodic_recovery)
                if was_fallback and not lib.using_demo_fallback:
                    for pf_inst in prefetchers.values():
                        pf_inst.invalidate()
                    for m in monitors:
                        if modes.get(m["connector"]) != "off":
                            scheduler.trigger_now(m["connector"])

            interval = max(15.0, float(pf_cfg.get("interval_seconds", 600)))
            dt_sec = max(0.0, now - prev_tick)
            prev_tick = now

            manual_triggers: set[str] = set()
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
                    for pf_inst in prefetchers.values():
                        pf_inst.invalidate()
                    for m in monitors:
                        if modes.get(m["connector"]) != "off":
                            scheduler.trigger_now(m["connector"])
                            manual_triggers.add(m["connector"])
                elif cmd == "toggle_mute" and player.proc and player.monitor:
                    muted = player.toggle_mute()
                    mon_obj = next((m for m in monitors if m["connector"] == player.monitor), None)
                    with payload_lock:
                        cur = current_payloads.get(player.monitor)
                        if cur and cur.get("video"):
                            cur["video"]["muted"] = muted
                            if mon_obj:
                                txt = json.dumps(cur, ensure_ascii=False, indent=2) + "\n"
                                atomic_write(monitor_frame_path(cache, player.monitor), txt)
                                if mon_obj.get("primary"):
                                    atomic_write(cache / "frame.json", txt)
                elif cmd == "set_video_paused" and len(parts) >= 2 and player.proc:
                    player.set_cover_paused(parts[1] == "1")
                elif cmd == "pause_toggle":
                    manual_paused = not manual_paused
                    if player.proc:
                        player.set_cover_paused(manual_paused)
                    LOG.info("Manual rotation pause -> %s", manual_paused)

            sync_gallery = bool((settings.get("monitors") or {}).get("sync_gallery", False))
            active_mons = [m for m in monitors if modes.get(m["connector"], "off") != "off"]
            active_names = [m["connector"] for m in active_mons]

            raw_paused = _read_paused_monitors(cache, manual_paused) if not once else set()
            paused_names = set(active_names) if "__ALL__" in raw_paused else (raw_paused & set(active_names))
            # Freeze video monitor countdown while unmuted video is actively playing
            if player.proc and player.monitor and not player.muted:
                paused_names.add(player.monitor)
            # Keep mpv cover-pause synced with occlusion state of the video monitor
            if player.proc and player.monitor:
                vid_covered = (player.monitor in paused_names) and (player.muted or manual_paused or "__ALL__" in raw_paused)
                player.set_cover_paused(vid_covered)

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

            # If GNOME Shell extension came online after a boot-time video frame was deferred, start mpv now
            if deferred_videos and player.proc is None and _is_shell_host_alive(cache):
                for dmon, dv in list(deferred_videos.items()):
                    if modes.get(dmon, "off") == "off":
                        deferred_videos.pop(dmon, None)
                        continue
                    pq_flag = player.start(
                        dv["playback_path"],
                        dv["slot_logical"],
                        dv["duration"],
                        dv["monitor"],
                        dv["pf_cfg"],
                        shader_path=dv["shader_path"],
                        boomerang=dv["boomerang"],
                        has_audio=dv["has_audio"],
                        slot_phys=dv.get("slot_phys"),
                        source_is_hdr=bool(dv.get("source_is_hdr", False)),
                        sdr_white_nits=float(dv.get("sdr_white_nits", 203.0)),
                        headroom=float(dv.get("headroom", 2.2)),
                    )
                    deferred_videos.pop(dmon, None)
                    mon_obj = next((m for m in monitors if m["connector"] == dmon), None)
                    with payload_lock:
                        cur = current_payloads.get(dmon)
                        if cur and cur.get("video"):
                            cur["video"]["is_still"] = False
                            cur["video"]["pq_bt2020"] = bool(pq_flag)
                            cur["video"]["hdr_peak_nits"] = int(player.hdr_peak_nits)
                            cur["video"]["muted"] = player.muted
                            cur["video"]["fade_seq"] = player.fade_seq
                            v_idx = cur["video"].get("slot_index")
                            if isinstance(v_idx, int) and 0 <= v_idx < len(cur.get("items") or []):
                                cur["items"][v_idx]["native_hdr_video"] = bool(pq_flag)
                            if mon_obj:
                                txt = json.dumps(cur, ensure_ascii=False, indent=2) + "\n"
                                atomic_write(monitor_frame_path(cache, dmon), txt)
                                if mon_obj.get("primary"):
                                    atomic_write(cache / "frame.json", txt)
                    break

            if player.proc and player.monitor and time.monotonic() >= next_video_poll:
                next_video_poll = time.monotonic() + 2.0
                changed, fade_state = player.tick_smooth_loop()
                if changed and fade_state:
                    mon_obj = next((m for m in monitors if m["connector"] == player.monitor), None)
                    with payload_lock:
                        cur = current_payloads.get(player.monitor)
                        if cur and cur.get("video"):
                            cur["video"]["fade"] = fade_state
                            cur["video"]["fade_seq"] = player.fade_seq
                            txt = json.dumps(cur, ensure_ascii=False, indent=2) + "\n"
                            atomic_write(monitor_frame_path(cache, player.monitor), txt)
                            if mon_obj and mon_obj.get("primary"):
                                atomic_write(cache / "frame.json", txt)

            time.sleep(0.15)
    finally:
        player.stop()
        lock_f.close()


def main() -> int:
    p = argparse.ArgumentParser(description="LuminaDesk Linux Multi-Monitor Gallery Engine")
    p.add_argument("--root", type=Path, default=ROOT)
    p.add_argument("--config-dir", type=Path, default=None)
    p.add_argument("--cache", type=Path, default=default_cache_dir())
    group = p.add_mutually_exclusive_group()
    group.add_argument("--once", action="store_true", help="Generate frames for active monitors and exit")
    group.add_argument("--next", action="store_true", help="Advance running daemon to next group")
    group.add_argument("--toggle-mute", action="store_true", help="Toggle audio mute on playing video")
    group.add_argument("--reload", action="store_true", help="Trigger hot-reload of settings.json")
    args = p.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        if args.next:
            return send_control(args.cache, "next")
        if args.toggle_mute:
            return send_control(args.cache, "toggle_mute")
        if args.reload:
            return send_control(args.cache, "reload")
        run_daemon(args.root.resolve(), args.cache, once=args.once, config_dir=args.config_dir)
        return 0
    except Exception as err:
        LOG.error("%s", err)
        return 1


if __name__ == "__main__":
    sys.exit(main())
