#!/usr/bin/env python3
"""LuminaDesk v2.0 HiDPI Widget Foreground Renderer (Track A Declarative + Track B custom_image).

Renders ONLY the crisp foreground typography, progress rings/bars, sparklines, rounded action
buttons, or Track B custom_image onto a premultiplied RGBA buffer matching any Grid widget card
rectangle (small / medium / large / extraLarge / custom). The GPU Apple Liquid Glass shader
(PSGlass) draws the refracting translucent glass substrate beneath it.

Pure Python + Pillow (100% Smart App Control compliant, zero WebView / Chromium overhead).
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageOps

from hud_canvas import (
    DEFAULT_THEME,
    FontBank,
    _hex_rgba,
    _premultiply_rgba_bytes,
)
from widget_schema import MAX_CUSTOM_IMAGE_BYTES, MAX_CUSTOM_IMAGE_DIM
from workspace_paths import is_safe_relative_path, resolve_safe_subpath


def _tone_hex(theme: dict[str, Any], tone: str | None) -> str:
    t = str(tone or "normal").lower()
    if t == "critical":
        return str(theme.get("critical", DEFAULT_THEME["critical"]))
    if t == "warning":
        return str(theme.get("warning", DEFAULT_THEME["warning"]))
    if t == "accent":
        return str(theme.get("accent", DEFAULT_THEME["accent"]))
    if t == "muted":
        return str(theme.get("muted", DEFAULT_THEME["muted"]))
    return str(theme.get("text", DEFAULT_THEME["text"]))


def _text_size(draw: ImageDraw.ImageDraw, text: str, font) -> tuple[float, float]:
    """Return (ink_width, full_line_bottom) so vertical advances never overlap top bearings."""
    if not text:
        return (0.0, 0.0)
    try:
        bb = draw.textbbox((0, 0), text, font=font)
        return (float(bb[2] - bb[0]), float(max(bb[3], bb[3] - bb[1])))
    except Exception:
        return (float(len(text) * 8), 16.0)


def _text_centered_offset(draw: ImageDraw.ImageDraw, text: str, font, box_w: float, box_h: float) -> tuple[float, float]:
    try:
        bb = draw.textbbox((0, 0), text, font=font)
        tw = float(bb[2] - bb[0])
        th = float(bb[3] - bb[1])
        return ((box_w - tw) * 0.5 - float(bb[0]), (box_h - th) * 0.5 - float(bb[1]))
    except Exception:
        return (4.0, 2.0)


def _truncate_text(draw: ImageDraw.ImageDraw, text: str, font, max_w: float) -> str:
    s = str(text or "")
    if max_w <= 8 or not s:
        return ""
    w, _ = _text_size(draw, s, font)
    if w <= max_w:
        return s
    ell = "…"
    lo, hi = 0, len(s)
    best = ell
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = s[:mid].rstrip() + ell
        cw, _ = _text_size(draw, cand, font)
        if cw <= max_w:
            best = cand
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def _wrap_lines(draw: ImageDraw.ImageDraw, text: str, font, max_w: float, max_lines: int = 3) -> list[str]:
    raw = str(text or "").strip()
    if not raw or max_w <= 12:
        return []
    out: list[str] = []
    for para in raw.splitlines():
        words = para.split()
        if not words:
            continue
        cur = words[0]
        for word in words[1:]:
            cand = f"{cur} {word}"
            cw, _ = _text_size(draw, cand, font)
            if cw <= max_w:
                cur = cand
            else:
                out.append(_truncate_text(draw, cur, font, max_w))
                cur = word
                if len(out) >= max_lines:
                    return out[:max_lines]
        out.append(_truncate_text(draw, cur, font, max_w))
        if len(out) >= max_lines:
            return out[:max_lines]
    return out[:max_lines]


def _draw_shadow_text(
    draw: ImageDraw.ImageDraw,
    xy: tuple[float, float],
    text: str,
    font,
    color_rgba: tuple[int, int, int, int],
    dark_mode: bool,
) -> None:
    if not text:
        return
    sh = (0, 0, 0, 108) if dark_mode else (255, 255, 255, 115)
    draw.text((xy[0], xy[1] + 1.0), text, font=font, fill=sh)
    draw.text(xy, text, font=font, fill=color_rgba)


def _draw_ring(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    radius: float,
    progress: float,
    fg_rgba: tuple[int, int, int, int],
    track_rgba: tuple[int, int, int, int],
    stroke: int,
) -> None:
    bbox = [cx - radius, cy - radius, cx + radius, cy + radius]
    draw.ellipse(bbox, outline=track_rgba, width=stroke)
    clamped = max(0.0, min(1.0, float(progress)))
    if clamped > 0.005:
        draw.arc(bbox, start=-90.0, end=-90.0 + 360.0 * clamped, fill=fg_rgba, width=stroke)


def _draw_progress_track(
    draw: ImageDraw.ImageDraw,
    x0: float,
    y0: float,
    w: float,
    h: float,
    progress: float,
    fg_rgba: tuple[int, int, int, int],
    track_rgba: tuple[int, int, int, int],
) -> None:
    r = max(1.0, h * 0.5)
    draw.rounded_rectangle([x0, y0, x0 + w, y0 + h], radius=r, fill=track_rgba)
    clamped = max(0.0, min(1.0, float(progress)))
    fw = max(h, w * clamped) if clamped > 0.005 else 0.0
    if fw > 0.0:
        draw.rounded_rectangle([x0, y0, x0 + min(w, fw), y0 + h], radius=r, fill=fg_rgba)


def _render_custom_image_card(
    w_px: int,
    h_px: int,
    output: dict[str, Any],
    *,
    scale: float,
    corner_radius_px: int,
    widget_dir: Path | None,
    cache_dir: Path | None,
    fonts: FontBank,
    theme: dict[str, Any],
    dark_mode: bool,
) -> tuple[int, int, bytes, list[dict[str, Any]]]:
    img_cfg = output.get("image") if isinstance(output.get("image"), dict) else {}
    rel_path = str(img_cfg.get("path") or "")
    fit = str(img_cfg.get("fit") or "contain").lower()
    pad_px = max(0, int(round(float(img_cfg.get("padding_pt") or 0.0) * scale)))

    roots = [r for r in (widget_dir, cache_dir) if r is not None]
    resolved: Path | None = None
    if is_safe_relative_path(rel_path):
        for root in roots:
            cand = resolve_safe_subpath(rel_path, [root])
            if cand is not None and cand.is_file():
                resolved = cand
                break

    error_reason = ""
    src_im: Image.Image | None = None
    if resolved is None:
        error_reason = "Image not found or path blocked"
    elif resolved.stat().st_size > MAX_CUSTOM_IMAGE_BYTES:
        error_reason = "Image exceeds 4 MB limit"
    else:
        try:
            with Image.open(resolved) as loaded:
                if loaded.width > MAX_CUSTOM_IMAGE_DIM or loaded.height > MAX_CUSTOM_IMAGE_DIM:
                    error_reason = f"Image exceeds {MAX_CUSTOM_IMAGE_DIM}px limit"
                else:
                    src_im = loaded.convert("RGBA")
        except Exception:
            error_reason = "Failed to decode image"

    if src_im is None:
        fallback = {
            "schema_version": 2,
            "render_mode": "declarative",
            "updated_at": float(output.get("updated_at") or 0.0),
            "status": "error",
            "header": {"title": "IMAGE", "badge": {"text": "ERROR", "tone": "critical"}},
            "blocks": [{"type": "text_block", "title": "Image Rejected", "body": error_reason, "tone": "muted"}],
        }
        return render_widget_card(
            w_px, h_px, fallback,
            scale=scale, corner_radius_px=corner_radius_px,
            fonts=fonts, theme=theme,
            widget_dir=widget_dir, cache_dir=cache_dir,
        )

    canvas = Image.new("RGBA", (w_px, h_px), (0, 0, 0, 0))
    inner_w = max(8, w_px - pad_px * 2)
    inner_h = max(8, h_px - pad_px * 2)

    if fit == "cover":
        fitted = ImageOps.fit(src_im, (inner_w, inner_h), Image.Resampling.LANCZOS)
        ox, oy = pad_px, pad_px
    elif fit == "fill":
        fitted = src_im.resize((inner_w, inner_h), Image.Resampling.LANCZOS)
        ox, oy = pad_px, pad_px
    else:
        fitted = ImageOps.contain(src_im, (inner_w, inner_h), Image.Resampling.LANCZOS)
        ox = pad_px + (inner_w - fitted.width) // 2
        oy = pad_px + (inner_h - fitted.height) // 2

    canvas.alpha_composite(fitted, (ox, oy))

    # Clip to card rounded rectangle so Track B image respects Liquid Glass bezel
    mask = Image.new("L", (w_px, h_px), 0)
    mdraw = ImageDraw.Draw(mask)
    r_inner = max(4, min(corner_radius_px, min(w_px, h_px) // 2))
    mdraw.rounded_rectangle([0, 0, w_px - 1, h_px - 1], radius=r_inner, fill=255)
    r_ch, g_ch, b_ch, a_ch = canvas.split()
    from PIL import ImageChops
    clipped_a = ImageChops.multiply(a_ch, mask)
    clipped = Image.merge("RGBA", (r_ch, g_ch, b_ch, clipped_a))
    return (w_px, h_px, _premultiply_rgba_bytes(clipped), [])


def render_widget_card(
    w_px: int,
    h_px: int,
    output: dict[str, Any],
    *,
    scale: float = 1.0,
    corner_radius_px: int = 22,
    fonts: FontBank,
    theme: dict[str, Any] | None = None,
    widget_dir: Path | None = None,
    cache_dir: Path | None = None,
    hovered_action_id: str | None = None,
    pressed_action_id: str | None = None,
) -> tuple[int, int, bytes, list[dict[str, Any]]]:
    """Render one v2 widget_output.json card to premultiplied RGBA bytes.

    Returns (w_px, h_px, premul_rgba_bytes, action_rects), where each action_rect is:
      {"id": str, "rect": (x, y, w, h), "action": dict}
    in card-local physical pixels.
    """
    w_px = max(48, int(w_px))
    h_px = max(48, int(h_px))
    s = max(0.75, float(scale))
    th = {**DEFAULT_THEME, **(theme or {})}
    dark_mode = str(th.get("mode", "dark")).lower() != "light"

    if str(output.get("render_mode") or "declarative") == "custom_image":
        return _render_custom_image_card(
            w_px, h_px, output,
            scale=s, corner_radius_px=corner_radius_px,
            widget_dir=widget_dir, cache_dir=cache_dir,
            fonts=fonts, theme=th, dark_mode=dark_mode,
        )

    img = Image.new("RGBA", (w_px, h_px), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img, "RGBA")
    action_rects: list[dict[str, Any]] = []

    pad_x = max(14, int(round(20 * s)))
    pad_y = max(12, int(round(16 * s)))
    inner_w = max(24, w_px - pad_x * 2)
    cur_y = float(pad_y)
    bottom_limit = float(h_px - pad_y)

    text_hex = str(th.get("text", DEFAULT_THEME["text"]))
    muted_hex = str(th.get("muted", DEFAULT_THEME["muted"]))
    track_rgba = _hex_rgba(text_hex, 0.20 if dark_mode else 0.14)

    # 1. Optional Header (Title + Badge Pill)
    header = output.get("header")
    if isinstance(header, dict):
        hdr_title = str(header.get("title") or "").strip().upper()
        badge = header.get("badge") if isinstance(header.get("badge"), dict) else None
        f_hdr = fonts.get("Metropolis", 12.5 * s, bold=True, text=hdr_title)
        badge_w = 0.0
        hdr_h = max(18.0 * s, _text_size(draw, hdr_title or "A", f_hdr)[1])

        if badge and str(badge.get("text") or "").strip():
            btxt = str(badge["text"]).strip()
            btone_hex = _tone_hex(th, badge.get("tone"))
            f_badge = fonts.get("Carlito", 11.5 * s, bold=True, text=btxt)
            btw, bth = _text_size(draw, btxt, f_badge)
            bpad_x = max(7.0, 9.0 * s)
            bw = btw + bpad_x * 2
            bh = max(20.0 * s, bth + 4.0 * s)
            bx = w_px - pad_x - bw
            by = cur_y + max(0.0, (hdr_h - bh) * 0.5)
            draw.rounded_rectangle(
                [bx, by, bx + bw, by + bh],
                radius=bh * 0.5,
                fill=_hex_rgba(btone_hex, 0.24),
                outline=_hex_rgba(btone_hex, 0.78),
                width=max(1, int(round(1.2 * s))),
            )
            ox, oy = _text_centered_offset(draw, btxt, f_badge, bw, bh)
            draw.text(
                (bx + ox, by + oy),
                btxt,
                font=f_badge,
                fill=_hex_rgba(btone_hex, 1.0),
            )
            badge_w = bw + 8.0 * s
            hdr_h = max(hdr_h, bh)

        if hdr_title:
            avail_tw = max(20.0, inner_w - badge_w)
            t_drawn = _truncate_text(draw, hdr_title, f_hdr, avail_tw)
            _draw_shadow_text(draw, (pad_x, cur_y), t_drawn, f_hdr, _hex_rgba(muted_hex, 0.94), dark_mode)

        cur_y += hdr_h + max(8.0, 10.0 * s)

    # 2. Separate trailing action_row so buttons pin cleanly to bottom of card
    blocks = [b for b in (output.get("blocks") or []) if isinstance(b, dict)]
    pinned_action: dict[str, Any] | None = None
    body_blocks: list[dict[str, Any]] = []
    for idx_b, blk in enumerate(blocks):
        if blk.get("type") == "action_row" and idx_b == len(blocks) - 1 and pinned_action is None:
            pinned_action = blk
        else:
            body_blocks.append(blk)

    action_reserve_h = 0.0
    if pinned_action is not None:
        action_reserve_h = max(30.0, 36.0 * s) + max(8.0, 10.0 * s)
    content_bottom = max(cur_y + 16.0, bottom_limit - action_reserve_h)

    compact_card = (h_px < int(round(215 * s)))
    solo_hero_metric = (len(body_blocks) == 1 and body_blocks[0].get("type") == "metric_row" and pinned_action is None)

    # 3. Render Body Blocks
    for blk in body_blocks:
        if cur_y >= content_bottom - 6.0:
            break
        btype = blk.get("type")

        if btype == "metric_row":
            items = [it for it in (blk.get("items") or []) if isinstance(it, dict)][:2]
            if not items:
                continue
            n = len(items)
            col_gap = max(12.0, 16.0 * s)
            col_w = (inner_w - col_gap * (n - 1)) / n
            if n == 1 and solo_hero_metric:
                val_sz = (46.0 if not compact_card else 40.0) * s
                lbl_sz = 14.0 * s
                sub_sz = 13.0 * s
            elif n == 1:
                val_sz = (34.0 if not compact_card else 29.0) * s
                lbl_sz = 13.0 * s
                sub_sz = 12.5 * s
            else:
                val_sz = (30.0 if not compact_card else 25.0) * s
                lbl_sz = 13.0 * s
                sub_sz = 12.0 * s
            row_max_h = 0.0

            for idx_i, it in enumerate(items):
                ix = pad_x + idx_i * (col_w + col_gap)
                lbl = str(it.get("label") or "")
                val = str(it.get("value") or "--")
                sub = str(it.get("sub") or "")
                tone_hex = _tone_hex(th, it.get("tone"))
                has_ring = isinstance(it.get("ring"), (int, float))
                has_prog = isinstance(it.get("progress"), (int, float))

                ring_pad = 0.0
                if has_ring and col_w >= 95 * s:
                    ring_r = max(12.0, 16.0 * s)
                    ring_cx = ix + col_w - ring_r - 2.0 * s
                    ring_cy = cur_y + ring_r + 8.0 * s
                    _draw_ring(
                        draw, ring_cx, ring_cy, ring_r, float(it["ring"]),
                        _hex_rgba(tone_hex, 1.0), track_rgba,
                        max(2, int(round(4.5 * s))),
                    )
                    ring_pad = ring_r * 2.0 + 10.0 * s

                text_w = max(24.0, col_w - ring_pad)
                f_val = fonts.get("League Spartan", val_sz, bold=True, text=val)
                f_lbl = fonts.get("Carlito", lbl_sz, bold=False, text=lbl)
                f_sub = fonts.get("Carlito", sub_sz, bold=False, text=sub)

                y_ptr = cur_y
                if lbl:
                    dlbl = _truncate_text(draw, lbl, f_lbl, text_w)
                    _draw_shadow_text(draw, (ix, y_ptr), dlbl, f_lbl, _hex_rgba(muted_hex, 0.92), dark_mode)
                    y_ptr += _text_size(draw, dlbl, f_lbl)[1] + 5.0 * s

                dval = _truncate_text(draw, val, f_val, text_w)
                _draw_shadow_text(draw, (ix, y_ptr), dval, f_val, _hex_rgba(tone_hex, 1.0), dark_mode)
                y_ptr += _text_size(draw, dval, f_val)[1] + 5.0 * s

                if sub:
                    dsub = _truncate_text(draw, sub, f_sub, text_w)
                    _draw_shadow_text(draw, (ix, y_ptr), dsub, f_sub, _hex_rgba(muted_hex, 0.88), dark_mode)
                    y_ptr += _text_size(draw, dsub, f_sub)[1] + 6.0 * s

                if has_prog and not has_ring:
                    bar_h = max(5.0, 6.5 * s)
                    _draw_progress_track(
                        draw, ix, y_ptr + 2.0 * s, col_w, bar_h, float(it["progress"]),
                        _hex_rgba(tone_hex, 0.96), track_rgba,
                    )
                    y_ptr += bar_h + 8.0 * s

                row_max_h = max(row_max_h, y_ptr - cur_y)
            cur_y += row_max_h + max(8.0, 10.0 * s)

        elif btype == "progress_bar":
            lbl = str(blk.get("label") or "")
            v_lbl = str(blk.get("value_label") or "")
            prog = float(blk.get("progress") or 0.0)
            tone_hex = _tone_hex(th, blk.get("tone"))
            f_p = fonts.get("Carlito", 12.5 * s, bold=True, text=lbl + v_lbl)
            vw, vh = _text_size(draw, v_lbl, f_p)
            if lbl:
                dl = _truncate_text(draw, lbl, f_p, max(20.0, inner_w - vw - 8.0 * s))
                _draw_shadow_text(draw, (pad_x, cur_y), dl, f_p, _hex_rgba(muted_hex, 0.92), dark_mode)
            if v_lbl:
                _draw_shadow_text(draw, (w_px - pad_x - vw, cur_y), v_lbl, f_p, _hex_rgba(tone_hex, 1.0), dark_mode)
            cur_y += max(16.0 * s, vh) + 5.0 * s
            bar_h = max(5.5, 7.0 * s)
            _draw_progress_track(draw, pad_x, cur_y, inner_w, bar_h, prog, _hex_rgba(tone_hex, 0.96), track_rgba)
            cur_y += bar_h + max(9.0, 11.0 * s)

        elif btype == "sparkline":
            vals = [float(v) for v in (blk.get("values") or []) if isinstance(v, (int, float)) and math.isfinite(float(v))][:60]
            if not vals:
                continue
            tone_hex = _tone_hex(th, blk.get("tone", "accent"))
            lbl = str(blk.get("label") or "")
            if lbl:
                f_sl = fonts.get("Carlito", 11.5 * s, bold=False, text=lbl)
                _draw_shadow_text(draw, (pad_x, cur_y), _truncate_text(draw, lbl, f_sl, inner_w), f_sl, _hex_rgba(muted_hex, 0.88), dark_mode)
                cur_y += _text_size(draw, lbl, f_sl)[1] + 5.0 * s

            chart_h = min(max(26.0, 42.0 * s), max(20.0, content_bottom - cur_y - 6.0))
            lo, hi = min(vals), max(vals)
            span = max(1e-6, hi - lo)
            pts: list[tuple[float, float]] = []
            n_v = len(vals)
            for idx_v, v in enumerate(vals):
                px = pad_x + (inner_w * idx_v / max(1, n_v - 1)) if n_v > 1 else pad_x + inner_w * 0.5
                norm = (v - lo) / span if hi > lo else 0.5
                py = cur_y + chart_h - 3.0 * s - norm * (chart_h - 6.0 * s)
                pts.append((px, py))

            if len(pts) >= 2:
                poly = [(pts[0][0], cur_y + chart_h)] + pts + [(pts[-1][0], cur_y + chart_h)]
                draw.polygon(poly, fill=_hex_rgba(tone_hex, 0.18))
                draw.line(pts, fill=_hex_rgba(tone_hex, 0.96), width=max(2, int(round(2.2 * s))), joint="curve")
            lx, ly = pts[-1]
            dr = max(2.5, 3.2 * s)
            draw.ellipse([lx - dr, ly - dr, lx + dr, ly + dr], fill=_hex_rgba(tone_hex, 1.0))
            cur_y += chart_h + max(8.0, 10.0 * s)

        elif btype == "key_value_list":
            rows = [r for r in (blk.get("rows") or []) if isinstance(r, dict)][:6]
            f_k = fonts.get("Carlito", 13.0 * s, bold=False, text="A")
            row_step = max(21.0 * s, _text_size(draw, "Ag", f_k)[1] + 8.0 * s)
            for row in rows:
                if cur_y + row_step * 0.7 > content_bottom:
                    break
                k_txt = str(row.get("key") or "")
                v_txt = str(row.get("value") or "")
                fk = fonts.get("Carlito", 12.5 * s, bold=False, text=k_txt)
                fv = fonts.get("Carlito", 13.5 * s, bold=True, text=v_txt)
                v_tone = _tone_hex(th, row.get("tone"))

                kw_raw, _ = _text_size(draw, k_txt, fk)
                k_max = min(inner_w * 0.44, kw_raw + 4.0)
                v_max = max(24.0, inner_w - k_max - 10.0 * s)
                dk = _truncate_text(draw, k_txt, fk, k_max)
                dv = _truncate_text(draw, v_txt, fv, v_max)
                vw, _ = _text_size(draw, dv, fv)
                _draw_shadow_text(draw, (pad_x, cur_y), dk, fk, _hex_rgba(muted_hex, 0.90), dark_mode)
                _draw_shadow_text(draw, (w_px - pad_x - vw, cur_y), dv, fv, _hex_rgba(v_tone, 1.0), dark_mode)
                cur_y += row_step
            cur_y += max(5.0, 7.0 * s)

        elif btype == "text_block":
            title_t = str(blk.get("title") or "").strip()
            body_t = str(blk.get("body") or "").strip()
            tone_hex = _tone_hex(th, blk.get("tone"))
            if title_t:
                ft = fonts.get("Carlito", 15.5 * s, bold=True, text=title_t)
                dt_str = _truncate_text(draw, title_t, ft, inner_w)
                _draw_shadow_text(draw, (pad_x, cur_y), dt_str, ft, _hex_rgba(text_hex, 1.0), dark_mode)
                cur_y += _text_size(draw, dt_str, ft)[1] + 5.0 * s
            if body_t:
                fb = fonts.get("Carlito", 13.0 * s, bold=False, text=body_t)
                lines = _wrap_lines(draw, body_t, fb, inner_w, max_lines=3)
                line_h = max(17.0 * s, _text_size(draw, "Ag", fb)[1] + 4.0 * s)
                for ln in lines:
                    if cur_y + line_h * 0.6 > content_bottom:
                        break
                    _draw_shadow_text(draw, (pad_x, cur_y), ln, fb, _hex_rgba(tone_hex, 0.92), dark_mode)
                    cur_y += line_h
            cur_y += max(5.0, 7.0 * s)

        elif btype == "action_row":
            # Inline action_row if not last block
            cur_y = _draw_action_row(
                draw, blk, pad_x, cur_y, inner_w, max(26.0, 32.0 * s), s,
                fonts, th, dark_mode, hovered_action_id, pressed_action_id, action_rects,
            ) + max(6.0, 8.0 * s)

    # 4. Pinned bottom action_row (strictly clamped inside card bounds)
    if pinned_action is not None:
        btn_h = min(max(24.0, 34.0 * s), max(24.0, bottom_limit - pad_y))
        btn_y = max(float(pad_y), bottom_limit - btn_h)
        _draw_action_row(
            draw, pinned_action, pad_x, btn_y, inner_w, btn_h, s,
            fonts, th, dark_mode, hovered_action_id, pressed_action_id, action_rects,
        )

    return (w_px, h_px, _premultiply_rgba_bytes(img), action_rects)


def _draw_action_row(
    draw: ImageDraw.ImageDraw,
    blk: dict[str, Any],
    x0: float,
    y0: float,
    total_w: float,
    btn_h: float,
    scale: float,
    fonts: FontBank,
    theme: dict[str, Any],
    dark_mode: bool,
    hovered_action_id: str | None,
    pressed_action_id: str | None,
    out_rects: list[dict[str, Any]],
) -> float:
    buttons = [b for b in (blk.get("buttons") or []) if isinstance(b, dict)][:2]
    if not buttons:
        return y0
    gap = max(8.0, 10.0 * scale)
    bw = (total_w - gap * (len(buttons) - 1)) / len(buttons)
    text_hex = str(theme.get("text", DEFAULT_THEME["text"]))
    accent_hex = str(theme.get("accent", DEFAULT_THEME["accent"]))

    for i, btn in enumerate(buttons):
        bid = str(btn.get("id") or f"btn_{i}")
        label = str(btn.get("label") or bid)
        action = btn.get("action") if isinstance(btn.get("action"), dict) else {}
        bx = x0 + i * (bw + gap)
        is_hov = (hovered_action_id == bid)
        is_prs = (pressed_action_id == bid)
        fill_hex = accent_hex if (is_hov or is_prs) else text_hex
        fill_a = 0.34 if is_prs else (0.24 if is_hov else (0.14 if dark_mode else 0.16))
        stroke_a = 0.85 if (is_hov or is_prs) else 0.38
        rad = min(btn_h * 0.5, 14.0 * scale)

        draw.rounded_rectangle(
            [bx, y0, bx + bw, y0 + btn_h],
            radius=rad,
            fill=_hex_rgba(fill_hex, fill_a),
            outline=_hex_rgba(fill_hex, stroke_a),
            width=max(1, int(round(1.1 * scale))),
        )
        fb = fonts.get("Carlito", 13.0 * scale, bold=True, text=label)
        dl = _truncate_text(draw, label, fb, max(16.0, bw - 14.0 * scale))
        ox, oy = _text_centered_offset(draw, dl, fb, bw, btn_h)
        _draw_shadow_text(draw, (bx + ox, y0 + oy), dl, fb, _hex_rgba(text_hex, 1.0), dark_mode)

        out_rects.append({
            "id": bid,
            "rect": (int(round(bx)), int(round(y0)), int(round(bw)), int(round(btn_h))),
            "action": action,
        })
    return y0 + btn_h
