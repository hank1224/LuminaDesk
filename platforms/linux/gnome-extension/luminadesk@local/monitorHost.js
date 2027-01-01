// LuminaDesk Per-Monitor Gallery & HUD Host (GNOME Shell 46-50)
// Supports both 'hud_and_gallery' (left Liquid Glass HUD + right collage) and
// 'gallery_only' (full-bleed zero-whitespace collage).

import Cairo from 'cairo';
import Clutter from 'gi://Clutter';
import Cogl from 'gi://Cogl';
import GdkPixbuf from 'gi://GdkPixbuf';
import GLib from 'gi://GLib';
import St from 'gi://St';

import {
    BTN_AUDIO,
    BTN_NEXT,
    DEFAULT_THEME,
    DESIGN_H,
    DESIGN_W,
    HUD_GLASS_CARDS,
    paintDashboard,
    resolveCardLevels,
} from './hudPainter.js';
import {
    CardRimContent,
    CardShadowContent,
    LiquidGlassCardContent,
    SpatialGradientContent,
    glassStyleToId,
    hexToRgb01,
} from './shaders.js';
import {VideoHolder, contentActor} from './videoBridge.js';

function getCoglContext() {
    try {
        return global.stage?.get_context?.()?.get_backend?.()?.get_cogl_context?.() ?? null;
    } catch (_e) {
        return null;
    }
}

export class MonitorGalleryHost {
    constructor(monitor, connector, layoutMode, hdrColorStateCache, callbacks) {
        this.monitor = monitor;
        this.connector = connector;
        this.layoutMode = layoutMode;
        this._hdrColorStates = hdrColorStateCache;
        this._callbacks = callbacks;

        this._settings = {};
        this._state = {};
        this._frame = null;
        this._lastFrameTs = null;
        this._lastFadeSeq = -1;
        this._hasInitialFrame = false;
        this._crossfadeSeq = 0;

        this._selectedIdx = 0;
        this._isFocusedHost = true;
        this._hoveredCardIdx = -1;
        this._hoveredBtn = null;
        this._pressedBtn = null;
        this._cursorLocalX = -9999;
        this._cursorLocalY = -9999;

        this._hudGeom = {x: 0, y: 0, w: DESIGN_W, h: DESIGN_H, scale: 1.0};
        this._useGpuShaders = false;
        this._glassCards = new Map();
        this._glassActors = [];

        this._backCardActors = [];
        this._frontCardActors = [];
        this._hiddenPosterActor = null;

        this._buildActors();
    }

    _getHdrColorState(csName = 'p3', trcName = 'pq') {
        const key = `${csName}:${trcName}`;
        if (this._hdrColorStates.has(key))
            return this._hdrColorStates.get(key);
        try {
            const ctx = global.stage?.get_context?.();
            if (!ctx || typeof Clutter.ColorStateParams?.new !== 'function')
                return null;
            const cs = csName === 'bt2020'
                ? Clutter.Colorspace.BT2020
                : (csName === 'srgb' ? Clutter.Colorspace.SRGB : Clutter.Colorspace.P3);
            const trc = trcName === 'linear' ? Clutter.TransferFunction.LINEAR : Clutter.TransferFunction.PQ;
            const state = Clutter.ColorStateParams.new(ctx, cs, trc);
            this._hdrColorStates.set(key, state);
            return state;
        } catch (e) {
            console.warn(`[luminadesk] ColorStateParams(${key}) unavailable: ${e}`);
            return null;
        }
    }

    _buildActors() {
        const coglCtx = getCoglContext();
        this._useGpuShaders = Boolean(coglCtx);

        this.container = new St.Widget({
            reactive: false,
            can_focus: false,
            clip_to_allocation: true,
            visible: false,
        });

        this._bgBack = new Clutter.Actor({reactive: false, x: 0, y: 0, opacity: 255});
        this._bgFront = new Clutter.Actor({reactive: false, x: 0, y: 0, opacity: 0});
        if (this._useGpuShaders) {
            try {
                this._bgBackContent = new SpatialGradientContent(coglCtx);
                this._bgFrontContent = new SpatialGradientContent(coglCtx);
                this._bgBack.set_content(this._bgBackContent);
                this._bgFront.set_content(this._bgFrontContent);
                // Cache static RBF backdrop in a Mutter offscreen FBO so 60fps video playback
                // never re-runs the full-screen 8-anchor Gaussian shader on every stage frame.
                if (typeof this._bgBack.set_offscreen_redirect === 'function' && Clutter.OffscreenRedirect?.ALWAYS !== undefined)
                    this._bgBack.set_offscreen_redirect(Clutter.OffscreenRedirect.ALWAYS);
            } catch (e) {
                console.warn(`[luminadesk] GPU gradient shader fallback: ${e}`);
                this._useGpuShaders = false;
            }
        }

        this._cardsBackGroup = new Clutter.Actor({reactive: false, x: 0, y: 0, opacity: 255});
        this._cardsFrontGroup = new Clutter.Actor({reactive: false, x: 0, y: 0, opacity: 0, visible: false});

        this.videoHolder = new VideoHolder();

        this.container.add_child(this._bgBack);
        this.container.add_child(this._bgFront);
        this.container.add_child(this._cardsBackGroup);
        this.container.add_child(this._cardsFrontGroup);
        this.container.add_child(this.videoHolder);

        this._hudGlassGroup = null;
        this._hudArea = null;
        this._hudRepaintId = 0;

        if (this.layoutMode === 'hud_and_gallery') {
            if (this._useGpuShaders) {
                this._hudGlassGroup = new Clutter.Actor({reactive: false, x: 0, y: 0});
                if (typeof this._hudGlassGroup.set_offscreen_redirect === 'function' && Clutter.OffscreenRedirect?.ALWAYS !== undefined)
                    this._hudGlassGroup.set_offscreen_redirect(Clutter.OffscreenRedirect.ALWAYS);
                for (const [key, spec] of Object.entries(HUD_GLASS_CARDS)) {
                    const content = new LiquidGlassCardContent(coglCtx);
                    const actor = new Clutter.Actor({reactive: false});
                    actor.set_content(content);
                    this._hudGlassGroup.add_child(actor);
                    this._glassCards.set(key, {actor, content, spec});
                    this._glassActors.push(actor);
                }
                this.container.add_child(this._hudGlassGroup);
            }
            this._hudArea = new St.DrawingArea({reactive: false, can_focus: false});
            this._hudRepaintId = this._hudArea.connect('repaint', area => this._onRepaintHud(area));
            this.container.add_child(this._hudArea);
        }

        this.reposition(this.monitor);
    }

    reposition(monitor) {
        this.monitor = monitor;
        const w = monitor.width;
        const h = monitor.height;
        this.container.set_position(monitor.x, monitor.y);
        this.container.set_size(w, h);
        this._bgBack.set_size(w, h);
        this._bgFront.set_size(w, h);
        this._cardsBackGroup.set_size(w, h);
        this._cardsFrontGroup.set_size(w, h);

        if (this.layoutMode === 'hud_and_gallery' && this._hudArea) {
            const displayCfg = this._settings?.display || {};
            const gapX = typeof displayCfg.gap_x === 'number' ? displayCfg.gap_x : 60;
            const taskbarH = 48;
            const marginT = 40;
            const marginB = taskbarH + 40;
            const usableH = Math.max(360, h - marginT - marginB);
            const scale = Math.min(usableH / DESIGN_H, 1.0);
            const hw = Math.round(DESIGN_W * scale);
            const hh = Math.round(DESIGN_H * scale);
            const hx = Math.round(gapX);
            const hy = marginT + Math.floor((usableH - hh) / 2);

            this._hudGeom = {x: hx, y: hy, w: hw, h: hh, scale};
            this._hudArea.set_position(hx, hy);
            this._hudArea.set_size(hw, hh);
            this._layoutGlassCards();
            this._hudArea.queue_repaint();
        } else {
            this._hudGeom = {x: 0, y: 0, w: 0, h: 0, scale: 1.0};
        }
    }

    _layoutGlassCards() {
        if (!this._useGpuShaders || this._glassCards.size === 0)
            return;
        const g = this._hudGeom;
        const pad = 26.0 * g.scale;
        for (const {actor, content, spec} of this._glassCards.values()) {
            const rx = g.x + spec.x * g.scale;
            const ry = g.y + spec.y * g.scale;
            const rw = spec.w * g.scale;
            const rh = spec.h * g.scale;
            const boxX = Math.round(rx - pad);
            const boxY = Math.round(ry - pad);
            const boxW = Math.round(rw + pad * 2);
            const boxH = Math.round(rh + pad * 2 + 10 * g.scale);
            actor.set_position(boxX, boxY);
            actor.set_size(boxW, boxH);
            content.setCardParams({
                rx, ry, rw, rh, boxX, boxY, boxW, boxH, pad,
                radius: spec.r * g.scale,
                mscale: g.scale,
            });
        }
    }

    _activeTheme(frameObj = null) {
        const fr = frameObj || this._frame;
        const pfCfg = this._settings?.photo_frame || {};
        const adaptive = (pfCfg.enabled !== false && pfCfg.adaptive_theme !== false && fr?.theme)
            ? fr.theme
            : null;
        return {...DEFAULT_THEME, ...(this._settings?.theme || {}), ...(adaptive || {})};
    }

    setSettingsAndState(settings, state, repaintHud = true) {
        this._settings = settings || {};
        this._state = state || {};
        if (this.layoutMode !== 'hud_and_gallery')
            return;
        this._updateGlassUniforms();
        if (repaintHud)
            this._hudArea?.queue_repaint();
    }

    setFocusState(isFocusedHost, selectedIdx) {
        const changed = (this._isFocusedHost !== isFocusedHost) || (this._selectedIdx !== selectedIdx);
        this._isFocusedHost = isFocusedHost;
        this._selectedIdx = selectedIdx;
        if (changed)
            this._updateCardDynamics();
    }

    setHudInteraction(hoveredBtn, pressedBtn) {
        if (this._hoveredBtn !== hoveredBtn || this._pressedBtn !== pressedBtn) {
            this._hoveredBtn = hoveredBtn;
            this._pressedBtn = pressedBtn;
            this._updateGlassUniforms();
            this._hudArea?.queue_repaint();
        }
    }

    updateCursor(localX, localY) {
        const prevX = this._cursorLocalX;
        const prevY = this._cursorLocalY;
        this._cursorLocalX = localX;
        this._cursorLocalY = localY;

        const items = this._frame?.items || [];
        let hovCard = -1;
        for (let i = 0; i < items.length; i++) {
            const s = items[i]?.slot;
            if (s && localX >= s.x && localX <= s.x + s.w && localY >= s.y && localY <= s.y + s.h) {
                hovCard = i;
                break;
            }
        }
        if (hovCard !== this._hoveredCardIdx) {
            this._hoveredCardIdx = hovCard;
            this._updateCardDynamics();
        }

        if (this._useGpuShaders && this._glassCards.size > 0) {
            const moved = Math.hypot(localX - prevX, localY - prevY) >= 4;
            const nearHud = localX <= (this._hudGeom.x + this._hudGeom.w + 180) || prevX <= (this._hudGeom.x + this._hudGeom.w + 180);
            if (moved && nearHud)
                this._updateGlassUniforms();
        }
    }

    _updateGlassUniforms() {
        if (!this._useGpuShaders || this._glassCards.size === 0)
            return;
        const theme = this._activeTheme();
        const styleId = glassStyleToId(this._settings?.glass?.style || 'regular');
        const {cpuCardLevel, ramLevel, netUp} = resolveCardLevels(this._state);
        const audioInfo = this._callbacks.getAudibleState();
        const audioActive = Boolean(audioInfo.hasAudible);
        const audioUnmuted = Boolean(audioActive && !audioInfo.muted);

        const cardTint = (level, defaultHex, baseW) => {
            if (level === 'critical')
                return [hexToRgb01(theme.critical), 0.34];
            if (level === 'warning')
                return [hexToRgb01(theme.warning), 0.28];
            return [hexToRgb01(defaultHex), baseW];
        };

        const configs = {
            cpu: [...cardTint(cpuCardLevel, theme.accent, 0.08), 0, 0, 1.0],
            ram: [...cardTint(ramLevel, theme.text, 0.04), 0, 0, 1.0],
            gpu: [hexToRgb01(theme.accent), 0.08, 0, 0, 1.0],
            vram: [hexToRgb01(theme.text), 0.04, 0, 0, 1.0],
            network: [hexToRgb01(netUp ? theme.text : theme.warning), netUp ? 0.04 : 0.16, 0, 0, 1.0],
            photo_info: [hexToRgb01(theme.accent), 0.10, 0, 0, 1.0],
            btn_next: [
                hexToRgb01(theme.text), 0.06,
                this._hoveredBtn === 'next' ? 1.0 : 0.0,
                this._pressedBtn === 'next' ? 1.0 : 0.0,
                1.0,
            ],
            btn_audio: [
                hexToRgb01(audioUnmuted ? theme.accent : theme.text),
                audioUnmuted ? 0.24 : 0.06,
                (audioActive && this._hoveredBtn === 'audio') ? 1.0 : 0.0,
                (audioActive && this._pressedBtn === 'audio') ? 1.0 : 0.0,
                audioActive ? 1.0 : 0.45,
            ],
        };

        for (const [key, entry] of this._glassCards.entries()) {
            const [tint, tintW, hoverT, pressT, opMult] = configs[key];
            entry.content.setCardParams({
                styleId,
                tint,
                tintW,
                cursorX: this._cursorLocalX,
                cursorY: this._cursorLocalY,
                hoverT,
                pressT,
                opMult,
            });
        }
    }

    _loadCardContent(item, monitorHdrActive) {
        const coglCtx = getCoglContext();
        if (monitorHdrActive && item.hdr_rgba16_path && item.hdr_phys_w > 0 && item.hdr_phys_h > 0 && coglCtx) {
            if (GLib.file_test(item.hdr_rgba16_path, GLib.FileTest.EXISTS)) {
                try {
                    const [ok, raw] = GLib.file_get_contents(item.hdr_rgba16_path);
                    const expected = item.hdr_phys_w * item.hdr_phys_h * 8;
                    if (ok && raw && raw.length === expected) {
                        const content = St.ImageContent.new_with_preferred_size(item.hdr_phys_w, item.hdr_phys_h);
                        const bytes = new GLib.Bytes(raw);
                        if (content.set_bytes(
                            coglCtx, bytes, Cogl.PixelFormat.RGBA_16161616_PRE,
                            item.hdr_phys_w, item.hdr_phys_h, item.hdr_phys_w * 8
                        )) {
                            const cs = this._getHdrColorState(item.hdr_colorspace || 'p3', 'pq');
                            return {content, colorState: cs, isHdr16: true};
                        }
                    }
                } catch (e) {
                    console.warn(`[luminadesk] 16-bit HDR card load failed: ${e}`);
                }
            }
        }

        if (item.card_png_path && GLib.file_test(item.card_png_path, GLib.FileTest.EXISTS) && coglCtx) {
            try {
                const pb = GdkPixbuf.Pixbuf.new_from_file(item.card_png_path);
                if (pb) {
                    const pw = pb.get_width();
                    const ph = pb.get_height();
                    const hasAlpha = pb.get_has_alpha();
                    const fmt = hasAlpha ? Cogl.PixelFormat.RGBA_8888 : Cogl.PixelFormat.RGB_888;
                    const content = St.ImageContent.new_with_preferred_size(pw, ph);
                    const bytes = pb.read_pixel_bytes();
                    if (content.set_bytes(coglCtx, bytes, fmt, pw, ph, pb.get_rowstride()))
                        return {content, colorState: null, isHdr16: false};
                }
            } catch (e) {
                console.warn(`[luminadesk] SDR card pixbuf load failed: ${e}`);
            }
        }
        return null;
    }

    _restoreHiddenPoster() {
        if (this._hiddenPosterActor) {
            try {
                this._hiddenPosterActor.visible = true;
            } catch (_e) {}
            this._hiddenPosterActor = null;
        }
    }

    _detachVideoHolder(onlyIfInsideGroup = null) {
        this._restoreHiddenPoster();
        if (!this.videoHolder || !this.container)
            return;
        const parent = this.videoHolder.get_parent();
        if (!parent || parent === this.container)
            return;
        if (onlyIfInsideGroup) {
            let cur = parent;
            let inside = false;
            while (cur) {
                if (cur === onlyIfInsideGroup) {
                    inside = true;
                    break;
                }
                cur = cur.get_parent?.();
            }
            if (!inside)
                return;
        }
        parent.remove_child(this.videoHolder);
        this.container.add_child(this.videoHolder);
    }

    _populateCardGroup(group, frame) {
        this._detachVideoHolder(group);
        group.destroy_all_children();
        const actors = [];
        const items = frame?.items || [];
        const monHdr = Boolean(frame?.monitor_hdr_active);
        const coglCtx = this._useGpuShaders ? getCoglContext() : null;
        const theme = this._activeTheme(frame);
        const accentRgb = hexToRgb01(theme.accent || DEFAULT_THEME.accent);
        const darkMode = String(theme.mode || 'dark').toLowerCase() !== 'light' ? 1.0 : 0.0;
        const radiusLogical = Math.max(12.0, (Number(frame?.radius_phys) || 22) / (Number(frame?.scale) || 1.0));
        const shadowPad = 44;
        const rimPad = 14;

        for (let i = 0; i < items.length; i++) {
            const it = items[i];
            const slot = it?.slot;
            if (!slot || slot.w <= 0 || slot.h <= 0)
                continue;
            const loaded = this._loadCardContent(it, monHdr);
            const r = Math.min(radiusLogical, slot.w * 0.25, slot.h * 0.25);

            // Unified per-card wrapper: shadow + photo + (optional video) + rim scale & lift together!
            const wrap = new Clutter.Actor({
                reactive: false,
                clip_to_allocation: false,
                x: slot.x,
                y: slot.y,
                width: slot.w,
                height: slot.h,
            });
            wrap.set_pivot_point(0.5, 0.5);

            let shadowContent = null;
            let rimContent = null;
            let rimActor = null;
            if (coglCtx) {
                shadowContent = new CardShadowContent(coglCtx);
                const shBoxW = slot.w + shadowPad * 2;
                const shBoxH = slot.h + shadowPad * 2 + 14;
                shadowContent.setParams({
                    w: slot.w, h: slot.h, pad: shadowPad,
                    boxW: shBoxW, boxH: shBoxH, radius: r,
                    hoverT: 0.0, selT: 0.0, darkMode,
                });
                const shadowActor = new Clutter.Actor({
                    reactive: false,
                    x: -shadowPad,
                    y: -shadowPad,
                    width: shBoxW,
                    height: shBoxH,
                });
                shadowActor.set_content(shadowContent);
                wrap.add_child(shadowActor);
            }

            const photoActor = new Clutter.Actor({
                reactive: false,
                x: 0,
                y: 0,
                width: slot.w,
                height: slot.h,
                content_gravity: Clutter.ContentGravity.RESIZE_FILL,
            });
            if (loaded?.content) {
                photoActor.set_content(loaded.content);
                if (loaded.colorState && typeof photoActor.set_color_state === 'function')
                    photoActor.set_color_state(loaded.colorState);
                photoActor._luminaHdr16 = loaded.isHdr16;
            }
            wrap.add_child(photoActor);

            if (coglCtx) {
                rimContent = new CardRimContent(coglCtx);
                const rBoxW = slot.w + rimPad * 2;
                const rBoxH = slot.h + rimPad * 2;
                const isVideoItem = String(it?.kind || 'photo').toLowerCase() === 'video';
                if (frame?.gradient)
                    rimContent.setGradient(frame.gradient, this.monitor.width, this.monitor.height);
                rimContent.setParams({
                    cardX: slot.x, cardY: slot.y,
                    w: slot.w, h: slot.h, pad: rimPad,
                    boxW: rBoxW, boxH: rBoxH, radius: r,
                    selT: 0.0, hoverT: 0.0, acc: accentRgb,
                    maskCorners: isVideoItem ? 1.0 : 0.0,
                });
                rimActor = new Clutter.Actor({
                    reactive: false,
                    x: -rimPad,
                    y: -rimPad,
                    width: rBoxW,
                    height: rBoxH,
                });
                rimActor.set_content(rimContent);
                wrap.add_child(rimActor);
            }

            wrap._luminaCardIdx = i;
            wrap._isVideoCard = String(it?.kind || 'photo').toLowerCase() === 'video';
            wrap._photoActor = photoActor;
            wrap._shadowContent = shadowContent;
            wrap._rimContent = rimContent;
            wrap._rimActor = rimActor;
            group.add_child(wrap);
            actors.push(wrap);
        }
        return actors;
    }

    _updateCardDynamics(targetActors = null, frameObj = null, selectedIdx = null) {
        const list = targetActors || this._backCardActors;
        const fr = frameObj || this._frame;
        const items = fr?.items || [];
        const multi = items.length > 1;
        const showSelHighlight = multi || this._callbacks.getTotalActiveMonitors() > 1;
        const selIndex = selectedIdx !== null ? selectedIdx : this._selectedIdx;
        const theme = this._activeTheme(fr);
        const accentRgb = hexToRgb01(theme.accent || DEFAULT_THEME.accent);

        for (const wrap of list) {
            const idx = wrap._luminaCardIdx;
            const isSel = showSelHighlight && this._isFocusedHost && idx === selIndex;
            const isHov = (targetActors === null) && (idx === this._hoveredCardIdx);
            const liftSel = multi && isSel;
            const targetScale = liftSel ? 1.012 : (isHov ? 1.008 : 1.0);
            const targetTy = liftSel ? -3.0 : (isHov ? -2.0 : 0.0);
            // Keep video card wrap at opacity=255 so Mutter never creates a group-opacity offscreen FBO
            // over Clutter.Clone (which causes partial-cull tearing when overlapping windows cover video).
            const targetOp = (multi && !isSel && !isHov && !wrap._isVideoCard) ? 236 : 255;

            wrap._shadowContent?.setParams({
                selT: isSel ? 1.0 : 0.0,
                hoverT: isHov ? 1.0 : 0.0,
            });
            wrap._rimContent?.setParams({
                selT: isSel ? 1.0 : 0.0,
                hoverT: isHov ? 1.0 : 0.0,
                acc: accentRgb,
            });

            if (liftSel || isHov)
                wrap.get_parent()?.set_child_above_sibling(wrap, null);

            wrap.remove_all_transitions();
            wrap.ease({
                scale_x: targetScale,
                scale_y: targetScale,
                translation_y: targetTy,
                opacity: targetOp,
                duration: 210,
                mode: Clutter.AnimationMode.EASE_OUT_QUAD,
            });
        }
    }

    applyFrame(frame, animate) {
        const enabled = this._settings?.photo_frame?.enabled !== false;
        if (!enabled || !frame || !Array.isArray(frame.items) || frame.items.length === 0) {
            this.container.visible = false;
            return false;
        }

        if (frame.updated_at && frame.updated_at === this._lastFrameTs) {
            const prev = this._frame;
            const prevV = prev?.video;
            const nextV = frame?.video;
            let metaChanged = (
                Boolean(prevV?.is_still) !== Boolean(nextV?.is_still) ||
                Boolean(prevV?.pq_bt2020) !== Boolean(nextV?.pq_bt2020) ||
                Boolean(prevV?.muted) !== Boolean(nextV?.muted)
            );
            if (!metaChanged && prev?.items && frame.items && prev.items.length === frame.items.length) {
                for (let i = 0; i < frame.items.length; i++) {
                    const a = prev.items[i];
                    const b = frame.items[i];
                    if (Boolean(a?.native_hdr_video) !== Boolean(b?.native_hdr_video) ||
                        (a?.location || '') !== (b?.location || '')) {
                        metaChanged = true;
                        break;
                    }
                }
            }
            this._frame = frame;
            if (metaChanged) {
                if (this.layoutMode === 'hud_and_gallery') {
                    this._updateGlassUniforms();
                    this._hudArea?.queue_repaint();
                }
                return 'meta';
            }
            return false;
        }

        this._lastFrameTs = frame.updated_at || Date.now();
        this._lastFadeSeq = frame.video?.fade_seq ?? -1;
        this._frame = frame;
        this._selectedIdx = 0;
        this._hoveredCardIdx = -1;
        this.container.visible = true;

        if (!frame.video) {
            this.videoHolder.remove_all_transitions();
            this._detachVideoHolder();
            this.videoHolder.setSource(null);
            this.videoHolder.visible = false;
            this.videoHolder.opacity = 0;
        }

        if (this._useGpuShaders && frame.gradient) {
            for (const {content} of this._glassCards.values())
                content.setGradient(frame.gradient, this.monitor.width, this.monitor.height);
        }
        this._updateGlassUniforms();

        const seq = ++this._crossfadeSeq;
        this._bgFront.remove_all_transitions();
        this._cardsBackGroup.remove_all_transitions();
        this._cardsFrontGroup.remove_all_transitions();

        if (!animate || !this._hasInitialFrame) {
            if (this._useGpuShaders && frame.gradient)
                this._bgBackContent.setGradient(frame.gradient, this.monitor.width, this.monitor.height);
            this._bgBack.opacity = 255;
            this._bgFront.opacity = 0;

            this._backCardActors = this._populateCardGroup(this._cardsBackGroup, frame);
            this._cardsBackGroup.opacity = 255;
            this._cardsBackGroup.visible = true;
            this._cardsFrontGroup.destroy_all_children();
            this._frontCardActors = [];
            this._cardsFrontGroup.opacity = 0;
            this._cardsFrontGroup.visible = false;

            this._updateCardDynamics();
            this._hudArea?.queue_repaint();
            this._hasInitialFrame = true;
            return true;
        }

        const duration = Math.max(250, Math.min(4000, Number(frame.crossfade_ms) || 1400));
        if (this._useGpuShaders && frame.gradient)
            this._bgFrontContent.setGradient(frame.gradient, this.monitor.width, this.monitor.height);
        this._bgFront.opacity = 0;

        this._frontCardActors = this._populateCardGroup(this._cardsFrontGroup, frame);
        this._updateCardDynamics(this._frontCardActors, frame, 0);
        this._cardsFrontGroup.opacity = 0;
        this._cardsFrontGroup.visible = true;

        const mode = Clutter.AnimationMode.EASE_IN_OUT_QUAD;
        this._cardsBackGroup.ease({opacity: 0, duration, mode});
        this._cardsFrontGroup.ease({opacity: 255, duration, mode});
        this._bgFront.ease({
            opacity: 255,
            duration,
            mode,
            onComplete: () => {
                if (seq !== this._crossfadeSeq || !this.container)
                    return;
                if (this._useGpuShaders && frame.gradient)
                    this._bgBackContent.setGradient(frame.gradient, this.monitor.width, this.monitor.height);
                this._bgBack.opacity = 255;
                this._bgFront.opacity = 0;

                this._detachVideoHolder(this._cardsBackGroup);
                this._cardsBackGroup.destroy_all_children();
                for (const a of this._frontCardActors) {
                    this._cardsFrontGroup.remove_child(a);
                    this._cardsBackGroup.add_child(a);
                }
                this._backCardActors = this._frontCardActors;
                this._frontCardActors = [];
                this._cardsBackGroup.opacity = 255;
                this._cardsFrontGroup.opacity = 0;
                this._cardsFrontGroup.visible = false;

                // Ensure active videoHolder is seated inside the committed cardWrap
                if (this._frame?.video?.slot && this.videoHolder?.visible) {
                    const vIdx = typeof this._frame.video.slot_index === 'number' ? this._frame.video.slot_index : 0;
                    const wrap = this._backCardActors.find(w => w._luminaCardIdx === vIdx);
                    if (wrap && this.videoHolder.get_parent() !== wrap) {
                        const oldP = this.videoHolder.get_parent();
                        if (oldP)
                            oldP.remove_child(this.videoHolder);
                        if (wrap._rimActor)
                            wrap.insert_child_below(this.videoHolder, wrap._rimActor);
                        else
                            wrap.add_child(this.videoHolder);
                        this.videoHolder.set_position(0, 0);
                        this.videoHolder.set_size(this._frame.video.slot.w, this._frame.video.slot.h);
                    }
                }

                this._updateCardDynamics();
            },
        });
        this._hudArea?.queue_repaint();
        return true;
    }

    bindVideoActor(windowActor) {
        const v = this._frame?.video;
        if (!v || !v.slot) {
            this._restoreHiddenPoster();
            this.videoHolder.setSource(null);
            this.videoHolder.visible = false;
            this.videoHolder.opacity = 0;
            return false;
        }
        const slot = v.slot;
        const src = contentActor(windowActor);
        if (!src)
            return false;
        if (src.width > 16 && src.height > 16 && slot.w > 16 && slot.h > 16) {
            const srcAr = src.width / src.height;
            const slotAr = slot.w / slot.h;
            if (Math.abs(srcAr - slotAr) / Math.max(srcAr, slotAr) > 0.22)
                return false;
        }
        const changed = this.videoHolder.setSource(src);
        if (v.pq_bt2020) {
            // Preserve Mutter's native wp_color_manager_v1 PQ ColorState if already negotiated;
            // apply BT.2020 PQ ColorStateParams fallback only when surface isn't PQ-tagged yet.
            let curCs = '';
            try {
                curCs = String(src.get_color_state?.()?.to_string?.() || '');
            } catch (_e) {}
            if (!curCs.toLowerCase().includes('pq')) {
                const pqState = this._getHdrColorState('bt2020', 'pq');
                if (pqState && typeof src.set_color_state === 'function')
                    src.set_color_state(pqState);
            }
        }

        // Embed videoHolder inside the matching cardWrap right below rimActor so scale/rim stay locked
        const vIdx = typeof v.slot_index === 'number' ? v.slot_index : 0;
        const targetWrap = this._backCardActors.find(w => w._luminaCardIdx === vIdx)
            || this._frontCardActors.find(w => w._luminaCardIdx === vIdx)
            || null;
        if (targetWrap) {
            const oldParent = this.videoHolder.get_parent();
            if (oldParent && oldParent !== targetWrap) {
                this._restoreHiddenPoster();
                oldParent.remove_child(this.videoHolder);
            }
            if (this.videoHolder.get_parent() !== targetWrap) {
                if (targetWrap._rimActor)
                    targetWrap.insert_child_below(this.videoHolder, targetWrap._rimActor);
                else
                    targetWrap.add_child(this.videoHolder);
            }
            this.videoHolder.set_position(0, 0);
            this.videoHolder.set_size(slot.w, slot.h);
        } else {
            this._detachVideoHolder();
            this.videoHolder.set_position(slot.x, slot.y);
            this.videoHolder.set_size(slot.w, slot.h);
        }

        this.videoHolder.visible = true;
        if (this.videoHolder.mapped)
            this.videoHolder.queue_relayout();
        const hidePosterUnderVideo = () => {
            if (!this.videoHolder?.visible || this.videoHolder.opacity < 250)
                return;
            if (targetWrap?._photoActor && this.videoHolder.get_parent() === targetWrap) {
                if (this._hiddenPosterActor && this._hiddenPosterActor !== targetWrap._photoActor)
                    this._restoreHiddenPoster();
                targetWrap._photoActor.visible = false;
                this._hiddenPosterActor = targetWrap._photoActor;
            }
        };
        if (changed || this.videoHolder.opacity < 255) {
            this._restoreHiddenPoster();
            this.videoHolder.remove_all_transitions();
            this.videoHolder.opacity = 0;
            this.videoHolder.ease({
                opacity: 255,
                duration: 420,
                mode: Clutter.AnimationMode.EASE_OUT_QUAD,
                onComplete: hidePosterUnderVideo,
            });
        } else {
            hidePosterUnderVideo();
        }
        return true;
    }

    hitTestHudButton(localX, localY) {
        if (this.layoutMode !== 'hud_and_gallery' || this._hudGeom.w <= 0)
            return null;
        const g = this._hudGeom;
        const lx = (localX - g.x) / g.scale;
        const ly = (localY - g.y) / g.scale;
        if (lx >= BTN_NEXT.x && lx <= BTN_NEXT.x + BTN_NEXT.w && ly >= BTN_NEXT.y && ly <= BTN_NEXT.y + BTN_NEXT.h)
            return 'next';
        if (lx >= BTN_AUDIO.x && lx <= BTN_AUDIO.x + BTN_AUDIO.w && ly >= BTN_AUDIO.y && ly <= BTN_AUDIO.y + BTN_AUDIO.h)
            return 'audio';
        return null;
    }

    hitTestPhotoCard(localX, localY) {
        const items = this._frame?.items || [];
        for (let i = 0; i < items.length; i++) {
            const s = items[i]?.slot;
            if (s && localX >= s.x && localX <= s.x + s.w && localY >= s.y && localY <= s.y + s.h)
                return i;
        }
        return -1;
    }

    repaintHud() {
        this._updateGlassUniforms();
        this._hudArea?.queue_repaint();
    }

    _onRepaintHud(area) {
        const cr = area.get_context();
        try {
            const [w, h] = area.get_surface_size();
            if (w <= 0 || h <= 0)
                return;
            cr.setOperator(Cairo.Operator.CLEAR);
            cr.paint();
            cr.setOperator(Cairo.Operator.OVER);

            const scale = Math.min(w / DESIGN_W, h / DESIGN_H);
            cr.save();
            cr.scale(scale, scale);
            cr.rectangle(0, 0, DESIGN_W, DESIGN_H);
            cr.clip();

            const focus = this._callbacks.getFocusedPhotoInfo(this);
            const audio = this._callbacks.getAudibleState();
            paintDashboard(cr, {
                settings: this._settings,
                state: this._state,
                theme: this._activeTheme(),
                photoFrame: focus.frame,
                selectedIdx: focus.selectedIdx,
                photoDisplayHdr: focus.photoDisplayHdr,
                hasAudibleMedia: audio.hasAudible,
                videoMuted: audio.muted,
                hoveredBtn: this._hoveredBtn,
                pressedBtn: this._pressedBtn,
                drawCardBackgrounds: !this._useGpuShaders,
            });
            cr.restore();
        } catch (e) {
            console.error(`[luminadesk] HUD repaint error: ${e}\n${e.stack || ''}`);
        } finally {
            cr.$dispose();
        }
    }

    inspectInfo() {
        const cardInfos = this._backCardActors.map(wrap => {
            const pa = wrap._photoActor || wrap;
            let cs = null;
            try {
                cs = pa.get_color_state?.()?.to_string?.() ?? null;
            } catch (_e) {}
            return {
                idx: wrap._luminaCardIdx,
                hdr16: Boolean(pa._luminaHdr16),
                color_state: cs,
                x: Math.round(wrap.x),
                y: Math.round(wrap.y),
                w: Math.round(wrap.width),
                h: Math.round(wrap.height),
                visible: Boolean(wrap.visible),
            };
        });
        let videoColorState = null;
        let videoSurfaceSize = null;
        const vsrc = this.videoHolder?._source;
        if (vsrc) {
            try {
                videoColorState = vsrc.get_color_state?.()?.to_string?.() ?? null;
                videoSurfaceSize = [Math.round(vsrc.width || 0), Math.round(vsrc.height || 0)];
            } catch (_e) {}
        }
        return {
            connector: this.connector,
            layout_mode: this.layoutMode,
            monitor: {
                index: this.monitor.index,
                x: this.monitor.x,
                y: this.monitor.y,
                width: this.monitor.width,
                height: this.monitor.height,
            },
            gpu_shaders_active: this._useGpuShaders,
            glass_cards_count: this._glassCards.size,
            hud_geom: this._hudGeom,
            monitor_hdr_active: Boolean(this._frame?.monitor_hdr_active),
            frame_mode: this._frame?.mode ?? null,
            cards: cardInfos,
            video_visible: Boolean(this.videoHolder?.visible),
            video_pq_bt2020: Boolean(this._frame?.video?.pq_bt2020),
            video_color_state: videoColorState,
            video_surface_size: videoSurfaceSize,
        };
    }

    destroy() {
        if (this._hudRepaintId)
            this._hudArea?.disconnect(this._hudRepaintId);
        this._bgFront?.remove_all_transitions();
        this._cardsBackGroup?.remove_all_transitions();
        this._cardsFrontGroup?.remove_all_transitions();
        this.videoHolder?.remove_all_transitions();
        this.container?.destroy();
        this.container = null;
        this._glassCards.clear();
        this._glassActors = [];
    }
}
