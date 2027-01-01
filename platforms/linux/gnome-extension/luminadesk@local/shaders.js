// LuminaDesk GNOME Shell 46-50 GPU GLSL Shaders (Cogl.Pipeline + Cogl.Snippet)
// Faithfully implements assets/shaders/luminadesk.hlsl inside Mutter's GPU compositor:
//   1. SpatialGradientContent — 8-anchor Gaussian RBF + left smoothstep scrim + Triangular-PDF dither
//   2. LiquidGlassCardContent — Apple Liquid Glass (.regular / .clear / .frosted) with Snell bevel
//      refraction, micro chromatic dispersion, WCAG AA adaptive contrast floor, Fresnel & cursor-tracking rim.

import Clutter from 'gi://Clutter';
import Cogl from 'gi://Cogl';
import GObject from 'gi://GObject';

let _dummyTexCache = new WeakMap();
let _gradSnippet = null;
let _glassSnippet = null;
let _cardShadowSnippet = null;
let _cardRimSnippet = null;

function getDummyTexture(coglCtx) {
    let tex = _dummyTexCache.get(coglCtx);
    if (tex)
        return tex;
    try {
        tex = Cogl.Texture2D.new_with_size(coglCtx, 1, 1);
        if (typeof tex.set_components === 'function' && Cogl.TextureComponents?.RGBA !== undefined)
            tex.set_components(Cogl.TextureComponents.RGBA);
    } catch (_e) {
        const data = new Uint8Array([255, 255, 255, 255]);
        tex = Cogl.Texture2D.new_from_data(
            coglCtx, 1, 1, Cogl.PixelFormat.RGBA_8888_PRE, 4, data
        );
    }
    _dummyTexCache.set(coglCtx, tex);
    return tex;
}

const ANCHOR_UNIFORMS_DECL = `
uniform float u_aspect;
uniform float u_count;
uniform float u_dark_mode;
uniform float u_hud_right;
uniform float u_fade_end;
uniform float u_scrim_max;
uniform float u_inv_2sig2;
uniform float u_screen_w;
uniform float u_screen_h;
uniform float u_a0x; uniform float u_a0y; uniform float u_a0w; uniform float u_a0r; uniform float u_a0g; uniform float u_a0b;
uniform float u_a1x; uniform float u_a1y; uniform float u_a1w; uniform float u_a1r; uniform float u_a1g; uniform float u_a1b;
uniform float u_a2x; uniform float u_a2y; uniform float u_a2w; uniform float u_a2r; uniform float u_a2g; uniform float u_a2b;
uniform float u_a3x; uniform float u_a3y; uniform float u_a3w; uniform float u_a3r; uniform float u_a3g; uniform float u_a3b;
uniform float u_a4x; uniform float u_a4y; uniform float u_a4w; uniform float u_a4r; uniform float u_a4g; uniform float u_a4b;
uniform float u_a5x; uniform float u_a5y; uniform float u_a5w; uniform float u_a5r; uniform float u_a5g; uniform float u_a5b;
uniform float u_a6x; uniform float u_a6y; uniform float u_a6w; uniform float u_a6r; uniform float u_a6g; uniform float u_a6b;
uniform float u_a7x; uniform float u_a7y; uniform float u_a7w; uniform float u_a7r; uniform float u_a7g; uniform float u_a7b;

float lum_hash12(vec2 p) {
    vec3 p3 = fract(vec3(p.xyx) * 0.1031);
    p3 += dot(p3, p3.yzx + 33.33);
    return fract((p3.x + p3.y) * p3.z);
}

vec3 lum_triangular_dither(vec2 px) {
    float r = lum_hash12(px + vec2(0.0, 0.0)) + lum_hash12(px + vec2(17.3, 41.7)) - 1.0;
    float g = lum_hash12(px + vec2(53.1, 11.9)) + lum_hash12(px + vec2(97.7, 23.3)) - 1.0;
    float b = lum_hash12(px + vec2(131.3, 71.1)) + lum_hash12(px + vec2(19.9, 89.3)) - 1.0;
    return vec3(r, g, b);
}

vec3 lum_eval_rbf(vec2 uv, float inv_2s2) {
    vec3 sum_c = vec3(0.0);
    float sum_w = 0.0;
    int cnt = int(u_count + 0.5);
    vec2 d;
    float w;
    if (cnt > 0) { d = vec2((uv.x - u_a0x) * u_aspect, uv.y - u_a0y); w = u_a0w * exp(-dot(d, d) * inv_2s2) + 1e-6; sum_c += vec3(u_a0r, u_a0g, u_a0b) * w; sum_w += w; }
    if (cnt > 1) { d = vec2((uv.x - u_a1x) * u_aspect, uv.y - u_a1y); w = u_a1w * exp(-dot(d, d) * inv_2s2) + 1e-6; sum_c += vec3(u_a1r, u_a1g, u_a1b) * w; sum_w += w; }
    if (cnt > 2) { d = vec2((uv.x - u_a2x) * u_aspect, uv.y - u_a2y); w = u_a2w * exp(-dot(d, d) * inv_2s2) + 1e-6; sum_c += vec3(u_a2r, u_a2g, u_a2b) * w; sum_w += w; }
    if (cnt > 3) { d = vec2((uv.x - u_a3x) * u_aspect, uv.y - u_a3y); w = u_a3w * exp(-dot(d, d) * inv_2s2) + 1e-6; sum_c += vec3(u_a3r, u_a3g, u_a3b) * w; sum_w += w; }
    if (cnt > 4) { d = vec2((uv.x - u_a4x) * u_aspect, uv.y - u_a4y); w = u_a4w * exp(-dot(d, d) * inv_2s2) + 1e-6; sum_c += vec3(u_a4r, u_a4g, u_a4b) * w; sum_w += w; }
    if (cnt > 5) { d = vec2((uv.x - u_a5x) * u_aspect, uv.y - u_a5y); w = u_a5w * exp(-dot(d, d) * inv_2s2) + 1e-6; sum_c += vec3(u_a5r, u_a5g, u_a5b) * w; sum_w += w; }
    if (cnt > 6) { d = vec2((uv.x - u_a6x) * u_aspect, uv.y - u_a6y); w = u_a6w * exp(-dot(d, d) * inv_2s2) + 1e-6; sum_c += vec3(u_a6r, u_a6g, u_a6b) * w; sum_w += w; }
    if (cnt > 7) { d = vec2((uv.x - u_a7x) * u_aspect, uv.y - u_a7y); w = u_a7w * exp(-dot(d, d) * inv_2s2) + 1e-6; sum_c += vec3(u_a7r, u_a7g, u_a7b) * w; sum_w += w; }
    vec3 c = (sum_w > 0.0) ? (sum_c / sum_w) : vec3(0.06, 0.08, 0.11);

    float a = 0.0;
    if (u_scrim_max > 0.0001 && uv.x < u_fade_end) {
        float flat_end = u_hud_right * 0.72;
        if (uv.x <= flat_end) {
            a = u_scrim_max;
        } else {
            float u = clamp((uv.x - flat_end) / max(1e-4, u_fade_end - flat_end), 0.0, 1.0);
            float sm = 1.0 - (3.0 * u * u - 2.0 * u * u * u);
            a = u_scrim_max * max(0.0, sm);
        }
    }
    vec3 tint = (u_dark_mode > 0.5) ? vec3(8.0 / 255.0, 12.0 / 255.0, 18.0 / 255.0) : vec3(1.0);
    return clamp(mix(c, tint, a), 0.0, 1.0);
}
`;

const GRADIENT_DECL = `${ANCHOR_UNIFORMS_DECL}
void lum_gradient_main() {
    vec2 uv = cogl_tex_coord_in[0].xy;
    float _keep_s0 = texture2D(cogl_sampler0, uv).a * 0.0;
    vec3 col = lum_eval_rbf(uv, u_inv_2sig2) + vec3(_keep_s0);
    vec2 px = uv * vec2(max(1.0, u_screen_w), max(1.0, u_screen_h));
    col = clamp(col + lum_triangular_dither(px) * (1.0 / 255.0), 0.0, 1.0);
    float op = cogl_color_in.a;
    cogl_color_out = vec4(col * op, op);
}
`;

const GLASS_DECL = `${ANCHOR_UNIFORMS_DECL}
uniform float u_rect_x;
uniform float u_rect_y;
uniform float u_rect_w;
uniform float u_rect_h;
uniform float u_box_x;
uniform float u_box_y;
uniform float u_box_w;
uniform float u_box_h;
uniform float u_pad;
uniform float u_radius;
uniform float u_mscale;
uniform float u_style_id;
uniform float u_tint_r;
uniform float u_tint_g;
uniform float u_tint_b;
uniform float u_tint_w;
uniform float u_cursor_x;
uniform float u_cursor_y;
uniform float u_hover_t;
uniform float u_press_t;
uniform float u_op_mult;

vec3 lum_boost_sat(vec3 c, float sat) {
    float lum = dot(c, vec3(0.2126, 0.7152, 0.0722));
    return mix(vec3(lum), c, sat);
}

float lum_sd_rbox(vec2 p, vec2 half_sz, float r) {
    vec2 q = abs(p) - (half_sz - vec2(r));
    return length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - r;
}

vec2 lum_sd_rbox_nrm(vec2 p, vec2 half_sz, float r) {
    vec2 s = vec2(p.x >= 0.0 ? 1.0 : -1.0, p.y >= 0.0 ? 1.0 : -1.0);
    vec2 q = abs(p) - (half_sz - vec2(r));
    if (q.x > 0.0 && q.y > 0.0)
        return normalize(s * q);
    return (q.x > q.y) ? vec2(s.x, 0.0) : vec2(0.0, s.y);
}

float lum_tanh_approx(float x) {
    float e2 = exp(clamp(2.0 * x, -16.0, 16.0));
    return (e2 - 1.0) / (e2 + 1.0);
}

void lum_glass_main() {
    vec2 local_uv = cogl_tex_coord_in[0].xy;
    float _keep_s0 = texture2D(cogl_sampler0, local_uv).a * 0.0;
    vec2 p_px = vec2(u_box_x, u_box_y) + local_uv * vec2(max(1.0, u_box_w), max(1.0, u_box_h));

    vec2 center = vec2(u_rect_x + u_rect_w * 0.5, u_rect_y + u_rect_h * 0.5);
    vec2 half_sz = vec2(u_rect_w * 0.5, u_rect_h * 0.5);
    float mscale = max(1.0, u_mscale);
    float r = min(u_radius, min(half_sz.x, half_sz.y) * 0.5);
    bool dark_mode = (u_dark_mode > 0.5);
    float hov_t = clamp(u_hover_t, 0.0, 1.0);
    float prs_t = clamp(u_press_t, 0.0, 1.0);
    float op_mult = clamp(u_op_mult, 0.0, 1.0);

    vec2 rel = p_px - center;
    float d = lum_sd_rbox(rel, half_sz, r);
    vec2 nrm = lum_sd_rbox_nrm(rel, half_sz, r);
    float mask = 1.0 - smoothstep(-0.65, 0.65, d);

    vec2 sh_rel = p_px - (center + vec2(0.0, (5.5 - 2.0 * prs_t) * mscale));
    float d_sh = lum_sd_rbox(sh_rel, half_sz, r);
    float sh_sig = (13.0 + 3.0 * hov_t) * mscale;
    float sh_a = clamp(0.5 - 0.5 * lum_tanh_approx(d_sh / (sh_sig * 0.65)), 0.0, 1.0) * (dark_mode ? 0.28 : 0.14) * op_mult;

    vec3 out_rgb = vec3(0.0);
    float out_a = sh_a;
    vec3 acc_c = vec3(u_tint_r, u_tint_g, u_tint_b);

    if (mask > 0.001) {
        vec2 scr = vec2(max(1.0, u_screen_w), max(1.0, u_screen_h));
        vec2 screen_uv = clamp(p_px / scr, vec2(0.0), vec2(1.0));

        float bevel_w = max(8.0, 16.0 * mscale);
        float edge_t = clamp(1.0 - (-d) / bevel_w, 0.0, 1.0);
        float lens_curve = edge_t * edge_t * (3.0 - 2.0 * edge_t);
        vec2 refract_uv = -nrm * (14.0 * mscale * lens_curve) / scr;
        vec2 disp_uv = -nrm * (1.2 * mscale * lens_curve) / scr;

        float blur_inv = u_inv_2sig2 * 0.48;
        float fr = lum_eval_rbf(clamp(screen_uv + refract_uv + disp_uv, vec2(0.0), vec2(1.0)), blur_inv).r;
        float fg = lum_eval_rbf(clamp(screen_uv + refract_uv, vec2(0.0), vec2(1.0)), blur_inv).g;
        float fb = lum_eval_rbf(clamp(screen_uv + refract_uv - disp_uv, vec2(0.0), vec2(1.0)), blur_inv).b;
        vec3 frosted = vec3(fr, fg, fb);

        vec3 rim_sharp = lum_eval_rbf(clamp(screen_uv + refract_uv * 1.45, vec2(0.0), vec2(1.0)), u_inv_2sig2);
        vec3 glass_bg = mix(frosted, rim_sharp, lens_curve * 0.30);
        glass_bg = max(lum_boost_sat(glass_bg, 1.24), vec3(0.0));

        float bg_lum = dot(glass_bg, vec3(0.2126, 0.7152, 0.0722));
        vec3 base_tint = dark_mode ? vec3(0.06, 0.08, 0.11) : vec3(0.95, 0.97, 0.99);
        float style_bias = (u_style_id > 1.5) ? 0.16 : ((u_style_id > 0.5) ? -0.14 : 0.0);
        float adaptive_floor = dark_mode
            ? clamp(mix(0.32, 0.54, clamp((bg_lum - 0.12) * 2.2, 0.0, 1.0)) + style_bias, 0.0, 1.0)
            : clamp(mix(0.46, 0.64, clamp((0.55 - bg_lum) * 2.2, 0.0, 1.0)) + style_bias, 0.0, 1.0);
        vec3 glass_col = mix(glass_bg, base_tint, adaptive_floor);

        float tint_amt = clamp(u_tint_w + hov_t * 0.08 + prs_t * 0.14, 0.0, 1.0);
        glass_col = mix(glass_col, acc_c, tint_amt * 0.42);

        float v_grad = clamp(1.0 - (p_px.y - u_rect_y) / max(1.0, u_rect_h), 0.0, 1.0);
        float top_sheen = pow(v_grad, 2.6) * (dark_mode ? 0.065 : 0.14);
        vec2 to_cur = p_px - vec2(u_cursor_x, u_cursor_y);
        float cur_glow = exp(-dot(to_cur, to_cur) / (210.0 * 210.0 * mscale * mscale)) * (0.065 + 0.095 * hov_t + 0.08 * prs_t);
        glass_col += vec3(1.0) * (top_sheen + cur_glow) * (dark_mode ? 1.0 : 0.7);

        vec2 light_dir = normalize(vec2(-0.55, -0.83));
        float inner_caustic = lens_curve * clamp(-dot(nrm, light_dir), 0.0, 1.0) * (dark_mode ? 0.075 : 0.055);
        glass_col = clamp(glass_col + mix(vec3(1.0), acc_c, 0.35) * inner_caustic, 0.0, 1.0);

        float ga = mask * op_mult;
        out_rgb = glass_col * ga + out_rgb * (1.0 - ga);
        out_a = ga + out_a * (1.0 - ga);
    }

    float rim_w = (1.35 + 0.35 * hov_t) * mscale;
    float rim_band = 1.0 - smoothstep(-0.55, 0.55, abs(d + 0.5 * rim_w) - 0.5 * rim_w);
    if (rim_band > 0.001) {
        vec2 light_dir = normalize(vec2(-0.52, -0.85));
        float top_left = clamp(dot(nrm, light_dir) * 0.5 + 0.5, 0.0, 1.0);
        float bot_right = clamp(dot(nrm, -light_dir) * 0.5 + 0.5, 0.0, 1.0);

        vec2 cur_d = p_px - vec2(u_cursor_x, u_cursor_y);
        float cur_spec = exp(-dot(cur_d, cur_d) / (155.0 * 155.0 * mscale * mscale)) * (0.55 + 0.40 * hov_t);

        vec3 spec_col = mix(vec3(1.0), acc_c, u_tint_w * 0.55);
        float rim_strength = (dark_mode ? 0.22 : 0.32)
            + pow(top_left, 2.2) * (dark_mode ? 0.46 : 0.52)
            + pow(bot_right, 3.0) * (dark_mode ? 0.16 : 0.14)
            + cur_spec;
        float ra = clamp(rim_band * rim_strength, 0.0, 1.0) * op_mult;
        out_rgb = spec_col * ra + out_rgb * (1.0 - ra);
        out_a = ra + out_a * (1.0 - ra);
    }

    float op = cogl_color_in.a;
    out_a = clamp(out_a + _keep_s0, 0.0, 1.0) * op;
    out_rgb = clamp(out_rgb * op, vec3(0.0), vec3(out_a));
    cogl_color_out = vec4(out_rgb, out_a);
}
`;

function getGradientSnippet() {
    if (!_gradSnippet) {
        _gradSnippet = Cogl.Snippet.new(Cogl.SnippetHook.FRAGMENT, GRADIENT_DECL, null);
        _gradSnippet.set_replace('lum_gradient_main();');
    }
    return _gradSnippet;
}

function getGlassSnippet() {
    if (!_glassSnippet) {
        _glassSnippet = Cogl.Snippet.new(Cogl.SnippetHook.FRAGMENT, GLASS_DECL, null);
        _glassSnippet.set_replace('lum_glass_main();');
    }
    return _glassSnippet;
}

const CARD_SHADOW_DECL = `
uniform float u_w;
uniform float u_h;
uniform float u_pad;
uniform float u_box_w;
uniform float u_box_h;
uniform float u_radius;
uniform float u_hover_t;
uniform float u_sel_t;
uniform float u_dark_mode;

float lum_cs_rbox(vec2 p, vec2 half_sz, float r) {
    vec2 q = abs(p) - (half_sz - vec2(r));
    return length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - r;
}

float lum_cs_tanh(float x) {
    float e2 = exp(clamp(2.0 * x, -16.0, 16.0));
    return (e2 - 1.0) / (e2 + 1.0);
}

void lum_card_shadow_main() {
    vec2 uv = cogl_tex_coord_in[0].xy;
    float _keep_s0 = texture2D(cogl_sampler0, uv).a * 0.0;
    vec2 p_px = vec2(-u_pad, -u_pad) + uv * vec2(max(1.0, u_box_w), max(1.0, u_box_h));
    vec2 half_sz = vec2(u_w * 0.5, u_h * 0.5);
    vec2 center = half_sz;
    float r = min(u_radius, min(u_w, u_h) * 0.25);
    float lift = clamp(max(u_sel_t, u_hover_t * 0.7), 0.0, 1.0);

    // Continuous dual-lobe smooth SDF drop shadow (contact + ambient), zero banding/steps
    vec2 rel_drop = p_px - (center + vec2(0.0, 8.0 + 3.0 * lift));
    float d_drop = lum_cs_rbox(rel_drop, half_sz - vec2(1.5), max(1.0, r - 1.0));
    float sig_drop = 15.0 + 4.0 * lift;
    float drop_a = clamp(0.5 - 0.5 * lum_cs_tanh(d_drop / sig_drop), 0.0, 1.0);

    vec2 rel_contact = p_px - (center + vec2(0.0, 2.0));
    float d_contact = lum_cs_rbox(rel_contact, half_sz, r);
    float contact_a = clamp(0.5 - 0.5 * lum_cs_tanh(d_contact / 4.2), 0.0, 1.0);

    // Smoothly fade to zero before the actor bounding box edge to prevent hard clipping
    float edge_x = min(p_px.x + u_pad, (u_box_w - u_pad) - p_px.x);
    float edge_y = min(p_px.y + u_pad, (u_box_h - u_pad) - p_px.y);
    float edge_fade = smoothstep(0.0, 6.0, min(edge_x, edge_y));

    float strength = (u_dark_mode > 0.5) ? 1.0 : 0.62;
    float a = (drop_a * (0.34 + 0.08 * lift) + contact_a * 0.16) * strength * edge_fade;
    float op = cogl_color_in.a;
    float out_a = clamp(a + _keep_s0, 0.0, 0.62) * op;
    cogl_color_out = vec4(0.0, 0.0, 0.0, out_a);
}
`;

const CARD_RIM_DECL = `${ANCHOR_UNIFORMS_DECL}
uniform float u_card_x;
uniform float u_card_y;
uniform float u_w;
uniform float u_h;
uniform float u_pad;
uniform float u_box_w;
uniform float u_box_h;
uniform float u_radius;
uniform float u_sel_t;
uniform float u_hover_t;
uniform float u_acc_r;
uniform float u_acc_g;
uniform float u_acc_b;
uniform float u_mask_corners;

float lum_cr_rbox(vec2 p, vec2 half_sz, float r) {
    vec2 q = abs(p) - (half_sz - vec2(r));
    return length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - r;
}

float lum_cr_tanh(float x) {
    float e2 = exp(clamp(2.0 * x, -16.0, 16.0));
    return (e2 - 1.0) / (e2 + 1.0);
}

vec2 lum_cr_rbox_nrm(vec2 p, vec2 half_sz, float r) {
    vec2 s = vec2(p.x >= 0.0 ? 1.0 : -1.0, p.y >= 0.0 ? 1.0 : -1.0);
    vec2 q = abs(p) - (half_sz - vec2(r));
    if (q.x > 0.0 && q.y > 0.0)
        return normalize(s * q);
    return (q.x > q.y) ? vec2(s.x, 0.0) : vec2(0.0, s.y);
}

void lum_card_rim_main() {
    vec2 uv = cogl_tex_coord_in[0].xy;
    float _keep_s0 = texture2D(cogl_sampler0, uv).a * 0.0;
    vec2 p_px = vec2(-u_pad, -u_pad) + uv * vec2(max(1.0, u_box_w), max(1.0, u_box_h));
    vec2 half_sz = vec2(u_w * 0.5, u_h * 0.5);
    vec2 rel = p_px - half_sz;
    float r = min(u_radius, min(u_w, u_h) * 0.25);

    float d = lum_cr_rbox(rel, half_sz, r);
    vec2 nrm = lum_cr_rbox_nrm(rel, half_sz, r);
    vec3 acc = vec3(u_acc_r, u_acc_g, u_acc_b);
    float sel = clamp(u_sel_t, 0.0, 1.0);
    float hov = clamp(u_hover_t, 0.0, 1.0);

    vec3 out_rgb = vec3(0.0);
    float out_a = 0.0;

    // 0) Zero-Offscreen rounded-corner masking for live video cards:
    //    Covers the 4 tiny corner cutouts (inside rect bounds, outside rounded SDF) with exact
    //    analytical RBF backdrop + matching SDF shadow so Clutter.Clone needs NO OffscreenEffect
    //    and NEVER tears when partially occluded by overlapping windows!
    if (u_mask_corners > 0.5 && d > -0.65) {
        float in_rect_x = 1.0 - smoothstep(half_sz.x + 0.2, half_sz.x + 1.2, abs(rel.x));
        float in_rect_y = 1.0 - smoothstep(half_sz.y + 0.2, half_sz.y + 1.2, abs(rel.y));
        float corner_a = smoothstep(-0.65, 0.65, d) * in_rect_x * in_rect_y;
        if (corner_a > 0.001) {
            vec2 scr = vec2(max(1.0, u_screen_w), max(1.0, u_screen_h));
            vec2 screen_px = vec2(u_card_x, u_card_y) + p_px;
            vec2 screen_uv = clamp(screen_px / scr, vec2(0.0), vec2(1.0));
            vec3 bg_col = lum_eval_rbf(screen_uv, u_inv_2sig2);
            bg_col = clamp(bg_col + lum_triangular_dither(screen_px) * (1.0 / 255.0), 0.0, 1.0);

            // Match CardShadowContent's exact drop + contact shadow over the masked corner cutout
            float lift = clamp(max(sel, hov * 0.7), 0.0, 1.0);
            float d_drop = lum_cr_rbox(p_px - (half_sz + vec2(0.0, 8.0 + 3.0 * lift)), half_sz - vec2(1.5), max(1.0, r - 1.0));
            float drop_a = clamp(0.5 - 0.5 * lum_cr_tanh(d_drop / (15.0 + 4.0 * lift)), 0.0, 1.0);
            float d_con = lum_cr_rbox(p_px - (half_sz + vec2(0.0, 2.0)), half_sz, r);
            float con_a = clamp(0.5 - 0.5 * lum_cr_tanh(d_con / 4.2), 0.0, 1.0);
            float sh_str = (u_dark_mode > 0.5) ? 1.0 : 0.62;
            float sh_a = clamp((drop_a * (0.34 + 0.08 * lift) + con_a * 0.16) * sh_str, 0.0, 0.62);
            vec3 corner_col = bg_col * (1.0 - sh_a);

            out_rgb = corner_col * corner_a;
            out_a = corner_a;
        }
    }

    // 1) Continuous soft outer glow when selected (strictly outside card edge, zero banding)
    if (sel > 0.01 && d > -1.0) {
        float dist_out = max(0.0, d);
        float glow = exp(-(dist_out * dist_out) / (2.0 * 4.5 * 4.5)) * 0.36 * sel;
        float ga = clamp(glow, 0.0, 1.0);
        out_rgb = acc * ga + out_rgb * (1.0 - ga);
        out_a = ga + out_a * (1.0 - ga);
    }

    // 2) Crisp inner-aligned glass specular rim (d in [-rim_w, 0], never detaches from photo edge)
    float rim_w = mix(1.15, 2.0, sel) + 0.25 * hov * (1.0 - sel);
    float rim_band = 1.0 - smoothstep(-0.55, 0.55, abs(d + 0.5 * rim_w) - 0.5 * rim_w);
    if (rim_band > 0.001) {
        vec2 light_dir = normalize(vec2(-0.52, -0.85));
        float top_left = clamp(dot(nrm, light_dir) * 0.5 + 0.5, 0.0, 1.0);
        float glass_a = (0.20 + pow(top_left, 2.0) * 0.26 + 0.14 * hov);
        vec3 rim_col = mix(vec3(1.0), acc, sel * 0.92);
        float rim_a = clamp(rim_band * mix(glass_a, 0.92, sel), 0.0, 1.0);
        out_rgb = rim_col * rim_a + out_rgb * (1.0 - rim_a);
        out_a = rim_a + out_a * (1.0 - rim_a);
    }

    float op = cogl_color_in.a;
    out_a = clamp(out_a + _keep_s0, 0.0, 1.0) * op;
    out_rgb = clamp(out_rgb * op, vec3(0.0), vec3(out_a));
    cogl_color_out = vec4(out_rgb, out_a);
}
`;

function getCardShadowSnippet() {
    if (!_cardShadowSnippet) {
        _cardShadowSnippet = Cogl.Snippet.new(Cogl.SnippetHook.FRAGMENT, CARD_SHADOW_DECL, null);
        _cardShadowSnippet.set_replace('lum_card_shadow_main();');
    }
    return _cardShadowSnippet;
}

function getCardRimSnippet() {
    if (!_cardRimSnippet) {
        _cardRimSnippet = Cogl.Snippet.new(Cogl.SnippetHook.FRAGMENT, CARD_RIM_DECL, null);
        _cardRimSnippet.set_replace('lum_card_rim_main();');
    }
    return _cardRimSnippet;
}

const _uniformLocCache = new WeakMap();

function setF(pipeline, name, val) {
    let map = _uniformLocCache.get(pipeline);
    if (!map) {
        map = new Map();
        _uniformLocCache.set(pipeline, map);
    }
    let loc = map.get(name);
    if (loc === undefined) {
        loc = pipeline.get_uniform_location(name);
        map.set(name, loc);
    }
    if (loc >= 0)
        pipeline.set_uniform_1f(loc, Number.isFinite(val) ? val : 0.0);
}

function assignParamsIfChanged(target, next) {
    let changed = false;
    for (const [k, v] of Object.entries(next)) {
        const cur = target[k];
        if (Array.isArray(v) && Array.isArray(cur)) {
            if (v.length !== cur.length || v.some((x, i) => Math.abs(x - cur[i]) > 1e-5)) {
                target[k] = v;
                changed = true;
            }
        } else if (typeof v === 'number' && typeof cur === 'number') {
            if (Math.abs(v - cur) > 1e-5) {
                target[k] = v;
                changed = true;
            }
        } else if (cur !== v) {
            target[k] = v;
            changed = true;
        }
    }
    return changed;
}

function uploadGradientUniforms(pipeline, grad, screenW, screenH) {
    const anchors = grad?.anchors || [];
    const cnt = Math.min(8, anchors.length);
    const sigma = Number(grad?.sigma) || 0.36;
    const inv2s2 = 1.0 / (2.0 * sigma * sigma);
    setF(pipeline, 'u_aspect', screenW / Math.max(1.0, screenH));
    setF(pipeline, 'u_count', cnt);
    setF(pipeline, 'u_dark_mode', grad?.dark_mode === false ? 0.0 : 1.0);
    setF(pipeline, 'u_hud_right', Number(grad?.hud_right_norm) || 0.0);
    setF(pipeline, 'u_fade_end', Number(grad?.fade_end_norm) || 0.0);
    setF(pipeline, 'u_scrim_max', Number(grad?.scrim_max_alpha) || 0.0);
    setF(pipeline, 'u_inv_2sig2', inv2s2);
    setF(pipeline, 'u_screen_w', screenW);
    setF(pipeline, 'u_screen_h', screenH);

    for (let i = 0; i < 8; i++) {
        const a = i < cnt ? anchors[i] : null;
        setF(pipeline, `u_a${i}x`, a ? Number(a.x) : 0.5);
        setF(pipeline, `u_a${i}y`, a ? Number(a.y) : 0.5);
        setF(pipeline, `u_a${i}w`, a ? Number(a.w) : 0.0);
        setF(pipeline, `u_a${i}r`, a ? Number(a.r) : 0.06);
        setF(pipeline, `u_a${i}g`, a ? Number(a.g) : 0.08);
        setF(pipeline, `u_a${i}b`, a ? Number(a.b) : 0.11);
    }
}

export function glassStyleToId(style) {
    const s = String(style || 'regular').toLowerCase();
    if (s === 'clear')
        return 1.0;
    if (s === 'frosted')
        return 2.0;
    return 0.0;
}

export function hexToRgb01(hex) {
    const n = parseInt(String(hex || 'FFFFFF').replace('#', ''), 16);
    const v = Number.isNaN(n) ? 0xFFFFFF : n;
    return [((v >> 16) & 0xFF) / 255.0, ((v >> 8) & 0xFF) / 255.0, (v & 0xFF) / 255.0];
}

export const SpatialGradientContent = GObject.registerClass({
    Implements: [Clutter.Content],
}, class SpatialGradientContent extends GObject.Object {
    _init(coglCtx) {
        super._init();
        this._coglCtx = coglCtx;
        this._pipeline = null;
        this._grad = null;
        this._screenW = 1920;
        this._screenH = 1080;
        this._dirty = true;
        this._box = new Clutter.ActorBox();
        this._color = new Cogl.Color();
    }

    setGradient(grad, screenW, screenH) {
        this._grad = grad;
        this._screenW = Math.max(1, screenW);
        this._screenH = Math.max(1, screenH);
        this._dirty = true;
        this.invalidate();
    }

    _ensurePipeline() {
        if (this._pipeline || !this._coglCtx)
            return this._pipeline;
        const p = Cogl.Pipeline.new(this._coglCtx);
        p.set_layer_texture(0, getDummyTexture(this._coglCtx));
        p.add_snippet(getGradientSnippet());
        this._pipeline = p;
        return p;
    }

    vfunc_get_preferred_size() {
        return [false, 0, 0];
    }

    vfunc_paint_content(actor, node, _paintContext) {
        const pipe = this._ensurePipeline();
        if (!pipe)
            return;
        const alloc = actor.get_allocation_box();
        const w = alloc.get_width();
        const h = alloc.get_height();
        if (w <= 0 || h <= 0)
            return;
        if (this._dirty) {
            uploadGradientUniforms(pipe, this._grad, this._screenW, this._screenH);
            this._dirty = false;
        }
        const op = actor.get_paint_opacity() / 255.0;
        this._color.init_from_4f(op, op, op, op);
        pipe.set_color(this._color);

        const pnode = new Clutter.PipelineNode(pipe);
        this._box.init(0, 0, w, h);
        pnode.add_texture_rectangle(this._box, 0, 0, 1, 1);
        node.add_child(pnode);
    }
});

export const LiquidGlassCardContent = GObject.registerClass({
    Implements: [Clutter.Content],
}, class LiquidGlassCardContent extends GObject.Object {
    _init(coglCtx) {
        super._init();
        this._coglCtx = coglCtx;
        this._pipeline = null;
        this._grad = null;
        this._screenW = 1920;
        this._screenH = 1080;
        this._params = {
            rx: 0, ry: 0, rw: 100, rh: 50, boxX: -24, boxY: -24, boxW: 148, boxH: 108, pad: 24, radius: 22, mscale: 1.0,
            styleId: 0.0, tint: [1, 1, 1], tintW: 0.06,
            cursorX: -9999, cursorY: -9999, hoverT: 0.0, pressT: 0.0, opMult: 1.0,
        };
        this._gradDirty = true;
        this._cardDirty = true;
        this._box = new Clutter.ActorBox();
        this._color = new Cogl.Color();
    }

    setGradient(grad, screenW, screenH) {
        this._grad = grad;
        this._screenW = Math.max(1, screenW);
        this._screenH = Math.max(1, screenH);
        this._gradDirty = true;
        this.invalidate();
    }

    setCardParams(next) {
        if (assignParamsIfChanged(this._params, next)) {
            this._cardDirty = true;
            this.invalidate();
        }
    }

    _ensurePipeline() {
        if (this._pipeline || !this._coglCtx)
            return this._pipeline;
        const p = Cogl.Pipeline.new(this._coglCtx);
        p.set_layer_texture(0, getDummyTexture(this._coglCtx));
        p.add_snippet(getGlassSnippet());
        this._pipeline = p;
        return p;
    }

    vfunc_get_preferred_size() {
        return [false, 0, 0];
    }

    vfunc_paint_content(actor, node, _paintContext) {
        const pipe = this._ensurePipeline();
        if (!pipe)
            return;
        const alloc = actor.get_allocation_box();
        const w = alloc.get_width();
        const h = alloc.get_height();
        if (w <= 0 || h <= 0)
            return;

        if (this._gradDirty) {
            uploadGradientUniforms(pipe, this._grad, this._screenW, this._screenH);
            this._gradDirty = false;
        }
        if (this._cardDirty) {
            const c = this._params;
            setF(pipe, 'u_rect_x', c.rx);
            setF(pipe, 'u_rect_y', c.ry);
            setF(pipe, 'u_rect_w', c.rw);
            setF(pipe, 'u_rect_h', c.rh);
            setF(pipe, 'u_box_x', c.boxX);
            setF(pipe, 'u_box_y', c.boxY);
            setF(pipe, 'u_box_w', c.boxW);
            setF(pipe, 'u_box_h', c.boxH);
            setF(pipe, 'u_pad', c.pad);
            setF(pipe, 'u_radius', c.radius);
            setF(pipe, 'u_mscale', c.mscale);
            setF(pipe, 'u_style_id', c.styleId);
            setF(pipe, 'u_tint_r', c.tint[0]);
            setF(pipe, 'u_tint_g', c.tint[1]);
            setF(pipe, 'u_tint_b', c.tint[2]);
            setF(pipe, 'u_tint_w', c.tintW);
            setF(pipe, 'u_cursor_x', c.cursorX);
            setF(pipe, 'u_cursor_y', c.cursorY);
            setF(pipe, 'u_hover_t', c.hoverT);
            setF(pipe, 'u_press_t', c.pressT);
            setF(pipe, 'u_op_mult', c.opMult);
            this._cardDirty = false;
        }

        const op = actor.get_paint_opacity() / 255.0;
        this._color.init_from_4f(op, op, op, op);
        pipe.set_color(this._color);

        const pnode = new Clutter.PipelineNode(pipe);
        this._box.init(0, 0, w, h);
        pnode.add_texture_rectangle(this._box, 0, 0, 1, 1);
        node.add_child(pnode);
    }
});

export const CardShadowContent = GObject.registerClass({
    Implements: [Clutter.Content],
}, class CardShadowContent extends GObject.Object {
    _init(coglCtx) {
        super._init();
        this._coglCtx = coglCtx;
        this._pipeline = null;
        this._params = {
            w: 100, h: 100, pad: 44, boxW: 188, boxH: 200, radius: 22,
            hoverT: 0.0, selT: 0.0, darkMode: 1.0,
        };
        this._dirty = true;
        this._box = new Clutter.ActorBox();
        this._color = new Cogl.Color();
    }

    setParams(next) {
        if (assignParamsIfChanged(this._params, next)) {
            this._dirty = true;
            this.invalidate();
        }
    }

    _ensurePipeline() {
        if (this._pipeline || !this._coglCtx)
            return this._pipeline;
        const p = Cogl.Pipeline.new(this._coglCtx);
        p.set_layer_texture(0, getDummyTexture(this._coglCtx));
        p.add_snippet(getCardShadowSnippet());
        this._pipeline = p;
        return p;
    }

    vfunc_get_preferred_size() {
        return [false, 0, 0];
    }

    vfunc_paint_content(actor, node, _paintContext) {
        const pipe = this._ensurePipeline();
        if (!pipe)
            return;
        const alloc = actor.get_allocation_box();
        const w = alloc.get_width();
        const h = alloc.get_height();
        if (w <= 0 || h <= 0)
            return;
        if (this._dirty) {
            const c = this._params;
            setF(pipe, 'u_w', c.w);
            setF(pipe, 'u_h', c.h);
            setF(pipe, 'u_pad', c.pad);
            setF(pipe, 'u_box_w', c.boxW);
            setF(pipe, 'u_box_h', c.boxH);
            setF(pipe, 'u_radius', c.radius);
            setF(pipe, 'u_hover_t', c.hoverT);
            setF(pipe, 'u_sel_t', c.selT);
            setF(pipe, 'u_dark_mode', c.darkMode);
            this._dirty = false;
        }
        const op = actor.get_paint_opacity() / 255.0;
        this._color.init_from_4f(op, op, op, op);
        pipe.set_color(this._color);

        const pnode = new Clutter.PipelineNode(pipe);
        this._box.init(0, 0, w, h);
        pnode.add_texture_rectangle(this._box, 0, 0, 1, 1);
        node.add_child(pnode);
    }
});

export const CardRimContent = GObject.registerClass({
    Implements: [Clutter.Content],
}, class CardRimContent extends GObject.Object {
    _init(coglCtx) {
        super._init();
        this._coglCtx = coglCtx;
        this._pipeline = null;
        this._grad = null;
        this._screenW = 1920;
        this._screenH = 1080;
        this._gradDirty = true;
        this._params = {
            cardX: 0, cardY: 0, w: 100, h: 100, pad: 14, boxW: 128, boxH: 128, radius: 22,
            selT: 0.0, hoverT: 0.0, acc: [1, 1, 1], maskCorners: 0.0,
        };
        this._dirty = true;
        this._box = new Clutter.ActorBox();
        this._color = new Cogl.Color();
    }

    setGradient(grad, screenW, screenH) {
        this._grad = grad;
        this._screenW = Math.max(1, screenW);
        this._screenH = Math.max(1, screenH);
        this._gradDirty = true;
        this.invalidate();
    }

    setParams(next) {
        if (assignParamsIfChanged(this._params, next)) {
            this._dirty = true;
            this.invalidate();
        }
    }

    _ensurePipeline() {
        if (this._pipeline || !this._coglCtx)
            return this._pipeline;
        const p = Cogl.Pipeline.new(this._coglCtx);
        p.set_layer_texture(0, getDummyTexture(this._coglCtx));
        p.add_snippet(getCardRimSnippet());
        this._pipeline = p;
        return p;
    }

    vfunc_get_preferred_size() {
        return [false, 0, 0];
    }

    vfunc_paint_content(actor, node, _paintContext) {
        const pipe = this._ensurePipeline();
        if (!pipe)
            return;
        const alloc = actor.get_allocation_box();
        const w = alloc.get_width();
        const h = alloc.get_height();
        if (w <= 0 || h <= 0)
            return;
        if (this._gradDirty) {
            uploadGradientUniforms(pipe, this._grad, this._screenW, this._screenH);
            this._gradDirty = false;
        }
        if (this._dirty) {
            const c = this._params;
            setF(pipe, 'u_card_x', c.cardX);
            setF(pipe, 'u_card_y', c.cardY);
            setF(pipe, 'u_w', c.w);
            setF(pipe, 'u_h', c.h);
            setF(pipe, 'u_pad', c.pad);
            setF(pipe, 'u_box_w', c.boxW);
            setF(pipe, 'u_box_h', c.boxH);
            setF(pipe, 'u_radius', c.radius);
            setF(pipe, 'u_sel_t', c.selT);
            setF(pipe, 'u_hover_t', c.hoverT);
            setF(pipe, 'u_acc_r', c.acc[0]);
            setF(pipe, 'u_acc_g', c.acc[1]);
            setF(pipe, 'u_acc_b', c.acc[2]);
            setF(pipe, 'u_mask_corners', c.maskCorners);
            this._dirty = false;
        }
        const op = actor.get_paint_opacity() / 255.0;
        this._color.init_from_4f(op, op, op, op);
        pipe.set_color(this._color);

        const pnode = new Clutter.PipelineNode(pipe);
        this._box.init(0, 0, w, h);
        pnode.add_texture_rectangle(this._box, 0, 0, 1, 1);
        node.add_child(pnode);
    }
});
