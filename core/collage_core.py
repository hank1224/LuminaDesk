#!/usr/bin/env python3
"""LuminaDesk Cross-Platform Collage, Spatial RBF Gradient, WCAG AA Theme & Scheduler Core.

Pure Python (stdlib + Pillow only) — shared between Windows and Linux backends so
1-6 card collage layouts, Spatial RBF anchors, WCAG AA contrast guard, RotationScheduler,
and Fair Video Shuffle-Bag remain 100% identical across platforms.
"""
from __future__ import annotations

import colorsys
import math
import random
import time
from PIL import Image

DESIGN_W = 480
DESIGN_H = 944
DEFAULT_COUNT_WEIGHTS = [20.0, 30.0, 22.0, 14.0, 9.0, 5.0]
MAX_COLLAGE_CARDS = 6


def _image_pixels(img: Image.Image) -> list:
    fn = getattr(img, "get_flattened_data", None)
    return list(fn()) if fn else list(img.getdata())


def compute_dhash(img: Image.Image) -> int:
    small = img.convert("L").resize((9, 8), Image.Resampling.BILINEAR)
    px = _image_pixels(small)
    bits = 0
    for r in range(8):
        row = r * 9
        for c in range(8):
            bits = (bits << 1) | (1 if px[row + c] > px[row + c + 1] else 0)
    return bits


def hamming(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def normalize_count_weights(raw_weights) -> list[float]:
    """Return a validated 6-element non-negative weight vector for 1..6 cards."""
    if isinstance(raw_weights, (list, tuple)) and len(raw_weights) >= 1:
        cleaned = []
        for i in range(MAX_COLLAGE_CARDS):
            if i < len(raw_weights):
                try:
                    v = float(raw_weights[i])
                    cleaned.append(max(0.0, v) if math.isfinite(v) else 0.0)
                except (TypeError, ValueError):
                    cleaned.append(0.0)
            else:
                cleaned.append(0.0)
        if sum(cleaned) > 0.0:
            return cleaned
    return list(DEFAULT_COUNT_WEIGHTS)


def normalize_percentages(weights: list[float]) -> list[float]:
    """Convert raw non-negative slider weights into exact percentages summing to 100.0."""
    total = sum(max(0.0, float(w)) for w in weights)
    if total <= 0.0:
        return [0.0 for _ in weights]
    return [max(0.0, float(w)) * 100.0 / total for w in weights]


def compute_layout_geometry(
    monitor: dict,
    settings: dict,
    layout_mode: str = "hud_and_gallery",
) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int]]:
    """Return (hud_rect_phys, gallery_rect_phys) top-and-bottom aligned above the taskbar.

    - 'hud_and_gallery': Left 480x944 borderless HUD + Right 1-6 photo collage.
    - 'gallery_only': Full-bleed 1-6 photo collage spanning the ENTIRE screen width (ZERO HUD whitespace!).
    """
    W, H = monitor["physical_w"], monitor["physical_h"]
    mscale = monitor["scale"]
    display_cfg = settings.get("display", {})
    gap_x = display_cfg.get("gap_x", 60)

    taskbar_h = int(monitor.get("taskbar_h") or round(48 * mscale))
    margin_t = round(40 * mscale)
    margin_b = taskbar_h + round(40 * mscale)
    usable_h = max(360, H - margin_t - margin_b)

    if layout_mode == "gallery_only":
        margin_x = round(44 * mscale)
        gallery_rect = (margin_x, margin_t, max(320, W - margin_x * 2), usable_h)
        return (0, 0, 0, 0), gallery_rect

    hud_scale = min(usable_h / (DESIGN_H * mscale), 1.0)
    hud_w = round(DESIGN_W * hud_scale * mscale)
    hud_h = round(DESIGN_H * hud_scale * mscale)
    hud_x = round(gap_x * mscale)
    hud_y = margin_t + (usable_h - hud_h) // 2

    margin_r = round(52 * mscale)
    gallery_x = hud_x + hud_w + round(48 * mscale)
    gallery_w = max(320, W - gallery_x - margin_r)
    gallery_y = hud_y
    gallery_h = hud_h
    return (hud_x, hud_y, hud_w, hud_h), (gallery_x, gallery_y, gallery_w, gallery_h)


def resolve_monitor_modes(settings: dict, monitors: list[dict]) -> dict[str, str]:
    """Resolve per-monitor layout mode ('hud_and_gallery' | 'gallery_only' | 'off').

    Supports both exact connector keys (e.g. 'DP-2', 'HDMI-1', 'DISPLAY1') and generic
    template fallback keys ('DISPLAY1' -> primary, 'DISPLAY2' -> first secondary) so
    settings.example.json works seamlessly out-of-the-box on Linux connectors too.
    """
    cfg_mons = settings.get("monitors") or {}
    valid = ("hud_and_gallery", "gallery_only", "off")
    modes: dict[str, str] = {}
    has_exact = any(isinstance(cfg_mons.get(m["connector"]), dict) for m in monitors)
    sec_idx = 0
    for m in monitors:
        name = m["connector"]
        entry = cfg_mons.get(name)
        if isinstance(entry, dict) and entry.get("mode") in valid:
            modes[name] = entry["mode"]
            continue
        if not has_exact:
            alias = "DISPLAY1" if m.get("primary") else f"DISPLAY{sec_idx + 2}"
            if not m.get("primary"):
                sec_idx += 1
            a_entry = cfg_mons.get(alias)
            if isinstance(a_entry, dict) and a_entry.get("mode") in valid:
                modes[name] = a_entry["mode"]
                continue
        modes[name] = "hud_and_gallery" if m.get("primary") else "off"
    return modes


# ---------------------------------------------------------------------------
# 1-6 Card iOS-Ratio Dynamic Collage Solver
# ---------------------------------------------------------------------------

def _contain_size(ratio: float, sw: int, sh: int) -> tuple[int, int]:
    if sw <= 0 or sh <= 0:
        return (0, 0)
    if sw / sh >= ratio:
        h = sh
        w = max(1, int(round(h * ratio)))
    else:
        w = sw
        h = max(1, int(round(w / ratio)))
    return (w, h)


def _split_row(x: int, y: int, w: int, h: int, ratios: list[float], gap: int) -> list[tuple[int, int, int, int]]:
    n = len(ratios)
    avail_w = w - gap * (n - 1)
    total_r = sum(ratios) or 1.0
    slots = []
    cur_x = x
    for i, r in enumerate(ratios):
        sw = avail_w - (cur_x - x - gap * i) if i == n - 1 else max(60, int(round(avail_w * (r / total_r))))
        slots.append((cur_x, y, sw, h))
        cur_x += sw + gap
    return slots


def _split_col(x: int, y: int, w: int, h: int, ratios: list[float], gap: int) -> list[tuple[int, int, int, int]]:
    n = len(ratios)
    avail_h = h - gap * (n - 1)
    inv = [1.0 / max(0.25, r) for r in ratios]
    total_inv = sum(inv) or 1.0
    slots = []
    cur_y = y
    for i, iv in enumerate(inv):
        sh = avail_h - (cur_y - y - gap * i) if i == n - 1 else max(60, int(round(avail_h * (iv / total_inv))))
        slots.append((x, cur_y, w, sh))
        cur_y += sh + gap
    return slots


def _candidate_layouts(ratios: list[float], rect: tuple[int, int, int, int], gap: int):
    x, y, w, h = rect
    n = len(ratios)
    if n == 1:
        yield [0], [(x, y, w, h)]
        return
    if n == 2:
        yield [0, 1], _split_row(x, y, w, h, [ratios[0], ratios[1]], gap)
        yield [0, 1], _split_col(x, y, w, h, [ratios[0], ratios[1]], gap)
        return
    if n == 3:
        yield [0, 1, 2], _split_row(x, y, w, h, ratios, gap)
        for hero in range(3):
            others = [i for i in range(3) if i != hero]
            order = [hero, others[0], others[1]]
            rh = ratios[hero]
            ro = [ratios[others[0]], ratios[others[1]]]
            left_frac = max(0.34, min(0.56, rh / (rh + (ro[0] + ro[1]) / 2.6)))
            lw = int(round((w - gap) * left_frac))
            rw = w - gap - lw
            yield order, [(x, y, lw, h)] + _split_col(x + lw + gap, y, rw, h, ro, gap)
            yield [others[0], others[1], hero], _split_col(x, y, rw, h, ro, gap) + [(x + rw + gap, y, lw, h)]
            top_frac = max(0.38, min(0.58, (1.0 / rh) / ((1.0 / rh) + 1.0 / (ro[0] + ro[1]))))
            th = int(round((h - gap) * top_frac))
            bh = h - gap - th
            yield order, [(x, y, w, th)] + _split_row(x, y + th + gap, w, bh, ro, gap)
        return
    if n == 4:
        for perm in ((0, 1, 2, 3), (0, 2, 1, 3), (0, 3, 1, 2)):
            th = int(round((h - gap) * 0.5))
            bh = h - gap - th
            slots = (
                _split_row(x, y, w, th, [ratios[perm[0]], ratios[perm[1]]], gap)
                + _split_row(x, y + th + gap, w, bh, [ratios[perm[2]], ratios[perm[3]]], gap)
            )
            yield list(perm), slots
        for hero in range(4):
            others = [i for i in range(4) if i != hero]
            lw = int(round((w - gap) * 0.36))
            rw = w - gap - lw
            th = int(round((h - gap) * 0.48))
            bh = h - gap - th
            slots = (
                [(x, y, lw, h), (x + lw + gap, y, rw, th)]
                + _split_row(x + lw + gap, y + th + gap, rw, bh, [ratios[others[1]], ratios[others[2]]], gap)
            )
            yield [hero, others[0], others[1], others[2]], slots
        return
    if n == 5:
        for shift in range(5):
            perm = [(i + shift) % 5 for i in range(5)]
            th = int(round((h - gap) * 0.50))
            bh = h - gap - th
            yield perm, (
                _split_row(x, y, w, th, [ratios[perm[0]], ratios[perm[1]]], gap)
                + _split_row(x, y + th + gap, w, bh, [ratios[perm[2]], ratios[perm[3]], ratios[perm[4]]], gap)
            )
            lw = int(round((w - gap) * 0.35))
            rw = w - gap - lw
            yield perm, (
                [(x, y, lw, h)]
                + _split_row(x + lw + gap, y, rw, th, [ratios[perm[1]], ratios[perm[2]]], gap)
                + _split_row(x + lw + gap, y + th + gap, rw, bh, [ratios[perm[3]], ratios[perm[4]]], gap)
            )
        return
    if n == 6:
        for perm in (
            [0, 1, 2, 3, 4, 5],
            [0, 2, 4, 1, 3, 5],
            [0, 3, 1, 4, 2, 5],
            [1, 3, 5, 0, 2, 4],
        ):
            th = int(round((h - gap) * 0.50))
            bh = h - gap - th
            yield perm, (
                _split_row(x, y, w, th, [ratios[perm[0]], ratios[perm[1]], ratios[perm[2]]], gap)
                + _split_row(x, y + th + gap, w, bh, [ratios[perm[3]], ratios[perm[4]], ratios[perm[5]]], gap)
            )
        r1 = int(round((h - 2 * gap) / 3.0))
        r2 = r1
        r3 = h - 2 * gap - r1 - r2
        for perm in ([0, 1, 2, 3, 4, 5], [0, 3, 1, 4, 2, 5]):
            yield perm, (
                _split_row(x, y, w, r1, [ratios[perm[0]], ratios[perm[1]]], gap)
                + _split_row(x, y + r1 + gap, w, r2, [ratios[perm[2]], ratios[perm[3]]], gap)
                + _split_row(x, y + r1 + r2 + 2 * gap, w, r3, [ratios[perm[4]], ratios[perm[5]]], gap)
            )
        lw = int(round((w - gap) * 0.34))
        rw = w - gap - lw
        th = int(round((h - gap) * 0.50))
        bh = h - gap - th
        for hero in range(6):
            others = [i for i in range(6) if i != hero]
            perm = [hero] + others
            yield perm, (
                [(x, y, lw, h)]
                + _split_row(x + lw + gap, y, rw, th, [ratios[others[0]], ratios[others[1]]], gap)
                + _split_row(x + lw + gap, y + th + gap, rw, bh, [ratios[others[2]], ratios[others[3]], ratios[others[4]]], gap)
            )


def solve_collage(
    items: list[dict],
    gallery_rect: tuple[int, int, int, int],
    gap: int,
) -> tuple[list[dict], list[tuple[int, int, int, int]]]:
    cur = list(items)
    gx, gy, gw, gh = gallery_rect
    total_area = float(gw * gh)

    while len(cur) >= 1:
        ratios = [it["srgb"].width / it["srgb"].height for it in cur]
        best_score = -1.0
        best_order = None
        best_slots = None
        min_frac = 0.17 if len(cur) >= 6 else (0.21 if len(cur) == 5 else 0.24)
        for order, slots in _candidate_layouts(ratios, gallery_rect, gap):
            areas = []
            min_dim = 10**9
            for idx, (_sx, _sy, sw, sh) in zip(order, slots):
                cw, ch = _contain_size(ratios[idx], sw, sh)
                areas.append(cw * ch)
                min_dim = min(min_dim, cw, ch)
            if len(cur) >= 3 and min_dim < min(gw, gh) * min_frac:
                continue
            coverage = sum(areas) / total_area
            balance = (min(areas) / max(areas)) if max(areas) > 0 else 0.0
            score = coverage * (0.78 + 0.22 * balance)
            if score > best_score:
                best_score = score
                best_order = order
                best_slots = slots
        if best_order is not None and best_slots is not None:
            return [cur[i] for i in best_order], best_slots
        cur.pop()

    return items[:1], [gallery_rect]


# ---------------------------------------------------------------------------
# Spatial Gradient Control Points + Material You WCAG AA Theme Engine
# ---------------------------------------------------------------------------

def _srgb_to_lin(c: float) -> float:
    c = max(0.0, min(1.0, c / 255.0))
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def relative_luminance(rgb: tuple[float, float, float]) -> float:
    return 0.2126 * _srgb_to_lin(rgb[0]) + 0.7152 * _srgb_to_lin(rgb[1]) + 0.0722 * _srgb_to_lin(rgb[2])


def contrast_ratio(l1: float, l2: float) -> float:
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    return f"{max(0, min(255, int(rgb[0]))):02X}{max(0, min(255, int(rgb[1]))):02X}{max(0, min(255, int(rgb[2]))):02X}"


def hex_to_rgb(hex_str: str) -> tuple[int, int, int]:
    h = hex_str.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _hue_dist(h1: float, h2: float) -> float:
    d = abs(h1 - h2) % 1.0
    return min(d, 1.0 - d)


def _hue_lerp(h1: float, h2: float, t: float) -> float:
    diff = ((h2 - h1 + 0.5) % 1.0) - 0.5
    return (h1 + diff * t) % 1.0


def _extract_ambient_tones(img: Image.Image) -> list[tuple[float, float, float]]:
    small = img.resize((56, 56), Image.Resampling.BILINEAR).convert("RGB")
    quant = small.quantize(colors=10, method=Image.Quantize.MEDIANCUT)
    palette = quant.getpalette() or []
    counts = quant.getcolors() or []
    total = sum(c for c, _ in counts) or 1
    scored = []
    for count, idx in counts:
        r, g, b = palette[idx * 3: idx * 3 + 3]
        h, l, s = colorsys.rgb_to_hls(r / 255.0, g / 255.0, b / 255.0)
        frac = count / total
        if frac < 0.03 or l < 0.03 or l > 0.97:
            continue
        sat_boost = 0.20 + 0.80 * (min(s, 0.90) ** 0.72)
        lum_weight = 1.0 - abs(l - 0.50) * 0.65
        score = (0.20 + 0.80 * math.sqrt(frac)) * sat_boost * lum_weight
        scored.append((score, (h, l, s)))
    scored.sort(key=lambda x: x[0], reverse=True)
    if not scored:
        return [(0.60, 0.28, 0.30)]
    distinct = []
    for _, hls in scored:
        if all(_hue_dist(hls[0], prev[0]) > 0.07 or abs(hls[1] - prev[1]) > 0.22 for prev in distinct):
            distinct.append(hls)
        if len(distinct) >= 4:
            break
    return distinct or [scored[0][1]]


def _pick_distinct_tone(candidates: list[tuple[float, float, float]], existing_hues: list[float]):
    if not existing_hues or len(candidates) <= 1:
        return candidates[0]
    top = candidates[0]
    if all(_hue_dist(top[0], eh) >= 0.09 for eh in existing_hues):
        return top
    for cand in candidates[1:]:
        if cand[2] >= 0.12 and all(_hue_dist(cand[0], eh) >= 0.11 for eh in existing_hues):
            return cand
    return top


def _harmonize_hls(hls, anchor_hls, dark_mode: bool, pull_strength: float = 0.08) -> tuple[float, float, float]:
    h, l, s = hls
    ah, al, _ = anchor_hls
    h_out = _hue_lerp(h, ah, pull_strength)
    s_out = max(0.28 if dark_mode else 0.26, min(0.66 if dark_mode else 0.52, s * 0.92 + 0.18))
    if dark_mode:
        l_target = max(0.18, min(0.42, 0.17 + l * 0.28))
    else:
        l_target = max(0.58, min(0.82, 0.58 + l * 0.24))
    l_out = l_target * (1.0 - pull_strength * 0.3) + al * (pull_strength * 0.3)
    r, g, b = colorsys.hls_to_rgb(h_out, l_out, s_out)
    return (r * 255.0, g * 255.0, b * 255.0)


def extract_dominant_accent(img: Image.Image, fallback_hex: str = "FF83AB") -> tuple[int, int, int]:
    small = img.resize((64, 64), Image.Resampling.BILINEAR).convert("RGB")
    quant = small.quantize(colors=10, method=Image.Quantize.MEDIANCUT)
    palette = quant.getpalette() or []
    counts = quant.getcolors() or []
    total = sum(c for c, _ in counts) or 1
    best_score = -1.0
    best_rgb = None
    for count, idx in counts:
        r, g, b = palette[idx * 3: idx * 3 + 3]
        _h, l, s = colorsys.rgb_to_hls(r / 255.0, g / 255.0, b / 255.0)
        if s < 0.18 or l < 0.10 or l > 0.92:
            continue
        frac = count / total
        score = (s ** 1.4) * (0.25 + 0.75 * math.sqrt(frac)) * (1.0 - abs(l - 0.52))
        if score > best_score:
            best_score = score
            best_rgb = (r, g, b)
    return best_rgb if best_rgb is not None else hex_to_rgb(fallback_hex)


def tune_accent_for_contrast(rgb: tuple[int, int, int], bg_lum: float, dark_mode: bool, min_ratio: float = 4.6) -> str:
    h, l, s = colorsys.rgb_to_hls(rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0)
    s = max(0.45, min(0.88, s))
    step = 0.025 if dark_mode else -0.025
    cur_l = max(0.58, l) if dark_mode else min(0.42, l)
    for _ in range(36):
        rr, gg, bb = colorsys.hls_to_rgb(h, cur_l, s)
        cand = (round(rr * 255), round(gg * 255), round(bb * 255))
        if contrast_ratio(relative_luminance(cand), bg_lum) >= min_ratio:
            return rgb_to_hex(cand)
        cur_l = max(0.08, min(0.95, cur_l + step))
    rr, gg, bb = colorsys.hls_to_rgb(h, cur_l, s)
    return rgb_to_hex((round(rr * 255), round(gg * 255), round(bb * 255)))


def compute_spatial_gradient_and_theme(
    srgb_images: list[Image.Image],
    slots_phys: list[tuple[int, int, int, int]],
    monitor: dict,
    settings: dict,
    layout_mode: str = "hud_and_gallery",
) -> tuple[dict, dict]:
    """Compute GPU spatial gradient control points (max 8 anchors) and WCAG AA adaptive theme."""
    W, H = monitor["physical_w"], monitor["physical_h"]
    hud_rect, gallery_rect = compute_layout_geometry(monitor, settings, layout_mode=layout_mode)
    has_hud = (layout_mode != "gallery_only" and hud_rect[2] > 0)

    lums = []
    for img in srgb_images[:3]:
        tiny = img.resize((24, 24), Image.Resampling.BILINEAR).convert("RGB")
        px = _image_pixels(tiny)
        avg = (sum(p[0] for p in px) / len(px), sum(p[1] for p in px) / len(px), sum(p[2] for p in px) / len(px))
        lums.append(relative_luminance(avg))
    avg_lum = sum(lums) / max(1, len(lums))
    dark_mode = avg_lum <= 0.44

    raw_anchors = []
    used_hues: list[float] = []

    def _add_anchor(crop: Image.Image, nx: float, ny: float, weight: float):
        cands = _extract_ambient_tones(crop)
        chosen = _pick_distinct_tone(cands, used_hues)
        used_hues.append(chosen[0])
        raw_anchors.append((nx, ny, chosen, weight))

    if len(srgb_images) == 1:
        img = srgb_images[0]
        sx, sy, sw, sh = slots_phys[0]
        iw, ih = img.size
        zones = [
            (img.crop((0, 0, iw // 2, ih // 2)), (sx + sw * 0.20) / W, (sy + sh * 0.18) / H, 1.15),
            (img.crop((iw // 2, 0, iw, ih // 2)), (sx + sw * 0.85) / W, (sy + sh * 0.20) / H, 1.15),
            (img.crop((0, ih // 2, iw // 2, ih)), (sx + sw * 0.20) / W, (sy + sh * 0.84) / H, 1.10),
            (img.crop((iw // 2, ih // 2, iw, ih)), (sx + sw * 0.85) / W, (sy + sh * 0.84) / H, 1.10),
        ]
        for crop, nx, ny, weight in zones:
            _add_anchor(crop, nx, ny, weight)
    elif len(srgb_images) == 2:
        for img, (sx, sy, sw, sh) in zip(srgb_images, slots_phys):
            iw, ih = img.size
            nx = (sx + sw * 0.5) / W
            _add_anchor(img.crop((0, 0, iw, ih // 2)), nx, (sy + sh * 0.18) / H, 1.20)
            _add_anchor(img.crop((0, ih // 2, iw, ih)), nx, (sy + sh * 0.84) / H, 1.15)
    else:
        for img, (sx, sy, sw, sh) in zip(srgb_images, slots_phys):
            nx = (sx + sw * 0.5) / W
            ny = (sy + sh * 0.5) / H
            area_w = max(0.85, min(1.45, math.sqrt((sw * sh) / max(1.0, gallery_rect[2] * gallery_rect[3])) * 1.7))
            _add_anchor(img, nx, ny, area_w)

    ah, al, asat = raw_anchors[0][2]
    base_l = max(0.20, min(0.34, 0.20 + al * 0.16)) if dark_mode else max(0.62, min(0.79, 0.60 + al * 0.18))
    anchor_ref = (ah, base_l, max(0.30, min(0.55, asat * 0.88 + 0.12)))

    points = []
    for idx, (nx, ny, hls, w_pt) in enumerate(raw_anchors[:5]):
        r, g, b = _harmonize_hls(hls, anchor_ref, dark_mode, pull_strength=0.04 if idx == 0 else 0.08)
        points.append(dict(x=round(nx, 4), y=round(ny, 4), r=round(r / 255.0, 5), g=round(g / 255.0, 5), b=round(b / 255.0, 5), w=round(w_pt, 4)))

    if has_hud:
        hud_cx = (hud_rect[0] + hud_rect[2] * 0.36) / W
        hud_top_hls = raw_anchors[0][2]
        hud_bot_hls = raw_anchors[1][2] if len(raw_anchors) > 1 else raw_anchors[-1][2]
        for hy_pos, src_hls in ((0.22, hud_top_hls), (0.82, hud_bot_hls)):
            sh, _sl, ss = src_hls
            hl_t = max(0.13, min(0.25, base_l - 0.05)) if dark_mode else min(0.83, base_l + 0.05)
            hs_t = max(0.24, min(0.48, ss * 0.80 + 0.14))
            hr, hg, hb = colorsys.hls_to_rgb(sh, hl_t, hs_t)
            points.append(dict(x=round(hud_cx, 4), y=hy_pos, r=round(hr, 5), g=round(hg, 5), b=round(hb, 5), w=1.05))

    hud_right = (hud_rect[0] + hud_rect[2]) if has_hud else 0
    fade_end = min(W, hud_right + max(180, int(W * 0.12))) if has_hud else 0
    scrim_strength = 0.62 if has_hud else 0.0
    max_a = ((0.44 if dark_mode else 0.50) * scrim_strength) if has_hud else 0.0
    tint_rgb = (8.0, 12.0, 18.0) if dark_mode else (255.0, 255.0, 255.0)
    aspect = W / max(1, H)
    inv_2sig2 = 1.0 / (2.0 * 0.36 * 0.36)

    eval_rect = hud_rect if has_hud else gallery_rect
    samples = []
    for sy_i in range(6):
        ny = (eval_rect[1] + eval_rect[3] * (sy_i + 0.5) / 6.0) / H
        for sx_i in range(4):
            px_x = eval_rect[0] + eval_rect[2] * (sx_i + 0.5) / 4.0
            nx = px_x / W
            sr = sg = sb = sw_sum = 0.0
            for pt in points:
                dx = (nx - pt["x"]) * aspect
                dy = ny - pt["y"]
                wv = pt["w"] * math.exp(-(dx * dx + dy * dy) * inv_2sig2) + 1e-6
                sr += pt["r"] * 255.0 * wv
                sg += pt["g"] * 255.0 * wv
                sb += pt["b"] * 255.0 * wv
                sw_sum += wv
            cr, cg, cb = sr / sw_sum, sg / sw_sum, sb / sw_sum
            if px_x <= hud_right * 0.72:
                a = max_a
            else:
                u = (px_x - hud_right * 0.72) / max(1.0, fade_end - hud_right * 0.72)
                smooth = 1.0 - (3.0 * u * u - 2.0 * u * u * u)
                a = max_a * max(0.0, smooth)
            samples.append((
                cr * (1.0 - a) + tint_rgb[0] * a,
                cg * (1.0 - a) + tint_rgb[1] * a,
                cb * (1.0 - a) + tint_rgb[2] * a,
            ))
    avg_hud_rgb = (
        sum(p[0] for p in samples) / len(samples),
        sum(p[1] for p in samples) / len(samples),
        sum(p[2] for p in samples) / len(samples),
    )
    eff_lum = relative_luminance(avg_hud_rgb)

    if dark_mode:
        text_hex, muted_hex = "FFFFFF", "D6DFE8"
        warning_hex, critical_hex = "FFCF70", "FF667D"
        card_fill_alpha, card_stroke_alpha = 0.14, 0.52
    else:
        text_hex, muted_hex = "141A21", "384450"
        warning_hex, critical_hex = "A15C00", "BE123C"
        card_fill_alpha, card_stroke_alpha = 0.24, 0.44

    fallback_theme = settings.get("theme", {})
    raw_accent = extract_dominant_accent(srgb_images[0], fallback_theme.get("accent", "FF83AB"))
    accent_hex = tune_accent_for_contrast(raw_accent, eff_lum, dark_mode)
    text_cr = contrast_ratio(relative_luminance(hex_to_rgb(text_hex)), eff_lum)
    accent_cr = contrast_ratio(relative_luminance(hex_to_rgb(accent_hex)), eff_lum)

    gradient = dict(
        dark_mode=dark_mode,
        sigma=0.36,
        hud_right_norm=round(hud_right / W, 5),
        fade_end_norm=round(fade_end / W, 5),
        scrim_max_alpha=round(max_a, 5),
        anchors=points,
    )
    theme = dict(
        mode="dark" if dark_mode else "light",
        accent=accent_hex,
        text=text_hex,
        muted=muted_hex,
        warning=warning_hex,
        critical=critical_hex,
        card_fill_alpha=card_fill_alpha,
        card_stroke_alpha=card_stroke_alpha,
        luminance=round(eff_lum, 4),
        text_contrast=round(text_cr, 2),
        accent_contrast=round(accent_cr, 2),
    )
    return gradient, theme


# ---------------------------------------------------------------------------
# Per-Monitor Rotation Scheduler & Fair Single-Video Shuffle-Bag
# ---------------------------------------------------------------------------

class RotationScheduler:
    """Per-monitor countdown timer that freezes while occluded/paused and adds a calm reveal grace window."""

    def __init__(self, reveal_grace_seconds: float = 15.0):
        self.reveal_grace_seconds = float(reveal_grace_seconds)
        self.remaining: dict[str, float] = {}
        self.was_paused: dict[str, bool] = {}

    def trigger_now(self, monitor_name: str) -> None:
        self.remaining[monitor_name] = 0.0

    def reset(self, monitor_name: str, interval: float) -> None:
        self.remaining[monitor_name] = max(1.0, float(interval))

    def step(self, active_names: list[str], paused_names: set[str], interval: float, dt_sec: float) -> list[str]:
        due: list[str] = []
        dt_clamped = max(0.0, min(float(dt_sec), 5.0))
        grace = min(self.reveal_grace_seconds, max(1.0, float(interval)))
        for name in active_names:
            is_paused = name in paused_names
            if name not in self.remaining:
                self.remaining[name] = 0.0
                self.was_paused[name] = is_paused
                due.append(name)
                continue
            prev_paused = self.was_paused.get(name, False)
            self.was_paused[name] = is_paused
            if is_paused:
                continue
            if prev_paused and self.remaining[name] > 0.0:
                self.remaining[name] = max(self.remaining[name], grace)
                continue
            self.remaining[name] -= dt_clamped
            if self.remaining[name] <= 0.0:
                due.append(name)
        return due


def pick_fair_video_monitor(due_names: list[str], all_active_names: list[str], bag: list[str]) -> str | None:
    """Fair shuffle-bag monitor picker so videos distribute evenly across all active displays."""
    if not due_names:
        return None
    active_set = set(all_active_names)
    bag[:] = [m for m in bag if m in active_set]
    due_set = set(due_names)
    for idx, m in enumerate(bag):
        if m in due_set:
            return bag.pop(idx)
    refill = list(all_active_names)
    random.shuffle(refill)
    bag.extend(refill)
    for idx, m in enumerate(bag):
        if m in due_set:
            return bag.pop(idx)
    return random.choice(due_names)


# ---------------------------------------------------------------------------
# Cross-Platform Media Library Health & Cloud-Placeholder Diagnostics
# ---------------------------------------------------------------------------

WIN_ATTR_OFFLINE = 0x00001000
WIN_ATTR_RECALL_ON_OPEN = 0x00040000
WIN_ATTR_RECALL_ON_DATA_ACCESS = 0x00400000
WIN_CLOUD_PLACEHOLDER_MASK = (
    WIN_ATTR_OFFLINE | WIN_ATTR_RECALL_ON_OPEN | WIN_ATTR_RECALL_ON_DATA_ACCESS
)


def build_library_health(
    source_dir: str,
    *,
    folder_exists: bool = True,
    local_photos: int = 0,
    local_videos: int = 0,
    cloud_placeholders: int = 0,
    heic_count: int = 0,
    jpg_count: int = 0,
    using_demo_fallback: bool = False,
    platform_hint: str = "windows",
    truncated: bool = False,
) -> dict:
    """Build canonical library_health.json payload shared across Windows and Linux."""
    local_total = max(0, int(local_photos)) + max(0, int(local_videos))
    cloud_n = max(0, int(cloud_placeholders))
    heic_n = max(0, int(heic_count))
    jpg_n = max(0, int(jpg_count))
    is_linux = str(platform_hint or "").lower() == "linux"

    severity = "ok"
    warnings: list[str] = []

    if not folder_exists:
        severity = "warning"
        warnings.append("Photo folder not found (temporarily using built-in demo photos).")
    elif cloud_n > 0 and local_total == 0:
        severity = "warning"
        if is_linux:
            warnings.append(
                f"All {cloud_n:,} item(s) are Windows cloud-only placeholders (using demo photos). "
                "In Windows Explorer, right-click the iCloud Photos folder -> 'Always keep on this device' "
                "and wait for the solid green check."
            )
        else:
            warnings.append(
                f"All {cloud_n:,} item(s) are cloud-only iCloud placeholders (using demo photos until downloaded). "
                "Right-click the folder in Explorer -> 'Always keep on this device'."
            )
    elif cloud_n > 0:
        severity = "warning"
        if is_linux:
            warnings.append(
                f"Skipped {cloud_n:,} Windows cloud-only placeholder(s) unreadable on Linux NTFS "
                f"(playing {local_photos:,} local photos + {local_videos:,} videos). "
                "Enable 'Always keep on this device' in Windows Explorer to sync the rest."
            )
        else:
            warnings.append(
                f"Skipped {cloud_n:,} cloud-only placeholder(s) not yet downloaded locally "
                f"(playing {local_photos:,} local photos + {local_videos:,} videos meanwhile). "
                "Enable 'Always keep on this device' in Explorer for full library access."
            )
    elif local_total == 0:
        severity = "warning"
        warnings.append("No readable photos or videos found in this folder (using built-in demo photos).")

    if folder_exists and "icloud" in str(source_dir or "").lower() and jpg_n >= 10 and heic_n == 0:
        warnings.append(
            "Only JPEG photos detected in iCloud folder (no HEIC). Enable 'Download High Efficiency format photos "
            "and videos' in iCloud for Windows to preserve Apple HDR & Display P3."
        )
        if severity == "ok":
            severity = "info"

    plus = "+" if truncated else ""
    if warnings:
        summary = warnings[0]
    elif heic_n > 0:
        summary = f"Ready: {local_photos:,}{plus} local photos ({heic_n:,} HEIC) · {local_videos:,}{plus} videos"
    else:
        summary = f"Ready: {local_photos:,}{plus} local photos · {local_videos:,}{plus} videos"

    return dict(
        source_dir=str(source_dir or ""),
        folder_exists=bool(folder_exists),
        local_photos=int(local_photos),
        local_videos=int(local_videos),
        cloud_placeholders=cloud_n,
        heic_count=heic_n,
        jpg_count=jpg_n,
        using_demo_fallback=bool(using_demo_fallback),
        truncated=bool(truncated),
        severity=severity,
        summary=summary,
        warnings=warnings,
        updated_at=time.time(),
    )
