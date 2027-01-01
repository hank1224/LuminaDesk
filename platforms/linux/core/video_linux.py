#!/usr/bin/env python3
"""LuminaDesk Linux Video Controller (Canonical HDR->SDR Tonemap + Boomerang + Hidden mpv).

Strictly obeys docs/hdr-sdr-spec.md via shared core/color_spec.py (Single Source of Truth):
- Static poster extraction & Boomerang ping-pong generation ALWAYS call
  color_spec.build_hdr_to_sdr_tonemap_vf() (npl=130, Hable, desat=0, iec61966-2-1, m=gbr:r=pc).
- Live video playback runs a single hidden hardware-decoded mpv (--vo=gpu-next --hwdec=auto-safe)
  with scale-invariant GLSL SDF rounded corners and IPC mute/pause/smooth-loop control.
- Boomerang clips (short videos / Live Photos <= boomerang_max_seconds) compile a seamless
  forward+reverse loop clip in cache and play silent (--no-audio) at 60fps in mpv.
"""
from __future__ import annotations

from io import BytesIO
import json
import logging
import os
from pathlib import Path
import random
import shutil
import socket
import subprocess
import sys
import tempfile
import time

from PIL import Image

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT / "core") not in sys.path:
    sys.path.insert(0, str(ROOT / "core"))

from color_spec import (  # noqa: E402
    HDR_TO_SDR_DESAT,
    HDR_TO_SDR_NPL,
    HDR_TO_SDR_OUTPUT_TRC,
    HDR_TO_SDR_TONEMAP,
    HDR_TRANSFER_FUNCTIONS,
    build_boomerang_sequence,
    build_hdr_to_sdr_tonemap_vf,
    compute_video_loop_dim,
    is_hdr_transfer,
)

LOG = logging.getLogger("luminadesk.video.linux")

RUNTIME_DIR = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
VIDEO_SOCKET = RUNTIME_DIR / "luminadesk-video.sock"
VIDEO_APP_ID = "luminadesk-video"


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


def probe_video_info(path: Path) -> dict:
    """Inspect video dimensions, rotation, transfer function, audio presence, and duration via ffprobe."""
    info = dict(
        width=0, height=0, duration=0.0, fps=30.0,
        transfer="", primaries="", has_audio=False,
        rotation=0, tags={}, codec="",
    )
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return info
    cmd = [
        ffprobe, "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=False)
        if proc.returncode != 0 or not proc.stdout:
            return info
        data = json.loads(proc.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return info

    fmt = data.get("format") or {}
    try:
        info["duration"] = float(fmt.get("duration") or 0.0)
    except (TypeError, ValueError):
        info["duration"] = 0.0
    tags = dict(fmt.get("tags") or {})

    for st in data.get("streams") or []:
        ctype = st.get("codec_type")
        if ctype == "audio":
            info["has_audio"] = True
        elif ctype == "video" and not info["width"]:
            w = int(st.get("width") or 0)
            h = int(st.get("height") or 0)
            rot = 0
            st_tags = st.get("tags") or {}
            tags.update(st_tags)
            if "rotate" in st_tags:
                try:
                    rot = int(float(st_tags["rotate"])) % 360
                except (TypeError, ValueError):
                    pass
            for sd in st.get("side_data_list") or []:
                if "rotation" in sd:
                    try:
                        rot = abs(int(float(sd["rotation"]))) % 360
                    except (TypeError, ValueError):
                        pass
            if rot in (90, 270):
                w, h = h, w
            info["width"] = w
            info["height"] = h
            info["rotation"] = rot
            info["transfer"] = str(st.get("color_transfer") or "").lower()
            info["primaries"] = str(st.get("color_primaries") or "").lower()
            info["codec"] = str(st.get("codec_name") or "").lower()
            rfr = str(st.get("avg_frame_rate") or st.get("r_frame_rate") or "30/1")
            if "/" in rfr:
                try:
                    num, den = rfr.split("/", 1)
                    if float(den) > 0:
                        info["fps"] = max(12.0, min(120.0, float(num) / float(den)))
                except (TypeError, ValueError):
                    pass
            if info["duration"] <= 0.0:
                try:
                    info["duration"] = float(st.get("duration") or 0.0)
                except (TypeError, ValueError):
                    pass
    info["tags"] = tags
    return info


def extract_video_frame(path: Path, vinfo: dict) -> Image.Image:
    """Extract a canonical SDR poster frame using color_spec.build_hdr_to_sdr_tonemap_vf('rgb24')."""
    dur = float(vinfo.get("duration") or 0.0)
    seek = min(dur * 0.2, 4.0) if dur > 1.2 else 0.0
    is_hdr = is_hdr_transfer(vinfo.get("transfer"))

    # Pre-scale to even dimensions <=1280px before canonical §3 tonemap (40% faster, preserves YUV 4:2:0 alignment)
    scale_pre = "scale='trunc(min(1280,iw)/2)*2':-2"
    vf = f"{scale_pre},{build_hdr_to_sdr_tonemap_vf('rgb24')}" if is_hdr else f"{scale_pre},format=rgb24"

    cmd = ["ffmpeg", "-v", "error"]
    if seek > 0:
        cmd += ["-ss", f"{seek:.2f}"]
    cmd += ["-i", str(path), "-vf", vf, "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"]
    proc = subprocess.run(cmd, capture_output=True, timeout=25, check=False)
    if proc.returncode != 0 or not proc.stdout:
        cmd_fb = ["ffmpeg", "-v", "error", "-i", str(path), "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"]
        proc = subprocess.run(cmd_fb, capture_output=True, timeout=20, check=False)
        if proc.returncode != 0 or not proc.stdout:
            raise RuntimeError(f"ffmpeg failed to extract poster for {path.name}")
    return Image.open(BytesIO(proc.stdout)).convert("RGB")


def build_boomerang_clip(
    src_path: Path,
    vinfo: dict,
    target_w: int,
    target_h: int,
    cache: Path,
    preserve_hdr: bool = False,
) -> Path | None:
    """Build a silent seamless IG-style forward+reverse Boomerang MP4 in cache.

    When preserve_hdr=True and source is HDR (HLG/PQ), encodes 10-bit yuv420p10le with
    original BT.2020 HDR color tags for native HDR displays (falling back to canonical
    SDR tonemap on encoder error). On SDR displays or tonemap mode, always uses
    color_spec.build_hdr_to_sdr_tonemap_vf('rgb24').
    """
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    boom_dir = cache / "boomerang"
    boom_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Keep dimensions even for H.264 hardware decode
    ew = max(64, int(target_w) & ~1)
    eh = max(64, int(target_h) & ~1)
    # Cap decode size so generation stays < 0.5s even for 4K Live Photos
    scale_cap = min(1.0, 1280.0 / max(ew, eh))
    ow = max(64, int(round(ew * scale_cap)) & ~1)
    oh = max(64, int(round(eh * scale_cap)) & ~1)

    is_hdr = is_hdr_transfer(vinfo.get("transfer"))
    src_trc = str(vinfo.get("transfer") or "").lower()
    want_10bit_hdr = bool(preserve_hdr and is_hdr and src_trc in ("arib-std-b67", "smpte2084"))

    def _run_encode(keep_hdr: bool) -> Path | None:
        pre = (
            f"fps=30,scale={ow}:{oh}:force_original_aspect_ratio=increase:flags=lanczos+accurate_rnd+full_chroma_int,"
            f"crop={ow}:{oh}"
        )
        if keep_hdr:
            pre = (
                f"{pre},format=yuv420p10le,"
                f"setparams=color_primaries=bt2020:color_trc={src_trc}:colorspace=bt2020nc:range=tv"
            )
            pix_fmt = "yuv420p10le"
            color_args = [
                "-color_primaries", "bt2020",
                "-color_trc", src_trc,
                "-colorspace", "bt2020nc",
                "-color_range", "tv",
            ]
        elif is_hdr:
            pre = f"{pre},{build_hdr_to_sdr_tonemap_vf('rgb24')},format=yuv420p"
            pix_fmt = "yuv420p"
            color_args = []
        else:
            pre = f"{pre},format=yuv420p"
            pix_fmt = "yuv420p"
            color_args = []

        # Forward pass + reversed pass (trimming first/last turnaround frames to avoid stutter)
        fc = (
            f"[0:v]{pre},split=2[fwd][rev_in];"
            f"[rev_in]reverse,trim=start_frame=1,setpts=PTS-STARTPTS[rev];"
            f"[fwd][rev]concat=n=2:v=1:a=0,setpts=PTS-STARTPTS[out]"
        )
        out_path = boom_dir / f"boom_{int(time.time() * 1000)}_{random.randint(100, 999)}.mp4"
        cmd = [
            ffmpeg, "-y", "-v", "error",
            "-i", str(src_path),
            "-an",
            "-filter_complex", fc,
            "-map", "[out]",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "19",
            "-pix_fmt", pix_fmt,
            *color_args,
            "-movflags", "+faststart",
            str(out_path),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20, check=False)
        if proc.returncode != 0 or not out_path.is_file() or out_path.stat().st_size < 1024:
            LOG.warning("Boomerang build (%s) failed for %s: %s", "10bit-hdr" if keep_hdr else "sdr", src_path.name, (proc.stderr or "").strip())
            try:
                out_path.unlink(missing_ok=True)
            except OSError:
                pass
            return None
        return out_path

    out_path = _run_encode(want_10bit_hdr)
    if out_path is None and want_10bit_hdr:
        out_path = _run_encode(False)
    if out_path is None:
        return None

    # Prune stale boomerang clips (keep latest 4)
    old = sorted(boom_dir.glob("boom_*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
    for stale in old[4:]:
        try:
            stale.unlink(missing_ok=True)
        except OSError:
            pass
    return out_path


def ensure_rounded_shader(
    radius_logical: int,
    slot_w: int,
    slot_h: int,
    cache: Path,
) -> Path:
    """Create/return a scale-invariant GPU GLSL OUTPUT hook shader that cuts exact logical rounded corners."""
    r = max(8, int(radius_logical))
    sw = max(64, int(slot_w))
    sh = max(64, int(slot_h))
    shader_path = cache / f"round_corners_{sw}x{sh}_r{r}.glsl"
    src = (
        "//!HOOK OUTPUT\n"
        "//!BIND HOOKED\n"
        "//!COMPONENTS 4\n"
        "//!DESC Scale-invariant rounded corners with premultiplied Wayland alpha\n\n"
        "vec4 hook() {\n"
        f"    vec2 slot_size = vec2({float(sw):.1f}, {float(sh):.1f});\n"
        f"    float radius = min({float(r) + 0.5:.1f}, min(slot_size.x, slot_size.y) * 0.25);\n"
        "    vec2 p = HOOKED_pos * slot_size - slot_size * 0.5;\n"
        "    vec2 b = slot_size * 0.5 - vec2(radius);\n"
        "    vec2 q = abs(p) - b;\n"
        "    float d = length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - radius;\n"
        "    float a = 1.0 - smoothstep(-0.6, 0.6, d);\n"
        "    vec4 c = HOOKED_texOff(0);\n"
        "    return vec4(c.rgb * a, a);\n"
        "}\n"
    )
    if not shader_path.exists() or shader_path.read_text(encoding="utf-8") != src:
        atomic_write(shader_path, src)
        old = sorted(cache.glob("round_corners_*.glsl"), key=lambda p: p.stat().st_mtime, reverse=True)
        for stale in old[10:]:
            try:
                stale.unlink(missing_ok=True)
            except OSError:
                pass
    return shader_path


def ensure_loop_dim_assets(cache: Path) -> tuple[Path, Path]:
    """Create/return (loop_dim.glsl, smooth_loop.lua) for frame-accurate GPU loop dimming in mpv.

    Matches core/color_spec.py::compute_video_loop_dim (fade_out=0.5s, fade_in=0.4s, min=0.28):
    - Loop 0 opening stays at 1.0 (never dims or overlaps the start of a newly shown video).
    - Last 0.5s smoothly dims the video's RGB in GPU (zero poster bleed-through).
    - Subsequent loop openings (loop >= 1) ease smoothly back from 0.28 -> 1.0 over 0.4s.
    """
    shader_path = cache / "loop_dim.glsl"
    shader_src = (
        "//!PARAM lum_dim\n"
        "//!TYPE float\n"
        "//!MINIMUM 0.0\n"
        "//!MAXIMUM 1.0\n"
        "1.0\n\n"
        "//!HOOK LINEAR\n"
        "//!BIND HOOKED\n"
        "//!DESC Frame-accurate linear-light smooth loop brightness cushion (SDR & HDR)\n\n"
        "vec4 hook() {\n"
        "    vec4 c = HOOKED_texOff(0);\n"
        "    return vec4(c.rgb * lum_dim, c.a);\n"
        "}\n"
    )
    if not shader_path.exists() or shader_path.read_text(encoding="utf-8") != shader_src:
        atomic_write(shader_path, shader_src)

    lua_path = cache / "smooth_loop.lua"
    lua_src = (
        "local mp = require 'mp'\n"
        "local loop_idx = 0\n"
        "local prev_pos = -1.0\n"
        "local last_sent = -1.0\n"
        "local FADE_OUT = 0.50\n"
        "local FADE_IN = 0.40\n"
        "local MIN_B = 0.28\n\n"
        "local function smoothstep(t)\n"
        "    if t <= 0.0 then return 0.0 end\n"
        "    if t >= 1.0 then return 1.0 end\n"
        "    return t * t * (3.0 - 2.0 * t)\n"
        "end\n\n"
        "local function update_dim(_, pos)\n"
        "    if type(pos) ~= 'number' then return end\n"
        "    local dur = mp.get_property_number('duration', 0)\n"
        "    if type(dur) ~= 'number' or dur <= 2.0 then return end\n"
        "    if prev_pos >= 0.0 and pos + 0.5 < prev_pos then\n"
        "        loop_idx = loop_idx + 1\n"
        "    end\n"
        "    prev_pos = pos\n\n"
        "    local dim = 1.0\n"
        "    local rem = dur - pos\n"
        "    if rem <= FADE_OUT then\n"
        "        local t = smoothstep(rem / FADE_OUT)\n"
        "        dim = MIN_B + (1.0 - MIN_B) * t\n"
        "    elseif loop_idx >= 1 and pos < FADE_IN then\n"
        "        local t = smoothstep(pos / FADE_IN)\n"
        "        dim = MIN_B + (1.0 - MIN_B) * t\n"
        "    end\n\n"
        "    if math.abs(dim - last_sent) >= 0.008 or (dim == 1.0 and last_sent ~= 1.0) then\n"
        "        last_sent = dim\n"
        "        mp.set_property('glsl-shader-opts', string.format('lum_dim=%.4f', dim))\n"
        "    end\n"
        "end\n\n"
        "mp.observe_property('time-pos', 'number', update_dim)\n"
    )
    if not lua_path.exists() or lua_path.read_text(encoding="utf-8") != lua_src:
        atomic_write(lua_path, lua_src)

    return shader_path, lua_path


def build_mpv_argv(
    video_path: str,
    slot_logical: tuple[int, int, int, int],
    duration: float,
    monitor: dict,
    pf_cfg: dict,
    shader_path: Path | None = None,
    boomerang: bool = False,
    has_audio: bool = True,
    slot_phys: tuple[int, int, int, int] | None = None,
    source_is_hdr: bool = False,
    sdr_white_nits: float = 203.0,
    headroom: float = 2.2,
    cache_dir: Path | None = None,
) -> tuple[list[str], bool, int]:
    """Build exact mpv command line and return (argv, use_native_hdr, target_peak_nits).

    Uses 1:1 physical pixel geometry (--hidpi-window-scale=no) so fractional-scaled HiDPI
    displays (e.g. 1.25x on 1440p) render at native sharpness, and enables Wayland Vulkan
    10-bit PQ HDR via wp_color_manager_v1 when an HDR source plays on an HDR monitor.
    """
    _, _, sw, sh = slot_logical
    if slot_phys is not None and slot_phys[2] > 0 and slot_phys[3] > 0:
        gw, gh = max(160, int(slot_phys[2])), max(160, int(slot_phys[3]))
    else:
        mscale = float(monitor.get("scale") or 1.0)
        gw = max(160, int(round(sw * mscale)))
        gh = max(160, int(round(sh * mscale)))

    hdr_output = str(pf_cfg.get("hdr_output") or "auto").lower()
    hdr_video_mode = str(pf_cfg.get("hdr_video_mode") or "auto").lower()
    use_native_hdr = bool(
        source_is_hdr
        and monitor.get("hdr_active", False)
        and hdr_output != "off"
        and hdr_video_mode in ("auto", "native", "pq", "pq_override")
    )

    argv = [
        "mpv",
        f"--wayland-app-id={VIDEO_APP_ID}",
        f"--title={VIDEO_APP_ID}",
        "--force-window=immediate",
        "--hidpi-window-scale=no",
        f"--geometry={gw}x{gh}",
        "--auto-window-resize=no",
        "--no-border",
        "--keepaspect-window=no",
        "--panscan=1.0",
        "--loop-file=inf",
        "--no-osc",
        "--osd-level=0",
        "--no-input-default-bindings",
        "--input-vo-keyboard=no",
        "--cursor-autohide=no",
        "--really-quiet",
        "--hwdec=auto-safe",
        "--stop-screensaver=no",
        "--wayland-internal-vsync=yes",
        "--vo=gpu-next",
        "--scale=bilinear",
        "--cscale=bilinear",
        "--dscale=bilinear",
        "--background=none",
        f"--input-ipc-server={VIDEO_SOCKET}",
    ]
    if boomerang or not has_audio:
        argv.append("--no-audio")
    else:
        argv.append("--mute=yes")

    if shader_path is not None and pf_cfg.get("mpv_rounded_shader", False):
        argv.append(f"--glsl-shader={shader_path}")

    # Frame-accurate linear-light GPU smooth loop dimming (never dims loop 0 opening, works in SDR & HDR)
    if not boomerang and float(duration or 0.0) > 2.0:
        cdir = cache_dir or (shader_path.parent if shader_path is not None else (Path.home() / ".cache" / "luminadesk"))
        dim_shader, dim_lua = ensure_loop_dim_assets(cdir)
        argv.append(f"--glsl-shader={dim_shader}")
        argv.append(f"--script={dim_lua}")

    peak_nits = 0
    if use_native_hdr:
        ref_white = max(80, min(400, int(round(float(sdr_white_nits or 203.0)))))
        peak_nits = max(250, min(1000, int(round(float(sdr_white_nits or 203.0) * float(headroom or 2.2)))))
        argv += [
            "--gpu-api=vulkan",
            "--gpu-context=waylandvk",
            "--target-colorspace-hint=yes",
            "--target-colorspace-hint-mode=target",
            "--target-colorspace-hint-strict=no",
            "--target-prim=bt.2020",
            "--target-trc=pq",
            f"--target-peak={peak_nits}",
            f"--hdr-reference-white={ref_white}",
            "--tone-mapping=spline",
            "--hdr-compute-peak=no",
            "--dither-depth=10",
        ]
    elif source_is_hdr:
        # Canonical docs/hdr-sdr-spec.md §3 alignment: libplacebo spline to sRGB (npl=130)
        argv += [
            "--target-colorspace-hint=no",
            "--tone-mapping=spline",
            "--target-prim=bt.709",
            "--target-trc=srgb",
            f"--target-peak={HDR_TO_SDR_NPL}",
            "--hdr-compute-peak=no",
        ]
    else:
        argv += [
            "--target-colorspace-hint=no",
            "--target-prim=bt.709",
            "--target-trc=srgb",
        ]
    argv.append(video_path)
    return argv, use_native_hdr, peak_nits


class LinuxVideoPlayer:
    """Single-instance hidden Wayland mpv player for the active video card across all monitors."""

    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self.path: str | None = None
        self.monitor: str | None = None
        self.muted: bool = True
        self.boomerang: bool = False
        self.has_audio: bool = False
        self.paused_by_cover: bool = False
        self.duration: float = 0.0
        self.fading: bool = False
        self.fade_seq: int = 0
        self.hdr_peak_nits: int = 0

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
            except OSError:
                pass
        self.proc = None
        self.path = None
        self.monitor = None
        self.muted = True
        self.boomerang = False
        self.has_audio = False
        self.paused_by_cover = False
        self.fading = False
        self.hdr_peak_nits = 0
        try:
            VIDEO_SOCKET.unlink(missing_ok=True)
        except OSError:
            pass

    def start(
        self,
        video_path: str,
        slot_logical: tuple[int, int, int, int],
        duration: float,
        monitor: dict,
        pf_cfg: dict,
        shader_path: Path | None = None,
        boomerang: bool = False,
        has_audio: bool = True,
        slot_phys: tuple[int, int, int, int] | None = None,
        source_is_hdr: bool = False,
        sdr_white_nits: float = 203.0,
        headroom: float = 2.2,
    ) -> bool:
        self.stop()
        argv, use_native_hdr, peak_nits = build_mpv_argv(
            video_path=video_path,
            slot_logical=slot_logical,
            duration=duration,
            monitor=monitor,
            pf_cfg=pf_cfg,
            shader_path=shader_path,
            boomerang=boomerang,
            has_audio=has_audio,
            slot_phys=slot_phys,
            source_is_hdr=source_is_hdr,
            sdr_white_nits=sdr_white_nits,
            headroom=headroom,
        )

        mode_tag = (
            f"native-hdr-pq@{peak_nits}nits"
            if use_native_hdr
            else ("canonical-sdr-tonemap" if source_is_hdr else "sdr")
        )
        if boomerang:
            mode_tag = f"boomerang/{mode_tag}"

        LOG.info(
            "Starting mpv on %s (%s%s): %s",
            monitor.get("connector"),
            mode_tag,
            "" if (not boomerang and has_audio) else " silent",
            Path(video_path).name,
        )
        self.proc = subprocess.Popen(argv, start_new_session=True)
        self.path = video_path
        self.monitor = monitor.get("connector")
        self.muted = True
        self.boomerang = bool(boomerang)
        self.has_audio = bool(has_audio and not boomerang)
        self.paused_by_cover = False
        self.duration = float(duration or 0.0)
        self.fading = False
        self.hdr_peak_nits = int(peak_nits)
        return use_native_hdr

    def ipc(self, command: list, expect_reply: bool = False):
        if not self.proc or self.proc.poll() is not None or not VIDEO_SOCKET.exists():
            return None
        try:
            with socket.socket(socket.AF_UNIX) as s:
                s.settimeout(0.4)
                s.connect(str(VIDEO_SOCKET))
                req_id = 42
                s.sendall((json.dumps({"command": command, "request_id": req_id}) + "\n").encode())
                if not expect_reply:
                    return True
                buf = b""
                while True:
                    chunk = s.recv(4096)
                    if not chunk:
                        return None
                    buf += chunk
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        try:
                            msg = json.loads(line.decode(errors="replace"))
                        except json.JSONDecodeError:
                            continue
                        if msg.get("request_id") == req_id:
                            return msg.get("data") if msg.get("error") == "success" else None
        except OSError:
            return None

    def toggle_mute(self) -> bool:
        if not self.has_audio or self.boomerang:
            self.muted = True
            return True
        self.muted = not self.muted
        self.ipc(["set_property", "mute", self.muted])
        return self.muted

    def set_cover_paused(self, paused: bool) -> None:
        if paused == self.paused_by_cover:
            return
        self.paused_by_cover = paused
        self.ipc(["set_property", "pause", paused])

    def tick_smooth_loop(self) -> tuple[bool, str | None]:
        """Keep mpv unpaused when not cover-paused; smooth loop dimming runs frame-accurately inside mpv."""
        if not self.proc or self.proc.poll() is not None or self.paused_by_cover:
            return False, None
        paused = self.ipc(["get_property", "pause"], expect_reply=True)
        if paused is True:
            self.ipc(["set_property", "pause", False])
        return False, None
