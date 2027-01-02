// LuminaDesk v2 HLSL Shaders — Apple Liquid Glass (.regular balanced legibility)
// + Dual-Kawase Frosted Blur + 16-bit scRGB HDR + 240Hz Spring Photo Dynamics
//
// Entrypoints (vs_5_0 / ps_5_0):
//   VSMain / PSBakeGradient       — Offline bake of 32-bit float Spatial Gaussian RBF + left scrim
//   VSMain / PSKawaseDown         — Dual-Kawase blur downsample pass
//   VSMain / PSKawaseUp           — Dual-Kawase blur upsample pass
//   VSMain / PSBackdropComposite  — Ultra-fast 240Hz linear crossfade + Triangular-PDF dither
//   VSCard / PSCard               — Photo cards: P3->scRGB HDR Gain Map + spring lift/scale + hover sheen + selection focus
//   VSGlass / PSGlass             — Apple Liquid Glass (.regular): bevel refraction + micro-dispersion + Dual-Kawase frost
//                                   + WCAG AA adaptive luminance tint + Fresnel & cursor-tracking specular rim
//   VSHud / PSHud                 — Pure crisp foreground text/rings/icons overlay at exact 1.0 scRGB white

struct VSOut {
    float4 pos : SV_Position;
    float2 uv  : TEXCOORD0;
};

// Clockwise fullscreen triangle (never culled by D3D11 backface culling)
VSOut VSMain(uint vid : SV_VertexID) {
    VSOut o;
    float2 uv = float2((vid << 1) & 2, vid & 2);
    o.uv = uv;
    o.pos = float4(uv.x * 2.0 - 1.0, 1.0 - uv.y * 2.0, 0.0, 1.0);
    return o;
}

// --- Color Space & Math Helpers ---

float srgb_to_linear_ch(float c) {
    c = saturate(c);
    return (c <= 0.04045) ? (c / 12.92) : pow((c + 0.055) / 1.055, 2.4);
}

float3 srgb_to_linear(float3 c) {
    return float3(
        srgb_to_linear_ch(c.r),
        srgb_to_linear_ch(c.g),
        srgb_to_linear_ch(c.b)
    );
}

float linear_to_srgb_ch(float c) {
    c = saturate(c);
    return (c <= 0.0031308) ? (12.92 * c) : (1.055 * pow(c, 1.0 / 2.4) - 0.055);
}

float3 linear_to_srgb(float3 c) {
    return float3(
        linear_to_srgb_ch(c.r),
        linear_to_srgb_ch(c.g),
        linear_to_srgb_ch(c.b)
    );
}

// Exact D65 Display P3 linear -> BT.709 / scRGB linear 3x3 matrix
float3 p3_linear_to_scrgb(float3 p3) {
    return float3(
         1.2249401 * p3.r - 0.2249402 * p3.g,
        -0.0420569 * p3.r + 1.0420571 * p3.g,
        -0.0196376 * p3.r - 0.0786361 * p3.g + 1.0982736 * p3.b
    );
}

float3 boost_saturation(float3 c, float sat) {
    float lum = dot(c, float3(0.2126, 0.7152, 0.0722));
    return lerp(float3(lum, lum, lum), c, sat);
}

float hash12(float2 p) {
    float3 p3 = frac(float3(p.xyx) * 0.1031);
    p3 += dot(p3, p3.yzx + 33.33);
    return frac((p3.x + p3.y) * p3.z);
}

float3 triangular_dither(float2 pixel_pos) {
    float r = hash12(pixel_pos + float2(0.0, 0.0)) + hash12(pixel_pos + float2(17.3, 41.7)) - 1.0;
    float g = hash12(pixel_pos + float2(53.1, 11.9)) + hash12(pixel_pos + float2(97.7, 23.3)) - 1.0;
    float b = hash12(pixel_pos + float2(131.3, 71.1)) + hash12(pixel_pos + float2(19.9, 89.3)) - 1.0;
    return float3(r, g, b);
}

float sd_rounded_box(float2 p, float2 half_size, float radius) {
    float2 q = abs(p) - (half_size - radius);
    return length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - radius;
}

// Analytical outward normal of a rounded rectangle SDF
float2 sd_rounded_box_normal(float2 p, float2 half_size, float radius) {
    float2 s = float2(p.x >= 0.0 ? 1.0 : -1.0, p.y >= 0.0 ? 1.0 : -1.0);
    float2 q = abs(p) - (half_size - radius);
    if (q.x > 0.0 && q.y > 0.0) {
        return normalize(s * q);
    }
    return (q.x > q.y) ? float2(s.x, 0.0) : float2(0.0, s.y);
}

// =========================================================================
// PASS 0A: Offline Bake of Spatial Gaussian RBF Gradient -> R16G16B16A16_FLOAT
// =========================================================================

cbuffer BakeGradCB : register(b0) {
    float4 anchors_pos[8]; // (x, y, weight, unused)
    float4 anchors_col[8]; // (r, g, b, unused) in sRGB [0..1]
    // x=aspect, y=count, z=dark_mode, w=hud_right_norm
    float4 meta0;
    // x=fade_end_norm, y=scrim_max, z=inv_2sig2, w=hdr_mode (1=linear scRGB, 0=sRGB)
    float4 meta1;
};

float4 PSBakeGradient(VSOut inp) : SV_Target {
    float2 uv = inp.uv;
    float aspect = meta0.x;
    int count = (int)round(meta0.y);
    float dark_mode = meta0.z;
    float hud_right = meta0.w;
    float fade_end = meta1.x;
    float scrim_max = meta1.y;
    float inv_2sig2 = meta1.z;
    bool hdr_mode = (meta1.w > 0.5);

    float3 sum_c = float3(0.0, 0.0, 0.0);
    float sum_w = 0.0;
    [unroll]
    for (int i = 0; i < 8; i++) {
        if (i < count) {
            float2 d = float2((uv.x - anchors_pos[i].x) * aspect, uv.y - anchors_pos[i].y);
            float w = anchors_pos[i].z * exp(-dot(d, d) * inv_2sig2) + 1e-6;
            sum_c += anchors_col[i].rgb * w;
            sum_w += w;
        }
    }
    float3 c = (sum_w > 0.0) ? (sum_c / sum_w) : float3(0.06, 0.08, 0.11);

    // Smoothstep left HUD contrast scrim (borderless)
    float a = 0.0;
    if (uv.x < fade_end) {
        float flat_end = hud_right * 0.72;
        if (uv.x <= flat_end) {
            a = scrim_max;
        } else {
            float u = saturate((uv.x - flat_end) / max(1e-4, fade_end - flat_end));
            float sm = 1.0 - (3.0 * u * u - 2.0 * u * u * u);
            a = scrim_max * max(0.0, sm);
        }
    }
    float3 tint = (dark_mode > 0.5) ? float3(8.0 / 255.0, 12.0 / 255.0, 18.0 / 255.0) : float3(1.0, 1.0, 1.0);
    float3 out_srgb = lerp(c, tint, a);
    if (hdr_mode) {
        return float4(max(srgb_to_linear(out_srgb), 0.0), 1.0);
    }
    return float4(saturate(out_srgb), 1.0);
}

// =========================================================================
// PASS 0B: Dual-Kawase Frosted Blur (Downsample & Upsample)
// =========================================================================

Texture2D<float4> tBlurSrc : register(t0);
SamplerState      sLinear  : register(s0);

cbuffer BlurCB : register(b0) {
    // x=inv_src_w, y=inv_src_h, z=offset_scale, w=unused
    float4 blur_params;
};

float4 PSKawaseDown(VSOut inp) : SV_Target {
    float2 hp = blur_params.xy * blur_params.z;
    float4 sum = tBlurSrc.Sample(sLinear, inp.uv) * 4.0;
    sum += tBlurSrc.Sample(sLinear, inp.uv - hp);
    sum += tBlurSrc.Sample(sLinear, inp.uv + hp);
    sum += tBlurSrc.Sample(sLinear, inp.uv + float2(hp.x, -hp.y));
    sum += tBlurSrc.Sample(sLinear, inp.uv - float2(hp.x, -hp.y));
    return sum * (1.0 / 8.0);
}

float4 PSKawaseUp(VSOut inp) : SV_Target {
    float2 hp = blur_params.xy * blur_params.z;
    float4 sum = float4(0.0, 0.0, 0.0, 0.0);
    sum += tBlurSrc.Sample(sLinear, inp.uv + float2(-hp.x * 2.0, 0.0));
    sum += tBlurSrc.Sample(sLinear, inp.uv + float2(-hp.x, hp.y)) * 2.0;
    sum += tBlurSrc.Sample(sLinear, inp.uv + float2(0.0, hp.y * 2.0));
    sum += tBlurSrc.Sample(sLinear, inp.uv + float2(hp.x, hp.y)) * 2.0;
    sum += tBlurSrc.Sample(sLinear, inp.uv + float2(hp.x * 2.0, 0.0));
    sum += tBlurSrc.Sample(sLinear, inp.uv + float2(hp.x, -hp.y)) * 2.0;
    sum += tBlurSrc.Sample(sLinear, inp.uv + float2(0.0, -hp.y * 2.0));
    sum += tBlurSrc.Sample(sLinear, inp.uv + float2(-hp.x, -hp.y)) * 2.0;
    return sum * (1.0 / 12.0);
}

// =========================================================================
// PASS 1: Fast 240Hz Cached Backdrop Composite + Triangular-PDF Dither
// =========================================================================

Texture2D<float4> tBgCur  : register(t0);
Texture2D<float4> tBgPrev : register(t1);

cbuffer CompositeCB : register(b0) {
    // x=blend (0=prev, 1=cur), y=hdr_mode, z=has_prev, w=sdr_white_scale (sdr_nits/80)
    float4 comp_params;
};

float4 PSBackdropComposite(VSOut inp) : SV_Target {
    float3 cur_c = tBgCur.Sample(sLinear, inp.uv).rgb;
    float blend = saturate(comp_params.x);
    bool hdr_mode = (comp_params.y > 0.5);
    bool has_prev = (comp_params.z > 0.5);
    float sdr_scale = max(1.0, comp_params.w);

    float3 col = cur_c;
    if (has_prev && blend < 0.9999) {
        float3 prev_c = tBgPrev.Sample(sLinear, inp.uv).rgb;
        col = lerp(prev_c, cur_c, blend);
    }

    if (hdr_mode) {
        col = col * sdr_scale + triangular_dither(inp.pos.xy) * (sdr_scale / 2048.0);
        return float4(max(col, 0.0), 1.0);
    } else {
        col = saturate(col + triangular_dither(inp.pos.xy) * (1.0 / 255.0));
        return float4(col, 1.0);
    }
}

// =========================================================================
// PASS 2: Apple-Style Photo Card (16-bit scRGB HDR + Spring Lift + Specular Rim)
// =========================================================================

Texture2D<float4> tBase : register(t0);
Texture2D<float>  tGain : register(t1);

cbuffer CardCB : register(b0) {
    // x=screen_w, y=screen_h, z=shadow_pad, w=shadow_off_y
    float4 viewport_shadow;
    // x=slot_x, y=slot_y, z=slot_w, w=slot_h (spring-animated physical px)
    float4 slot_rect;
    // x=radius_px, y=alpha (crossfade), z=headroom, w=mscale
    float4 card_params;
    // x=is_p3, y=has_gainmap, z=hdr_mode, w=select_t (0..1 spring!)
    float4 flags;
    // x=accent_r, y=accent_g, z=accent_b (sRGB 0..1), w=hover_t (0..1 spring!)
    float4 accent_hover;
    // x=cursor_x_px, y=cursor_y_px, z=dim_factor (0.91..1.0), w=sdr_white_scale
    float4 cursor_dim;
};

VSOut VSCard(uint vid : SV_VertexID) {
    float pad = viewport_shadow.z;
    float x0 = slot_rect.x - pad;
    float y0 = slot_rect.y - pad;
    float x1 = slot_rect.x + slot_rect.z + pad;
    float y1 = slot_rect.y + slot_rect.w + pad + viewport_shadow.w;

    float2 corner = float2((vid == 1 || vid == 3) ? x1 : x0, (vid >= 2) ? y1 : y0);
    float2 ndc = float2(
        (corner.x / viewport_shadow.x) * 2.0 - 1.0,
        1.0 - (corner.y / viewport_shadow.y) * 2.0
    );
    VSOut o;
    o.pos = float4(ndc, 0.0, 1.0);
    o.uv = corner;
    return o;
}

float4 PSCard(VSOut inp) : SV_Target {
    float2 p_px = inp.uv;
    float2 center = slot_rect.xy + slot_rect.zw * 0.5;
    float2 half_sz = slot_rect.zw * 0.5;
    float radius = min(card_params.x, min(half_sz.x, half_sz.y) * 0.5);
    float alpha_mult = saturate(card_params.y);
    float headroom = max(1.0, card_params.z);
    float mscale = max(1.0, card_params.w);
    bool is_p3 = (flags.x > 0.5);
    bool has_gm = (flags.y > 0.5);
    bool hdr_mode = (flags.z > 0.5);
    float sel_t = saturate(flags.w);
    float hov_t = saturate(accent_hover.w);
    float dim_factor = cursor_dim.z;

    // 1. Dynamic elevated drop shadow (expands smoothly as card lifts on hover/selection)
    float lift_boost = max(sel_t, hov_t * 0.65);
    float sh_off_y = viewport_shadow.w * (1.0 + lift_boost * 0.55);
    float2 shadow_p = p_px - (center + float2(0.0, sh_off_y));
    float d_shadow = sd_rounded_box(shadow_p, half_sz, radius);
    float shadow_sigma = max(10.0, 18.0 * mscale) * (1.0 + lift_boost * 0.45);
    float shadow_cov = saturate(0.5 - 0.5 * tanh(d_shadow / (shadow_sigma * 0.65)));
    float shadow_a = shadow_cov * ((92.0 + 48.0 * lift_boost) / 255.0) * alpha_mult;

    float2 rel = p_px - center;
    float d = sd_rounded_box(rel, half_sz, radius);
    float2 nrm = sd_rounded_box_normal(rel, half_sz, radius);
    float card_mask = 1.0 - smoothstep(-0.65, 0.65, d);

    float3 out_rgb = float3(0.0, 0.0, 0.0);
    float out_a = shadow_a;

    // 2. Soft Material You ambient bloom halo behind selected photo (Apple spatial elevation)
    if (sel_t > 0.005) {
        float3 acc_c = hdr_mode ? srgb_to_linear(accent_hover.rgb) : accent_hover.rgb;
        float glow_sigma = 16.0 * mscale;
        float glow_cov = exp(-max(d, 0.0) / glow_sigma) * saturate(1.0 - max(d, 0.0) / (glow_sigma * 2.4));
        float ga = glow_cov * 0.30 * sel_t * alpha_mult;
        out_rgb = acc_c * ga + out_rgb * (1.0 - ga);
        out_a = ga + out_a * (1.0 - ga);
    }

    // 3. Pure, luminous photo content (Apple HIG: never blur/fog media itself!)
    if (card_mask > 0.001) {
        float2 tex_uv = saturate((p_px - slot_rect.xy) / max(float2(1.0, 1.0), slot_rect.zw));
        float3 base_srgb = tBase.Sample(sLinear, tex_uv).rgb;

        float3 photo_col;
        if (hdr_mode) {
            float3 lin = srgb_to_linear(base_srgb);
            if (is_p3) {
                lin = p3_linear_to_scrgb(lin);
            }
            if (has_gm) {
                float gm_lin = srgb_to_linear_ch(tGain.Sample(sLinear, tex_uv));
                lin *= (1.0 + (headroom - 1.0) * gm_lin);
            }
            photo_col = lin * dim_factor;
        } else {
            if (is_p3) {
                float3 lin = p3_linear_to_scrgb(srgb_to_linear(base_srgb));
                photo_col = linear_to_srgb(saturate(lin * dim_factor));
            } else if (dim_factor < 0.999) {
                photo_col = linear_to_srgb(saturate(srgb_to_linear(base_srgb) * dim_factor));
            } else {
                photo_col = base_srgb;
            }
        }

        // Subtle glass-sheen glance across photo corner on hover (very delicate, never washes out photo)
        if (hov_t > 0.01) {
            float dist_cur = length(p_px - cursor_dim.xy) / max(240.0, length(half_sz));
            float sheen = exp(-dist_cur * dist_cur * 4.5) * 0.055 * hov_t;
            photo_col += float3(sheen, sheen, sheen);
        }

        float pa = card_mask * alpha_mult;
        out_rgb = photo_col * pa + out_rgb * (1.0 - pa);
        out_a = pa + out_a * (1.0 - pa);
    }

    // 4. Apple Specular Bevel Rim (directional studio light + cursor-reactive glint)
    float rim_w = (1.35 + 0.85 * sel_t + 0.40 * hov_t) * mscale;
    float rim_band = 1.0 - smoothstep(-0.55, 0.55, abs(d + 0.45 * rim_w) - 0.5 * rim_w);
    if (rim_band > 0.001) {
        // Directional top-left light reflection along curved bevel
        float2 studio_dir = normalize(float2(-0.55, -0.83));
        float top_left = saturate(dot(nrm, studio_dir) * 0.5 + 0.5);
        float2 to_cur = cursor_dim.xy - p_px;
        float cur_dist = length(to_cur);
        float cur_glint = exp(-cur_dist * cur_dist / (320.0 * 320.0 * mscale * mscale)) * (0.45 * hov_t + 0.35 * sel_t);

        float3 acc_c = hdr_mode ? srgb_to_linear(accent_hover.rgb) : accent_hover.rgb;
        float3 white_c = float3(1.0, 1.0, 1.0);
        // Mix luminous white studio specular with subtle Material You accent on selected card
        float3 rim_col = lerp(white_c, lerp(acc_c, white_c, 0.42 + 0.38 * top_left), sel_t);
        float base_ra = 0.24 + 0.14 * top_left;
        float sel_ra = lerp(base_ra, 0.68 + 0.26 * top_left, sel_t) + cur_glint;
        float ra = saturate(rim_band * sel_ra) * alpha_mult;
        out_rgb = rim_col * ra + out_rgb * (1.0 - ra);
        out_a = ra + out_a * (1.0 - ra);
    }

    if (hdr_mode) {
        out_rgb *= max(1.0, cursor_dim.w);
    }
    return float4(out_rgb, out_a);
}

// =========================================================================
// PASS 2B: Zero-Copy GPU Video Card (D3D11 P010 / NV12 -> Exact HDR/SDR Spec)
// =========================================================================
// Decodes hardware-decoded Y + UV planes directly in VRAM with zero CPU copy,
// zero CPU scaling, and zero CPU tonemapping. Implements docs/hdr-sdr-spec.md:
//   - BT.2020 (HLG arib-std-b67 / PQ smpte2084) -> linear / 130 nits -> BT.709
//     -> Hable(desat=0, peak=10.0) -> sRGB (or linear scRGB on HDR displays)
//   - BT.709 SDR (NV12) -> full-range sRGB (or linear scRGB on HDR displays)
//   - Adaptive 2x2 supersampling when downscaling >1.5x for alias-free 4K->card clarity

Texture2D<float>  tVidY  : register(t0);
Texture2D<float2> tVidUV : register(t1);

cbuffer VideoCB : register(b1) {
    // x=u0, y=v0, z=u1, w=v1 (display-space aspect-fill cover crop rect in [0..1])
    float4 vid_uv_bounds;
    // x=rot_steps (0,1,2,3 CW 90deg), y=transfer_mode (0=SDR709, 1=HLG2020, 2=PQ2020),
    // z=is_full_range (0=TV, 1=PC), w=is_p010 (0=NV12, 1=P010)
    float4 vid_params;
    // x=tex_w, y=tex_h (padded GPU texture), z=active_w, w=active_h (valid coded rect)
    float4 vid_tex_size;
};

float hlg_oetf_inv_ch(float v) {
    v = saturate(v);
    if (v <= 0.5) {
        return (v * v) * (1.0 / 3.0);
    }
    return (exp((v - 0.55991073) / 0.17883277) + 0.28466892) * (1.0 / 12.0);
}

float pq_eotf_nits_ch(float v) {
    v = saturate(v);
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

float hable_curve(float x) {
    const float a = 0.15;
    const float b = 0.50;
    const float c = 0.10;
    const float d = 0.20;
    const float e = 0.02;
    const float f = 0.30;
    return (x * (x * a + b * c) + d * e) / (x * (x * a + b) + d * f) - e / f;
}

float3 bt2020_linear_to_bt709(float3 c) {
    return float3(
         1.6604910 * c.r - 0.5876411 * c.g - 0.0728499 * c.b,
        -0.1245505 * c.r + 1.1328999 * c.g - 0.0083494 * c.b,
        -0.0181508 * c.r - 0.1005789 * c.g + 1.1187297 * c.b
    );
}

float3 sample_video_yuv_to_rgb(float2 px_uv, float2 y_min_uv, float2 y_max_uv, float2 c_min_uv, float2 c_max_uv, bool is_p010, bool is_full, int tr_mode) {
    float y_raw = tVidY.Sample(sLinear, clamp(px_uv, y_min_uv, y_max_uv));
    float2 uv_raw = tVidUV.Sample(sLinear, clamp(px_uv, c_min_uv, c_max_uv));

    float y_val;
    float2 cbcr;
    if (is_full) {
        y_val = y_raw;
        cbcr = uv_raw - float2(0.5, 0.5);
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
        // BT.2020 NCL YCbCr -> non-linear R'G'B'
        rgb = float3(
            y_val + 1.47460 * cbcr.y,
            y_val - 0.16455313 * cbcr.x - 0.57135313 * cbcr.y,
            y_val + 1.88140 * cbcr.x
        );
    } else {
        // BT.709 YCbCr -> sRGB/BT.709 R'G'B'
        rgb = float3(
            y_val + 1.57480 * cbcr.y,
            y_val - 0.18732427 * cbcr.x - 0.46812427 * cbcr.y,
            y_val + 1.85560 * cbcr.x
        );
    }
    return saturate(rgb);
}

float4 PSVideoCard(VSOut inp) : SV_Target {
    float2 p_px = inp.uv;
    float2 center = slot_rect.xy + slot_rect.zw * 0.5;
    float2 half_sz = slot_rect.zw * 0.5;
    float radius = min(card_params.x, min(half_sz.x, half_sz.y) * 0.5);
    float alpha_mult = saturate(card_params.y);
    float mscale = max(1.0, card_params.w);
    bool hdr_mode = (flags.z > 0.5);
    float sel_t = saturate(flags.w);
    float hov_t = saturate(accent_hover.w);
    float dim_factor = cursor_dim.z;

    // 1. Dynamic elevated drop shadow (identical to PSCard)
    float lift_boost = max(sel_t, hov_t * 0.65);
    float sh_off_y = viewport_shadow.w * (1.0 + lift_boost * 0.55);
    float2 shadow_p = p_px - (center + float2(0.0, sh_off_y));
    float d_shadow = sd_rounded_box(shadow_p, half_sz, radius);
    float shadow_sigma = max(10.0, 18.0 * mscale) * (1.0 + lift_boost * 0.45);
    float shadow_cov = saturate(0.5 - 0.5 * tanh(d_shadow / (shadow_sigma * 0.65)));
    float shadow_a = shadow_cov * ((92.0 + 48.0 * lift_boost) / 255.0) * alpha_mult;

    float2 rel = p_px - center;
    float d = sd_rounded_box(rel, half_sz, radius);
    float2 nrm = sd_rounded_box_normal(rel, half_sz, radius);
    float card_mask = 1.0 - smoothstep(-0.65, 0.65, d);

    float3 out_rgb = float3(0.0, 0.0, 0.0);
    float out_a = shadow_a;

    // 2. Soft Material You ambient bloom halo behind selected card
    if (sel_t > 0.005) {
        float3 acc_c = hdr_mode ? srgb_to_linear(accent_hover.rgb) : accent_hover.rgb;
        float glow_sigma = 16.0 * mscale;
        float glow_cov = exp(-max(d, 0.0) / glow_sigma) * saturate(1.0 - max(d, 0.0) / (glow_sigma * 2.4));
        float ga = glow_cov * 0.30 * sel_t * alpha_mult;
        out_rgb = acc_c * ga + out_rgb * (1.0 - ga);
        out_a = ga + out_a * (1.0 - ga);
    }

    // 3. Zero-copy GPU YUV/P010 decode + canonical HDR->SDR tonemapping
    // Compute screen-space gradients outside branches for clean 2x2 pixel-quad derivatives
    float2 tex_uv = saturate((p_px - slot_rect.xy) / max(float2(1.0, 1.0), slot_rect.zw));
    float2 duv = lerp(vid_uv_bounds.xy, vid_uv_bounds.zw, tex_uv);
    int rot = (int)round(vid_params.x);
    float2 suv = duv;
    if (rot == 1)      suv = float2(duv.y, 1.0 - duv.x);
    else if (rot == 2) suv = float2(1.0 - duv.x, 1.0 - duv.y);
    else if (rot == 3) suv = float2(1.0 - duv.y, duv.x);

    float2 tex_sz = max(float2(16.0, 16.0), vid_tex_size.xy);
    float2 act_sz = max(float2(16.0, 16.0), vid_tex_size.zw);
    float2 px_uv = suv * (act_sz / tex_sz);
    float2 duv_dx = ddx(px_uv);
    float2 duv_dy = ddy(px_uv);
    float texels_per_px = max(length(duv_dx * tex_sz), length(duv_dy * tex_sz));

    if (card_mask > 0.001) {
        float2 y_min_uv = 0.5 / tex_sz;
        float2 y_max_uv = (act_sz - 0.5) / tex_sz;
        float2 c_min_uv = 1.0 / tex_sz;
        float2 c_max_uv = (act_sz - 1.0) / tex_sz;

        int tr_mode = (int)round(vid_params.y);
        bool is_full = (vid_params.z > 0.5);
        bool is_p010 = (vid_params.w > 0.5);

        // Adaptive 2x2 rotated-grid supersampling when downscaling > 1.5x (4K -> card stays razor sharp!)
        float3 rgb_nl;
        if (texels_per_px > 1.5) {
            float2 o1 = 0.25 * duv_dx + 0.125 * duv_dy;
            float2 o2 = -0.125 * duv_dx + 0.25 * duv_dy;
            rgb_nl = 0.25 * (
                sample_video_yuv_to_rgb(px_uv + o1, y_min_uv, y_max_uv, c_min_uv, c_max_uv, is_p010, is_full, tr_mode) +
                sample_video_yuv_to_rgb(px_uv - o1, y_min_uv, y_max_uv, c_min_uv, c_max_uv, is_p010, is_full, tr_mode) +
                sample_video_yuv_to_rgb(px_uv + o2, y_min_uv, y_max_uv, c_min_uv, c_max_uv, is_p010, is_full, tr_mode) +
                sample_video_yuv_to_rgb(px_uv - o2, y_min_uv, y_max_uv, c_min_uv, c_max_uv, is_p010, is_full, tr_mode)
            );
        } else {
            rgb_nl = sample_video_yuv_to_rgb(px_uv, y_min_uv, y_max_uv, c_min_uv, c_max_uv, is_p010, is_full, tr_mode);
        }

        float3 lin709;
        if (tr_mode == 1) {
            // HLG (arib-std-b67): inverse OETF + ITU-R BT.2100 OOTF (1000 nits, gamma=1.2) -> linear / 130 nits
            float3 e_sig = float3(hlg_oetf_inv_ch(rgb_nl.r), hlg_oetf_inv_ch(rgb_nl.g), hlg_oetf_inv_ch(rgb_nl.b));
            float ys = dot(e_sig, float3(0.2627, 0.6780, 0.0593));
            float ootf = (ys > 1e-8) ? (1000.0 * pow(ys, 0.2)) : 0.0;
            float3 lin2020 = (e_sig * ootf) * (1.0 / 130.0);
            lin709 = max(bt2020_linear_to_bt709(lin2020), 0.0);
            float sig = max(max(lin709.r, lin709.g), lin709.b);
            if (sig > 1e-6) {
                float sig_new = hable_curve(sig) / hable_curve(10.0);
                lin709 = saturate(lin709 * (sig_new / sig));
            }
        } else if (tr_mode == 2) {
            // PQ (smpte2084): ST 2084 EOTF -> linear / 130 nits -> BT.709 -> Hable(desat=0, peak=10.0)
            float3 lin2020 = float3(pq_eotf_nits_ch(rgb_nl.r), pq_eotf_nits_ch(rgb_nl.g), pq_eotf_nits_ch(rgb_nl.b)) * (1.0 / 130.0);
            lin709 = max(bt2020_linear_to_bt709(lin2020), 0.0);
            float sig = max(max(lin709.r, lin709.g), lin709.b);
            if (sig > 1e-6) {
                float sig_new = hable_curve(sig) / hable_curve(10.0);
                lin709 = saturate(lin709 * (sig_new / sig));
            }
        } else {
            // SDR BT.709
            lin709 = srgb_to_linear(rgb_nl);
        }

        float3 photo_col;
        if (hdr_mode) {
            photo_col = lin709 * dim_factor;
        } else if (tr_mode >= 1 || dim_factor < 0.999) {
            photo_col = linear_to_srgb(saturate(lin709 * dim_factor));
        } else {
            photo_col = rgb_nl;
        }

        if (hov_t > 0.01) {
            float dist_cur = length(p_px - cursor_dim.xy) / max(240.0, length(half_sz));
            float sheen = exp(-dist_cur * dist_cur * 4.5) * 0.055 * hov_t;
            photo_col += float3(sheen, sheen, sheen);
        }

        float pa = card_mask * alpha_mult;
        out_rgb = photo_col * pa + out_rgb * (1.0 - pa);
        out_a = pa + out_a * (1.0 - pa);
    }

    // 4. Apple Specular Bevel Rim (identical to PSCard)
    float rim_w = (1.35 + 0.85 * sel_t + 0.40 * hov_t) * mscale;
    float rim_band = 1.0 - smoothstep(-0.55, 0.55, abs(d + 0.45 * rim_w) - 0.5 * rim_w);
    if (rim_band > 0.001) {
        float2 studio_dir = normalize(float2(-0.55, -0.83));
        float top_left = saturate(dot(nrm, studio_dir) * 0.5 + 0.5);
        float2 to_cur = cursor_dim.xy - p_px;
        float cur_dist = length(to_cur);
        float cur_glint = exp(-cur_dist * cur_dist / (320.0 * 320.0 * mscale * mscale)) * (0.45 * hov_t + 0.35 * sel_t);

        float3 acc_c = hdr_mode ? srgb_to_linear(accent_hover.rgb) : accent_hover.rgb;
        float3 white_c = float3(1.0, 1.0, 1.0);
        float3 rim_col = lerp(white_c, lerp(acc_c, white_c, 0.42 + 0.38 * top_left), sel_t);
        float base_ra = 0.24 + 0.14 * top_left;
        float sel_ra = lerp(base_ra, 0.68 + 0.26 * top_left, sel_t) + cur_glint;
        float ra = saturate(rim_band * sel_ra) * alpha_mult;
        out_rgb = rim_col * ra + out_rgb * (1.0 - ra);
        out_a = ra + out_a * (1.0 - ra);
    }

    if (hdr_mode) {
        out_rgb *= max(1.0, cursor_dim.w);
    }
    return float4(out_rgb, out_a);
}

// =========================================================================
// PASS 3: Apple Liquid Glass (.regular Balanced Legibility) HUD Cards & Buttons
// =========================================================================

Texture2D<float4> tGlassCur  : register(t0);
Texture2D<float4> tGlassPrev : register(t1);
Texture2D<float4> tSharpCur  : register(t2);
Texture2D<float4> tSharpPrev : register(t3);

cbuffer GlassCB : register(b0) {
    // x=screen_w, y=screen_h, z=blend, w=hdr_mode
    float4 g_screen;
    // x=rect_x, y=rect_y, z=rect_w, w=rect_h (physical px)
    float4 g_rect;
    // x=radius_px, y=mscale, z=dark_mode (0/1), w=has_prev (0/1)
    float4 g_geom;
    // x=tint_r, y=tint_g, z=tint_b (sRGB), w=tint_strength (0.0..0.40, higher for alerts/highlighted)
    float4 g_tint;
    // x=cursor_x, y=cursor_y, z=hover_t (0..1), w=press_t (0..1)
    float4 g_inter;
    // x=opacity_mult (1.0 normal, 0.45 disabled button), y=bevel_px, z=refract_px, w=unused
    float4 g_opt;
};

VSOut VSGlass(uint vid : SV_VertexID) {
    float pad = 26.0 * g_geom.y;
    float x0 = g_rect.x - pad;
    float y0 = g_rect.y - pad;
    float x1 = g_rect.x + g_rect.z + pad;
    float y1 = g_rect.y + g_rect.w + pad + 10.0 * g_geom.y;

    float2 corner = float2((vid == 1 || vid == 3) ? x1 : x0, (vid >= 2) ? y1 : y0);
    float2 ndc = float2(
        (corner.x / g_screen.x) * 2.0 - 1.0,
        1.0 - (corner.y / g_screen.y) * 2.0
    );
    VSOut o;
    o.pos = float4(ndc, 0.0, 1.0);
    o.uv = corner;
    return o;
}

float3 sample_blended_tex(Texture2D<float4> tCur, Texture2D<float4> tPrev, float2 uv, float blend, bool has_prev) {
    float3 c = tCur.Sample(sLinear, saturate(uv)).rgb;
    if (has_prev && blend < 0.9999) {
        c = lerp(tPrev.Sample(sLinear, saturate(uv)).rgb, c, blend);
    }
    return c;
}

float4 PSGlass(VSOut inp) : SV_Target {
    float2 p_px = inp.uv;
    float2 center = g_rect.xy + g_rect.zw * 0.5;
    float2 half_sz = g_rect.zw * 0.5;
    float mscale = max(1.0, g_geom.y);
    float radius = min(g_geom.x, min(half_sz.x, half_sz.y) * 0.5);
    float blend = saturate(g_screen.z);
    bool hdr_mode = (g_screen.w > 0.5);
    float sdr_scale = hdr_mode ? max(1.0, g_screen.w) : 1.0;
    bool dark_mode = (g_geom.z > 0.5);
    bool has_prev = (g_geom.w > 0.5);
    float hov_t = saturate(g_inter.z);
    float prs_t = saturate(g_inter.w);
    float op_mult = saturate(g_opt.x);

    float2 rel = p_px - center;
    float d = sd_rounded_box(rel, half_sz, radius);
    float2 nrm = sd_rounded_box_normal(rel, half_sz, radius);
    float mask = 1.0 - smoothstep(-0.65, 0.65, d);

    // 1. Subtle floating shadow beneath glass panel
    float2 sh_rel = p_px - (center + float2(0.0, (5.5 - 2.0 * prs_t) * mscale));
    float d_sh = sd_rounded_box(sh_rel, half_sz, radius);
    float sh_sig = (13.0 + 3.0 * hov_t) * mscale;
    float sh_a = saturate(0.5 - 0.5 * tanh(d_sh / (sh_sig * 0.65))) * (dark_mode ? 0.28 : 0.14) * op_mult;

    float3 out_rgb = float3(0.0, 0.0, 0.0);
    float out_a = sh_a;

    if (mask > 0.001) {
        float2 screen_uv = p_px / g_screen.xy;

        // 2. Edge-Focused Optical Refraction (Snell's Law Bevel Lensing)
        // Concentrates bending in outer bevel_px while staying flat in center for 100% crisp text!
        float bevel_w = max(8.0, g_opt.y * mscale);
        float edge_t = saturate(1.0 - (-d) / bevel_w); // 1.0 at rim, 0.0 inside body
        float lens_curve = edge_t * edge_t * (3.0 - 2.0 * edge_t);
        float2 refract_uv = -nrm * (g_opt.z * mscale * lens_curve) / g_screen.xy;
        // Subtle chromatic dispersion ONLY on curved bezel rim
        float2 disp_uv = -nrm * (0.65 * mscale * lens_curve) / g_screen.xy;

        float3 frosted_r = sample_blended_tex(tGlassCur, tGlassPrev, screen_uv + refract_uv + disp_uv, blend, has_prev);
        float3 frosted_g = sample_blended_tex(tGlassCur, tGlassPrev, screen_uv + refract_uv, blend, has_prev);
        float3 frosted_b = sample_blended_tex(tGlassCur, tGlassPrev, screen_uv + refract_uv - disp_uv, blend, has_prev);
        float3 frosted = float3(frosted_r.r, frosted_g.g, frosted_b.b);

        // Blend subtle refracted sharp detail strictly into the outer glass rim for liquid depth
        float3 rim_sharp = sample_blended_tex(tSharpCur, tSharpPrev, screen_uv + refract_uv * 1.45, blend, has_prev);
        float3 glass_bg = lerp(frosted, rim_sharp, lens_curve * 0.28);

        // Vibrancy boost (prevents muddy gray blur)
        glass_bg = max(boost_saturation(glass_bg, 1.22), 0.0);

        // 3. Balanced .regular Legibility Tint (Strict Per-Card WCAG AA >= 4.5:1 Guard)
        // Works with zero left-side scrim (scrim_max_alpha = 0.0) anywhere on the Desktop Grid!
        float3 glass_bg_lin = hdr_mode ? max(glass_bg, 0.0) : srgb_to_linear(saturate(glass_bg));
        float bg_lin_lum = dot(glass_bg_lin, float3(0.2126, 0.7152, 0.0722));
        float3 base_tint = dark_mode
            ? (hdr_mode ? srgb_to_linear(float3(0.06, 0.08, 0.11)) : float3(0.06, 0.08, 0.11))
            : (hdr_mode ? srgb_to_linear(float3(0.95, 0.97, 0.99)) : float3(0.95, 0.97, 0.99));
        float base_lin_lum = dark_mode ? 0.007 : 0.92;
        // WCAG AA >= 4.5:1: white text (L=1.0) requires L_bg <= 0.165; dark text (#10151C) requires L_bg >= 0.30
        float wcag_floor = dark_mode
            ? saturate((bg_lin_lum - 0.165) / max(0.001, bg_lin_lum - base_lin_lum))
            : saturate((0.30 - bg_lin_lum) / max(0.001, base_lin_lum - bg_lin_lum));

        // Automatically deepen frosted tint if local luminance threatens text readability
        // g_opt.w: 0.0=regular (balanced), 1.0=clear (more translucent), 2.0=frosted (high contrast)
        float style_id = g_opt.w;
        float style_bias = (style_id > 1.5) ? 0.16 : ((style_id > 0.5) ? -0.14 : 0.0);
        float adaptive_floor = dark_mode
            ? saturate(lerp(0.32, 0.54, saturate((bg_lin_lum - 0.06) * 3.0)) + style_bias)
            : saturate(lerp(0.46, 0.64, saturate((0.45 - bg_lin_lum) * 2.4)) + style_bias);
        float final_floor = max(adaptive_floor, wcag_floor);
        float3 glass_col = lerp(glass_bg, base_tint, final_floor);

        // Infuse subtle Material You accent / alert tint + hover/press luminescence
        float3 acc_c = hdr_mode ? srgb_to_linear(g_tint.rgb) : g_tint.rgb;
        float tint_amt = saturate(g_tint.w + hov_t * 0.08 + prs_t * 0.14);
        glass_col = lerp(glass_col, acc_c, tint_amt * 0.42);

        // Subtle overhead internal sheen + cursor proximity inner luminescence
        float v_grad = saturate(1.0 - (p_px.y - g_rect.y) / max(1.0, g_rect.w));
        float top_sheen = pow(v_grad, 2.6) * (dark_mode ? 0.065 : 0.14);
        float2 to_cur = p_px - g_inter.xy;
        float cur_glow = exp(-dot(to_cur, to_cur) / (210.0 * 210.0 * mscale * mscale)) * (0.065 + 0.095 * hov_t + 0.08 * prs_t);
        glass_col += float3(1.0, 1.0, 1.0) * (top_sheen + cur_glow) * (dark_mode ? 1.0 : 0.7);

        // Subtle curved inner caustic on bottom-right edge (real thick-glass depth)
        float2 light_dir = normalize(float2(-0.55, -0.83));
        float n_dot_l = dot(nrm, light_dir);
        float inner_caustic = lens_curve * saturate(-n_dot_l) * (dark_mode ? 0.07 : 0.05);
        glass_col += lerp(float3(1.0, 1.0, 1.0), acc_c, 0.35) * inner_caustic;

        float ga = mask * op_mult;
        out_rgb = glass_col * ga + out_rgb * (1.0 - ga);
        out_a = ga + out_a * (1.0 - ga);
    }

    // 4. Fresnel & Cursor-Tracking Specular Glass Rim (Signature Apple Liquid Glass edge!)
    float rim_w = (1.35 + 0.35 * hov_t) * mscale;
    float rim_band = 1.0 - smoothstep(-0.55, 0.55, abs(d + 0.5 * rim_w) - 0.5 * rim_w);
    if (rim_band > 0.001) {
        float2 light_dir = normalize(float2(-0.52, -0.85));
        float top_left = saturate(dot(nrm, light_dir) * 0.5 + 0.5);
        float bot_right = saturate(dot(nrm, -light_dir) * 0.5 + 0.5);

        float2 cur_d = p_px - g_inter.xy;
        float cur_spec = exp(-dot(cur_d, cur_d) / (155.0 * 155.0 * mscale * mscale)) * (0.55 + 0.40 * hov_t);

        float3 acc_c = hdr_mode ? srgb_to_linear(g_tint.rgb) : g_tint.rgb;
        float3 spec_col = lerp(float3(1.0, 1.0, 1.0), acc_c, g_tint.w * 0.55);
        // Bright specular top-left rim + soft secondary bottom-right rim + cursor spotlight
        float rim_strength = (dark_mode ? 0.22 : 0.32)
            + pow(top_left, 2.2) * (dark_mode ? 0.46 : 0.52)
            + pow(bot_right, 3.0) * (dark_mode ? 0.16 : 0.14)
            + cur_spec;
        float ra = saturate(rim_band * rim_strength) * op_mult;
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

Texture2D<float4> tHud : register(t0);

cbuffer HudCB : register(b0) {
    float4 hud_rect;
    float4 hud_screen;
};

VSOut VSHud(uint vid : SV_VertexID) {
    float x0 = hud_rect.x;
    float y0 = hud_rect.y;
    float x1 = hud_rect.x + hud_rect.z;
    float y1 = hud_rect.y + hud_rect.w;
    float2 corner = float2((vid == 1 || vid == 3) ? x1 : x0, (vid >= 2) ? y1 : y0);
    float2 ndc = float2(
        (corner.x / hud_screen.x) * 2.0 - 1.0,
        1.0 - (corner.y / hud_screen.y) * 2.0
    );
    VSOut o;
    o.pos = float4(ndc, 0.0, 1.0);
    o.uv = float2((vid == 1 || vid == 3) ? 1.0 : 0.0, (vid >= 2) ? 1.0 : 0.0);
    return o;
}

float4 PSHud(VSOut inp) : SV_Target {
    float4 c = tHud.Sample(sLinear, inp.uv);
    float a = c.a * saturate(hud_screen.w);
    if (a <= 1e-5) {
        return float4(0.0, 0.0, 0.0, 0.0);
    }
    if (hud_screen.z > 0.5) {
        float sdr_scale = max(1.0, hud_screen.z);
        float3 straight = saturate(c.rgb / max(c.a, 1e-5));
        float3 lin = srgb_to_linear(straight) * sdr_scale;
        return float4(lin * a, a);
    }
    return float4(c.rgb * saturate(hud_screen.w), a);
}
