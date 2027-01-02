#!/usr/bin/env python3
"""LuminaDesk — Multi-Monitor Windows 11 16-bit HDR & Apple Liquid Glass Engine.

Features:
- 100% Smart App Control / Device Guard compliant (official PSF-signed Python 3.12 +
  Microsoft-signed d3d11.dll / dxgi.dll / dcomp.dll / d3dcompiler_47.dll / user32.dll).
- Multi-monitor independent surfaces: each display can independently run
  'hud_and_gallery' (480x944 Liquid Glass HUD + collage), 'gallery_only' (full-bleed
  zero-whitespace collage), or 'off', with independent refresh pacing & cover auto-pause.
- Win11 26H2 safe Z-order: every monitor surface is a WS_CHILD of Progman with
  WS_EX_TRANSPARENT | WS_EX_NOREDIRECTIONBITMAP | WS_EX_NOACTIVATE placed strictly
  below SHELLDLL_DefView ([Z=0]) with DirectComposition topmost=False -> desktop icons
  and native desktop right-click menus work 100% on every monitor!
- Boot-time auto-start resilience: rotating file log (%LOCALAPPDATA%\\LuminaDesk\\cache\\luminadesk.log)
  and 30-second desktop readiness wait for Progman + SHELLDLL_DefView at Windows login.
- System Tray Settings UI (hot-reloads monitor modes, Liquid Glass style, taskbar style,
  and auto-start with zero restart).
"""
from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import json
import logging
from logging.handlers import RotatingFileHandler
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
import threading
import time
import webbrowser

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core"))

import collector_win as col  # noqa: E402
import grid_solver as gs  # noqa: E402
from hud_canvas import (  # noqa: E402
    DESIGN_H,
    DESIGN_W,
    FontBank,
    HUD_GLASS_CARDS,
    HudCanvasRenderer,
    _format_relative_age,
)
import photoframe_win as pf  # noqa: E402
from smtc_win import SmtcMonitor  # noqa: E402
from taskbar_style import apply_taskbar_style  # noqa: E402
from video_win import (  # noqa: E402
    AsyncVideoAudioPlayer,
    AsyncVideoPlayer,
    D3D11ZeroCopyVideoPlayer,
    compute_video_cover_uv_bounds,
)
import widget_renderer as wrend  # noqa: E402
import widget_runtime as wr  # noqa: E402
import widget_schema as wsch  # noqa: E402
import workspace_paths as wp  # noqa: E402

LOG = logging.getLogger("luminadesk.gpu")
SHADER_PATH = ROOT / "assets" / "shaders" / "luminadesk.hlsl"

# ---------------------------------------------------------------------------
# Verified Windows 11 SDK (10.0.26100.0) COM GUIDs, Structs & Vtable Helpers
# ---------------------------------------------------------------------------

class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_str(cls, s: str) -> "GUID":
        s = s.strip("{}").replace("-", "")
        d1 = int(s[0:8], 16)
        d2 = int(s[8:12], 16)
        d3 = int(s[12:16], 16)
        d4 = (ctypes.c_ubyte * 8)(*[int(s[16 + i * 2: 18 + i * 2], 16) for i in range(8)])
        return cls(d1, d2, d3, d4)


IID_IDXGIDevice = GUID.from_str("54ec77fa-1377-44e6-8c32-88fd5f44c84c")
IID_IDXGISwapChain3 = GUID.from_str("94d99bdb-f1f8-4ab0-b236-7da0170edab1")
IID_IDXGIOutput6 = GUID.from_str("068346e8-aaec-4b84-add7-137f513f77a1")
IID_IDXGIFactory6 = GUID.from_str("c1b6694f-ff09-44a9-b03c-77900a0a1d17")
IID_ID3D11Texture2D = GUID.from_str("6f15aaf2-d208-4e89-9ab4-489535d34f9c")
IID_ID3D10Multithread = GUID.from_str("9B7E4E00-342C-4106-A19F-4F2704F689F0")
IID_IDCompositionDevice = GUID.from_str("C37EA93A-E7AA-450D-B16F-9746CB0407F3")


def com_call(ptr: ctypes.c_void_p | int, slot: int, restype, argtypes: list, *args):
    addr = ptr.value if isinstance(ptr, ctypes.c_void_p) else int(ptr)
    if not addr:
        raise RuntimeError("Null COM interface pointer")
    vtbl = ctypes.cast(ctypes.cast(addr, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
    fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[slot])
    return fn(addr, *args)


def com_release(ptr: ctypes.c_void_p | None) -> None:
    if ptr and ptr.value:
        try:
            com_call(ptr, 2, ctypes.c_ulong, [])
        except Exception:
            pass
        ptr.value = None


def com_qi(ptr: ctypes.c_void_p, iid: GUID) -> ctypes.c_void_p | None:
    out = ctypes.c_void_p()
    hr = com_call(
        ptr, 0, ctypes.c_long,
        [ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)],
        ctypes.byref(iid), ctypes.byref(out),
    )
    return out if hr == 0 and out.value else None


def check_hr(hr: int, label: str) -> None:
    if hr < 0:
        raise RuntimeError(f"{label} failed with HRESULT 0x{hr & 0xFFFFFFFF:08X}")


# --- DXGI / D3D11 Constants & Structures ---

DXGI_FORMAT_R16G16B16A16_FLOAT = 10
DXGI_FORMAT_R8G8B8A8_UNORM = 28
DXGI_FORMAT_R8_UNORM = 61
DXGI_FORMAT_B8G8R8A8_UNORM = 87

DXGI_COLOR_SPACE_RGB_FULL_G22_NONE_P709 = 0
DXGI_COLOR_SPACE_RGB_FULL_G10_NONE_P709 = 1
DXGI_COLOR_SPACE_RGB_FULL_G2084_NONE_P2020 = 12

DXGI_USAGE_RENDER_TARGET_OUTPUT = 0x20
DXGI_SCALING_STRETCH = 0
DXGI_SWAP_EFFECT_FLIP_DISCARD = 4
DXGI_ALPHA_MODE_PREMULTIPLIED = 1

D3D_DRIVER_TYPE_HARDWARE = 1
D3D_FEATURE_LEVEL_11_0 = 0xB000
D3D_FEATURE_LEVEL_11_1 = 0xB100
D3D11_SDK_VERSION = 7
D3D11_CREATE_DEVICE_BGRA_SUPPORT = 0x20
D3D11_CREATE_DEVICE_VIDEO_SUPPORT = 0x800
D3D_PRIMITIVE_TOPOLOGY_TRIANGLESTRIP = 5

D3D11_USAGE_DEFAULT = 0
D3D11_USAGE_STAGING = 3
D3D11_BIND_CONSTANT_BUFFER = 0x4
D3D11_BIND_SHADER_RESOURCE = 0x8
D3D11_BIND_RENDER_TARGET = 0x20
D3D11_CPU_ACCESS_READ = 0x20000
D3D11_MAP_READ = 1

D3D11_FILTER_MIN_MAG_MIP_LINEAR = 0x15
D3D11_TEXTURE_ADDRESS_CLAMP = 3
D3D11_BLEND_ONE = 2
D3D11_BLEND_INV_SRC_ALPHA = 6
D3D11_BLEND_OP_ADD = 1
D3D11_COLOR_WRITE_ENABLE_ALL = 0xF


class DXGI_SAMPLE_DESC(ctypes.Structure):
    _fields_ = [("Count", ctypes.c_uint), ("Quality", ctypes.c_uint)]


class DXGI_SWAP_CHAIN_DESC1(ctypes.Structure):
    _fields_ = [
        ("Width", ctypes.c_uint),
        ("Height", ctypes.c_uint),
        ("Format", ctypes.c_uint),
        ("Stereo", wintypes.BOOL),
        ("SampleDesc", DXGI_SAMPLE_DESC),
        ("BufferUsage", ctypes.c_uint),
        ("BufferCount", ctypes.c_uint),
        ("Scaling", ctypes.c_uint),
        ("SwapEffect", ctypes.c_uint),
        ("AlphaMode", ctypes.c_uint),
        ("Flags", ctypes.c_uint),
    ]


class DXGI_OUTPUT_DESC1(ctypes.Structure):
    _fields_ = [
        ("DeviceName", wintypes.WCHAR * 32),
        ("DesktopCoordinates", wintypes.RECT),
        ("AttachedToDesktop", wintypes.BOOL),
        ("Rotation", ctypes.c_uint),
        ("Monitor", wintypes.HMONITOR),
        ("BitsPerColor", ctypes.c_uint),
        ("ColorSpace", ctypes.c_uint),
        ("RedPrimary", ctypes.c_float * 2),
        ("GreenPrimary", ctypes.c_float * 2),
        ("BluePrimary", ctypes.c_float * 2),
        ("WhitePoint", ctypes.c_float * 2),
        ("MinLuminance", ctypes.c_float),
        ("MaxLuminance", ctypes.c_float),
        ("MaxFullFrameLuminance", ctypes.c_float),
    ]


class D3D11_TEXTURE2D_DESC(ctypes.Structure):
    _fields_ = [
        ("Width", ctypes.c_uint),
        ("Height", ctypes.c_uint),
        ("MipLevels", ctypes.c_uint),
        ("ArraySize", ctypes.c_uint),
        ("Format", ctypes.c_uint),
        ("SampleDesc", DXGI_SAMPLE_DESC),
        ("Usage", ctypes.c_uint),
        ("BindFlags", ctypes.c_uint),
        ("CPUAccessFlags", ctypes.c_uint),
        ("MiscFlags", ctypes.c_uint),
    ]


class D3D11_SUBRESOURCE_DATA(ctypes.Structure):
    _fields_ = [
        ("pSysMem", ctypes.c_void_p),
        ("SysMemPitch", ctypes.c_uint),
        ("SysMemSlicePitch", ctypes.c_uint),
    ]


class D3D11_BUFFER_DESC(ctypes.Structure):
    _fields_ = [
        ("ByteWidth", ctypes.c_uint),
        ("Usage", ctypes.c_uint),
        ("BindFlags", ctypes.c_uint),
        ("CPUAccessFlags", ctypes.c_uint),
        ("MiscFlags", ctypes.c_uint),
        ("StructureByteStride", ctypes.c_uint),
    ]


class D3D11_SAMPLER_DESC(ctypes.Structure):
    _fields_ = [
        ("Filter", ctypes.c_uint),
        ("AddressU", ctypes.c_uint),
        ("AddressV", ctypes.c_uint),
        ("AddressW", ctypes.c_uint),
        ("MipLODBias", ctypes.c_float),
        ("MaxAnisotropy", ctypes.c_uint),
        ("ComparisonFunc", ctypes.c_uint),
        ("BorderColor", ctypes.c_float * 4),
        ("MinLOD", ctypes.c_float),
        ("MaxLOD", ctypes.c_float),
    ]


class D3D11_RENDER_TARGET_BLEND_DESC(ctypes.Structure):
    _fields_ = [
        ("BlendEnable", wintypes.BOOL),
        ("SrcBlend", ctypes.c_uint),
        ("DestBlend", ctypes.c_uint),
        ("BlendOp", ctypes.c_uint),
        ("SrcBlendAlpha", ctypes.c_uint),
        ("DestBlendAlpha", ctypes.c_uint),
        ("BlendOpAlpha", ctypes.c_uint),
        ("RenderTargetWriteMask", ctypes.c_uint8),
    ]


class D3D11_BLEND_DESC(ctypes.Structure):
    _fields_ = [
        ("AlphaToCoverageEnable", wintypes.BOOL),
        ("IndependentBlendEnable", wintypes.BOOL),
        ("RenderTarget", D3D11_RENDER_TARGET_BLEND_DESC * 8),
    ]


class D3D11_VIEWPORT(ctypes.Structure):
    _fields_ = [
        ("TopLeftX", ctypes.c_float),
        ("TopLeftY", ctypes.c_float),
        ("Width", ctypes.c_float),
        ("Height", ctypes.c_float),
        ("MinDepth", ctypes.c_float),
        ("MaxDepth", ctypes.c_float),
    ]


class D3D11_MAPPED_SUBRESOURCE(ctypes.Structure):
    _fields_ = [
        ("pData", ctypes.c_void_p),
        ("RowPitch", ctypes.c_uint),
        ("DepthPitch", ctypes.c_uint),
    ]


class LUID(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


class DISPLAYCONFIG_DEVICE_INFO_HEADER(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_uint),
        ("size", ctypes.c_uint),
        ("adapterId", LUID),
        ("id", ctypes.c_uint),
    ]


class DISPLAYCONFIG_SDR_WHITE_LEVEL(ctypes.Structure):
    _fields_ = [
        ("header", DISPLAYCONFIG_DEVICE_INFO_HEADER),
        ("SDRWhiteLevel", ctypes.c_uint),
    ]


class DISPLAYCONFIG_SOURCE_DEVICE_NAME(ctypes.Structure):
    _fields_ = [
        ("header", DISPLAYCONFIG_DEVICE_INFO_HEADER),
        ("viewGdiDeviceName", ctypes.c_wchar * 32),
    ]


def query_monitor_sdr_white_nits(connector: str = "") -> float:
    """Query the exact Windows HDR 'SDR content brightness' slider (nits) for a monitor."""
    target = connector.replace("\\\\.\\", "").upper()
    fallback = 200.0
    try:
        u32_local = ctypes.WinDLL("user32", use_last_error=True)
        qdc_active = 2
        n_paths = ctypes.c_uint(0)
        n_modes = ctypes.c_uint(0)
        if u32_local.GetDisplayConfigBufferSizes(qdc_active, ctypes.byref(n_paths), ctypes.byref(n_modes)) != 0:
            return fallback
        paths_buf = (ctypes.c_ubyte * (72 * n_paths.value))()
        modes_buf = (ctypes.c_ubyte * (64 * n_modes.value))()
        if u32_local.QueryDisplayConfig(
            qdc_active, ctypes.byref(n_paths), paths_buf, ctypes.byref(n_modes), modes_buf, None
        ) != 0:
            return fallback
        for i in range(n_paths.value):
            off = i * 72
            src_low, src_high, sid = struct.unpack_from("<IlI", paths_buf, off)
            tgt_low, tgt_high, tid = struct.unpack_from("<IlI", paths_buf, off + 20)
            sn = DISPLAYCONFIG_SOURCE_DEVICE_NAME()
            sn.header.type = 1  # DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME
            sn.header.size = ctypes.sizeof(DISPLAYCONFIG_SOURCE_DEVICE_NAME)
            sn.header.adapterId = LUID(src_low, src_high)
            sn.header.id = sid
            gdi_name = ""
            if u32_local.DisplayConfigGetDeviceInfo(ctypes.byref(sn)) == 0:
                gdi_name = sn.viewGdiDeviceName.replace("\\\\.\\", "").upper()

            req = DISPLAYCONFIG_SDR_WHITE_LEVEL()
            req.header.type = 11  # DISPLAYCONFIG_DEVICE_INFO_GET_SDR_WHITE_LEVEL
            req.header.size = ctypes.sizeof(DISPLAYCONFIG_SDR_WHITE_LEVEL)
            req.header.adapterId = LUID(tgt_low, tgt_high)
            req.header.id = tid
            if u32_local.DisplayConfigGetDeviceInfo(ctypes.byref(req)) == 0 and req.SDRWhiteLevel >= 1000:
                nits = (req.SDRWhiteLevel / 1000.0) * 80.0
                if 80.0 <= nits <= 600.0:
                    if not target or gdi_name == target:
                        return float(nits)
                    fallback = float(nits)
    except Exception:
        pass
    return fallback


def query_monitor_hdr_info(factory: ctypes.c_void_p, connector: str) -> dict:
    sdr_nits = query_monitor_sdr_white_nits(connector)
    info = dict(
        hdr_active=False,
        sdr_white_nits=sdr_nits,
        sdr_white_scale=1.0,
        max_luminance_nits=200.0,
        min_luminance_nits=0.0,
        headroom=1.0,
    )
    target = connector.replace("\\\\.\\", "").upper()
    a_idx = 0
    while True:
        adapter = ctypes.c_void_p()
        hr = com_call(factory, 12, ctypes.c_long, [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], a_idx, ctypes.byref(adapter))
        if hr != 0 or not adapter.value:
            break
        try:
            o_idx = 0
            while True:
                out = ctypes.c_void_p()
                ohr = com_call(adapter, 7, ctypes.c_long, [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], o_idx, ctypes.byref(out))
                if ohr != 0 or not out.value:
                    break
                try:
                    out6 = com_qi(out, IID_IDXGIOutput6)
                    if out6:
                        try:
                            desc = DXGI_OUTPUT_DESC1()
                            if com_call(out6, 27, ctypes.c_long, [ctypes.POINTER(DXGI_OUTPUT_DESC1)], ctypes.byref(desc)) == 0:
                                dev = desc.DeviceName.replace("\\\\.\\", "").upper()
                                if dev == target:
                                    info["hdr_active"] = (desc.ColorSpace == DXGI_COLOR_SPACE_RGB_FULL_G2084_NONE_P2020)
                                    if desc.MaxLuminance > 80.0:
                                        info["max_luminance_nits"] = float(desc.MaxLuminance)
                                    info["min_luminance_nits"] = float(desc.MinLuminance)
                                    if info["hdr_active"]:
                                        info["sdr_white_scale"] = max(1.0, info["sdr_white_nits"] / 80.0)
                                        ratio = (info["max_luminance_nits"] * 0.975) / max(80.0, info["sdr_white_nits"])
                                        info["headroom"] = max(1.25, min(2.55, ratio))
                                    return info
                        finally:
                            com_release(out6)
                finally:
                    com_release(out)
                o_idx += 1
        finally:
            com_release(adapter)
        a_idx += 1
    return info


# ---------------------------------------------------------------------------
# Apple Spring Physics & Smooth Easing
# ---------------------------------------------------------------------------

class Spring:
    def __init__(self, value: float = 0.0, stiffness: float = 280.0, damping: float = 26.0):
        self.value = float(value)
        self.target = float(value)
        self.vel = 0.0
        self.stiffness = float(stiffness)
        self.damping = float(damping)

    def set_target(self, target: float) -> None:
        self.target = float(target)

    def snap(self, value: float) -> None:
        self.value = float(value)
        self.target = float(value)
        self.vel = 0.0

    def is_active(self) -> bool:
        return abs(self.value - self.target) > 0.0015 or abs(self.vel) > 0.004

    def step(self, dt: float) -> float:
        if not self.is_active():
            self.value = self.target
            self.vel = 0.0
            return self.value
        rem = min(max(dt, 0.0), 0.05)
        while rem > 0.0:
            h = min(rem, 1.0 / 120.0)
            acc = -self.stiffness * (self.value - self.target) - self.damping * self.vel
            self.vel += acc * h
            self.value += self.vel * h
            rem -= h
        if not self.is_active():
            self.value = self.target
            self.vel = 0.0
        return self.value


def _ease_out_quint(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1.0 - ((1.0 - t) ** 5)


def _ease_in_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 4.0 * t * t * t if t < 0.5 else 1.0 - ((-2.0 * t + 2.0) ** 3) * 0.5


def _hex_rgb_f(hex_str: str) -> tuple[float, float, float]:
    s = str(hex_str or "FFFFFF").strip().lstrip("#")
    try:
        v = int(s, 16)
    except ValueError:
        v = 0xFFFFFF
    return (((v >> 16) & 0xFF) / 255.0, ((v >> 8) & 0xFF) / 255.0, (v & 0xFF) / 255.0)


def _glass_style_id(settings: dict) -> float:
    st = str((settings.get("glass") or {}).get("style") or "regular").strip().lower()
    if st == "clear":
        return 1.0
    if st == "frosted":
        return 2.0
    return 0.0


# ---------------------------------------------------------------------------
# Win32 Desktop Layer Host & Boot Readiness
# ---------------------------------------------------------------------------

u32 = ctypes.WinDLL("user32", use_last_error=True)
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
wtsapi = ctypes.WinDLL("wtsapi32", use_last_error=True)

WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

u32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
u32.DefWindowProcW.restype = ctypes.c_ssize_t
u32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p,
]
u32.CreateWindowExW.restype = wintypes.HWND
u32.SetParent.argtypes = [wintypes.HWND, wintypes.HWND]
u32.SetParent.restype = wintypes.HWND
u32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
u32.SetWindowPos.restype = wintypes.BOOL
u32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
u32.FindWindowW.restype = wintypes.HWND
u32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
u32.FindWindowExW.restype = wintypes.HWND
u32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
u32.GetWindow.restype = wintypes.HWND
u32.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM, wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
u32.SendMessageTimeoutW.restype = ctypes.c_ssize_t
u32.WindowFromPoint.argtypes = [wintypes.POINT]
u32.WindowFromPoint.restype = wintypes.HWND
u32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
u32.GetClassNameW.restype = ctypes.c_int
u32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
u32.GetCursorPos.restype = wintypes.BOOL
u32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
u32.ScreenToClient.restype = wintypes.BOOL
u32.GetAsyncKeyState.argtypes = [ctypes.c_int]
u32.GetAsyncKeyState.restype = ctypes.c_short
u32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT]
u32.PeekMessageW.restype = wintypes.BOOL
u32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
u32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
u32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
u32.RegisterWindowMessageW.restype = wintypes.UINT
u32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
u32.LoadIconW.restype = wintypes.HICON
u32.CreatePopupMenu.restype = wintypes.HMENU
u32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
u32.TrackPopupMenu.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, ctypes.c_void_p]
u32.DestroyMenu.argtypes = [wintypes.HMENU]
u32.SetForegroundWindow.argtypes = [wintypes.HWND]
u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
u32.PostMessageW.restype = wintypes.BOOL
k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
k32.GetModuleHandleW.restype = wintypes.HMODULE


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uTimeoutOrVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", wintypes.HICON),
    ]


WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_MOUSEACTIVATE = 0x0021
WM_DISPLAYCHANGE = 0x007E
WM_NCHITTEST = 0x0084
WM_COMMAND = 0x0111
WM_WTSSESSION_CHANGE = 0x02B1
WM_TRAY_ICON = 0x8001

CMD_SETTINGS = 1000
CMD_NEXT_ALL = 1001
CMD_TOGGLE_PAUSE = 1003
CMD_RELOAD_CONFIG = 1004
CMD_EXIT = 1005
CMD_NEXT_MON_BASE = 1100


def _class_name(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(128)
    n = u32.GetClassNameW(hwnd, buf, 128)
    return buf.value if n > 0 else ""


def _find_desktop_parent_and_defview() -> tuple[int, int]:
    progman = u32.FindWindowW("Progman", None)
    if progman:
        res = ctypes.c_size_t(0)
        u32.SendMessageTimeoutW(progman, 0x052C, 0x0D, 0x01, 0, 500, ctypes.byref(res))
        dv = u32.FindWindowExW(progman, 0, "SHELLDLL_DefView", None)
        if dv:
            return progman, dv

    found = [0, 0]
    ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd, _lp):
        dv = u32.FindWindowExW(hwnd, 0, "SHELLDLL_DefView", None)
        if dv:
            found[0] = hwnd
            found[1] = dv
            return False
        return True

    u32.EnumWindows(ENUMPROC(_cb), 0)
    return found[0] or progman, found[1]


def wait_for_desktop_ready(timeout: float = 30.0) -> tuple[int, int]:
    """At Windows boot, wait cleanly until Progman + SHELLDLL_DefView are initialized."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        parent, dv = _find_desktop_parent_and_defview()
        if parent and dv:
            return parent, dv
        time.sleep(0.5)
    return _find_desktop_parent_and_defview()


def position_surface_below_defview(hwnd: int, screen_x: int, screen_y: int, width: int, height: int) -> bool:
    parent, defview = _find_desktop_parent_and_defview()
    if not parent:
        return False
    origin = wintypes.POINT(screen_x, screen_y)
    u32.ScreenToClient(parent, ctypes.byref(origin))
    u32.SetParent(hwnd, parent)
    insert_after = defview if defview else 1
    ok = bool(u32.SetWindowPos(hwnd, insert_after, origin.x, origin.y, width, height, 0x0010 | 0x0040))
    LOG.info("Positioned 0x%X below DefView(0x%X) at client=(%d,%d) size=%dx%d ok=%s", hwnd, defview, origin.x, origin.y, width, height, ok)
    return ok


def ensure_surfaces_below_defview(hwnds: list[int]) -> None:
    if not hwnds:
        return
    parent, defview = _find_desktop_parent_and_defview()
    if not parent or not defview:
        return
    hwnd_set = set(hwnds)
    h = u32.GetWindow(parent, 5)
    while h:
        if h == defview:
            return
        if h in hwnd_set:
            u32.SetWindowPos(h, defview, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
        h = u32.GetWindow(h, 2)


def is_monitor_covered(ignore_hwnds: set[int], mx: int, my: int, mw: int, mh: int) -> bool:
    mon_area = mw * mh
    if mon_area <= 0:
        return False
    covered = [False]
    ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    DWMWA_EXTENDED_FRAME_BOUNDS = 9
    DWMWA_CLOAKED = 14
    ignore_cls = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Windows.UI.Core.CoreWindow", "LuminaDeskHost", "LuminaDeskController"}

    def _cb(hwnd, _lp):
        if hwnd in ignore_hwnds or not u32.IsWindowVisible(hwnd) or u32.IsIconic(hwnd):
            return True
        cloaked = ctypes.c_uint(0)
        dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), 4)
        if cloaked.value != 0:
            return True
        if _class_name(hwnd) in ignore_cls:
            return True
        r = wintypes.RECT()
        if dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(r), ctypes.sizeof(r)) != 0:
            if not u32.GetWindowRect(hwnd, ctypes.byref(r)):
                return True
        ix0, iy0 = max(mx, r.left), max(my, r.top)
        ix1, iy1 = min(mx + mw, r.right), min(my + mh, r.bottom)
        if ix1 > ix0 and iy1 > iy0:
            if (ix1 - ix0) * (iy1 - iy0) * 100 >= mon_area * 85:
                covered[0] = True
                return False
        return True

    u32.EnumWindows(ENUMPROC(_cb), 0)
    return covered[0]


# ---------------------------------------------------------------------------
# Off-Thread Asynchronous HUD Worker & Frame Preloader
# ---------------------------------------------------------------------------

class AsyncHudWorker:
    def __init__(self, fonts_dir: Path):
        self._renderer = HudCanvasRenderer(fonts_dir)
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._pending: dict | None = None
        self._ready: tuple[int, int, bytes] | None = None
        self._stop = False
        self._thread = threading.Thread(target=self._loop, daemon=True, name="luminadesk-hud-worker")
        self._thread.start()

    def request(self, width: int, height: int, **kwargs) -> None:
        with self._cond:
            self._pending = dict(width=width, height=height, kwargs=kwargs)
            self._cond.notify()

    def render_sync(self, width: int, height: int, **kwargs) -> bytes:
        return self._renderer.render_premultiplied_rgba(width, height, draw_card_backgrounds=False, **kwargs)

    def pop_ready(self) -> tuple[int, int, bytes] | None:
        with self._lock:
            res = self._ready
            self._ready = None
            return res

    def stop(self) -> None:
        with self._cond:
            self._stop = True
            self._cond.notify()

    def _loop(self) -> None:
        while True:
            with self._cond:
                while self._pending is None and not self._stop:
                    self._cond.wait(timeout=0.5)
                if self._stop:
                    return
                job = self._pending
                self._pending = None
            try:
                rgba = self._renderer.render_premultiplied_rgba(
                    job["width"], job["height"], draw_card_backgrounds=False, **job["kwargs"]
                )
                with self._lock:
                    self._ready = (job["width"], job["height"], rgba)
            except Exception as err:
                LOG.debug("Async HUD render error: %s", err)


class AsyncFrameLoader:
    def __init__(self, frame_path: Path):
        self._frame_path = frame_path
        self._lock = threading.Lock()
        self._last_mt = 0.0
        self._ready: dict | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True, name=f"luminadesk-loader-{frame_path.stem}")

    def start(self, initial_mt: float) -> None:
        self._last_mt = initial_mt
        self._thread.start()

    def pop_ready(self) -> dict | None:
        with self._lock:
            r = self._ready
            self._ready = None
            return r

    def stop(self) -> None:
        self._stop.set()

    @staticmethod
    def load_bundle_bytes(bundle: dict) -> dict:
        cards_data = []
        for it in bundle.get("items") or []:
            bw, bh = int(it.get("base_w") or 0), int(it.get("base_h") or 0)
            bpath = it.get("base_rgba_path") or ""
            if bw <= 0 or bh <= 0 or not bpath or not os.path.isfile(bpath):
                continue
            raw = Path(bpath).read_bytes()
            if len(raw) != bw * bh * 4:
                continue
            graw = None
            gpath = it.get("gainmap_path") or ""
            if gpath and os.path.isfile(gpath):
                gb = Path(gpath).read_bytes()
                if len(gb) == bw * bh:
                    graw = gb
            cards_data.append(dict(
                slot_phys=it["slot_phys"],
                base_w=bw, base_h=bh, base_bytes=raw,
                gain_bytes=graw,
                is_p3=(str(it.get("colorspace") or "").lower() == "display_p3"),
            ))
        return dict(bundle=bundle, cards_data=cards_data)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                if self._frame_path.is_file():
                    mt = self._frame_path.stat().st_mtime
                    if mt != self._last_mt:
                        b = col.read_json(self._frame_path)
                        if isinstance(b, dict):
                            loaded = self.load_bundle_bytes(b)
                            self._last_mt = mt
                            with self._lock:
                                self._ready = loaded
            except Exception as err:
                LOG.debug("Async frame load error (%s): %s", self._frame_path.name, err)
            self._stop.wait(0.06)


# ---------------------------------------------------------------------------
# D3D11 16-bit scRGB HDR + Dual-Kawase + Apple Liquid Glass GPU Renderer
# ---------------------------------------------------------------------------

class RenderTarget:
    def __init__(self, device: ctypes.c_void_p, w: int, h: int, fmt: int = DXGI_FORMAT_R16G16B16A16_FLOAT):
        self.w = w
        self.h = h
        desc = D3D11_TEXTURE2D_DESC(
            Width=w, Height=h, MipLevels=1, ArraySize=1, Format=fmt,
            SampleDesc=DXGI_SAMPLE_DESC(1, 0), Usage=D3D11_USAGE_DEFAULT,
            BindFlags=D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE,
        )
        self.tex = ctypes.c_void_p()
        self.rtv = ctypes.c_void_p()
        self.srv = ctypes.c_void_p()
        check_hr(com_call(device, 5, ctypes.c_long, [ctypes.POINTER(D3D11_TEXTURE2D_DESC), ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(desc), None, ctypes.byref(self.tex)), "RT.CreateTexture2D")
        check_hr(com_call(device, 9, ctypes.c_long, [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)], self.tex, None, ctypes.byref(self.rtv)), "RT.CreateRTV")
        check_hr(com_call(device, 7, ctypes.c_long, [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)], self.tex, None, ctypes.byref(self.srv)), "RT.CreateSRV")

    def release(self) -> None:
        com_release(self.srv)
        com_release(self.rtv)
        com_release(self.tex)


def is_reduced_motion_enabled() -> bool:
    """Query Windows SPI_GETCLIENTAREAANIMATION (0x1042); True when user prefers reduced motion."""
    try:
        anim_on = wintypes.BOOL(1)
        if u32.SystemParametersInfoW(0x1042, 0, ctypes.byref(anim_on), 0):
            return not bool(anim_on.value)
    except Exception:
        pass
    return False


def _is_v2_widget_interactive(card: dict) -> bool:
    """Honest Affordance Guard (DESIGN.md §2.4): only clickable cards lift on hover."""
    return bool(card.get("on_click") or card.get("action_rects"))


class D3D11LiquidRenderer:
    def __init__(
        self,
        hwnd: int,
        monitor: dict,
        layout_mode: str,
        settings: dict,
        fonts_dir: Path,
        override_size: tuple[int, int] | None = None,
    ):
        self.d3d11 = ctypes.WinDLL("d3d11.dll")
        self.dxgi = ctypes.WinDLL("dxgi.dll")
        self.dcomp = ctypes.WinDLL("dcomp.dll")
        self.d3dc = ctypes.WinDLL("d3dcompiler_47.dll")

        self.hwnd = hwnd
        self.monitor = monitor
        self.layout_mode = layout_mode
        self.v2_mode = (layout_mode == "v2_grid")
        self.has_hud = (layout_mode == "hud_and_gallery")
        self.multi_monitor = False
        self.width = max(64, override_size[0] if override_size else int(monitor["physical_w"]))
        self.height = max(64, override_size[1] if override_size else int(monitor["physical_h"]))
        self.scale = float(monitor["scale"])
        self.hud_worker = AsyncHudWorker(fonts_dir) if self.has_hud else None
        self.last_scrim_max_alpha: float = 0.0
        self.v2_widgets: dict[str, dict] = {}
        self.hovered_v2_widget_id: str | None = None
        self.hovered_v2_action_id: str | None = None
        self.pressed_v2_widget_id: str | None = None
        self.pressed_v2_action_id: str | None = None
        self._v2_layout_initialized: bool = False
        self.reduced_motion: bool = is_reduced_motion_enabled()

        # 1. DXGI Factory6 + Monitor HDR Calibration
        self.dxgi.CreateDXGIFactory2.argtypes = [ctypes.c_uint, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
        self.dxgi.CreateDXGIFactory2.restype = ctypes.c_long
        self.factory = ctypes.c_void_p()
        check_hr(self.dxgi.CreateDXGIFactory2(0, ctypes.byref(IID_IDXGIFactory6), ctypes.byref(self.factory)), "CreateDXGIFactory2")
        self.hdr_info = query_monitor_hdr_info(self.factory, monitor["connector"])
        use_hdr = bool(self.hdr_info["hdr_active"]) and str(settings.get("photo_frame", {}).get("hdr_output", "auto")).lower() != "off"
        self.hdr_active = use_hdr
        self.sdr_white_scale = float(self.hdr_info["sdr_white_scale"]) if use_hdr else 1.0

        # 2. D3D11 Hardware Device (enable VIDEO_SUPPORT + Multithread for Tier 1 Zero-Copy MF decode!)
        fls = (ctypes.c_uint * 2)(D3D_FEATURE_LEVEL_11_1, D3D_FEATURE_LEVEL_11_0)
        self.device = ctypes.c_void_p()
        self.ctx = ctypes.c_void_p()
        self.d3d11.D3D11CreateDevice.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint,
            ctypes.POINTER(ctypes.c_uint), ctypes.c_uint, ctypes.c_uint,
            ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
        ]
        self.d3d11.D3D11CreateDevice.restype = ctypes.c_long
        hr_dev = self.d3d11.D3D11CreateDevice(
            None, D3D_DRIVER_TYPE_HARDWARE, None,
            D3D11_CREATE_DEVICE_BGRA_SUPPORT | D3D11_CREATE_DEVICE_VIDEO_SUPPORT,
            fls, 2, D3D11_SDK_VERSION, ctypes.byref(self.device), None, ctypes.byref(self.ctx),
        )
        if hr_dev < 0:
            check_hr(
                self.d3d11.D3D11CreateDevice(
                    None, D3D_DRIVER_TYPE_HARDWARE, None, D3D11_CREATE_DEVICE_BGRA_SUPPORT,
                    fls, 2, D3D11_SDK_VERSION, ctypes.byref(self.device), None, ctypes.byref(self.ctx),
                ),
                "D3D11CreateDevice",
            )
        # Enable D3D11 multithread protection and bind IMFDXGIDeviceManager for zero-copy GPU video
        self.dxgi_mgr: ctypes.c_void_p | None = None
        mt_iface = com_qi(self.device, IID_ID3D10Multithread)
        if mt_iface:
            try:
                com_call(mt_iface, 5, wintypes.BOOL, [wintypes.BOOL], True)
            finally:
                com_release(mt_iface)
        try:
            mfplat = ctypes.WinDLL("mfplat")
            mfplat.MFCreateDXGIDeviceManager.argtypes = [ctypes.POINTER(wintypes.UINT), ctypes.POINTER(ctypes.c_void_p)]
            mfplat.MFCreateDXGIDeviceManager.restype = ctypes.c_long
            reset_tok = wintypes.UINT(0)
            mgr = ctypes.c_void_p()
            if mfplat.MFCreateDXGIDeviceManager(ctypes.byref(reset_tok), ctypes.byref(mgr)) == 0 and mgr.value:
                if com_call(mgr, 7, ctypes.c_long, [ctypes.c_void_p, wintypes.UINT], self.device, reset_tok) == 0:
                    self.dxgi_mgr = mgr
                else:
                    com_release(mgr)
        except Exception:
            self.dxgi_mgr = None
        self.dxgi_dev = com_qi(self.device, IID_IDXGIDevice)
        assert self.dxgi_dev is not None

        # 3. DXGI Composition SwapChain (BufferCount=3 Flip-Discard)
        self.sc_format = DXGI_FORMAT_R16G16B16A16_FLOAT if use_hdr else DXGI_FORMAT_B8G8R8A8_UNORM
        sc_desc = DXGI_SWAP_CHAIN_DESC1(
            Width=self.width,
            Height=self.height,
            Format=self.sc_format,
            Stereo=False,
            SampleDesc=DXGI_SAMPLE_DESC(1, 0),
            BufferUsage=DXGI_USAGE_RENDER_TARGET_OUTPUT,
            BufferCount=3,
            Scaling=DXGI_SCALING_STRETCH,
            SwapEffect=DXGI_SWAP_EFFECT_FLIP_DISCARD,
            AlphaMode=DXGI_ALPHA_MODE_PREMULTIPLIED,
            Flags=0,
        )
        sc1 = ctypes.c_void_p()
        check_hr(
            com_call(
                self.factory, 24, ctypes.c_long,
                [ctypes.c_void_p, ctypes.POINTER(DXGI_SWAP_CHAIN_DESC1), ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                self.device, ctypes.byref(sc_desc), None, ctypes.byref(sc1),
            ),
            "CreateSwapChainForComposition",
        )
        self.swapchain = com_qi(sc1, IID_IDXGISwapChain3)
        com_release(sc1)
        assert self.swapchain is not None

        cs = DXGI_COLOR_SPACE_RGB_FULL_G10_NONE_P709 if use_hdr else DXGI_COLOR_SPACE_RGB_FULL_G22_NONE_P709
        com_call(self.swapchain, 38, ctypes.c_long, [ctypes.c_uint], cs)

        # 4. DirectComposition (topmost=False keeps SHELLDLL_DefView icons ON TOP!)
        self.dcomp.DCompositionCreateDevice.argtypes = [ctypes.c_void_p, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
        self.dcomp.DCompositionCreateDevice.restype = ctypes.c_long
        self.dcomp_dev = ctypes.c_void_p()
        check_hr(self.dcomp.DCompositionCreateDevice(self.dxgi_dev, ctypes.byref(IID_IDCompositionDevice), ctypes.byref(self.dcomp_dev)), "DCompositionCreateDevice")
        self.dcomp_target = ctypes.c_void_p()
        check_hr(com_call(self.dcomp_dev, 6, ctypes.c_long, [wintypes.HWND, wintypes.BOOL, ctypes.POINTER(ctypes.c_void_p)], hwnd, False, ctypes.byref(self.dcomp_target)), "CreateTargetForHwnd")
        self.dcomp_visual = ctypes.c_void_p()
        check_hr(com_call(self.dcomp_dev, 7, ctypes.c_long, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(self.dcomp_visual)), "CreateVisual")
        check_hr(com_call(self.dcomp_visual, 15, ctypes.c_long, [ctypes.c_void_p], self.swapchain), "Visual.SetContent")
        check_hr(com_call(self.dcomp_target, 3, ctypes.c_long, [ctypes.c_void_p], self.dcomp_visual), "Target.SetRoot")
        check_hr(com_call(self.dcomp_dev, 3, ctypes.c_long, []), "DComp.Commit")

        self.rtv = self._create_backbuffer_rtv()

        # 5. Compile HLSL Shaders from assets/shaders/luminadesk.hlsl
        hlsl_bytes = SHADER_PATH.read_bytes()
        self.vs_full = self._compile_vs(hlsl_bytes, b"VSMain")
        self.ps_bake = self._compile_ps(hlsl_bytes, b"PSBakeGradient")
        self.ps_kdown = self._compile_ps(hlsl_bytes, b"PSKawaseDown")
        self.ps_kup = self._compile_ps(hlsl_bytes, b"PSKawaseUp")
        self.ps_bgcomp = self._compile_ps(hlsl_bytes, b"PSBackdropComposite")
        self.vs_card = self._compile_vs(hlsl_bytes, b"VSCard")
        self.ps_card = self._compile_ps(hlsl_bytes, b"PSCard")
        self.ps_vidcard = self._compile_ps(hlsl_bytes, b"PSVideoCard")
        self.vs_glass = self._compile_vs(hlsl_bytes, b"VSGlass")
        self.ps_glass = self._compile_ps(hlsl_bytes, b"PSGlass")
        self.vs_hud = self._compile_vs(hlsl_bytes, b"VSHud")
        self.ps_hud = self._compile_ps(hlsl_bytes, b"PSHud")

        self.cb_bake = self._create_cb(18 * 16)
        self.cb_blur = self._create_cb(16)
        self.cb_comp = self._create_cb(16)
        self.cb_card = self._create_cb(6 * 16)
        self.cb_vid = self._create_cb(3 * 16)
        self.cb_glass = self._create_cb(6 * 16)
        self.cb_hud = self._create_cb(2 * 16)

        sdesc = D3D11_SAMPLER_DESC(
            Filter=D3D11_FILTER_MIN_MAG_MIP_LINEAR,
            AddressU=D3D11_TEXTURE_ADDRESS_CLAMP,
            AddressV=D3D11_TEXTURE_ADDRESS_CLAMP,
            AddressW=D3D11_TEXTURE_ADDRESS_CLAMP,
            MaxLOD=3.402823466e38,
        )
        self.sampler = ctypes.c_void_p()
        check_hr(com_call(self.device, 23, ctypes.c_long, [ctypes.POINTER(D3D11_SAMPLER_DESC), ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(sdesc), ctypes.byref(self.sampler)), "CreateSamplerState")

        bdesc = D3D11_BLEND_DESC()
        bdesc.RenderTarget[0] = D3D11_RENDER_TARGET_BLEND_DESC(
            BlendEnable=True,
            SrcBlend=D3D11_BLEND_ONE,
            DestBlend=D3D11_BLEND_INV_SRC_ALPHA,
            BlendOp=D3D11_BLEND_OP_ADD,
            SrcBlendAlpha=D3D11_BLEND_ONE,
            DestBlendAlpha=D3D11_BLEND_INV_SRC_ALPHA,
            BlendOpAlpha=D3D11_BLEND_OP_ADD,
            RenderTargetWriteMask=D3D11_COLOR_WRITE_ENABLE_ALL,
        )
        self.blend_premul = ctypes.c_void_p()
        check_hr(com_call(self.device, 20, ctypes.c_long, [ctypes.POINTER(D3D11_BLEND_DESC), ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(bdesc), ctypes.byref(self.blend_premul)), "CreateBlendState")

        self.dummy_gain_tex, self.dummy_gain_srv = self._create_r8_tex(1, 1, b"\x00")

        # 6. Cached Offscreen RenderTargets
        bg_w, bg_h = max(320, self.width // 2), max(180, self.height // 2)
        self.rt_bg_cur = RenderTarget(self.device, bg_w, bg_h)
        self.rt_bg_prev = RenderTarget(self.device, bg_w, bg_h)
        self.rt_blur_half = RenderTarget(self.device, max(160, bg_w // 2), max(90, bg_h // 2))
        self.rt_blur_qtr = RenderTarget(self.device, max(80, bg_w // 4), max(45, bg_h // 4))
        self.rt_glass_cur = RenderTarget(self.device, max(160, bg_w // 2), max(90, bg_h // 2))
        self.rt_glass_prev = RenderTarget(self.device, max(160, bg_w // 2), max(90, bg_h // 2))
        self.has_prev_bg = False
        self._bake_gradient_and_blur(None)

        # HUD texture (only allocated in legacy v1 hud_and_gallery mode!)
        mon_dict = dict(physical_w=self.width, physical_h=self.height, scale=self.scale, taskbar_h=monitor.get("taskbar_h", 48))
        hud_r, _ = pf.compute_layout_geometry(mon_dict, settings, layout_mode="gallery_only" if not self.has_hud else layout_mode)
        self.hud_rect = hud_r if self.has_hud else (0, 0, 0, 0)
        self.hud_tex: ctypes.c_void_p | None = None
        self.hud_srv: ctypes.c_void_p | None = None
        if self.has_hud and hud_r[2] >= 64 and hud_r[3] >= 64:
            self._ensure_hud_tex(hud_r[2], hud_r[3])

        # Animation & Springs (supports 1-6 collage cards + visible-time transition accumulator)
        self.cur_frame: dict | None = None
        self.prev_frame: dict | None = None
        self.transition_active: bool = False
        self.transition_elapsed_ms: float = 0.0
        self.transition_ms: int = int(settings.get("photo_frame", {}).get("crossfade_ms", 1400))
        self.selected_idx: int = 0
        self.hud_has_audible_media: bool = False
        self.video_card_idx: int = -1
        self.video_loop_dim: float = 1.0
        self.video_gpu_binding: dict | None = None
        self.hovered_card_idx: int = -1
        self.hovered_glass_key: str | None = None

        self.card_select_springs = [Spring(1.0 if (i == 0 and self.has_hud) else 0.0, 290.0, 26.0) for i in range(6)]
        self.card_hover_springs = [Spring(0.0, 320.0, 28.0) for i in range(6)]
        self.glass_hover_springs = {k: Spring(0.0, 340.0, 28.0) for k in HUD_GLASS_CARDS}
        self.glass_press_springs = {k: Spring(0.0, 480.0, 30.0) for k in HUD_GLASS_CARDS}
        self.cursor_x = float(self.width * 0.5)
        self.cursor_y = float(self.height * 0.5)
        self.cursor_tx = self.cursor_x
        self.cursor_ty = self.cursor_y
        self._last_step_t = time.monotonic()

    def _create_backbuffer_rtv(self) -> ctypes.c_void_p:
        bb = ctypes.c_void_p()
        check_hr(com_call(self.swapchain, 9, ctypes.c_long, [ctypes.c_uint, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)], 0, ctypes.byref(IID_ID3D11Texture2D), ctypes.byref(bb)), "SwapChain.GetBuffer")
        rtv = ctypes.c_void_p()
        try:
            check_hr(com_call(self.device, 9, ctypes.c_long, [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)], bb, None, ctypes.byref(rtv)), "CreateRenderTargetView")
        finally:
            com_release(bb)
        return rtv

    def _compile_blob(self, src: bytes, entry: bytes, target: bytes) -> bytes:
        self.d3dc.D3DCompile.argtypes = [
            ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p,
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p,
            ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
        ]
        self.d3dc.D3DCompile.restype = ctypes.c_long
        blob = ctypes.c_void_p()
        err = ctypes.c_void_p()
        hr = self.d3dc.D3DCompile(src, len(src), b"luminadesk.hlsl", None, None, entry, target, 0, 0, ctypes.byref(blob), ctypes.byref(err))
        if hr != 0:
            msg = ""
            if err.value:
                ptr = com_call(err, 3, ctypes.c_void_p, [])
                sz = com_call(err, 4, ctypes.c_size_t, [])
                msg = ctypes.string_at(ptr, sz).decode(errors="replace")
                com_release(err)
            raise RuntimeError(f"HLSL compile failed ({entry.decode()}): {msg}")
        try:
            ptr = com_call(blob, 3, ctypes.c_void_p, [])
            sz = com_call(blob, 4, ctypes.c_size_t, [])
            return ctypes.string_at(ptr, sz)
        finally:
            com_release(blob)
            com_release(err)

    def _compile_vs(self, src: bytes, entry: bytes) -> ctypes.c_void_p:
        bc = self._compile_blob(src, entry, b"vs_5_0")
        vs = ctypes.c_void_p()
        check_hr(com_call(self.device, 12, ctypes.c_long, [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)], bc, len(bc), None, ctypes.byref(vs)), "CreateVertexShader")
        return vs

    def _compile_ps(self, src: bytes, entry: bytes) -> ctypes.c_void_p:
        bc = self._compile_blob(src, entry, b"ps_5_0")
        ps = ctypes.c_void_p()
        check_hr(com_call(self.device, 15, ctypes.c_long, [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)], bc, len(bc), None, ctypes.byref(ps)), "CreatePixelShader")
        return ps

    def _create_cb(self, size: int) -> ctypes.c_void_p:
        aligned = ((size + 15) // 16) * 16
        desc = D3D11_BUFFER_DESC(ByteWidth=aligned, Usage=D3D11_USAGE_DEFAULT, BindFlags=D3D11_BIND_CONSTANT_BUFFER)
        buf = ctypes.c_void_p()
        check_hr(com_call(self.device, 3, ctypes.c_long, [ctypes.POINTER(D3D11_BUFFER_DESC), ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(desc), None, ctypes.byref(buf)), "CreateBuffer")
        return buf

    def _create_tex_srv(self, w: int, h: int, fmt: int, bpp: int, data: bytes) -> tuple[ctypes.c_void_p, ctypes.c_void_p]:
        desc = D3D11_TEXTURE2D_DESC(
            Width=w, Height=h, MipLevels=1, ArraySize=1, Format=fmt,
            SampleDesc=DXGI_SAMPLE_DESC(1, 0), Usage=D3D11_USAGE_DEFAULT, BindFlags=D3D11_BIND_SHADER_RESOURCE,
        )
        tex = ctypes.c_void_p()
        buf = ctypes.create_string_buffer(data, len(data))
        sdata = D3D11_SUBRESOURCE_DATA(ctypes.cast(buf, ctypes.c_void_p), w * bpp, 0)
        check_hr(com_call(self.device, 5, ctypes.c_long, [ctypes.POINTER(D3D11_TEXTURE2D_DESC), ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(desc), ctypes.byref(sdata), ctypes.byref(tex)), "CreateTexture2D")
        srv = ctypes.c_void_p()
        check_hr(com_call(self.device, 7, ctypes.c_long, [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)], tex, None, ctypes.byref(srv)), "CreateShaderResourceView")
        return tex, srv

    def _create_rgba8_tex(self, w: int, h: int, data: bytes) -> tuple[ctypes.c_void_p, ctypes.c_void_p]:
        return self._create_tex_srv(w, h, DXGI_FORMAT_R8G8B8A8_UNORM, 4, data)

    def _create_r8_tex(self, w: int, h: int, data: bytes) -> tuple[ctypes.c_void_p, ctypes.c_void_p]:
        return self._create_tex_srv(w, h, DXGI_FORMAT_R8_UNORM, 1, data)

    def _ensure_hud_tex(self, w: int, h: int) -> None:
        w, h = max(64, int(w)), max(64, int(h))
        if self.hud_tex and getattr(self, "_hud_tex_sz", None) == (w, h):
            return
        com_release(self.hud_srv)
        com_release(self.hud_tex)
        self.hud_tex, self.hud_srv = self._create_rgba8_tex(w, h, bytes(w * h * 4))
        self._hud_tex_sz = (w, h)

    def _update_buf(self, buf: ctypes.c_void_p, data: bytes) -> None:
        raw = ctypes.create_string_buffer(data, len(data))
        com_call(self.ctx, 48, None, [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint], buf, 0, None, raw, 0, 0)

    def _clear_ps_srvs(self, count: int = 4) -> None:
        nulls = (ctypes.c_void_p * count)(*([None] * count))
        com_call(self.ctx, 8, None, [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], 0, count, nulls)

    def _bake_gradient_and_blur(self, grad: dict | None) -> None:
        pos = [0.0] * 32
        col_a = [0.0] * 32
        if grad:
            anchors = (grad.get("anchors") or [])[:8]
            for i, a in enumerate(anchors):
                pos[i * 4: i * 4 + 4] = [float(a["x"]), float(a["y"]), float(a["w"]), 0.0]
                col_a[i * 4: i * 4 + 4] = [float(a["r"]), float(a["g"]), float(a["b"]), 1.0]
            sig = float(grad.get("sigma") or 0.36)
            cnt = float(len(anchors))
            dark = 1.0 if grad.get("dark_mode", True) else 0.0
            hr_n = float(grad.get("hud_right_norm", 0.26 if self.has_hud else 0.0))
            fe_n = float(grad.get("fade_end_norm", 0.38 if self.has_hud else 0.0))
            sc_m = 0.0 if self.v2_mode else float(grad.get("scrim_max_alpha", 0.27 if self.has_hud else 0.0))
        else:
            sig, cnt, dark = 0.36, 0.0, 1.0
            hr_n, fe_n, sc_m = (0.26, 0.38, 0.27) if self.has_hud else (0.0, 0.0, 0.0)
        self.last_scrim_max_alpha = float(sc_m)

        aspect = float(self.width) / max(1.0, float(self.height))
        bake_floats = (
            pos + col_a
            + [aspect, cnt, dark, hr_n]
            + [fe_n, sc_m, 1.0 / (2.0 * sig * sig), 1.0 if self.hdr_active else 0.0]
        )
        self._update_buf(self.cb_bake, struct.pack(f"<{len(bake_floats)}f", *bake_floats))

        self._clear_ps_srvs(4)
        samp_arr = (ctypes.c_void_p * 1)(self.sampler.value)
        com_call(self.ctx, 24, None, [ctypes.c_uint], D3D_PRIMITIVE_TOPOLOGY_TRIANGLESTRIP)
        com_call(self.ctx, 35, None, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint], None, None, 0xFFFFFFFF)
        com_call(self.ctx, 10, None, [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], 0, 1, samp_arr)
        com_call(self.ctx, 11, None, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint], self.vs_full, None, 0)

        vp = D3D11_VIEWPORT(0.0, 0.0, float(self.rt_bg_cur.w), float(self.rt_bg_cur.h), 0.0, 1.0)
        rtv_arr = (ctypes.c_void_p * 1)(self.rt_bg_cur.rtv.value)
        com_call(self.ctx, 44, None, [ctypes.c_uint, ctypes.POINTER(D3D11_VIEWPORT)], 1, ctypes.byref(vp))
        com_call(self.ctx, 33, None, [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p], 1, rtv_arr, None)
        com_call(self.ctx, 9, None, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint], self.ps_bake, None, 0)
        cb_b = (ctypes.c_void_p * 1)(self.cb_bake.value)
        com_call(self.ctx, 16, None, [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], 0, 1, cb_b)
        com_call(self.ctx, 13, None, [ctypes.c_uint, ctypes.c_uint], 3, 0)

        if self.has_hud or self.v2_mode or bool(self.v2_widgets):
            cb_bl = (ctypes.c_void_p * 1)(self.cb_blur.value)
            com_call(self.ctx, 16, None, [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], 0, 1, cb_bl)
            for ps, src_rt, dst_rt, offset_s in (
                (self.ps_kdown, self.rt_bg_cur, self.rt_blur_half, 1.5),
                (self.ps_kdown, self.rt_blur_half, self.rt_blur_qtr, 2.2),
                (self.ps_kup, self.rt_blur_qtr, self.rt_glass_cur, 2.2),
            ):
                self._clear_ps_srvs(1)
                vp_b = D3D11_VIEWPORT(0.0, 0.0, float(dst_rt.w), float(dst_rt.h), 0.0, 1.0)
                rtv_d = (ctypes.c_void_p * 1)(dst_rt.rtv.value)
                com_call(self.ctx, 44, None, [ctypes.c_uint, ctypes.POINTER(D3D11_VIEWPORT)], 1, ctypes.byref(vp_b))
                com_call(self.ctx, 33, None, [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p], 1, rtv_d, None)
                self._update_buf(self.cb_blur, struct.pack("<4f", 1.0 / src_rt.w, 1.0 / src_rt.h, offset_s, 0.0))
                com_call(self.ctx, 9, None, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint], ps, None, 0)
                srv_s = (ctypes.c_void_p * 1)(src_rt.srv.value)
                com_call(self.ctx, 8, None, [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], 0, 1, srv_s)
                com_call(self.ctx, 13, None, [ctypes.c_uint, ctypes.c_uint], 3, 0)
            self._clear_ps_srvs(1)

    def _release_frame_gpu(self, f: dict | None) -> None:
        if not f:
            return
        for c in f.get("gpu_cards", []):
            com_release(c.get("base_srv"))
            com_release(c.get("base_tex"))
            com_release(c.get("gain_srv"))
            com_release(c.get("gain_tex"))

    def set_selected_idx(self, idx: int) -> None:
        self.selected_idx = idx
        for i, sp in enumerate(self.card_select_springs):
            sp.set_target(1.0 if i == idx else 0.0)

    def set_hovered(self, card_idx: int, glass_key: str | None) -> None:
        self.hovered_card_idx = card_idx
        self.hovered_glass_key = glass_key
        for i, sp in enumerate(self.card_hover_springs):
            sp.set_target(1.0 if i == card_idx else 0.0)
        for k, sp in self.glass_hover_springs.items():
            sp.set_target(1.0 if k == glass_key else 0.0)

    def trigger_press(self, glass_key: str) -> None:
        if glass_key in self.glass_press_springs:
            self.glass_press_springs[glass_key].snap(1.0)
            self.glass_press_springs[glass_key].set_target(0.0)

    def set_cursor_target(self, px: float, py: float) -> None:
        self.cursor_tx = px
        self.cursor_ty = py

    def reset_clock(self) -> None:
        """Reset frame delta clock on uncover so animations never jump after being occluded."""
        self._last_step_t = time.monotonic()

    def is_animating(self) -> bool:
        if self.transition_active:
            if self.transition_elapsed_ms < (self.transition_ms + 320.0):
                return True
        if any(sp.is_active() for sp in self.card_select_springs):
            return True
        if any(sp.is_active() for sp in self.card_hover_springs):
            return True
        if self.has_hud:
            if any(sp.is_active() for sp in self.glass_hover_springs.values()):
                return True
            if any(sp.is_active() for sp in self.glass_press_springs.values()):
                return True
        if self.v2_widgets:
            for w in self.v2_widgets.values():
                if (
                    w["hover_spring"].is_active()
                    or w["press_spring"].is_active()
                    or w["x_spring"].is_active()
                    or w["y_spring"].is_active()
                    or w["w_spring"].is_active()
                    or w["h_spring"].is_active()
                    or w["alpha_spring"].is_active()
                    or w["scale_spring"].is_active()
                ):
                    return True
        if abs(self.cursor_x - self.cursor_tx) > 0.6 or abs(self.cursor_y - self.cursor_ty) > 0.6:
            return True
        return False

    def step_springs(self) -> float:
        now = time.monotonic()
        dt = min(0.05, max(0.001, now - self._last_step_t))
        self._last_step_t = now
        if self.transition_active:
            self.transition_elapsed_ms += dt * 1000.0
        for sp in self.card_select_springs:
            sp.step(dt)
        for sp in self.card_hover_springs:
            sp.step(dt)
        if self.has_hud:
            for sp in self.glass_hover_springs.values():
                sp.step(dt)
            for sp in self.glass_press_springs.values():
                sp.step(dt)
        if self.v2_widgets:
            for w in self.v2_widgets.values():
                w["hover_spring"].step(dt)
                w["press_spring"].step(dt)
                w["x_spring"].step(dt)
                w["y_spring"].step(dt)
                w["w_spring"].step(dt)
                w["h_spring"].step(dt)
                w["alpha_spring"].step(dt)
                w["scale_spring"].step(dt)
        alpha = 1.0 - math.exp(-18.0 * dt)
        self.cursor_x += (self.cursor_tx - self.cursor_x) * alpha
        self.cursor_y += (self.cursor_ty - self.cursor_y) * alpha
        if abs(self.cursor_x - self.cursor_tx) <= 0.6:
            self.cursor_x = self.cursor_tx
        if abs(self.cursor_y - self.cursor_ty) <= 0.6:
            self.cursor_y = self.cursor_ty
        return dt

    def apply_preloaded_frame(self, preloaded: dict, animate: bool = True) -> None:
        bundle = preloaded["bundle"]
        if self.cur_frame and self.cur_frame["bundle"].get("bundle_id") == bundle.get("bundle_id"):
            if abs(float(self.cur_frame["bundle"].get("updated_at") or 0) - float(bundle.get("updated_at") or 0)) < 1e-3:
                self.cur_frame["bundle"] = bundle
                return

        gpu_cards = []
        for cd in preloaded["cards_data"]:
            btex, bsrv = self._create_rgba8_tex(cd["base_w"], cd["base_h"], cd["base_bytes"])
            gtex = gsrv = None
            if cd["gain_bytes"] is not None:
                gtex, gsrv = self._create_r8_tex(cd["base_w"], cd["base_h"], cd["gain_bytes"])
            gpu_cards.append(dict(
                slot_phys=cd["slot_phys"],
                base_tex=btex, base_srv=bsrv,
                gain_tex=gtex, gain_srv=gsrv,
                is_p3=cd["is_p3"],
            ))

        if self.has_hud:
            hrp = bundle.get("hud_rect_phys")
            if isinstance(hrp, dict) and hrp.get("w", 0) >= 64 and hrp.get("h", 0) >= 64:
                self.hud_rect = (int(hrp["x"]), int(hrp["y"]), int(hrp["w"]), int(hrp["h"]))
                self._ensure_hud_tex(self.hud_rect[2], self.hud_rect[3])
        elif self.v2_mode:
            v2g = bundle.get("v2_grid")
            if isinstance(v2g, dict):
                self.set_v2_widget_layout(
                    v2g.get("widgets") or [],
                    int(v2g.get("corner_radius_px") or round(22 * self.scale)),
                    animate=animate,
                )

        if self.cur_frame is not None and animate:
            self.rt_bg_prev, self.rt_bg_cur = self.rt_bg_cur, self.rt_bg_prev
            self.rt_glass_prev, self.rt_glass_cur = self.rt_glass_cur, self.rt_glass_prev
            self.has_prev_bg = True
        else:
            self.has_prev_bg = False
        self._bake_gradient_and_blur(bundle.get("gradient"))

        self._release_frame_gpu(self.prev_frame)
        self.prev_frame = self.cur_frame
        self.cur_frame = dict(bundle=bundle, gpu_cards=gpu_cards)
        self.transition_ms = max(300, min(4000, int(bundle.get("crossfade_ms") or 1400)))
        self.selected_idx = 0 if (self.has_hud or self.v2_mode) else -1
        for i, sp in enumerate(self.card_select_springs):
            sp.snap(1.0 if (i == 0 and (self.has_hud or self.v2_mode)) else 0.0)
        for sp in self.card_hover_springs:
            sp.snap(0.0)

        if animate and self.prev_frame is not None:
            self.transition_active = True
            self.transition_elapsed_ms = 0.0
            self._last_step_t = time.monotonic()
        else:
            self.transition_active = False
            self.transition_elapsed_ms = 0.0
            self._release_frame_gpu(self.prev_frame)
            self.prev_frame = None
            self.has_prev_bg = False

    def set_v2_widget_layout(self, widgets_cfg: list[dict], corner_radius_px: int, *, animate: bool = True) -> None:
        """Synchronize dynamic N-card v2 Liquid Glass geometry with critically damped spring reflow."""
        self.reduced_motion = is_reduced_motion_enabled()
        animate_changes = bool(animate) and self._v2_layout_initialized and (not self.reduced_motion)
        wanted: dict[str, dict] = {}
        rad = max(12, int(corner_radius_px))
        for item in widgets_cfg:
            if not isinstance(item, dict):
                continue
            iid = str(item.get("instance_id") or "").strip()
            rp = item.get("rect_phys")
            if not iid or not isinstance(rp, dict):
                continue
            rect = (int(rp["x"]), int(rp["y"]), max(48, int(rp["w"])), max(48, int(rp["h"])))
            rx, ry, rw, rh = rect
            prev = self.v2_widgets.get(iid)
            if prev is not None:
                prev["widget_id"] = str(item.get("widget_id") or prev["widget_id"])
                prev["corner_radius_px"] = rad
                prev["size"] = str(item.get("size") or prev.get("size", "medium"))
                if prev["rect_phys"] != rect:
                    prev["rect_phys"] = rect
                    # Keep existing texture visible during glide (zero flicker) until newly sized RGBA uploads
                    if animate_changes:
                        prev["x_spring"].set_target(float(rx))
                        prev["y_spring"].set_target(float(ry))
                        prev["w_spring"].set_target(float(rw))
                        prev["h_spring"].set_target(float(rh))
                    else:
                        prev["x_spring"].snap(float(rx))
                        prev["y_spring"].snap(float(ry))
                        prev["w_spring"].snap(float(rw))
                        prev["h_spring"].snap(float(rh))
                wanted[iid] = prev
            else:
                # Apple critically damped default (damping_ratio = 1.0, response ≈ 0.38s -> k=260, c=32.2)
                init_alpha = 0.0 if animate_changes else 1.0
                init_scale = 0.96 if animate_changes else 1.0
                a_sp = Spring(init_alpha, 220.0, 29.6)
                a_sp.set_target(1.0)
                s_sp = Spring(init_scale, 260.0, 32.2)
                s_sp.set_target(1.0)
                wanted[iid] = {
                    "instance_id": iid,
                    "widget_id": str(item.get("widget_id") or ""),
                    "size": str(item.get("size") or "medium"),
                    "rect_phys": rect,
                    "corner_radius_px": rad,
                    "tex": None,
                    "srv": None,
                    "tex_size": (0, 0),
                    "action_rects": [],
                    "on_click": None,
                    "tone": "normal",
                    "hover_spring": Spring(0.0, 340.0, 36.8),
                    "press_spring": Spring(0.0, 460.0, 42.8),
                    "x_spring": Spring(float(rx), 260.0, 32.2),
                    "y_spring": Spring(float(ry), 260.0, 32.2),
                    "w_spring": Spring(float(rw), 260.0, 32.2),
                    "h_spring": Spring(float(rh), 260.0, 32.2),
                    "alpha_spring": a_sp,
                    "scale_spring": s_sp,
                    "sig": "",
                }
        for old_id, old_w in list(self.v2_widgets.items()):
            if old_id not in wanted:
                com_release(old_w.get("srv"))
                com_release(old_w.get("tex"))
        self.v2_widgets = wanted
        if wanted:
            self._v2_layout_initialized = True

    def upload_v2_widget_rgba(
        self,
        instance_id: str,
        w: int,
        h: int,
        rgba: bytes,
        action_rects: list[dict],
        tone: str = "normal",
        on_click: dict | None = None,
        sig: str = "",
    ) -> bool:
        card = self.v2_widgets.get(instance_id)
        if card is None:
            return False
        w, h = max(48, int(w)), max(48, int(h))
        if len(rgba) != w * h * 4:
            return False
        if card["tex"] is None or card["tex_size"] != (w, h):
            com_release(card.get("srv"))
            com_release(card.get("tex"))
            tex, srv = self._create_rgba8_tex(w, h, rgba)
            card["tex"] = tex
            card["srv"] = srv
            card["tex_size"] = (w, h)
        else:
            raw = ctypes.create_string_buffer(rgba, len(rgba))
            com_call(
                self.ctx, 48, None,
                [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint],
                card["tex"], 0, None, raw, w * 4, 0,
            )
        card["action_rects"] = list(action_rects)
        card["tone"] = str(tone or "normal")
        card["on_click"] = on_click
        card["sig"] = sig
        return True

    def set_v2_hovered(self, widget_id: str | None, action_id: str | None = None) -> None:
        self.hovered_v2_widget_id = widget_id
        self.hovered_v2_action_id = action_id
        for iid, w in self.v2_widgets.items():
            # Honest Affordance Guard: only genuinely interactive cards respond to hover
            allow_lift = (iid == widget_id) and _is_v2_widget_interactive(w) and (not self.reduced_motion)
            w["hover_spring"].set_target(1.0 if allow_lift else 0.0)

    def set_v2_pressed(self, widget_id: str | None, action_id: str | None = None) -> None:
        self.pressed_v2_widget_id = widget_id
        self.pressed_v2_action_id = action_id

    def trigger_v2_press(self, widget_id: str) -> None:
        w = self.v2_widgets.get(widget_id)
        if w is not None and _is_v2_widget_interactive(w) and not self.reduced_motion:
            w["press_spring"].snap(1.0)
            w["press_spring"].set_target(0.0)

    def hit_test_v2_widget(self, px: float, py: float) -> tuple[str | None, str | None, dict | None]:
        """Hit-test monitor-local physical (px, py) against all dynamic v2 widgets and action buttons."""
        for iid, w in self.v2_widgets.items():
            wx, wy, ww, wh = w["rect_phys"]
            if wx <= px <= wx + ww and wy <= py <= wy + wh:
                lx = px - wx
                ly = py - wy
                for ar in w.get("action_rects") or []:
                    ax, ay, aw, ah = ar["rect"]
                    if ax <= lx <= ax + aw and ay <= ly <= ay + ah:
                        return iid, str(ar["id"]), ar.get("action")
                return iid, None, w.get("on_click")
        return None, None, None

    def _draw_v2_widgets(self, blend: float, settings: dict) -> None:
        if not self.v2_widgets:
            return
        b = self.cur_frame["bundle"] if self.cur_frame else None
        theme = {**(settings.get("theme") or {}), **((b.get("theme") if b else None) or {})}
        dark_mode = str(theme.get("mode", "dark")).lower() != "light"
        g_style = _glass_style_id(settings)
        accent_hex = theme.get("accent", "FF83AB")
        warn_hex = theme.get("warning", "FFCF70")
        crit_hex = theme.get("critical", "FF667D")
        text_hex = theme.get("text", "FFFFFF")

        # PASS 3: Dynamic Apple Liquid Glass Panels (N cards anywhere on Desktop Grid)
        com_call(self.ctx, 11, None, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint], self.vs_glass, None, 0)
        com_call(self.ctx, 9, None, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint], self.ps_glass, None, 0)
        cb_g = (ctypes.c_void_p * 1)(self.cb_glass.value)
        com_call(self.ctx, 7, None, [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], 0, 1, cb_g)
        com_call(self.ctx, 16, None, [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], 0, 1, cb_g)
        glass_srvs = (ctypes.c_void_p * 4)(
            self.rt_glass_cur.srv.value,
            self.rt_glass_prev.srv.value,
            self.rt_bg_cur.srv.value,
            self.rt_bg_prev.srv.value,
        )
        com_call(self.ctx, 8, None, [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], 0, 4, glass_srvs)

        scaled_rects: list[tuple[dict, float, float, float, float, float]] = []
        for w in self.v2_widgets.values():
            tone = w.get("tone", "normal")
            if tone == "critical":
                tint_hex, tint_s = crit_hex, 0.34
            elif tone == "warning":
                tint_hex, tint_s = warn_hex, 0.24
            elif tone == "accent":
                tint_hex, tint_s = accent_hex, 0.12
            else:
                tint_hex, tint_s = text_hex, 0.05
            tr, tg, tb = _hex_rgb_f(tint_hex)
            interactive = _is_v2_widget_interactive(w)
            hov_t = w["hover_spring"].value if interactive else 0.0
            prs_t = w["press_spring"].value if interactive else 0.0
            ent_sc = max(0.90, min(1.02, w["scale_spring"].value))
            opac = max(0.0, min(1.0, w["alpha_spring"].value))
            sc = ent_sc * (1.0 + 0.005 * hov_t - 0.014 * prs_t)
            rx = w["x_spring"].value
            ry = w["y_spring"].value
            rw = max(48.0, w["w_spring"].value)
            rh = max(48.0, w["h_spring"].value)
            cx, cy = rx + rw * 0.5, ry + rh * 0.5
            pw, ph = rw * sc, rh * sc
            px, py = cx - pw * 0.5, cy - ph * 0.5
            scaled_rects.append((w, px, py, pw, ph, opac))

            cb_bytes = struct.pack(
                "<24f",
                float(self.width), float(self.height), float(blend), self.sdr_white_scale if self.hdr_active else 0.0,
                float(px), float(py), float(pw), float(ph),
                float(w["corner_radius_px"]) * sc, self.scale, 1.0 if dark_mode else 0.0, 1.0 if self.has_prev_bg else 0.0,
                tr, tg, tb, float(tint_s),
                float(self.cursor_x), float(self.cursor_y), float(hov_t), float(prs_t),
                float(opac), 13.0, 11.0, float(g_style),
            )
            self._update_buf(self.cb_glass, cb_bytes)
            com_call(self.ctx, 13, None, [ctypes.c_uint, ctypes.c_uint], 4, 0)

        # PASS 4: Per-Card Crisp Foreground Textures (Track A Declarative / Track B custom_image)
        com_call(self.ctx, 11, None, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint], self.vs_hud, None, 0)
        com_call(self.ctx, 9, None, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint], self.ps_hud, None, 0)
        cb_h = (ctypes.c_void_p * 1)(self.cb_hud.value)
        com_call(self.ctx, 7, None, [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], 0, 1, cb_h)
        com_call(self.ctx, 16, None, [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], 0, 1, cb_h)
        for w, px, py, pw, ph, opac in scaled_rects:
            if w.get("srv") is None:
                continue
            hud_data = struct.pack(
                "<8f",
                float(px), float(py), float(pw), float(ph),
                float(self.width), float(self.height), self.sdr_white_scale if self.hdr_active else 0.0, float(opac),
            )
            self._update_buf(self.cb_hud, hud_data)
            srv_h = (ctypes.c_void_p * 1)(w["srv"].value)
            com_call(self.ctx, 8, None, [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], 0, 1, srv_h)
            com_call(self.ctx, 13, None, [ctypes.c_uint, ctypes.c_uint], 4, 0)

    def upload_hud_bytes(self, w: int, h: int, rgba: bytes) -> None:
        if not self.has_hud:
            return
        self._ensure_hud_tex(w, h)
        raw = ctypes.create_string_buffer(rgba, len(rgba))
        com_call(
            self.ctx, 48, None,
            [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint],
            self.hud_tex, 0, None, raw, w * 4, 0,
        )

    def update_video_card_rgba(self, rgba: bytes, card_idx: int = 0) -> bool:
        """Upload a live video frame straight into any collage card's D3D11 texture (zero GPU realloc)."""
        if not self.cur_frame:
            return False
        cards = self.cur_frame.get("gpu_cards") or []
        if card_idx < 0 or card_idx >= len(cards):
            return False
        card = cards[card_idx]
        sl = card["slot_phys"]
        w, h = int(sl["w"]), int(sl["h"])
        if len(rgba) != w * h * 4 or not card.get("base_tex"):
            return False
        raw = ctypes.create_string_buffer(rgba, len(rgba))
        com_call(
            self.ctx, 48, None,
            [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint],
            card["base_tex"], 0, None, raw, w * 4, 0,
        )
        return True

    def draw_frame(
        self,
        settings: dict,
        state: dict | None,
        video_muted: bool = True,
        capture_path: Path | None = None,
    ) -> bool:
        self.step_springs()

        if self.transition_active:
            elapsed_ms = self.transition_elapsed_ms
            total_ms = self.transition_ms + 320.0
            if elapsed_ms >= total_ms:
                self.transition_active = False
                self.transition_elapsed_ms = 0.0
                self._release_frame_gpu(self.prev_frame)
                self.prev_frame = None
                self.has_prev_bg = False
                bg_blend = 1.0
                elapsed_ms = total_ms
            else:
                bg_blend = _ease_in_out_cubic(elapsed_ms / max(1.0, float(self.transition_ms)))
        else:
            bg_blend = 1.0
            elapsed_ms = float(self.transition_ms + 500)

        vp = D3D11_VIEWPORT(0.0, 0.0, float(self.width), float(self.height), 0.0, 1.0)
        rtv_arr = (ctypes.c_void_p * 1)(self.rtv.value)
        samp_arr = (ctypes.c_void_p * 1)(self.sampler.value)
        com_call(self.ctx, 44, None, [ctypes.c_uint, ctypes.POINTER(D3D11_VIEWPORT)], 1, ctypes.byref(vp))
        com_call(self.ctx, 33, None, [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p], 1, rtv_arr, None)
        com_call(self.ctx, 24, None, [ctypes.c_uint], D3D_PRIMITIVE_TOPOLOGY_TRIANGLESTRIP)
        com_call(self.ctx, 10, None, [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], 0, 1, samp_arr)

        # PASS 1: Fast Cached Backdrop Composite + Triangular-PDF Dither
        self._update_buf(
            self.cb_comp,
            struct.pack("<4f", bg_blend, 1.0 if self.hdr_active else 0.0, 1.0 if self.has_prev_bg else 0.0, self.sdr_white_scale),
        )
        com_call(self.ctx, 35, None, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint], None, None, 0xFFFFFFFF)
        com_call(self.ctx, 11, None, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint], self.vs_full, None, 0)
        com_call(self.ctx, 9, None, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint], self.ps_bgcomp, None, 0)
        cb_c0 = (ctypes.c_void_p * 1)(self.cb_comp.value)
        com_call(self.ctx, 16, None, [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], 0, 1, cb_c0)
        bg_srvs = (ctypes.c_void_p * 2)(self.rt_bg_cur.srv.value, self.rt_bg_prev.srv.value)
        com_call(self.ctx, 8, None, [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], 0, 2, bg_srvs)
        com_call(self.ctx, 13, None, [ctypes.c_uint, ctypes.c_uint], 3, 0)

        # PASS 2: Apple-Style Photo Cards
        com_call(self.ctx, 35, None, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint], self.blend_premul, None, 0xFFFFFFFF)
        com_call(self.ctx, 11, None, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint], self.vs_card, None, 0)
        com_call(self.ctx, 9, None, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint], self.ps_card, None, 0)
        cb_cd = (ctypes.c_void_p * 1)(self.cb_card.value)
        com_call(self.ctx, 7, None, [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], 0, 1, cb_cd)
        com_call(self.ctx, 16, None, [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], 0, 1, cb_cd)

        if self.prev_frame and bg_blend < 0.999:
            self._draw_cards(self.prev_frame, elapsed_ms, settings, is_current=False)
        if self.cur_frame:
            self._draw_cards(self.cur_frame, elapsed_ms, settings, is_current=True)

        # PASS 3 & 4: Liquid Glass Cards + Foreground Typography
        if self.v2_widgets:
            self._draw_v2_widgets(bg_blend, settings)
        elif self.has_hud and self.hud_srv is not None:
            self._draw_liquid_glass_panels(bg_blend, settings, state, video_muted)
            hx, hy, hw, hh = self.hud_rect
            hud_data = struct.pack(
                "<8f",
                float(hx), float(hy), float(hw), float(hh),
                float(self.width), float(self.height), self.sdr_white_scale if self.hdr_active else 0.0, 1.0,
            )
            self._update_buf(self.cb_hud, hud_data)
            com_call(self.ctx, 11, None, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint], self.vs_hud, None, 0)
            com_call(self.ctx, 9, None, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint], self.ps_hud, None, 0)
            cb_h = (ctypes.c_void_p * 1)(self.cb_hud.value)
            com_call(self.ctx, 7, None, [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], 0, 1, cb_h)
            com_call(self.ctx, 16, None, [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], 0, 1, cb_h)
            srv_h = (ctypes.c_void_p * 1)(self.hud_srv.value)
            com_call(self.ctx, 8, None, [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], 0, 1, srv_h)
            com_call(self.ctx, 13, None, [ctypes.c_uint, ctypes.c_uint], 4, 0)

        self._clear_ps_srvs(4)
        cap_ok = True
        if capture_path is not None:
            cap_ok = self.capture_backbuffer_png(capture_path)
        com_call(self.swapchain, 8, ctypes.c_long, [ctypes.c_uint, ctypes.c_uint], 1, 0)
        return cap_ok

    def _draw_cards(self, frame: dict, elapsed_ms: float, settings: dict, is_current: bool) -> None:
        b = frame["bundle"]
        accent_hex = (b.get("theme") or {}).get("accent") or (settings.get("theme") or {}).get("accent") or "FF83AB"
        ar, ag, ab = _hex_rgb_f(accent_hex)
        radius = float(max(16, int(b.get("radius_phys") or 24)))
        mscale = float(b.get("scale") or self.scale)
        shadow_pad = max(36.0, 56.0 * mscale)
        shadow_off_y = max(8.0, 13.0 * mscale)
        cards = frame["gpu_cards"]
        multi = len(cards) > 1
        show_focus = multi or self.multi_monitor
        dur = max(300.0, float(self.transition_ms))
        has_selection = (self.selected_idx >= 0 and self.selected_idx < len(cards))

        order = list(range(len(cards)))
        if is_current and multi and has_selection:
            order.remove(self.selected_idx)
            order.append(self.selected_idx)

        for idx in order:
            c = cards[idx]
            sl = c["slot_phys"]
            if self.transition_active:
                if is_current:
                    stagger = idx * 55.0
                    local_t = max(0.0, min(1.0, (elapsed_ms - stagger) / dur))
                    e = _ease_out_quint(local_t)
                    alpha = e
                    trans_scale = 0.965 + 0.035 * e
                    trans_dy = (1.0 - e) * 18.0 * mscale
                else:
                    local_t = max(0.0, min(1.0, elapsed_ms / (dur * 0.72)))
                    e = _ease_in_out_cubic(local_t)
                    alpha = 1.0 - e
                    trans_scale = 1.0 - 0.035 * e
                    trans_dy = -e * 8.0 * mscale
            else:
                alpha = 1.0
                trans_scale = 1.0
                trans_dy = 0.0

            if alpha <= 0.002:
                continue

            max_sp = len(self.card_select_springs)
            sel_t = (self.card_select_springs[idx].value if (is_current and show_focus and has_selection and idx < max_sp) else 0.0)
            hov_t = (self.card_hover_springs[idx].value if (is_current and idx < max_sp) else 0.0)
            spring_scale = 1.0 + 0.020 * sel_t + 0.011 * hov_t * (1.0 - 0.4 * sel_t)
            total_scale = trans_scale * spring_scale
            cx = float(sl["x"]) + float(sl["w"]) * 0.5
            cy = float(sl["y"]) + float(sl["h"]) * 0.5 + trans_dy - (3.5 * sel_t + 1.5 * hov_t) * mscale
            sw = float(sl["w"]) * total_scale
            sh = float(sl["h"]) * total_scale
            sx = cx - sw * 0.5
            sy = cy - sh * 0.5

            # Only dim unselected siblings when an item is actively selected (e.g. HUD mode)
            dim_factor = (0.91 + 0.09 * max(sel_t, hov_t)) if (is_current and multi and has_selection) else 1.0
            if is_current and idx == self.video_card_idx and self.video_loop_dim < 0.999:
                dim_factor *= max(0.15, min(1.0, self.video_loop_dim))

            cb_bytes = struct.pack(
                "<24f",
                float(self.width), float(self.height), shadow_pad, shadow_off_y,
                sx, sy, sw, sh,
                radius * total_scale, float(alpha), float(self.hdr_info["headroom"]), mscale,
                1.0 if c["is_p3"] else 0.0,
                1.0 if c["gain_srv"] else 0.0,
                1.0 if self.hdr_active else 0.0,
                float(sel_t),
                ar, ag, ab, float(hov_t),
                float(self.cursor_x), float(self.cursor_y), float(dim_factor), self.sdr_white_scale,
            )
            self._update_buf(self.cb_card, cb_bytes)
            vb = self.video_gpu_binding if (is_current and idx == self.video_card_idx) else None
            if vb is not None and vb.get("y_srv") and vb.get("uv_srv") and vb["y_srv"].value and vb["uv_srv"].value:
                u0, v0, u1, v1 = compute_video_cover_uv_bounds(
                    vb["active_w"], vb["active_h"], vb["rotation"], int(sl["w"]), int(sl["h"])
                )
                vid_bytes = struct.pack(
                    "<12f",
                    float(u0), float(v0), float(u1), float(v1),
                    float((int(vb["rotation"]) // 90) % 4),
                    float(vb["transfer_mode"]),
                    1.0 if vb["is_full_range"] else 0.0,
                    1.0 if vb["is_p010"] else 0.0,
                    float(vb["tex_w"]), float(vb["tex_h"]),
                    float(vb["active_w"]), float(vb["active_h"]),
                )
                self._update_buf(self.cb_vid, vid_bytes)
                com_call(self.ctx, 9, None, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint], self.ps_vidcard, None, 0)
                cb_v = (ctypes.c_void_p * 1)(self.cb_vid.value)
                com_call(self.ctx, 16, None, [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], 1, 1, cb_v)
                srvs = (ctypes.c_void_p * 2)(vb["y_srv"].value, vb["uv_srv"].value)
                com_call(self.ctx, 8, None, [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], 0, 2, srvs)
                com_call(self.ctx, 13, None, [ctypes.c_uint, ctypes.c_uint], 4, 0)
                # Restore PSCard for remaining photo cards
                com_call(self.ctx, 9, None, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint], self.ps_card, None, 0)
            else:
                gm_ptr = c["gain_srv"].value if c["gain_srv"] else self.dummy_gain_srv.value
                srvs = (ctypes.c_void_p * 2)(c["base_srv"].value, gm_ptr)
                com_call(self.ctx, 8, None, [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], 0, 2, srvs)
                com_call(self.ctx, 13, None, [ctypes.c_uint, ctypes.c_uint], 4, 0)

    def _draw_liquid_glass_panels(self, blend: float, settings: dict, state: dict | None, video_muted: bool) -> None:
        hx, hy, hw, hh = self.hud_rect
        hscale = min(hw / DESIGN_W, hh / DESIGN_H)
        b = self.cur_frame["bundle"] if self.cur_frame else None
        theme = {**(settings.get("theme") or {}), **((b.get("theme") if b else None) or {})}
        dark_mode = str(theme.get("mode", "dark")).lower() != "light"
        alerts = (state or {}).get("alerts") or {}
        has_audio = bool(self.hud_has_audible_media)
        g_style = _glass_style_id(settings)

        accent_hex = theme.get("accent", "FF83AB")
        warn_hex = theme.get("warning", "FFCF70")
        crit_hex = theme.get("critical", "FF667D")
        text_hex = theme.get("text", "FFFFFF")

        def alert_tint(level: str, default_hex: str, default_str: float) -> tuple[str, float]:
            if level == "critical":
                return crit_hex, 0.36
            if level == "warning":
                return warn_hex, 0.28
            return default_hex, default_str

        cpu_lvl = alerts.get("cpu", "normal")
        tmp_lvl = alerts.get("temperature", "normal")
        cpu_card_lvl = "critical" if "critical" in (cpu_lvl, tmp_lvl) else ("warning" if "warning" in (cpu_lvl, tmp_lvl) else "normal")
        ram_lvl = alerts.get("ram", "normal")

        panel_styles = {
            "cpu": (*alert_tint(cpu_card_lvl, accent_hex, 0.14), 1.0),
            "ram": (*alert_tint(ram_lvl, text_hex, 0.05), 1.0),
            "gpu": (accent_hex, 0.14, 1.0),
            "vram": (text_hex, 0.05, 1.0),
            "network": (text_hex, 0.05, 1.0),
            "photo_info": (accent_hex, 0.12, 1.0),
            "btn_next": (text_hex, 0.08, 1.0),
            "btn_audio": (accent_hex if (has_audio and not video_muted) else text_hex, 0.22 if (has_audio and not video_muted) else 0.06, 1.0 if has_audio else 0.45),
        }

        com_call(self.ctx, 11, None, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint], self.vs_glass, None, 0)
        com_call(self.ctx, 9, None, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint], self.ps_glass, None, 0)
        cb_g = (ctypes.c_void_p * 1)(self.cb_glass.value)
        com_call(self.ctx, 7, None, [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], 0, 1, cb_g)
        com_call(self.ctx, 16, None, [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], 0, 1, cb_g)
        glass_srvs = (ctypes.c_void_p * 4)(
            self.rt_glass_cur.srv.value,
            self.rt_glass_prev.srv.value,
            self.rt_bg_cur.srv.value,
            self.rt_bg_prev.srv.value,
        )
        com_call(self.ctx, 8, None, [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], 0, 4, glass_srvs)

        for key, (lx, ly, lw, lh, lrad) in HUD_GLASS_CARDS.items():
            tint_hex, tint_s, op_mult = panel_styles[key]
            tr, tg, tb = _hex_rgb_f(tint_hex)
            hov_t = self.glass_hover_springs[key].value
            prs_t = self.glass_press_springs[key].value
            is_btn = key.startswith("btn_")
            sc = 1.0 + (0.014 * hov_t - 0.026 * prs_t if is_btn else 0.005 * hov_t)
            px = hx + lx * hscale
            py = hy + ly * hscale
            pw = lw * hscale
            ph = lh * hscale
            cx, cy = px + pw * 0.5, py + ph * 0.5
            pw *= sc
            ph *= sc
            px, py = cx - pw * 0.5, cy - ph * 0.5

            cb_bytes = struct.pack(
                "<24f",
                float(self.width), float(self.height), float(blend), self.sdr_white_scale if self.hdr_active else 0.0,
                px, py, pw, ph,
                lrad * hscale * sc, self.scale, 1.0 if dark_mode else 0.0, 1.0 if self.has_prev_bg else 0.0,
                tr, tg, tb, float(tint_s),
                float(self.cursor_x), float(self.cursor_y), float(hov_t), float(prs_t),
                float(op_mult), 13.0, 11.0, float(g_style),
            )
            self._update_buf(self.cb_glass, cb_bytes)
            com_call(self.ctx, 13, None, [ctypes.c_uint, ctypes.c_uint], 4, 0)

    def capture_backbuffer_png(self, out_path: Path) -> bool:
        bb = ctypes.c_void_p()
        if com_call(self.swapchain, 9, ctypes.c_long, [ctypes.c_uint, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)], 0, ctypes.byref(IID_ID3D11Texture2D), ctypes.byref(bb)) != 0:
            return False
        stg = ctypes.c_void_p()
        try:
            desc = D3D11_TEXTURE2D_DESC(
                Width=self.width, Height=self.height, MipLevels=1, ArraySize=1,
                Format=self.sc_format, SampleDesc=DXGI_SAMPLE_DESC(1, 0),
                Usage=D3D11_USAGE_STAGING, BindFlags=0, CPUAccessFlags=D3D11_CPU_ACCESS_READ,
            )
            check_hr(com_call(self.device, 5, ctypes.c_long, [ctypes.POINTER(D3D11_TEXTURE2D_DESC), ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(desc), None, ctypes.byref(stg)), "CreateStaging")
            com_call(self.ctx, 47, None, [ctypes.c_void_p, ctypes.c_void_p], stg, bb)
            mapped = D3D11_MAPPED_SUBRESOURCE()
            check_hr(com_call(self.ctx, 14, ctypes.c_long, [ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(D3D11_MAPPED_SUBRESOURCE)], stg, 0, D3D11_MAP_READ, 0, ctypes.byref(mapped)), "Map")
            try:
                if self.sc_format == DXGI_FORMAT_R16G16B16A16_FLOAT:
                    step = 2
                    ow, oh = self.width // step, self.height // step
                    out_px = bytearray(ow * oh * 3)
                    pos = 0
                    for y in range(0, oh * step, step):
                        row_bytes = ctypes.string_at(mapped.pData + y * mapped.RowPitch, self.width * 8)
                        vals = struct.unpack(f"<{self.width * 4}e", row_bytes)
                        for x in range(0, ow * step, step):
                            for c_val in (vals[x * 4], vals[x * 4 + 1], vals[x * 4 + 2]):
                                c_val = max(0.0, c_val) / max(1.0, self.sdr_white_scale)
                                if c_val > 1.0:
                                    c_val = 1.0 - 0.15 / (c_val + 0.15)
                                s = (12.92 * c_val) if c_val <= 0.0031308 else (1.055 * (c_val ** (1.0 / 2.4)) - 0.055)
                                out_px[pos] = max(0, min(255, int(round(s * 255.0))))
                                pos += 1
                    Image.frombytes("RGB", (ow, oh), bytes(out_px)).save(out_path, "PNG")
                else:
                    raw = bytearray(self.width * self.height * 4)
                    for y in range(self.height):
                        row = ctypes.string_at(mapped.pData + y * mapped.RowPitch, self.width * 4)
                        raw[y * self.width * 4: (y + 1) * self.width * 4] = row
                    Image.frombytes("RGBA", (self.width, self.height), bytes(raw), "raw", "BGRA").convert("RGB").save(out_path, "PNG")
                return True
            finally:
                com_call(self.ctx, 15, None, [ctypes.c_void_p, ctypes.c_uint], stg, 0)
        finally:
            com_release(stg)
            com_release(bb)

    def close(self) -> None:
        if self.hud_worker:
            self.hud_worker.stop()
        for w in self.v2_widgets.values():
            com_release(w.get("srv"))
            com_release(w.get("tex"))
        self.v2_widgets.clear()
        self._release_frame_gpu(self.prev_frame)
        self._release_frame_gpu(self.cur_frame)
        for rt in (self.rt_bg_cur, self.rt_bg_prev, self.rt_blur_half, self.rt_blur_qtr, self.rt_glass_cur, self.rt_glass_prev):
            rt.release()
        for p in (
            self.hud_srv, self.hud_tex, self.dummy_gain_srv, self.dummy_gain_tex,
            self.blend_premul, self.sampler,
            self.cb_hud, self.cb_glass, self.cb_vid, self.cb_card, self.cb_comp, self.cb_blur, self.cb_bake,
            self.ps_hud, self.vs_hud, self.ps_glass, self.vs_glass, self.ps_vidcard, self.ps_card, self.vs_card,
            self.ps_bgcomp, self.ps_kup, self.ps_kdown, self.ps_bake, self.vs_full,
            self.rtv, self.dcomp_visual, self.dcomp_target, self.dcomp_dev,
            self.swapchain, self.dxgi_mgr, self.dxgi_dev, self.ctx, self.device, self.factory,
        ):
            com_release(p)


# ---------------------------------------------------------------------------
# Per-Monitor Surface Wrapper (Independent Window, Renderer & Frame Loader)
# ---------------------------------------------------------------------------

class MonitorSurface:
    def __init__(
        self,
        monitor: dict,
        layout_mode: str,
        settings: dict,
        cache: Path,
        fonts_dir: Path,
        hinst: int,
        host_cls: str,
        windowed: bool = False,
        inspect: bool = False,
    ):
        self.monitor = monitor
        self.connector = monitor["connector"]
        self.layout_mode = layout_mode
        self.windowed = windowed
        self.cache = cache
        self.inspect = inspect
        self.covered = False
        self.needs_present = True
        self.deferred_frame: dict | None = None
        self.video_player: AsyncVideoPlayer | None = None
        self.video_card_idx: int = -1
        self._active_video_id: str = ""

        WS_OVERLAPPEDWINDOW = 0x00CF0000
        WS_CHILD = 0x40000000
        WS_VISIBLE = 0x10000000
        WS_CLIPCHILDREN = 0x02000000
        WS_CLIPSIBLINGS = 0x04000000
        WS_EX_TRANSPARENT = 0x00000020
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_NOREDIRECTIONBITMAP = 0x00200000
        WS_EX_NOACTIVATE = 0x08000000

        w = int(monitor["physical_w"] * 0.75) if windowed else int(monitor["physical_w"])
        h = int(monitor["physical_h"] * 0.75) if windowed else int(monitor["physical_h"])

        if windowed:
            self.hwnd = u32.CreateWindowExW(
                WS_EX_NOREDIRECTIONBITMAP, host_cls, f"LuminaDesk — {self.connector}",
                WS_OVERLAPPEDWINDOW | WS_VISIBLE | WS_CLIPCHILDREN | WS_CLIPSIBLINGS,
                80, 60, w, h, None, None, hinst, None,
            )
        else:
            parent, _dv = _find_desktop_parent_and_defview()
            origin = wintypes.POINT(monitor["x"], monitor["y"])
            if parent:
                u32.ScreenToClient(parent, ctypes.byref(origin))
            self.hwnd = u32.CreateWindowExW(
                WS_EX_NOREDIRECTIONBITMAP | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
                host_cls, f"LuminaDesk-{self.connector}",
                WS_CHILD | WS_CLIPCHILDREN | WS_CLIPSIBLINGS,
                origin.x, origin.y, w, h,
                parent or None, None, hinst, None,
            )
            if self.hwnd and parent:
                position_surface_below_defview(self.hwnd, monitor["x"], monitor["y"], w, h)

        if not self.hwnd:
            raise RuntimeError(f"CreateWindowExW failed for {self.connector}")

        self.renderer = D3D11LiquidRenderer(
            self.hwnd, monitor, layout_mode, settings, fonts_dir,
            override_size=(w, h) if windowed else None,
        )

        # Load per-monitor frame JSON (fallback to frame.json for primary)
        self.frame_path = pf.monitor_frame_path(cache, self.connector)
        if not self.frame_path.is_file() and monitor["primary"] and (cache / "frame.json").is_file():
            self.frame_path = cache / "frame.json"
        last_mt = self.frame_path.stat().st_mtime if self.frame_path.is_file() else 0.0
        cur_data = col.read_json(self.frame_path)
        if cur_data:
            self.renderer.apply_preloaded_frame(AsyncFrameLoader.load_bundle_bytes(cur_data), animate=False)
            self.sync_video_player()

        self.frame_loader = AsyncFrameLoader(pf.monitor_frame_path(cache, self.connector))
        if not inspect:
            self.frame_loader.start(last_mt)

        LOG.info(
            "Surface ready: %s [%s] %dx%d @ %.2fx | HDR=%s | SDR=%.0fnits (%.2fx) | Peak=%.1f nits",
            self.connector, layout_mode, self.renderer.width, self.renderer.height,
            self.renderer.scale, self.renderer.hdr_active,
            self.renderer.hdr_info["sdr_white_nits"], self.renderer.sdr_white_scale,
            self.renderer.hdr_info["max_luminance_nits"],
        )

    def sync_initial_hud(
        self,
        settings: dict,
        state: dict | None,
        music: dict,
        photo_frame: dict | None = None,
        photo_selected_idx: int | None = None,
        photo_display_hdr: bool | None = None,
        video_muted: bool = True,
        has_audible_media: bool = False,
    ) -> None:
        if not self.renderer.has_hud or not self.renderer.hud_worker:
            return
        _hx, _hy, hw, hh = self.renderer.hud_rect
        own_bundle = self.renderer.cur_frame["bundle"] if self.renderer.cur_frame else None
        sel_idx = self.renderer.selected_idx if photo_selected_idx is None else photo_selected_idx
        disp_hdr = self.renderer.hdr_active if photo_display_hdr is None else bool(photo_display_hdr)
        self.renderer.hud_has_audible_media = bool(has_audible_media)
        rgba = self.renderer.hud_worker.render_sync(
            hw, hh,
            settings=settings, state=state, music=music,
            frame=own_bundle,
            photo_frame=photo_frame if photo_frame is not None else own_bundle,
            selected_idx=sel_idx, video_muted=video_muted,
            photo_display_hdr=disp_hdr,
            has_audible_media=has_audible_media,
        )
        self.renderer.upload_hud_bytes(hw, hh, rgba)

    def queue_hud(
        self,
        settings: dict,
        state: dict | None,
        music: dict,
        photo_frame: dict | None = None,
        photo_selected_idx: int | None = None,
        photo_display_hdr: bool | None = None,
        video_muted: bool = True,
        has_audible_media: bool = False,
    ) -> None:
        if not self.renderer.has_hud or not self.renderer.hud_worker:
            return
        _hx, _hy, hw, hh = self.renderer.hud_rect
        own_bundle = self.renderer.cur_frame["bundle"] if self.renderer.cur_frame else None
        sel_idx = self.renderer.selected_idx if photo_selected_idx is None else photo_selected_idx
        disp_hdr = self.renderer.hdr_active if photo_display_hdr is None else bool(photo_display_hdr)
        self.renderer.hud_has_audible_media = bool(has_audible_media)
        self.renderer.hud_worker.request(
            hw, hh,
            settings=settings, state=state, music=music,
            frame=own_bundle,
            photo_frame=photo_frame if photo_frame is not None else own_bundle,
            selected_idx=sel_idx, video_muted=video_muted,
            photo_display_hdr=disp_hdr,
            has_audible_media=has_audible_media,
        )

    def reattach(self) -> None:
        if not self.windowed:
            position_surface_below_defview(
                self.hwnd, self.monitor["x"], self.monitor["y"],
                self.renderer.width, self.renderer.height,
            )
            self.needs_present = True

    def stop_video_player(self) -> None:
        self.renderer.video_gpu_binding = None
        if self.video_player is not None:
            self.video_player.stop()
            self.video_player = None
            self.video_card_idx = -1
            self.renderer.video_card_idx = -1
            self.renderer.video_loop_dim = 1.0
            self._active_video_id = ""

    def sync_video_player(self) -> None:
        if self.inspect:
            return
        cf = self.renderer.cur_frame
        b = cf["bundle"] if cf else None
        if not b:
            self.stop_video_player()
            return
        items = b.get("items") or []
        v_idx = -1
        v_path = ""
        v_transfer = ""
        v_boomerang = False
        v_duration = 0.0
        for idx, it in enumerate(items):
            if str(it.get("kind") or "").lower() == "video":
                cand = str(it.get("video_path") or it.get("path") or "")
                if cand and os.path.isfile(cand):
                    v_idx = idx
                    v_path = cand
                    v_transfer = str(it.get("video_transfer") or "")
                    v_boomerang = bool(it.get("boomerang", False))
                    v_duration = float(it.get("duration") or 0.0)
                    break
        if v_idx < 0:
            vid = b.get("video")
            if isinstance(vid, dict) and not vid.get("is_still") and vid.get("path") and os.path.isfile(vid["path"]):
                si = int(vid.get("slot_index", 0))
                if 0 <= si < len(items):
                    v_idx = si
                    v_path = str(vid["path"])
                    v_transfer = str(vid.get("transfer") or "")
                    v_boomerang = bool(vid.get("boomerang", False))
                    v_duration = float(vid.get("duration") or 0.0)
        if v_idx < 0 or not v_path:
            self.stop_video_player()
            return
        bid = f"{b.get('bundle_id')}:{v_idx}:{v_path}:{int(v_boomerang)}"
        if bid == self._active_video_id and self.video_player is not None:
            return
        self.stop_video_player()
        v_item = items[v_idx]
        tw, th = int(v_item.get("base_w") or 0), int(v_item.get("base_h") or 0)
        v_fps = float(v_item.get("fps") or 0.0)
        if tw >= 16 and th >= 16:
            self._active_video_id = bid
            self.video_card_idx = v_idx
            self.renderer.video_card_idx = v_idx
            self.renderer.video_loop_dim = 1.0
            # Tier 1: Zero-Copy D3D11 GPU Video Decoder (10-bit P010 / 8-bit NV12 -> PSVideoCard HLSL)
            if not v_boomerang and self.renderer.dxgi_mgr is not None:
                try:
                    self.video_player = D3D11ZeroCopyVideoPlayer(
                        Path(v_path),
                        self.renderer.device,
                        self.renderer.ctx,
                        self.renderer.dxgi_mgr,
                        transfer=v_transfer,
                        duration=v_duration,
                        src_fps=v_fps,
                    )
                    return
                except Exception as err:
                    LOG.info("Tier-1 zero-copy GPU video unavailable for %s (%s); using Tier-2 FFmpeg pacer", Path(v_path).name, err)
            # Tier 2: Ring-buffered FFmpeg d3d11va / Boomerang RAM ping-pong
            self.video_player = AsyncVideoPlayer(
                Path(v_path), tw, th, max_fps=60.0,
                transfer=v_transfer, boomerang=v_boomerang, duration=v_duration, src_fps=v_fps,
            )

    def close(self) -> None:
        self.stop_video_player()
        self.frame_loader.stop()
        self.renderer.close()
        if self.hwnd:
            u32.DestroyWindow(self.hwnd)
            self.hwnd = 0


# ---------------------------------------------------------------------------
# Main Multi-Monitor Application Orchestrator
# ---------------------------------------------------------------------------

def _configure_logging(cache: Path, console: bool = False) -> None:
    handlers: list[logging.Handler] = [
        RotatingFileHandler(cache / "luminadesk.log", maxBytes=1_048_576, backupCount=2, encoding="utf-8")
    ]
    if console or sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )


def _launch_settings_ui(config_dir: Path | None = None, cache_dir: Path | None = None) -> None:
    pyw = ROOT / ".venv" / "Scripts" / "pythonw.exe"
    py = pyw if pyw.is_file() else Path(sys.executable)
    script = ROOT / "core" / "settings_ui.py"
    cmd = [str(py), str(script)]
    if config_dir is not None:
        cmd.extend(["--config-dir", str(config_dir)])
    if cache_dir is not None:
        cmd.extend(["--cache", str(cache_dir)])
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.Popen(cmd, cwd=str(ROOT), creationflags=creationflags)
    except Exception as err:
        LOG.error("Failed to open Settings UI: %s", err)


def build_photo_focus_event(
    photo_frame: dict | None,
    selected_idx: int,
    *,
    display_hdr: bool,
    video_muted: bool,
    has_audible_media: bool,
    is_paused: bool = False,
) -> dict:
    """Build canonical v2 photo_focus event stream per spec §4.3 & docs/hdr-sdr-spec.md §5."""
    items = (photo_frame or {}).get("items") or []
    if not items:
        return {}
    idx = max(0, min(int(selected_idx), len(items) - 1))
    it = items[idx]
    is_vid = str(it.get("kind") or "").lower() == "video"
    # Strict Output-Aware HDR Badge Contract (docs/hdr-sdr-spec.md §5):
    # HDR badge is visible ONLY when BOTH display is HDR AND item is native HDR!
    item_is_hdr = bool(it.get("is_hdr", False))
    is_hdr_badge_visible = bool(display_hdr and item_is_hdr)
    date_str = str(it.get("date_display") or it.get("date") or "")
    rel_age = _format_relative_age(it.get("taken_ts"))
    return {
        "date": date_str,
        "relative_age": rel_age,
        "location": str(it.get("location") or ""),
        "camera": str(it.get("camera") or ""),
        "kind": "video" if is_vid else "photo",
        "is_hdr_badge_visible": is_hdr_badge_visible,
        "is_video": is_vid,
        "has_audible_media": bool(has_audible_media),
        "is_muted": bool(video_muted),
        "is_paused": bool(is_paused),
        "video_state": "playing" if (is_vid and has_audible_media) else ("silent" if is_vid else ""),
    }


def _extract_output_tone(output: dict) -> str:
    hdr = output.get("header")
    if isinstance(hdr, dict) and isinstance(hdr.get("badge"), dict):
        t = str(hdr["badge"].get("tone") or "normal")
        if t in ("critical", "warning", "accent"):
            return t
    return "normal"


def dispatch_whitelisted_action(
    action: dict | None,
    *,
    instance_id: str | None = None,
    on_photo_next=None,
    on_photo_toggle_audio=None,
    on_photo_toggle_pause=None,
    on_widget_refresh=None,
    on_open_url=None,
) -> bool:
    """Validate and execute a single whitelisted v2 widget action (spec §6.4)."""
    if not isinstance(action, dict):
        return False
    errs: list[str] = []
    wsch.validate_action(action, field="action", errors=errs)
    if errs:
        LOG.warning("Blocked non-whitelisted widget action: %s", "; ".join(errs))
        return False
    atype = action.get("type")
    if atype == "core.photo_next" and on_photo_next:
        on_photo_next()
        return True
    if atype == "core.photo_toggle_audio" and on_photo_toggle_audio:
        on_photo_toggle_audio()
        return True
    if atype == "core.photo_toggle_pause" and on_photo_toggle_pause:
        on_photo_toggle_pause()
        return True
    if atype == "core.widget_refresh" and on_widget_refresh and instance_id:
        on_widget_refresh(instance_id)
        return True
    if atype == "core.open_url":
        url = str(action.get("url") or "").strip()
        if on_open_url:
            on_open_url(url)
        else:
            webbrowser.open(url)
        return True
    return False


class V2WidgetRenderWorker:
    """Background worker rendering v2 widget_output.json cards into premultiplied RGBA bytes."""

    def __init__(self, fonts_dir: Path, cache_dir: Path):
        self._fonts = FontBank(fonts_dir)
        self._cache_dir = Path(cache_dir)
        self._lock = threading.Lock()
        self._pending: dict[tuple[str, str], dict] = {}
        self._ready: list[dict] = []
        self._event = threading.Event()
        self._stopped = False
        self._thread = threading.Thread(target=self._run, daemon=True, name="luminadesk-v2-widget-render")
        self._thread.start()

    def request(self, job: dict) -> None:
        key = (str(job["connector"]), str(job["instance_id"]))
        with self._lock:
            self._pending[key] = job
            self._event.set()

    def render_sync(self, job: dict) -> dict:
        w_px, h_px, rgba, action_rects = wrend.render_widget_card(
            job["w"], job["h"], job["output"],
            scale=job["scale"],
            corner_radius_px=job["corner_radius_px"],
            fonts=self._fonts,
            theme=job.get("theme"),
            widget_dir=job.get("widget_dir"),
            cache_dir=self._cache_dir,
            hovered_action_id=job.get("hovered_action_id"),
            pressed_action_id=job.get("pressed_action_id"),
        )
        return {
            "connector": job["connector"],
            "instance_id": job["instance_id"],
            "w": w_px,
            "h": h_px,
            "rgba": rgba,
            "action_rects": action_rects,
            "tone": _extract_output_tone(job["output"]),
            "on_click": job.get("on_click"),
            "sig": job["sig"],
        }

    def pop_ready(self) -> list[dict]:
        with self._lock:
            if not self._ready:
                return []
            out = list(self._ready)
            self._ready.clear()
            return out

    def stop(self) -> None:
        self._stopped = True
        self._event.set()

    def _run(self) -> None:
        while not self._stopped:
            self._event.wait(0.2)
            self._event.clear()
            if self._stopped:
                break
            while not self._stopped:
                with self._lock:
                    if not self._pending:
                        break
                    _k, job = self._pending.popitem()
                try:
                    rendered = self.render_sync(job)
                    with self._lock:
                        self._ready.append(rendered)
                except Exception as err:
                    LOG.debug("v2 widget render failed (%s): %s", job.get("instance_id"), err)


def run_app(
    windowed: bool = False,
    inspect: bool = False,
    no_bg_threads: bool = False,
    config_dir: Path | None = None,
    cache_dir: Path | None = None,
) -> int:
    try:
        u32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        pass

    cache = col.resolve_cache_dir(ROOT, cache_dir)
    cache.mkdir(parents=True, exist_ok=True)
    _configure_logging(cache, console=inspect)
    cfg_dir = col.resolve_config_dir(ROOT, config_dir)
    LOG.info("Starting LuminaDesk (root=%s config=%s cache=%s windowed=%s inspect=%s)", ROOT, cfg_dir, cache, windowed, inspect)

    if not windowed and not inspect:
        wait_for_desktop_ready(timeout=30.0)

    settings_path = cfg_dir / "settings.json"
    settings = col.load_settings(ROOT, cfg_dir)
    fonts_dir = ROOT / "assets" / "fonts"
    hinst = k32.GetModuleHandleW(None)

    events = dict(
        taskbar_msg=u32.RegisterWindowMessageW("TaskbarCreated"),
        needs_reattach=False,
        display_changed=False,
        session_locked=False,
        tray_menu=False,
        tray_open_settings=False,
        tray_cmd=0,
        quit=False,
    )

    def _ctrl_proc(hwnd, msg, wparam, lparam):
        if msg == events["taskbar_msg"] and msg != 0:
            events["needs_reattach"] = True
            return 0
        if msg == WM_DISPLAYCHANGE:
            events["display_changed"] = True
            return 0
        if msg == WM_WTSSESSION_CHANGE:
            if wparam == 0x7:
                events["session_locked"] = True
            elif wparam == 0x8:
                events["session_locked"] = False
            return 0
        if msg == WM_TRAY_ICON:
            ev_id = lparam & 0xFFFF
            if ev_id in (0x0205, 0x007B):  # WM_RBUTTONUP / WM_CONTEXTMENU
                events["tray_menu"] = True
            elif ev_id == 0x0203:  # WM_LBUTTONDBLCLK
                events["tray_open_settings"] = True
            return 0
        if msg == WM_COMMAND:
            events["tray_cmd"] = wparam & 0xFFFF
            return 0
        if msg == WM_CLOSE:
            events["quit"] = True
            u32.DestroyWindow(hwnd)
            return 0
        if msg == WM_DESTROY:
            events["quit"] = True
            u32.PostQuitMessage(0)
            return 0
        return u32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _surface_proc(hwnd, msg, wparam, lparam):
        if msg == WM_NCHITTEST and not windowed:
            return -1  # HTTRANSPARENT — desktop icons & right-click always pass through!
        if msg == WM_MOUSEACTIVATE and not windowed:
            return 4   # MA_NOACTIVATEANDEAT
        if msg == WM_CLOSE and windowed:
            events["quit"] = True
            u32.DestroyWindow(hwnd)
            return 0
        return u32.DefWindowProcW(hwnd, msg, wparam, lparam)

    ctrl_cb = WNDPROC(_ctrl_proc)
    surf_cb = WNDPROC(_surface_proc)
    ctrl_cls = "LuminaDeskController"
    host_cls = "LuminaDeskHost"

    u32.RegisterClassExW(ctypes.byref(WNDCLASSEXW(cbSize=ctypes.sizeof(WNDCLASSEXW), lpfnWndProc=ctrl_cb, hInstance=hinst, lpszClassName=ctrl_cls)))
    u32.RegisterClassExW(ctypes.byref(WNDCLASSEXW(cbSize=ctypes.sizeof(WNDCLASSEXW), style=0x0003, lpfnWndProc=surf_cb, hInstance=hinst, lpszClassName=host_cls)))

    # Hidden top-level controller window owns Tray icon, WTS notifications & display-change messages
    ctrl_hwnd = u32.CreateWindowExW(0x00000080, ctrl_cls, "LuminaDeskController", 0, 0, 0, 0, 0, None, None, hinst, None)
    try:
        wtsapi.WTSRegisterSessionNotification(ctrl_hwnd, 0)
    except Exception:
        pass

    nid = NOTIFYICONDATAW(
        cbSize=ctypes.sizeof(NOTIFYICONDATAW),
        hWnd=ctrl_hwnd,
        uID=1,
        uFlags=0x07,
        uCallbackMessage=WM_TRAY_ICON,
        hIcon=u32.LoadIconW(None, ctypes.c_void_p(32512)),
        szTip="LuminaDesk — Right-click for Menu / Double-click for Settings",
    )
    tray_added = bool(shell32.Shell_NotifyIconW(0, ctypes.byref(nid)))

    smtc = SmtcMonitor()
    if not inspect:
        smtc.start()

    paused_lock = threading.Lock()
    paused_monitors: set[str] = set()

    def _get_paused_monitors() -> set[str]:
        with paused_lock:
            return set(paused_monitors)

    if not no_bg_threads and not inspect:
        threading.Thread(
            target=col.run,
            args=(ROOT, cache, False),
            kwargs={"config_dir": cfg_dir},
            daemon=True,
            name="luminadesk-collector",
        ).start()
        threading.Thread(
            target=pf.run_daemon,
            args=(ROOT, cache, False),
            kwargs={"get_paused_monitors": _get_paused_monitors, "config_dir": cfg_dir},
            daemon=True,
            name="luminadesk-gallery",
        ).start()

    state_path = cache / "state.json"
    health_path = cache / "library_health.json"
    layout_path = cfg_dir / "layout.json"
    pid_path = cache / "instance.pid"
    reload_req = cache / "reload.req"
    my_pid = str(os.getpid())
    if not inspect:
        col.atomic_write(pid_path, my_pid + "\n")

    state = col.read_json(state_path)
    last_state_mt = state_path.stat().st_mtime if state_path.is_file() else 0.0
    last_layout_mt = layout_path.stat().st_mtime if layout_path.is_file() else 0.0
    last_music = smtc.snapshot()
    applied_tb_style = "default"

    v2_scheduler: wr.WidgetScheduler | None = None
    v2_render_worker: V2WidgetRenderWorker | None = None
    v2_solved_monitors: dict[str, dict] = {}
    v2_last_sigs: dict[tuple[str, str], str] = {}

    surfaces: dict[str, MonitorSurface] = {}
    monitors: list[dict] = []
    focused_mon: str | None = None
    focused_idx: int = 0
    video_muted: bool = True
    audio_player: AsyncVideoAudioPlayer | None = None
    audio_video_key: str = ""
    user_paused: bool = False

    def _active_audible_video() -> tuple[MonitorSurface | None, dict | None]:
        """Return (surface, video_item) for the single active audible video across ALL monitors."""
        for surf in surfaces.values():
            if surf.video_player is None or surf.video_card_idx < 0:
                continue
            cf = surf.renderer.cur_frame
            if not cf:
                continue
            items = cf["bundle"].get("items") or []
            if 0 <= surf.video_card_idx < len(items):
                v_it = items[surf.video_card_idx]
                # IG-style Boomerang clips are strictly silent (audio stripped)
                if v_it.get("has_audio", True) and not v_it.get("boomerang", False):
                    return surf, v_it
        return None, None

    def _stop_audio_player() -> None:
        nonlocal audio_player, audio_video_key
        if audio_player is not None:
            audio_player.stop()
            audio_player = None
            audio_video_key = ""

    def _sync_audio_player() -> None:
        nonlocal audio_player, audio_video_key, video_muted
        vsurf, v_it = _active_audible_video()
        if vsurf is None or v_it is None:
            _stop_audio_player()
            video_muted = True
            return
        vpath = str(v_it.get("video_path") or v_it.get("path") or "")
        vkey = f"{vsurf.connector}:{vsurf._active_video_id}:{vpath}"
        if audio_video_key and audio_video_key != vkey:
            # New video arrived -> stop previous audio and default back to muted cleanly
            _stop_audio_player()
            video_muted = True
            return
        if video_muted or events["session_locked"] or user_paused:
            _stop_audio_player()
            return
        if audio_player is None and vpath and os.path.isfile(vpath):
            dur = float(v_it.get("duration") or 0.0)
            elapsed = max(0.0, time.monotonic() - vsurf.video_player.started_at) if vsurf.video_player else 0.0
            offset = (elapsed % dur) if dur > 0.5 else 0.0
            audio_video_key = vkey
            audio_player = AsyncVideoAudioPlayer(Path(vpath), start_offset_sec=offset)
        if audio_player is not None:
            audio_player.set_paused(bool(vsurf.covered and not windowed))

    def _default_focus_mon() -> str | None:
        for name, surf in surfaces.items():
            if surf.renderer.has_hud or surf.renderer.v2_mode:
                return name
        return next(iter(surfaces.keys()), None)

    def _focused_photo_source() -> tuple[dict | None, int, bool]:
        nonlocal focused_mon, focused_idx
        if focused_mon not in surfaces:
            focused_mon = _default_focus_mon()
            focused_idx = 0
        if focused_mon and focused_mon in surfaces:
            surf = surfaces[focused_mon]
            cf = surf.renderer.cur_frame
            if cf:
                items = cf["bundle"].get("items") or []
                idx = max(0, min(focused_idx, max(0, len(items) - 1)))
                return cf["bundle"], idx, bool(surf.renderer.hdr_active)
        return None, 0, False

    def _build_v2_context() -> dict:
        pf_bundle, pf_idx, pf_hdr = _focused_photo_source()
        has_audible = (_active_audible_video()[0] is not None)
        card_tokens: dict[str, dict[str, str]] = {}
        for s_obj in surfaces.values():
            if not s_obj.renderer.v2_widgets:
                continue
            own_b = s_obj.renderer.cur_frame["bundle"] if s_obj.renderer.cur_frame else None
            s_theme = {**(settings.get("theme") or {}), **((own_b.get("theme") if own_b else None) or {})}
            for iid_k, wc in s_obj.renderer.v2_widgets.items():
                _, _, rw, rh = wc["rect_phys"]
                card_tokens[iid_k] = wr.build_design_token_env(
                    {
                        "w": rw,
                        "h": rh,
                        "scale": s_obj.renderer.scale,
                        "corner_radius_px": wc["corner_radius_px"],
                    },
                    s_theme,
                )
        return {
            "state": state,
            "music": last_music,
            "photo_focus": build_photo_focus_event(
                pf_bundle, pf_idx,
                display_hdr=pf_hdr,
                video_muted=video_muted,
                has_audible_media=has_audible,
                is_paused=user_paused,
            ),
            "library_health": col.read_json(health_path) or {},
            "card_tokens": card_tokens,
        }

    def _refresh_v2_widgets(sync_upload: bool = False) -> None:
        if v2_scheduler is None or v2_render_worker is None:
            return
        ctx = _build_v2_context()
        v2_scheduler.tick(ctx)
        if sync_upload:
            try:
                v2_scheduler.wait_inflight(timeout=3.0)
            except Exception as err:
                LOG.debug("Initial v2 widget wait timed out: %s", err)
        snap = v2_scheduler.snapshot()
        reg = v2_scheduler._registry

        for name, surf in surfaces.items():
            if not surf.renderer.v2_widgets:
                continue
            own_bundle = surf.renderer.cur_frame["bundle"] if surf.renderer.cur_frame else None
            theme = {**(settings.get("theme") or {}), **((own_bundle.get("theme") if own_bundle else None) or {})}
            for iid, wcard in surf.renderer.v2_widgets.items():
                out = snap.get(iid)
                if out is None:
                    continue
                wid = wcard["widget_id"]
                rentry = reg.get(wid) or {}
                man = rentry.get("manifest") if isinstance(rentry.get("manifest"), dict) else {}
                on_click = (man.get("actions") or {}).get("on_click") if isinstance(man.get("actions"), dict) else None
                hov_act = surf.renderer.hovered_v2_action_id if surf.renderer.hovered_v2_widget_id == iid else None
                prs_act = surf.renderer.pressed_v2_action_id if surf.renderer.pressed_v2_widget_id == iid else None
                sig_payload = json.dumps(
                    [out, theme, wcard["rect_phys"], hov_act, prs_act],
                    sort_keys=True, ensure_ascii=False,
                )
                key = (name, iid)
                if not sync_upload and v2_last_sigs.get(key) == sig_payload:
                    continue
                v2_last_sigs[key] = sig_payload
                job = {
                    "connector": name,
                    "instance_id": iid,
                    "w": wcard["rect_phys"][2],
                    "h": wcard["rect_phys"][3],
                    "scale": surf.renderer.scale,
                    "corner_radius_px": wcard["corner_radius_px"],
                    "output": out,
                    "theme": theme,
                    "widget_dir": rentry.get("widget_dir"),
                    "on_click": on_click,
                    "hovered_action_id": hov_act,
                    "pressed_action_id": prs_act,
                    "sig": sig_payload,
                }
                if sync_upload:
                    rendered = v2_render_worker.render_sync(job)
                    surf.renderer.upload_v2_widget_rgba(
                        rendered["instance_id"], rendered["w"], rendered["h"],
                        rendered["rgba"], rendered["action_rects"],
                        tone=rendered["tone"], on_click=rendered["on_click"], sig=rendered["sig"],
                    )
                    surf.needs_present = True
                else:
                    v2_render_worker.request(job)

    def _refresh_all_huds(sync_v2: bool = False) -> None:
        pf_bundle, pf_idx, pf_hdr = _focused_photo_source()
        has_audible = (_active_audible_video()[0] is not None)
        for surf in surfaces.values():
            if surf.renderer.has_hud:
                surf.queue_hud(
                    settings, state, last_music,
                    photo_frame=pf_bundle, photo_selected_idx=pf_idx, photo_display_hdr=pf_hdr,
                    video_muted=video_muted, has_audible_media=has_audible,
                )
        if v2_scheduler is not None:
            _refresh_v2_widgets(sync_upload=sync_v2)

    def _enforce_single_video_player() -> None:
        """Guarantee at most ONE live video decoder plays across all monitors (prevents audio/visual clash)."""
        active_v = [name for name, s in surfaces.items() if s.video_player is not None]
        if len(active_v) <= 1:
            return
        # Prefer keeping video on the focused monitor, else first visible monitor
        keeper = focused_mon if focused_mon in active_v else next(
            (n for n in active_v if not surfaces[n].covered),
            active_v[0],
        )
        for name in active_v:
            if name != keeper:
                surfaces[name].stop_video_player()

    def _sync_surfaces(cfg: dict) -> None:
        nonlocal monitors, applied_tb_style, focused_mon, focused_idx
        nonlocal v2_scheduler, v2_render_worker, v2_solved_monitors
        monitors = pf.query_all_monitors()
        v2_doc = pf.load_v2_layout(cfg_dir)
        v2_solved_monitors = {}

        if v2_doc is not None:
            solved = gs.solve_layout(v2_doc, monitors, os_name="windows")
            desired_modes = {}
            for m in monitors:
                cname = m["connector"]
                mres = solved["monitors"].get(cname)
                if not mres or not mres.get("enabled"):
                    desired_modes[cname] = "off"
                else:
                    v2_solved_monitors[cname] = mres
                    desired_modes[cname] = "v2_grid" if (mres.get("widgets") or []) else "gallery_only"
            if v2_scheduler is None:
                v2_scheduler = wr.WidgetScheduler(cfg_dir, cache, os_name="windows")
            else:
                v2_scheduler.reload_registry()
            if v2_render_worker is None:
                v2_render_worker = V2WidgetRenderWorker(fonts_dir, cache)
        else:
            desired_modes = pf.resolve_monitor_modes(cfg, monitors)

        if windowed:
            # Preview primary monitor only in windowed mode
            prim = next((m for m in monitors if m["primary"]), monitors[0])
            desired_modes = {prim["connector"]: desired_modes.get(prim["connector"], "v2_grid" if v2_doc else "hud_and_gallery")}

        # Close disabled, mode-changed, or HDR-toggle-changed surfaces
        hdr_off = str((cfg.get("photo_frame") or {}).get("hdr_output", "auto")).lower() == "off"
        for name in list(surfaces.keys()):
            s = surfaces[name]
            new_mode = desired_modes.get(name, "off")
            want_hdr = bool(s.renderer.hdr_info["hdr_active"]) and not hdr_off
            if new_mode == "off" or new_mode != s.layout_mode or want_hdr != s.renderer.hdr_active:
                s.close()
                del surfaces[name]

        # Create newly enabled surfaces
        for m in monitors:
            name = m["connector"]
            mode = desired_modes.get(name, "off")
            if mode == "off" or name in surfaces:
                continue
            try:
                surf = MonitorSurface(
                    m, mode, cfg, cache, fonts_dir, hinst, host_cls,
                    windowed=windowed, inspect=inspect,
                )
                surfaces[name] = surf
            except Exception as err:
                LOG.error("Failed to create surface for %s: %s", name, err)

        is_multi_mon = len(surfaces) > 1
        all_v2_instances: list[dict] = []
        for name, surf in surfaces.items():
            surf.renderer.multi_monitor = is_multi_mon
            if name in v2_solved_monitors and surf.renderer.v2_mode:
                mres = v2_solved_monitors[name]
                grid_info = mres.get("grid") or {}
                rad_px = int(grid_info.get("corner_radius_px") or round(22 * surf.renderer.scale))
                w_list = mres.get("widgets") or []
                surf.renderer.set_v2_widget_layout(w_list, rad_px)
                all_v2_instances.extend(w_list)

        if v2_scheduler is not None:
            v2_scheduler.register_instances(all_v2_instances)
            v2_last_sigs.clear()

        if focused_mon not in surfaces:
            focused_mon = _default_focus_mon()
            focused_idx = 0
        _enforce_single_video_player()
        _sync_audio_player()
        pf_bundle, pf_idx, pf_hdr = _focused_photo_source()
        has_audible = (_active_audible_video()[0] is not None)
        for name, surf in surfaces.items():
            if name == focused_mon:
                surf.renderer.set_selected_idx(pf_idx)
            else:
                surf.renderer.set_selected_idx(-1)
            if surf.renderer.has_hud:
                surf.sync_initial_hud(
                    cfg, state, last_music,
                    photo_frame=pf_bundle, photo_selected_idx=pf_idx, photo_display_hdr=pf_hdr,
                    video_muted=video_muted, has_audible_media=has_audible,
                )
        if v2_scheduler is not None:
            _refresh_v2_widgets(sync_upload=True)

        # Apply taskbar style if changed
        tb_style = str((cfg.get("taskbar") or {}).get("style") or "default").lower()
        if tb_style != applied_tb_style:
            apply_taskbar_style(tb_style)
            applied_tb_style = tb_style

    _sync_surfaces(settings)

    prev_lbtn = False
    down_pos = (0, 0)
    last_click_ts = 0.0
    last_clock_sec = int(time.time())
    last_poll_t = 0.0
    last_cover_t = 0.0
    last_zguard_t = 0.0
    last_pid_t = 0.0
    t0 = time.monotonic()
    winmm_timer = ctypes.WinDLL("winmm")
    hi_res_timer_on = False

    msg = wintypes.MSG()
    try:
        while not events["quit"]:
            while u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                if msg.message == 0x0012:
                    events["quit"] = True
                    break
                u32.TranslateMessage(ctypes.byref(msg))
                u32.DispatchMessageW(ctypes.byref(msg))
            if events["quit"]:
                break

            if events["needs_reattach"] and not windowed:
                events["needs_reattach"] = False
                for s in surfaces.values():
                    s.reattach()
                if applied_tb_style != "default":
                    apply_taskbar_style(applied_tb_style)

            if events["display_changed"]:
                events["display_changed"] = False
                for s in list(surfaces.values()):
                    s.close()
                surfaces.clear()
                _sync_surfaces(settings)

            if events["tray_open_settings"]:
                events["tray_open_settings"] = False
                _launch_settings_ui(cfg_dir, cache)

            if events["tray_menu"]:
                events["tray_menu"] = False
                menu = u32.CreatePopupMenu()
                u32.AppendMenuW(menu, 0, CMD_SETTINGS, "Settings...")
                u32.AppendMenuW(menu, 0x0800, 0, None)
                u32.AppendMenuW(menu, 0, CMD_NEXT_ALL, "Next Photo (All Monitors)")
                for idx, m in enumerate(monitors):
                    if m["connector"] in surfaces:
                        u32.AppendMenuW(menu, 0, CMD_NEXT_MON_BASE + idx, f"Next Photo ({m['connector']})")
                u32.AppendMenuW(menu, 0, CMD_TOGGLE_PAUSE, "Resume Slideshow" if user_paused else "Pause Slideshow")
                u32.AppendMenuW(menu, 0x0800, 0, None)
                u32.AppendMenuW(menu, 0, CMD_EXIT, "Exit LuminaDesk")
                pt = wintypes.POINT()
                u32.GetCursorPos(ctypes.byref(pt))
                u32.SetForegroundWindow(ctrl_hwnd)
                u32.TrackPopupMenu(menu, 0x0020 | 0x0002, pt.x, pt.y, 0, ctrl_hwnd, None)
                u32.PostMessageW(ctrl_hwnd, 0, 0, 0)
                u32.DestroyMenu(menu)

            if events["tray_cmd"]:
                cmd = events["tray_cmd"]
                events["tray_cmd"] = 0
                if cmd == CMD_SETTINGS:
                    _launch_settings_ui(cfg_dir, cache)
                elif cmd == CMD_NEXT_ALL:
                    pf.send_control(cache, "next")
                elif cmd >= CMD_NEXT_MON_BASE and (cmd - CMD_NEXT_MON_BASE) < len(monitors):
                    pf.send_control(cache, f"next {monitors[cmd - CMD_NEXT_MON_BASE]['connector']}")
                elif cmd == CMD_TOGGLE_PAUSE:
                    user_paused = not user_paused
                elif cmd == CMD_EXIT:
                    break

            now_t = time.monotonic()

            # Single-instance & live settings reload poll (250ms)
            if not inspect and (now_t - last_pid_t) >= 0.25:
                last_pid_t = now_t
                if pid_path.is_file():
                    try:
                        if pid_path.read_text(encoding="utf-8").strip() != my_pid:
                            LOG.info("Newer LuminaDesk instance detected; exiting cleanly.")
                            break
                    except OSError:
                        pass
                layout_modified = False
                if layout_path.is_file():
                    try:
                        lmt = layout_path.stat().st_mtime
                        if lmt != last_layout_mt:
                            last_layout_mt = lmt
                            layout_modified = True
                    except OSError:
                        pass
                if reload_req.is_file() or layout_modified:
                    if reload_req.is_file():
                        try:
                            reload_req.unlink(missing_ok=True)
                        except OSError:
                            pass
                    new_cfg = col.read_json(settings_path)
                    if isinstance(new_cfg, dict):
                        settings = new_cfg
                    _sync_surfaces(settings)
                    _refresh_all_huds()
                    for s in surfaces.values():
                        s.needs_present = True

            # Check async HUD & Frame loaders for every active monitor surface
            def _apply_surface_frame(surf: MonitorSurface, loaded_frame: dict) -> None:
                nonlocal focused_idx, video_muted
                old_vid_id = surf._active_video_id
                surf.renderer.apply_preloaded_frame(loaded_frame, animate=True)
                surf.sync_video_player()
                _enforce_single_video_player()
                if surf._active_video_id != old_vid_id:
                    video_muted = True
                _sync_audio_player()
                if focused_mon == surf.connector:
                    focused_idx = 0
                    surf.renderer.set_selected_idx(0)
                elif focused_mon in surfaces:
                    surf.renderer.set_selected_idx(-1)
                _refresh_all_huds()
                surf.needs_present = True

            if v2_render_worker is not None:
                for rendered in v2_render_worker.pop_ready():
                    tsurf = surfaces.get(rendered["connector"])
                    if tsurf is not None and tsurf.renderer.upload_v2_widget_rgba(
                        rendered["instance_id"], rendered["w"], rendered["h"],
                        rendered["rgba"], rendered["action_rects"],
                        tone=rendered["tone"], on_click=rendered["on_click"], sig=rendered["sig"],
                    ):
                        tsurf.needs_present = True

            for s in surfaces.values():
                if s.renderer.hud_worker:
                    ready_hud = s.renderer.hud_worker.pop_ready()
                    if ready_hud is not None:
                        s.renderer.upload_hud_bytes(*ready_hud)
                        s.needs_present = True
                ready_frame = s.frame_loader.pop_ready()
                if ready_frame is not None:
                    if s.covered and not windowed:
                        # Defer applying until revealed so crossfade never snaps abruptly!
                        s.deferred_frame = ready_frame
                    else:
                        _apply_surface_frame(s, ready_frame)
                if s.video_player is not None and s.video_card_idx >= 0:
                    s.video_player.set_paused(events["session_locked"] or (s.covered and not windowed) or user_paused)
                    gpu_bind, gpu_new = s.video_player.poll_gpu_frame()
                    if gpu_bind is not None:
                        s.renderer.video_gpu_binding = gpu_bind
                        if gpu_new:
                            s.needs_present = True
                    else:
                        s.renderer.video_gpu_binding = None
                        vframe = s.video_player.pop_frame()
                        if vframe is not None and s.renderer.update_video_card_rgba(vframe, s.video_card_idx):
                            s.needs_present = True
                    new_dim = s.video_player.get_loop_brightness()
                    if abs(new_dim - s.renderer.video_loop_dim) > 0.002:
                        s.renderer.video_loop_dim = new_dim
                        s.needs_present = True

            # 1Hz clock & telemetry refresh
            now_sec = int(time.time())
            if now_sec != last_clock_sec:
                last_clock_sec = now_sec
                if state_path.is_file():
                    mt = state_path.stat().st_mtime
                    if mt != last_state_mt:
                        last_state_mt = mt
                        st = col.read_json(state_path)
                        if st:
                            state = st
                m_snap = smtc.snapshot()
                if m_snap != last_music:
                    last_music = m_snap
                _refresh_all_huds()

            # High-frequency pointer tracking across ALL active monitors (16ms)
            if (now_t - last_poll_t) >= 0.016:
                last_poll_t = now_t
                pt = wintypes.POINT()
                if u32.GetCursorPos(ctypes.byref(pt)):
                    lbtn = bool(u32.GetAsyncKeyState(0x01) & 0x8000)
                    just_pressed = lbtn and not prev_lbtn
                    just_released = (not lbtn) and prev_lbtn
                    prev_lbtn = lbtn

                    hit = u32.WindowFromPoint(pt)
                    cls = _class_name(hit) if hit else ""
                    on_desktop = cls in ("Progman", "WorkerW", "SHELLDLL_DefView", "SysListView32", "LuminaDeskHost")

                    for s in surfaces.values():
                        mon = s.monitor
                        if windowed:
                            exposed = (hit == s.hwnd)
                            cpt = wintypes.POINT(pt.x, pt.y)
                            u32.ScreenToClient(s.hwnd, ctypes.byref(cpt))
                            px, py = cpt.x, cpt.y
                        else:
                            tb_h = int(mon.get("taskbar_h") or 48)
                            in_mon = (
                                mon["x"] <= pt.x < mon["x"] + mon["physical_w"]
                                and mon["y"] <= pt.y < mon["y"] + mon["physical_h"] - tb_h
                            )
                            exposed = in_mon and on_desktop
                            px = pt.x - mon["x"]
                            py = pt.y - mon["y"]

                        if exposed:
                            s.renderer.set_cursor_target(float(px), float(py))
                            hov_glass = None
                            hov_v2_wid = None
                            hov_v2_act = None
                            hov_v2_action_obj = None

                            if s.renderer.v2_widgets:
                                hov_v2_wid, hov_v2_act, hov_v2_action_obj = s.renderer.hit_test_v2_widget(float(px), float(py))
                                if hov_v2_wid != s.renderer.hovered_v2_widget_id or hov_v2_act != s.renderer.hovered_v2_action_id:
                                    s.renderer.set_v2_hovered(hov_v2_wid, hov_v2_act)
                                    _refresh_v2_widgets()
                                    s.needs_present = True
                            elif s.renderer.has_hud:
                                rhx, rhy, rhw, rhh = s.renderer.hud_rect
                                hscale = min(rhw / DESIGN_W, rhh / DESIGN_H)
                                lx = (px - rhx) / hscale
                                ly = (py - rhy) / hscale
                                for gkey, (gx, gy, gw, gh, _gr) in HUD_GLASS_CARDS.items():
                                    if gx <= lx <= gx + gw and gy <= ly <= gy + gh:
                                        hov_glass = gkey
                                        break

                            hov_card = -1
                            if hov_glass is None and hov_v2_wid is None and s.renderer.cur_frame:
                                for idx, it in enumerate(s.renderer.cur_frame["bundle"].get("items") or []):
                                    sl = it.get("slot_phys") or {}
                                    if sl.get("x", 0) <= px < sl.get("x", 0) + sl.get("w", 0) and sl.get("y", 0) <= py < sl.get("y", 0) + sl.get("h", 0):
                                        hov_card = idx
                                        break

                            if hov_card != s.renderer.hovered_card_idx or hov_glass != s.renderer.hovered_glass_key:
                                s.renderer.set_hovered(hov_card, hov_glass)
                                s.needs_present = True

                            if just_pressed:
                                down_pos = (pt.x, pt.y)
                                if hov_v2_wid is not None and hov_v2_action_obj is not None:
                                    s.renderer.set_v2_pressed(hov_v2_wid, hov_v2_act)
                                    s.renderer.trigger_v2_press(hov_v2_wid)
                                    _refresh_v2_widgets()
                                    s.needs_present = True
                                elif hov_glass == "btn_next":
                                    s.renderer.trigger_press("btn_next")
                                    s.needs_present = True
                                elif hov_glass == "btn_audio" and _active_audible_video()[0] is not None:
                                    s.renderer.trigger_press("btn_audio")
                                    s.needs_present = True

                            if just_released:
                                if s.renderer.pressed_v2_widget_id is not None:
                                    s.renderer.set_v2_pressed(None, None)
                                    _refresh_v2_widgets()
                                    s.needs_present = True

                            if just_released and (now_t - last_click_ts) >= 0.18:
                                if math.hypot(pt.x - down_pos[0], pt.y - down_pos[1]) < 6.0:
                                    if hov_v2_wid is not None and hov_v2_action_obj is not None:
                                        def _act_next():
                                            nonlocal focused_mon, focused_idx
                                            focused_mon = s.connector
                                            focused_idx = 0
                                            pf.send_control(cache, "next")

                                        def _act_audio():
                                            nonlocal video_muted
                                            if _active_audible_video()[0] is not None:
                                                video_muted = not video_muted
                                                _sync_audio_player()
                                                _refresh_all_huds()

                                        def _act_pause():
                                            nonlocal user_paused
                                            user_paused = not user_paused
                                            _refresh_all_huds()

                                        def _act_refresh(iid: str):
                                            if v2_scheduler is not None:
                                                v2_scheduler.request_refresh(iid)
                                                _refresh_v2_widgets()

                                        if dispatch_whitelisted_action(
                                            hov_v2_action_obj,
                                            instance_id=hov_v2_wid,
                                            on_photo_next=_act_next,
                                            on_photo_toggle_audio=_act_audio,
                                            on_photo_toggle_pause=_act_pause,
                                            on_widget_refresh=_act_refresh,
                                        ):
                                            last_click_ts = now_t
                                            s.needs_present = True
                                    elif hov_glass == "btn_next":
                                        last_click_ts = now_t
                                        focused_mon = s.connector
                                        focused_idx = 0
                                        pf.send_control(cache, "next")
                                        s.needs_present = True
                                    elif hov_glass == "btn_audio" and _active_audible_video()[0] is not None:
                                        last_click_ts = now_t
                                        video_muted = not video_muted
                                        _sync_audio_player()
                                        _refresh_all_huds()
                                        s.needs_present = True
                                    elif hov_card >= 0 and (focused_mon != s.connector or hov_card != focused_idx):
                                        last_click_ts = now_t
                                        focused_mon = s.connector
                                        focused_idx = hov_card
                                        for other_name, other_s in surfaces.items():
                                            other_s.renderer.set_selected_idx(hov_card if other_name == s.connector else -1)
                                            other_s.needs_present = True
                                        _refresh_all_huds()
                        else:
                            if (
                                s.renderer.hovered_card_idx != -1
                                or s.renderer.hovered_glass_key is not None
                                or s.renderer.hovered_v2_widget_id is not None
                                or s.renderer.pressed_v2_widget_id is not None
                            ):
                                s.renderer.set_hovered(-1, None)
                                s.renderer.set_v2_hovered(None, None)
                                s.renderer.set_v2_pressed(None, None)
                                _refresh_v2_widgets()
                                s.needs_present = True

            # Independent per-monitor cover pause (350ms) & Z-order guard (2s)
            if not windowed and (now_t - last_cover_t) >= 0.35:
                last_cover_t = now_t
                ignore_set = {ctrl_hwnd, *(s.hwnd for s in surfaces.values())}
                new_paused: set[str] = set()
                for s in surfaces.values():
                    m = s.monitor
                    was_cov = s.covered
                    s.covered = is_monitor_covered(ignore_set, m["x"], m["y"], m["physical_w"], m["physical_h"])
                    if events["session_locked"] or user_paused or s.covered:
                        new_paused.add(s.connector)
                    if was_cov and not s.covered:
                        # Monitor just uncovered: reset animation delta clock so nothing jumps!
                        s.renderer.reset_clock()
                        if s.deferred_frame is not None:
                            df = s.deferred_frame
                            s.deferred_frame = None
                            _apply_surface_frame(s, df)
                        else:
                            s.needs_present = True
                with paused_lock:
                    paused_monitors.clear()
                    paused_monitors.update(new_paused)
                _sync_audio_player()
            elif windowed:
                with paused_lock:
                    paused_monitors.clear()
                    if events["session_locked"] or user_paused:
                        paused_monitors.update(surfaces.keys())
                _sync_audio_player()

            if not windowed and (now_t - last_zguard_t) >= 2.0:
                last_zguard_t = now_t
                ensure_surfaces_below_defview([s.hwnd for s in surfaces.values()])

            any_animating = False
            any_active_video = False
            for s in surfaces.values():
                anim = s.renderer.is_animating()
                if anim:
                    any_animating = True
                if s.video_player is not None and not events["session_locked"] and (not s.covered or windowed) and not user_paused:
                    any_active_video = True
                if (s.needs_present or anim) and not events["session_locked"] and (not s.covered or windowed):
                    s.renderer.draw_frame(settings, state, video_muted=video_muted)
                    s.needs_present = False

            if inspect and (now_t - t0) >= 0.35:
                out_summary = {}
                for name, s in surfaces.items():
                    if s.renderer.v2_widgets:
                        first_w = next(iter(s.renderer.v2_widgets.values()))
                        rx, ry, rw, rh = first_w["rect_phys"]
                        s.renderer.cursor_x = rx + rw * 0.5
                        s.renderer.cursor_y = ry + rh * 0.5
                        s.renderer.cursor_tx = s.renderer.cursor_x
                        s.renderer.cursor_ty = s.renderer.cursor_y
                        first_w["hover_spring"].snap(0.7)
                    elif s.renderer.has_hud:
                        rhx, rhy, rhw, rhh = s.renderer.hud_rect
                        hs = min(rhw / DESIGN_W, rhh / DESIGN_H)
                        s.renderer.cursor_x = rhx + 120.0 * hs
                        s.renderer.cursor_y = rhy + 895.0 * hs
                        s.renderer.cursor_tx = s.renderer.cursor_x
                        s.renderer.cursor_ty = s.renderer.cursor_y
                        s.renderer.glass_hover_springs["btn_next"].snap(0.7)
                    png_path = cache / f"verify_{name}.png"
                    cap_ok = s.renderer.draw_frame(settings, state, video_muted=True, capture_path=png_path)
                    out_summary[name] = dict(
                        layout_mode=s.layout_mode,
                        v2_mode=bool(s.renderer.v2_mode),
                        scrim_max_alpha=round(float(s.renderer.last_scrim_max_alpha), 5),
                        widget_count=len(s.renderer.v2_widgets),
                        widget_ids=list(s.renderer.v2_widgets.keys()),
                        width=s.renderer.width,
                        height=s.renderer.height,
                        scale=s.renderer.scale,
                        hdr_active=s.renderer.hdr_active,
                        peak_nits=round(s.renderer.hdr_info["max_luminance_nits"], 1),
                        hud_rect_phys=list(s.renderer.hud_rect),
                        items=len(s.renderer.cur_frame["bundle"].get("items") or []) if s.renderer.cur_frame else 0,
                        screenshot_ok=cap_ok,
                        screenshot_path=str(png_path),
                    )
                col.atomic_write(cache / "verify_state.json", json.dumps(out_summary, ensure_ascii=False, indent=2) + "\n")
                # Record live Progman child Z-order snapshot for verification
                pm = u32.FindWindowW("Progman", None)
                zlist = []
                if pm:
                    ch = u32.GetWindow(pm, 5)  # GW_CHILD
                    idx_z = 0
                    while ch:
                        ex_s = u32.GetWindowLongPtrW(ch, -20)
                        zlist.append(dict(z=idx_z, hwnd=int(ch), cls=_class_name(ch), transparent=bool(ex_s & 0x00000020)))
                        ch = u32.GetWindow(ch, 2)  # GW_HWNDNEXT
                        idx_z += 1
                col.atomic_write(cache / "verify_zorder.json", json.dumps(zlist, indent=2) + "\n")
                break

            # Scope 1ms OS timer resolution strictly while a live video is actively playing
            if any_active_video and not hi_res_timer_on:
                try:
                    winmm_timer.timeBeginPeriod(1)
                    hi_res_timer_on = True
                except Exception:
                    pass
            elif not any_active_video and hi_res_timer_on:
                try:
                    winmm_timer.timeEndPeriod(1)
                except Exception:
                    pass
                hi_res_timer_on = False

            if not any_animating:
                # 2ms pacing during active 60fps video keeps VSync latency < 2ms with near-0% CPU!
                time.sleep(0.002 if any_active_video else 0.025)
    finally:
        if hi_res_timer_on:
            try:
                winmm_timer.timeEndPeriod(1)
            except Exception:
                pass
        _stop_audio_player()
        if v2_render_worker is not None:
            v2_render_worker.stop()
        if v2_scheduler is not None:
            v2_scheduler.shutdown()
        if applied_tb_style != "default":
            apply_taskbar_style("default")
        smtc.stop()
        for s in surfaces.values():
            s.close()
        if tray_added:
            shell32.Shell_NotifyIconW(2, ctypes.byref(nid))
        u32.DestroyWindow(ctrl_hwnd)
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="LuminaDesk — Multi-Monitor Apple Liquid Glass Desktop")
    p.add_argument("--windowed", action="store_true")
    p.add_argument("--inspect", action="store_true")
    p.add_argument("--no-bg-threads", action="store_true")
    p.add_argument("--config-dir", type=Path, default=None)
    p.add_argument("--cache", type=Path, default=None)
    args = p.parse_args()
    return run_app(
        windowed=args.windowed,
        inspect=args.inspect,
        no_bg_threads=args.no_bg_threads,
        config_dir=args.config_dir,
        cache_dir=args.cache,
    )


if __name__ == "__main__":
    raise SystemExit(main())
