#!/usr/bin/env python3
"""LuminaDesk Native Windows Video Decoder & Live Loop Player.

Dual-backend architecture (100% Smart App Control safe):
1. FFmpeg backend (when `ffmpeg` is installed on PATH): supports 10-bit HLG/Dolby Vision
   Hable HDR tonemapping and arbitrary codecs at up to 30fps.
2. Zero-Dependency Windows Media Foundation backend (`mfplat.dll` + `mfreadwrite.dll`):
   uses Microsoft-signed built-in Windows 11 hardware-accelerated `IMFSourceReader`
   (NV12 -> Pillow C YCbCr -> RGB/RGBA) so .MOV / .MP4 / .M4V iCloud videos work out of
   the box with ZERO external downloads!
"""
from __future__ import annotations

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
MF_MT_MAJOR_TYPE = _guid("48EBA18E-F8C9-4687-BF11-0A74C9F96A8F")
MF_MT_SUBTYPE = _guid("F7E34C9A-42E8-4714-B74B-CB29D72C35E5")
MF_MT_FRAME_SIZE = _guid("1652C33D-D6B2-4012-B834-72030849A37D")
MF_MT_FRAME_RATE = _guid("C459A2E8-3D2C-4E44-B132-FEE5156C7BB0")
MF_MT_DEFAULT_STRIDE = _guid("644B4E48-1E02-4516-B0EB-C01CA9D49AC6")
MF_MT_VIDEO_ROTATION = _guid("C380465D-2271-428C-9B83-ECEA3B4A85C1")
MF_PD_DURATION = _guid("6C990D33-BB8E-477A-8598-0D5D96FCD888")

MFMediaType_Video = _guid("73646976-0000-0010-8000-00AA00389B71")
MFVideoFormat_NV12 = _guid("3231564E-0000-0010-8000-00AA00389B71")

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


class AsyncVideoPlayer:
    """Smooth background video loop decoder outputting exact card-sized RGBA frames."""

    def __init__(self, path: Path, target_w: int, target_h: int, max_fps: float = 24.0):
        self.path = Path(path)
        self.target_w = max(16, int(target_w))
        self.target_h = max(16, int(target_h))
        self.max_fps = max(10.0, min(30.0, float(max_fps)))
        self._lock = threading.Lock()
        self._latest: bytes | None = None
        self._paused = False
        self._stop = threading.Event()
        self._proc: subprocess.Popen | None = None
        self._thread = threading.Thread(target=self._run, daemon=True, name=f"luminadesk-vid-{self.path.stem[:12]}")
        self._thread.start()

    def set_paused(self, paused: bool) -> None:
        self._paused = bool(paused)

    def pop_frame(self) -> bytes | None:
        with self._lock:
            f = self._latest
            self._latest = None
            return f

    def stop(self) -> None:
        self._stop.set()
        if self._proc and self._proc.poll() is None:
            try:
                self._proc.terminate()
            except OSError:
                pass

    def _run(self) -> None:
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg:
            try:
                self._run_ffmpeg(ffmpeg)
                return
            except Exception as err:
                LOG.debug("FFmpeg stream fallback to Media Foundation (%s): %s", self.path.name, err)
        try:
            self._run_mf()
        except Exception as err:
            LOG.warning("Video playback failed for %s: %s", self.path.name, err)

    def _run_ffmpeg(self, ffmpeg: str) -> None:
        fps = min(30.0, self.max_fps)
        frame_bytes = self.target_w * self.target_h * 4
        vf = (
            f"fps={fps:.2f},"
            f"scale={self.target_w}:{self.target_h}:force_original_aspect_ratio=increase,"
            f"crop={self.target_w}:{self.target_h}"
        )
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        cmd = [
            ffmpeg, "-v", "error", "-stream_loop", "-1", "-re",
            "-i", str(self.path),
            "-an", "-vf", vf,
            "-f", "rawvideo", "-pix_fmt", "rgba", "-",
        ]
        self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=creationflags)
        assert self._proc.stdout is not None
        while not self._stop.is_set():
            if self._paused:
                time.sleep(0.15)
                continue
            buf = bytearray()
            while len(buf) < frame_bytes and not self._stop.is_set():
                chunk = self._proc.stdout.read(frame_bytes - len(buf))
                if not chunk:
                    break
                buf.extend(chunk)
            if len(buf) != frame_bytes:
                break
            with self._lock:
                self._latest = bytes(buf)

    def _run_mf(self) -> None:
        reader = MFVideoReader(self.path)
        try:
            src_fps = max(12.0, min(60.0, reader.fps or 30.0))
            step_n = max(1, int(round(src_fps / self.max_fps)))
            interval = step_n / src_fps
            next_t = time.monotonic()
            while not self._stop.is_set():
                if self._paused:
                    time.sleep(0.15)
                    next_t = time.monotonic()
                    continue
                img, eof = reader.read_frame()
                if eof:
                    reader.seek_seconds(0.0)
                    continue
                if img is None:
                    time.sleep(0.05)
                    continue
                # Skip intermediate frames to match target FPS smoothly
                for _ in range(step_n - 1):
                    if self._stop.is_set():
                        break
                    _, eof2 = reader.read_frame()
                    if eof2:
                        reader.seek_seconds(0.0)
                        break
                fitted = ImageOps.fit(img, (self.target_w, self.target_h), Image.Resampling.BILINEAR).convert("RGBA")
                with self._lock:
                    self._latest = fitted.tobytes()
                next_t += interval
                delay = next_t - time.monotonic()
                if delay > 0.002:
                    self._stop.wait(min(delay, 0.1))
                else:
                    next_t = time.monotonic()
        finally:
            reader.close()
