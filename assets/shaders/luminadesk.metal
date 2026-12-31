// LuminaDesk v4 Metal Shaders — Faithful 1:1 Port of assets/shaders/luminadesk.hlsl
// Apple Liquid Glass (.regular / .clear / .frosted) + Dual-Kawase Frosted Blur
// + 16-bit extendedLinearDisplayP3 EDR + Zero-Copy P010/NV12 Video HDR->SDR Tonemap
//
// Strictly follows docs/hdr-sdr-spec.md:
//   - On macOS CAMetalLayer (rgba16Float, extendedLinearDisplayP3), 1.0 natively equals
//     system SDR white (sdr_white_scale = 1.0), headroom = maximumExtendedDynamicRangeColorComponentValue.
//   - HLG (arib-std-b67) / PQ (smpte2084) -> linear / 130 nits -> BT.709 -> Hable(desat=0, peak=10.0)
//     -> sRGB (iec61966-2-1) or extended linear Display P3.
//   - Linear-light perceptual dimming parity across HDR and SDR outputs.

#include <metal_stdlib>
using namespace metal;

struct VSOut {
    float4 pos [[position]];
    float2 uv;
};

// Clockwise fullscreen triangle (origin top-left matching D3D11 UV space)
vertex VSOut fullscreenVertex(uint vid [[vertex_id]]) {
    VSOut o;
    float2 uv = float2((vid << 1) & 2, vid & 2);
    o.uv = uv;
    o.pos = float4(uv.x * 2.0 - 1.0, 1.0 - uv.y * 2.0, 0.0, 1.0);
    return o;
}

// --- Color Space & Math Helpers ---

static inline float srgb_to_linear_ch(float c) {
    c = clamp(c, 0.0, 1.0);
    return (c <= 0.04045) ? (c / 12.92) : pow((c + 0.055) / 1.055, 2.4);
}

static inline float3 srgb_to_linear(float3 c) {
    return float3(
        srgb_to_linear_ch(c.r),
        srgb_to_linear_ch(c.g),
        srgb_to_linear_ch(c.b)
    );
}

static inline float linear_to_srgb_ch(float c) {
    c = clamp(c, 0.0, 1.0);
    return (c <= 0.0031308) ? (12.92 * c) : (1.055 * pow(c, 1.0 / 2.4) - 0.055);
}

static inline float3 linear_to_srgb(float3 c) {
    return float3(
        linear_to_srgb_ch(c.r),
        linear_to_srgb_ch(c.g),
        linear_to_srgb_ch(c.b)
    );
}

// Exact D65 Display P3 linear -> BT.709 / sRGB linear 3x3 matrix
static inline float3 p3_linear_to_bt709(float3 p3) {
    return float3(
         1.2249401 * p3.r - 0.2249402 * p3.g,
        -0.0420569 * p3.r + 1.0420571 * p3.g,
        -0.0196376 * p3.r - 0.0786361 * p3.g + 1.0982736 * p3.b
    );
}

// Exact D65 BT.709 / sRGB linear -> Display P3 linear 3x3 matrix
static inline float3 bt709_linear_to_p3(float3 c) {
    return float3(
         0.8224621 * c.r + 0.1775380 * c.g,
         0.0331941 * c.r + 0.9668058 * c.g,
         0.0170827 * c.r + 0.0723974 * c.g + 0.9105199 * c.b
    );
}

static inline float3 boost_saturation(float3 c, float sat) {
    float lum = dot(c, float3(0.2126, 0.7152, 0.0722));
    return mix(float3(lum), c, sat);
}

static inline float hash12(float2 p) {
    float3 p3 = fract(float3(p.xyx) * 0.1031);
    p3 += dot(p3, p3.yzx + 33.33);
    return fract((p3.x + p3.y) * p3.z);
}

static inline float3 triangular_dither(float2 pixel_pos) {
    float r = hash12(pixel_pos + float2(0.0, 0.0)) + hash12(pixel_pos + float2(17.3, 41.7)) - 1.0;
    float g = hash12(pixel_pos + float2(53.1, 11.9)) + hash12(pixel_pos + float2(97.7, 23.3)) - 1.0;
    float b = hash12(pixel_pos + float2(131.3, 71.1)) + hash12(pixel_pos + float2(19.9, 89.3)) - 1.0;
    return float3(r, g, b);
}

static inline float sd_rounded_box(float2 p, float2 half_size, float radius) {
    float2 q = abs(p) - (half_size - radius);
    return length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - radius;
}

static inline float2 sd_rounded_box_normal(float2 p, float2 half_size, float radius) {
    float2 s = float2(p.x >= 0.0 ? 1.0 : -1.0, p.y >= 0.0 ? 1.0 : -1.0);
    float2 q = abs(p) - (half_size - radius);
    if (q.x > 0.0 && q.y > 0.0) {
        return normalize(s * q);
    }
    return (q.x > q.y) ? float2(s.x, 0.0) : float2(0.0, s.y);
}

// =========================================================================
// PASS 0A: Offline Bake of Spatial Gaussian RBF Gradient -> RGBA16Float
// =========================================================================

struct BakeGradCB {
    float4 anchors_pos[8]; // (x, y, weight, unused)
    float4 anchors_col[8]; // (r, g, b, unused) in sRGB [0..1]
    float4 meta0;          // x=aspect, y=count, z=dark_mode, w=hud_right_norm
    float4 meta1;          // x=fade_end_norm, y=scrim_max, z=inv_2sig2, w=hdr_mode (1=extendedLinearDisplayP3, 0=sRGB)
};

fragment float4 bakeGradientFragment(
    VSOut inp [[stage_in]],
    constant BakeGradCB& cb [[buffer(0)]]
) {
    float2 uv = inp.uv;
    float aspect = cb.meta0.x;
    int count = int(round(cb.meta0.y));
    float dark_mode = cb.meta0.z;
    float hud_right = cb.meta0.w;
    float fade_end = cb.meta1.x;
    float scrim_max = cb.meta1.y;
    float inv_2sig2 = cb.meta1.z;
    bool hdr_mode = (cb.meta1.w > 0.5);

    float3 sum_c = float3(0.0);
    float sum_w = 0.0;
    for (int i = 0; i < 8; i++) {
        if (i < count) {
            float2 d = float2((uv.x - cb.anchors_pos[i].x) * aspect, uv.y - cb.anchors_pos[i].y);
            float w = cb.anchors_pos[i].z * exp(-dot(d, d) * inv_2sig2) + 1e-6;
            sum_c += cb.anchors_col[i].rgb * w;
            sum_w += w;
        }
    }
    float3 c = (sum_w > 0.0) ? (sum_c / sum_w) : float3(0.06, 0.08, 0.11);

    float a = 0.0;
    if (uv.x < fade_end) {
        float flat_end = hud_right * 0.72;
        if (uv.x <= flat_end) {
            a = scrim_max;
        } else {
            float u = clamp((uv.x - flat_end) / max(1e-4, fade_end - flat_end), 0.0, 1.0);
            float sm = 1.0 - (3.0 * u * u - 2.0 * u * u * u);
            a = scrim_max * max(0.0, sm);
        }
    }
    float3 tint = (dark_mode > 0.5) ? float3(8.0 / 255.0, 12.0 / 255.0, 18.0 / 255.0) : float3(1.0);
    float3 out_srgb = mix(c, tint, a);
    if (hdr_mode) {
        float3 lin_p3 = bt709_linear_to_p3(srgb_to_linear(out_srgb));
        return float4(max(lin_p3, 0.0), 1.0);
    }
    return float4(clamp(out_srgb, 0.0, 1.0), 1.0);
}

// =========================================================================
// PASS 0B: Dual-Kawase Frosted Blur (Downsample & Upsample)
// =========================================================================

struct BlurCB {
    float4 blur_params; // x=inv_src_w, y=inv_src_h, z=offset_scale, w=unused
};

constexpr sampler sLinear(coord::normalized, address::clamp_to_edge, filter::linear);

fragment float4 kawaseDownFragment(
    VSOut inp [[stage_in]],
    texture2d<float> tBlurSrc [[texture(0)]],
    constant BlurCB& cb [[buffer(0)]]
) {
    float2 hp = cb.blur_params.xy * cb.blur_params.z;
    float4 sum = tBlurSrc.sample(sLinear, inp.uv) * 4.0;
    sum += tBlurSrc.sample(sLinear, inp.uv - hp);
    sum += tBlurSrc.sample(sLinear, inp.uv + hp);
    sum += tBlurSrc.sample(sLinear, inp.uv + float2(hp.x, -hp.y));
    sum += tBlurSrc.sample(sLinear, inp.uv - float2(hp.x, -hp.y));
    return sum * (1.0 / 8.0);
}

fragment float4 kawaseUpFragment(
    VSOut inp [[stage_in]],
    texture2d<float> tBlurSrc [[texture(0)]],
    constant BlurCB& cb [[buffer(0)]]
) {
    float2 hp = cb.blur_params.xy * cb.blur_params.z;
    float4 sum = float4(0.0);
    sum += tBlurSrc.sample(sLinear, inp.uv + float2(-hp.x * 2.0, 0.0));
    sum += tBlurSrc.sample(sLinear, inp.uv + float2(-hp.x, hp.y)) * 2.0;
    sum += tBlurSrc.sample(sLinear, inp.uv + float2(0.0, hp.y * 2.0));
    sum += tBlurSrc.sample(sLinear, inp.uv + float2(hp.x, hp.y)) * 2.0;
    sum += tBlurSrc.sample(sLinear, inp.uv + float2(hp.x * 2.0, 0.0));
    sum += tBlurSrc.sample(sLinear, inp.uv + float2(hp.x, -hp.y)) * 2.0;
    sum += tBlurSrc.sample(sLinear, inp.uv + float2(0.0, -hp.y * 2.0));
    sum += tBlurSrc.sample(sLinear, inp.uv + float2(-hp.x, -hp.y)) * 2.0;
    return sum * (1.0 / 12.0);
}

// =========================================================================
// PASS 1: Fast 120Hz Cached Backdrop Composite + Triangular-PDF Dither
// =========================================================================

struct CompositeCB {
    float4 comp_params; // x=blend (0=prev, 1=cur), y=hdr_mode, z=has_prev, w=sdr_white_scale (1.0 on macOS)
};

fragment float4 backdropCompositeFragment(
    VSOut inp [[stage_in]],
    texture2d<float> tBgCur [[texture(0)]],
    texture2d<float> tBgPrev [[texture(1)]],
    constant CompositeCB& cb [[buffer(0)]]
) {
    float3 cur_c = tBgCur.sample(sLinear, inp.uv).rgb;
    float blend = clamp(cb.comp_params.x, 0.0, 1.0);
    bool hdr_mode = (cb.comp_params.y > 0.5);
    bool has_prev = (cb.comp_params.z > 0.5);
    float sdr_scale = max(1.0, cb.comp_params.w);

    float3 col = cur_c;
    if (has_prev && blend < 0.9999) {
        float3 prev_c = tBgPrev.sample(sLinear, inp.uv).rgb;
        col = mix(prev_c, cur_c, blend);
    }

    if (hdr_mode) {
        col = col * sdr_scale + triangular_dither(inp.pos.xy) * (sdr_scale / 2048.0);
        return float4(max(col, 0.0), 1.0);
    } else {
        col = clamp(col + triangular_dither(inp.pos.xy) * (1.0 / 255.0), 0.0, 1.0);
        return float4(col, 1.0);
    }
}

// =========================================================================
// PASS 2: Apple-Style Photo Card (16-bit EDR + Spring Lift + Specular Rim)
// =========================================================================

struct CardCB {
    float4 viewport_shadow; // x=screen_w, y=screen_h, z=shadow_pad, w=shadow_off_y
    float4 slot_rect;       // x=slot_x, y=slot_y, z=slot_w, w=slot_h
    float4 card_params;     // x=radius_px, y=alpha, z=headroom, w=mscale
    float4 flags;           // x=is_p3, y=has_gainmap, z=hdr_mode, w=select_t
    float4 accent_hover;    // x=accent_r, y=accent_g, z=accent_b (sRGB), w=hover_t
    float4 cursor_dim;      // x=cursor_x_px, y=cursor_y_px, z=dim_factor, w=sdr_white_scale
};

vertex VSOut cardVertex(uint vid [[vertex_id]], constant CardCB& cb [[buffer(0)]]) {
    float pad = cb.viewport_shadow.z;
    float x0 = cb.slot_rect.x - pad;
    float y0 = cb.slot_rect.y - pad;
    float x1 = cb.slot_rect.x + cb.slot_rect.z + pad;
    float y1 = cb.slot_rect.y + cb.slot_rect.w + pad + cb.viewport_shadow.w;

    float2 corner = float2((vid == 1 || vid == 3) ? x1 : x0, (vid >= 2) ? y1 : y0);
    float2 ndc = float2(
        (corner.x / cb.viewport_shadow.x) * 2.0 - 1.0,
        1.0 - (corner.y / cb.viewport_shadow.y) * 2.0
    );
    VSOut o;
    o.pos = float4(ndc, 0.0, 1.0);
    o.uv = corner;
    return o;
}

static inline float3 accent_to_output(float3 srgb_acc, bool hdr_mode) {
    return hdr_mode ? max(bt709_linear_to_p3(srgb_to_linear(srgb_acc)), 0.0) : srgb_acc;
}

fragment float4 cardFragment(
    VSOut inp [[stage_in]],
    texture2d<float> tBase [[texture(0)]],
    texture2d<float> tGain [[texture(1)]],
    constant CardCB& cb [[buffer(0)]]
) {
    float2 p_px = inp.uv;
    float2 center = cb.slot_rect.xy + cb.slot_rect.zw * 0.5;
    float2 half_sz = cb.slot_rect.zw * 0.5;
    float radius = min(cb.card_params.x, min(half_sz.x, half_sz.y) * 0.5);
    float alpha_mult = clamp(cb.card_params.y, 0.0, 1.0);
    float headroom = max(1.0, cb.card_params.z);
    float mscale = max(1.0, cb.card_params.w);
    bool is_p3 = (cb.flags.x > 0.5);
    bool has_gm = (cb.flags.y > 0.5);
    bool hdr_mode = (cb.flags.z > 0.5);
    float sel_t = clamp(cb.flags.w, 0.0, 1.0);
    float hov_t = clamp(cb.accent_hover.w, 0.0, 1.0);
    float dim_factor = cb.cursor_dim.z;

    // 1. Dynamic elevated drop shadow
    float lift_boost = max(sel_t, hov_t * 0.65);
    float sh_off_y = cb.viewport_shadow.w * (1.0 + lift_boost * 0.55);
    float2 shadow_p = p_px - (center + float2(0.0, sh_off_y));
    float d_shadow = sd_rounded_box(shadow_p, half_sz, radius);
    float shadow_sigma = max(10.0, 18.0 * mscale) * (1.0 + lift_boost * 0.45);
    float shadow_cov = clamp(0.5 - 0.5 * tanh(d_shadow / (shadow_sigma * 0.65)), 0.0, 1.0);
    float shadow_a = shadow_cov * ((92.0 + 48.0 * lift_boost) / 255.0) * alpha_mult;

    float2 rel = p_px - center;
    float d = sd_rounded_box(rel, half_sz, radius);
    float2 nrm = sd_rounded_box_normal(rel, half_sz, radius);
    float card_mask = 1.0 - smoothstep(-0.65, 0.65, d);

    float3 out_rgb = float3(0.0);
    float out_a = shadow_a;

    // 2. Soft Material You ambient bloom halo behind selected photo
    if (sel_t > 0.005) {
        float3 acc_c = accent_to_output(cb.accent_hover.rgb, hdr_mode);
        float glow_sigma = 16.0 * mscale;
        float glow_cov = exp(-max(d, 0.0) / glow_sigma) * clamp(1.0 - max(d, 0.0) / (glow_sigma * 2.4), 0.0, 1.0);
        float ga = glow_cov * 0.30 * sel_t * alpha_mult;
        out_rgb = acc_c * ga + out_rgb * (1.0 - ga);
        out_a = ga + out_a * (1.0 - ga);
    }

    // 3. Pure luminous photo content
    if (card_mask > 0.001) {
        float2 tex_uv = clamp((p_px - cb.slot_rect.xy) / max(float2(1.0), cb.slot_rect.zw), 0.0, 1.0);
        float3 base_enc = tBase.sample(sLinear, tex_uv).rgb;

        float3 photo_col;
        if (hdr_mode) {
            float3 lin = srgb_to_linear(base_enc);
            if (!is_p3) {
                lin = max(bt709_linear_to_p3(lin), 0.0);
            }
            if (has_gm) {
                // Gain map encodes [0..1] linear headroom boost (Apple HEIC)
                // When texture is already expanded by CoreImage into rgba16Float, has_gm is set to false.
                float gm_lin = srgb_to_linear_ch(tGain.sample(sLinear, tex_uv).r);
                lin *= (1.0 + (headroom - 1.0) * gm_lin);
            }
            photo_col = lin * dim_factor;
        } else {
            if (is_p3) {
                float3 lin = p3_linear_to_bt709(srgb_to_linear(base_enc));
                photo_col = linear_to_srgb(clamp(lin * dim_factor, 0.0, 1.0));
            } else if (dim_factor < 0.999) {
                photo_col = linear_to_srgb(clamp(srgb_to_linear(base_enc) * dim_factor, 0.0, 1.0));
            } else {
                photo_col = base_enc;
            }
        }

        if (hov_t > 0.01) {
            float dist_cur = length(p_px - cb.cursor_dim.xy) / max(240.0, length(half_sz));
            float sheen = exp(-dist_cur * dist_cur * 4.5) * 0.055 * hov_t;
            photo_col += float3(sheen);
        }

        float pa = card_mask * alpha_mult;
        out_rgb = photo_col * pa + out_rgb * (1.0 - pa);
        out_a = pa + out_a * (1.0 - pa);
    }

    // 4. Apple Specular Bevel Rim
    float rim_w = (1.35 + 0.85 * sel_t + 0.40 * hov_t) * mscale;
    float rim_band = 1.0 - smoothstep(-0.55, 0.55, abs(d + 0.45 * rim_w) - 0.5 * rim_w);
    if (rim_band > 0.001) {
        float2 studio_dir = normalize(float2(-0.55, -0.83));
        float top_left = clamp(dot(nrm, studio_dir) * 0.5 + 0.5, 0.0, 1.0);
        float2 to_cur = cb.cursor_dim.xy - p_px;
        float cur_dist = length(to_cur);
        float cur_glint = exp(-cur_dist * cur_dist / (320.0 * 320.0 * mscale * mscale)) * (0.45 * hov_t + 0.35 * sel_t);

        float3 acc_c = accent_to_output(cb.accent_hover.rgb, hdr_mode);
        float3 white_c = float3(1.0);
        float3 rim_col = mix(white_c, mix(acc_c, white_c, 0.42 + 0.38 * top_left), sel_t);
        float base_ra = 0.24 + 0.14 * top_left;
        float sel_ra = mix(base_ra, 0.68 + 0.26 * top_left, sel_t) + cur_glint;
        float ra = clamp(rim_band * sel_ra, 0.0, 1.0) * alpha_mult;
        out_rgb = rim_col * ra + out_rgb * (1.0 - ra);
        out_a = ra + out_a * (1.0 - ra);
    }

    if (hdr_mode) {
        out_rgb *= max(1.0, cb.cursor_dim.w);
    }
    return float4(out_rgb, out_a);
}

// Pre-expanded CoreImage EDR texture card pass (already linear Display P3 in rgba16Float!)
fragment float4 cardEDRFragment(
    VSOut inp [[stage_in]],
    texture2d<float> tBase [[texture(0)]],
    texture2d<float> tGain [[texture(1)]],
    constant CardCB& cb [[buffer(0)]]
) {
    float2 p_px = inp.uv;
    float2 center = cb.slot_rect.xy + cb.slot_rect.zw * 0.5;
    float2 half_sz = cb.slot_rect.zw * 0.5;
    float radius = min(cb.card_params.x, min(half_sz.x, half_sz.y) * 0.5);
    float alpha_mult = clamp(cb.card_params.y, 0.0, 1.0);
    float headroom = max(1.0, cb.card_params.z);
    float mscale = max(1.0, cb.card_params.w);
    bool hdr_mode = (cb.flags.z > 0.5);
    float sel_t = clamp(cb.flags.w, 0.0, 1.0);
    float hov_t = clamp(cb.accent_hover.w, 0.0, 1.0);
    float dim_factor = cb.cursor_dim.z;

    float lift_boost = max(sel_t, hov_t * 0.65);
    float sh_off_y = cb.viewport_shadow.w * (1.0 + lift_boost * 0.55);
    float2 shadow_p = p_px - (center + float2(0.0, sh_off_y));
    float d_shadow = sd_rounded_box(shadow_p, half_sz, radius);
    float shadow_sigma = max(10.0, 18.0 * mscale) * (1.0 + lift_boost * 0.45);
    float shadow_cov = clamp(0.5 - 0.5 * tanh(d_shadow / (shadow_sigma * 0.65)), 0.0, 1.0);
    float shadow_a = shadow_cov * ((92.0 + 48.0 * lift_boost) / 255.0) * alpha_mult;

    float2 rel = p_px - center;
    float d = sd_rounded_box(rel, half_sz, radius);
    float2 nrm = sd_rounded_box_normal(rel, half_sz, radius);
    float card_mask = 1.0 - smoothstep(-0.65, 0.65, d);

    float3 out_rgb = float3(0.0);
    float out_a = shadow_a;

    if (sel_t > 0.005) {
        float3 acc_c = accent_to_output(cb.accent_hover.rgb, hdr_mode);
        float glow_sigma = 16.0 * mscale;
        float glow_cov = exp(-max(d, 0.0) / glow_sigma) * clamp(1.0 - max(d, 0.0) / (glow_sigma * 2.4), 0.0, 1.0);
        float ga = glow_cov * 0.30 * sel_t * alpha_mult;
        out_rgb = acc_c * ga + out_rgb * (1.0 - ga);
        out_a = ga + out_a * (1.0 - ga);
    }

    if (card_mask > 0.001) {
        float2 tex_uv = clamp((p_px - cb.slot_rect.xy) / max(float2(1.0), cb.slot_rect.zw), 0.0, 1.0);
        float3 lin = max(tBase.sample(sLinear, tex_uv).rgb, 0.0);
        // Clamp highlights strictly to display headroom
        float max_ch = max(lin.r, max(lin.g, lin.b));
        if (max_ch > headroom) {
            lin *= (headroom / max_ch);
        }
        float3 photo_col = lin * dim_factor;
        if (!hdr_mode) {
            photo_col = linear_to_srgb(clamp(p3_linear_to_bt709(photo_col), 0.0, 1.0));
        }

        if (hov_t > 0.01) {
            float dist_cur = length(p_px - cb.cursor_dim.xy) / max(240.0, length(half_sz));
            float sheen = exp(-dist_cur * dist_cur * 4.5) * 0.055 * hov_t;
            photo_col += float3(sheen);
        }

        float pa = card_mask * alpha_mult;
        out_rgb = photo_col * pa + out_rgb * (1.0 - pa);
        out_a = pa + out_a * (1.0 - pa);
    }

    float rim_w = (1.35 + 0.85 * sel_t + 0.40 * hov_t) * mscale;
    float rim_band = 1.0 - smoothstep(-0.55, 0.55, abs(d + 0.45 * rim_w) - 0.5 * rim_w);
    if (rim_band > 0.001) {
        float2 studio_dir = normalize(float2(-0.55, -0.83));
        float top_left = clamp(dot(nrm, studio_dir) * 0.5 + 0.5, 0.0, 1.0);
        float2 to_cur = cb.cursor_dim.xy - p_px;
        float cur_dist = length(to_cur);
        float cur_glint = exp(-cur_dist * cur_dist / (320.0 * 320.0 * mscale * mscale)) * (0.45 * hov_t + 0.35 * sel_t);

        float3 acc_c = accent_to_output(cb.accent_hover.rgb, hdr_mode);
        float3 white_c = float3(1.0);
        float3 rim_col = mix(white_c, mix(acc_c, white_c, 0.42 + 0.38 * top_left), sel_t);
        float base_ra = 0.24 + 0.14 * top_left;
        float sel_ra = mix(base_ra, 0.68 + 0.26 * top_left, sel_t) + cur_glint;
        float ra = clamp(rim_band * sel_ra, 0.0, 1.0) * alpha_mult;
        out_rgb = rim_col * ra + out_rgb * (1.0 - ra);
        out_a = ra + out_a * (1.0 - ra);
    }

    return float4(out_rgb, out_a);
}

// =========================================================================
// PASS 2B: Zero-Copy GPU Video Card (P010 / NV12 -> Exact docs/hdr-sdr-spec.md)
// =========================================================================

struct VideoCB {
    float4 vid_uv_bounds; // x=u0, y=v0, z=u1, w=v1
    float4 vid_params;    // x=rot_steps (0,1,2,3 CW 90), y=transfer (0=SDR709,1=HLG2020,2=PQ2020), z=is_full, w=is_p010
    float4 vid_tex_size;  // x=tex_w, y=tex_h, z=active_w, w=active_h
};

static inline float hlg_oetf_inv_ch(float v) {
    v = clamp(v, 0.0, 1.0);
    if (v <= 0.5) {
        return (v * v) * (1.0 / 3.0);
    }
    return (exp((v - 0.55991073) / 0.17883277) + 0.28466892) * (1.0 / 12.0);
}

static inline float pq_eotf_nits_ch(float v) {
    v = clamp(v, 0.0, 1.0);
    float m1 = 2610.0 / 16384.0;
    float m2 = 2523.0 / 32.0;
    float c1 = 3424.0 / 4096.0;
    float c2 = 2413.0 / 128.0;
    float c3 = 2392.0 / 128.0;
    float vp = pow(max(v, 0.0), 1.0 / m2);
    float num = max(vp - c1, 0.0);
    float den = max(c2 - c3 * vp, 1e-6);
    return 10000.0 * pow(num / den, 1.0 / m1);
}

static inline float hable_curve(float x) {
    const float a = 0.15;
    const float b = 0.50;
    const float c = 0.10;
    const float d = 0.20;
    const float e = 0.02;
    const float f = 0.30;
    return (x * (x * a + b * c) + d * e) / (x * (x * a + b) + d * f) - e / f;
}

static inline float3 bt2020_linear_to_bt709(float3 c) {
    return float3(
         1.6604910 * c.r - 0.5876411 * c.g - 0.0728499 * c.b,
        -0.1245505 * c.r + 1.1328999 * c.g - 0.0083494 * c.b,
        -0.0181508 * c.r - 0.1005789 * c.g + 1.1187297 * c.b
    );
}

static inline float3 sample_video_yuv_to_rgb(
    texture2d<float> tVidY,
    texture2d<float> tVidUV,
    float2 px_uv,
    float2 y_min_uv,
    float2 y_max_uv,
    float2 c_min_uv,
    float2 c_max_uv,
    bool is_p010,
    bool is_full,
    int tr_mode
) {
    float y_raw = tVidY.sample(sLinear, clamp(px_uv, y_min_uv, y_max_uv)).r;
    float2 uv_raw = tVidUV.sample(sLinear, clamp(px_uv, c_min_uv, c_max_uv)).rg;

    float y_val;
    float2 cbcr;
    if (is_full) {
        y_val = y_raw;
        cbcr = uv_raw - float2(0.5);
    } else if (is_p010) {
        // 10-bit P010 sits in upper 10 bits of uint16: Y in [64..940], UV in [64..960], mid=512
        y_val = (y_raw - (4096.0 / 65535.0)) * (65535.0 / 56064.0);
        cbcr = (uv_raw - (32768.0 / 65535.0)) * (65535.0 / 57344.0);
    } else {
        // 8-bit NV12 limited range: Y in [16..235], UV in [16..240], mid=128
        y_val = (y_raw - (16.0 / 255.0)) * (255.0 / 219.0);
        cbcr = (uv_raw - (128.0 / 255.0)) * (255.0 / 224.0);
    }

    float3 rgb;
    if (tr_mode >= 1) {
        rgb = float3(
            y_val + 1.47460 * cbcr.y,
            y_val - 0.16455313 * cbcr.x - 0.57135313 * cbcr.y,
            y_val + 1.88140 * cbcr.x
        );
    } else {
        rgb = float3(
            y_val + 1.57480 * cbcr.y,
            y_val - 0.18732427 * cbcr.x - 0.46812427 * cbcr.y,
            y_val + 1.85560 * cbcr.x
        );
    }
    return clamp(rgb, 0.0, 1.0);
}

fragment float4 videoCardFragment(
    VSOut inp [[stage_in]],
    texture2d<float> tVidY [[texture(0)]],
    texture2d<float> tVidUV [[texture(1)]],
    constant CardCB& cb [[buffer(0)]],
    constant VideoCB& vcb [[buffer(1)]]
) {
    float2 p_px = inp.uv;
    float2 center = cb.slot_rect.xy + cb.slot_rect.zw * 0.5;
    float2 half_sz = cb.slot_rect.zw * 0.5;
    float radius = min(cb.card_params.x, min(half_sz.x, half_sz.y) * 0.5);
    float alpha_mult = clamp(cb.card_params.y, 0.0, 1.0);
    float mscale = max(1.0, cb.card_params.w);
    bool hdr_mode = (cb.flags.z > 0.5);
    float sel_t = clamp(cb.flags.w, 0.0, 1.0);
    float hov_t = clamp(cb.accent_hover.w, 0.0, 1.0);
    float dim_factor = cb.cursor_dim.z;

    float lift_boost = max(sel_t, hov_t * 0.65);
    float sh_off_y = cb.viewport_shadow.w * (1.0 + lift_boost * 0.55);
    float2 shadow_p = p_px - (center + float2(0.0, sh_off_y));
    float d_shadow = sd_rounded_box(shadow_p, half_sz, radius);
    float shadow_sigma = max(10.0, 18.0 * mscale) * (1.0 + lift_boost * 0.45);
    float shadow_cov = clamp(0.5 - 0.5 * tanh(d_shadow / (shadow_sigma * 0.65)), 0.0, 1.0);
    float shadow_a = shadow_cov * ((92.0 + 48.0 * lift_boost) / 255.0) * alpha_mult;

    float2 rel = p_px - center;
    float d = sd_rounded_box(rel, half_sz, radius);
    float2 nrm = sd_rounded_box_normal(rel, half_sz, radius);
    float card_mask = 1.0 - smoothstep(-0.65, 0.65, d);

    float3 out_rgb = float3(0.0);
    float out_a = shadow_a;

    if (sel_t > 0.005) {
        float3 acc_c = accent_to_output(cb.accent_hover.rgb, hdr_mode);
        float glow_sigma = 16.0 * mscale;
        float glow_cov = exp(-max(d, 0.0) / glow_sigma) * clamp(1.0 - max(d, 0.0) / (glow_sigma * 2.4), 0.0, 1.0);
        float ga = glow_cov * 0.30 * sel_t * alpha_mult;
        out_rgb = acc_c * ga + out_rgb * (1.0 - ga);
        out_a = ga + out_a * (1.0 - ga);
    }

    float2 tex_uv = clamp((p_px - cb.slot_rect.xy) / max(float2(1.0), cb.slot_rect.zw), 0.0, 1.0);
    float2 duv = mix(vcb.vid_uv_bounds.xy, vcb.vid_uv_bounds.zw, tex_uv);
    int rot = int(round(vcb.vid_params.x));
    float2 suv = duv;
    if (rot == 1)      suv = float2(duv.y, 1.0 - duv.x);
    else if (rot == 2) suv = float2(1.0 - duv.x, 1.0 - duv.y);
    else if (rot == 3) suv = float2(1.0 - duv.y, duv.x);

    float2 tex_sz = max(float2(16.0), vcb.vid_tex_size.xy);
    float2 act_sz = max(float2(16.0), vcb.vid_tex_size.zw);
    float2 px_uv = suv * (act_sz / tex_sz);
    float2 duv_dx = dfdx(px_uv);
    float2 duv_dy = dfdy(px_uv);
    float texels_per_px = max(length(duv_dx * tex_sz), length(duv_dy * tex_sz));

    if (card_mask > 0.001) {
        float2 y_min_uv = 0.5 / tex_sz;
        float2 y_max_uv = (act_sz - 0.5) / tex_sz;
        float2 c_min_uv = 1.0 / tex_sz;
        float2 c_max_uv = (act_sz - 1.0) / tex_sz;

        int tr_mode = int(round(vcb.vid_params.y));
        bool is_full = (vcb.vid_params.z > 0.5);
        bool is_p010 = (vcb.vid_params.w > 0.5);

        float3 rgb_nl;
        if (texels_per_px > 1.5) {
            float2 o1 = 0.25 * duv_dx + 0.125 * duv_dy;
            float2 o2 = -0.125 * duv_dx + 0.25 * duv_dy;
            rgb_nl = 0.25 * (
                sample_video_yuv_to_rgb(tVidY, tVidUV, px_uv + o1, y_min_uv, y_max_uv, c_min_uv, c_max_uv, is_p010, is_full, tr_mode) +
                sample_video_yuv_to_rgb(tVidY, tVidUV, px_uv - o1, y_min_uv, y_max_uv, c_min_uv, c_max_uv, is_p010, is_full, tr_mode) +
                sample_video_yuv_to_rgb(tVidY, tVidUV, px_uv + o2, y_min_uv, y_max_uv, c_min_uv, c_max_uv, is_p010, is_full, tr_mode) +
                sample_video_yuv_to_rgb(tVidY, tVidUV, px_uv - o2, y_min_uv, y_max_uv, c_min_uv, c_max_uv, is_p010, is_full, tr_mode)
            );
        } else {
            rgb_nl = sample_video_yuv_to_rgb(tVidY, tVidUV, px_uv, y_min_uv, y_max_uv, c_min_uv, c_max_uv, is_p010, is_full, tr_mode);
        }

        float3 lin709;
        if (tr_mode == 1) {
            float3 e_sig = float3(hlg_oetf_inv_ch(rgb_nl.r), hlg_oetf_inv_ch(rgb_nl.g), hlg_oetf_inv_ch(rgb_nl.b));
            float ys = dot(e_sig, float3(0.2627, 0.6780, 0.0593));
            float ootf = (ys > 1e-8) ? (1000.0 * pow(ys, 0.2)) : 0.0;
            float3 lin2020 = (e_sig * ootf) * (1.0 / 130.0);
            lin709 = max(bt2020_linear_to_bt709(lin2020), 0.0);
            float sig = max(max(lin709.r, lin709.g), lin709.b);
            if (sig > 1e-6) {
                float sig_new = hable_curve(sig) / hable_curve(10.0);
                lin709 = clamp(lin709 * (sig_new / sig), 0.0, 1.0);
            }
        } else if (tr_mode == 2) {
            float3 lin2020 = float3(pq_eotf_nits_ch(rgb_nl.r), pq_eotf_nits_ch(rgb_nl.g), pq_eotf_nits_ch(rgb_nl.b)) * (1.0 / 130.0);
            lin709 = max(bt2020_linear_to_bt709(lin2020), 0.0);
            float sig = max(max(lin709.r, lin709.g), lin709.b);
            if (sig > 1e-6) {
                float sig_new = hable_curve(sig) / hable_curve(10.0);
                lin709 = clamp(lin709 * (sig_new / sig), 0.0, 1.0);
            }
        } else {
            lin709 = srgb_to_linear(rgb_nl);
        }

        float3 photo_col;
        if (hdr_mode) {
            photo_col = max(bt709_linear_to_p3(lin709), 0.0) * dim_factor;
        } else if (tr_mode >= 1 || dim_factor < 0.999) {
            photo_col = linear_to_srgb(clamp(lin709 * dim_factor, 0.0, 1.0));
        } else {
            photo_col = rgb_nl;
        }

        if (hov_t > 0.01) {
            float dist_cur = length(p_px - cb.cursor_dim.xy) / max(240.0, length(half_sz));
            float sheen = exp(-dist_cur * dist_cur * 4.5) * 0.055 * hov_t;
            photo_col += float3(sheen);
        }

        float pa = card_mask * alpha_mult;
        out_rgb = photo_col * pa + out_rgb * (1.0 - pa);
        out_a = pa + out_a * (1.0 - pa);
    }

    float rim_w = (1.35 + 0.85 * sel_t + 0.40 * hov_t) * mscale;
    float rim_band = 1.0 - smoothstep(-0.55, 0.55, abs(d + 0.45 * rim_w) - 0.5 * rim_w);
    if (rim_band > 0.001) {
        float2 studio_dir = normalize(float2(-0.55, -0.83));
        float top_left = clamp(dot(nrm, studio_dir) * 0.5 + 0.5, 0.0, 1.0);
        float2 to_cur = cb.cursor_dim.xy - p_px;
        float cur_dist = length(to_cur);
        float cur_glint = exp(-cur_dist * cur_dist / (320.0 * 320.0 * mscale * mscale)) * (0.45 * hov_t + 0.35 * sel_t);

        float3 acc_c = accent_to_output(cb.accent_hover.rgb, hdr_mode);
        float3 white_c = float3(1.0);
        float3 rim_col = mix(white_c, mix(acc_c, white_c, 0.42 + 0.38 * top_left), sel_t);
        float base_ra = 0.24 + 0.14 * top_left;
        float sel_ra = mix(base_ra, 0.68 + 0.26 * top_left, sel_t) + cur_glint;
        float ra = clamp(rim_band * sel_ra, 0.0, 1.0) * alpha_mult;
        out_rgb = rim_col * ra + out_rgb * (1.0 - ra);
        out_a = ra + out_a * (1.0 - ra);
    }

    if (hdr_mode) {
        out_rgb *= max(1.0, cb.cursor_dim.w);
    }
    return float4(out_rgb, out_a);
}

// =========================================================================
// PASS 3: Apple Liquid Glass (.regular / .clear / .frosted) HUD Cards
// =========================================================================

struct GlassCB {
    float4 g_screen; // x=screen_w, y=screen_h, z=blend, w=hdr_mode (1.0 on macOS EDR, 0.0 SDR)
    float4 g_rect;   // x=rect_x, y=rect_y, z=rect_w, w=rect_h
    float4 g_geom;   // x=radius_px, y=mscale, z=dark_mode, w=has_prev
    float4 g_tint;   // x=tint_r, y=tint_g, z=tint_b (sRGB), w=tint_strength
    float4 g_inter;  // x=cursor_x, y=cursor_y, z=hover_t, w=press_t
    float4 g_opt;    // x=opacity_mult, y=bevel_px, z=refract_px, w=style_id (0=regular,1=clear,2=frosted)
};

vertex VSOut glassVertex(uint vid [[vertex_id]], constant GlassCB& cb [[buffer(0)]]) {
    float pad = 26.0 * cb.g_geom.y;
    float x0 = cb.g_rect.x - pad;
    float y0 = cb.g_rect.y - pad;
    float x1 = cb.g_rect.x + cb.g_rect.z + pad;
    float y1 = cb.g_rect.y + cb.g_rect.w + pad + 10.0 * cb.g_geom.y;

    float2 corner = float2((vid == 1 || vid == 3) ? x1 : x0, (vid >= 2) ? y1 : y0);
    float2 ndc = float2(
        (corner.x / cb.g_screen.x) * 2.0 - 1.0,
        1.0 - (corner.y / cb.g_screen.y) * 2.0
    );
    VSOut o;
    o.pos = float4(ndc, 0.0, 1.0);
    o.uv = corner;
    return o;
}

static inline float3 sample_blended_tex(
    texture2d<float> tCur,
    texture2d<float> tPrev,
    float2 uv,
    float blend,
    bool has_prev
) {
    float2 cuv = clamp(uv, 0.0, 1.0);
    float3 c = tCur.sample(sLinear, cuv).rgb;
    if (has_prev && blend < 0.9999) {
        c = mix(tPrev.sample(sLinear, cuv).rgb, c, blend);
    }
    return c;
}

fragment float4 glassFragment(
    VSOut inp [[stage_in]],
    texture2d<float> tGlassCur [[texture(0)]],
    texture2d<float> tGlassPrev [[texture(1)]],
    texture2d<float> tSharpCur [[texture(2)]],
    texture2d<float> tSharpPrev [[texture(3)]],
    constant GlassCB& cb [[buffer(0)]]
) {
    float2 p_px = inp.uv;
    float2 center = cb.g_rect.xy + cb.g_rect.zw * 0.5;
    float2 half_sz = cb.g_rect.zw * 0.5;
    float mscale = max(1.0, cb.g_geom.y);
    float radius = min(cb.g_geom.x, min(half_sz.x, half_sz.y) * 0.5);
    float blend = clamp(cb.g_screen.z, 0.0, 1.0);
    bool hdr_mode = (cb.g_screen.w > 0.5);
    float sdr_scale = hdr_mode ? max(1.0, cb.g_screen.w) : 1.0;
    bool dark_mode = (cb.g_geom.z > 0.5);
    bool has_prev = (cb.g_geom.w > 0.5);
    float hov_t = clamp(cb.g_inter.z, 0.0, 1.0);
    float prs_t = clamp(cb.g_inter.w, 0.0, 1.0);
    float op_mult = clamp(cb.g_opt.x, 0.0, 1.0);

    float2 rel = p_px - center;
    float d = sd_rounded_box(rel, half_sz, radius);
    float2 nrm = sd_rounded_box_normal(rel, half_sz, radius);
    float mask = 1.0 - smoothstep(-0.65, 0.65, d);

    // 1. Subtle floating shadow beneath glass panel
    float2 sh_rel = p_px - (center + float2(0.0, (5.5 - 2.0 * prs_t) * mscale));
    float d_sh = sd_rounded_box(sh_rel, half_sz, radius);
    float sh_sig = (13.0 + 3.0 * hov_t) * mscale;
    float sh_a = clamp(0.5 - 0.5 * tanh(d_sh / (sh_sig * 0.65)), 0.0, 1.0) * (dark_mode ? 0.28 : 0.14) * op_mult;

    float3 out_rgb = float3(0.0);
    float out_a = sh_a;

    if (mask > 0.001) {
        float2 screen_uv = p_px / cb.g_screen.xy;

        // 2. Edge-Focused Optical Refraction (Snell's Law Bevel Lensing)
        float bevel_w = max(8.0, cb.g_opt.y * mscale);
        float edge_t = clamp(1.0 - (-d) / bevel_w, 0.0, 1.0);
        float lens_curve = edge_t * edge_t * (3.0 - 2.0 * edge_t);
        float2 refract_uv = -nrm * (cb.g_opt.z * mscale * lens_curve) / cb.g_screen.xy;
        float2 disp_uv = -nrm * (0.65 * mscale * lens_curve) / cb.g_screen.xy;

        float3 frosted_r = sample_blended_tex(tGlassCur, tGlassPrev, screen_uv + refract_uv + disp_uv, blend, has_prev);
        float3 frosted_g = sample_blended_tex(tGlassCur, tGlassPrev, screen_uv + refract_uv, blend, has_prev);
        float3 frosted_b = sample_blended_tex(tGlassCur, tGlassPrev, screen_uv + refract_uv - disp_uv, blend, has_prev);
        float3 frosted = float3(frosted_r.r, frosted_g.g, frosted_b.b);

        float3 rim_sharp = sample_blended_tex(tSharpCur, tSharpPrev, screen_uv + refract_uv * 1.45, blend, has_prev);
        float3 glass_bg = mix(frosted, rim_sharp, lens_curve * 0.28);
        glass_bg = max(boost_saturation(glass_bg, 1.22), 0.0);

        // 3. Balanced Legibility Tint (WCAG AA Adaptive Contrast Guard)
        float bg_lum = dot(glass_bg, float3(0.2126, 0.7152, 0.0722));
        float3 base_tint = dark_mode
            ? (hdr_mode ? bt709_linear_to_p3(srgb_to_linear(float3(0.06, 0.08, 0.11))) : float3(0.06, 0.08, 0.11))
            : (hdr_mode ? bt709_linear_to_p3(srgb_to_linear(float3(0.95, 0.97, 0.99))) : float3(0.95, 0.97, 0.99));

        float style_id = cb.g_opt.w;
        float style_bias = (style_id > 1.5) ? 0.16 : ((style_id > 0.5) ? -0.14 : 0.0);
        float adaptive_floor = dark_mode
            ? clamp(mix(0.32, 0.54, clamp((bg_lum - 0.12) * 2.2, 0.0, 1.0)) + style_bias, 0.0, 1.0)
            : clamp(mix(0.46, 0.64, clamp((0.55 - bg_lum) * 2.2, 0.0, 1.0)) + style_bias, 0.0, 1.0);
        float3 glass_col = mix(glass_bg, base_tint, adaptive_floor);

        float3 acc_c = accent_to_output(cb.g_tint.rgb, hdr_mode);
        float tint_amt = clamp(cb.g_tint.w + hov_t * 0.08 + prs_t * 0.14, 0.0, 1.0);
        glass_col = mix(glass_col, acc_c, tint_amt * 0.42);

        float v_grad = clamp(1.0 - (p_px.y - cb.g_rect.y) / max(1.0, cb.g_rect.w), 0.0, 1.0);
        float top_sheen = pow(v_grad, 2.6) * (dark_mode ? 0.065 : 0.14);
        float2 to_cur = p_px - cb.g_inter.xy;
        float cur_glow = exp(-dot(to_cur, to_cur) / (210.0 * 210.0 * mscale * mscale)) * (0.065 + 0.095 * hov_t + 0.08 * prs_t);
        glass_col += float3(top_sheen + cur_glow) * (dark_mode ? 1.0 : 0.7);

        float2 light_dir = normalize(float2(-0.55, -0.83));
        float n_dot_l = dot(nrm, light_dir);
        float inner_caustic = lens_curve * clamp(-n_dot_l, 0.0, 1.0) * (dark_mode ? 0.07 : 0.05);
        glass_col += mix(float3(1.0), acc_c, 0.35) * inner_caustic;

        float ga = mask * op_mult;
        out_rgb = glass_col * ga + out_rgb * (1.0 - ga);
        out_a = ga + out_a * (1.0 - ga);
    }

    // 4. Fresnel & Cursor-Tracking Specular Glass Rim
    float rim_w = (1.35 + 0.35 * hov_t) * mscale;
    float rim_band = 1.0 - smoothstep(-0.55, 0.55, abs(d + 0.5 * rim_w) - 0.5 * rim_w);
    if (rim_band > 0.001) {
        float2 light_dir = normalize(float2(-0.52, -0.85));
        float top_left = clamp(dot(nrm, light_dir) * 0.5 + 0.5, 0.0, 1.0);
        float bot_right = clamp(dot(nrm, -light_dir) * 0.5 + 0.5, 0.0, 1.0);

        float2 cur_d = p_px - cb.g_inter.xy;
        float cur_spec = exp(-dot(cur_d, cur_d) / (155.0 * 155.0 * mscale * mscale)) * (0.55 + 0.40 * hov_t);

        float3 acc_c = accent_to_output(cb.g_tint.rgb, hdr_mode);
        float3 spec_col = mix(float3(1.0), acc_c, cb.g_tint.w * 0.55);
        float rim_strength = (dark_mode ? 0.22 : 0.32)
            + pow(top_left, 2.2) * (dark_mode ? 0.46 : 0.52)
            + pow(bot_right, 3.0) * (dark_mode ? 0.16 : 0.14)
            + cur_spec;
        float ra = clamp(rim_band * rim_strength, 0.0, 1.0) * op_mult;
        out_rgb = spec_col * ra + out_rgb * (1.0 - ra);
        out_a = ra + out_a * (1.0 - ra);
    }

    if (hdr_mode) {
        out_rgb *= sdr_scale;
    }
    return float4(out_rgb, out_a);
}

// =========================================================================
// PASS 4: Crisp Foreground HUD Overlay (Typography, Rings, Arrows, Dividers)
// =========================================================================

struct HudCB {
    float4 hud_rect;   // x, y, w, h (physical px)
    float4 hud_screen; // x=screen_w, y=screen_h, z=hdr_scale (1.0 EDR, 0.0 SDR), w=opacity
};

vertex VSOut hudVertex(uint vid [[vertex_id]], constant HudCB& cb [[buffer(0)]]) {
    float x0 = cb.hud_rect.x;
    float y0 = cb.hud_rect.y;
    float x1 = cb.hud_rect.x + cb.hud_rect.z;
    float y1 = cb.hud_rect.y + cb.hud_rect.w;
    float2 corner = float2((vid == 1 || vid == 3) ? x1 : x0, (vid >= 2) ? y1 : y0);
    float2 ndc = float2(
        (corner.x / cb.hud_screen.x) * 2.0 - 1.0,
        1.0 - (corner.y / cb.hud_screen.y) * 2.0
    );
    VSOut o;
    o.pos = float4(ndc, 0.0, 1.0);
    o.uv = float2((vid == 1 || vid == 3) ? 1.0 : 0.0, (vid >= 2) ? 1.0 : 0.0);
    return o;
}

fragment float4 hudFragment(
    VSOut inp [[stage_in]],
    texture2d<float> tHud [[texture(0)]],
    constant HudCB& cb [[buffer(0)]]
) {
    float4 c = tHud.sample(sLinear, inp.uv);
    float op = clamp(cb.hud_screen.w, 0.0, 1.0);
    float a = c.a * op;
    if (a <= 1e-5) {
        return float4(0.0);
    }
    if (cb.hud_screen.z > 0.5) {
        float sdr_scale = max(1.0, cb.hud_screen.z);
        float3 straight = clamp(c.rgb / max(c.a, 1e-5), 0.0, 1.0);
        float3 lin_p3 = max(bt709_linear_to_p3(srgb_to_linear(straight)), 0.0) * sdr_scale;
        return float4(lin_p3 * a, a);
    }
    return float4(c.rgb * op, a);
}
