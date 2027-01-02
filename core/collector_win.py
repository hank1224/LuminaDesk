#!/usr/bin/env python3
"""LuminaDesk Windows Telemetry Collector (Python standard library only).

Samples CPU (GetSystemTimes 1s delta), RAM (GlobalMemoryStatusEx),
NVIDIA GPU/VRAM/Temp (direct nvml.dll via ctypes, nvidia-smi fallback),
CPU Temp (WHQL-signed PawnIO bridge / HWiNFO64 Shared Memory / driverless CPU Clock GHz — NEVER WinRing0),
Network rx/tx (iphlpapi.dll GetIfTable2 64-bit counters),
and Taiwan CWA + MOENV + Open-Meteo weather/AQI/UV/sunrise/sunset.

All network calls execute asynchronously on a ThreadPoolExecutor.
Writes state.json atomically to %LOCALAPPDATA%\\LuminaDesk\\cache\\state.json and hot-reloads settings.json.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import ctypes
from ctypes import wintypes
import datetime as dt
import json
import logging
import math
import os
from pathlib import Path
import re
import signal
import struct
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

from color_spec import (  # noqa: E402
    AlertState,
    CWA_EXACT_EN,
    CWA_WX_CODE_EN,
    WEATHER_CODES,
    _is_ascii_text,
    clean_text,
    normalize_interface_name as _normalize_interface_name,
    number,
    translate_cwa_weather,
    wind_direction,
)

LOG = logging.getLogger("luminadesk.collector")
ROOT = Path(__file__).resolve().parents[1]


def default_cache_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "LuminaDesk" / "cache"


def default_install_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "LuminaDesk" / "app"


def default_config_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "LuminaDesk" / "config"


def read_install_meta(root: Path = ROOT) -> dict:
    meta = read_json(Path(root) / "install_meta.json")
    return meta if isinstance(meta, dict) else {}


def resolve_config_dir(root: Path = ROOT, config_dir: Path | None = None) -> Path:
    """Resolve user config directory cleanly across standalone install, dev checkout, and tests."""
    if config_dir is not None:
        return Path(config_dir).expanduser().resolve()
    env_cfg = os.environ.get("LUMINADESK_CONFIG_DIR", "").strip()
    if env_cfg:
        return Path(env_cfg).expanduser().resolve()
    root_res = Path(root).expanduser().resolve()
    meta = read_install_meta(root_res)
    if meta.get("config_dir"):
        return Path(str(meta["config_dir"])).expanduser().resolve()
    standalone_cfg = default_config_dir()
    if root_res == default_install_dir().resolve():
        return standalone_cfg
    if (root_res / "config" / "settings.json").is_file():
        return root_res / "config"
    return root_res / "config"


def resolve_cache_dir(root: Path = ROOT, cache_dir: Path | None = None) -> Path:
    """Resolve runtime cache directory cleanly across standalone install, dev checkout, and tests."""
    if cache_dir is not None:
        return Path(cache_dir).expanduser().resolve()
    env_cache = os.environ.get("LUMINADESK_CACHE_DIR", "").strip()
    if env_cache:
        return Path(env_cache).expanduser().resolve()
    root_res = Path(root).expanduser().resolve()
    meta = read_install_meta(root_res)
    if meta.get("cache_dir"):
        return Path(str(meta["cache_dir"])).expanduser().resolve()
    return default_cache_dir()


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


def command(args: list[str], timeout: float = 2.0, strip: bool = True) -> str:
    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        p = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            creationflags=creationflags,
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
# Windows CPU (GetSystemTimes 1-second exact delta)
# ---------------------------------------------------------------------------

class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


def _ft_to_u64(ft: _FILETIME) -> int:
    return (ft.dwHighDateTime << 32) | ft.dwLowDateTime


class CPU:
    def __init__(self):
        self._k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._k32.GetSystemTimes.argtypes = [
            ctypes.POINTER(_FILETIME),
            ctypes.POINTER(_FILETIME),
            ctypes.POINTER(_FILETIME),
        ]
        self._k32.GetSystemTimes.restype = wintypes.BOOL
        self._prev: tuple[int, int, int] | None = self._read()

    def _read(self) -> tuple[int, int, int] | None:
        idle, kernel, user = _FILETIME(), _FILETIME(), _FILETIME()
        if not self._k32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            return None
        return (_ft_to_u64(idle), _ft_to_u64(kernel), _ft_to_u64(user))

    def sample(self) -> float | None:
        cur = self._read()
        if cur is None:
            return None
        prev = self._prev
        self._prev = cur
        if prev is None:
            return None
        d_idle = cur[0] - prev[0]
        d_kern = cur[1] - prev[1]
        d_user = cur[2] - prev[2]
        total = d_kern + d_user
        if total <= 0:
            return 0.0
        busy = max(0, total - d_idle)
        return max(0.0, min(100.0, (busy / total) * 100.0))


# ---------------------------------------------------------------------------
# Windows Memory (GlobalMemoryStatusEx)
# ---------------------------------------------------------------------------

class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", wintypes.DWORD),
        ("dwMemoryLoad", wintypes.DWORD),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


_K32 = ctypes.WinDLL("kernel32", use_last_error=True)
_K32.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(_MEMORYSTATUSEX)]
_K32.GlobalMemoryStatusEx.restype = wintypes.BOOL


def sample_memory() -> dict:
    st = _MEMORYSTATUSEX()
    st.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
    if not _K32.GlobalMemoryStatusEx(ctypes.byref(st)) or st.ullTotalPhys == 0:
        return dict(used=None, total=None, percent=None)
    used = int(st.ullTotalPhys - st.ullAvailPhys)
    total = int(st.ullTotalPhys)
    pct = (used / total) * 100.0
    return dict(used=used, total=total, percent=pct)


# ---------------------------------------------------------------------------
# Windows Network (iphlpapi.dll GetIfTable2 — 64-bit byte counters)
# ---------------------------------------------------------------------------

class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _MIB_IF_ROW2(ctypes.Structure):
    _fields_ = [
        ("InterfaceLuid", ctypes.c_uint64),
        ("InterfaceIndex", wintypes.DWORD),
        ("InterfaceGuid", _GUID),
        ("Alias", wintypes.WCHAR * 257),
        ("Description", wintypes.WCHAR * 257),
        ("PhysicalAddressLength", wintypes.DWORD),
        ("PhysicalAddress", ctypes.c_ubyte * 32),
        ("PermanentPhysicalAddress", ctypes.c_ubyte * 32),
        ("Mtu", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TunnelType", wintypes.DWORD),
        ("MediaType", wintypes.DWORD),
        ("PhysicalMediumType", wintypes.DWORD),
        ("AccessType", wintypes.DWORD),
        ("DirectionType", wintypes.DWORD),
        ("InterfaceAndOperStatusFlags", ctypes.c_ubyte),
        ("_pad_flags", ctypes.c_ubyte * 3),
        ("OperStatus", wintypes.DWORD),
        ("AdminStatus", wintypes.DWORD),
        ("MediaConnectState", wintypes.DWORD),
        ("NetworkGuid", _GUID),
        ("ConnectionType", wintypes.DWORD),
        ("TransmitLinkSpeed", ctypes.c_uint64),
        ("ReceiveLinkSpeed", ctypes.c_uint64),
        ("InOctets", ctypes.c_uint64),
        ("InUcastPkts", ctypes.c_uint64),
        ("InNUcastPkts", ctypes.c_uint64),
        ("InDiscards", ctypes.c_uint64),
        ("InErrors", ctypes.c_uint64),
        ("InUnknownProtos", ctypes.c_uint64),
        ("InUcastOctets", ctypes.c_uint64),
        ("InMulticastOctets", ctypes.c_uint64),
        ("InBroadcastOctets", ctypes.c_uint64),
        ("OutOctets", ctypes.c_uint64),
        ("OutUcastPkts", ctypes.c_uint64),
        ("OutNUcastPkts", ctypes.c_uint64),
        ("OutDiscards", ctypes.c_uint64),
        ("OutErrors", ctypes.c_uint64),
        ("OutUcastOctets", ctypes.c_uint64),
        ("OutMulticastOctets", ctypes.c_uint64),
        ("OutBroadcastOctets", ctypes.c_uint64),
        ("OutQLen", ctypes.c_uint64),
    ]


class _MIB_IF_TABLE2(ctypes.Structure):
    _fields_ = [
        ("NumEntries", wintypes.DWORD),
        ("_pad", wintypes.DWORD),
        ("Table", _MIB_IF_ROW2 * 1),
    ]


_IF_OPER_STATUS_UP = 1
_IF_TYPE_SOFTWARE_LOOPBACK = 24
_IF_TYPE_TUNNEL = 131


class Network:
    def __init__(self, preferred: str = "auto"):
        self.preferred = (preferred or "auto").strip()
        self._iphlp = ctypes.WinDLL("iphlpapi", use_last_error=True)
        self._iphlp.GetIfTable2.argtypes = [ctypes.POINTER(ctypes.POINTER(_MIB_IF_TABLE2))]
        self._iphlp.GetIfTable2.restype = wintypes.DWORD
        self._iphlp.FreeMibTable.argtypes = [ctypes.c_void_p]
        self._iphlp.FreeMibTable.restype = None
        self._prev_if: str | None = None
        self._prev_rx: int | None = None
        self._prev_tx: int | None = None
        self._prev_t: float | None = None

    def _enumerate(self) -> list[dict]:
        tbl_ptr = ctypes.POINTER(_MIB_IF_TABLE2)()
        if self._iphlp.GetIfTable2(ctypes.byref(tbl_ptr)) != 0 or not tbl_ptr:
            return []
        out = []
        try:
            count = tbl_ptr.contents.NumEntries
            base_addr = ctypes.addressof(tbl_ptr.contents.Table)
            row_size = ctypes.sizeof(_MIB_IF_ROW2)
            for i in range(count):
                row = _MIB_IF_ROW2.from_address(base_addr + i * row_size)
                if row.Type in (_IF_TYPE_SOFTWARE_LOOPBACK, _IF_TYPE_TUNNEL):
                    continue
                is_hw = bool(row.InterfaceAndOperStatusFlags & 0x01)
                if not is_hw and self.preferred == "auto":
                    continue
                out.append(dict(
                    alias=row.Alias.strip(),
                    desc=row.Description.strip(),
                    up=(row.OperStatus == _IF_OPER_STATUS_UP),
                    speed=int(row.ReceiveLinkSpeed),
                    rx=int(row.InOctets),
                    tx=int(row.OutOctets),
                ))
        finally:
            self._iphlp.FreeMibTable(tbl_ptr)
        return out

    def sample(self, now: float) -> dict:
        rows = self._enumerate()
        chosen = None
        if self.preferred and self.preferred.lower() != "auto":
            pref_l = self.preferred.lower()
            for r in rows:
                if r["alias"].lower() == pref_l or pref_l in r["desc"].lower():
                    chosen = r
                    break
        if chosen is None:
            up_rows = [r for r in rows if r["up"]]
            if up_rows:
                # Prefer highest traffic/link speed physical adapter
                up_rows.sort(key=lambda r: (r["rx"] + r["tx"] > 0, r["speed"], r["rx"] + r["tx"]), reverse=True)
                chosen = up_rows[0]
            elif rows:
                chosen = rows[0]

        if chosen is None:
            self._prev_if = None
            return dict(interface=self.preferred or "--", up=False, rx=None, tx=None)

        name = _normalize_interface_name(chosen["alias"] or chosen["desc"] or "--")
        if not chosen["up"]:
            self._prev_if = name
            self._prev_rx = None
            self._prev_tx = None
            self._prev_t = now
            return dict(interface=name, up=False, rx=None, tx=None)

        rx_rate = tx_rate = 0.0
        if self._prev_if == name and self._prev_rx is not None and self._prev_t is not None:
            dt_s = now - self._prev_t
            if dt_s > 0.05:
                rx_rate = max(0.0, (chosen["rx"] - self._prev_rx) / dt_s)
                tx_rate = max(0.0, (chosen["tx"] - self._prev_tx) / dt_s)
        self._prev_if = name
        self._prev_rx = chosen["rx"]
        self._prev_tx = chosen["tx"]
        self._prev_t = now
        return dict(interface=name, up=True, rx=rx_rate, tx=tx_rate)


# ---------------------------------------------------------------------------
# Safe CPU Temperature (PawnIO -> PawnIO Bridge JSON -> HWiNFO64) & Native CPU Clock
# ---------------------------------------------------------------------------

class _PROCESSOR_POWER_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("Number", wintypes.ULONG),
        ("MaxMhz", wintypes.ULONG),
        ("CurrentMhz", wintypes.ULONG),
        ("MhzLimit", wintypes.ULONG),
        ("MaxIdleState", wintypes.ULONG),
        ("CurrentIdleState", wintypes.ULONG),
    ]


def sample_cpu_clock_ghz() -> float | None:
    """Driverless native Windows CPU clock frequency via CallNtPowerInformation(ProcessorInformation)."""
    try:
        powr = ctypes.WinDLL("powrprof.dll")
        n_cpu = max(1, os.cpu_count() or 1)
        arr = (_PROCESSOR_POWER_INFORMATION * n_cpu)()
        rc = powr.CallNtPowerInformation(11, None, 0, ctypes.byref(arr), ctypes.sizeof(arr))
        if rc == 0:
            mhz = [int(arr[i].CurrentMhz) for i in range(n_cpu) if arr[i].CurrentMhz > 100]
            if mhz:
                return round(max(mhz) / 1000.0, 2)
    except Exception:
        pass
    return None


_FILE_MAP_READ = 0x0004
_HWINFO_SIG = 0x53695748  # 'HWiS'
_HWINFO_SENSOR_TYPE_TEMP = 1
_HWINFO_HDR_FMT = "<IIIqIIIIII"
_HWINFO_HDR_SIZE = struct.calcsize(_HWINFO_HDR_FMT)


class CPUTemperature:
    """Reads AMD Family 17h CPU temperature safely (NEVER WinRing0).

    Priority:
      1. PawnIO direct (PawnIOLib.dll + AMDFamily17.bin, WHQL signed, no 12h limit)
      2. PawnIO background sensor bridge (%LOCALAPPDATA%\\LuminaDesk\\cache\\cpu_temp.json)
      3. Optional HWiNFO64 Shared Memory (if user happens to run it)
      4. Graceful None (HUD can display native driverless CPU Clock GHz instead)
    """

    def __init__(self, provider: str = "auto", cache_dir: Path | None = None):
        self.provider = provider
        self.cache_dir = cache_dir or default_cache_dir()
        self._pawnio = None
        try:
            from pawnio_temp import PawnIOTempReader
            self._pawnio = PawnIOTempReader()
        except Exception:
            self._pawnio = None
        self._k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._k32.OpenFileMappingW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
        self._k32.OpenFileMappingW.restype = wintypes.HANDLE
        self._k32.MapViewOfFile.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t
        ]
        self._k32.MapViewOfFile.restype = ctypes.c_void_p
        self._k32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
        self._k32.UnmapViewOfFile.restype = wintypes.BOOL
        self._k32.CloseHandle.argtypes = [wintypes.HANDLE]
        self._k32.CloseHandle.restype = wintypes.BOOL

    def _read_hwinfo(self) -> tuple[float | None, str]:
        handle = None
        for name in ("Global\\HWiNFO_SENS_SM2", "Local\\HWiNFO_SENS_SM2"):
            h = self._k32.OpenFileMappingW(_FILE_MAP_READ, False, name)
            if h:
                handle = h
                break
        if not handle:
            return None, ""
        try:
            hdr_ptr = self._k32.MapViewOfFile(handle, _FILE_MAP_READ, 0, 0, _HWINFO_HDR_SIZE)
            if not hdr_ptr:
                return None, ""
            try:
                hdr_bytes = ctypes.string_at(hdr_ptr, _HWINFO_HDR_SIZE)
            finally:
                self._k32.UnmapViewOfFile(hdr_ptr)

            (
                sig, _ver, _rev, _poll_time,
                _off_sensor, _sz_sensor, _num_sensor,
                off_read, sz_read, num_read,
            ) = struct.unpack(_HWINFO_HDR_FMT, hdr_bytes)

            if sig != _HWINFO_SIG or sz_read < 284 or num_read == 0 or num_read > 10000:
                return None, ""

            total_size = off_read + sz_read * num_read
            ptr = self._k32.MapViewOfFile(handle, _FILE_MAP_READ, 0, 0, total_size)
            if not ptr:
                return None, ""
            try:
                buf = ctypes.string_at(ptr + off_read, sz_read * num_read)
            finally:
                self._k32.UnmapViewOfFile(ptr)

            best_priority = 99
            best_val = None
            best_label = ""

            for i in range(num_read):
                rec = buf[i * sz_read: i * sz_read + 284]
                r_type = struct.unpack_from("<I", rec, 0)[0]
                if r_type != _HWINFO_SENSOR_TYPE_TEMP:
                    continue
                lbl_orig = rec[12:140].split(b"\x00", 1)[0].decode("mbcs", errors="ignore").strip()
                lbl_user = rec[140:268].split(b"\x00", 1)[0].decode("mbcs", errors="ignore").strip()
                if sz_read < 292:
                    continue
                val = struct.unpack_from("<d", buf, i * sz_read + 284)[0]
                if not math.isfinite(val) or not (5.0 <= val <= 125.0):
                    continue

                label_l = f"{lbl_orig} {lbl_user}".lower()
                if "tctl/tdie" in label_l or "cpu (tctl/tdie)" in label_l:
                    prio = 0
                elif "tctl" in label_l or "tdie" in label_l:
                    prio = 1
                elif "cpu package" in label_l or "core max" in label_l:
                    prio = 2
                elif label_l.startswith("cpu") and "temp" not in label_l.replace("cpu", ""):
                    prio = 3
                elif "cpu" in label_l and "gpu" not in label_l and "vrm" not in label_l:
                    prio = 4
                else:
                    continue

                if prio < best_priority:
                    best_priority = prio
                    best_val = float(val)
                    best_label = lbl_user or lbl_orig
                    if prio == 0:
                        break
            return best_val, best_label
        except Exception as err:
            LOG.debug("HWiNFO64 read failed: %s", err)
            return None, ""
        finally:
            self._k32.CloseHandle(handle)

    def _read_pawnio_bridge(self) -> tuple[float | None, str]:
        bridge = self.cache_dir / "cpu_temp.json"
        if not bridge.is_file():
            return None, ""
        data = read_json(bridge)
        if not isinstance(data, dict):
            return None, ""
        ts = number(data.get("updated_at"))
        val = number(data.get("celsius"))
        if ts is not None and val is not None and (time.time() - ts) <= 6.0 and 5.0 <= val <= 125.0:
            return float(val), str(data.get("label") or "Tctl")
        return None, ""

    def sample(self, _now: float) -> dict:
        clk = sample_cpu_clock_ghz()
        if self.provider != "off":
            if self._pawnio is not None:
                pv = self._pawnio.sample()
                if pv is not None:
                    return dict(celsius=pv, label="Tctl", source="pawnio", clock_ghz=clk)
            bv, bl = self._read_pawnio_bridge()
            if bv is not None:
                return dict(celsius=bv, label=bl, source="pawnio_bridge", clock_ghz=clk)
            val, label = self._read_hwinfo()
            if val is not None:
                return dict(celsius=val, label=label, source="hwinfo64", clock_ghz=clk)
        return dict(celsius=None, label="", source="none", clock_ghz=clk)

    def close(self) -> None:
        if self._pawnio is not None:
            self._pawnio.close()


# ---------------------------------------------------------------------------
# NVIDIA GPU via direct nvml.dll (ctypes), nvidia-smi fallback
# ---------------------------------------------------------------------------

class _NvmlUtilization(ctypes.Structure):
    _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]


class _NvmlMemory(ctypes.Structure):
    _fields_ = [
        ("total", ctypes.c_ulonglong),
        ("free", ctypes.c_ulonglong),
        ("used", ctypes.c_ulonglong),
    ]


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
    """Direct persistent NVML reader via nvml.dll (zero per-second process forks)."""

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
        candidates = [
            "nvml.dll",
            r"C:\Windows\System32\nvml.dll",
            r"C:\Program Files\NVIDIA Corporation\NVSMI\nvml.dll",
        ]
        lib = None
        for cand in candidates:
            try:
                lib = ctypes.CDLL(cand)
                break
            except OSError:
                continue
        if lib is None:
            self._nvml_unavailable = True
            return False
        try:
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
        except Exception:
            self.close()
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

    def _sample_smi(self) -> dict:
        out = command(
            [
                "nvidia-smi",
                f"--id={self.index}",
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
            return dict(
                percent=util,
                celsius=temp,
                vram_used=vram_used,
                vram_total=vram_total,
                vram_percent=vram_percent,
            )
        except (ValueError, IndexError):
            return _empty_gpu()

    def sample(self) -> dict:
        res = self._sample_nvml()
        return res if res is not None else self._sample_smi()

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
# Weather & Air Quality (Taiwan CWA + MOENV + Open-Meteo fallback)
# ---------------------------------------------------------------------------

def _cwa_float(val):
    v = number(val)
    if v is None or v <= -90:
        return None
    return v


def _load_api_keys(root: Path, config_dir: Path | None = None) -> dict:
    cfg_dir = resolve_config_dir(root, config_dir)
    return read_json(cfg_dir / "api_keys.json", {}) or {}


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

    sunset = sunrise = "--:--"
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
            uvs = hourly.get("uv_index") or []
            probs = hourly.get("precipitation_probability") or []
            if idx < len(uvs):
                uv = number(uvs[idx])
                if uv is not None:
                    uv_index = uv
            next_probs = [number(p) for p in probs[idx: idx + 3] if p is not None]
            if next_probs:
                rain_prob = int(round(max(next_probs)))
    except Exception:
        pass

    return dict(
        temperature=values["temperature_2m"],
        feels=values["apparent_temperature"],
        humidity=values["relative_humidity_2m"],
        rain=values["rain"],
        wind=values["wind_speed_10m"],
        direction=wind_direction(values["wind_direction_10m"]),
        description=WEATHER_CODES.get(int(values["weather_code"]), "Unknown conditions"),
        sunset=sunset,
        sunrise=sunrise,
        uv_index=uv_index,
        rain_prob=rain_prob,
        fetched_at=fetched_at,
        observed_at=clean_text(current.get("time", "")),
    )


def _fetch_cwa_weather(keys: dict) -> dict | None:
    cwa_key = keys.get("cwa_api_key")
    if not cwa_key:
        return None
    auto_station = keys.get("cwa_auto_station", "信義")
    uv_station = keys.get("cwa_uv_station", keys.get("cwa_station", "臺北"))
    town_name = keys.get("cwa_town", "信義區")

    obs_url = "https://opendata.cwa.gov.tw/api/v1/rest/datastore/O-A0001-001?" + urllib.parse.urlencode({
        "Authorization": cwa_key, "StationName": auto_station,
    })
    req = urllib.request.Request(obs_url, headers={"User-Agent": "LuminaDesk/1.0"})
    with urllib.request.urlopen(req, timeout=10) as resp:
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
        uv_url = "https://opendata.cwa.gov.tw/api/v1/rest/datastore/O-A0003-001?" + urllib.parse.urlencode({
            "Authorization": cwa_key, "StationName": uv_station,
        })
        req_uv = urllib.request.Request(uv_url, headers={"User-Agent": "LuminaDesk/1.0"})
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
    except Exception:
        pass

    feels = temp
    rain_prob = None
    wx_code = ""
    wx_fc_desc = ""
    try:
        fc_url = "https://opendata.cwa.gov.tw/api/v1/rest/datastore/F-D0047-061?" + urllib.parse.urlencode({
            "Authorization": cwa_key, "LocationName": town_name,
        })
        req_fc = urllib.request.Request(fc_url, headers={"User-Agent": "LuminaDesk/1.0"})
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
                    wx_code = clean_text(str(ev.get("WeatherCode") or ""), limit=8)
                    wx_fc_desc = clean_text(str(ev.get("Weather") or ""), limit=64)
    except Exception:
        pass

    if temp is None or hum is None:
        raise ValueError("CWA observation missing temp/humidity")

    en_desc = translate_cwa_weather(desc or wx_fc_desc, wx_code=wx_code, om_fallback="")
    return dict(
        temperature=temp,
        feels=feels if feels is not None else temp,
        humidity=hum,
        rain=rain_mm if rain_mm is not None else 0.0,
        wind=round(wind_ms * 3.6, 1) if wind_ms is not None else 0.0,
        direction=wind_direction(wind_dir if wind_dir is not None else 0.0),
        description=en_desc,
        cwa_wx_code=wx_code,
        uv_index=uv,
        rain_prob=rain_prob,
        fetched_at=time.time(),
        observed_at=obs_time,
        source="CWA Local",
    )


def _fetch_moenv_aqi(keys: dict) -> tuple[float | None, float | None]:
    moenv_key = keys.get("moenv_api_key")
    if not moenv_key:
        return None, None
    site = keys.get("moenv_station", "松山")
    url = "https://data.moenv.gov.tw/api/v2/aqx_p_432?" + urllib.parse.urlencode({
        "api_key": moenv_key, "language": "zh", "limit": 100,
    })
    req = urllib.request.Request(url, headers={"User-Agent": "LuminaDesk/1.0"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read(512_000))
    records = data if isinstance(data, list) else data.get("records", [])
    for rec in records:
        if rec.get("sitename") == site:
            return number(rec.get("aqi")), number(rec.get("pm2.5"))
    return None, None


def fetch_weather(
    root: Path,
    w_cfg: dict,
    cache: Path,
    previous: dict | None,
    config_dir: Path | None = None,
) -> dict | None:
    keys = _load_api_keys(root, config_dir)
    weather = None
    if keys.get("cwa_api_key"):
        try:
            weather = _fetch_cwa_weather(keys)
        except Exception as err:
            LOG.warning("CWA fetch failed, falling back to Open-Meteo: %s", err)

    fields = (
        "temperature_2m,relative_humidity_2m,apparent_temperature,"
        "rain,weather_code,wind_speed_10m,wind_direction_10m"
    )
    query = dict(
        latitude=w_cfg["latitude"],
        longitude=w_cfg["longitude"],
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
            headers={"User-Agent": "LuminaDesk/1.0"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            om = parse_open_meteo(json.loads(resp.read(256_000)), time.time())
        if weather is None:
            weather = om
        else:
            weather["sunrise"] = om.get("sunrise", "--:--")
            weather["sunset"] = om.get("sunset", "--:--")
            if weather.get("uv_index") is None:
                weather["uv_index"] = om.get("uv_index")
            if weather.get("rain_prob") is None:
                weather["rain_prob"] = om.get("rain_prob")
            if not _is_ascii_text(str(weather.get("description") or "")) or weather.get("description") in ("Fair", "Unknown"):
                weather["description"] = translate_cwa_weather(
                    str(weather.get("description") or ""),
                    wx_code=weather.get("cwa_wx_code"),
                    om_fallback=str(om.get("description") or ""),
                )
    except Exception:
        if weather is None:
            return previous
        weather.setdefault("sunrise", (previous or {}).get("sunrise", "--:--"))
        weather.setdefault("sunset", (previous or {}).get("sunset", "--:--"))

    aqi, pm25 = None, None
    if keys.get("moenv_api_key"):
        try:
            aqi, pm25 = _fetch_moenv_aqi(keys)
        except Exception as err:
            LOG.warning("MOENV fetch failed: %s", err)
    if aqi is None or pm25 is None:
        try:
            aqi_q = dict(
                latitude=w_cfg["latitude"],
                longitude=w_cfg["longitude"],
                current="us_aqi,pm2_5",
                timezone="auto",
            )
            req_a = urllib.request.Request(
                "https://air-quality-api.open-meteo.com/v1/air-quality?" + urllib.parse.urlencode(aqi_q),
                headers={"User-Agent": "LuminaDesk/1.0"},
            )
            with urllib.request.urlopen(req_a, timeout=10) as resp:
                cur_a = json.loads(resp.read(256_000)).get("current", {})
            if aqi is None:
                aqi = number(cur_a.get("us_aqi"))
            if pm25 is None:
                pm25 = number(cur_a.get("pm2_5"))
        except Exception:
            pass

    weather["aqi"] = aqi
    weather["pm25"] = pm25
    atomic_write(cache / "weather.json", json.dumps(weather, ensure_ascii=False) + "\n")
    return weather


def valid_weather_cache(value) -> dict | None:
    if not isinstance(value, dict):
        return None
    for k in ("temperature", "feels", "humidity", "rain", "wind", "fetched_at"):
        if number(value.get(k)) is None:
            return None
    desc = value.get("description")
    if not isinstance(desc, str):
        return None
    if not _is_ascii_text(desc):
        value = dict(value)
        value["description"] = translate_cwa_weather(desc, wx_code=value.get("cwa_wx_code"))
    return value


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


def run(root: Path, cache: Path, once: bool = False, config_dir: Path | None = None) -> None:
    cfg_dir = resolve_config_dir(root, config_dir)
    settings_path = cfg_dir / "settings.json"
    settings = load_settings(root, cfg_dir)
    last_settings_mtime = settings_path.stat().st_mtime if settings_path.is_file() else 0.0
    cache.mkdir(parents=True, exist_ok=True)
    cpu = CPU()
    net = Network(settings.get("network", {}).get("interface", "auto"))
    temp = CPUTemperature(settings.get("temperature", {}).get("provider", "auto"), cache_dir=cache)
    gpu_monitor = GPU()
    alert_cfg = settings.get("alerts", {})
    alerts = {k: AlertState(alert_cfg.get(k, {})) for k in ("cpu", "ram", "temperature")}

    weather = valid_weather_cache(read_json(cache / "weather.json"))
    next_weather = 0.0
    weather_future = None
    stopped = False

    import threading

    def stop(*_):
        nonlocal stopped
        stopped = True

    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)

    # Brief warm-up for 1st CPU/Network delta on --once
    if once:
        net.sample(time.monotonic())
        time.sleep(0.25)

    with ThreadPoolExecutor(max_workers=2) as executor:
        try:
            while not stopped:
                tick = time.monotonic()
                if not once and settings_path.is_file():
                    try:
                        mt = settings_path.stat().st_mtime
                    except OSError:
                        mt = last_settings_mtime
                    if mt != last_settings_mtime:
                        last_settings_mtime = mt
                        new_s = read_json(settings_path)
                        if isinstance(new_s, dict):
                            settings = new_s
                            net = Network(settings.get("network", {}).get("interface", "auto"))
                            temp.close()
                            temp = CPUTemperature(settings.get("temperature", {}).get("provider", "auto"), cache_dir=cache)
                            alert_cfg = settings.get("alerts", {})
                            alerts = {k: AlertState(alert_cfg.get(k, {})) for k in ("cpu", "ram", "temperature")}
                            next_weather = 0.0
                if weather_future is not None and weather_future.done():
                    try:
                        weather = weather_future.result()
                    except Exception as err:
                        LOG.warning("Weather task error: %s", err)
                    weather_future = None

                w_cfg = settings.get("weather", {})
                if w_cfg.get("enabled", True):
                    if once:
                        weather = fetch_weather(root, w_cfg, cache, weather, config_dir=cfg_dir)
                    elif tick >= next_weather and weather_future is None:
                        weather_future = executor.submit(fetch_weather, root, w_cfg, cache, weather, cfg_dir)
                        next_weather = tick + max(60.0, float(w_cfg.get("refresh_seconds", 120)))

                percent = cpu.sample()
                ram = sample_memory()
                temperature = temp.sample(tick)
                network = net.sample(tick)
                gpu = gpu_monitor.sample()
                levels = dict(
                    cpu=alerts["cpu"].update(percent, tick),
                    ram=alerts["ram"].update(ram["percent"], tick),
                    temperature=alerts["temperature"].update(temperature["celsius"], tick),
                )
                now = time.time()
                # Note: Music Now Playing is populated natively via WinRT SMTC inside gpu_shell.py
                snapshot = dict(
                    updated_at=now,
                    clock=date_labels(),
                    cpu=percent,
                    gpu=gpu,
                    ram=ram,
                    temperature=temperature,
                    network=network,
                    alerts=levels,
                    weather=weather if w_cfg.get("enabled", True) else None,
                )
                atomic_write(
                    cache / "state.json",
                    json.dumps(snapshot, ensure_ascii=False, allow_nan=False) + "\n",
                )
                if once:
                    break
                deadline = tick + 1.0
                while not stopped and time.monotonic() < deadline:
                    time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
        finally:
            temp.close()
            gpu_monitor.close()
            executor.shutdown(wait=False, cancel_futures=True)


def diagnose(root: Path, cache: Path, config_dir: Path | None = None) -> None:
    cfg_dir = resolve_config_dir(root, config_dir)
    s = load_settings(root, cfg_dir)
    print("LuminaDesk Windows Telemetry Diagnostics")
    print("Config:", cfg_dir)
    print("Cache:", cache)
    cpu = CPU()
    net = Network(s.get("network", {}).get("interface", "auto"))
    net.sample(time.monotonic())
    time.sleep(0.3)
    print("CPU:", cpu.sample())
    print("RAM:", json.dumps(sample_memory(), ensure_ascii=False))
    print("Network:", json.dumps(net.sample(time.monotonic()), ensure_ascii=False))
    print("CPU Temp:", json.dumps(CPUTemperature().sample(0.0), ensure_ascii=False))
    gpu = GPU()
    try:
        print("GPU:", json.dumps(gpu.sample(), ensure_ascii=False))
    finally:
        gpu.close()


def main() -> int:
    p = argparse.ArgumentParser(description="LuminaDesk Windows Telemetry Collector")
    p.add_argument("--root", type=Path, default=ROOT)
    p.add_argument("--config-dir", type=Path, default=None)
    p.add_argument("--cache", type=Path, default=None)
    group = p.add_mutually_exclusive_group()
    group.add_argument("--once", action="store_true")
    group.add_argument("--diagnose", action="store_true")
    args = p.parse_args()

    root_res = args.root.resolve()
    cache_res = resolve_cache_dir(root_res, args.cache)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        if args.diagnose:
            diagnose(root_res, cache_res, config_dir=args.config_dir)
        else:
            run(root_res, cache_res, once=args.once, config_dir=args.config_dir)
        return 0
    except Exception as err:
        LOG.error("%s", err)
        return 1


if __name__ == "__main__":
    sys.exit(main())
