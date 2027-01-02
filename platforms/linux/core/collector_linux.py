#!/usr/bin/env python3
"""LuminaDesk Linux Telemetry & Weather Collector (Zero external Python deps).

Samples:
- CPU: /proc/stat 1-second exact delta (matches htop) + cpufreq/cpuinfo clock_ghz.
- CPU Temperature: /sys/class/hwmon (k10temp Tctl / coretemp Package id 0 / zenpower).
- GPU / VRAM: direct persistent ctypes libnvidia-ml.so.1 (NVML v2) -> nvidia-smi -> AMD DRM sysfs.
- RAM: /proc/meminfo MemTotal / MemAvailable.
- Network: /proc/net/dev + /sys/class/net/*/operstate (auto-detects active link).
- Music: MPRIS via playerctl with friendly player display names.
- Weather: Taiwan CWA + MOENV (when config/api_keys.json configured) with automatic English
  translation via shared color_spec.translate_cwa_weather(), plus zero-key global Open-Meteo.

Writes ~/.cache/luminadesk/state.json atomically and hot-reloads config/settings.json.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import ctypes
import datetime as dt
import fcntl
import glob
import json
import logging
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT / "core") not in sys.path:
    sys.path.insert(0, str(ROOT / "core"))

from color_spec import (  # noqa: E402
    AlertState,
    WEATHER_CODES,
    clean_text,
    normalize_interface_name,
    number,
    translate_cwa_weather,
    wind_direction,
)

LOG = logging.getLogger("luminadesk.collector.linux")


def default_cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "luminadesk"


def default_install_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "luminadesk"


def default_config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "luminadesk"


def resolve_config_dir(root: Path = ROOT, config_dir: Path | None = None) -> Path:
    """Resolve user config directory cleanly across standalone install, dev checkout, and tests."""
    if config_dir is not None:
        return Path(config_dir).expanduser().resolve()
    env_cfg = os.environ.get("LUMINADESK_CONFIG_DIR", "").strip()
    if env_cfg:
        return Path(env_cfg).expanduser().resolve()
    root_res = Path(root).expanduser().resolve()
    xdg_cfg = default_config_dir()
    if root_res == default_install_dir().resolve():
        return xdg_cfg
    if root_res == ROOT.resolve() and (xdg_cfg / "settings.json").is_file():
        return xdg_cfg
    return root_res / "config"


def read_text(path: Path | str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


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


def command(args: list[str], timeout: float = 2.0, strip: bool = True) -> str:
    try:
        p = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return (p.stdout.strip() if strip else p.stdout.rstrip("\r\n")) if p.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def load_settings(root: Path = ROOT, config_dir: Path | None = None) -> dict:
    cfg_dir = resolve_config_dir(root, config_dir)
    cfg_path = cfg_dir / "settings.json"
    s = read_json(cfg_path)
    if not isinstance(s, dict):
        example_path = root / "config" / "settings.example.json"
        s = read_json(example_path)
        if isinstance(s, dict):
            try:
                atomic_write(cfg_path, json.dumps(s, ensure_ascii=False, indent=2) + "\n")
            except OSError:
                pass
    if not isinstance(s, dict):
        raise ValueError(f"settings.json missing or invalid at {cfg_path}")
    return s


# ---------------------------------------------------------------------------
# Linux CPU (/proc/stat 1s exact delta + cpufreq/cpuinfo clock_ghz)
# ---------------------------------------------------------------------------

class CPU:
    def __init__(self):
        self._prev = self._read()

    @staticmethod
    def _read() -> tuple[int, int] | None:
        line = read_text("/proc/stat").splitlines()[0] if read_text("/proc/stat") else ""
        parts = line.split()
        if len(parts) < 5 or parts[0] != "cpu":
            return None
        vals = [int(v) for v in parts[1:10]]
        idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
        return sum(vals), idle

    def sample(self) -> float | None:
        cur = self._read()
        if cur is None:
            return None
        prev = self._prev
        self._prev = cur
        if prev is None:
            return None
        dt_total = cur[0] - prev[0]
        dt_idle = cur[1] - prev[1]
        if dt_total <= 0:
            return None
        return max(0.0, min(100.0, (dt_total - dt_idle) * 100.0 / dt_total))


def sample_cpu_clock_ghz() -> float | None:
    """Read highest active CPU core frequency in GHz (driverless fallback metric)."""
    freqs: list[float] = []
    for p in glob.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq"):
        v = number(read_text(p))
        if v is not None and v > 100_000:
            freqs.append(v / 1_000_000.0)
    if freqs:
        return round(max(freqs), 2)
    try:
        for line in Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.lower().startswith("cpu mhz"):
                v = number(line.split(":", 1)[1])
                if v is not None and v > 100:
                    freqs.append(v / 1000.0)
        if freqs:
            return round(max(freqs), 2)
    except OSError:
        pass
    return None


# ---------------------------------------------------------------------------
# Linux RAM (/proc/meminfo)
# ---------------------------------------------------------------------------

def sample_memory() -> dict:
    info: dict[str, int] = {}
    for line in read_text("/proc/meminfo").splitlines():
        if ":" not in line:
            continue
        k, rest = line.split(":", 1)
        parts = rest.split()
        if parts and parts[0].isdigit():
            info[k] = int(parts[0]) * 1024
    total = info.get("MemTotal")
    avail = info.get("MemAvailable")
    if not total or avail is None:
        return dict(percent=None, used=None, total=None)
    used = max(0, total - avail)
    return dict(percent=used * 100.0 / total, used=used, total=total)


# ---------------------------------------------------------------------------
# Linux CPU Temperature (/sys/class/hwmon — k10temp / coretemp / zenpower)
# ---------------------------------------------------------------------------

def sensor_candidates() -> list[tuple[int, str, str]]:
    found: list[tuple[int, str, str]] = []
    for hw in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
        name = read_text(Path(hw) / "name").lower()
        for inp in sorted(glob.glob(f"{hw}/temp*_input")):
            lbl = read_text(inp.replace("_input", "_label"))
            combo = f"{name}: {lbl}" if lbl else name
            cl = combo.lower()
            if name in ("k10temp", "zenpower") and ("tctl" in cl or "tdie" in cl or not lbl):
                prio = 0
            elif name == "coretemp" and ("package" in cl or "id 0" in cl):
                prio = 1
            elif name in ("k10temp", "zenpower", "coretemp", "amdgpu", "x86_pkg_temp"):
                prio = 2 if name != "amdgpu" else 8
            elif "cpu" in cl or "package" in cl or "tctl" in cl:
                prio = 3
            else:
                prio = 9
            if prio < 8:
                found.append((prio, inp, combo or Path(inp).name))
    found.sort(key=lambda x: (x[0], x[1]))
    return found


class CPUTemperature:
    def __init__(self, sensor_path: str = "auto"):
        self.sensor_path = (sensor_path or "auto").strip()
        self._resolved: tuple[str, str] | None = None
        self._last_probe = 0.0

    def _resolve(self, now: float) -> tuple[str, str] | None:
        if self.sensor_path not in ("", "auto", "none", "off"):
            if Path(self.sensor_path).is_file():
                lbl = read_text(self.sensor_path.replace("_input", "_label")) or "CPU"
                return self.sensor_path, lbl
        if self._resolved is not None and Path(self._resolved[0]).is_file():
            return self._resolved
        if now - self._last_probe < 10.0 and self._last_probe > 0:
            return None
        self._last_probe = now
        cands = sensor_candidates()
        if cands:
            self._resolved = (cands[0][1], cands[0][2])
            return self._resolved
        return None

    def sample(self, now: float) -> dict:
        clk = sample_cpu_clock_ghz()
        if self.sensor_path in ("off", "none"):
            return dict(celsius=None, label="", source="off", clock_ghz=clk)
        resolved = self._resolve(now)
        if resolved is not None:
            path, label = resolved
            raw = number(read_text(path))
            if raw is not None:
                c = raw / 1000.0 if raw > 200.0 else raw
                if 5.0 <= c <= 125.0:
                    return dict(celsius=round(c, 2), label=label, path=path, source="hwmon", clock_ghz=clk)
        return dict(celsius=None, label="", source="none", clock_ghz=clk)


# ---------------------------------------------------------------------------
# Linux Network (/proc/net/dev + /sys/class/net/*/operstate)
# ---------------------------------------------------------------------------

class Network:
    def __init__(self, interface: str = "auto"):
        self.requested = (interface or "auto").strip()
        self._iface: str = ""
        self._prev: tuple[float, int, int] | None = None

    @staticmethod
    def _parse_proc_net_dev() -> dict[str, tuple[int, int]]:
        stats: dict[str, tuple[int, int]] = {}
        for line in read_text("/proc/net/dev").splitlines()[2:]:
            if ":" not in line:
                continue
            name, rest = line.split(":", 1)
            cols = rest.split()
            if len(cols) >= 9:
                stats[name.strip()] = (int(cols[0]), int(cols[8]))
        return stats

    @staticmethod
    def _is_up(iface: str) -> bool:
        st = read_text(f"/sys/class/net/{iface}/operstate").lower()
        return st in ("up", "unknown")

    def _pick_interface(self, stats: dict[str, tuple[int, int]]) -> str:
        if self.requested and self.requested != "auto":
            return self.requested
        cands = [
            k for k in stats
            if k != "lo" and not k.startswith(("docker", "br-", "veth", "virbr", "tailscale", "wg", "tun"))
        ]
        up_cands = [k for k in cands if self._is_up(k)]
        if up_cands:
            up_cands.sort(key=lambda k: (0 if k.startswith(("en", "eth")) else 1, -(stats[k][0] + stats[k][1])))
            return up_cands[0]
        return cands[0] if cands else ""

    def sample(self, now: float) -> dict:
        stats = self._parse_proc_net_dev()
        iface = self._pick_interface(stats)
        if not iface or iface not in stats:
            self._prev = None
            return dict(interface=normalize_interface_name(iface), up=False, rx=None, tx=None)
        rx_b, tx_b = stats[iface]
        up = self._is_up(iface)
        rx_rate = tx_rate = None
        if self._prev is not None and self._iface == iface:
            dt_s = now - self._prev[0]
            if dt_s > 0.05:
                rx_rate = max(0.0, (rx_b - self._prev[1]) / dt_s)
                tx_rate = max(0.0, (tx_b - self._prev[2]) / dt_s)
        self._iface = iface
        self._prev = (now, rx_b, tx_b)
        return dict(interface=normalize_interface_name(iface), up=up, rx=rx_rate, tx=tx_rate)


# ---------------------------------------------------------------------------
# Linux GPU (Persistent NVML libnvidia-ml.so.1 -> nvidia-smi -> AMD DRM sysfs)
# ---------------------------------------------------------------------------

class _NvmlUtilization(ctypes.Structure):
    _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]


class _NvmlMemory(ctypes.Structure):
    _fields_ = [("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong), ("used", ctypes.c_ulonglong)]


class _NvmlMemoryV2(ctypes.Structure):
    _fields_ = [
        ("version", ctypes.c_uint),
        ("total", ctypes.c_ulonglong),
        ("reserved", ctypes.c_ulonglong),
        ("free", ctypes.c_ulonglong),
        ("used", ctypes.c_ulonglong),
    ]


_NVML_MEMORY_V2_VERSION = ctypes.sizeof(_NvmlMemoryV2) | (2 << 24)
_NVML_TEMPERATURE_GPU = 0


def _empty_gpu() -> dict:
    return dict(percent=None, celsius=None, vram_used=None, vram_total=None, vram_percent=None)


class GPU:
    def __init__(self, index: int = 0):
        self.index = index
        self._lib = None
        self._handle = None
        self._initialized = False
        self._nvml_unavailable = False
        self._mem_v2 = None

    def _connect_nvml(self) -> bool:
        if self._handle is not None:
            return True
        if self._nvml_unavailable:
            return False
        try:
            lib = ctypes.CDLL("libnvidia-ml.so.1")
            lib.nvmlInit_v2.restype = ctypes.c_int
            lib.nvmlShutdown.restype = ctypes.c_int
            lib.nvmlDeviceGetHandleByIndex_v2.argtypes = [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)]
            lib.nvmlDeviceGetHandleByIndex_v2.restype = ctypes.c_int
            lib.nvmlDeviceGetUtilizationRates.argtypes = [ctypes.c_void_p, ctypes.POINTER(_NvmlUtilization)]
            lib.nvmlDeviceGetUtilizationRates.restype = ctypes.c_int
            lib.nvmlDeviceGetTemperature.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_uint)]
            lib.nvmlDeviceGetTemperature.restype = ctypes.c_int
            lib.nvmlDeviceGetMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(_NvmlMemory)]
            lib.nvmlDeviceGetMemoryInfo.restype = ctypes.c_int
            mem_v2 = getattr(lib, "nvmlDeviceGetMemoryInfo_v2", None)
            if mem_v2 is not None:
                mem_v2.argtypes = [ctypes.c_void_p, ctypes.POINTER(_NvmlMemoryV2)]
                mem_v2.restype = ctypes.c_int
            if lib.nvmlInit_v2() != 0:
                return False
            self._lib = lib
            self._initialized = True
            self._mem_v2 = mem_v2
            handle = ctypes.c_void_p()
            if lib.nvmlDeviceGetHandleByIndex_v2(self.index, ctypes.byref(handle)) != 0:
                self.close()
                return False
            self._handle = handle
            return True
        except OSError:
            self._nvml_unavailable = True
            return False

    def _sample_nvml(self) -> dict | None:
        if not self._connect_nvml():
            return None
        lib, handle = self._lib, self._handle
        util = _NvmlUtilization()
        temp = ctypes.c_uint()
        if lib.nvmlDeviceGetUtilizationRates(handle, ctypes.byref(util)) != 0:
            self.close()
            return _empty_gpu()
        if lib.nvmlDeviceGetTemperature(handle, _NVML_TEMPERATURE_GPU, ctypes.byref(temp)) != 0:
            self.close()
            return _empty_gpu()
        used = total = None
        if self._mem_v2 is not None:
            m2 = _NvmlMemoryV2(version=_NVML_MEMORY_V2_VERSION)
            if self._mem_v2(handle, ctypes.byref(m2)) == 0:
                used, total = int(m2.used), int(m2.total)
        if used is None or total is None:
            m1 = _NvmlMemory()
            if lib.nvmlDeviceGetMemoryInfo(handle, ctypes.byref(m1)) != 0:
                self.close()
                return _empty_gpu()
            used, total = int(m1.used), int(m1.total)
        vram_percent = (used / total * 100.0) if total > 0 else None
        return dict(
            percent=float(util.gpu),
            celsius=float(temp.value),
            vram_used=used,
            vram_total=total,
            vram_percent=vram_percent,
        )

    def _sample_amd_sysfs(self) -> dict | None:
        for dev in sorted(glob.glob("/sys/class/drm/card[0-9]*/device")):
            busy_p = Path(dev) / "gpu_busy_percent"
            if not busy_p.is_file():
                continue
            pct = number(read_text(busy_p))
            used = number(read_text(Path(dev) / "mem_info_vram_used"))
            total = number(read_text(Path(dev) / "mem_info_vram_total"))
            celsius = None
            for t in glob.glob(f"{dev}/hwmon/hwmon*/temp1_input"):
                tv = number(read_text(t))
                if tv is not None:
                    celsius = round(tv / 1000.0, 1)
                    break
            vp = (used / total * 100.0) if (used is not None and total and total > 0) else None
            return dict(
                percent=pct,
                celsius=celsius,
                vram_used=int(used) if used is not None else None,
                vram_total=int(total) if total is not None else None,
                vram_percent=vp,
            )
        return None

    def _sample_smi(self) -> dict:
        out = command(
            [
                "nvidia-smi", f"--id={self.index}",
                "--query-gpu=utilization.gpu,temperature.gpu,memory.used,memory.total",
                "--format=csv,noheader,nounits",
            ],
            timeout=1.5,
        )
        if not out:
            return _empty_gpu()
        try:
            util, temp, used, total = map(float, out.splitlines()[0].split(","))
            vram_used = int(used * 1024 * 1024)
            vram_total = int(total * 1024 * 1024)
            vram_percent = (used / total * 100.0) if total > 0 else None
            return dict(percent=util, celsius=temp, vram_used=vram_used, vram_total=vram_total, vram_percent=vram_percent)
        except (ValueError, IndexError):
            return _empty_gpu()

    def sample(self) -> dict:
        res = self._sample_nvml()
        if res is not None:
            return res
        smi = self._sample_smi()
        if smi.get("percent") is not None or smi.get("vram_total") is not None:
            return smi
        amd = self._sample_amd_sysfs()
        return amd if amd is not None else _empty_gpu()

    def close(self) -> None:
        if self._initialized and self._lib is not None:
            try:
                self._lib.nvmlShutdown()
            except Exception:
                pass
        self._lib = None
        self._handle = None
        self._initialized = False
        self._mem_v2 = None


# ---------------------------------------------------------------------------
# MPRIS Music Player (via playerctl, with friendly player name)
# ---------------------------------------------------------------------------

def friendly_player_name(raw_player: str) -> str:
    p = (raw_player or "").strip()
    if not p:
        return ""
    base = p.split(".", 1)[0].lower()
    mapping = {
        "spotify": "Spotify",
        "chromium": "Chrome",
        "chrome": "Chrome",
        "firefox": "Firefox",
        "vlc": "VLC",
        "mpv": "mpv",
        "rhythmbox": "Rhythmbox",
        "elisa": "Elisa",
        "amberol": "Amberol",
        "strawberry": "Strawberry",
        "youtube-music": "YouTube Music",
    }
    return mapping.get(base, base.capitalize())


_PLAYERCTL_WARNED = False


def sample_music(settings: dict) -> dict:
    global _PLAYERCTL_WARNED
    empty = dict(status="No player", title="No music playing", artist="", album="", player="")
    if not settings.get("enabled", True):
        return dict(empty, status="Disabled")
    if not shutil.which("playerctl"):
        if not _PLAYERCTL_WARNED:
            LOG.warning(
                "playerctl not found; MPRIS music telemetry disabled until installed "
                "(apt: playerctl | dnf: playerctl | pacman: playerctl)"
            )
            _PLAYERCTL_WARNED = True
        return dict(empty, status="Unavailable")
    players = [
        p for p in command(["playerctl", "--list-all"]).splitlines()[:10]
        if p and "luminadesk" not in p.lower() and "wwe" not in p.lower()
    ]
    req = str(settings.get("player") or "auto").strip()
    if req != "auto":
        players = [p for p in players if p == req or p.startswith(req + ".")]
    candidates = []
    for player in players:
        status = command(["playerctl", "--player", player, "status"], timeout=1.0)
        if status:
            prio = 0 if status == "Playing" else (1 if status == "Paused" else 2)
            candidates.append((prio, player, status))
    if not candidates:
        return empty
    _, player, status = min(candidates)
    fmt = "{{xesam:title}}\x1f{{xesam:artist}}\x1f{{xesam:album}}"
    meta = command(["playerctl", "--player", player, "metadata", "--format", fmt], timeout=1.0, strip=False)
    parts = (meta.split("\x1f") + ["", "", ""])[:3]
    title, artist, album = map(clean_text, parts)
    return dict(
        status=status,
        title=title or ("No music playing" if status == "Stopped" else "Untitled"),
        artist=artist,
        album=album,
        player=friendly_player_name(player),
    )


# ---------------------------------------------------------------------------
# Weather (Taiwan CWA + MOENV + Open-Meteo, 100% English descriptions)
# ---------------------------------------------------------------------------

def _cwa_float(val):
    v = number(val)
    if v is None or v <= -90:
        return None
    return v


def parse_open_meteo(payload: dict, fetched_at: float) -> dict:
    current = payload.get("current")
    if not isinstance(current, dict):
        raise ValueError("Missing Open-Meteo current object")
    required = (
        "temperature_2m", "relative_humidity_2m", "apparent_temperature",
        "rain", "weather_code", "wind_speed_10m", "wind_direction_10m",
    )
    values = {k: number(current.get(k)) for k in required}
    if any(v is None for v in values.values()):
        raise ValueError("Missing numeric Open-Meteo fields")

    sunrise = sunset = "--:--"
    try:
        daily = payload.get("daily") or {}
        sr = (daily.get("sunrise") or [""])[0]
        ss = (daily.get("sunset") or [""])[0]
        if "T" in sr:
            sunrise = sr.split("T")[1]
        if "T" in ss:
            sunset = ss.split("T")[1]
    except Exception:
        pass

    uv_index = 0.0
    rain_prob = 0
    try:
        hourly = payload.get("hourly") or {}
        times = hourly.get("time") or []
        now_str = dt.datetime.now().strftime("%Y-%m-%dT%H:00")
        if now_str in times:
            idx = times.index(now_str)
            u = number((hourly.get("uv_index") or [])[idx])
            p = number((hourly.get("precipitation_probability") or [])[idx])
            if u is not None:
                uv_index = u
            if p is not None:
                rain_prob = int(round(p))
    except Exception:
        pass

    code = int(values["weather_code"])
    return dict(
        temperature=values["temperature_2m"],
        feels=values["apparent_temperature"],
        humidity=values["relative_humidity_2m"],
        rain=values["rain"],
        wind=values["wind_speed_10m"],
        direction=wind_direction(values["wind_direction_10m"]),
        description=WEATHER_CODES.get(code, "Fair"),
        uv_index=uv_index,
        rain_prob=rain_prob,
        sunrise=sunrise,
        sunset=sunset,
        fetched_at=fetched_at,
        source="Open-Meteo",
    )


def _fetch_cwa_weather(keys: dict) -> dict:
    cwa_key = keys["cwa_api_key"]
    auto_station = keys.get("cwa_station", "信義")
    uv_station = keys.get("cwa_uv_station", "臺北")
    town_name = keys.get("cwa_township", "信義區")

    obs_url = "https://opendata.cwa.gov.tw/api/v1/rest/datastore/O-A0001-001?" + urllib.parse.urlencode(
        {"Authorization": cwa_key, "StationName": auto_station}
    )
    req_obs = urllib.request.Request(obs_url, headers={"User-Agent": "LuminaDesk/4.0"})
    with urllib.request.urlopen(req_obs, timeout=10) as resp:
        obs_data = json.loads(resp.read(512_000))
    stations = obs_data.get("records", {}).get("Station", [])
    if not stations:
        raise ValueError(f"CWA station {auto_station} not found")
    st = stations[0]
    we = st.get("WeatherElement", {})

    temp = _cwa_float(we.get("AirTemperature"))
    hum = _cwa_float(we.get("RelativeHumidity"))
    wind_ms = _cwa_float(we.get("WindSpeed"))
    wind_dir = _cwa_float(we.get("WindDirection"))
    rain_mm = _cwa_float((we.get("Now") or {}).get("Precipitation"))
    desc_raw = clean_text(we.get("Weather", ""))
    desc = "" if desc_raw in ("", "-99", "-998") else desc_raw
    obs_time = clean_text((st.get("ObsTime") or {}).get("DateTime", ""))

    uv = None
    try:
        uv_url = "https://opendata.cwa.gov.tw/api/v1/rest/datastore/O-A0003-001?" + urllib.parse.urlencode(
            {"Authorization": cwa_key, "StationName": uv_station}
        )
        req_uv = urllib.request.Request(uv_url, headers={"User-Agent": "LuminaDesk/4.0"})
        with urllib.request.urlopen(req_uv, timeout=10) as resp:
            uv_data = json.loads(resp.read(512_000))
        uv_stations = uv_data.get("records", {}).get("Station", [])
        if uv_stations:
            uv_we = uv_stations[0].get("WeatherElement", {})
            uv = _cwa_float(uv_we.get("UVIndex"))
            if not desc:
                fb = clean_text(uv_we.get("Weather", ""))
                if fb not in ("", "-99", "-998"):
                    desc = fb
    except Exception as err:
        LOG.debug("CWA UV fetch failed: %s", err)

    feels = temp
    rain_prob = None
    wx_code = None
    try:
        fc_url = "https://opendata.cwa.gov.tw/api/v1/rest/datastore/F-D0047-061?" + urllib.parse.urlencode(
            {"Authorization": cwa_key, "LocationName": town_name}
        )
        req_fc = urllib.request.Request(fc_url, headers={"User-Agent": "LuminaDesk/4.0"})
        with urllib.request.urlopen(req_fc, timeout=10) as resp:
            fc_data = json.loads(resp.read(1_024_000))
        locs = fc_data.get("records", {}).get("Locations", [{}])[0].get("Location", [])
        if locs:
            for elem in locs[0].get("WeatherElement", []):
                ename = elem.get("ElementName")
                times = elem.get("Time", [])
                if not times:
                    continue
                ev = (times[0].get("ElementValue") or [{}])[0]
                if ename == "3小時降雨機率":
                    p = _cwa_float(ev.get("ProbabilityOfPrecipitation"))
                    if p is not None:
                        rain_prob = int(round(p))
                elif ename == "體感溫度":
                    ap = _cwa_float(ev.get("ApparentTemperature"))
                    if ap is not None:
                        feels = ap
                elif ename == "天氣現象":
                    wx_code = clean_text(str(ev.get("WeatherCode") or "")) or wx_code
                    if not desc:
                        desc = clean_text(str(ev.get("Weather") or ""))
    except Exception as err:
        LOG.debug("CWA forecast fetch failed: %s", err)

    if temp is None or hum is None:
        raise ValueError("CWA observation missing temp/humidity")

    return dict(
        temperature=temp,
        feels=feels if feels is not None else temp,
        humidity=hum,
        rain=rain_mm if rain_mm is not None else 0.0,
        wind=round(wind_ms * 3.6, 1) if wind_ms is not None else 0.0,
        direction=wind_direction(wind_dir if wind_dir is not None else 0.0),
        description=translate_cwa_weather(desc, wx_code=wx_code),
        uv_index=uv,
        rain_prob=rain_prob,
        fetched_at=time.time(),
        observed_at=obs_time,
        source=f"CWA {auto_station}/{town_name}",
    )


def _fetch_moenv_aqi(keys: dict) -> tuple[float | None, float | None]:
    moenv_key = keys.get("moenv_api_key")
    if not moenv_key:
        return None, None
    site = keys.get("moenv_station", "松山")
    url = "https://data.moenv.gov.tw/api/v2/aqx_p_432?" + urllib.parse.urlencode(
        {"api_key": moenv_key, "language": "zh", "limit": 100}
    )
    req = urllib.request.Request(url, headers={"User-Agent": "LuminaDesk/4.0"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read(512_000))
    records = data if isinstance(data, list) else data.get("records", [])
    for rec in records:
        if rec.get("sitename") == site:
            return number(rec.get("aqi")), number(rec.get("pm2.5"))
    return None, None


def valid_weather_cache(value) -> dict | None:
    if not isinstance(value, dict):
        return None
    numeric = ("temperature", "feels", "humidity", "rain", "wind", "fetched_at")
    if any(number(value.get(k)) is None for k in numeric):
        return None
    if not isinstance(value.get("description"), str) or not isinstance(value.get("direction"), str):
        return None
    out = dict(value)
    out["description"] = translate_cwa_weather(out["description"])
    return out


def fetch_weather(
    root: Path,
    settings: dict,
    cache: Path,
    previous: dict | None,
    config_dir: Path | None = None,
) -> dict | None:
    cfg_dir = resolve_config_dir(root, config_dir)
    keys = read_json(cfg_dir / "api_keys.json")
    if not isinstance(keys, dict):
        keys = read_json(root / "config" / "api_keys.json", {}) or {}
    weather = None

    if keys.get("cwa_api_key"):
        try:
            weather = _fetch_cwa_weather(keys)
        except Exception as err:
            LOG.warning("CWA weather failed, falling back to Open-Meteo: %s", err)

    fields = "temperature_2m,relative_humidity_2m,apparent_temperature,rain,weather_code,wind_speed_10m,wind_direction_10m"
    query = dict(
        latitude=settings.get("latitude", 25.0330),
        longitude=settings.get("longitude", 121.5654),
        current=fields,
        hourly="uv_index,precipitation_probability",
        forecast_days=1,
        daily="sunrise,sunset",
        timezone="auto",
        wind_speed_unit="kmh",
        temperature_unit="celsius",
        precipitation_unit="mm",
    )
    try:
        req = urllib.request.Request(
            "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(query),
            headers={"User-Agent": "LuminaDesk/4.0"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            om_data = json.loads(resp.read(256_000))
        om_weather = parse_open_meteo(om_data, time.time())
        if weather is None:
            weather = om_weather
        else:
            weather["sunrise"] = om_weather.get("sunrise", "--:--")
            weather["sunset"] = om_weather.get("sunset", "--:--")
            if weather.get("uv_index") is None:
                weather["uv_index"] = om_weather.get("uv_index")
            if weather.get("rain_prob") is None:
                weather["rain_prob"] = om_weather.get("rain_prob")
            if not weather.get("description") or weather.get("description") == "Fair":
                weather["description"] = translate_cwa_weather(weather.get("description", ""), om_fallback=om_weather.get("description", ""))
    except Exception as err:
        if weather is None:
            LOG.warning("Open-Meteo weather failed; keeping cache: %s", err)
            return previous
        weather.setdefault("sunrise", (previous or {}).get("sunrise", "--:--"))
        weather.setdefault("sunset", (previous or {}).get("sunset", "--:--"))

    aqi, pm25 = None, None
    if keys.get("moenv_api_key"):
        try:
            aqi, pm25 = _fetch_moenv_aqi(keys)
        except Exception as err:
            LOG.debug("MOENV AQI failed: %s", err)

    if aqi is None or pm25 is None:
        try:
            aqi_q = dict(
                latitude=settings.get("latitude", 25.0330),
                longitude=settings.get("longitude", 121.5654),
                current="us_aqi,pm2_5",
                timezone="auto",
            )
            req_aqi = urllib.request.Request(
                "https://air-quality-api.open-meteo.com/v1/air-quality?" + urllib.parse.urlencode(aqi_q),
                headers={"User-Agent": "LuminaDesk/4.0"},
            )
            with urllib.request.urlopen(req_aqi, timeout=10) as resp:
                aqi_data = json.loads(resp.read(256_000))
            cur = aqi_data.get("current", {})
            if aqi is None:
                aqi = number(cur.get("us_aqi"))
            if pm25 is None:
                pm25 = number(cur.get("pm2_5"))
        except Exception as err:
            LOG.debug("Open-Meteo AQI failed: %s", err)

    weather["aqi"] = aqi
    weather["pm25"] = pm25
    weather["description"] = translate_cwa_weather(weather.get("description", ""))
    atomic_write(cache / "weather.json", json.dumps(weather, ensure_ascii=False) + "\n")
    return weather


def date_labels() -> dict:
    now = dt.datetime.now()
    days = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
    months = (
        "January", "February", "March", "April", "May", "June",
        "July", "August", "September", "October", "November", "December",
    )
    return dict(
        date=f"{days[now.weekday()]}, {now.day:02d} {months[now.month - 1]} {now.year}",
        time=now.strftime("%H:%M:%S"),
    )


def run(root: Path, cache: Path, once: bool = False, config_dir: Path | None = None) -> dict:
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    cfg_dir = resolve_config_dir(root, config_dir)
    settings_path = cfg_dir / "settings.json"
    settings = load_settings(root, config_dir=cfg_dir)
    last_mtime = settings_path.stat().st_mtime if settings_path.is_file() else 0.0

    lock_f = (cache / "collector.lock").open("a")
    try:
        if not once:
            try:
                fcntl.flock(lock_f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("A LuminaDesk Linux collector is already running")

        cpu = CPU()
        gpu_mon = GPU()
        temp_cfg = settings.get("temperature") or {}
        temp = CPUTemperature(str(temp_cfg.get("sensor_path") or temp_cfg.get("provider") or "auto"))
        net = Network(str((settings.get("network") or {}).get("interface") or "auto"))
        alerts_cfg = settings.get("alerts") or {}
        alerts = {
            k: AlertState(alerts_cfg.get(k) or {})
            for k in ("cpu", "ram", "temperature")
        }
        weather = valid_weather_cache(read_json(cache / "weather.json"))
        track = dict(status="No player", title="No music playing", artist="", album="", player="")
        executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="luminadesk-col")
        weather_fut = music_fut = None
        next_weather = next_music = 0.0
        music_updated_at = 0.0
        stopped = False

        def _stop(*_):
            nonlocal stopped
            stopped = True

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)

        if once:
            time.sleep(0.15)
            weather_cfg = settings.get("weather") or {"enabled": True}
            if weather_cfg.get("enabled", True) and weather is None:
                weather = fetch_weather(root, weather_cfg, cache, weather, config_dir=cfg_dir)
            track = sample_music(settings.get("music") or {"enabled": True})
            music_updated_at = time.time()

        snapshot: dict = {}
        try:
            while not stopped:
                tick = time.monotonic()
                if not once and settings_path.is_file():
                    mt = settings_path.stat().st_mtime
                    if mt != last_mtime:
                        last_mtime = mt
                        new_s = read_json(settings_path)
                        if isinstance(new_s, dict):
                            settings = new_s
                            net = Network(str((settings.get("network") or {}).get("interface") or "auto"))
                            t_cfg = settings.get("temperature") or {}
                            temp = CPUTemperature(str(t_cfg.get("sensor_path") or t_cfg.get("provider") or "auto"))
                            next_weather = 0.0

                if weather_fut is not None and weather_fut.done():
                    try:
                        weather = weather_fut.result()
                    except Exception as err:
                        LOG.warning("Weather worker error: %s", err)
                    weather_fut = None
                if music_fut is not None and music_fut.done():
                    try:
                        track = music_fut.result()
                        music_updated_at = time.time()
                    except Exception as err:
                        LOG.debug("Music worker error: %s", err)
                    music_fut = None

                w_cfg = settings.get("weather") or {"enabled": True, "refresh_seconds": 120}
                m_cfg = settings.get("music") or {"enabled": True, "refresh_seconds": 2}
                if not once and w_cfg.get("enabled", True) and tick >= next_weather and weather_fut is None:
                    weather_fut = executor.submit(fetch_weather, root, w_cfg, cache, weather, cfg_dir)
                    next_weather = tick + max(30, int(w_cfg.get("refresh_seconds", 120)))
                if not once and m_cfg.get("enabled", True) and tick >= next_music and music_fut is None:
                    music_fut = executor.submit(sample_music, m_cfg)
                    next_music = tick + max(1, int(m_cfg.get("refresh_seconds", 2)))

                cpu_pct = cpu.sample()
                ram = sample_memory()
                temperature = temp.sample(tick)
                network = net.sample(tick)
                gpu = gpu_mon.sample()
                levels = dict(
                    cpu=alerts["cpu"].update(cpu_pct, tick),
                    ram=alerts["ram"].update(ram.get("percent"), tick),
                    temperature=alerts["temperature"].update(temperature.get("celsius"), tick),
                )
                now = time.time()
                if not m_cfg.get("enabled", True):
                    track = dict(status="Disabled", title="No music playing", artist="", album="", player="")
                elif music_updated_at and now - music_updated_at > 30:
                    track = dict(status="No player", title="No music playing", artist="", album="", player="")

                snapshot = dict(
                    updated_at=now,
                    clock=date_labels(),
                    cpu=cpu_pct,
                    gpu=gpu,
                    ram=ram,
                    temperature=temperature,
                    network=network,
                    alerts=levels,
                    weather=weather if w_cfg.get("enabled", True) else None,
                    music=track,
                    music_updated_at=music_updated_at,
                )
                atomic_write(cache / "state.json", json.dumps(snapshot, ensure_ascii=False, allow_nan=False) + "\n")
                if once:
                    return snapshot
                deadline = tick + 1.0
                while not stopped and time.monotonic() < deadline:
                    time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
        finally:
            gpu_mon.close()
            executor.shutdown(wait=False, cancel_futures=True)
        return snapshot
    finally:
        lock_f.close()


def main() -> int:
    p = argparse.ArgumentParser(description="LuminaDesk Linux Telemetry Collector")
    p.add_argument("--root", type=Path, default=ROOT)
    p.add_argument("--config-dir", type=Path, default=None)
    p.add_argument("--cache", type=Path, default=default_cache_dir())
    p.add_argument("--once", action="store_true", help="Sample once, write state.json, and exit")
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        run(args.root.resolve(), args.cache, once=args.once, config_dir=args.config_dir)
        return 0
    except Exception as err:
        LOG.error("%s", err)
        return 1


if __name__ == "__main__":
    sys.exit(main())
