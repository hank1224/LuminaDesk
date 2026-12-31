#!/usr/bin/env python3
"""PawnIO AMD Family 17h (Ryzen 9 3900X) Tctl Temperature Reader.

Uses the official Microsoft WHQL-signed PawnIO driver + PawnIOLib.dll and the
officially signed AMDFamily17.bin module to read SMN register 0x59800
(F17H_M01H_REPORTED_TEMP_CTRL_OFFSET), matching Linux k10temp: Tctl exactly
with zero 12-hour limit and zero WinRing0 risk.

Can be used:
1. Directly in-process via PawnIOTempReader().sample() when running with PawnIO access.
2. As a tiny silent SYSTEM Scheduled Task (`pythonw.exe pawnio_temp.py --daemon --out <path>`)
   so standard-user LuminaDesk reads live CPU temperature with zero UAC popups!
"""
from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
SMN_THM_TCON_CUR_TMP = 0x59800
F17H_TEMP_ADJUST_MASK = 1 << 19


def _find_pawnio_dll() -> Path | None:
    candidates = [
        Path(r"C:\Program Files\PawnIO\PawnIOLib.dll"),
        Path(r"C:\Program Files (x86)\PawnIO\PawnIOLib.dll"),
    ]
    for p in candidates:
        if p.is_file():
            return p
    return None


def decode_f17h_tctl(raw_u64: int) -> float | None:
    raw32 = raw_u64 & 0xFFFFFFFF
    temp = ((raw32 >> 21) & 0x7FF) * 0.125
    if raw32 & F17H_TEMP_ADJUST_MASK:
        temp -= 49.0
    if 5.0 <= temp <= 125.0:
        return round(float(temp), 1)
    return None


class PawnIOTempReader:
    def __init__(self, module_path: Path | None = None):
        self.module_path = module_path or (ROOT / "assets" / "pawnio" / "AMDFamily17.bin")
        self._dll = None
        self._handle = wintypes.HANDLE(0)
        self._unavailable = False

    def _connect(self) -> bool:
        if self._handle.value:
            return True
        if self._unavailable:
            return False
        dll_path = _find_pawnio_dll()
        if not dll_path or not self.module_path.is_file():
            self._unavailable = True
            return False
        try:
            dll = ctypes.CDLL(str(dll_path))
            dll.pawnio_open.argtypes = [ctypes.POINTER(wintypes.HANDLE)]
            dll.pawnio_open.restype = ctypes.c_long
            dll.pawnio_load.argtypes = [wintypes.HANDLE, ctypes.c_char_p, ctypes.c_size_t]
            dll.pawnio_load.restype = ctypes.c_long
            dll.pawnio_execute.argtypes = [
                wintypes.HANDLE,
                ctypes.c_char_p,
                ctypes.POINTER(ctypes.c_uint64),
                ctypes.c_size_t,
                ctypes.POINTER(ctypes.c_uint64),
                ctypes.c_size_t,
                ctypes.POINTER(ctypes.c_size_t),
            ]
            dll.pawnio_execute.restype = ctypes.c_long
            dll.pawnio_close.argtypes = [wintypes.HANDLE]
            dll.pawnio_close.restype = ctypes.c_long

            h = wintypes.HANDLE(0)
            if dll.pawnio_open(ctypes.byref(h)) != 0 or not h.value:
                # Requires elevation or PawnIO service not started yet
                return False
            blob = self.module_path.read_bytes()
            if dll.pawnio_load(h, blob, len(blob)) != 0:
                dll.pawnio_close(h)
                self._unavailable = True
                return False
            self._dll = dll
            self._handle = h
            return True
        except Exception:
            self._unavailable = True
            return False

    def sample(self) -> float | None:
        if not self._connect():
            return None
        try:
            inp = (ctypes.c_uint64 * 1)(SMN_THM_TCON_CUR_TMP)
            out = (ctypes.c_uint64 * 1)(0)
            ret_sz = ctypes.c_size_t(0)
            hr = self._dll.pawnio_execute(
                self._handle, b"ioctl_read_smn", inp, 1, out, 1, ctypes.byref(ret_sz)
            )
            if hr != 0 or ret_sz.value < 1:
                self.close()
                return None
            return decode_f17h_tctl(int(out[0]))
        except Exception:
            self.close()
            return None

    def close(self) -> None:
        if self._dll is not None and self._handle.value:
            try:
                self._dll.pawnio_close(self._handle)
            except Exception:
                pass
        self._handle = wintypes.HANDLE(0)


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        for _ in range(5):
            try:
                os.replace(name, path)
                return
            except PermissionError:
                time.sleep(0.015)
    finally:
        try:
            os.unlink(name)
        except FileNotFoundError:
            pass


def main() -> int:
    p = argparse.ArgumentParser(description="LuminaDesk PawnIO AMD Family 17h Sensor Bridge")
    p.add_argument("--out", type=Path, required=True, help="Output cpu_temp.json path")
    p.add_argument("--once", action="store_true")
    args = p.parse_args()

    reader = PawnIOTempReader()
    try:
        while True:
            val = reader.sample()
            payload = dict(celsius=val, label="Tctl", source="pawnio", updated_at=time.time())
            _atomic_write(args.out, json.dumps(payload) + "\n")
            if args.once:
                print(json.dumps(payload))
                return 0 if val is not None else 1
            time.sleep(1.0)
    finally:
        reader.close()


if __name__ == "__main__":
    raise SystemExit(main())
