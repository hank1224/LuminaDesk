import Foundation
import AppKit
import Metal
import CoreImage
import ImageIO
import UniformTypeIdentifiers
import LuminaDeskCore

// MARK: - CLI Verification Mode (--verify)

@MainActor
func runVerify() -> Int32 {
    print("== LuminaDesk macOS GPU Verification ==")
    guard let device = MTLCreateSystemDefaultDevice() else {
        fputs("ERROR: MTLCreateSystemDefaultDevice() returned nil\n", stderr)
        return 1
    }
    print("Metal Device: \(device.name)")

    let settings = AppSettings.load()
    let lib = MediaLibrary()
    lib.refresh(settings: settings, forceDemo: true)
    print("Demo photos found: \(lib.photoEntries.count)")
    guard lib.photoEntries.count >= 3 else {
        fputs("ERROR: Expected >= 3 demo photos\n", stderr)
        return 2
    }

    let renderer: MetalRenderer
    do {
        renderer = try MetalRenderer(device: device, hdrActive: true, headroom: 1.6)
        print("Metal Shader Compilation: PASS (all 9 pipeline states compiled)")
    } catch {
        fputs("ERROR: MetalRenderer init failed: \(error)\n", stderr)
        return 3
    }

    let outDir = LuminaPaths.cacheDirectory()
    try? FileManager.default.createDirectory(at: outDir, withIntermediateDirectories: true)

    let collector = DarwinCollector(settings: settings)
    _ = collector.sample(settings: settings, writeToDisk: false)
    usleep(180_000)
    let state = collector.sample(settings: settings, writeToDisk: true)
    print("Telemetry state.json: CPU=\(state.cpu.map { String(format: "%.1f%%", $0) } ?? "--") RAM=\(state.ram.percent.map { String(format: "%.1f%%", $0) } ?? "--") GPU=\(state.gpu.percent.map { String(format: "%.1f%%", $0) } ?? "--") Net=\(state.network.interfaceName)")

    let hudRenderer = HudCanvasRenderer()
    let W = 1920, H = 1080
    let scale: CGFloat = 1.0
    let moods: [(String, String)] = [("red", "red_"), ("blue", "blue_"), ("green", "green_")]
    var okCount = 0

    for (moodName, prefix) in moods {
        let group = lib.photoEntries.filter { $0.id.contains(prefix) }
        var items: [LoadedMediaItem] = []
        for e in group {
            if case .fileURL(let url, false) = e,
               let data = try? Data(contentsOf: url),
               let it = lib.decodeImageData(data, entryID: e.id, formatHint: url.pathExtension.uppercased(), creationDate: nil, location: nil, maxDimension: 1200) {
                items.append(it)
            }
        }
        guard !items.isEmpty else { continue }
        let geom = CollageSolver.computeLayoutGeometry(
            physicalWidth: CGFloat(W),
            physicalHeight: CGFloat(H),
            backingScale: scale,
            dockHeightPhys: 48,
            menuBarHeightPhys: 28,
            layoutMode: "hud_and_gallery"
        )
        let (order, slots) = CollageSolver.solve(ratios: items.map(\.aspectRatio), galleryRect: geom.galleryRect, gap: 16)
        let ordered = order.map { items[$0] }
        let (grad, theme) = ColorMath.computeSpatialGradientAndTheme(
            images: ordered.map(\.srgbPreview),
            slotsPhys: slots,
            screenWidth: Double(W),
            screenHeight: Double(H),
            hudRect: geom.hudRect,
            galleryRect: geom.galleryRect,
            layoutMode: "hud_and_gallery"
        )
        let contractItems = zip(ordered, slots).map { $0.0.toContract(slotPhys: $0.1, displayLocation: nil) }
        let frame = FrameContract(
            monitor: "DISPLAY1",
            layoutMode: "hud_and_gallery",
            hudRect: [Int(geom.hudRect.minX), Int(geom.hudRect.minY), Int(geom.hudRect.width), Int(geom.hudRect.height)],
            galleryRect: [Int(geom.galleryRect.minX), Int(geom.galleryRect.minY), Int(geom.galleryRect.width), Int(geom.galleryRect.height)],
            gradient: grad,
            theme: theme,
            items: contractItems
        )
        try? LuminaPaths.atomicWriteJSON(frame, to: outDir.appendingPathComponent("frame_DISPLAY1.json"))

        renderer.applyFrame(frame: frame, items: ordered, slotsPhys: slots, screenW: W, screenH: H, crossfadeMs: 0, muted: true, immediate: true)
        if let hudCG = hudRenderer.renderImage(
            width: max(64, frame.hudRect[2]),
            height: max(64, frame.hudRect[3]),
            settings: settings,
            state: state,
            music: MusicState(status: "Paused", player: "Apple Music", title: "LuminaDesk Demo", artist: moodName.capitalized + " Mood", album: "macOS Metal EDR"),
            frame: frame,
            selectedIdx: 0,
            videoMuted: true,
            photoDisplayHDR: true,
            hasAudibleMedia: false
        ) {
            renderer.updateHUDTexture(hudCG)
        }
        if let outImg = renderer.renderOffscreen(width: W, height: H, settings: settings, backingScale: Float(scale), selectedIdx: 0) {
            let pngURL = outDir.appendingPathComponent("verify_\(moodName).png")
            if let dest = CGImageDestinationCreateWithURL(pngURL as CFURL, UTType.png.identifier as CFString, 1, nil) {
                CGImageDestinationAddImage(dest, outImg, nil)
                if CGImageDestinationFinalize(dest) {
                    print("Rendered \(moodName): \(pngURL.path) | accent=#\(theme.accent) textCR=\(theme.textContrast) accentCR=\(theme.accentContrast) cards=\(ordered.count)")
                    okCount += 1
                }
            }
        }
    }
    // Regression check: CoreImage -> MTLTexture EDR vertical orientation (must NOT flip upside down!)
    do {
        let topRed = CIImage(color: CIColor(red: 1.0, green: 0.0, blue: 0.0, alpha: 1.0))
            .cropped(to: CGRect(x: 0, y: 16, width: 32, height: 16)) // top half in CoreImage bottom-left coords
        let botBlue = CIImage(color: CIColor(red: 0.0, green: 0.0, blue: 1.0, alpha: 1.0))
            .cropped(to: CGRect(x: 0, y: 0, width: 32, height: 16))  // bottom half in CoreImage bottom-left coords
        let composite = topRed.composited(over: botBlue).cropped(to: CGRect(x: 0, y: 0, width: 32, height: 32))
        guard let edrTex = renderer.uploadCIImageEDR(composite) else {
            fputs("ERROR: uploadCIImageEDR returned nil\n", stderr)
            return 5
        }
        // Read back row 2 (top) and row 29 (bottom) as Float16 RGBA
        var topPx = [UInt16](repeating: 0, count: 4)
        var botPx = [UInt16](repeating: 0, count: 4)
        edrTex.getBytes(&topPx, bytesPerRow: 32 * 8, from: MTLRegionMake2D(16, 2, 1, 1), mipmapLevel: 0)
        edrTex.getBytes(&botPx, bytesPerRow: 32 * 8, from: MTLRegionMake2D(16, 29, 1, 1), mipmapLevel: 0)
        let topR = Float(Float16(bitPattern: topPx[0]))
        let topB = Float(Float16(bitPattern: topPx[2]))
        let botR = Float(Float16(bitPattern: botPx[0]))
        let botB = Float(Float16(bitPattern: botPx[2]))
        guard topR > 0.7 && topB < 0.2 && botB > 0.7 && botR < 0.2 else {
            fputs("ERROR: EDR texture orientation FAILED (top=[\(topR),\(topB)] bot=[\(botR),\(botB)])\n", stderr)
            return 6
        }
        print("EDR Orientation Check: PASS (top=red[\(String(format: "%.2f", topR))], bot=blue[\(String(format: "%.2f", botB))])")
    }

    if okCount != 3 {
        fputs("ERROR: Only rendered \(okCount)/3 moods\n", stderr)
        return 4
    }
    print("== VERIFICATION PASSED (3/3 moods) ==")
    return 0
}

// MARK: - Entry Point

let args = CommandLine.arguments
if args.contains("--verify") {
    let code = MainActor.assumeIsolated { runVerify() }
    exit(code)
}

let forceDemo = args.contains("--demo")
let openSettingsOnLaunch = args.contains("--open-settings")
var testVideoURL: URL?
if let idx = args.firstIndex(of: "--test-video"), idx + 1 < args.count {
    testVideoURL = URL(fileURLWithPath: args[idx + 1])
}
MainActor.assumeIsolated {
    let app = NSApplication.shared
    let delegate = AppDelegate(forceDemo: forceDemo, testVideoURL: testVideoURL, openSettingsOnLaunch: openSettingsOnLaunch)
    app.delegate = delegate
    app.run()
}
