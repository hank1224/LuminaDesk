import Foundation
import AppKit
import Metal
import QuartzCore
import CoreGraphics
import AVFoundation
import LuminaDeskCore

// MARK: - NSView backed by CAMetalLayer (EDR / SDR)

final class MetalDesktopView: NSView {
    let metalLayer = CAMetalLayer()

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        wantsLayer = true
        layer = metalLayer
        metalLayer.isOpaque = true
        metalLayer.framebufferOnly = true
        metalLayer.contentsGravity = .resize
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) not supported")
    }
}

// MARK: - Per-Monitor Desktop Surface

@MainActor
final class MonitorSurface {
    let monitorID: String
    var displayID: CGDirectDisplayID
    var layoutMode: String

    var window: NSWindow?
    var containerView: NSView?
    var metalView: MetalDesktopView?
    var photoWashView: NativePhotoWashView?
    var mediaWallView: NativeMediaWallView?
    var nativeGlassView: NativeGlassOverlayView?
    let interactionPanel = DesktopInteractionPanel()
    var renderer: MetalRenderer?

    var curFrame: FrameContract?
    var curItems: [LoadedMediaItem] = []
    var curPicks: [MediaEntry] = []
    var curSlots: [CGRect] = []
    var hasAudibleMedia: Bool = false
    var activeVideoID: String = ""
    var streamEnded: Bool = false
    var hoveredCardIdx: Int?
    var hoveredBtn: String?
    var pressedBtn: String?
    var hdrActive: Bool = false
    var headroom: Float = 1.0
    var lastDrawableSize: CGSize = .zero
    var lastHDRFlag: Bool?
    var loadingFrame: Bool = false
    var frameGeneration: Int = 0
    var lastFrameSwitch: Double = 0
    var crossfadeUntil: Double = 0
    var needsRedraw: Bool = true
    var covered: Bool = false
    var deferredItems: ([LoadedMediaItem], [MediaEntry])?
    var cloudVideoTask: Task<Void, Never>?

    var hasVideoCard: Bool {
        return curItems.contains { $0.kind == "video" }
    }

    init(monitorID: String, displayID: CGDirectDisplayID, layoutMode: String) {
        self.monitorID = monitorID
        self.displayID = displayID
        self.layoutMode = layoutMode
    }

    func screen() -> NSScreen? {
        return NSScreen.screens.first { s in
            let id = (s.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber)?.uint32Value ?? 0
            return id == displayID
        }
    }

    func teardown() {
        cloudVideoTask?.cancel()
        cloudVideoTask = nil
        mediaWallView?.clearAll()
        interactionPanel.close()
        window?.close()
        window = nil
        containerView = nil
        metalView = nil
        photoWashView = nil
        mediaWallView = nil
        nativeGlassView = nil
        renderer = nil
    }
}

// MARK: - Multi-Monitor Desktop Layer Host Controller (Windows-Parity Orchestration)

@MainActor
public final class DesktopHostController: NSObject {
    public private(set) var settings: AppSettings
    public private(set) var library = MediaLibrary()
    public private(set) var videoMuted: Bool = true
    public private(set) var userPaused: Bool = false
    public private(set) var activeSourceName: String = ""

    /// Unified cross-monitor selection focus (matches core/gpu_shell.py focused_mon / focused_idx)
    private var focusedMonitorID: String?
    private var focusedItemIdx: Int = 0
    private var globalActiveVideoID: String = ""

    public var hasAudibleMedia: Bool {
        return surfaces.contains { $0.hasAudibleMedia }
    }

    public var anyStreamEnded: Bool {
        return surfaces.contains { $0.streamEnded }
    }

    public var hdrActive: Bool {
        return surfaces.first?.hdrActive ?? false
    }

    public var headroom: Float {
        return surfaces.first?.headroom ?? 1.0
    }

    public var monitorIDs: [String] {
        return surfaces.map(\.monitorID)
    }

    public var monitorSummary: String {
        if surfaces.isEmpty { return "No display" }
        return surfaces.map { "\($0.monitorID)(\($0.layoutMode == "gallery_only" ? "Gallery" : "HUD"))" }.joined(separator: " + ")
    }

    public var onStatusChanged: (() -> Void)?

    private var surfaces: [MonitorSurface] = []
    private let collector: DarwinCollector
    private let musicMonitor = MusicMonitor()
    private let hudRenderer = HudCanvasRenderer()
    private let photoBag = ShuffleBag<MediaEntry>(maxRecent: 36)
    private let videoBag = ShuffleBag<MediaEntry>(maxRecent: 12)

    private var forceDemo: Bool
    private var testVideoURL: URL?
    private var latestState: TelemetryState?
    private var latestMusic: MusicState = MusicState()
    private var screenLocked = false
    private var lastTelemetrySample: Double = 0
    private var lastStateDiskWrite: Double = 0
    private var lastControlCheck: Double = 0
    private var lastCoverCheck: Double = 0
    private var renderTimer: Timer?
    private var observers: [NSObjectProtocol] = []

    private var useNativeGlass: Bool {
        return NativeGlassOverlayView.isSupported && settings.glass.backend.lowercased() != "metal"
    }

    public init(settings: AppSettings, forceDemo: Bool = false, testVideoURL: URL? = nil) {
        self.settings = settings
        self.forceDemo = forceDemo
        self.testVideoURL = testVideoURL
        self.collector = DarwinCollector(settings: settings)
        super.init()

        library.onLibraryChanged = { [weak self] in
            Task { @MainActor [weak self] in
                guard let self else { return }
                let preferLocal = self.settings.photoFrame.preferLocalCloudAssets
                self.photoBag.updatePool(self.library.preferredPhotoEntries(preferLocal: preferLocal))
                self.videoBag.updatePool(self.library.preferredVideoEntries(preferLocal: preferLocal))
            }
        }
    }

    public func start() {
        try? FileManager.default.createDirectory(at: LuminaPaths.controlDirectory(), withIntermediateDirectories: true)
        rebuildSurfaces()
        setupObservers()
        reloadLibraryAndFrame(immediate: true)
        startLoop()
    }

    public func stop() {
        renderTimer?.invalidate()
        renderTimer = nil
        for s in surfaces {
            s.teardown()
        }
        surfaces.removeAll()
        for o in observers {
            NotificationCenter.default.removeObserver(o)
            NSWorkspace.shared.notificationCenter.removeObserver(o)
            DistributedNotificationCenter.default().removeObserver(o)
        }
        observers.removeAll()
    }

    public func updateSettings(_ next: AppSettings, reloadMedia: Bool = false) {
        let sdrChanged = next.photoFrame.sdrCompatibilityMode != settings.photoFrame.sdrCompatibilityMode
        let glassBackendChanged = next.glass.backend != settings.glass.backend
        let glassStyleChanged = next.glass.style != settings.glass.style
        let cardClicksChanged = next.photoFrame.allowCardClicks != settings.photoFrame.allowCardClicks
        let monitorLayoutChanged = next.monitorModes != settings.monitorModes || next.syncGallery != settings.syncGallery
        let srcChanged = next.photoFrame.sourceMode != settings.photoFrame.sourceMode
            || next.photoFrame.sourceDir != settings.photoFrame.sourceDir
            || next.photoFrame.includeVideos != settings.photoFrame.includeVideos
            || next.photoFrame.maxVideoDurationSeconds != settings.photoFrame.maxVideoDurationSeconds
        let cloudQualityChanged = next.photoFrame.preferLocalCloudAssets != settings.photoFrame.preferLocalCloudAssets
            || next.photoFrame.icloudVideoMode != settings.photoFrame.icloudVideoMode
        self.settings = next
        collector.updateSettings(next)

        if monitorLayoutChanged {
            rebuildSurfaces()
            advanceAllFrames(immediate: true)
            onStatusChanged?()
            return
        }

        if sdrChanged {
            for s in surfaces {
                s.mediaWallView?.setSDRCompatibilityMode(next.photoFrame.sdrCompatibilityMode)
                configureMetalLayerAndRenderer(for: s, forceRebuild: true)
                if let f = s.curFrame, let w = s.metalView {
                    s.renderer?.applyFrame(
                        frame: f,
                        items: s.curItems,
                        slotsPhys: s.curSlots,
                        screenW: Int(w.metalLayer.drawableSize.width),
                        screenH: Int(w.metalLayer.drawableSize.height),
                        crossfadeMs: 0,
                        muted: videoMuted,
                        immediate: true
                    )
                }
            }
        }
        if glassBackendChanged || sdrChanged || glassStyleChanged || cardClicksChanged {
            for s in surfaces {
                s.renderer?.useNativeGlass = useNativeGlass
                // Always use Windows-parity 16-bit Metal Spatial RBF Gradient backdrop (no photo wash).
                s.photoWashView?.isHidden = true
                s.metalView?.isHidden = false
                if let f = s.curFrame, let w = s.metalView {
                    s.renderer?.applyFrame(
                        frame: f,
                        items: s.curItems,
                        slotsPhys: s.curSlots,
                        screenW: Int(w.metalLayer.drawableSize.width),
                        screenH: Int(w.metalLayer.drawableSize.height),
                        crossfadeMs: 0,
                        muted: videoMuted,
                        immediate: true
                    )
                }
                updateNativeGlassLayout(for: s)
                updateInteractionRegions(for: s)
                if useNativeGlass, let f = s.curFrame, let sc = s.screen() {
                    let gradImg = NativePhotoWashView.renderSpatialGradientSlice(
                        spec: f.gradient,
                        aspect: Double(sc.frame.width / max(1, sc.frame.height))
                    )
                    s.interactionPanel.updateGlassBackdrop(gradImg)
                }
                s.needsRedraw = true
            }
        }
        if reloadMedia || srcChanged {
            reloadLibraryAndFrame(immediate: false)
        } else if cloudQualityChanged {
            advanceAllFrames(immediate: false)
        } else {
            refreshAllHUDs()
        }
        onStatusChanged?()
    }

    public func nextPhoto(monitorID: String? = nil) {
        if let mid = monitorID, let s = surfaces.first(where: { $0.monitorID == mid }) {
            advanceFrame(for: s, immediate: false, broadcastToOthers: false)
        } else {
            advanceAllFrames(immediate: false)
        }
    }

    public func togglePause() {
        userPaused.toggle()
        syncPlaybackPauseState()
        onStatusChanged?()
    }

    public func toggleAudioOrReplay() {
        // User UX: if a cloud streaming video ended on poster, this button replays it!
        if anyStreamEnded {
            replayEndedStream()
            return
        }
        guard hasAudibleMedia else { return }
        videoMuted.toggle()
        for s in surfaces {
            s.mediaWallView?.setMuted(videoMuted)
            s.renderer?.setVideosMuted(videoMuted)
        }
        refreshAllHUDs()
        onStatusChanged?()
    }

    public func replayEndedStream() {
        var replayed = false
        for s in surfaces where s.streamEnded {
            if s.mediaWallView?.replayEndedStream(muted: videoMuted) == true {
                s.streamEnded = false
                replayed = true
            }
        }
        if replayed {
            refreshAllHUDs()
            onStatusChanged?()
        }
    }

    public func reloadLibraryAndFrame(immediate: Bool) {
        let t0 = ProcessInfo.processInfo.systemUptime
        library.refresh(settings: settings, forceDemo: forceDemo)
        let scanMs = (ProcessInfo.processInfo.systemUptime - t0) * 1000.0
        let preferLocal = settings.photoFrame.preferLocalCloudAssets
        photoBag.updatePool(library.preferredPhotoEntries(preferLocal: preferLocal))
        videoBag.updatePool(library.preferredVideoEntries(preferLocal: preferLocal))
        activeSourceName = library.activeSource.rawValue
        logLine("Library ready in \(String(format: "%.1f", scanMs))ms: \(library.photoEntries.count) photos, \(library.videoEntries.count) videos (skipped \(library.skippedLongVideoCount) > \(Int(settings.photoFrame.maxVideoDurationSeconds))s), monitors=\(monitorSummary)")
        onStatusChanged?()
        advanceAllFrames(immediate: immediate)
    }

    // MARK: - Multi-Monitor Discovery & Setup

    private func sortedScreensWithIDs() -> [(monitorID: String, displayID: CGDirectDisplayID, screen: NSScreen)] {
        let ordered = NSScreen.screens.sorted { a, b in
            let aMain = (a.frame.origin == .zero)
            let bMain = (b.frame.origin == .zero)
            if aMain != bMain { return aMain }
            if a.frame.minX != b.frame.minX { return a.frame.minX < b.frame.minX }
            return a.frame.minY < b.frame.minY
        }
        return ordered.enumerated().map { idx, screen in
            let id = (screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber)?.uint32Value ?? UInt32(idx + 1)
            return ("DISPLAY\(idx + 1)", id, screen)
        }
    }

    private func defaultLayoutMode(for monitorID: String) -> String {
        if let explicit = settings.monitorModes[monitorID] {
            return explicit
        }
        return (monitorID == "DISPLAY1") ? "hud_and_gallery" : "gallery_only"
    }

    private func defaultFocusMonitor() -> String? {
        return surfaces.first(where: { $0.layoutMode != "gallery_only" })?.monitorID ?? surfaces.first?.monitorID
    }

    private func rebuildSurfaces() {
        for s in surfaces {
            s.teardown()
        }
        surfaces.removeAll()

        for entry in sortedScreensWithIDs() {
            let mode = defaultLayoutMode(for: entry.monitorID)
            if mode == "off" { continue }
            let surface = MonitorSurface(monitorID: entry.monitorID, displayID: entry.displayID, layoutMode: mode)
            setupWindow(for: surface, on: entry.screen)
            setupInteractionPanel(for: surface, on: entry.screen)
            surfaces.append(surface)
        }
        if focusedMonitorID == nil || !surfaces.contains(where: { $0.monitorID == focusedMonitorID }) {
            focusedMonitorID = defaultFocusMonitor()
            focusedItemIdx = 0
        }
    }

    private func setupWindow(for surface: MonitorSurface, on screen: NSScreen) {
        let frame = screen.frame
        let win = NSWindow(
            contentRect: frame,
            styleMask: [.borderless],
            backing: .buffered,
            defer: false,
            screen: nil
        )
        win.setFrame(frame, display: false)
        win.level = NSWindow.Level(Int(CGWindowLevelForKey(.desktopWindow)) + 1)
        win.collectionBehavior = [.canJoinAllSpaces, .stationary, .ignoresCycle, .fullScreenAuxiliary]
        win.isOpaque = true
        win.backgroundColor = .black
        win.hasShadow = false
        win.ignoresMouseEvents = true
        win.isReleasedWhenClosed = false

        let container = NSView(frame: NSRect(origin: .zero, size: frame.size))
        container.autoresizingMask = [.width, .height]

        let view = MetalDesktopView(frame: NSRect(origin: .zero, size: frame.size))
        view.autoresizingMask = [.width, .height]
        view.isHidden = false
        container.addSubview(view)

        let wash = NativePhotoWashView(frame: NSRect(origin: .zero, size: frame.size))
        wash.autoresizingMask = [.width, .height]
        wash.isHidden = true
        container.addSubview(wash)

        let wall = NativeMediaWallView(frame: NSRect(origin: .zero, size: frame.size))
        wall.autoresizingMask = [.width, .height]
        wall.onStreamEnded = { [weak self, weak surface] itemID in
            guard let self, let surface, surface.activeVideoID == itemID else { return }
            surface.streamEnded = true
            self.refreshAllHUDs()
            self.onStatusChanged?()
        }
        container.addSubview(wall)

        let glassOverlay = NativeGlassOverlayView(frame: NSRect(origin: .zero, size: frame.size))
        glassOverlay.autoresizingMask = [.width, .height]
        container.addSubview(glassOverlay)

        win.contentView = container
        win.appearance = NSAppearance(named: .darkAqua)
        surface.window = win
        surface.containerView = container
        surface.metalView = view
        surface.photoWashView = wash
        surface.mediaWallView = wall
        surface.nativeGlassView = glassOverlay

        configureMetalLayerAndRenderer(for: surface, forceRebuild: true)
        win.orderFront(nil)
    }

    private func configureMetalLayerAndRenderer(for surface: MonitorSurface, forceRebuild: Bool = false) {
        guard let screen = surface.screen(), let view = surface.metalView else { return }
        let scale = max(1.0, screen.backingScaleFactor)
        let targetSize = CGSize(
            width: round(screen.frame.width * scale),
            height: round(screen.frame.height * scale)
        )
        let maxEDR = Float(max(1.0, screen.maximumExtendedDynamicRangeColorComponentValue))
        let enableHDR = !settings.photoFrame.sdrCompatibilityMode && (maxEDR > 1.05 || settings.photoFrame.hdrOutput.lowercased() == "on")

        if !forceRebuild,
           let existing = surface.renderer,
           targetSize == surface.lastDrawableSize,
           surface.lastHDRFlag == enableHDR {
            surface.mediaWallView?.setDisplayHDRActive(enableHDR)
            let delta = abs(maxEDR - surface.headroom)
            surface.headroom = enableHDR ? max(1.0, maxEDR) : 1.0
            existing.updateHeadroom(surface.headroom)
            if delta > 0.01 { surface.needsRedraw = true }
            return
        }

        surface.containerView?.frame = NSRect(origin: .zero, size: screen.frame.size)
        view.frame = NSRect(origin: .zero, size: screen.frame.size)
        surface.photoWashView?.frame = NSRect(origin: .zero, size: screen.frame.size)
        surface.mediaWallView?.frame = NSRect(origin: .zero, size: screen.frame.size)
        surface.nativeGlassView?.frame = NSRect(origin: .zero, size: screen.frame.size)
        view.metalLayer.frame = view.bounds
        view.metalLayer.contentsScale = scale
        view.metalLayer.drawableSize = targetSize

        guard let device = MTLCreateSystemDefaultDevice() else { return }
        view.metalLayer.device = device

        surface.hdrActive = enableHDR
        surface.headroom = enableHDR ? max(1.0, maxEDR) : 1.0
        surface.lastDrawableSize = targetSize
        surface.lastHDRFlag = enableHDR
        surface.mediaWallView?.setDisplayHDRActive(enableHDR)

        view.metalLayer.wantsExtendedDynamicRangeContent = enableHDR
        view.metalLayer.pixelFormat = enableHDR ? .rgba16Float : .bgra8Unorm
        if enableHDR, let cs = CGColorSpace(name: CGColorSpace.extendedLinearDisplayP3) {
            view.metalLayer.colorspace = cs
        } else if let cs = CGColorSpace(name: CGColorSpace.sRGB) {
            view.metalLayer.colorspace = cs
        }

        do {
            let r = try MetalRenderer(device: device, hdrActive: enableHDR, headroom: surface.headroom)
            r.useNativeGlass = useNativeGlass
            r.useNativeMediaWall = true
            surface.renderer = r
            logLine("\(surface.monitorID) (\(screen.localizedName)) ready: mode=\(surface.layoutMode), EDR=\(enableHDR), headroom=\(String(format: "%.2f", surface.headroom))x, drawable=\(Int(targetSize.width))x\(Int(targetSize.height)), scale=\(scale), glass=\(useNativeGlass ? "native" : "metal")")
        } catch {
            logLine("ERROR: \(surface.monitorID) MetalRenderer init failed: \(error.localizedDescription)")
        }
    }

    private func setupObservers() {
        observers.append(NotificationCenter.default.addObserver(
            forName: NSApplication.didChangeScreenParametersNotification,
            object: nil, queue: .main
        ) { [weak self] _ in
            Task { @MainActor [weak self] in
                guard let self else { return }
                let desired = self.sortedScreensWithIDs().filter { self.defaultLayoutMode(for: $0.monitorID) != "off" }
                let currentIDs = self.surfaces.map(\.displayID)
                let desiredIDs = desired.map(\.displayID)
                if currentIDs != desiredIDs {
                    self.rebuildSurfaces()
                    self.advanceAllFrames(immediate: true)
                    self.onStatusChanged?()
                    return
                }
                for s in self.surfaces {
                    guard let win = s.window, let screen = s.screen() else { continue }
                    let oldSize = s.lastDrawableSize
                    let oldHDR = s.lastHDRFlag
                    let scale = max(1.0, screen.backingScaleFactor)
                    let newSize = CGSize(width: round(screen.frame.width * scale), height: round(screen.frame.height * scale))
                    win.setFrame(screen.frame, display: true)
                    s.interactionPanel.attach(to: screen)
                    self.configureMetalLayerAndRenderer(for: s, forceRebuild: false)
                    if newSize != oldSize || s.lastHDRFlag != oldHDR {
                        self.advanceFrame(for: s, immediate: true)
                    } else {
                        self.updateInteractionRegions(for: s)
                    }
                }
            }
        })

        let ws = NSWorkspace.shared.notificationCenter
        observers.append(ws.addObserver(forName: NSWorkspace.screensDidSleepNotification, object: nil, queue: .main) { [weak self] _ in
            Task { @MainActor [weak self] in self?.setScreenLocked(true) }
        })
        observers.append(ws.addObserver(forName: NSWorkspace.screensDidWakeNotification, object: nil, queue: .main) { [weak self] _ in
            Task { @MainActor [weak self] in self?.setScreenLocked(false) }
        })

        let dnc = DistributedNotificationCenter.default()
        observers.append(dnc.addObserver(forName: NSNotification.Name("com.apple.screenIsLocked"), object: nil, queue: .main) { [weak self] _ in
            Task { @MainActor [weak self] in self?.setScreenLocked(true) }
        })
        observers.append(dnc.addObserver(forName: NSNotification.Name("com.apple.screenIsUnlocked"), object: nil, queue: .main) { [weak self] _ in
            Task { @MainActor [weak self] in self?.setScreenLocked(false) }
        })
    }

    private func setScreenLocked(_ locked: Bool) {
        screenLocked = locked
        syncPlaybackPauseState()
    }

    private func syncPlaybackPauseState() {
        for s in surfaces {
            let paused = screenLocked || userPaused || s.covered
            s.mediaWallView?.setPaused(paused)
            s.renderer?.setVideosPaused(paused)
            if !paused { s.needsRedraw = true }
        }
    }

    // MARK: - Single-Video Exclusivity & Per-Monitor Cover Auto-Pause

    private func enforceSingleVideoPlayer() {
        let withVideo = surfaces.filter { $0.hasVideoCard }
        guard withVideo.count > 1 else { return }
        let keeper = withVideo.first(where: { $0.monitorID == focusedMonitorID })
            ?? withVideo.first(where: { !$0.covered })
            ?? withVideo.first!
        for s in withVideo where s.monitorID != keeper.monitorID {
            s.mediaWallView?.stopAllVideoPlayers()
            s.hasAudibleMedia = false
            s.activeVideoID = ""
            s.streamEnded = false
        }
    }

    private func checkMonitorCoverage() {
        let opts: CGWindowListOption = [.optionOnScreenOnly, .excludeDesktopElements]
        guard let list = CGWindowListCopyWindowInfo(opts, kCGNullWindowID) as? [[String: Any]] else { return }

        // Collect normal-layer (layer == 0) opaque app windows (excludes LuminaDesk, Finder desktop, menubar, dock)
        var normalRects: [CGRect] = []
        for w in list {
            let layer = (w[kCGWindowLayer as String] as? NSNumber)?.intValue ?? 0
            guard layer == 0 else { continue }
            let alpha = (w[kCGWindowAlpha as String] as? NSNumber)?.doubleValue ?? 1.0
            guard alpha > 0.85 else { continue }
            let owner = w[kCGWindowOwnerName as String] as? String ?? ""
            if owner.contains("LuminaDesk") || owner == "Window Server" || owner == "Dock" { continue }
            guard let b = w[kCGWindowBounds as String] as? [String: Any],
                  let x = (b["X"] as? NSNumber)?.doubleValue,
                  let y = (b["Y"] as? NSNumber)?.doubleValue,
                  let rw = (b["Width"] as? NSNumber)?.doubleValue,
                  let rh = (b["Height"] as? NSNumber)?.doubleValue,
                  rw > 200 && rh > 200 else { continue }
            normalRects.append(CGRect(x: x, y: y, width: rw, height: rh))
        }

        let mainH = NSScreen.screens.first(where: { $0.frame.origin == .zero })?.frame.height ?? 982
        var changed = false
        for s in surfaces {
            guard let screen = s.screen() else { continue }
            // Convert AppKit bottom-left screen frame to Quartz top-left global coords
            let qRect = CGRect(
                x: screen.frame.minX,
                y: mainH - screen.frame.maxY,
                width: screen.frame.width,
                height: screen.frame.height
            )
            let screenArea = max(1.0, qRect.width * qRect.height)
            let isCovered = normalRects.contains { r in
                let inter = r.intersection(qRect)
                if inter.isNull { return false }
                return (inter.width * inter.height) >= screenArea * 0.90
            }
            if isCovered != s.covered {
                s.covered = isCovered
                changed = true
                if !isCovered, let (dItems, dPicks) = s.deferredItems {
                    s.deferredItems = nil
                    applyLoadedItems(
                        dItems,
                        picks: dPicks,
                        to: s,
                        screenSizeLogical: screen.frame.size,
                        drawableW: Int(s.metalView?.metalLayer.drawableSize.width ?? screen.frame.width),
                        drawableH: Int(s.metalView?.metalLayer.drawableSize.height ?? screen.frame.height),
                        scale: max(1.0, screen.backingScaleFactor),
                        dockH: max(0, screen.visibleFrame.minY - screen.frame.minY) * max(1.0, screen.backingScaleFactor),
                        menuH: max(0, screen.frame.maxY - screen.visibleFrame.maxY) * max(1.0, screen.backingScaleFactor),
                        immediate: false
                    )
                }
            }
        }
        if changed {
            syncPlaybackPauseState()
        }
    }

    // MARK: - Interactive Glass Cards & Card Hit Panels (Above Finder Layer)

    private func setupInteractionPanel(for surface: MonitorSurface, on screen: NSScreen) {
        surface.interactionPanel.attach(to: screen)
        surface.interactionPanel.onHoverChanged = { [weak self, weak surface] id in
            guard let self, let surface else { return }
            if let id, id.hasPrefix("card_"), let idx = Int(id.dropFirst(5)) {
                surface.hoveredCardIdx = idx
                surface.hoveredBtn = nil
            } else {
                surface.hoveredCardIdx = nil
                surface.hoveredBtn = id
            }
            let sel = (surface.monitorID == self.focusedMonitorID) ? self.focusedItemIdx : -1
            surface.mediaWallView?.updateSelection(selectedIdx: sel, hoveredCardIdx: surface.hoveredCardIdx)
            if !self.useNativeGlass { surface.needsRedraw = true }
        }
        surface.interactionPanel.onPressChanged = { [weak self, weak surface] id in
            guard let self, let surface else { return }
            surface.pressedBtn = (id == "btn_next" || id == "btn_audio") ? id : nil
            if !self.useNativeGlass { surface.needsRedraw = true }
        }
        surface.interactionPanel.onAction = { [weak self, weak surface] id in
            guard let self, let surface else { return }
            if id == "btn_next" {
                self.nextPhoto()
            } else if id == "btn_audio" {
                self.toggleAudioOrReplay()
            } else if id.hasPrefix("card_"), let idx = Int(id.dropFirst(5)), idx < surface.curItems.count {
                self.selectCard(monitorID: surface.monitorID, index: idx)
            }
        }
    }

    public func selectCard(monitorID: String, index: Int) {
        guard let target = surfaces.first(where: { $0.monitorID == monitorID }),
              index >= 0, index < target.curItems.count else { return }
        if focusedMonitorID == monitorID && focusedItemIdx == index { return }
        focusedMonitorID = monitorID
        focusedItemIdx = index
        for s in surfaces {
            let sel = (s.monitorID == focusedMonitorID) ? focusedItemIdx : -1
            s.mediaWallView?.updateSelection(selectedIdx: sel, hoveredCardIdx: s.hoveredCardIdx)
            if !useNativeGlass { s.needsRedraw = true }
        }
        refreshAllHUDs()
    }

    private func updateInteractionRegions(for surface: MonitorSurface) {
        guard let screen = surface.screen(), let f = surface.curFrame else { return }
        let hudR = (f.layoutMode != "gallery_only" && f.hudRect.count >= 4)
            ? CGRect(x: f.hudRect[0], y: f.hudRect[1], width: f.hudRect[2], height: f.hudRect[3])
            : .zero
        surface.interactionPanel.updateRegions(
            hudRectPhys: hudR,
            cardSlotsPhys: surface.curSlots,
            screenSizeLogical: screen.frame.size,
            backingScale: max(1.0, screen.backingScaleFactor),
            includeCards: settings.photoFrame.allowCardClicks,
            useNativeGlass: useNativeGlass,
            settings: settings,
            theme: f.theme,
            alerts: latestState?.alerts,
            videoMuted: videoMuted,
            hasAudibleMedia: hasAudibleMedia,
            streamEnded: anyStreamEnded
        )
    }

    private func updateNativeGlassLayout(for surface: MonitorSurface) {
        guard let screen = surface.screen(), let f = surface.curFrame else {
            surface.nativeGlassView?.isHidden = true
            return
        }
        let hudR = (f.layoutMode != "gallery_only" && f.hudRect.count >= 4)
            ? CGRect(x: f.hudRect[0], y: f.hudRect[1], width: f.hudRect[2], height: f.hudRect[3])
            : .zero
        surface.nativeGlassView?.updateLayout(
            hudRectPhys: hudR,
            screenSizeLogical: screen.frame.size,
            backingScale: max(1.0, screen.backingScaleFactor),
            visible: useNativeGlass && hudR.width > 0
        )
    }

    // MARK: - Frame Generation (Independent or Synced, Single Video Across All Displays)

    private func advanceAllFrames(immediate: Bool) {
        if settings.syncGallery, let primary = surfaces.first {
            advanceFrame(for: primary, immediate: immediate, broadcastToOthers: true)
        } else {
            for s in surfaces {
                advanceFrame(for: s, immediate: immediate, broadcastToOthers: false)
            }
        }
    }

    private func advanceFrame(for surface: MonitorSurface, immediate: Bool, broadcastToOthers: Bool = false) {
        guard !surface.loadingFrame, let screen = surface.screen(), let view = surface.metalView else { return }
        surface.loadingFrame = true
        let settingsSnap = settings
        let w = Int(view.metalLayer.drawableSize.width)
        let h = Int(view.metalLayer.drawableSize.height)
        let scale = max(1.0, screen.backingScaleFactor)
        let dockH = max(0, screen.visibleFrame.minY - screen.frame.minY) * scale
        let menuH = max(0, screen.frame.maxY - screen.visibleFrame.maxY) * scale
        let monitorID = surface.monitorID
        let lib = self.library
        let pBag = self.photoBag
        let vBag = self.videoBag
        let hasVideos = !lib.videoEntries.isEmpty
        // Cross-monitor single video rule: don't roll a video if another monitor already displays one!
        let otherHasVideo = !broadcastToOthers && surfaces.contains { $0.monitorID != monitorID && $0.hasVideoCard }
        let allowVideo = settingsSnap.photoFrame.includeVideos && hasVideos && !otherHasVideo
        let injectedVideo = (monitorID == "DISPLAY1") ? self.testVideoURL : nil
        let screenLogicalSize = screen.frame.size

        Task.detached(priority: .userInitiated) { [weak self, weak surface] in
            guard let self, let surface else { return }
            let wantCount = injectedVideo != nil ? 2 : CollageSolver.pickCardCount(weights: settingsSnap.photoFrame.countWeights)
            let pickVideo = allowVideo && Double.random(in: 0..<1) < settingsSnap.photoFrame.videoProbability

            var picks: [MediaEntry] = []
            var used: Set<MediaEntry> = []
            if let tv = injectedVideo {
                picks.append(.fileURL(url: tv, isVideo: true))
            } else if pickVideo, let ve = vBag.next() {
                picks.append(ve)
                used.insert(ve)
            }
            let targetPhotos = max(0, wantCount - picks.count)
            for _ in 0..<(targetPhotos * 3) {
                if picks.count >= wantCount { break }
                guard let pe = pBag.next(excluding: used) else { break }
                picks.append(pe)
                used.insert(pe)
            }
            if picks.isEmpty, let fallback = pBag.next() {
                picks.append(fallback)
            }

            let maxProxyDim = (wantCount == 1)
                ? min(2600, max(1600, max(w, h)))
                : min(2200, max(1200, max(w, h) * 3 / 4))
            var loaded: [LoadedMediaItem] = []
            var seenHashes: [UInt64] = []
            for entry in picks {
                if let item = await lib.loadItem(entry, maxDimension: CGFloat(maxProxyDim), settings: settingsSnap) {
                    if seenHashes.contains(where: { ColorMath.hammingDistance($0, item.dHash) <= 6 }) {
                        continue
                    }
                    seenHashes.append(item.dHash)
                    loaded.append(item)
                }
                if loaded.count >= wantCount { break }
            }
            if loaded.isEmpty {
                await MainActor.run { surface.loadingFrame = false }
                return
            }

            let picksSnapshot = picks
            await MainActor.run {
                if surface.covered && !immediate {
                    surface.deferredItems = (loaded, picksSnapshot)
                    surface.loadingFrame = false
                } else {
                    self.applyLoadedItems(
                        loaded,
                        picks: picksSnapshot,
                        to: surface,
                        screenSizeLogical: screenLogicalSize,
                        drawableW: w,
                        drawableH: h,
                        scale: scale,
                        dockH: dockH,
                        menuH: menuH,
                        immediate: immediate,
                        allowVideoPlayback: true
                    )
                }
                if broadcastToOthers {
                    for other in self.surfaces where other.monitorID != monitorID {
                        guard let os = other.screen(), let ov = other.metalView else { continue }
                        let oScale = max(1.0, os.backingScaleFactor)
                        // In sync mode, keep live video playback strictly on primary monitor (other shows crisp poster!)
                        self.applyLoadedItems(
                            loaded,
                            picks: picksSnapshot,
                            to: other,
                            screenSizeLogical: os.frame.size,
                            drawableW: Int(ov.metalLayer.drawableSize.width),
                            drawableH: Int(ov.metalLayer.drawableSize.height),
                            scale: oScale,
                            dockH: max(0, os.visibleFrame.minY - os.frame.minY) * oScale,
                            menuH: max(0, os.frame.maxY - os.visibleFrame.maxY) * oScale,
                            immediate: immediate,
                            allowVideoPlayback: false
                        )
                    }
                }
            }
        }
    }

    private func applyLoadedItems(
        _ loaded: [LoadedMediaItem],
        picks: [MediaEntry],
        to surface: MonitorSurface,
        screenSizeLogical: CGSize,
        drawableW: Int,
        drawableH: Int,
        scale: CGFloat,
        dockH: CGFloat,
        menuH: CGFloat,
        immediate: Bool,
        allowVideoPlayback: Bool = true
    ) {
        let settingsSnap = self.settings
        let mode = surface.layoutMode
        let monitorID = surface.monitorID
        let lib = self.library
        let lang = settingsSnap.photoFrame.geocodeLanguage

        let geom = CollageSolver.computeLayoutGeometry(
            physicalWidth: CGFloat(drawableW),
            physicalHeight: CGFloat(drawableH),
            backingScale: scale,
            dockHeightPhys: dockH,
            menuBarHeightPhys: menuH,
            gapXLogical: CGFloat(settingsSnap.display.gapX),
            layoutMode: mode
        )
        let gap = round(16.0 * scale)
        let (order, slots) = CollageSolver.solve(
            ratios: loaded.map(\.aspectRatio),
            galleryRect: geom.galleryRect,
            gap: gap
        )
        let orderedItems = order.map { loaded[$0] }
        let (grad, theme) = ColorMath.computeSpatialGradientAndTheme(
            images: orderedItems.map(\.srgbPreview),
            slotsPhys: slots,
            screenWidth: Double(drawableW),
            screenHeight: Double(drawableH),
            hudRect: geom.hudRect,
            galleryRect: geom.galleryRect,
            layoutMode: mode,
            fallbackAccentHex: settingsSnap.theme.accent
        )

        let contractItems = zip(orderedItems, slots).map { item, slot in
            item.toContract(slotPhys: slot, displayLocation: nil)
        }
        let frame = FrameContract(
            monitor: monitorID,
            layoutMode: mode,
            hudRect: [Int(geom.hudRect.minX), Int(geom.hudRect.minY), Int(geom.hudRect.width), Int(geom.hudRect.height)],
            galleryRect: [Int(geom.galleryRect.minX), Int(geom.galleryRect.minY), Int(geom.galleryRect.width), Int(geom.galleryRect.height)],
            gradient: grad,
            theme: theme,
            items: contractItems
        )
        try? LuminaPaths.atomicWriteJSON(frame, to: LuminaPaths.cacheDirectory().appendingPathComponent("frame_\(monitorID).json"))

        surface.cloudVideoTask?.cancel()
        surface.cloudVideoTask = nil
        surface.frameGeneration += 1
        let gen = surface.frameGeneration
        surface.curFrame = frame
        surface.curItems = orderedItems
        surface.curPicks = picks
        surface.curSlots = slots

        let newVidItem = allowVideoPlayback ? orderedItems.first(where: { $0.kind == "video" }) : nil
        let newVidID = newVidItem?.id ?? ""
        if newVidID != surface.activeVideoID {
            surface.streamEnded = false
            surface.activeVideoID = newVidID
            if !newVidID.isEmpty && newVidID != globalActiveVideoID {
                // Switching to a new video -> always reset to muted cleanly (matches Windows!)
                globalActiveVideoID = newVidID
                videoMuted = true
            }
        }
        surface.hasAudibleMedia = allowVideoPlayback && orderedItems.contains { $0.kind == "video" && $0.hasAudio && !$0.boomerang }

        if focusedMonitorID == monitorID {
            focusedItemIdx = 0
        }
        let selIdx = (focusedMonitorID == monitorID) ? focusedItemIdx : -1

        surface.renderer?.useNativeGlass = useNativeGlass
        surface.renderer?.useNativeMediaWall = true
        // Always use Windows-parity 16-bit Metal Spatial RBF Gradient backdrop (no photo wash).
        surface.metalView?.isHidden = false
        surface.photoWashView?.isHidden = true
        let darkMode = (frame.theme.mode.lowercased()) != "light"
        surface.window?.appearance = NSAppearance(named: darkMode ? .darkAqua : .aqua)
        surface.renderer?.applyFrame(
            frame: frame,
            items: orderedItems,
            slotsPhys: slots,
            screenW: drawableW,
            screenH: drawableH,
            crossfadeMs: settingsSnap.photoFrame.crossfadeMs,
            muted: videoMuted,
            immediate: immediate
        )
        surface.mediaWallView?.applyFrame(
            items: orderedItems,
            slotsPhys: slots,
            screenSizeLogical: screenSizeLogical,
            backingScale: scale,
            accentHex: frame.theme.accent,
            sdrCompatibilityMode: settingsSnap.photoFrame.sdrCompatibilityMode,
            displayHDRActive: surface.hdrActive,
            muted: videoMuted,
            crossfadeMs: settingsSnap.photoFrame.crossfadeMs,
            immediate: immediate,
            selectedIdx: selIdx,
            allowVideoPlayback: allowVideoPlayback
        )
        if allowVideoPlayback, let localVid = orderedItems.first(where: { $0.kind == "video" && ($0.videoAsset != nil || $0.videoPlayerItem != nil) }) {
            let drLevel = DynamicRangePolicy.level(
                sdrCompatibilityMode: settingsSnap.photoFrame.sdrCompatibilityMode,
                displayHDRActive: surface.hdrActive,
                totalCards: orderedItems.count,
                isVideo: true,
                isOriginalQuality: localVid.mediaQuality == "original"
            )
            logLine("[Video] \(monitorID) quality=\(localVid.mediaQuality) \(localVid.trackDebugInfo ?? "codec=?") displayHDR=\(surface.hdrActive) layerDR=\(drLevel)")
        }
        enforceSingleVideoPlayer()
        updateNativeGlassLayout(for: surface)
        updateInteractionRegions(for: surface)
        if useNativeGlass {
            let gradImg = NativePhotoWashView.renderSpatialGradientSlice(
                spec: frame.gradient,
                aspect: Double(screenSizeLogical.width / max(1.0, screenSizeLogical.height))
            )
            surface.interactionPanel.updateGlassBackdrop(gradImg)
        }
        let now = ProcessInfo.processInfo.systemUptime
        surface.lastFrameSwitch = now
        surface.crossfadeUntil = immediate ? now : now + Double(settingsSnap.photoFrame.crossfadeMs) / 1000.0 + 0.2
        surface.loadingFrame = false
        refreshAllHUDs()
        surface.needsRedraw = true
        onStatusChanged?()

        // Stage 2 (Non-blocking): upgrade photos to native ImageIO HDR Gain Map + full EXIF
        if !settingsSnap.photoFrame.sdrCompatibilityMode {
            let allowNet = !settingsSnap.photoFrame.preferLocalCloudAssets
            for (idx, item) in orderedItems.enumerated() where item.needsHDRUpgrade {
                guard let match = picks.first(where: { $0.id == item.id }) else { continue }
                Task.detached(priority: .utility) { [weak self, weak surface] in
                    guard let self, let surface else { return }
                    let upg = await lib.loadHDRAndMetadataUpgrade(for: match, maxDimension: 2200, allowNetwork: allowNet)
                    await MainActor.run {
                        guard surface.frameGeneration == gen else { return }
                        guard let upg else {
                            if var f = surface.curFrame, idx < f.items.count, f.items[idx].mediaQuality == "loading" {
                                f.items[idx].mediaQuality = "cached"
                                f.items[idx].device = f.items[idx].device ?? "iCloud Cache"
                                surface.curFrame = f
                                try? LuminaPaths.atomicWriteJSON(f, to: LuminaPaths.cacheDirectory().appendingPathComponent("frame_\(monitorID).json"))
                                self.refreshAllHUDs()
                            }
                            return
                        }
                        if upg.hasGainMap, let hdrCG = upg.hdrCGImage {
                            surface.mediaWallView?.upgradePhoto(itemID: item.id, hdrCGImage: hdrCG)
                        }
                        if var f = surface.curFrame, idx < f.items.count {
                            f.items[idx].isHDR = upg.hasGainMap
                            f.items[idx].sourceIsHDR = upg.hasGainMap
                            f.items[idx].hasGainMap = upg.hasGainMap
                            f.items[idx].colorspace = upg.isP3 ? "display_p3" : "srgb"
                            f.items[idx].mediaQuality = "original"
                            f.items[idx].downloadProgress = nil
                            if let fmt = upg.formatText { f.items[idx].format = fmt }
                            if let dev = upg.deviceText { f.items[idx].device = dev }
                            if let sp = upg.specsText { f.items[idx].specs = sp }
                            if let sz = upg.fileSizeText { f.items[idx].fileSize = sz }
                            surface.curFrame = f
                            try? LuminaPaths.atomicWriteJSON(f, to: LuminaPaths.cacheDirectory().appendingPathComponent("frame_\(monitorID).json"))
                            self.refreshAllHUDs()
                        }
                    }
                }
            }
        }

        // Poster-first async cloud video attach (720p stream OR full original download with cancellation & progress)
        if allowVideoPlayback {
            let vidMode = settingsSnap.photoFrame.icloudVideoMode
            if let (idx, item) = orderedItems.enumerated().first(where: { $0.element.kind == "video" && $0.element.videoAsset == nil && $0.element.videoPlayerItem == nil }),
               let match = picks.first(where: { $0.id == item.id }) {
                surface.cloudVideoTask = Task.detached(priority: .userInitiated) { [weak self, weak surface] in
                    guard let self, let surface else { return }
                    let stream = await lib.loadCloudVideoPlayerItem(
                        for: match,
                        mode: vidMode,
                        settings: settingsSnap
                    ) { [weak self, weak surface] pct in
                        Task { @MainActor in
                            guard let self, let surface, surface.frameGeneration == gen else { return }
                            if var f = surface.curFrame, idx < f.items.count, f.items[idx].mediaQuality == "loading" {
                                f.items[idx].downloadProgress = pct
                                surface.curFrame = f
                                self.refreshAllHUDs()
                            }
                        }
                    }
                    if Task.isCancelled { return }
                    await MainActor.run {
                        guard surface.frameGeneration == gen, surface.activeVideoID == item.id else { return }
                        guard let stream else {
                            self.logLine("[Video] \(monitorID) iCloud \(vidMode) video fetch failed/unavailable; staying on poster")
                            if var f = surface.curFrame, idx < f.items.count {
                                f.items[idx].mediaQuality = "cached"
                                f.items[idx].downloadProgress = nil
                                f.items[idx].device = "Video Preview (Unavailable)"
                                surface.curFrame = f
                                try? LuminaPaths.atomicWriteJSON(f, to: LuminaPaths.cacheDirectory().appendingPathComponent("frame_\(monitorID).json"))
                                self.refreshAllHUDs()
                            }
                            return
                        }
                        let drName = surface.mediaWallView?.attachStreamingVideo(
                            itemID: item.id,
                            playerItem: stream.playerItem,
                            isLocal: stream.isOriginal,
                            isOriginalQuality: stream.isOriginal,
                            muted: self.videoMuted
                        ) ?? "?"
                        if var f = surface.curFrame, idx < f.items.count {
                            f.items[idx].hasAudio = stream.hasAudio
                            f.items[idx].boomerang = stream.boomerang
                            f.items[idx].sourceIsHDR = stream.sourceIsHDR
                            f.items[idx].downloadProgress = nil
                            if let res = stream.resolutionText {
                                f.items[idx].resolution = res
                            }
                            if stream.isOriginal {
                                f.items[idx].mediaQuality = "original"
                                f.items[idx].device = stream.sourceIsHDR ? "Original HDR Video" : "Original Video"
                            } else {
                                f.items[idx].mediaQuality = "stream"
                                f.items[idx].device = stream.sourceIsHDR ? "iCloud 720p Stream (HDR→SDR)" : "iCloud 720p Stream"
                            }
                            surface.curFrame = f
                            try? LuminaPaths.atomicWriteJSON(f, to: LuminaPaths.cacheDirectory().appendingPathComponent("frame_\(monitorID).json"))
                        }
                        self.logLine("[Video] \(monitorID) quality=\(stream.isOriginal ? "original" : "stream") \(stream.trackDebugInfo) displayHDR=\(surface.hdrActive) layerDR=\(drName)")
                        surface.hasAudibleMedia = surface.curFrame?.items.contains(where: { $0.kind == "video" && $0.hasAudio && !$0.boomerang }) ?? false
                        self.refreshAllHUDs()
                        self.onStatusChanged?()
                    }
                }
            }
        }

        // Async reverse geocoding refresh (needed on ANY monitor because clicking a card focuses it in the HUD!)
        for (idx, item) in orderedItems.enumerated() where item.latitude != nil && item.longitude != nil {
            Task.detached(priority: .utility) { [weak self, weak surface] in
                guard let self, let surface else { return }
                var loc = await lib.cachedLocation(lat: item.latitude, lon: item.longitude, lang: lang)
                if loc == nil {
                    loc = await lib.resolveLocation(lat: item.latitude, lon: item.longitude, lang: lang)
                }
                guard let loc else { return }
                await MainActor.run {
                    guard surface.frameGeneration == gen else { return }
                    if var f = surface.curFrame, idx < f.items.count, f.items[idx].location != loc {
                        f.items[idx].location = loc
                        surface.curFrame = f
                        self.refreshAllHUDs()
                        surface.needsRedraw = true
                    }
                }
            }
        }
    }

    private func focusedPhotoSource() -> (FrameContract?, Int, Bool) {
        if let fmid = focusedMonitorID, let fs = surfaces.first(where: { $0.monitorID == fmid }), let ff = fs.curFrame {
            let idx = max(0, min(focusedItemIdx, max(0, ff.items.count - 1)))
            return (ff, idx, fs.hdrActive)
        }
        if let first = surfaces.first, let ff = first.curFrame {
            return (ff, 0, first.hdrActive)
        }
        return (nil, 0, false)
    }

    private func refreshAllHUDs() {
        let (photoFrame, photoIdx, photoHDR) = focusedPhotoSource()
        let audible = hasAudibleMedia
        let ended = anyStreamEnded
        for s in surfaces {
            refreshHUD(for: s, photoFrame: photoFrame, photoIdx: photoIdx, photoHDR: photoHDR, hasAudible: audible, streamEnded: ended)
        }
    }

    private func refreshHUD(
        for surface: MonitorSurface,
        photoFrame: FrameContract?,
        photoIdx: Int,
        photoHDR: Bool,
        hasAudible: Bool,
        streamEnded: Bool
    ) {
        guard let f = surface.curFrame, f.layoutMode != "gallery_only", f.hudRect.count >= 4, f.hudRect[2] > 0 else { return }
        let hw = max(64, f.hudRect[2])
        let hh = max(64, f.hudRect[3])
        // Always display the cross-monitor focused photo's metadata in HUD!
        var hudFrame = f
        if let pf = photoFrame {
            hudFrame.items = pf.items
        }
        if let cg = hudRenderer.renderImage(
            width: hw,
            height: hh,
            settings: settings,
            state: latestState,
            music: latestMusic,
            frame: hudFrame,
            selectedIdx: photoIdx,
            videoMuted: videoMuted,
            photoDisplayHDR: photoHDR,
            hasAudibleMedia: hasAudible,
            streamEnded: streamEnded
        ) {
            if useNativeGlass {
                let sliced = NativeGlassOverlayView.sliceHUDImage(cg)
                surface.nativeGlassView?.updateHeaderImage(sliced.headerImage)
                surface.interactionPanel.updateGlassSlices(sliced.cardSlices)
                surface.interactionPanel.updateGlassStyles(
                    settings: settings,
                    theme: f.theme,
                    alerts: latestState?.alerts,
                    videoMuted: videoMuted,
                    hasAudibleMedia: hasAudible,
                    streamEnded: streamEnded
                )
            } else {
                surface.renderer?.updateHUDTexture(cg)
            }
        }
    }

    // MARK: - Adaptive Render & Control Loop

    private func startLoop() {
        let timer = Timer(timeInterval: 1.0 / 60.0, repeats: true) { [weak self] _ in
            Task { @MainActor [weak self] in self?.tick() }
        }
        RunLoop.main.add(timer, forMode: .common)
        self.renderTimer = timer
    }

    private func tick() {
        guard !screenLocked else { return }
        let now = ProcessInfo.processInfo.systemUptime

        // 1 Hz telemetry update in memory; persist state.json once per 60s to spare SSD TBW!
        if now - lastTelemetrySample >= 1.0 {
            lastTelemetrySample = now
            let shouldWrite = (lastStateDiskWrite == 0) || ((now - lastStateDiskWrite) >= 60.0)
            if shouldWrite { lastStateDiskWrite = now }
            latestState = collector.sample(settings: settings, writeToDisk: shouldWrite)
            latestMusic = musicMonitor.current(settings: settings)
            refreshAllHUDs()
            if !useNativeGlass {
                for s in surfaces { s.needsRedraw = true }
            }
        }

        // 2 Hz cover auto-pause & IPC ctrl/ watcher
        if now - lastCoverCheck >= 0.5 {
            lastCoverCheck = now
            checkMonitorCoverage()
        }
        if now - lastControlCheck >= 0.5 {
            lastControlCheck = now
            pollControlQueue()
        }

        // Auto-advance photo collage (respects manual pause & per-monitor cover pause)
        if !userPaused {
            let interval = max(10.0, settings.photoFrame.intervalSeconds)
            if settings.syncGallery {
                if let primary = surfaces.first, !primary.covered, !primary.loadingFrame, primary.lastFrameSwitch > 0, (now - primary.lastFrameSwitch) >= interval {
                    advanceAllFrames(immediate: false)
                }
            } else {
                for s in surfaces {
                    if !s.covered && !s.loadingFrame && s.lastFrameSwitch > 0 && (now - s.lastFrameSwitch) >= interval {
                        advanceFrame(for: s, immediate: false)
                    }
                }
            }
        }

        // Render 16-bit Metal Spatial RBF Gradient backdrop only when dirty or animating crossfade.
        for s in surfaces {
            let isAnimating = now < s.crossfadeUntil
            guard (s.needsRedraw || isAnimating) && !s.covered else { continue }
            guard let view = s.metalView,
                  let renderer = s.renderer,
                  let drawable = view.metalLayer.nextDrawable(),
                  let cmd = renderer.commandQueue.makeCommandBuffer() else {
                continue
            }
            let scale = Float(max(1.0, s.screen()?.backingScaleFactor ?? 1.0))
            let sel = (s.monitorID == focusedMonitorID) ? focusedItemIdx : -1
            renderer.render(
                targetTexture: drawable.texture,
                commandBuffer: cmd,
                settings: settings,
                backingScale: scale,
                selectedIdx: sel,
                hoveredCardIdx: s.hoveredCardIdx,
                hoveredBtn: s.hoveredBtn,
                pressedBtn: s.pressedBtn,
                cursorPhys: .zero,
                hasAudibleMedia: hasAudibleMedia
            )
            cmd.present(drawable)
            cmd.commit()
            s.needsRedraw = false
        }
    }

    private func pollControlQueue() {
        let dir = LuminaPaths.controlDirectory()
        guard let files = try? FileManager.default.contentsOfDirectory(at: dir, includingPropertiesForKeys: nil) else { return }
        for f in files.sorted(by: { $0.lastPathComponent < $1.lastPathComponent }) {
            let cmd = (try? String(contentsOf: f, encoding: .utf8))?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() ?? ""
            try? FileManager.default.removeItem(at: f)
            if cmd == "next" {
                nextPhoto()
            } else if cmd.hasPrefix("next:") {
                nextPhoto(monitorID: String(cmd.dropFirst(5)).uppercased())
            } else if cmd == "toggle_audio" {
                toggleAudioOrReplay()
            } else if cmd == "replay" {
                replayEndedStream()
            } else if cmd == "pause" {
                if !userPaused { togglePause() }
            } else if cmd == "resume" {
                if userPaused { togglePause() }
            } else if cmd == "toggle_pause" {
                togglePause()
            } else if cmd == "reload" {
                updateSettings(AppSettings.load(), reloadMedia: true)
            } else if cmd == "sync_on" {
                var s = settings; s.syncGallery = true; updateSettings(s)
            } else if cmd == "sync_off" {
                var s = settings; s.syncGallery = false; updateSettings(s)
            } else if cmd == "cards_on" {
                var s = settings; s.photoFrame.allowCardClicks = true; updateSettings(s)
            } else if cmd == "cards_off" {
                var s = settings; s.photoFrame.allowCardClicks = false; updateSettings(s)
            } else if cmd.hasPrefix("focus:") {
                let parts = cmd.split(separator: ":")
                if parts.count == 3, let idx = Int(parts[2]) {
                    selectCard(monitorID: String(parts[1]).uppercased(), index: idx)
                }
            } else if cmd.hasPrefix("mode:") {
                let parts = cmd.split(separator: ":")
                if parts.count == 3 {
                    var s = settings
                    s.monitorModes[String(parts[1]).uppercased()] = String(parts[2])
                    updateSettings(s)
                }
            }
        }
    }

    private func logLine(_ msg: String) {
        let line = "[\(ISO8601DateFormatter().string(from: Date()))] \(msg)\n"
        let url = LuminaPaths.logFileURL()
        try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        if let fh = try? FileHandle(forWritingTo: url) {
            fh.seekToEndOfFile()
            fh.write(Data(line.utf8))
            try? fh.close()
        } else {
            try? Data(line.utf8).write(to: url)
        }
    }
}
