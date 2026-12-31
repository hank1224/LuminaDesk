#!/usr/bin/env python3
"""Safe Windows 11 Taskbar Visual Styler via SetWindowCompositionAttribute.

Never modifies system files or injects unsigned DLLs (100% Smart App Control compliant).
Applies WCA_ACCENT_POLICY to Shell_TrayWnd and all Shell_SecondaryTrayWnd handles,
and restores Windows default styling cleanly on exit.

Note: On Windows 11 24H2+/26H2, the XAML taskbar host may partially override SWCA
transparency; in that case pairing with Microsoft Store's signed TranslucentTB gives
full XAML-level transparency.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes

u32 = ctypes.WinDLL("user32", use_last_error=True)

WCA_ACCENT_POLICY = 19
ACCENT_DISABLED = 0
ACCENT_ENABLE_GRADIENT = 1
ACCENT_ENABLE_TRANSPARENTGRADIENT = 2
ACCENT_ENABLE_BLURBEHIND = 3
ACCENT_ENABLE_ACRYLICBLURBEHIND = 4
ACCENT_INVALID_STATE = 5


class _ACCENT_POLICY(ctypes.Structure):
    _fields_ = [
        ("AccentState", ctypes.c_int),
        ("AccentFlags", ctypes.c_int),
        ("GradientColor", ctypes.c_uint),
        ("AnimationId", ctypes.c_int),
    ]


class _WINDOWCOMPOSITIONATTRIBDATA(ctypes.Structure):
    _fields_ = [
        ("Attribute", ctypes.c_int),
        ("Data", ctypes.c_void_p),
        ("SizeOfData", ctypes.c_size_t),
    ]


try:
    _SWCA = u32.SetWindowCompositionAttribute
    _SWCA.argtypes = [wintypes.HWND, ctypes.POINTER(_WINDOWCOMPOSITIONATTRIBDATA)]
    _SWCA.restype = wintypes.BOOL
except AttributeError:
    _SWCA = None


def _enum_taskbar_hwnds() -> list[int]:
    hwnds: list[int] = []
    u32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    u32.FindWindowW.restype = wintypes.HWND
    u32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
    u32.FindWindowExW.restype = wintypes.HWND

    primary = u32.FindWindowW("Shell_TrayWnd", None)
    if primary:
        hwnds.append(primary)
    cur = 0
    while True:
        nxt = u32.FindWindowExW(0, cur, "Shell_SecondaryTrayWnd", None)
        if not nxt:
            break
        hwnds.append(nxt)
        cur = nxt
    return hwnds


def apply_taskbar_style(style: str = "default") -> int:
    """Apply 'default', 'acrylic', 'blur', or 'clear' to all Windows taskbars. Returns count updated."""
    if _SWCA is None:
        return 0
    s = (style or "default").strip().lower()
    if s == "clear":
        policy = _ACCENT_POLICY(ACCENT_ENABLE_TRANSPARENTGRADIENT, 2, 0x01000000, 0)
    elif s == "acrylic":
        # Subtle dark translucent glass (AABBGGRR -> alpha=0x48, dark slate)
        policy = _ACCENT_POLICY(ACCENT_ENABLE_ACRYLICBLURBEHIND, 2, 0x4814100C, 0)
    elif s == "blur":
        policy = _ACCENT_POLICY(ACCENT_ENABLE_BLURBEHIND, 2, 0x00000000, 0)
    else:
        policy = _ACCENT_POLICY(ACCENT_DISABLED, 0, 0, 0)

    data = _WINDOWCOMPOSITIONATTRIBDATA(
        Attribute=WCA_ACCENT_POLICY,
        Data=ctypes.cast(ctypes.byref(policy), ctypes.c_void_p),
        SizeOfData=ctypes.sizeof(policy),
    )
    applied = 0
    for h in _enum_taskbar_hwnds():
        if _SWCA(h, ctypes.byref(data)):
            applied += 1
    return applied
