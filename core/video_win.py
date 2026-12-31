#!/usr/bin/env python3
"""LuminaDesk Native Windows Video Decoder & Live Loop Player.

Three-tier 100% Smart App Control safe GPU-first architecture:
1. Tier 1 (Primary, Zero-Copy GPU): Windows 11 native Media Foundation
   (`mfplat.dll` + `mfreadwrite.dll` + `IMFDXGIDeviceManager`) decoding 10-bit HLG/PQ
   straight into GPU VRAM `DXGI_FORMAT_P010` (or 8-bit `DXGI_FORMAT_NV12` for SDR)
   with zero CPU copy, zero CPU scaling, zero CPU tonemapping, and exact 100ns PTS pacing
   rendered by HLSL `PSVideoCard` (NVDEC / VCN / QuickSync vendor-agnostic!).
2. Tier 2 (Universal Fallback + Boomerang): FFmpeg `-hwaccel d3d11va` with bounded
   6-frame ring buffer + monotonic frame pacer (zero `-re` burst jitter) and canonical
   `docs/hdr-sdr-spec.md` HLG/PQ -> sRGB Hable tonemapping.
3. Tier 3 (Zero-Dependency Fallback): Software Media Foundation NV12 -> Pillow RGB.
"""
from __future__ import annotations

from collections import deque
import ctypes
from ctypes import wintypes
import logging
from pathlib import Path
import shutil
import subprocess
import threading
import time

from PIL import Image, ImageOps

LOG = logging.getLogger("luminadesk.video")

# ---------------------------------------------------------------------------
# Canonical HDR -> SDR Video Color Pipeline Constants (see docs/hdr-sdr-spec.md)
# ---------------------------------------------------------------------------
# Single source of truth shared by BOTH live video playback (video_win.py) and
# poster still extraction (photoframe_win.py) to prevent exposure/gamma drift:
# - HLG (arib-std-b67, iPhone Dolby Vision 8.4) and PQ (smpte2084) are decoded
#   to linear light at npl=130 cd/m^2, gamut-mapped BT.2020 -> BT.709,
#   tonemapped with Hable (desat=0 to prevent highlight washout), and encoded
#   directly to Windows desktop full-range sRGB (iec61966-2-1, m=gbr, r=pc).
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


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def _guid(s: str) -> GUID:
    s = s.strip("{}").replace("-", "")
    return GUID(
        int(s[0:8], 16),
        int(s[8:12], 16),
        int(s[12:16], 16),
        (ctypes.c_ubyte * 8)(*[int(s[16 + i * 2: 18 + i * 2], 16) for i in range(8)]),
    )


def _com_call(ptr: ctypes.c_void_p, idx: int, restype, argtypes, *args):
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0]
    fn_addr = ctypes.cast(vtbl, ctypes.POINTER(ctypes.c_void_p))[idx]
    fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(fn_addr)
    return fn(ptr, *args)


def _com_release(ptr: ctypes.c_void_p | None) -> None:
    if ptr and ptr.value:
        try:
            _com_call(ptr, 2, wintypes.ULONG, [])
        except Exception:
            pass
        ptr.value = None


# Media Foundation constants & GUIDs
MF_VERSION = 0x00020070
MF_SOURCE_READER_FIRST_VIDEO_STREAM = 0xFFFFFFFC
MF_SOURCE_READER_MEDIASOURCE = 0xFFFFFFFF

MF_SOURCE_READER_ENABLE_VIDEO_PROCESSING = _guid("FB394F3D-CCF1-42EE-BBB3-32B03C532428")
MF_SOURCE_READER_ENABLE_ADVANCED_VIDEO_PROCESSING = _guid("0F1DAACA-8150-454F-B223-E572C944C211")
MF_SOURCE_READER_D3D_MANAGER = _guid("EC822DA2-E1E9-4B29-A0D8-563C719F5269")
MF_READWRITE_ENABLE_HARDWARE_TRANSFORMS = _guid("A634A91C-822B-41B9-A494-4DE4643612B0")
MF_MT_MAJOR_TYPE = _guid("48EBA18E-F8C9-4687-BF11-0A74C9F96A8F")
MF_MT_SUBTYPE = _guid("F7E34C9A-42E8-4714-B74B-CB29D72C35E5")
MF_MT_FRAME_SIZE = _guid("1652C33D-D6B2-4012-B834-72030849A37D")
MF_MT_FRAME_RATE = _guid("C459A2E8-3D2C-4E44-B132-FEE5156C7BB0")
MF_MT_DEFAULT_STRIDE = _guid("644B4E48-1E02-4516-B0EB-C01CA9D49AC6")
MF_MT_VIDEO_ROTATION = _guid("C380465D-2271-428C-9B83-ECEA3B4A85C1")
MF_MT_VIDEO_NOMINAL_RANGE = _guid("C21B8EE5-B956-4071-8DAF-325EDF5CAB11")
MF_MT_MINIMUM_DISPLAY_APERTURE = _guid("D7388766-18FE-48C6-A177-EE894867C8C4")
MF_PD_DURATION = _guid("6C990D33-BB8E-477A-8598-0D5D96FCD888")

MFMediaType_Video = _guid("73646976-0000-0010-8000-00AA00389B71")
MFVideoFormat_NV12 = _guid("3231564E-0000-0010-8000-00AA00389B71")
MFVideoFormat_P010 = _guid("30313050-0000-0010-8000-00AA00389B71")
IID_IMFDXGIBuffer = _guid("E7174CFA-1C9E-48B1-8866-626226BFC258")
IID_ID3D11Texture2D = _guid("6F15AAF2-D208-4E89-9AB4-489535D34F9C")

DXGI_FORMAT_NV12 = 103
DXGI_FORMAT_P010 = 104
DXGI_FORMAT_R8_UNORM = 61
DXGI_FORMAT_R8G8_UNORM = 49
DXGI_FORMAT_R16_UNORM = 56
DXGI_FORMAT_R16G16_UNORM = 35
D3D11_SRV_DIMENSION_TEXTURE2D = 4


class _DXGI_SAMPLE_DESC(ctypes.Structure):
    _fields_ = [("Count", ctypes.c_uint), ("Quality", ctypes.c_uint)]


class _D3D11_TEXTURE2D_DESC(ctypes.Structure):
    _fields_ = [
        ("Width", ctypes.c_uint),
        ("Height", ctypes.c_uint),
        ("MipLevels", ctypes.c_uint),
        ("ArraySize", ctypes.c_uint),
        ("Format", ctypes.c_uint),
        ("SampleDesc", _DXGI_SAMPLE_DESC),
        ("Usage", ctypes.c_uint),
        ("BindFlags", ctypes.c_uint),
        ("CPUAccessFlags", ctypes.c_uint),
        ("MiscFlags", ctypes.c_uint),
    ]


class _D3D11_TEX2D_SRV(ctypes.Structure):
    _fields_ = [("MostDetailedMip", ctypes.c_uint), ("MipLevels", ctypes.c_uint)]


class _D3D11_SHADER_RESOURCE_VIEW_DESC(ctypes.Structure):
    _fields_ = [
        ("Format", ctypes.c_uint),
        ("ViewDimension", ctypes.c_uint),
        ("Texture2D", _D3D11_TEX2D_SRV),
        ("pad", ctypes.c_uint * 2),
    ]


def compute_video_cover_uv_bounds(
    active_w: int,
    active_h: int,
    rotation: int,
    target_w: int,
    target_h: int,
) -> tuple[float, float, float, float]:
    """Compute display-space aspect-fill (center-crop) UV bounds (u0, v0, u1, v1) in [0..1]."""
    aw = max(1, int(active_w))
    ah = max(1, int(active_h))
    tw = max(1, int(target_w))
    th = max(1, int(target_h))
    rot = int(rotation) % 360
    disp_w, disp_h = (ah, aw) if rot in (90, 270) else (aw, ah)
    src_ar = disp_w / float(disp_h)
    dst_ar = tw / float(th)
    if src_ar > dst_ar:
        vis_u = dst_ar / src_ar
        u0 = (1.0 - vis_u) * 0.5
        return (u0, 0.0, 1.0 - u0, 1.0)
    vis_v = src_ar / dst_ar
    v0 = (1.0 - vis_v) * 0.5
    return (0.0, v0, 1.0, 1.0 - v0)


def transfer_to_shader_mode(transfer: str | None) -> int:
    """Map FFprobe/video color_transfer string to PSVideoCard transfer_mode (0=SDR, 1=HLG, 2=PQ)."""
    tr = str(transfer or "").strip().lower()
    if tr == "arib-std-b67":
        return 1
    if tr == "smpte2084":
        return 2
    return 0

_MF_INIT_LOCK = threading.Lock()
_MF_STARTED = False


def _ensure_mf() -> tuple[ctypes.WinDLL, ctypes.WinDLL]:
    global _MF_STARTED
    ole32 = ctypes.WinDLL("ole32")
    mfplat = ctypes.WinDLL("mfplat")
    mfrw = ctypes.WinDLL("mfreadwrite")
    ole32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
    with _MF_INIT_LOCK:
        if not _MF_STARTED:
            mfplat.MFStartup.argtypes = [wintypes.DWORD, wintypes.DWORD]
            mfplat.MFStartup.restype = ctypes.c_long
            hr = mfplat.MFStartup(MF_VERSION, 0)
            if hr != 0:
                raise RuntimeError(f"MFStartup failed: 0x{hr & 0xFFFFFFFF:08X}")
            _MF_STARTED = True
    mfplat.MFCreateAttributes.argtypes = [ctypes.POINTER(ctypes.c_void_p), wintypes.UINT]
    mfplat.MFCreateAttributes.restype = ctypes.c_long
    mfplat.MFCreateMediaType.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
    mfplat.MFCreateMediaType.restype = ctypes.c_long
    mfrw.MFCreateSourceReaderFromURL.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    mfrw.MFCreateSourceReaderFromURL.restype = ctypes.c_long
    return mfplat, mfrw


class PROPVARIANT(ctypes.Structure):
    _fields_ = [
        ("vt", wintypes.WORD),
        ("wReserved1", wintypes.WORD),
        ("wReserved2", wintypes.WORD),
        ("wReserved3", wintypes.WORD),
        ("val", ctypes.c_int64),
        ("pad", ctypes.c_int64),
    ]


def _nv12_to_rgb(raw: bytes, width: int, height: int, stride: int) -> Image.Image:
    """Fast pure-Pillow C conversion from NV12 (Y + interleaved UV) to RGB."""
    stride = max(width, abs(stride))
    # Media Foundation aligns NV12 vertical height to 16px multiples inside contiguous buffer
    y_plane_h = height
    if len(raw) >= stride * ((height + 15) & ~15) * 3 // 2:
        aligned_h = (height + 15) & ~15
        if len(raw) == stride * aligned_h * 3 // 2:
            y_plane_h = aligned_h

    y_size = stride * y_plane_h
    uv_h = height // 2
    if len(raw) < y_size + stride * uv_h:
        y_plane_h = height
        y_size = stride * height
    if len(raw) < y_size + stride * uv_h:
        raise ValueError(f"NV12 buffer too small: {len(raw)} for {width}x{height} stride={stride}")

    y_img = Image.frombytes("L", (width, height), raw[: stride * height], "raw", "L", stride, 1)
    uv_bytes = raw[y_size: y_size + stride * uv_h]
    # Extract U and V planes from interleaved UV rows via slice (runs in C!)
    if stride == width:
        u_raw = uv_bytes[0::2]
        v_raw = uv_bytes[1::2]
        u_img = Image.frombytes("L", (width // 2, uv_h), u_raw)
        v_img = Image.frombytes("L", (width // 2, uv_h), v_raw)
    else:
        u_chunks = bytearray((width // 2) * uv_h)
        v_chunks = bytearray((width // 2) * uv_h)
        hw = width // 2
        for row in range(uv_h):
            off = row * stride
            row_b = uv_bytes[off: off + width]
            u_chunks[row * hw: (row + 1) * hw] = row_b[0::2]
            v_chunks[row * hw: (row + 1) * hw] = row_b[1::2]
        u_img = Image.frombytes("L", (hw, uv_h), bytes(u_chunks))
        v_img = Image.frombytes("L", (hw, uv_h), bytes(v_chunks))

    u_full = u_img.resize((width, height), Image.Resampling.BILINEAR)
    v_full = v_img.resize((width, height), Image.Resampling.BILINEAR)
    return Image.merge("YCbCr", (y_img, u_full, v_full)).convert("RGB")


def _apply_rotation(img: Image.Image, rotation: int) -> Image.Image:
    r = int(rotation) % 360
    if r == 90:
        return img.transpose(Image.Transpose.ROTATE_270)
    if r == 180:
        return img.transpose(Image.Transpose.ROTATE_180)
    if r == 270:
        return img.transpose(Image.Transpose.ROTATE_90)
    return img


class MFVideoReader:
    """Windows 11 Media Foundation IMFSourceReader wrapper for NV12 decoding."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.sr = ctypes.c_void_p()
        self.width = 0
        self.height = 0
        self.stride = 0
        self.fps = 30.0
        self.duration = 0.0
        self.rotation = 0

        mfplat, mfrw = _ensure_mf()
        attrs = ctypes.c_void_p()
        mfplat.MFCreateAttributes(ctypes.byref(attrs), 2)
        try:
            _com_call(attrs, 21, ctypes.c_long, [ctypes.POINTER(GUID), wintypes.UINT], ctypes.byref(MF_SOURCE_READER_ENABLE_VIDEO_PROCESSING), 1)
            hr = mfrw.MFCreateSourceReaderFromURL(str(self.path), attrs, ctypes.byref(self.sr))
            if hr != 0 or not self.sr.value:
                raise RuntimeError(f"MFCreateSourceReaderFromURL failed: 0x{hr & 0xFFFFFFFF:08X}")
        finally:
            _com_release(attrs)

        # Configure NV12 output media type
        mt = ctypes.c_void_p()
        mfplat.MFCreateMediaType(ctypes.byref(mt))
        try:
            _com_call(mt, 24, ctypes.c_long, [ctypes.POINTER(GUID), ctypes.POINTER(GUID)], ctypes.byref(MF_MT_MAJOR_TYPE), ctypes.byref(MFMediaType_Video))
            _com_call(mt, 24, ctypes.c_long, [ctypes.POINTER(GUID), ctypes.POINTER(GUID)], ctypes.byref(MF_MT_SUBTYPE), ctypes.byref(MFVideoFormat_NV12))
            hr2 = _com_call(self.sr, 7, ctypes.c_long, [wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p], MF_SOURCE_READER_FIRST_VIDEO_STREAM, None, mt)
            if hr2 != 0:
                self.close()
                raise RuntimeError(f"MF SetCurrentMediaType(NV12) failed: 0x{hr2 & 0xFFFFFFFF:08X}")
        finally:
            _com_release(mt)

        self._read_stream_metadata()

    def _read_stream_metadata(self) -> None:
        cur_mt = ctypes.c_void_p()
        if _com_call(self.sr, 6, ctypes.c_long, [wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)], MF_SOURCE_READER_FIRST_VIDEO_STREAM, ctypes.byref(cur_mt)) == 0 and cur_mt.value:
            try:
                fs = ctypes.c_uint64(0)
                if _com_call(cur_mt, 8, ctypes.c_long, [ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_uint64)], ctypes.byref(MF_MT_FRAME_SIZE), ctypes.byref(fs)) == 0:
                    self.width = int(fs.value >> 32)
                    self.height = int(fs.value & 0xFFFFFFFF)
                fr = ctypes.c_uint64(0)
                if _com_call(cur_mt, 8, ctypes.c_long, [ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_uint64)], ctypes.byref(MF_MT_FRAME_RATE), ctypes.byref(fr)) == 0:
                    num = fr.value >> 32
                    den = fr.value & 0xFFFFFFFF
                    if den > 0 and num > 0:
                        self.fps = float(num) / float(den)
                st = wintypes.UINT(0)
                if _com_call(cur_mt, 7, ctypes.c_long, [ctypes.POINTER(GUID), ctypes.POINTER(wintypes.UINT)], ctypes.byref(MF_MT_DEFAULT_STRIDE), ctypes.byref(st)) == 0:
                    s_signed = ctypes.c_int32(st.value).value
                    self.stride = abs(s_signed) if s_signed != 0 else self.width
                else:
                    self.stride = self.width
                rot = wintypes.UINT(0)
                if _com_call(cur_mt, 7, ctypes.c_long, [ctypes.POINTER(GUID), ctypes.POINTER(wintypes.UINT)], ctypes.byref(MF_MT_VIDEO_ROTATION), ctypes.byref(rot)) == 0:
                    self.rotation = int(rot.value) % 360
            finally:
                _com_release(cur_mt)

        # Duration via GetPresentationAttribute (vtable index 12)
        pv = PROPVARIANT()
        if _com_call(self.sr, 12, ctypes.c_long, [wintypes.DWORD, ctypes.POINTER(GUID), ctypes.POINTER(PROPVARIANT)], MF_SOURCE_READER_MEDIASOURCE, ctypes.byref(MF_PD_DURATION), ctypes.byref(pv)) == 0:
            if pv.val > 0:
                self.duration = pv.val / 10_000_000.0

    def seek_seconds(self, sec: float) -> None:
        if not self.sr.value:
            return
        pv = PROPVARIANT()
        pv.vt = 20  # VT_I8
        pv.val = max(0, int(sec * 10_000_000))
        empty_guid = GUID(0, 0, 0, (ctypes.c_ubyte * 8)())
        _com_call(self.sr, 8, ctypes.c_long, [ctypes.POINTER(GUID), ctypes.POINTER(PROPVARIANT)], ctypes.byref(empty_guid), ctypes.byref(pv))

    def read_frame(self) -> tuple[Image.Image | None, bool]:
        """Returns (RGB PIL Image or None, is_eof)."""
        if not self.sr.value:
            return None, True
        for _ in range(6):
            si = wintypes.DWORD(0)
            fl = wintypes.DWORD(0)
            ts = ctypes.c_int64(0)
            smp = ctypes.c_void_p()
            hr = _com_call(
                self.sr, 9, ctypes.c_long,
                [wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(ctypes.c_int64), ctypes.POINTER(ctypes.c_void_p)],
                MF_SOURCE_READER_FIRST_VIDEO_STREAM, 0, ctypes.byref(si), ctypes.byref(fl), ctypes.byref(ts), ctypes.byref(smp),
            )
            if hr != 0:
                return None, True
            if fl.value & 0x2:  # MF_SOURCE_READERF_ENDOFSTREAM
                _com_release(smp)
                return None, True
            if fl.value & 0x10:  # MF_SOURCE_READERF_CURRENTMEDIATYPECHANGED
                self._read_stream_metadata()
            if not smp.value:
                continue
            try:
                buf = ctypes.c_void_p()
                if _com_call(smp, 41, ctypes.c_long, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(buf)) != 0 or not buf.value:
                    continue
                try:
                    ptr = ctypes.c_void_p()
                    mlen = wintypes.DWORD(0)
                    clen = wintypes.DWORD(0)
                    if _com_call(buf, 3, ctypes.c_long, [ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD)], ctypes.byref(ptr), ctypes.byref(mlen), ctypes.byref(clen)) != 0:
                        continue
                    try:
                        raw = ctypes.string_at(ptr.value, clen.value)
                    finally:
                        _com_call(buf, 4, ctypes.c_long, [])
                finally:
                    _com_release(buf)
                img = _nv12_to_rgb(raw, self.width, self.height, self.stride)
                if self.rotation:
                    img = _apply_rotation(img, self.rotation)
                return img, False
            finally:
                _com_release(smp)
        return None, False

    def close(self) -> None:
        _com_release(self.sr)


def probe_video_mf(path: Path) -> dict:
    info = dict(
        duration=0.0, width=0, height=0, fps=0.0, transfer="",
        creation_time="", iso6709="", model="", rotation=0,
    )
    reader = MFVideoReader(path)
    try:
        info["width"] = reader.width
        info["height"] = reader.height
        info["fps"] = reader.fps
        info["duration"] = reader.duration
        info["rotation"] = reader.rotation
    finally:
        reader.close()
    return info


def extract_video_frame_mf(path: Path, vinfo: dict | None = None) -> Image.Image:
    reader = MFVideoReader(path)
    try:
        dur = reader.duration or (vinfo.get("duration") if vinfo else 0.0) or 0.0
        if dur > 1.2:
            reader.seek_seconds(min(dur * 0.18, 3.0))
        img, _ = reader.read_frame()
        if img is None:
            reader.seek_seconds(0.0)
            img, _ = reader.read_frame()
        if img is None:
            raise RuntimeError(f"MF failed to decode frame from {path.name}")
        return img
    finally:
        reader.close()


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


class D3D11ZeroCopyVideoPlayer:
    """Tier 1 Zero-Copy GPU Video Decoder (Windows 11 Media Foundation + D3D11 P010/NV12).

    Decodes 10-bit HLG/PQ directly into GPU VRAM `DXGI_FORMAT_P010` (or 8-bit `DXGI_FORMAT_NV12`
    for SDR) on the monitor's own D3D11 device via `IMFDXGIDeviceManager`.
    - Zero FFmpeg subprocess, zero CPU copy, zero CPU scaling, zero CPU tonemapping.
    - Vendor-agnostic D3D11 Video API (works on NVIDIA NVDEC, AMD VCN, and Intel QuickSync).
    - Double-buffered VRAM textures + exact 100ns MF PTS monotonic clock for tear-free,
      jitter-free 60fps playback with Apple 0.5s end fade cushion.
    """

    def __init__(
        self,
        path: Path,
        d3d_device: ctypes.c_void_p,
        d3d_ctx: ctypes.c_void_p,
        dxgi_mgr: ctypes.c_void_p,
        transfer: str = "",
        duration: float = 0.0,
        src_fps: float = 0.0,
    ):
        self.path = Path(path)
        self._dev = d3d_device
        self._ctx = d3d_ctx
        self._dxgi_mgr = dxgi_mgr
        self.transfer = str(transfer or "").lower()
        self.transfer_mode = transfer_to_shader_mode(self.transfer)
        self.duration = max(0.0, float(duration or 0.0))
        self.src_fps = max(0.0, float(src_fps or 0.0))
        self.started_at = time.monotonic()

        self.active_w = 0
        self.active_h = 0
        self.tex_w = 0
        self.tex_h = 0
        self.rotation = 0
        self.fps = self.src_fps if self.src_fps >= 12.0 else 30.0
        self.is_p010 = is_hdr_transfer(self.transfer)
        self.is_full_range = False
        self.boomerang = False

        self._sr = ctypes.c_void_p()
        self._slots: list[dict] = []
        self._front = 0
        self._frame_seq = 0
        self._last_polled_seq = -1
        self._loop_elapsed = 0.0
        self._paused = False
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._closed = False

        try:
            self._open_and_prime_first_frame()
        except Exception:
            self._cleanup_resources()
            raise

        self._thread = threading.Thread(
            target=self._run,
            daemon=True,
            name=f"luminadesk-gpuvid-{self.path.stem[:12]}",
        )
        self._thread.start()

    def _open_and_prime_first_frame(self) -> None:
        mfplat, mfrw = _ensure_mf()
        attrs = ctypes.c_void_p()
        mfplat.MFCreateAttributes(ctypes.byref(attrs), 4)
        try:
            _com_call(
                attrs, 27, ctypes.c_long,
                [ctypes.POINTER(GUID), ctypes.c_void_p],
                ctypes.byref(MF_SOURCE_READER_D3D_MANAGER), self._dxgi_mgr,
            )
            _com_call(
                attrs, 21, ctypes.c_long,
                [ctypes.POINTER(GUID), wintypes.UINT],
                ctypes.byref(MF_READWRITE_ENABLE_HARDWARE_TRANSFORMS), 1,
            )
            hr = mfrw.MFCreateSourceReaderFromURL(str(self.path), attrs, ctypes.byref(self._sr))
            if hr != 0 or not self._sr.value:
                raise RuntimeError(f"ZeroCopy MFCreateSourceReaderFromURL failed: 0x{hr & 0xFFFFFFFF:08X}")
        finally:
            _com_release(attrs)

        # Prefer native 10-bit P010 for HDR streams and 8-bit NV12 for SDR streams
        candidates = (
            [(True, MFVideoFormat_P010), (False, MFVideoFormat_NV12)]
            if self.is_p010
            else [(False, MFVideoFormat_NV12)]
        )
        configured = False
        for want_p010, subtype_guid in candidates:
            mt = ctypes.c_void_p()
            mfplat.MFCreateMediaType(ctypes.byref(mt))
            try:
                _com_call(mt, 24, ctypes.c_long, [ctypes.POINTER(GUID), ctypes.POINTER(GUID)], ctypes.byref(MF_MT_MAJOR_TYPE), ctypes.byref(MFMediaType_Video))
                _com_call(mt, 24, ctypes.c_long, [ctypes.POINTER(GUID), ctypes.POINTER(GUID)], ctypes.byref(MF_MT_SUBTYPE), ctypes.byref(subtype_guid))
                if _com_call(self._sr, 7, ctypes.c_long, [wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p], MF_SOURCE_READER_FIRST_VIDEO_STREAM, None, mt) == 0:
                    self.is_p010 = want_p010
                    configured = True
                    break
            finally:
                _com_release(mt)
        if not configured:
            raise RuntimeError(f"ZeroCopy SetCurrentMediaType failed for {self.path.name}")

        self._read_stream_metadata()

        # Synchronously decode & verify first GPU DXGI texture frame so unsupported codecs fail fast
        ok, pts_sec, eof = self._decode_into_slot(0)
        if not ok or eof:
            raise RuntimeError(f"ZeroCopy GPU prime frame failed for {self.path.name}")
        self._first_pts = pts_sec
        self._front = 0
        self._frame_seq = 1
        LOG.info(
            "Tier-1 Zero-Copy GPU video active: %s (%dx%d active, %dx%d tex, %s, rot=%d, %.1ffps, tr=%s)",
            self.path.name, self.active_w, self.active_h, self.tex_w, self.tex_h,
            "P010" if self.is_p010 else "NV12", self.rotation, self.fps, self.transfer or "sdr",
        )

    def _read_stream_metadata(self) -> None:
        cur_mt = ctypes.c_void_p()
        if _com_call(self._sr, 6, ctypes.c_long, [wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)], MF_SOURCE_READER_FIRST_VIDEO_STREAM, ctypes.byref(cur_mt)) == 0 and cur_mt.value:
            try:
                fs = ctypes.c_uint64(0)
                if _com_call(cur_mt, 8, ctypes.c_long, [ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_uint64)], ctypes.byref(MF_MT_FRAME_SIZE), ctypes.byref(fs)) == 0:
                    self.active_w = int(fs.value >> 32)
                    self.active_h = int(fs.value & 0xFFFFFFFF)
                # Trim HEVC 16px macroblock padding (e.g. 1920x1088 -> 1920x1080) via MFVideoArea blob
                ap_buf = (ctypes.c_ubyte * 16)()
                ap_sz = wintypes.UINT(0)
                # IMFAttributes::GetBlob is vtable slot 14
                if _com_call(
                    cur_mt, 14, ctypes.c_long,
                    [ctypes.POINTER(GUID), ctypes.c_void_p, wintypes.UINT, ctypes.POINTER(wintypes.UINT)],
                    ctypes.byref(MF_MT_MINIMUM_DISPLAY_APERTURE), ap_buf, 16, ctypes.byref(ap_sz),
                ) == 0 and ap_sz.value == 16:
                    import struct as _struct
                    _ox_f, _ox_v, _oy_f, _oy_v, ap_w, ap_h = _struct.unpack("<hh hh ii", bytes(ap_buf))
                    if 16 <= ap_w <= (self.active_w or 16384) and 16 <= ap_h <= (self.active_h or 16384):
                        self.active_w = int(ap_w)
                        self.active_h = int(ap_h)
                fr = ctypes.c_uint64(0)
                if _com_call(cur_mt, 8, ctypes.c_long, [ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_uint64)], ctypes.byref(MF_MT_FRAME_RATE), ctypes.byref(fr)) == 0:
                    num = fr.value >> 32
                    den = fr.value & 0xFFFFFFFF
                    if den > 0 and num > 0:
                        self.fps = max(12.0, min(60.0, float(num) / float(den)))
                rot = wintypes.UINT(0)
                if _com_call(cur_mt, 7, ctypes.c_long, [ctypes.POINTER(GUID), ctypes.POINTER(wintypes.UINT)], ctypes.byref(MF_MT_VIDEO_ROTATION), ctypes.byref(rot)) == 0:
                    self.rotation = int(rot.value) % 360
                nr = wintypes.UINT(0)
                if _com_call(cur_mt, 7, ctypes.c_long, [ctypes.POINTER(GUID), ctypes.POINTER(wintypes.UINT)], ctypes.byref(MF_MT_VIDEO_NOMINAL_RANGE), ctypes.byref(nr)) == 0:
                    # MFNominalRange_0_255 = 1, MFNominalRange_16_235 = 2
                    self.is_full_range = (int(nr.value) == 1)
            finally:
                _com_release(cur_mt)
        if self.duration <= 0.0:
            pv = PROPVARIANT()
            if _com_call(self._sr, 12, ctypes.c_long, [wintypes.DWORD, ctypes.POINTER(GUID), ctypes.POINTER(PROPVARIANT)], MF_SOURCE_READER_MEDIASOURCE, ctypes.byref(MF_PD_DURATION), ctypes.byref(pv)) == 0:
                if pv.val > 0:
                    self.duration = pv.val / 10_000_000.0

    def _ensure_vram_slots(self, tex_w: int, tex_h: int, dxgi_fmt: int) -> None:
        if self._slots and self.tex_w == tex_w and self.tex_h == tex_h and self._slots[0]["fmt"] == dxgi_fmt:
            return
        self._release_vram_slots()
        is_p010 = (dxgi_fmt == DXGI_FORMAT_P010)
        y_fmt = DXGI_FORMAT_R16_UNORM if is_p010 else DXGI_FORMAT_R8_UNORM
        uv_fmt = DXGI_FORMAT_R16G16_UNORM if is_p010 else DXGI_FORMAT_R8G8_UNORM
        ddesc = _D3D11_TEXTURE2D_DESC(
            Width=tex_w, Height=tex_h, MipLevels=1, ArraySize=1, Format=dxgi_fmt,
            SampleDesc=_DXGI_SAMPLE_DESC(1, 0), Usage=0, BindFlags=0x8,  # DEFAULT | SHADER_RESOURCE
        )
        yd = _D3D11_SHADER_RESOURCE_VIEW_DESC(Format=y_fmt, ViewDimension=D3D11_SRV_DIMENSION_TEXTURE2D, Texture2D=_D3D11_TEX2D_SRV(0, 1))
        uvd = _D3D11_SHADER_RESOURCE_VIEW_DESC(Format=uv_fmt, ViewDimension=D3D11_SRV_DIMENSION_TEXTURE2D, Texture2D=_D3D11_TEX2D_SRV(0, 1))
        slots: list[dict] = []
        for _ in range(2):
            tex = ctypes.c_void_p()
            y_srv = ctypes.c_void_p()
            uv_srv = ctypes.c_void_p()
            hr0 = _com_call(self._dev, 5, ctypes.c_long, [ctypes.POINTER(_D3D11_TEXTURE2D_DESC), ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(ddesc), None, ctypes.byref(tex))
            if hr0 != 0 or not tex.value:
                raise RuntimeError(f"CreateTexture2D(video) failed: 0x{hr0 & 0xFFFFFFFF:08X}")
            hr1 = _com_call(self._dev, 7, ctypes.c_long, [ctypes.c_void_p, ctypes.POINTER(_D3D11_SHADER_RESOURCE_VIEW_DESC), ctypes.POINTER(ctypes.c_void_p)], tex, ctypes.byref(yd), ctypes.byref(y_srv))
            hr2 = _com_call(self._dev, 7, ctypes.c_long, [ctypes.c_void_p, ctypes.POINTER(_D3D11_SHADER_RESOURCE_VIEW_DESC), ctypes.POINTER(ctypes.c_void_p)], tex, ctypes.byref(uvd), ctypes.byref(uv_srv))
            if hr1 != 0 or hr2 != 0:
                _com_release(uv_srv)
                _com_release(y_srv)
                _com_release(tex)
                raise RuntimeError(f"CreateSRV(video) failed: y=0x{hr1 & 0xFFFFFFFF:08X} uv=0x{hr2 & 0xFFFFFFFF:08X}")
            slots.append(dict(tex=tex, y_srv=y_srv, uv_srv=uv_srv, fmt=dxgi_fmt))
        self._slots = slots
        self.tex_w = tex_w
        self.tex_h = tex_h
        self.is_p010 = is_p010
        if self.active_w <= 0 or self.active_w > tex_w:
            self.active_w = tex_w
        if self.active_h <= 0 or self.active_h > tex_h:
            self.active_h = tex_h

    def _release_vram_slots(self) -> None:
        for sl in self._slots:
            _com_release(sl.get("uv_srv"))
            _com_release(sl.get("y_srv"))
            _com_release(sl.get("tex"))
        self._slots = []

    def _seek_start(self) -> None:
        if not self._sr.value:
            return
        pv = PROPVARIANT()
        pv.vt = 20  # VT_I8
        pv.val = 0
        empty_guid = GUID(0, 0, 0, (ctypes.c_ubyte * 8)())
        _com_call(self._sr, 8, ctypes.c_long, [ctypes.POINTER(GUID), ctypes.POINTER(PROPVARIANT)], ctypes.byref(empty_guid), ctypes.byref(pv))

    def _decode_into_slot(self, slot_idx: int) -> tuple[bool, float, bool]:
        """Read next sample from MF hardware decoder and CopySubresourceRegion into VRAM slot."""
        if not self._sr.value:
            return False, 0.0, True
        for _ in range(8):
            si = wintypes.DWORD(0)
            fl = wintypes.DWORD(0)
            ts = ctypes.c_int64(0)
            smp = ctypes.c_void_p()
            hr = _com_call(
                self._sr, 9, ctypes.c_long,
                [wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(ctypes.c_int64), ctypes.POINTER(ctypes.c_void_p)],
                MF_SOURCE_READER_FIRST_VIDEO_STREAM, 0, ctypes.byref(si), ctypes.byref(fl), ctypes.byref(ts), ctypes.byref(smp),
            )
            if hr != 0:
                return False, 0.0, True
            if fl.value & 0x2:  # MF_SOURCE_READERF_ENDOFSTREAM
                _com_release(smp)
                return False, 0.0, True
            if fl.value & 0x10:  # MF_SOURCE_READERF_CURRENTMEDIATYPECHANGED
                self._read_stream_metadata()
            if not smp.value:
                continue
            try:
                buf = ctypes.c_void_p()
                if _com_call(smp, 41, ctypes.c_long, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(buf)) != 0 or not buf.value:
                    continue
                try:
                    dbuf = ctypes.c_void_p()
                    if _com_call(buf, 0, ctypes.c_long, [ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(IID_IMFDXGIBuffer), ctypes.byref(dbuf)) != 0 or not dbuf.value:
                        return False, 0.0, False
                    try:
                        src_tex = ctypes.c_void_p()
                        sub_idx = wintypes.UINT(0)
                        if _com_call(dbuf, 3, ctypes.c_long, [ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(IID_ID3D11Texture2D), ctypes.byref(src_tex)) != 0 or not src_tex.value:
                            return False, 0.0, False
                        try:
                            _com_call(dbuf, 4, ctypes.c_long, [ctypes.POINTER(wintypes.UINT)], ctypes.byref(sub_idx))
                            sdesc = _D3D11_TEXTURE2D_DESC()
                            _com_call(src_tex, 10, None, [ctypes.POINTER(_D3D11_TEXTURE2D_DESC)], ctypes.byref(sdesc))
                            if sdesc.Format not in (DXGI_FORMAT_P010, DXGI_FORMAT_NV12):
                                return False, 0.0, False
                            with self._lock:
                                self._ensure_vram_slots(int(sdesc.Width), int(sdesc.Height), int(sdesc.Format))
                                dst_tex = self._slots[slot_idx]["tex"]
                                # GPU-to-GPU VRAM copy (~0.02 ms, zero CPU/PCIe traffic!)
                                _com_call(
                                    self._ctx, 46, None,
                                    [ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p],
                                    dst_tex, 0, 0, 0, 0, src_tex, sub_idx.value, None,
                                )
                            return True, max(0.0, ts.value / 10_000_000.0), False
                        finally:
                            _com_release(src_tex)
                    finally:
                        _com_release(dbuf)
                finally:
                    _com_release(buf)
            finally:
                _com_release(smp)
        return False, 0.0, False

    def _run(self) -> None:
        try:
            ole32 = ctypes.WinDLL("ole32")
            ole32.CoInitializeEx(None, 2)
        except Exception:
            pass
        frame_dt = 1.0 / max(12.0, min(60.0, self.fps))
        loop_t0 = time.perf_counter()
        first_pts = getattr(self, "_first_pts", 0.0)
        prev_rel = 0.0
        loop_idx = 0
        try:
            while not self._stop.is_set():
                if self._paused:
                    pause_t0 = time.perf_counter()
                    while self._paused and not self._stop.is_set():
                        self._stop.wait(0.06)
                    # Shift clock cleanly by exact paused duration so playback never jumps
                    loop_t0 += (time.perf_counter() - pause_t0)
                    continue

                back_idx = 1 - self._front
                ok, pts_sec, eof = self._decode_into_slot(back_idx)
                if eof:
                    self._seek_start()
                    loop_idx += 1
                    ok, pts_sec, eof2 = self._decode_into_slot(back_idx)
                    if not ok or eof2:
                        break
                    first_pts = pts_sec
                    prev_rel = 0.0
                    loop_t0 = time.perf_counter()
                    with self._lock:
                        self._front = back_idx
                        self._frame_seq += 1
                        self._loop_elapsed = loop_idx * max(self.duration, 0.01)
                    continue
                if not ok:
                    self._stop.wait(0.01)
                    continue

                rel_pts = pts_sec - first_pts
                if rel_pts <= prev_rel + 0.001 or rel_pts > prev_rel + 1.0:
                    rel_pts = prev_rel + frame_dt
                prev_rel = rel_pts

                due_t = loop_t0 + rel_pts
                while not self._stop.is_set() and not self._paused:
                    rem = due_t - time.perf_counter()
                    if rem <= 0.0008:
                        break
                    self._stop.wait(min(rem - 0.0005, 0.015) if rem > 0.002 else 0.0005)
                if self._stop.is_set():
                    break
                # If we fell behind by > 120ms (e.g. system wake), re-anchor smoothly
                if time.perf_counter() - due_t > 0.12:
                    loop_t0 = time.perf_counter() - rel_pts

                with self._lock:
                    self._front = back_idx
                    self._frame_seq += 1
                    self._loop_elapsed = loop_idx * max(self.duration, rel_pts) + rel_pts
        except Exception as err:
            LOG.warning("Zero-copy GPU video loop ended for %s: %s", self.path.name, err)
        finally:
            self._cleanup_resources()

    def set_paused(self, paused: bool) -> None:
        self._paused = bool(paused)

    def get_loop_brightness(self) -> float:
        if self.duration <= 0.0:
            return 1.0
        return compute_video_loop_dim(self._loop_elapsed, self.duration)

    def pop_frame(self) -> bytes | None:
        # Zero-copy GPU player delivers SRVs directly via poll_gpu_frame()
        return None

    def poll_gpu_frame(self) -> tuple[dict | None, bool]:
        """Return (gpu_binding_dict_or_None, has_new_frame) with zero CPU byte copies."""
        with self._lock:
            if not self._slots or self._closed:
                return None, False
            sl = self._slots[self._front]
            seq = self._frame_seq
            is_new = (seq != self._last_polled_seq)
            self._last_polled_seq = seq
            return dict(
                y_srv=sl["y_srv"],
                uv_srv=sl["uv_srv"],
                tex_w=self.tex_w,
                tex_h=self.tex_h,
                active_w=self.active_w,
                active_h=self.active_h,
                rotation=self.rotation,
                transfer_mode=self.transfer_mode,
                is_full_range=self.is_full_range,
                is_p010=self.is_p010,
                frame_seq=seq,
            ), is_new

    def _cleanup_resources(self) -> None:
        with self._lock:
            self._closed = True
            self._release_vram_slots()
        _com_release(self._sr)

    def stop(self) -> None:
        self._stop.set()
        if hasattr(self, "_thread") and self._thread.is_alive():
            self._thread.join(timeout=0.5)
        self._cleanup_resources()


class AsyncVideoPlayer:
    """Tier 2 Smooth Ring-Buffered Video Decoder outputting exact card-sized RGBA frames.

    Supports:
    - Full native 60fps playback with bounded 6-frame ring buffer + monotonic clock pacer
      (eliminates FFmpeg `-re` burst jitter and single-slot frame overwrites).
    - Canonical HLG/PQ -> sRGB Hable tonemapping (docs/hdr-sdr-spec.md).
    - Frame-locked Apple-style 0.5s end fade/dim cushion on normal looping videos.
    - Silent IG-style Boomerang (forward -> reverse) ping-pong playback for short clips & Live Photos.
    """

    def __init__(
        self,
        path: Path,
        target_w: int,
        target_h: int,
        max_fps: float = 60.0,
        transfer: str = "",
        boomerang: bool = False,
        duration: float = 0.0,
        src_fps: float = 0.0,
    ):
        self.path = Path(path)
        self.target_w = max(16, int(target_w))
        self.target_h = max(16, int(target_h))
        self.max_fps = max(15.0, min(60.0, float(max_fps)))
        self.src_fps = max(0.0, float(src_fps or 0.0))
        self.transfer = str(transfer or "").lower()
        self.boomerang = bool(boomerang)
        self.duration = max(0.0, float(duration or 0.0))
        self.started_at = time.monotonic()
        self._eff_fps = self._resolve_target_fps()
        self._frames_emitted = 0
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._ring: deque[bytes] = deque()
        self._ring_max = 6
        self._next_due_t = 0.0
        self._paused = False
        self._stop = threading.Event()
        self._proc: subprocess.Popen | None = None
        self._thread = threading.Thread(target=self._run, daemon=True, name=f"luminadesk-vid-{self.path.stem[:12]}")
        self._thread.start()

    def _resolve_target_fps(self) -> float:
        """Match native source FPS smoothly (full up to 60fps — never down-cap to 48fps!)."""
        if self.src_fps >= 15.0:
            return min(self.max_fps, self.src_fps)
        return min(self.max_fps, 30.0)

    def get_loop_brightness(self) -> float:
        """Return current [0.28..1.0] Apple-style loop fade brightness for this video card."""
        if self.boomerang or self.duration <= 0.0:
            return 1.0
        elapsed = self._frames_emitted / max(1.0, self._eff_fps)
        return compute_video_loop_dim(elapsed, self.duration)

    def set_paused(self, paused: bool) -> None:
        new_p = bool(paused)
        if new_p != self._paused:
            self._paused = new_p
            with self._cond:
                if not new_p:
                    self._next_due_t = 0.0
                self._cond.notify_all()

    def _push_frame(self, fb: bytes) -> None:
        """Push decoded frame into bounded ring buffer with backpressure (zero dropped frames!)."""
        with self._cond:
            while len(self._ring) >= self._ring_max and not self._stop.is_set():
                self._cond.wait(timeout=0.04)
            if not self._stop.is_set():
                self._ring.append(fb)
                self._cond.notify_all()

    def pop_frame(self) -> bytes | None:
        """Pop the next frame strictly on the monotonic presentation clock (zero burst jitter)."""
        now = time.perf_counter()
        with self._cond:
            if not self._ring:
                return None
            if self._next_due_t <= 0.0:
                self._next_due_t = now
            if now < self._next_due_t - 0.0008:
                return None
            fb = self._ring.popleft()
            self._frames_emitted += 1
            interval = 1.0 / max(12.0, self._eff_fps)
            self._next_due_t += interval
            if now - self._next_due_t > 0.08:
                self._next_due_t = now + interval
            self._cond.notify_all()
            return fb

    def poll_gpu_frame(self) -> tuple[dict | None, bool]:
        return None, False

    def stop(self) -> None:
        self._stop.set()
        with self._cond:
            self._cond.notify_all()
        if self._proc and self._proc.poll() is None:
            try:
                self._proc.terminate()
            except OSError:
                pass

    def _run(self) -> None:
        if self.boomerang:
            try:
                if self._run_boomerang():
                    return
            except Exception as err:
                LOG.warning("Boomerang playback fallback to continuous loop (%s): %s", self.path.name, err)
            if self._stop.is_set():
                return

        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg:
            is_hdr = is_hdr_transfer(self.transfer)
            if is_hdr:
                try:
                    if self._run_ffmpeg(ffmpeg, tonemap=True) > 0 or self._stop.is_set():
                        return
                except Exception as err:
                    LOG.warning("FFmpeg HDR tonemap stream fallback (%s): %s", self.path.name, err)
            try:
                if self._run_ffmpeg(ffmpeg, tonemap=False) > 0 or self._stop.is_set():
                    return
            except Exception as err:
                LOG.warning("FFmpeg stream fallback to Media Foundation (%s): %s", self.path.name, err)
        try:
            self._run_mf()
        except Exception as err:
            LOG.warning("Video playback failed for %s: %s", self.path.name, err)

    def _boomerang_budget(self) -> tuple[float, int]:
        """Compute smooth playback FPS (up to 30fps) and max cached frames under a 180 MB RAM ceiling."""
        frame_bytes = max(1, self.target_w * self.target_h * 4)
        max_frames_mem = max(24, min(220, int(180_000_000 // frame_bytes)))
        dur = self.duration if self.duration > 0.2 else 4.0
        target_cap = min(30.0, self._eff_fps)
        eff_fps = min(target_cap, max(12.0, max_frames_mem / dur))
        max_frames = max(24, min(max_frames_mem, int(round(eff_fps * (dur + 1.0)))))
        return eff_fps, max_frames

    def _build_ffmpeg_vf(self, fps: float, tonemap: bool) -> str:
        """Build high-clarity FFmpeg filtergraph with exact (target_w, target_h) full-range sRGB RGBA output.

        - Scales in YUV with Lanczos + accurate rounding + full chroma interpolation.
        - Uses canonical build_hdr_to_sdr_tonemap_vf() (npl=130, Hable desat=0, sRGB iec61966-2-1,
          full-range pc) so HDR HLG/PQ clips reproduce accurately on both SDR and HDR displays
          without midtone overexposure or highlight clipping (see docs/hdr-sdr-spec.md).
        - Crops odd dimensions only AFTER converting to 4:4:4 RGBA so byte pitch never drifts.
        """
        even_w = self.target_w + (self.target_w & 1)
        even_h = self.target_h + (self.target_h & 1)
        scale_even = (
            f"fps={fps:.2f},"
            f"scale={even_w}:{even_h}:force_original_aspect_ratio=increase:flags=lanczos+accurate_rnd+full_chroma_int,"
            f"crop={even_w}:{even_h}"
        )
        if tonemap:
            vf = f"{scale_even},{build_hdr_to_sdr_tonemap_vf('rgba')}"
        else:
            vf = f"{scale_even},format=rgba"
        if even_w != self.target_w or even_h != self.target_h:
            vf += f",crop={self.target_w}:{self.target_h}:0:0"
        return vf

    def _decode_single_pass_ffmpeg(self, ffmpeg: str, fps: float, max_frames: int, tonemap: bool) -> list[bytes]:
        frame_bytes = self.target_w * self.target_h * 4
        vf = self._build_ffmpeg_vf(fps, tonemap=tonemap)
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        cmd = [
            ffmpeg, "-v", "error", "-hwaccel", "d3d11va",
            "-i", str(self.path),
            "-an", "-vf", vf,
            "-frames:v", str(max_frames),
            "-f", "rawvideo", "-pix_fmt", "rgba", "-",
        ]
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=max(1_048_576, frame_bytes * 2),
            creationflags=creationflags,
        )
        assert self._proc.stdout is not None
        frames: list[bytes] = []
        try:
            while not self._stop.is_set() and len(frames) < max_frames:
                if self._paused:
                    self._stop.wait(0.08)
                    continue
                buf = bytearray()
                while len(buf) < frame_bytes and not self._stop.is_set():
                    chunk = self._proc.stdout.read(frame_bytes - len(buf))
                    if not chunk:
                        break
                    buf.extend(chunk)
                if len(buf) != frame_bytes:
                    break
                fb = bytes(buf)
                frames.append(fb)
                # Stream live via ring buffer during the 1st forward pass (zero startup lag!)
                self._push_frame(fb)
        finally:
            if self._proc and self._proc.poll() is None:
                try:
                    self._proc.terminate()
                except OSError:
                    pass
            self._proc = None
        return frames

    def _decode_single_pass_mf(self, fps: float, max_frames: int) -> list[bytes]:
        reader = MFVideoReader(self.path)
        frames: list[bytes] = []
        try:
            src_fps = max(12.0, min(60.0, reader.fps or 30.0))
            step_n = max(1, int(round(src_fps / fps)))
            interval = step_n / src_fps
            next_t = time.monotonic()
            while not self._stop.is_set() and len(frames) < max_frames:
                if self._paused:
                    time.sleep(0.12)
                    next_t = time.monotonic()
                    continue
                img, eof = reader.read_frame()
                if eof or img is None:
                    break
                for _ in range(step_n - 1):
                    if self._stop.is_set():
                        break
                    _, eof2 = reader.read_frame()
                    if eof2:
                        break
                fitted = ImageOps.fit(img, (self.target_w, self.target_h), Image.Resampling.BILINEAR).convert("RGBA")
                fb = fitted.tobytes()
                frames.append(fb)
                self._push_frame(fb)
                next_t += interval
                delay = next_t - time.monotonic()
                if delay > 0.002:
                    self._stop.wait(min(delay, 0.1))
                else:
                    next_t = time.monotonic()
        finally:
            reader.close()
        return frames

    def _run_boomerang(self) -> bool:
        """Decode 1 forward pass live, close decoder (0% CPU), then loop ping-pong smoothly."""
        eff_fps, max_frames = self._boomerang_budget()
        frames: list[bytes] = []
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg:
            is_hdr = is_hdr_transfer(self.transfer)
            if is_hdr:
                frames = self._decode_single_pass_ffmpeg(ffmpeg, eff_fps, max_frames, tonemap=True)
            if not frames and not self._stop.is_set():
                frames = self._decode_single_pass_ffmpeg(ffmpeg, eff_fps, max_frames, tonemap=False)
        if not frames and not self._stop.is_set():
            frames = self._decode_single_pass_mf(eff_fps, max_frames)
        if self._stop.is_set():
            return True
        if len(frames) < 2:
            return False

        # First forward pass just reached frames[-1], so start immediately on the reverse leg!
        self._eff_fps = eff_fps
        seq = build_boomerang_sequence(len(frames))
        pos = len(frames) if len(seq) > len(frames) else 0
        while not self._stop.is_set():
            if self._paused:
                self._stop.wait(0.08)
                continue
            self._push_frame(frames[seq[pos]])
            pos = (pos + 1) % len(seq)
        return True

    def _run_ffmpeg(self, ffmpeg: str, tonemap: bool = False) -> int:
        fps = self._eff_fps
        frame_bytes = self.target_w * self.target_h * 4
        vf = self._build_ffmpeg_vf(fps, tonemap=tonemap)
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        for hw_args in (["-hwaccel", "d3d11va"], []):
            if self._stop.is_set():
                return 0
            # Never pass `-re`: ring buffer + monotonic pop_frame() eliminates GOP burst jitter!
            cmd = [
                ffmpeg, "-v", "error", *hw_args, "-stream_loop", "-1",
                "-i", str(self.path),
                "-an", "-vf", vf,
                "-f", "rawvideo", "-pix_fmt", "rgba", "-",
            ]
            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=max(1_048_576, frame_bytes * 2),
                creationflags=creationflags,
            )
            assert self._proc.stdout is not None
            frames_out = 0
            while not self._stop.is_set():
                if self._paused:
                    self._stop.wait(0.08)
                    continue
                buf = bytearray()
                while len(buf) < frame_bytes and not self._stop.is_set():
                    chunk = self._proc.stdout.read(frame_bytes - len(buf))
                    if not chunk:
                        break
                    buf.extend(chunk)
                if len(buf) != frame_bytes:
                    break
                frames_out += 1
                self._push_frame(bytes(buf))
            if frames_out > 0 or self._stop.is_set():
                return frames_out
        return 0

    def _run_mf(self) -> None:
        reader = MFVideoReader(self.path)
        try:
            src_fps = max(12.0, min(60.0, reader.fps or 30.0))
            step_n = max(1, int(round(src_fps / self.max_fps)))
            while not self._stop.is_set():
                if self._paused:
                    self._stop.wait(0.08)
                    continue
                img, eof = reader.read_frame()
                if eof:
                    reader.seek_seconds(0.0)
                    continue
                if img is None:
                    self._stop.wait(0.03)
                    continue
                for _ in range(step_n - 1):
                    if self._stop.is_set():
                        break
                    _, eof2 = reader.read_frame()
                    if eof2:
                        reader.seek_seconds(0.0)
                        break
                fitted = ImageOps.fit(img, (self.target_w, self.target_h), Image.Resampling.BILINEAR).convert("RGBA")
                self._push_frame(fitted.tobytes())
        finally:
            reader.close()


# ---------------------------------------------------------------------------
# Zero-Dependency Native Windows Audio Streamer (Microsoft-signed winmm.dll)
# ---------------------------------------------------------------------------

class _WAVEFORMATEX(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("wFormatTag", wintypes.WORD),
        ("nChannels", wintypes.WORD),
        ("nSamplesPerSec", wintypes.DWORD),
        ("nAvgBytesPerSec", wintypes.DWORD),
        ("nBlockAlign", wintypes.WORD),
        ("wBitsPerSample", wintypes.WORD),
        ("cbSize", wintypes.WORD),
    ]


class _WAVEHDR(ctypes.Structure):
    _fields_ = [
        ("lpData", ctypes.c_void_p),
        ("dwBufferLength", wintypes.DWORD),
        ("dwBytesRecorded", wintypes.DWORD),
        ("dwUser", ctypes.c_size_t),
        ("dwFlags", wintypes.DWORD),
        ("dwLoops", wintypes.DWORD),
        ("lpNext", ctypes.c_void_p),
        ("reserved", ctypes.c_size_t),
    ]


_WAVE_MAPPER = 0xFFFFFFFF
_WAVE_FORMAT_PCM = 1
_WHDR_DONE = 0x00000001
_WHDR_PREPARED = 0x00000002


class AsyncVideoAudioPlayer:
    """Streams looping stereo PCM audio from FFmpeg directly to Microsoft-signed winmm.dll waveOut.

    Only spawned when the user explicitly unmutes a video ('Sound On'); shuts down with
    instant waveOutReset() silence on mute, monitor occlusion, pause, or wallpaper switch.
    """

    def __init__(self, path: Path, start_offset_sec: float = 0.0):
        self.path = Path(path)
        self.start_offset_sec = max(0.0, float(start_offset_sec or 0.0))
        self._stop = threading.Event()
        self._paused = False
        self._pause_changed = threading.Event()
        self._proc: subprocess.Popen | None = None
        self._hwo = ctypes.c_void_p()
        self._winmm = None
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._run, daemon=True, name=f"luminadesk-aud-{self.path.stem[:12]}")
        self._thread.start()

    def set_paused(self, paused: bool) -> None:
        new_p = bool(paused)
        if new_p == self._paused:
            return
        self._paused = new_p
        with self._lock:
            if self._winmm is not None and self._hwo.value:
                try:
                    if new_p:
                        self._winmm.waveOutPause(self._hwo)
                    else:
                        self._winmm.waveOutRestart(self._hwo)
                except Exception:
                    pass
        self._pause_changed.set()

    def stop(self) -> None:
        self._stop.set()
        self._pause_changed.set()
        with self._lock:
            if self._winmm is not None and self._hwo.value:
                try:
                    self._winmm.waveOutReset(self._hwo)
                except Exception:
                    pass
        if self._proc and self._proc.poll() is None:
            try:
                self._proc.terminate()
            except OSError:
                pass

    def _run(self) -> None:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg or not self.path.is_file():
            return
        winmm = ctypes.WinDLL("winmm")
        winmm.waveOutOpen.argtypes = [
            ctypes.POINTER(ctypes.c_void_p), wintypes.UINT, ctypes.POINTER(_WAVEFORMATEX),
            ctypes.c_size_t, ctypes.c_size_t, wintypes.DWORD,
        ]
        winmm.waveOutOpen.restype = wintypes.UINT
        winmm.waveOutPrepareHeader.argtypes = [ctypes.c_void_p, ctypes.POINTER(_WAVEHDR), wintypes.UINT]
        winmm.waveOutPrepareHeader.restype = wintypes.UINT
        winmm.waveOutWrite.argtypes = [ctypes.c_void_p, ctypes.POINTER(_WAVEHDR), wintypes.UINT]
        winmm.waveOutWrite.restype = wintypes.UINT
        winmm.waveOutUnprepareHeader.argtypes = [ctypes.c_void_p, ctypes.POINTER(_WAVEHDR), wintypes.UINT]
        winmm.waveOutUnprepareHeader.restype = wintypes.UINT
        winmm.waveOutReset.argtypes = [ctypes.c_void_p]
        winmm.waveOutReset.restype = wintypes.UINT
        winmm.waveOutPause.argtypes = [ctypes.c_void_p]
        winmm.waveOutPause.restype = wintypes.UINT
        winmm.waveOutRestart.argtypes = [ctypes.c_void_p]
        winmm.waveOutRestart.restype = wintypes.UINT
        winmm.waveOutClose.argtypes = [ctypes.c_void_p]
        winmm.waveOutClose.restype = wintypes.UINT

        sample_rate = 48000
        channels = 2
        bps = 16
        block_align = channels * (bps // 8)
        wfx = _WAVEFORMATEX(
            wFormatTag=_WAVE_FORMAT_PCM,
            nChannels=channels,
            nSamplesPerSec=sample_rate,
            nAvgBytesPerSec=sample_rate * block_align,
            nBlockAlign=block_align,
            wBitsPerSample=bps,
            cbSize=0,
        )

        hwo = ctypes.c_void_p()
        if winmm.waveOutOpen(ctypes.byref(hwo), _WAVE_MAPPER, ctypes.byref(wfx), 0, 0, 0) != 0 or not hwo.value:
            LOG.warning("waveOutOpen failed for %s", self.path.name)
            return

        with self._lock:
            self._winmm = winmm
            self._hwo = hwo

        chunk_bytes = int(sample_rate * block_align * 0.10)  # 100ms chunks (19,200 bytes)
        num_slots = 4
        hdrs = [_WAVEHDR() for _ in range(num_slots)]
        bufs: list[ctypes.Array | None] = [None] * num_slots
        in_flight = [False] * num_slots

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        cmd = [ffmpeg, "-v", "error", "-stream_loop", "-1"]
        if self.start_offset_sec > 0.15:
            cmd += ["-ss", f"{self.start_offset_sec:.2f}"]
        cmd += [
            "-i", str(self.path),
            "-vn", "-ar", str(sample_rate), "-ac", str(channels),
            "-f", "s16le", "-",
        ]
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
            assert self._proc.stdout is not None
            if self._paused:
                winmm.waveOutPause(hwo)

            slot_idx = 0
            while not self._stop.is_set():
                if self._paused:
                    self._pause_changed.wait(timeout=0.1)
                    self._pause_changed.clear()
                    continue

                # Wait until current ring slot has finished playing
                while in_flight[slot_idx] and not (hdrs[slot_idx].dwFlags & _WHDR_DONE):
                    if self._stop.is_set():
                        break
                    self._stop.wait(0.015)
                if self._stop.is_set():
                    break

                if in_flight[slot_idx]:
                    winmm.waveOutUnprepareHeader(hwo, ctypes.byref(hdrs[slot_idx]), ctypes.sizeof(_WAVEHDR))
                    in_flight[slot_idx] = False

                data = bytearray()
                while len(data) < chunk_bytes and not self._stop.is_set():
                    part = self._proc.stdout.read(chunk_bytes - len(data))
                    if not part:
                        break
                    data.extend(part)
                if not data or self._stop.is_set():
                    break

                # Align to stereo 16-bit frame boundary
                valid_len = len(data) - (len(data) % block_align)
                if valid_len <= 0:
                    continue
                cbuf = ctypes.create_string_buffer(bytes(data[:valid_len]), valid_len)
                bufs[slot_idx] = cbuf
                hdr = _WAVEHDR(lpData=ctypes.cast(cbuf, ctypes.c_void_p), dwBufferLength=valid_len)
                hdrs[slot_idx] = hdr
                if winmm.waveOutPrepareHeader(hwo, ctypes.byref(hdrs[slot_idx]), ctypes.sizeof(_WAVEHDR)) == 0:
                    if winmm.waveOutWrite(hwo, ctypes.byref(hdrs[slot_idx]), ctypes.sizeof(_WAVEHDR)) == 0:
                        in_flight[slot_idx] = True
                slot_idx = (slot_idx + 1) % num_slots
        except Exception as err:
            LOG.warning("Audio playback error for %s: %s", self.path.name, err)
        finally:
            if self._proc and self._proc.poll() is None:
                try:
                    self._proc.terminate()
                except OSError:
                    pass
            try:
                winmm.waveOutReset(hwo)
                for i in range(num_slots):
                    if hdrs[i].dwFlags & _WHDR_PREPARED:
                        winmm.waveOutUnprepareHeader(hwo, ctypes.byref(hdrs[i]), ctypes.sizeof(_WAVEHDR))
                winmm.waveOutClose(hwo)
            except Exception:
                pass
            with self._lock:
                self._hwo = ctypes.c_void_p()
                self._winmm = None
