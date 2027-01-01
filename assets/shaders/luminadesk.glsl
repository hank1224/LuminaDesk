// LuminaDesk v4 Canonical GLSL Shaders — Ported faithfully from assets/shaders/luminadesk.hlsl
// Implements:
//   1. Spatial Gaussian RBF Gradient + Borderless Left Scrim + Triangular-PDF Dither
//   2. Dual-Kawase Frosted Blur (Downsample & Upsample)
//   3. Apple Liquid Glass (.regular / .clear / .frosted): bevel refraction + micro-dispersion
//      + WCAG AA adaptive luminance tint floor + Fresnel & cursor-tracking specular rim
//   4. Photo Card: Display P3 -> sRGB/scRGB matrix + linear-light card dimming (0.91) + specular rim
//
// Compatible with OpenGL 3.3+ / OpenGL ES 3.0+ / Cogl GLSL (GNOME Shell 46-50) & future wlr-layer-shell.

#ifdef LUMINA_STANDALONE_GLSL
#version 330 core
#endif

// --- Color Space & Math Helpers ---

float srgb_to_linear_ch(float c) {
    c = clamp(c, 0.0, 1.0);
    return (c <= 0.04045) ? (c / 12.92) : pow((c + 0.055) / 1.055, 2.4);
}

vec3 srgb_to_linear(vec3 c) {
    return vec3(
        srgb_to_linear_ch(c.r),
        srgb_to_linear_ch(c.g),
        srgb_to_linear_ch(c.b)
    );
}

float linear_to_srgb_ch(float c) {
    c = clamp(c, 0.0, 1.0);
    return (c <= 0.0031308) ? (12.92 * c) : (1.055 * pow(c, 1.0 / 2.4) - 0.055);
}

vec3 linear_to_srgb(vec3 c) {
    return vec3(
        linear_to_srgb_ch(c.r),
        linear_to_srgb_ch(c.g),
        linear_to_srgb_ch(c.b)
    );
}

// Exact D65 Display P3 linear -> BT.709 / scRGB linear 3x3 matrix (docs/hdr-sdr-spec.md)
vec3 p3_linear_to_scrgb(vec3 p3) {
    return vec3(
         1.2249401 * p3.r - 0.2249402 * p3.g,
        -0.0420569 * p3.r + 1.0420571 * p3.g,
        -0.0196376 * p3.r - 0.0786361 * p3.g + 1.0982736 * p3.b
    );
}

vec3 boost_saturation(vec3 c, float sat) {
    float lum = dot(c, vec3(0.2126, 0.7152, 0.0722));
    return mix(vec3(lum), c, sat);
}

float hash12(vec2 p) {
    vec3 p3 = fract(vec3(p.xyx) * 0.1031);
    p3 += dot(p3, p3.yzx + 33.33);
    return fract((p3.x + p3.y) * p3.z);
}

vec3 triangular_dither(vec2 pixel_pos) {
    float r = hash12(pixel_pos + vec2(0.0, 0.0)) + hash12(pixel_pos + vec2(17.3, 41.7)) - 1.0;
    float g = hash12(pixel_pos + vec2(53.1, 11.9)) + hash12(pixel_pos + vec2(97.7, 23.3)) - 1.0;
    float b = hash12(pixel_pos + vec2(131.3, 71.1)) + hash12(pixel_pos + vec2(19.9, 89.3)) - 1.0;
    return vec3(r, g, b);
}

float sd_rounded_box(vec2 p, vec2 half_size, float radius) {
    vec2 q = abs(p) - (half_size - vec2(radius));
    return length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - radius;
}

vec2 sd_rounded_box_normal(vec2 p, vec2 half_size, float radius) {
    vec2 s = vec2(p.x >= 0.0 ? 1.0 : -1.0, p.y >= 0.0 ? 1.0 : -1.0);
    vec2 q = abs(p) - (half_size - vec2(radius));
    if (q.x > 0.0 && q.y > 0.0) {
        return normalize(s * q);
    }
    return (q.x > q.y) ? vec2(s.x, 0.0) : vec2(0.0, s.y);
}

// =========================================================================
// PASS 0A: Spatial Gaussian RBF Gradient + Borderless Left Scrim
// =========================================================================

vec3 eval_spatial_rbf(
    vec2 uv,
    float aspect,
    int count,
    vec4 anchors_pos[8],
    vec4 anchors_col[8],
    float inv_2sig2,
    float dark_mode,
    float hud_right,
    float fade_end,
    float scrim_max
) {
    vec3 sum_c = vec3(0.0);
    float sum_w = 0.0;
    for (int i = 0; i < 8; i++) {
        if (i < count) {
            vec2 d = vec2((uv.x - anchors_pos[i].x) * aspect, uv.y - anchors_pos[i].y);
            float w = anchors_pos[i].z * exp(-dot(d, d) * inv_2sig2) + 1e-6;
            sum_c += anchors_col[i].rgb * w;
            sum_w += w;
        }
    }
    vec3 c = (sum_w > 0.0) ? (sum_c / sum_w) : vec3(0.06, 0.08, 0.11);

    float a = 0.0;
    if (scrim_max > 0.0001 && uv.x < fade_end) {
        float flat_end = hud_right * 0.72;
        if (uv.x <= flat_end) {
            a = scrim_max;
        } else {
            float u = clamp((uv.x - flat_end) / max(1e-4, fade_end - flat_end), 0.0, 1.0);
            float sm = 1.0 - (3.0 * u * u - 2.0 * u * u * u);
            a = scrim_max * max(0.0, sm);
        }
    }
    vec3 tint = (dark_mode > 0.5) ? vec3(8.0 / 255.0, 12.0 / 255.0, 18.0 / 255.0) : vec3(1.0);
    return clamp(mix(c, tint, a), 0.0, 1.0);
}

// =========================================================================
// PASS 0B: Dual-Kawase Frosted Blur
// =========================================================================

vec4 kawase_downsample(sampler2D src, vec2 uv, vec2 inv_src, float offset_scale) {
    vec2 hp = inv_src * offset_scale;
    vec4 sum = texture(src, uv) * 4.0;
    sum += texture(src, uv - hp);
    sum += texture(src, uv + hp);
    sum += texture(src, uv + vec2(hp.x, -hp.y));
    sum += texture(src, uv - vec2(hp.x, -hp.y));
    return sum * 0.125;
}

vec4 kawase_upsample(sampler2D src, vec2 uv, vec2 inv_src, float offset_scale) {
    vec2 hp = inv_src * offset_scale;
    vec4 sum = vec4(0.0);
    sum += texture(src, uv + vec2(-hp.x * 2.0, 0.0));
    sum += texture(src, uv + vec2(-hp.x, hp.y)) * 2.0;
    sum += texture(src, uv + vec2(0.0, hp.y * 2.0));
    sum += texture(src, uv + vec2(hp.x, hp.y)) * 2.0;
    sum += texture(src, uv + vec2(hp.x * 2.0, 0.0));
    sum += texture(src, uv + vec2(hp.x, -hp.y)) * 2.0;
    sum += texture(src, uv + vec2(0.0, -hp.y * 2.0));
    sum += texture(src, uv + vec2(-hp.x, -hp.y)) * 2.0;
    return sum * (1.0 / 12.0);
}

// =========================================================================
// PASS 2: Linear-Light Photo Card Dimming Parity (docs/hdr-sdr-spec.md §4)
// =========================================================================

vec3 apply_card_dimming_sdr(vec3 base_srgb, bool is_p3, float dim_factor) {
    if (is_p3) {
        vec3 lin = p3_linear_to_scrgb(srgb_to_linear(base_srgb));
        return linear_to_srgb(clamp(lin * dim_factor, 0.0, 1.0));
    }
    if (dim_factor < 0.999) {
        return linear_to_srgb(clamp(srgb_to_linear(base_srgb) * dim_factor, 0.0, 1.0));
    }
    return base_srgb;
}

// =========================================================================
// PASS 3: Apple Liquid Glass (.regular / .clear / .frosted)
// =========================================================================

vec4 eval_liquid_glass_panel(
    vec2 p_px,
    vec2 rect_xy,
    vec2 rect_wh,
    float radius,
    float mscale,
    bool dark_mode,
    float style_id,
    vec3 frosted_bg,
    vec3 rim_sharp_bg,
    vec3 tint_rgb,
    float tint_strength,
    vec2 cursor_px,
    float hov_t,
    float prs_t,
    float op_mult,
    float bevel_px
) {
    vec2 center = rect_xy + rect_wh * 0.5;
    vec2 half_sz = rect_wh * 0.5;
    float r = min(radius, min(half_sz.x, half_sz.y) * 0.5);

    vec2 rel = p_px - center;
    float d = sd_rounded_box(rel, half_sz, r);
    vec2 nrm = sd_rounded_box_normal(rel, half_sz, r);
    float mask = 1.0 - smoothstep(-0.65, 0.65, d);

    // 1. Subtle floating shadow beneath glass panel
    vec2 sh_rel = p_px - (center + vec2(0.0, (5.5 - 2.0 * prs_t) * mscale));
    float d_sh = sd_rounded_box(sh_rel, half_sz, r);
    float sh_sig = (13.0 + 3.0 * hov_t) * mscale;
    float sh_a = clamp(0.5 - 0.5 * tanh(d_sh / (sh_sig * 0.65)), 0.0, 1.0) * (dark_mode ? 0.28 : 0.14) * op_mult;

    vec3 out_rgb = vec3(0.0);
    float out_a = sh_a;

    if (mask > 0.001) {
        float bevel_w = max(8.0, bevel_px * mscale);
        float edge_t = clamp(1.0 - (-d) / bevel_w, 0.0, 1.0);
        float lens_curve = edge_t * edge_t * (3.0 - 2.0 * edge_t);

        vec3 glass_bg = mix(frosted_bg, rim_sharp_bg, lens_curve * 0.28);
        glass_bg = max(boost_saturation(glass_bg, 1.22), vec3(0.0));

        // WCAG AA Adaptive Contrast Guard
        float bg_lum = dot(glass_bg, vec3(0.2126, 0.7152, 0.0722));
        vec3 base_tint = dark_mode ? vec3(0.06, 0.08, 0.11) : vec3(0.95, 0.97, 0.99);
        float style_bias = (style_id > 1.5) ? 0.16 : ((style_id > 0.5) ? -0.14 : 0.0);
        float adaptive_floor = dark_mode
            ? clamp(mix(0.32, 0.54, clamp((bg_lum - 0.12) * 2.2, 0.0, 1.0)) + style_bias, 0.0, 1.0)
            : clamp(mix(0.46, 0.64, clamp((0.55 - bg_lum) * 2.2, 0.0, 1.0)) + style_bias, 0.0, 1.0);
        vec3 glass_col = mix(glass_bg, base_tint, adaptive_floor);

        // Material You accent / alert tint + hover/press luminescence
        float tint_amt = clamp(tint_strength + hov_t * 0.08 + prs_t * 0.14, 0.0, 1.0);
        glass_col = mix(glass_col, tint_rgb, tint_amt * 0.42);

        // Overhead internal sheen + cursor proximity luminescence
        float v_grad = clamp(1.0 - (p_px.y - rect_xy.y) / max(1.0, rect_wh.y), 0.0, 1.0);
        float top_sheen = pow(v_grad, 2.6) * (dark_mode ? 0.065 : 0.14);
        vec2 to_cur = p_px - cursor_px;
        float cur_glow = exp(-dot(to_cur, to_cur) / (210.0 * 210.0 * mscale * mscale)) * (0.065 + 0.095 * hov_t + 0.08 * prs_t);
        glass_col += vec3(1.0) * (top_sheen + cur_glow) * (dark_mode ? 1.0 : 0.7);

        // Subtle bottom-right thick-glass inner caustic
        vec2 light_dir = normalize(vec2(-0.55, -0.83));
        float inner_caustic = lens_curve * clamp(-dot(nrm, light_dir), 0.0, 1.0) * (dark_mode ? 0.07 : 0.05);
        glass_col += mix(vec3(1.0), tint_rgb, 0.35) * inner_caustic;

        float ga = mask * op_mult;
        out_rgb = glass_col * ga + out_rgb * (1.0 - ga);
        out_a = ga + out_a * (1.0 - ga);
    }

    // 4. Fresnel & Cursor-Tracking Specular Glass Rim
    float rim_w = (1.35 + 0.35 * hov_t) * mscale;
    float rim_band = 1.0 - smoothstep(-0.55, 0.55, abs(d + 0.5 * rim_w) - 0.5 * rim_w);
    if (rim_band > 0.001) {
        vec2 light_dir = normalize(vec2(-0.52, -0.85));
        float top_left = clamp(dot(nrm, light_dir) * 0.5 + 0.5, 0.0, 1.0);
        float bot_right = clamp(dot(nrm, -light_dir) * 0.5 + 0.5, 0.0, 1.0);

        vec2 cur_d = p_px - cursor_px;
        float cur_spec = exp(-dot(cur_d, cur_d) / (155.0 * 155.0 * mscale * mscale)) * (0.55 + 0.40 * hov_t);

        vec3 spec_col = mix(vec3(1.0), tint_rgb, tint_strength * 0.55);
        float rim_strength = (dark_mode ? 0.22 : 0.32)
            + pow(top_left, 2.2) * (dark_mode ? 0.46 : 0.52)
            + pow(bot_right, 3.0) * (dark_mode ? 0.16 : 0.14)
            + cur_spec;
        float ra = clamp(rim_band * rim_strength, 0.0, 1.0) * op_mult;
        out_rgb = spec_col * ra + out_rgb * (1.0 - ra);
        out_a = ra + out_a * (1.0 - ra);
    }

    return vec4(clamp(out_rgb, 0.0, 1.0), clamp(out_a, 0.0, 1.0));
}
