import simd

// Uniform buffer structs matching assets/shaders/luminadesk.metal byte-for-byte.

public struct BakeGradCB {
    public var anchorsPos: (
        SIMD4<Float>, SIMD4<Float>, SIMD4<Float>, SIMD4<Float>,
        SIMD4<Float>, SIMD4<Float>, SIMD4<Float>, SIMD4<Float>
    )
    public var anchorsCol: (
        SIMD4<Float>, SIMD4<Float>, SIMD4<Float>, SIMD4<Float>,
        SIMD4<Float>, SIMD4<Float>, SIMD4<Float>, SIMD4<Float>
    )
    public var meta0: SIMD4<Float> // x=aspect, y=count, z=dark_mode, w=hud_right_norm
    public var meta1: SIMD4<Float> // x=fade_end_norm, y=scrim_max, z=inv_2sig2, w=hdr_mode

    public init(
        positions: [SIMD4<Float>],
        colors: [SIMD4<Float>],
        aspect: Float,
        darkMode: Bool,
        hudRightNorm: Float,
        fadeEndNorm: Float,
        scrimMax: Float,
        sigma: Float,
        hdrMode: Bool
    ) {
        let z = SIMD4<Float>.zero
        let p = positions + Array(repeating: z, count: max(0, 8 - positions.count))
        let c = colors + Array(repeating: z, count: max(0, 8 - colors.count))
        self.anchorsPos = (p[0], p[1], p[2], p[3], p[4], p[5], p[6], p[7])
        self.anchorsCol = (c[0], c[1], c[2], c[3], c[4], c[5], c[6], c[7])
        let count = Float(min(8, positions.count))
        self.meta0 = SIMD4<Float>(aspect, count, darkMode ? 1.0 : 0.0, hudRightNorm)
        let inv2Sig2 = 1.0 / max(1e-4, 2.0 * sigma * sigma)
        self.meta1 = SIMD4<Float>(fadeEndNorm, scrimMax, inv2Sig2, hdrMode ? 1.0 : 0.0)
    }
}

public struct BlurCB {
    public var blurParams: SIMD4<Float> // x=inv_src_w, y=inv_src_h, z=offset_scale, w=0

    public init(invSrcW: Float, invSrcH: Float, offsetScale: Float) {
        self.blurParams = SIMD4<Float>(invSrcW, invSrcH, offsetScale, 0)
    }
}

public struct CompositeCB {
    public var compParams: SIMD4<Float> // x=blend, y=hdr_mode, z=has_prev, w=sdr_white_scale

    public init(blend: Float, hdrMode: Bool, hasPrev: Bool, sdrWhiteScale: Float = 1.0) {
        self.compParams = SIMD4<Float>(blend, hdrMode ? 1.0 : 0.0, hasPrev ? 1.0 : 0.0, sdrWhiteScale)
    }
}

public struct CardCB {
    public var viewportShadow: SIMD4<Float> // x=screen_w, y=screen_h, z=shadow_pad, w=shadow_off_y
    public var slotRect: SIMD4<Float>       // x, y, w, h
    public var cardParams: SIMD4<Float>     // x=radius_px, y=alpha, z=headroom, w=mscale
    public var flags: SIMD4<Float>          // x=is_p3, y=has_gainmap, z=hdr_mode, w=select_t
    public var accentHover: SIMD4<Float>    // x=r, y=g, z=b, w=hover_t
    public var cursorDim: SIMD4<Float>      // x=cx, y=cy, z=dim_factor, w=sdr_white_scale

    public init(
        viewportShadow: SIMD4<Float>,
        slotRect: SIMD4<Float>,
        cardParams: SIMD4<Float>,
        flags: SIMD4<Float>,
        accentHover: SIMD4<Float>,
        cursorDim: SIMD4<Float>
    ) {
        self.viewportShadow = viewportShadow
        self.slotRect = slotRect
        self.cardParams = cardParams
        self.flags = flags
        self.accentHover = accentHover
        self.cursorDim = cursorDim
    }
}

public struct VideoCB {
    public var vidUVBounds: SIMD4<Float> // x=u0, y=v0, z=u1, w=v1
    public var vidParams: SIMD4<Float>   // x=rot_steps, y=transfer_mode, z=is_full, w=is_p010
    public var vidTexSize: SIMD4<Float>  // x=tex_w, y=tex_h, z=active_w, w=active_h

    public init(
        uvBounds: SIMD4<Float>,
        rotSteps: Int,
        transferMode: Int,
        isFullRange: Bool,
        isP010: Bool,
        texWidth: Float,
        texHeight: Float,
        activeWidth: Float,
        activeHeight: Float
    ) {
        self.vidUVBounds = uvBounds
        self.vidParams = SIMD4<Float>(Float(rotSteps), Float(transferMode), isFullRange ? 1.0 : 0.0, isP010 ? 1.0 : 0.0)
        self.vidTexSize = SIMD4<Float>(texWidth, texHeight, activeWidth, activeHeight)
    }
}

public struct GlassCB {
    public var gScreen: SIMD4<Float> // x=screen_w, y=screen_h, z=blend, w=hdr_scale (1.0 EDR, 0.0 SDR)
    public var gRect: SIMD4<Float>   // x, y, w, h
    public var gGeom: SIMD4<Float>   // x=radius_px, y=mscale, z=dark_mode, w=has_prev
    public var gTint: SIMD4<Float>   // x=r, y=g, z=b, w=tint_strength
    public var gInter: SIMD4<Float>  // x=cx, y=cy, z=hover_t, w=press_t
    public var gOpt: SIMD4<Float>    // x=opacity_mult, y=bevel_px, z=refract_px, w=style_id

    public init(
        screen: SIMD4<Float>,
        rect: SIMD4<Float>,
        geom: SIMD4<Float>,
        tint: SIMD4<Float>,
        inter: SIMD4<Float>,
        opt: SIMD4<Float>
    ) {
        self.gScreen = screen
        self.gRect = rect
        self.gGeom = geom
        self.gTint = tint
        self.gInter = inter
        self.gOpt = opt
    }
}

public struct HudCB {
    public var hudRect: SIMD4<Float>   // x, y, w, h
    public var hudScreen: SIMD4<Float> // x=screen_w, y=screen_h, z=hdr_scale, w=opacity

    public init(hudRect: SIMD4<Float>, hudScreen: SIMD4<Float>) {
        self.hudRect = hudRect
        self.hudScreen = hudScreen
    }
}
