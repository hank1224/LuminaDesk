#!/usr/bin/env python3
"""Zero-dependency Windows SMTC (Global System Media Transport Controls) Reader.

Uses Microsoft's built-in signed Windows PowerShell 5.1 WinRT projection in a single
persistent hidden background worker so there are zero unsigned third-party binaries
and zero per-poll process spawns. Encodes JSON payloads as UTF-8 Base64 over stdout
so Windows OEM codepages (CP950/Big5, CP932, etc.) can never corrupt CJK/Unicode text.
"""
from __future__ import annotations

import base64
import json
import subprocess
import threading
import time

_PS_SMTC_LOOP = r"""
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime | Out-Null
[Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager, Windows.Media.Control, ContentType=WindowsRuntime] | Out-Null
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await-WinRT($op, $resultType) {
    $m = $asTaskGeneric.MakeGenericMethod($resultType)
    $t = $m.Invoke($null, @($op))
    $t.Wait(2000) | Out-Null
    if ($t.IsCompleted -and -not $t.IsFaulted) { return $t.Result }
    return $null
}
$mgr = Await-WinRT ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
while ($true) {
    $out = @{ status='No player'; title='No music playing'; artist=''; album=''; player='' }
    if ($mgr) {
        $sess = $mgr.GetCurrentSession()
        if ($sess) {
            $pb = $sess.GetPlaybackInfo()
            $st = if ($pb) { $pb.PlaybackStatus.ToString() } else { 'Paused' }
            $props = Await-WinRT ($sess.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties])
            $title = if ($props -and $props.Title) { $props.Title.Trim() } else { if ($st -eq 'Stopped') { 'No music playing' } else { 'Untitled' } }
            $artist = if ($props -and $props.Artist) { $props.Artist.Trim() } else { '' }
            $album = if ($props -and $props.AlbumTitle) { $props.AlbumTitle.Trim() } else { '' }
            $src = [string]$sess.SourceAppUserModelId
            $out = @{ status=$st; title=$title; artist=$artist; album=$album; player=$src }
        }
    }
    $json = $out | ConvertTo-Json -Compress
    $b64 = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($json))
    [Console]::Out.WriteLine("B64:$b64")
    [Console]::Out.Flush()
    Start-Sleep -Milliseconds 2000
}
"""


def _clean_player(raw: str) -> str:
    s = (raw or "").strip()
    low = s.lower()
    if "spotify" in low:
        return "Spotify"
    if "chrome" in low:
        return "Chrome"
    if "edge" in low:
        return "Edge"
    if "applemusic" in low or "itunes" in low:
        return "Apple Music"
    if "firefox" in low:
        return "Firefox"
    if "vlc" in low:
        return "VLC"
    return s.split("!")[0][:24] if s else ""


def decode_smtc_line(line: str) -> dict | None:
    s = (line or "").strip()
    if not s:
        return None
    try:
        if s.startswith("B64:"):
            raw = base64.b64decode(s[4:]).decode("utf-8")
            d = json.loads(raw)
        elif s.startswith("{"):
            d = json.loads(s)
        else:
            return None
        if not isinstance(d, dict):
            return None
        d["player"] = _clean_player(d.get("player", ""))
        return d
    except Exception:
        return None


class SmtcMonitor:
    def __init__(self):
        self._lock = threading.Lock()
        self._state = dict(status="No player", title="No music playing", artist="", album="", player="")
        self._stop = threading.Event()
        self._proc: subprocess.Popen | None = None
        self._thread = threading.Thread(target=self._run, daemon=True, name="luminadesk-smtc")

    def start(self) -> None:
        self._thread.start()

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._state)

    def stop(self) -> None:
        self._stop.set()
        if self._proc and self._proc.poll() is None:
            try:
                self._proc.terminate()
            except OSError:
                pass

    def _run(self) -> None:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        while not self._stop.is_set():
            try:
                self._proc = subprocess.Popen(
                    ["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", _PS_SMTC_LOOP],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    encoding="ascii",
                    errors="ignore",
                    creationflags=creationflags,
                )
                assert self._proc.stdout is not None
                for line in self._proc.stdout:
                    if self._stop.is_set():
                        break
                    d = decode_smtc_line(line)
                    if d is not None:
                        with self._lock:
                            self._state = d
            except Exception:
                pass
            if not self._stop.is_set():
                time.sleep(3.0)
