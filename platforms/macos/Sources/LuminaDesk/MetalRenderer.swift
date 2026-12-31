import Foundation
import Metal
import QuartzCore
import CoreGraphics
import CoreImage
import simd
import LuminaDeskCore

// MARK: - Uploaded GPU Photo/Card Texture Pair

public struct GPUCardAsset {
    public let id: String
    public let baseTexture: MTLTexture
    public let gainTexture: MTLTexture
    public let isPreExpandedEDR: Bool
    public let isP3: Bool
    public let hasGainMap: Bool
    public let slotPhys: CGRect
    public let isVideo: Bool
    public var videoPlayer: MetalVideoPlayer?
}

// MARK: - Metal Renderer (Faithful 1:1 Port of LuminaDesk D3D11 + HLSL v4 Pipeline)

@MainActor
public final class MetalRenderer {
    public let device: MTLDevice
    public let commandQueue: MTLCommandQueue
    public let hdrActive: Bool
    public let pixelFormat: MTLPixelFormat
    public private(set) var headroom: Float
    public var useNativeGlass: Bool = false
    /// When true (macOS v5 default), Metal renders ONLY the 16-bit ambient RBF gradient backdrop;
    /// photos & videos are rendered natively by NativeMediaWallView (NSImageView + AVPlayerLayer).
    public var useNativeMediaWall: Bool = false

    public func updateHeadroom(_ newHeadroom: Float) {
        self.headroom = hdrActive ? max(1.0, newHeadroom) : 1.0
    }

    private let library: MTLLibrary
    private let ciContext: CIContext

    private let psoBakeGrad: MTLRenderPipelineState
    private let psoKawaseDown: MTLRenderPipelineState
    private let psoKawaseUp: MTLRenderPipelineState
    private let psoBackdrop: MTLRenderPipelineState
    private let psoCard: MTLRenderPipelineState
    private let psoCardEDR: MTLRenderPipelineState
    private let psoVideoCard: MTLRenderPipelineState
    private let psoGlass: MTLRenderPipelineState
    private let psoHud: MTLRenderPipelineState

    // Cached backdrop & Dual-Kawase blur pyramid
    private var bgCurTex: MTLTexture?
    private var bgPrevTex: MTLTexture?
    private var sharpCurTex: MTLTexture?
    private var sharpPrevTex: MTLTexture?
    private var glassCurTex: MTLTexture?
    private var glassPrevTex: MTLTexture?
    private var blurPyramid: [MTLTexture] = []
    private var dummyWhiteTex: MTLTexture

    private var hudTex: MTLTexture?
    private var curCards: [GPUCardAsset] = []
    private var prevCards: [GPUCardAsset] = []
    private var curFrame: FrameContract?
    private var crossfadeStart: Double = 0
    private var crossfadeDur: Double = 1.4

    public init(device: MTLDevice, hdrActive: Bool, headroom: Float) throws {
        self.device = device
        guard let q = device.makeCommandQueue() else {
            throw NSError(domain: "LuminaDesk", code: 1, userInfo: [NSLocalizedDescriptionKey: "Failed to create MTLCommandQueue"])
        }
        self.commandQueue = q
        self.hdrActive = hdrActive
        let outFmt: MTLPixelFormat = hdrActive ? .rgba16Float : .bgra8Unorm
        self.pixelFormat = outFmt
        self.headroom = hdrActive ? max(1.0, headroom) : 1.0

        guard let shaderURL = LuminaPaths.metalShaderURL() else {
            throw NSError(domain: "LuminaDesk", code: 2, userInfo: [NSLocalizedDescriptionKey: "luminadesk.metal not found"])
        }
        let source = try String(contentsOf: shaderURL, encoding: .utf8)
        let opts = MTLCompileOptions()
        opts.languageVersion = .version3_0
        let compiledLib = try device.makeLibrary(source: source, options: opts)
        self.library = compiledLib
        self.ciContext = CIContext(mtlDevice: device, options: [.cacheIntermediates: false])

        // Helper for premultiplied-alpha pipeline state creation
        func makePSO(vs: String, fs: String, format: MTLPixelFormat, blend: Bool) throws -> MTLRenderPipelineState {
            guard let vf = compiledLib.makeFunction(name: vs), let ff = compiledLib.makeFunction(name: fs) else {
                throw NSError(domain: "LuminaDesk", code: 3, userInfo: [NSLocalizedDescriptionKey: "Missing shader function \(vs)/\(fs)"])
            }
            let desc = MTLRenderPipelineDescriptor()
            desc.vertexFunction = vf
            desc.fragmentFunction = ff
            let att = desc.colorAttachments[0]!
            att.pixelFormat = format
            if blend {
                att.isBlendingEnabled = true
                att.rgbBlendOperation = .add
                att.alphaBlendOperation = .add
                att.sourceRGBBlendFactor = .one
                att.destinationRGBBlendFactor = .oneMinusSourceAlpha
                att.sourceAlphaBlendFactor = .one
                att.destinationAlphaBlendFactor = .oneMinusSourceAlpha
            } else {
                att.isBlendingEnabled = false
            }
            return try device.makeRenderPipelineState(descriptor: desc)
        }

        self.psoBakeGrad = try makePSO(vs: "fullscreenVertex", fs: "bakeGradientFragment", format: .rgba16Float, blend: false)
        self.psoKawaseDown = try makePSO(vs: "fullscreenVertex", fs: "kawaseDownFragment", format: .rgba16Float, blend: false)
        self.psoKawaseUp = try makePSO(vs: "fullscreenVertex", fs: "kawaseUpFragment", format: .rgba16Float, blend: false)
        self.psoBackdrop = try makePSO(vs: "fullscreenVertex", fs: "backdropCompositeFragment", format: outFmt, blend: false)
        self.psoCard = try makePSO(vs: "cardVertex", fs: "cardFragment", format: outFmt, blend: true)
        self.psoCardEDR = try makePSO(vs: "cardVertex", fs: "cardEDRFragment", format: outFmt, blend: true)
        self.psoVideoCard = try makePSO(vs: "cardVertex", fs: "videoCardFragment", format: outFmt, blend: true)
        self.psoGlass = try makePSO(vs: "glassVertex", fs: "glassFragment", format: outFmt, blend: true)
        self.psoHud = try makePSO(vs: "hudVertex", fs: "hudFragment", format: outFmt, blend: true)

        // 1x1 dummy texture for unbound gain maps
        let d = MTLTextureDescriptor.texture2DDescriptor(pixelFormat: .r8Unorm, width: 1, height: 1, mipmapped: false)
        d.usage = .shaderRead
        guard let wt = device.makeTexture(descriptor: d) else {
            throw NSError(domain: "LuminaDesk", code: 4, userInfo: [NSLocalizedDescriptionKey: "Failed to allocate dummy texture"])
        }
        var whiteByte: UInt8 = 0
        wt.replace(region: MTLRegionMake2D(0, 0, 1, 1), mipmapLevel: 0, withBytes: &whiteByte, bytesPerRow: 1)
        self.dummyWhiteTex = wt
    }

    // MARK: - Texture Upload Helpers

    public func uploadCGImage(_ image: CGImage, isSRGB: Bool = false) -> MTLTexture? {
        let w = image.width, h = image.height
        let desc = MTLTextureDescriptor.texture2DDescriptor(
            pixelFormat: .rgba8Unorm,
            width: w,
            height: h,
            mipmapped: false
        )
        desc.usage = [.shaderRead]
        guard let tex = device.makeTexture(descriptor: desc) else { return nil }

        let bytesPerRow = w * 4
        var raw = [UInt8](repeating: 0, count: bytesPerRow * h)
        let cs = image.colorSpace ?? CGColorSpace(name: isSRGB ? CGColorSpace.sRGB : CGColorSpace.displayP3) ?? CGColorSpaceCreateDeviceRGB()
        guard let ctx = CGContext(
            data: &raw,
            width: w,
            height: h,
            bitsPerComponent: 8,
            bytesPerRow: bytesPerRow,
            space: cs,
            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
        ) else {
            return nil
        }
        ctx.draw(image, in: CGRect(x: 0, y: 0, width: w, height: h))
        tex.replace(region: MTLRegionMake2D(0, 0, w, h), mipmapLevel: 0, withBytes: &raw, bytesPerRow: bytesPerRow)
        return tex
    }

    public func uploadCIImageEDR(_ ciImage: CIImage) -> MTLTexture? {
        let ext = ciImage.extent.integral
        let w = max(1, Int(ext.width)), h = max(1, Int(ext.height))
        let desc = MTLTextureDescriptor.texture2DDescriptor(pixelFormat: .rgba16Float, width: w, height: h, mipmapped: false)
        desc.usage = [.shaderRead, .shaderWrite]
        guard let tex = device.makeTexture(descriptor: desc),
              let cmd = commandQueue.makeCommandBuffer(),
              let p3Lin = CGColorSpace(name: CGColorSpace.extendedLinearDisplayP3) else {
            return nil
        }
        // CoreImage uses bottom-left origin while Metal textures use top-left origin.
        // Flip vertically so HDR Gain Map photos render right-side up.
        let flipped = ciImage
            .transformed(by: CGAffineTransform(translationX: -ext.minX, y: -ext.minY))
            .transformed(by: CGAffineTransform(scaleX: 1, y: -1).translatedBy(x: 0, y: -CGFloat(h)))
        let bounds = CGRect(x: 0, y: 0, width: w, height: h)
        ciContext.render(flipped, to: tex, commandBuffer: cmd, bounds: bounds, colorSpace: p3Lin)
        cmd.commit()
        cmd.waitUntilCompleted()
        return tex
    }

    public func updateHUDTexture(_ cgImage: CGImage) {
        self.hudTex = uploadCGImage(cgImage, isSRGB: true)
    }

    // MARK: - Scene Transition & Backdrop Bake

    public func applyFrame(
        frame: FrameContract,
        items: [LoadedMediaItem],
        slotsPhys: [CGRect],
        screenW: Int,
        screenH: Int,
        crossfadeMs: Int,
        muted: Bool,
        immediate: Bool = false
    ) {
        var nextCards: [GPUCardAsset] = []
        if !useNativeMediaWall {
            for (item, slot) in zip(items, slotsPhys) {
                if item.kind == "video", let av = item.videoAsset,
                   let vp = MetalVideoPlayer(asset: av, prebuiltItem: item.videoPlayerItem, device: device, boomerang: item.boomerang, muted: muted, duration: item.videoDuration),
                   let posterTex = uploadCGImage(item.srgbPreview, isSRGB: true) {
                    nextCards.append(GPUCardAsset(
                        id: item.id,
                        baseTexture: posterTex,
                        gainTexture: dummyWhiteTex,
                        isPreExpandedEDR: false,
                        isP3: false,
                        hasGainMap: false,
                        slotPhys: slot,
                        isVideo: true,
                        videoPlayer: vp
                    ))
                } else if hdrActive, item.hasGainMap, let edr = item.edrImage, let edrTex = uploadCIImageEDR(edr) {
                    nextCards.append(GPUCardAsset(
                        id: item.id,
                        baseTexture: edrTex,
                        gainTexture: dummyWhiteTex,
                        isPreExpandedEDR: true,
                        isP3: true,
                        hasGainMap: true,
                        slotPhys: slot,
                        isVideo: false,
                        videoPlayer: nil
                    ))
                } else if let baseTex = uploadCGImage(item.srgbPreview, isSRGB: !item.isP3) {
                    nextCards.append(GPUCardAsset(
                        id: item.id,
                        baseTexture: baseTex,
                        gainTexture: dummyWhiteTex,
                        isPreExpandedEDR: false,
                        isP3: item.isP3,
                        hasGainMap: false,
                        slotPhys: slot,
                        isVideo: false,
                        videoPlayer: nil
                    ))
                }
            }
        }

        // Preserve previous backdrop for linear crossfade
        if !immediate && bgCurTex != nil {
            bgPrevTex = bgCurTex
            sharpPrevTex = sharpCurTex
            glassPrevTex = glassCurTex
            prevCards = curCards
            crossfadeStart = ProcessInfo.processInfo.systemUptime
            crossfadeDur = max(0.1, Double(crossfadeMs) / 1000.0)
        } else {
            bgPrevTex = nil
            sharpPrevTex = nil
            glassPrevTex = nil
            prevCards = []
            crossfadeStart = 0
            crossfadeDur = 0.001
        }

        self.curCards = nextCards
        self.curFrame = frame
        bakeBackdropAndBlur(frame: frame, screenW: screenW, screenH: screenH)
    }

    /// Seamlessly upgrades a card from Stage 1 SDR proxy to Stage 2 HDR Gain Map texture.
    public func upgradeCardToEDR(itemID: String, edrImage: CIImage) -> Bool {
        guard hdrActive,
              let idx = curCards.firstIndex(where: { $0.id == itemID && !$0.isVideo }),
              let edrTex = uploadCIImageEDR(edrImage) else {
            return false
        }
        let old = curCards[idx]
        curCards[idx] = GPUCardAsset(
            id: old.id,
            baseTexture: edrTex,
            gainTexture: dummyWhiteTex,
            isPreExpandedEDR: true,
            isP3: true,
            hasGainMap: true,
            slotPhys: old.slotPhys,
            isVideo: false,
            videoPlayer: nil
        )
        return true
    }

    public func setVideosMuted(_ muted: Bool) {
        for i in curCards.indices {
            curCards[i].videoPlayer?.isMuted = muted
        }
    }

    public func setVideosPaused(_ paused: Bool) {
        for i in curCards.indices {
            curCards[i].videoPlayer?.setPaused(paused)
        }
    }

    private func makeRT(width: Int, height: Int, format: MTLPixelFormat = .rgba16Float) -> MTLTexture? {
        let d = MTLTextureDescriptor.texture2DDescriptor(pixelFormat: format, width: max(16, width), height: max(16, height), mipmapped: false)
        d.usage = [.renderTarget, .shaderRead]
        d.storageMode = .private
        return device.makeTexture(descriptor: d)
    }

    private func bakeBackdropAndBlur(frame: FrameContract, screenW: Int, screenH: Int) {
        let bw = max(128, screenW / 2)
        let bh = max(128, screenH / 2)
        guard let bgTex = makeRT(width: bw, height: bh),
              let cmd = commandQueue.makeCommandBuffer() else {
            return
        }

        // PASS 0A: Bake Spatial Gaussian RBF gradient into rgba16Float
        let rp = MTLRenderPassDescriptor()
        rp.colorAttachments[0].texture = bgTex
        rp.colorAttachments[0].loadAction = .clear
        rp.colorAttachments[0].storeAction = .store
        if let enc = cmd.makeRenderCommandEncoder(descriptor: rp) {
            enc.setRenderPipelineState(psoBakeGrad)
            let positions = frame.gradient.anchors.prefix(8).map { SIMD4<Float>(Float($0.x), Float($0.y), Float($0.w), 0) }
            let colors = frame.gradient.anchors.prefix(8).map { SIMD4<Float>(Float($0.r), Float($0.g), Float($0.b), 0) }
            var cb = BakeGradCB(
                positions: positions,
                colors: colors,
                aspect: Float(screenW) / Float(max(1, screenH)),
                darkMode: frame.gradient.darkMode,
                hudRightNorm: Float(frame.gradient.hudRightNorm),
                fadeEndNorm: Float(frame.gradient.fadeEndNorm),
                scrimMax: Float(frame.gradient.scrimMaxAlpha),
                sigma: Float(frame.gradient.sigma),
                hdrMode: hdrActive
            )
            enc.setFragmentBytes(&cb, length: MemoryLayout<BakeGradCB>.stride, index: 0)
            enc.drawPrimitives(type: .triangle, vertexStart: 0, vertexCount: 3)
            enc.endEncoding()
        }

        // PASS 0B: Dual-Kawase Frosted Blur (skipped when native NSGlassEffectView renders glass)
        if useNativeGlass {
            blurPyramid.removeAll()
            self.glassCurTex = bgTex
            self.bgCurTex = bgTex
            self.sharpCurTex = bgTex
            cmd.commit()
            return
        }
        let levels = 3
        blurPyramid.removeAll()
        var w = bw, h = bh
        for _ in 0..<levels {
            w = max(32, w / 2)
            h = max(32, h / 2)
            if let t = makeRT(width: w, height: h) { blurPyramid.append(t) }
        }
        var src = bgTex
        for dst in blurPyramid {
            let p = MTLRenderPassDescriptor()
            p.colorAttachments[0].texture = dst
            p.colorAttachments[0].loadAction = .dontCare
            p.colorAttachments[0].storeAction = .store
            if let enc = cmd.makeRenderCommandEncoder(descriptor: p) {
                enc.setRenderPipelineState(psoKawaseDown)
                enc.setFragmentTexture(src, index: 0)
                var bcb = BlurCB(invSrcW: 1.0 / Float(src.width), invSrcH: 1.0 / Float(src.height), offsetScale: 1.5)
                enc.setFragmentBytes(&bcb, length: MemoryLayout<BlurCB>.stride, index: 0)
                enc.drawPrimitives(type: .triangle, vertexStart: 0, vertexCount: 3)
                enc.endEncoding()
            }
            src = dst
        }
        var upDsts = Array(blurPyramid.dropLast().reversed())
        if let finalUp = makeRT(width: bw, height: bh) {
            upDsts.append(finalUp)
            for dst in upDsts {
                let p = MTLRenderPassDescriptor()
                p.colorAttachments[0].texture = dst
                p.colorAttachments[0].loadAction = .dontCare
                p.colorAttachments[0].storeAction = .store
                if let enc = cmd.makeRenderCommandEncoder(descriptor: p) {
                    enc.setRenderPipelineState(psoKawaseUp)
                    enc.setFragmentTexture(src, index: 0)
                    var bcb = BlurCB(invSrcW: 1.0 / Float(src.width), invSrcH: 1.0 / Float(src.height), offsetScale: 1.5)
                    enc.setFragmentBytes(&bcb, length: MemoryLayout<BlurCB>.stride, index: 0)
                    enc.drawPrimitives(type: .triangle, vertexStart: 0, vertexCount: 3)
                    enc.endEncoding()
                }
                src = dst
            }
            self.glassCurTex = finalUp
        } else {
            self.glassCurTex = bgTex
        }
        self.bgCurTex = bgTex
        self.sharpCurTex = bgTex
        cmd.commit()
    }

    // MARK: - Main Frame Render (Live CAMetalLayer or Offscreen Verification)

    public func render(
        targetTexture: MTLTexture,
        commandBuffer: MTLCommandBuffer,
        settings: AppSettings,
        backingScale: Float,
        selectedIdx: Int,
        hoveredCardIdx: Int?,
        hoveredBtn: String?,
        pressedBtn: String?,
        cursorPhys: CGPoint,
        hasAudibleMedia: Bool,
        forceBlend: Float? = nil
    ) {
        guard let frame = curFrame, let bgCur = bgCurTex else { return }
        let W = Float(targetTexture.width)
        let H = Float(targetTexture.height)
        let mscale = max(1.0, backingScale)
        let now = ProcessInfo.processInfo.systemUptime
        let rawBlend = forceBlend ?? Float(min(1.0, max(0.0, (now - crossfadeStart) / max(0.001, crossfadeDur))))
        let blend = rawBlend * rawBlend * (3.0 - 2.0 * rawBlend) // smoothstep
        let hasPrev = (bgPrevTex != nil && blend < 0.999)

        let accRGB = ColorMath.hexToRGB(frame.theme.accent)
        let accF = SIMD3<Float>(Float(accRGB.r / 255.0), Float(accRGB.g / 255.0), Float(accRGB.b / 255.0))
        let darkMode = frame.theme.mode.lowercased() != "light"

        let rpd = MTLRenderPassDescriptor()
        rpd.colorAttachments[0].texture = targetTexture
        rpd.colorAttachments[0].loadAction = .clear
        rpd.colorAttachments[0].storeAction = .store
        rpd.colorAttachments[0].clearColor = MTLClearColor(red: 0, green: 0, blue: 0, alpha: 1)

        guard let enc = commandBuffer.makeRenderCommandEncoder(descriptor: rpd) else { return }

        // PASS 1: Backdrop Composite + Triangular Dither
        enc.setRenderPipelineState(psoBackdrop)
        enc.setFragmentTexture(bgCur, index: 0)
        enc.setFragmentTexture(bgPrevTex ?? bgCur, index: 1)
        var compCB = CompositeCB(blend: blend, hdrMode: hdrActive, hasPrev: hasPrev, sdrWhiteScale: 1.0)
        enc.setFragmentBytes(&compCB, length: MemoryLayout<CompositeCB>.stride, index: 0)
        enc.drawPrimitives(type: .triangle, vertexStart: 0, vertexCount: 3)

        // PASS 2: Crossfading & Active Cards (skipped when NativeMediaWallView renders natively)
        if !useNativeMediaWall {
            if hasPrev && !prevCards.isEmpty {
                let prevAlpha = 1.0 - blend
                for card in prevCards {
                    drawCard(enc: enc, card: card, W: W, H: H, mscale: mscale, alpha: prevAlpha, selT: 0, hovT: 0, dimBase: 0.91, accF: accF, cursor: cursorPhys)
                }
            }

            for (i, card) in curCards.enumerated() {
                let isSel = (i == selectedIdx)
                let isHov = (hoveredCardIdx == i)
                let selT: Float = isSel ? 1.0 : 0.0
                let hovT: Float = isHov ? 1.0 : 0.0
                let dimBase: Float = isSel || curCards.count == 1 ? 1.0 : 0.91
                drawCard(enc: enc, card: card, W: W, H: H, mscale: mscale, alpha: hasPrev ? blend : 1.0, selT: selT, hovT: hovT, dimBase: dimBase, accF: accF, cursor: cursorPhys)
            }
        }

        // PASS 3: Apple Liquid Glass HUD Cards & Buttons (Custom Metal fallback / selector)
        if !useNativeGlass && frame.layoutMode != "gallery_only" && frame.hudRect.count >= 4 && frame.hudRect[2] > 0 {
            let hudX = Float(frame.hudRect[0])
            let hudY = Float(frame.hudRect[1])
            let hudW = Float(frame.hudRect[2])
            let hudH = Float(frame.hudRect[3])
            let scaleX = hudW / Float(HUDLayout.designW)
            let scaleY = hudH / Float(HUDLayout.designH)
            let glassCur = glassCurTex ?? bgCur
            let glassPrev = glassPrevTex ?? glassCur
            let sharpCur = sharpCurTex ?? bgCur
            let sharpPrev = sharpPrevTex ?? sharpCur
            let styleID = settings.glassStyleID()

            enc.setRenderPipelineState(psoGlass)
            enc.setFragmentTexture(glassCur, index: 0)
            enc.setFragmentTexture(glassPrev, index: 1)
            enc.setFragmentTexture(sharpCur, index: 2)
            enc.setFragmentTexture(sharpPrev, index: 3)

            for def in HUDLayout.glassCards {
                let rx = hudX + Float(def.rect.minX) * scaleX
                let ry = hudY + Float(def.rect.minY) * scaleY
                let rw = Float(def.rect.width) * scaleX
                let rh = Float(def.rect.height) * scaleY
                let rad = Float(def.radius) * min(scaleX, scaleY)

                let isBtnNext = (def.id == "btn_next")
                let isBtnAudio = (def.id == "btn_audio")
                let active = isBtnAudio ? hasAudibleMedia : true
                let hov = (hoveredBtn == def.id && active) ? Float(1.0) : Float(0.0)
                let prs = (pressedBtn == def.id && active) ? Float(1.0) : Float(0.0)
                let isAccent = (def.id == "photo_info" || def.id == "cpu" || def.id == "gpu")
                let tintW: Float = isAccent ? 0.14 : (isBtnNext ? 0.08 : 0.04)
                let opMult: Float = active ? 1.0 : 0.45

                var gcb = GlassCB(
                    screen: SIMD4<Float>(W, H, blend, hdrActive ? 1.0 : 0.0),
                    rect: SIMD4<Float>(rx, ry, rw, rh),
                    geom: SIMD4<Float>(rad, mscale, darkMode ? 1.0 : 0.0, hasPrev ? 1.0 : 0.0),
                    tint: SIMD4<Float>(accF.x, accF.y, accF.z, tintW),
                    inter: SIMD4<Float>(Float(cursorPhys.x), Float(cursorPhys.y), hov, prs),
                    opt: SIMD4<Float>(opMult, 20.0, 12.0, styleID)
                )
                enc.setVertexBytes(&gcb, length: MemoryLayout<GlassCB>.stride, index: 0)
                enc.setFragmentBytes(&gcb, length: MemoryLayout<GlassCB>.stride, index: 0)
                enc.drawPrimitives(type: .triangleStrip, vertexStart: 0, vertexCount: 4)
            }

            // PASS 4: Crisp Foreground HUD Overlay (rendered by AppKit when native glass is active)
            if let hudTex {
                enc.setRenderPipelineState(psoHud)
                enc.setFragmentTexture(hudTex, index: 0)
                var hcb = HudCB(
                    hudRect: SIMD4<Float>(hudX, hudY, hudW, hudH),
                    hudScreen: SIMD4<Float>(W, H, hdrActive ? 1.0 : 0.0, 1.0)
                )
                enc.setVertexBytes(&hcb, length: MemoryLayout<HudCB>.stride, index: 0)
                enc.setFragmentBytes(&hcb, length: MemoryLayout<HudCB>.stride, index: 0)
                enc.drawPrimitives(type: .triangleStrip, vertexStart: 0, vertexCount: 4)
            }
        }

        enc.endEncoding()
    }

    private func drawCard(
        enc: MTLRenderCommandEncoder,
        card: GPUCardAsset,
        W: Float,
        H: Float,
        mscale: Float,
        alpha: Float,
        selT: Float,
        hovT: Float,
        dimBase: Float,
        accF: SIMD3<Float>,
        cursor: CGPoint
    ) {
        let lift = max(selT * 4.0, hovT * 3.0) * mscale
        let slot = card.slotPhys
        let sx = Float(slot.minX)
        let sy = Float(slot.minY) - lift
        let sw = Float(slot.width)
        let sh = Float(slot.height)
        let pad = 34.0 * mscale
        let shOffY = 12.0 * mscale

        var dim = dimBase
        if card.isVideo, let vp = card.videoPlayer, let vFrame = vp.pollFrame() {
            dim *= vFrame.dimFactor
            var ccb = CardCB(
                viewportShadow: SIMD4<Float>(W, H, pad, shOffY),
                slotRect: SIMD4<Float>(sx, sy, sw, sh),
                cardParams: SIMD4<Float>(22.0 * mscale, alpha, headroom, mscale),
                flags: SIMD4<Float>(0, 0, hdrActive ? 1.0 : 0.0, selT),
                accentHover: SIMD4<Float>(accF.x, accF.y, accF.z, hovT),
                cursorDim: SIMD4<Float>(Float(cursor.x), Float(cursor.y), dim, 1.0)
            )
            var vcb = VideoCB(
                uvBounds: SIMD4<Float>(0, 0, 1, 1),
                rotSteps: vFrame.rotSteps,
                transferMode: vFrame.transferMode,
                isFullRange: vFrame.isFullRange,
                isP010: vFrame.isP010,
                texWidth: vFrame.texWidth,
                texHeight: vFrame.texHeight,
                activeWidth: vFrame.activeWidth,
                activeHeight: vFrame.activeHeight
            )
            enc.setRenderPipelineState(psoVideoCard)
            enc.setFragmentTexture(vFrame.yTexture, index: 0)
            enc.setFragmentTexture(vFrame.uvTexture, index: 1)
            enc.setVertexBytes(&ccb, length: MemoryLayout<CardCB>.stride, index: 0)
            enc.setFragmentBytes(&ccb, length: MemoryLayout<CardCB>.stride, index: 0)
            enc.setFragmentBytes(&vcb, length: MemoryLayout<VideoCB>.stride, index: 1)
            enc.drawPrimitives(type: .triangleStrip, vertexStart: 0, vertexCount: 4)
            return
        }

        var ccb = CardCB(
            viewportShadow: SIMD4<Float>(W, H, pad, shOffY),
            slotRect: SIMD4<Float>(sx, sy, sw, sh),
            cardParams: SIMD4<Float>(22.0 * mscale, alpha, headroom, mscale),
            flags: SIMD4<Float>(card.isP3 ? 1.0 : 0.0, 0.0, hdrActive ? 1.0 : 0.0, selT),
            accentHover: SIMD4<Float>(accF.x, accF.y, accF.z, hovT),
            cursorDim: SIMD4<Float>(Float(cursor.x), Float(cursor.y), dim, 1.0)
        )
        enc.setRenderPipelineState(card.isPreExpandedEDR ? psoCardEDR : psoCard)
        enc.setFragmentTexture(card.baseTexture, index: 0)
        enc.setFragmentTexture(card.gainTexture, index: 1)
        enc.setVertexBytes(&ccb, length: MemoryLayout<CardCB>.stride, index: 0)
        enc.setFragmentBytes(&ccb, length: MemoryLayout<CardCB>.stride, index: 0)
        enc.drawPrimitives(type: .triangleStrip, vertexStart: 0, vertexCount: 4)
    }

    // MARK: - Offscreen Verification Render -> CGImage (for verify_macos.sh)

    public func renderOffscreen(
        width: Int,
        height: Int,
        settings: AppSettings,
        backingScale: Float,
        selectedIdx: Int = 0
    ) -> CGImage? {
        let desc = MTLTextureDescriptor.texture2DDescriptor(pixelFormat: pixelFormat, width: width, height: height, mipmapped: false)
        desc.usage = [.renderTarget, .shaderRead]
        guard let rt = device.makeTexture(descriptor: desc),
              let cmd = commandQueue.makeCommandBuffer() else {
            return nil
        }
        render(
            targetTexture: rt,
            commandBuffer: cmd,
            settings: settings,
            backingScale: backingScale,
            selectedIdx: selectedIdx,
            hoveredCardIdx: nil,
            hoveredBtn: nil,
            pressedBtn: nil,
            cursorPhys: .zero,
            hasAudibleMedia: false,
            forceBlend: 1.0
        )
        cmd.commit()
        cmd.waitUntilCompleted()

        let cs = hdrActive
            ? (CGColorSpace(name: CGColorSpace.extendedLinearDisplayP3) ?? CGColorSpaceCreateDeviceRGB())
            : (CGColorSpace(name: CGColorSpace.sRGB) ?? CGColorSpaceCreateDeviceRGB())
        let ci = CIImage(mtlTexture: rt, options: [.colorSpace: cs])?
            .transformed(by: CGAffineTransform(scaleX: 1, y: -1).translatedBy(x: 0, y: -CGFloat(height)))
        guard let ci else { return nil }
        return ciContext.createCGImage(ci, from: CGRect(x: 0, y: 0, width: width, height: height))
    }
}
