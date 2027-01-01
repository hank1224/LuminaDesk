// LuminaDesk 480x944 HUD Foreground Painter (Cairo HiDPI)
// Renders crisp typography, rings, arrows, section divider, Photo Info Card (strict Output-Aware
// HDR badge per docs/hdr-sdr-spec.md §5), and 3-state Audio button over GPU Apple Liquid Glass panels.

import Cairo from 'cairo';
import GLib from 'gi://GLib';
import Pango from 'gi://Pango';
import PangoCairo from 'gi://PangoCairo';

export const DESIGN_W = 480;
export const DESIGN_H = 944;

export const BTN_NEXT = {x: 12, y: 882, w: 218, h: 50};
export const BTN_AUDIO = {x: 250, y: 882, w: 218, h: 50};

export const HUD_GLASS_CARDS = {
    cpu: {x: 12, y: 300, w: 218, h: 78, r: 22},
    ram: {x: 250, y: 300, w: 218, h: 78, r: 22},
    gpu: {x: 12, y: 388, w: 218, h: 78, r: 22},
    vram: {x: 250, y: 388, w: 218, h: 78, r: 22},
    network: {x: 12, y: 476, w: 456, h: 70, r: 22},
    photo_info: {x: 12, y: 716, w: 456, h: 150, r: 20},
    btn_next: {x: 12, y: 882, w: 218, h: 50, r: 18},
    btn_audio: {x: 250, y: 882, w: 218, h: 50, r: 18},
};

export const DEFAULT_THEME = {
    mode: 'dark',
    accent: 'FF83AB',
    warning: 'FFCF70',
    critical: 'FF667D',
    text: 'FFFFFF',
    muted: 'CFD7DD',
    card_fill_alpha: 0.14,
    card_stroke_alpha: 0.50,
};

export const LEVELS = {normal: 0, unknown: 0, warning: 1, critical: 2};

export function setColor(cr, hex, alpha = 1.0) {
    const n = parseInt(String(hex || 'FFFFFF').replace('#', ''), 16);
    const val = Number.isNaN(n) ? 0xFFFFFF : n;
    cr.setSourceRGBA(
        ((val >> 16) & 0xFF) / 255,
        ((val >> 8) & 0xFF) / 255,
        (val & 0xFF) / 255,
        alpha
    );
}

export function statusColor(theme, level, normal) {
    if (level === 'critical')
        return theme.critical;
    if (level === 'warning')
        return theme.warning;
    if (level === 'unknown')
        return theme.muted;
    return normal || theme.text;
}

export function roundedRect(cr, x, y, w, h, r) {
    const rad = Math.min(r, w * 0.5, h * 0.5);
    cr.newPath();
    cr.arc(x + w - rad, y + rad, rad, -Math.PI / 2, 0);
    cr.arc(x + w - rad, y + h - rad, rad, 0, Math.PI / 2);
    cr.arc(x + rad, y + h - rad, rad, Math.PI / 2, Math.PI);
    cr.arc(x + rad, y + rad, rad, Math.PI, 3 * Math.PI / 2);
    cr.closePath();
}

function makePangoLayout(cr, str, size, font, bold = false, maxWidth = null) {
    const layout = PangoCairo.create_layout(cr);
    const desc = new Pango.FontDescription();
    desc.set_family(font || 'Carlito');
    desc.set_style(Pango.Style.NORMAL);
    desc.set_weight(bold ? Pango.Weight.BOLD : Pango.Weight.NORMAL);
    desc.set_absolute_size(Math.max(1, size) * Pango.SCALE);
    layout.set_font_description(desc);
    layout.set_single_paragraph_mode(true);
    if (maxWidth !== null && maxWidth > 0) {
        layout.set_width(Math.round(maxWidth * Pango.SCALE));
        layout.set_ellipsize(Pango.EllipsizeMode.END);
    }
    layout.set_text(String(str ?? ''), -1);
    return layout;
}

function drawTextShadowed(cr, value, x, y, size, font, hex, darkMode, maxWidth = null, bold = false, alpha = 1.0) {
    const str = String(value ?? '');
    if (!str)
        return 0;
    const layout = makePangoLayout(cr, str, size, font, bold, maxWidth);
    const baseline = layout.get_baseline() / Pango.SCALE;
    const drawY = y - baseline;
    if (alpha >= 0.55) {
        if (darkMode)
            cr.setSourceRGBA(0, 0, 0, 0.38);
        else
            cr.setSourceRGBA(1, 1, 1, 0.44);
        cr.moveTo(x, drawY + 1.0);
        PangoCairo.show_layout(cr, layout);
    }
    setColor(cr, hex || DEFAULT_THEME.text, alpha);
    cr.moveTo(x, drawY);
    PangoCairo.show_layout(cr, layout);
    const [w] = layout.get_pixel_size();
    return w;
}

function drawTextRightShadowed(cr, value, rightX, y, size, font, hex, darkMode, maxWidth = null, bold = false, alpha = 1.0) {
    const str = String(value ?? '');
    if (!str)
        return 0;
    const layout = makePangoLayout(cr, str, size, font, bold, maxWidth);
    const [w] = layout.get_pixel_size();
    const baseline = layout.get_baseline() / Pango.SCALE;
    const drawX = rightX - w;
    const drawY = y - baseline;
    if (alpha >= 0.55) {
        if (darkMode)
            cr.setSourceRGBA(0, 0, 0, 0.38);
        else
            cr.setSourceRGBA(1, 1, 1, 0.44);
        cr.moveTo(drawX, drawY + 1.0);
        PangoCairo.show_layout(cr, layout);
    }
    setColor(cr, hex || DEFAULT_THEME.text, alpha);
    cr.moveTo(drawX, drawY);
    PangoCairo.show_layout(cr, layout);
    return w;
}

function drawFittedText(cr, value, x, y, size, font, maxWidth, hex, darkMode) {
    const str = String(value ?? '');
    if (!str)
        return;
    const probe = makePangoLayout(cr, str, size, font, true, null);
    const [w] = probe.get_pixel_size();
    let finalSize = size;
    if (w > maxWidth && w > 0)
        finalSize = Math.max(size * 0.72, size * maxWidth / w);
    drawTextShadowed(cr, str, x, y, finalSize, font, hex, darkMode, maxWidth, true);
}

function drawCenteredText(cr, value, rect, size, font, hex, darkMode, bold = false, alpha = 1.0) {
    const str = String(value ?? '');
    if (!str)
        return;
    const layout = makePangoLayout(cr, str, size, font, bold, Math.max(20, rect.w - 12));
    const [w, h] = layout.get_pixel_size();
    const tx = rect.x + (rect.w - w) / 2;
    const ty = rect.y + (rect.h - h) / 2;
    if (alpha >= 0.55) {
        if (darkMode)
            cr.setSourceRGBA(0, 0, 0, 0.38);
        else
            cr.setSourceRGBA(1, 1, 1, 0.44);
        cr.moveTo(tx, ty + 0.8);
        PangoCairo.show_layout(cr, layout);
    }
    setColor(cr, hex || DEFAULT_THEME.text, alpha);
    cr.moveTo(tx, ty);
    PangoCairo.show_layout(cr, layout);
}

function drawFallbackCard(cr, theme, x, y, w, h, tint, level = 'normal', radius = 22) {
    const c = statusColor(theme, level, tint);
    const fillBase = typeof theme.card_fill_alpha === 'number' ? theme.card_fill_alpha : 0.14;
    const strokeBase = typeof theme.card_stroke_alpha === 'number' ? theme.card_stroke_alpha : 0.50;
    roundedRect(cr, x, y, w, h, radius);
    setColor(cr, c, level === 'normal' ? fillBase : Math.min(0.36, fillBase + 0.08));
    cr.fillPreserve();
    setColor(cr, c, level === 'normal' ? strokeBase : 0.85);
    cr.setLineWidth(1.3);
    cr.stroke();
}

function drawRing(cr, theme, x, y, value, hex) {
    const radius = 15.5;
    cr.newPath();
    cr.arc(x, y, radius, 0, Math.PI * 2);
    setColor(cr, theme.text, 0.18);
    cr.setLineWidth(5.8);
    cr.setLineCap(Cairo.LineCap.ROUND);
    cr.stroke();
    if (typeof value === 'number' && value > 0.5) {
        const clamped = Math.min(100, Math.max(0, value));
        cr.newPath();
        cr.arc(x, y, radius, -Math.PI / 2, -Math.PI / 2 + clamped / 100 * Math.PI * 2);
        setColor(cr, hex, 1.0);
        cr.stroke();
    }
}

function drawArrow(cr, x, y, direction, hex) {
    setColor(cr, hex, 1.0);
    cr.setLineWidth(1.8);
    cr.newPath();
    cr.moveTo(x, y - 6 * direction);
    cr.lineTo(x, y + 6 * direction);
    cr.moveTo(x - 4, y + 2 * direction);
    cr.lineTo(x, y + 6 * direction);
    cr.lineTo(x + 4, y + 2 * direction);
    cr.stroke();
}

function fmt(value, precision = 1) {
    return (typeof value === 'number' && Number.isFinite(value)) ? value.toFixed(precision) : '--';
}

function capacity(value) {
    return (typeof value === 'number' && Number.isFinite(value) && value >= 0)
        ? (value / 1073741824).toFixed(1)
        : '--';
}

function speed(value) {
    if (typeof value !== 'number' || !Number.isFinite(value))
        return '--';
    if (value >= 1073741824)
        return `${(value / 1073741824).toFixed(1)} GiB/s`;
    if (value >= 1048576)
        return `${(value / 1048576).toFixed(1)} MiB/s`;
    if (value >= 1024)
        return `${(value / 1024).toFixed(1)} KiB/s`;
    return `${Math.max(0, value).toFixed(0)} B/s`;
}

function formatRelativeAge(takenTs) {
    if (!takenTs || typeof takenTs !== 'number' || takenTs <= 0)
        return '';
    const diffDays = Math.floor((Date.now() / 1000 - takenTs) / 86400);
    if (diffDays < 0)
        return '';
    if (diffDays === 0)
        return 'Today';
    if (diffDays < 14)
        return `${diffDays}d ago`;
    if (diffDays < 56)
        return `${Math.floor(diffDays / 7)}w ago`;
    if (diffDays < 365)
        return `${Math.max(1, Math.round(diffDays / 30.4))}mo ago`;
    const years = diffDays / 365.25;
    return years < 2.0 ? `${years.toFixed(1).replace(/\.0$/, '')}y ago` : `${Math.round(years)}y ago`;
}

export function resolveCardLevels(state) {
    const nowSec = Math.floor(Date.now() / 1000);
    const age = nowSec - ((state && state.updated_at) || 0);
    const stale = age > 8 || age < -8;
    const alerts = (!stale && state?.alerts) ? state.alerts : {};
    const cpuLevel = alerts.cpu || 'unknown';
    const tempLevel = alerts.temperature || 'unknown';
    const ramLevel = alerts.ram || 'unknown';
    const cpuCardLevel = (LEVELS[tempLevel] || 0) > (LEVELS[cpuLevel] || 0) ? tempLevel : cpuLevel;
    const netUp = Boolean(!stale && state?.network?.up);
    return {stale, cpuLevel, tempLevel, ramLevel, cpuCardLevel, netUp};
}

export function paintDashboard(cr, opts) {
    const {
        settings,
        state,
        theme,
        photoFrame,
        selectedIdx = 0,
        photoDisplayHdr = false,
        hasAudibleMedia = false,
        videoMuted = true,
        hoveredBtn = null,
        pressedBtn = null,
        drawCardBackgrounds = false,
    } = opts;

    const darkMode = String(theme.mode || 'dark').toLowerCase() !== 'light';
    const weatherCfg = settings?.weather || {enabled: true, stale_seconds: 1800};
    const musicCfg = settings?.music || {enabled: true};
    const st = state || {};
    const nowSec = Math.floor(Date.now() / 1000);
    const {stale, cpuLevel, tempLevel, ramLevel, cpuCardLevel, netUp} = resolveCardLevels(st);

    const now = GLib.DateTime.new_now_local();
    const clock = st.clock || {};
    drawFittedText(cr, stale ? now.format('%A, %d %B %Y') : (clock.date || now.format('%A, %d %B %Y')),
        12, 28, 25, 'Metropolis', 456, theme.text, darkMode);
    drawFittedText(cr, now.format('%H:%M:%S'), 12, 98, 60, 'Metropolis', 456, theme.text, darkMode);

    const weather = st.weather;
    if (weather && typeof weather === 'object') {
        const weatherAge = Math.max(0, nowSec - (weather.fetched_at || 0));
        const cached = weatherAge > (weatherCfg.stale_seconds || 1800);
        drawFittedText(cr, `${fmt(weather.temperature)}°C | ${weather.description || '--'}`,
            12, 154, 23, 'Metropolis', 456, theme.text, darkMode);

        const c1 = 12, c2 = 114, c3 = 248, c4 = 338;
        drawTextShadowed(cr, 'Feels Like', c1, 184, 16, 'Carlito', theme.muted, darkMode);
        drawTextShadowed(cr, `${fmt(weather.feels)} °C`, c2, 184, 16, 'Carlito', theme.text, darkMode);
        drawTextShadowed(cr, 'Humidity', c1, 207, 16, 'Carlito', theme.muted, darkMode);
        drawTextShadowed(cr, `${fmt(weather.humidity, 0)} %`, c2, 207, 16, 'Carlito', theme.text, darkMode);
        drawTextShadowed(cr, 'Rainfall', c1, 230, 16, 'Carlito', theme.muted, darkMode);
        drawTextShadowed(cr, `${fmt(weather.rain, 2)} mm`, c2, 230, 16, 'Carlito', theme.text, darkMode);
        drawTextShadowed(cr, 'Rain Chance', c1, 253, 16, 'Carlito', theme.muted, darkMode);
        drawTextShadowed(cr, `${weather.rain_prob ?? 0} %`, c2, 253, 16, 'Carlito', theme.text, darkMode);
        drawTextShadowed(cr, 'Wind', c1, 276, 16, 'Carlito', theme.muted, darkMode);
        drawTextShadowed(cr, `${fmt(weather.wind)} km/h ${weather.direction || ''}`, c2, 276, 16, 'Carlito', theme.text, darkMode);

        drawTextShadowed(cr, 'Air Quality', c3, 184, 16, 'Carlito', theme.muted, darkMode);
        drawTextShadowed(cr, fmt(weather.aqi, 0), c4, 184, 16, 'Carlito', theme.text, darkMode);
        drawTextShadowed(cr, 'PM2.5', c3, 207, 16, 'Carlito', theme.muted, darkMode);
        drawTextShadowed(cr, `${fmt(weather.pm25, 1)} μg/m³`, c4, 207, 16, 'Carlito', theme.text, darkMode);
        drawTextShadowed(cr, 'UV Index', c3, 230, 16, 'Carlito', theme.muted, darkMode);
        drawTextShadowed(cr, fmt(weather.uv_index, 1), c4, 230, 16, 'Carlito', theme.text, darkMode);
        drawTextShadowed(cr, 'Sunrise', c3, 253, 16, 'Carlito', theme.muted, darkMode);
        drawTextShadowed(cr, weather.sunrise || '--:--', c4, 253, 16, 'Carlito', theme.text, darkMode);
        drawTextShadowed(cr, 'Sunset', c3, 276, 16, 'Carlito', theme.muted, darkMode);
        drawTextShadowed(cr, weather.sunset || '--:--', c4, 276, 16, 'Carlito', theme.text, darkMode);
        if (cached)
            drawTextShadowed(cr, 'Weather: cached / refresh unavailable', 12, 291, 11, 'Carlito', theme.warning, darkMode, 456);
    } else {
        drawTextShadowed(cr, weatherCfg.enabled !== false ? 'Weather unavailable' : 'Weather disabled',
            12, 154, 23, 'League Spartan', theme.muted, darkMode, 456, true);
        drawTextShadowed(cr, 'Waiting for a valid cached or online update', 12, 184, 16, 'Carlito', theme.muted, darkMode, 456);
    }

    const cpu = !stale ? st.cpu : null;
    const ram = !stale && st.ram ? st.ram : {};
    const temp = !stale && st.temperature ? st.temperature : {};
    const gpu = !stale && st.gpu ? st.gpu : {};

    if (drawCardBackgrounds) {
        drawFallbackCard(cr, theme, 12, 300, 218, 78, theme.accent, cpuCardLevel, 22);
        drawFallbackCard(cr, theme, 250, 300, 218, 78, theme.text, ramLevel, 22);
        drawFallbackCard(cr, theme, 12, 388, 218, 78, theme.accent, 'normal', 22);
        drawFallbackCard(cr, theme, 250, 388, 218, 78, theme.text, 'normal', 22);
    }

    drawRing(cr, theme, 48, 339, cpu, statusColor(theme, cpuCardLevel, theme.accent));
    drawRing(cr, theme, 286, 339, ram.percent, statusColor(theme, ramLevel, theme.text));

    drawTextShadowed(cr, 'CPU', 84, 323, 12, 'Carlito', theme.muted, darkMode, null, true);
    drawTextShadowed(cr, `${fmt(cpu, 0)}%`, 84, 347, 23, 'Metropolis', statusColor(theme, cpuLevel, theme.text), darkMode, 130, true);
    const fbMetric = String(settings?.temperature?.fallback_metric || 'clock').toLowerCase();
    let cpuSub = 'Temp  -- °C';
    let cpuSubCol = theme.muted;
    if (typeof temp.celsius === 'number' && fbMetric !== 'clock_only') {
        cpuSub = `Temp  ${fmt(temp.celsius, 0)} °C`;
        cpuSubCol = statusColor(theme, tempLevel, theme.muted);
    } else if (typeof temp.clock_ghz === 'number' && (fbMetric === 'clock' || fbMetric === 'clock_only')) {
        cpuSub = `Clock  ${fmt(temp.clock_ghz, 2)} GHz`;
    }
    drawTextShadowed(cr, cpuSub, 84, 366, 13.5, 'Carlito', cpuSubCol, darkMode, 130);

    drawTextShadowed(cr, 'RAM', 322, 323, 12, 'Carlito', theme.muted, darkMode, null, true);
    drawTextShadowed(cr, `${fmt(ram.percent, 0)}%`, 322, 347, 23, 'Metropolis', statusColor(theme, ramLevel, theme.text), darkMode, 130, true);
    drawTextShadowed(cr, `${capacity(ram.used)} / ${capacity(ram.total)} GiB`, 322, 366, 13, 'Carlito', theme.muted, darkMode, 132);

    drawRing(cr, theme, 48, 427, gpu.percent, theme.accent);
    drawRing(cr, theme, 286, 427, gpu.vram_percent, theme.text);

    drawTextShadowed(cr, 'GPU', 84, 411, 12, 'Carlito', theme.muted, darkMode, null, true);
    drawTextShadowed(cr, `${fmt(gpu.percent, 0)}%`, 84, 435, 23, 'Metropolis', theme.text, darkMode, 130, true);
    drawTextShadowed(cr, `Temp  ${fmt(gpu.celsius, 0)} °C`, 84, 454, 13.5, 'Carlito', theme.muted, darkMode, 130);

    drawTextShadowed(cr, 'VRAM', 322, 411, 12, 'Carlito', theme.muted, darkMode, null, true);
    drawTextShadowed(cr, `${fmt(gpu.vram_percent, 0)}%`, 322, 435, 23, 'Metropolis', theme.text, darkMode, 130, true);
    drawTextShadowed(cr, `${capacity(gpu.vram_used)} / ${capacity(gpu.vram_total)} GiB`, 322, 454, 13, 'Carlito', theme.muted, darkMode, 132);

    const net = !stale && st.network ? st.network : {};
    const netCol = netUp ? theme.text : theme.warning;
    if (drawCardBackgrounds)
        drawFallbackCard(cr, theme, 12, 476, 456, 70, theme.text, netUp ? 'normal' : 'unknown', 22);
    drawTextShadowed(cr, `NETWORK  /  ${net.interface || '--'}${netUp ? '' : '  /  link unavailable'}`,
        28, 496, 11, 'Carlito', netCol, darkMode, 424, true);
    drawArrow(cr, 32, 523, 1, theme.accent);
    drawArrow(cr, 263, 523, -1, theme.accent);
    drawTextShadowed(cr, speed(net.rx), 48, 529, 18, 'Carlito', netCol, darkMode, 176, true);
    drawTextShadowed(cr, speed(net.tx), 279, 529, 18, 'Carlito', netCol, darkMode, 169, true);

    if (stale)
        drawTextShadowed(cr, 'Telemetry warming up...', 12, 562, 12, 'Carlito', theme.warning, darkMode, 456);

    const music = !stale && st.music ? st.music : {};
    const mStatus = musicCfg.enabled !== false ? (music.status || 'No player') : 'Disabled';
    const mPlayer = music.player || '';
    const mHdr = `MUSIC  /  ${mStatus}${mPlayer ? ` · ${mPlayer}` : ''}`;
    drawTextShadowed(cr, mHdr, 12, 582, 12, 'Carlito', theme.muted, darkMode, 456, true);
    drawTextShadowed(cr, music.title || 'No music playing', 12, 616, 25, 'YuPearl', theme.text, darkMode, 456, true);
    drawTextShadowed(cr, music.artist || '', 12, 643, 17, 'YuPearl', theme.muted, darkMode, 456);
    drawTextShadowed(cr, music.album || '', 12, 665, 14, 'YuPearl', theme.muted, darkMode, 456);

    cr.newPath();
    cr.moveTo(12, 694);
    cr.lineTo(468, 694);
    setColor(cr, theme.text, 0.22);
    cr.setLineWidth(1.0);
    cr.stroke();

    const items = photoFrame?.items || [];
    const selIdx = Math.max(0, Math.min(selectedIdx, Math.max(0, items.length - 1)));
    const item = items[selIdx] || null;
    const isVideo = item ? String(item.kind || 'photo').toLowerCase() === 'video' : Boolean(photoFrame?.video);
    const isBoomerang = Boolean(isVideo && item?.boomerang);

    if (drawCardBackgrounds)
        drawFallbackCard(cr, theme, 12, 716, 456, 150, theme.accent, 'normal', 20);

    const badgeTitle = isBoomerang
        ? 'VIDEO · BOOMERANG'
        : (isVideo ? 'VIDEO' : 'PHOTO');
    drawTextShadowed(cr, badgeTitle, 28, 740, 11, 'Carlito', theme.accent, darkMode, 210, true);

    if (item) {
        const showHdrBadge = Boolean(
            photoDisplayHdr && (
                (!isVideo && item.is_hdr && item.gainmap_path) ||
                (isVideo && item.native_hdr_video && item.source_is_hdr)
            )
        );
        let rx = 452;
        if (showHdrBadge) {
            const hdrW = drawTextRightShadowed(cr, 'HDR', rx, 740, 11, 'Metropolis', theme.accent, darkMode, 42, true);
            rx -= hdrW;
        }
        const metaTags = [item.megapixels, item.format].filter(Boolean).join(' · ');
        if (metaTags) {
            const prefix = showHdrBadge ? `${metaTags} · ` : metaTags;
            drawTextRightShadowed(cr, prefix, rx, 740, 11, 'Carlito', theme.muted, darkMode, 210, false, 0.88);
        }

        const ageStr = formatRelativeAge(item.taken_ts);
        const rightDateMeta = [item.weekday, ageStr].filter(Boolean).join(' · ');
        const rightDateW = rightDateMeta
            ? drawTextRightShadowed(cr, rightDateMeta, 452, 772, 13, 'Carlito', theme.muted, darkMode, 132, false, 0.85)
            : 0;
        const timeDate = [item.time, item.date].filter(Boolean).join(' · ') || item.line1 || '--';
        drawTextShadowed(cr, timeDate, 28, 773, 20.5, 'Metropolis', theme.text, darkMode, Math.max(180, 424 - rightDateW - 12), true);

        const resW = item.resolution
            ? drawTextRightShadowed(cr, item.resolution, 452, 800, 12.5, 'Carlito', theme.muted, darkMode, 112, false, 0.82)
            : 0;
        const locText = item.location || 'Location unavailable';
        drawTextShadowed(cr, locText, 28, 801, 17.5, 'Metropolis', theme.text, darkMode, Math.max(180, 424 - resW - 12), true, item.location ? 1.0 : 0.65);

        cr.newPath();
        cr.moveTo(28, 818);
        cr.lineTo(452, 818);
        setColor(cr, theme.text, 0.16);
        cr.setLineWidth(1.0);
        cr.stroke();

        const sizeW = item.file_size
            ? drawTextRightShadowed(cr, item.file_size, 452, 845, 12.5, 'Carlito', theme.muted, darkMode, 78, false, 0.82)
            : 0;
        const devSpecs = [item.device, item.specs || item.line3].filter(Boolean).join(' · ') || '--';
        drawTextShadowed(cr, devSpecs, 28, 845, 13, 'Carlito', theme.muted, darkMode, Math.max(200, 424 - sizeW - 12));
    } else {
        drawTextShadowed(cr, 'Waiting for Photo Gallery...', 28, 786, 17, 'Carlito', theme.muted, darkMode, 424);
    }

    const drawBtn = (rect, label, bid, active, highlighted) => {
        if (drawCardBackgrounds) {
            const hov = active && hoveredBtn === bid;
            const prs = active && pressedBtn === bid;
            const tint = highlighted ? theme.accent : theme.text;
            const fa = !active ? 0.06 : (prs ? 0.34 : (hov ? 0.24 : (highlighted ? 0.22 : 0.14)));
            const sa = !active ? 0.22 : (prs || hov || highlighted ? 0.85 : 0.48);
            roundedRect(cr, rect.x, rect.y, rect.w, rect.h, 18);
            setColor(cr, tint, fa);
            cr.fillPreserve();
            setColor(cr, tint, sa);
            cr.setLineWidth(hov || highlighted ? 1.6 : 1.2);
            cr.stroke();
        }
        const tcol = highlighted ? theme.accent : theme.text;
        drawCenteredText(cr, label, rect, 16, 'Carlito', tcol, darkMode, true, active ? 1.0 : 0.42);
    };

    drawBtn(BTN_NEXT, 'Next Photo', 'next', true, false);
    const audioLabel = hasAudibleMedia
        ? (videoMuted ? 'Sound Off' : 'Sound On')
        : 'No Audible Media';
    drawBtn(BTN_AUDIO, audioLabel, 'audio', hasAudibleMedia, hasAudibleMedia && !videoMuted);
}
