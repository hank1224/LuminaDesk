import Testing
import Foundation
import CoreGraphics
@testable import LuminaDeskCore

@Test func testAlertHysteresis() {
    let st = AlertState(warning: 80, critical: 95, holdSeconds: 3, hysteresis: 5)
    #expect(st.update(value: 50, now: 0.0) == "normal")
    #expect(st.update(value: 85, now: 1.0) == "normal")
    #expect(st.update(value: 85, now: 4.1) == "warning")
    #expect(st.update(value: 77, now: 5.0) == "warning")
    #expect(st.update(value: 74, now: 6.0) == "normal")
    #expect(st.update(value: nil, now: 7.0) == "unknown")
}

@Test func testHDRToSDRCanonicalAnchors() {
    // docs/hdr-sdr-spec.md §3.3 reference anchors:
    // HLG [0.00, 0.38, 0.50, 0.75, 1.00] -> [0, 79, 106, 176, 248]
    #expect(ColorMath.tonemapHLGGrayToSRGB255(0.00) == 0)
    #expect(abs(ColorMath.tonemapHLGGrayToSRGB255(0.38) - 79) <= 10)
    #expect(abs(ColorMath.tonemapHLGGrayToSRGB255(0.50) - 106) <= 12)
    #expect(abs(ColorMath.tonemapHLGGrayToSRGB255(0.75) - 176) <= 16)
    #expect(ColorMath.tonemapHLGGrayToSRGB255(1.00) >= 238)

    // PQ [0, 18, 100, 203, 1000 nits] -> [0, 66, 138, 176, 248]
    #expect(ColorMath.tonemapPQNitsToSRGB255(0) == 0)
    #expect(abs(ColorMath.tonemapPQNitsToSRGB255(18) - 66) <= 12)
    #expect(abs(ColorMath.tonemapPQNitsToSRGB255(100) - 138) <= 12)
    #expect(abs(ColorMath.tonemapPQNitsToSRGB255(203) - 176) <= 14)
    #expect(ColorMath.tonemapPQNitsToSRGB255(1000) >= 238)
}

@Test func testDisplayP3MatrixRoundTrip() {
    let samples = [
        ColorMath.RGB(1.0, 0.0, 0.0),
        ColorMath.RGB(0.0, 1.0, 0.0),
        ColorMath.RGB(0.0, 0.0, 1.0),
        ColorMath.RGB(0.35, 0.62, 0.88),
    ]
    for c in samples {
        let p3 = ColorMath.bt709LinearToP3(c)
        let back = ColorMath.p3LinearToBT709(p3)
        #expect(abs(back.r - c.r) < 1e-4)
        #expect(abs(back.g - c.g) < 1e-4)
        #expect(abs(back.b - c.b) < 1e-4)
    }
}

@Test func testOutputAwareHDRBadgeContract() {
    // Only true when ALL 4 conditions hold (docs/hdr-sdr-spec.md §5)
    #expect(HDRBadgePolicy.shouldShowBadge(photoDisplayHDR: true, kind: "photo", isHDR: true, hasGainMap: true) == true)
    #expect(HDRBadgePolicy.shouldShowBadge(photoDisplayHDR: false, kind: "photo", isHDR: true, hasGainMap: true) == false)
    #expect(HDRBadgePolicy.shouldShowBadge(photoDisplayHDR: true, kind: "video", isHDR: true, hasGainMap: true) == false)
    #expect(HDRBadgePolicy.shouldShowBadge(photoDisplayHDR: true, kind: "photo", isHDR: false, hasGainMap: true) == false)
    #expect(HDRBadgePolicy.shouldShowBadge(photoDisplayHDR: true, kind: "photo", isHDR: true, hasGainMap: false) == false)
}

@Test func testLayoutGeometryAndGalleryOnly() {
    let primary = CollageSolver.computeLayoutGeometry(
        physicalWidth: 2560, physicalHeight: 1440, backingScale: 2.0,
        dockHeightPhys: 96, menuBarHeightPhys: 56, layoutMode: "hud_and_gallery"
    )
    #expect(primary.hudRect.width > 0)
    #expect(primary.galleryRect.minX > primary.hudRect.maxX)

    let galOnly = CollageSolver.computeLayoutGeometry(
        physicalWidth: 1920, physicalHeight: 1080, backingScale: 1.0,
        dockHeightPhys: 48, menuBarHeightPhys: 28, layoutMode: "gallery_only"
    )
    #expect(galOnly.hudRect == .zero)
    #expect(galOnly.galleryRect.minX == 44)
    #expect(galOnly.galleryRect.width == CGFloat(1920 - 88))
}

@Test func testCollageSolverOneThroughSix() {
    let rect = CGRect(x: 600, y: 80, width: 1800, height: 1200)
    for n in 1...6 {
        let ratios = (0..<n).map { $0 % 2 == 0 ? 0.75 : 1.33 }
        let (order, slots) = CollageSolver.solve(ratios: ratios, galleryRect: rect, gap: 16)
        #expect(order.count >= 1 && order.count <= n)
        #expect(order.count == slots.count)
        for s in slots {
            #expect(s.width >= 60 && s.height >= 60)
        }
    }
}

@Test func testSpatialGradientWCAGContrast() {
    func solidImage(r: UInt8, g: UInt8, b: UInt8, w: Int = 64, h: Int = 64) -> CGImage {
        var buf = [UInt8](repeating: 255, count: w * h * 4)
        for i in 0..<(w * h) {
            buf[i * 4] = r; buf[i * 4 + 1] = g; buf[i * 4 + 2] = b; buf[i * 4 + 3] = 255
        }
        let cs = CGColorSpace(name: CGColorSpace.sRGB)!
        let ctx = CGContext(data: &buf, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w * 4, space: cs, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
        return ctx.makeImage()!
    }
    let img1 = solidImage(r: 24, g: 60, b: 112)
    let img2 = solidImage(r: 190, g: 95, b: 65)
    let (grad, theme) = ColorMath.computeSpatialGradientAndTheme(
        images: [img1, img2],
        slotsPhys: [CGRect(x: 740, y: 120, width: 800, height: 1100), CGRect(x: 1560, y: 120, width: 800, height: 1100)],
        screenWidth: 2560, screenHeight: 1440,
        hudRect: CGRect(x: 60, y: 80, width: 480, height: 944),
        galleryRect: CGRect(x: 620, y: 80, width: 1880, height: 1200),
        layoutMode: "hud_and_gallery"
    )
    #expect(grad.anchors.count >= 2 && grad.anchors.count <= 8)
    #expect(theme.textContrast >= 4.5)
    #expect(theme.accentContrast >= 4.5)
}

@Test func testShuffleBagFairness() {
    let bag = ShuffleBag<Int>(maxRecent: 5)
    bag.updatePool([1, 2, 3, 4, 5, 6])
    var seen: Set<Int> = []
    for _ in 0..<6 {
        if let v = bag.next() { seen.insert(v) }
    }
    #expect(seen.count == 6)
}

@Test func testDarwinTelemetryLive() {
    let s = AppSettings()
    let col = DarwinCollector(settings: s)
    _ = col.sample(settings: s, writeToDisk: false)
    usleep(120_000)
    let st = col.sample(settings: s, writeToDisk: false)
    if let cpu = st.cpu {
        #expect(cpu >= 0 && cpu <= 100)
    }
    #expect((st.ram.total ?? 0) > 1_000_000_000)
    #expect((st.ram.percent ?? 0) > 0 && (st.ram.percent ?? 0) < 100)
    if let p = st.ram.pressureLevel {
        #expect([1, 2, 4].contains(p))
    }
    if let c = st.temperature.celsius {
        #expect(c > 5.0 && c < 120.0)
    }
    if let b = st.battery, b.present {
        #expect((b.percent ?? -1) >= 0 && (b.percent ?? 101) <= 100)
    }
}

@Test func testHUDRendererProducesImage() {
    let renderer = HudCanvasRenderer()
    let s = AppSettings()
    // Desktop Mac state (no battery)
    let desktopState = TelemetryState(
        cpu: 24,
        gpu: .init(percent: 18, vramUsed: 800_000_000, vramTotal: 17_179_869_184),
        ram: .init(used: 10_000_000_000, total: 17_179_869_184, percent: 58, pressureLevel: 1, swapUsed: 0, swapTotal: 0),
        temperature: .init(celsius: 49.0, label: "Nominal", source: "native_iohid"),
        battery: nil
    )
    let imgDesktop = renderer.renderImage(
        width: 480, height: 944, settings: s,
        state: desktopState, music: MusicState(), frame: nil
    )
    #expect(imgDesktop != nil && imgDesktop?.width == 480 && imgDesktop?.height == 944)

    // MacBook state (battery + live system watts + swap > 100 MiB)
    var macbookState = desktopState
    macbookState.ram.swapUsed = 1_500_000_000
    macbookState.battery = .init(present: true, percent: 75, charging: true, externalPower: true, healthPercent: 93, cycleCount: 134, systemWatts: 28.4)
    let imgBook = renderer.renderImage(
        width: 480, height: 944, settings: s,
        state: macbookState, music: MusicState(), frame: nil
    )
    #expect(imgBook != nil && imgBook?.width == 480 && imgBook?.height == 944)
}

@Test func testSettingsExampleDecoding() throws {
    if let repo = LuminaPaths.repoRoot() {
        let url = repo.appendingPathComponent("config/settings.example.json")
        let data = try Data(contentsOf: url)
        let decoded = try JSONDecoder().decode(AppSettings.self, from: data)
        #expect(decoded.photoFrame.countWeights.count == 6)
        #expect(decoded.photoFrame.boomerangEnabled == true)
        #expect(decoded.glass.style == "regular")
        #expect(decoded.glass.backend == "native")
        #expect(decoded.photoFrame.maxVideoDurationSeconds == 600)
        #expect(decoded.photoFrame.intervalSeconds == 600)
        #expect(decoded.photoFrame.preferLocalCloudAssets == false)
        #expect(decoded.photoFrame.icloudVideoMode == "stream")
        #expect(decoded.photoFrame.sdrCompatibilityMode == false)
        #expect(decoded.photoFrame.allowCardClicks == true)
    }
}

@Test func testVideoReplayPolicyAndButtonMode() {
    #expect(VideoPlaybackPolicy.shouldAutoLoop(isLocalAsset: true) == true)
    #expect(VideoPlaybackPolicy.shouldAutoLoop(isLocalAsset: false) == false)

    #expect(VideoPlaybackPolicy.rightButtonMode(streamEnded: true, hasAudibleMedia: false, videoMuted: true) == .replay)
    #expect(VideoPlaybackPolicy.rightButtonMode(streamEnded: true, hasAudibleMedia: true, videoMuted: false) == .replay)
    #expect(VideoPlaybackPolicy.rightButtonMode(streamEnded: false, hasAudibleMedia: true, videoMuted: true) == .soundOff)
    #expect(VideoPlaybackPolicy.rightButtonMode(streamEnded: false, hasAudibleMedia: true, videoMuted: false) == .soundOn)
    #expect(VideoPlaybackPolicy.rightButtonMode(streamEnded: false, hasAudibleMedia: false, videoMuted: true) == .disabled)
}

@Test func testShuffleBagThreadSafety() async {
    let bag = ShuffleBag<Int>(maxRecent: 10)
    bag.updatePool(Array(0..<100))
    await withTaskGroup(of: Int.self) { group in
        for t in 0..<8 {
            group.addTask {
                var count = 0
                for i in 0..<150 {
                    if i % 40 == 0 {
                        bag.updatePool(Array(0..<(90 + t)))
                    }
                    if bag.next() != nil { count += 1 }
                }
                return count
            }
        }
        var total = 0
        for await c in group { total += c }
        #expect(total == 8 * 150)
    }
}

@Test func testMediaQualityBadgeFourStatesAndProgress() {
    // 1. Photo full original
    #expect(MediaQualityBadgePolicy.badge(kind: "photo", mediaQuality: "original") == .init(text: "ORIGINAL", accent: false))
    // 2. Photo cached proxy (+ transient loading state)
    #expect(MediaQualityBadgePolicy.badge(kind: "photo", mediaQuality: "cached") == .init(text: "CACHED", accent: false))
    #expect(MediaQualityBadgePolicy.badge(kind: "photo", mediaQuality: "loading") == .init(text: "LOADING", accent: false))
    // 3. Video full original
    #expect(MediaQualityBadgePolicy.badge(kind: "video", mediaQuality: "original") == .init(text: "ORIGINAL", accent: false))
    // 4. Video iCloud stream (+ downloading original with progress)
    #expect(MediaQualityBadgePolicy.badge(kind: "video", mediaQuality: "stream") == .init(text: "STREAM", accent: true))
    #expect(MediaQualityBadgePolicy.badge(kind: "video", mediaQuality: "loading", downloadProgress: 45) == .init(text: "DL 45%", accent: true))
    #expect(MediaQualityBadgePolicy.badge(kind: "video", mediaQuality: "loading", downloadProgress: nil) == .init(text: "LOADING", accent: true))
    // Backward compatibility: omitted on Win/Linux frames
    #expect(MediaQualityBadgePolicy.badge(kind: "photo", mediaQuality: nil) == nil)
}

@Test func testDynamicRangePolicyMatrix() {
    // SDR display MUST always use .standard (even when sdrCompatibilityMode is false!)
    #expect(DynamicRangePolicy.level(sdrCompatibilityMode: false, displayHDRActive: false, totalCards: 1, isVideo: false, isOriginalQuality: true) == .standard)
    #expect(DynamicRangePolicy.level(sdrCompatibilityMode: false, displayHDRActive: false, totalCards: 1, isVideo: true, isOriginalQuality: true) == .standard)
    #expect(DynamicRangePolicy.level(sdrCompatibilityMode: false, displayHDRActive: false, totalCards: 2, isVideo: true, isOriginalQuality: false) == .standard)

    // Explicit SDR compatibility override always forces .standard
    #expect(DynamicRangePolicy.level(sdrCompatibilityMode: true, displayHDRActive: true, totalCards: 1, isVideo: false, isOriginalQuality: true) == .standard)
    #expect(DynamicRangePolicy.level(sdrCompatibilityMode: true, displayHDRActive: true, totalCards: 1, isVideo: true, isOriginalQuality: true) == .standard)

    // iCloud 720p streaming proxy videos ALWAYS use .standard even on HDR displays
    #expect(DynamicRangePolicy.level(sdrCompatibilityMode: false, displayHDRActive: true, totalCards: 1, isVideo: true, isOriginalQuality: false) == .standard)
    #expect(DynamicRangePolicy.level(sdrCompatibilityMode: false, displayHDRActive: true, totalCards: 3, isVideo: true, isOriginalQuality: false) == .standard)

    // Full-original photos & full-original videos on HDR displays: .high when solo, .constrainedHigh when multi-card
    #expect(DynamicRangePolicy.level(sdrCompatibilityMode: false, displayHDRActive: true, totalCards: 1, isVideo: false, isOriginalQuality: true) == .high)
    #expect(DynamicRangePolicy.level(sdrCompatibilityMode: false, displayHDRActive: true, totalCards: 2, isVideo: false, isOriginalQuality: true) == .constrainedHigh)
    #expect(DynamicRangePolicy.level(sdrCompatibilityMode: false, displayHDRActive: true, totalCards: 1, isVideo: true, isOriginalQuality: true) == .high)
    #expect(DynamicRangePolicy.level(sdrCompatibilityMode: false, displayHDRActive: true, totalCards: 2, isVideo: true, isOriginalQuality: true) == .constrainedHigh)
}

@Test func testFrameItemContractQualityOptionalCompatAndHudRender() throws {
    // Legacy Win/Linux JSON without media_quality or download_progress must still decode cleanly
    let legacyJSON = """
    {
      "kind": "photo",
      "slot_phys": [100, 100, 800, 600],
      "colorspace": "display_p3",
      "is_hdr": true,
      "source_is_hdr": true,
      "has_gainmap": true,
      "has_audio": false,
      "boomerang": false,
      "megapixels": "18 MP",
      "format": "HEIC"
    }
    """.data(using: .utf8)!
    let decoded = try JSONDecoder().decode(FrameItemContract.self, from: legacyJSON)
    #expect(decoded.mediaQuality == nil)
    #expect(decoded.downloadProgress == nil)

    // Render HUD with ORIGINAL + HDR photo and STREAM / DL video badges without crashing
    let renderer = HudCanvasRenderer()
    let s = AppSettings()
    let items: [FrameItemContract] = [
        FrameItemContract(
            kind: "photo", slotPhys: [0, 0, 800, 600], colorspace: "display_p3",
            isHDR: true, sourceIsHDR: true, hasGainMap: true,
            megapixels: "18 MP", format: "HEIC", device: "iPhone 17 Pro Max",
            mediaQuality: "original"
        ),
        FrameItemContract(
            kind: "video", slotPhys: [0, 0, 800, 600], colorspace: "srgb",
            isHDR: false, sourceIsHDR: true, hasGainMap: false, hasAudio: true,
            megapixels: "54.6s", format: "MOV", device: "iCloud 720p Stream (HDR→SDR)",
            mediaQuality: "stream"
        ),
        FrameItemContract(
            kind: "video", slotPhys: [0, 0, 800, 600], colorspace: "srgb",
            isHDR: false, sourceIsHDR: false, hasGainMap: false, hasAudio: true,
            megapixels: "24.0s", format: "MOV", device: "Downloading Original (iCloud)",
            mediaQuality: "loading", downloadProgress: 65
        ),
    ]
    let frame = FrameContract(
        monitor: "DISPLAY1", layoutMode: "hud_and_gallery",
        hudRect: [0, 0, 480, 944], galleryRect: [500, 0, 1400, 944],
        gradient: GradientSpec(darkMode: true, sigma: 0.36, hudRightNorm: 0.28, fadeEndNorm: 0.40, scrimMaxAlpha: 0.25, anchors: []),
        theme: ThemeSpec(), items: items
    )
    for idx in 0..<items.count {
        let img = renderer.renderImage(
            width: 480, height: 944, settings: s, state: nil, music: nil,
            frame: frame, selectedIdx: idx, photoDisplayHDR: true
        )
        #expect(img != nil && img?.width == 480 && img?.height == 944)
    }
}
