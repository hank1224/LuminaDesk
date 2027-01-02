import Foundation
import AppKit
import AVFoundation
import QuartzCore
import CoreGraphics
import LuminaDeskCore

// MARK: - Native Apple Photos-Parity Media Card (NSImageView EDR + AVPlayerLayer)
//
// Zero manual HDR->SDR conversion, zero 60Hz seek(), zero CVMetalTextureCache stutter!
//   - Photos: NSImageView (.preferredImageDynamicRange = .high) + ImageIO kCGImageSourceDecodeToHDR
//   - Local videos: AVPlayerLayer + AVQueuePlayer + AVPlayerLooper (seamless 0-cost forever loop!)
//   - Cloud streaming videos: AVPlayer single-play -> fades back to poster when finished,
//                             and turns btn_audio into "Replay Video" (zero wasted streaming data!).

@MainActor
final class NativeCardView: NSView {
    let itemID: String
    let isVideo: Bool
    let isLocalAsset: Bool
    let isBoomerang: Bool
    let baseFrame: CGRect
    var onStreamEnded: ((String) -> Void)?

    private let contentContainer = NSView()
    private let imageView = NSImageView()
    private var playerLayer: AVPlayerLayer?
    private var queuePlayer: AVQueuePlayer?
    private var singlePlayer: AVPlayer?
    private var looper: AVPlayerLooper?
    private var endObserver: NSObjectProtocol?
    private var statusObservation: NSKeyValueObservation?
    private var isPaused = false
    private(set) var streamHasEnded = false
    private let cornerRad: CGFloat
    private var accentColor: NSColor
    private var isSelectedCard = false
    private var isHoveredCard = false
    private var totalCardsInFrame: Int = 1
    private var sdrOnly: Bool = false
    private var displayHDRActive: Bool = false
    private var isOriginalQuality: Bool = true

    private func currentDynamicRangeLevel() -> DynamicRangePolicy.Level {
        return DynamicRangePolicy.level(
            sdrCompatibilityMode: sdrOnly,
            displayHDRActive: displayHDRActive,
            totalCards: totalCardsInFrame,
            isVideo: isVideo,
            isOriginalQuality: isOriginalQuality
        )
    }

    var currentLayerDynamicRangeName: String {
        switch currentDynamicRangeLevel() {
        case .standard: return "standard"
        case .constrainedHigh: return "constrainedHigh"
        case .high: return "high"
        }
    }

    #if HAS_MACOS_26_SDK
    @available(macOS 26.0, *)
    private func preferredLayerDynamicRange() -> CALayer.DynamicRange {
        switch currentDynamicRangeLevel() {
        case .standard: return .standard
        case .constrainedHigh: return .constrainedHigh
        case .high: return .high
        }
    }
    #endif

    @available(macOS 14.0, *)
    private func preferredNSImageDynamicRange() -> NSImage.DynamicRange {
        switch currentDynamicRangeLevel() {
        case .standard: return .standard
        case .constrainedHigh: return .constrainedHigh
        case .high: return .high
        }
    }

    private func applyLayerDynamicRange(to layer: AVPlayerLayer) {
        #if HAS_MACOS_26_SDK
        if #available(macOS 26.0, *) {
            layer.preferredDynamicRange = preferredLayerDynamicRange()
            return
        }
        #endif
        if #available(macOS 14.0, *) {
            layer.wantsExtendedDynamicRangeContent = (currentDynamicRangeLevel() != .standard)
        }
    }

    var hasActivePlayer: Bool {
        return playerLayer != nil && !streamHasEnded
    }

    var canReplayStream: Bool {
        return singlePlayer != nil
    }

    init(
        item: LoadedMediaItem,
        frame: CGRect,
        cornerRadius: CGFloat,
        accentColor: NSColor,
        sdrCompatibilityMode: Bool,
        displayHDRActive: Bool,
        muted: Bool,
        allowVideoPlayback: Bool = true,
        totalCards: Int = 1
    ) {
        self.itemID = item.id
        self.isVideo = (item.kind == "video")
        self.isLocalAsset = item.isLocalAsset
        self.isBoomerang = item.boomerang
        self.baseFrame = frame
        self.cornerRad = cornerRadius
        self.accentColor = accentColor
        self.totalCardsInFrame = max(1, totalCards)
        self.sdrOnly = sdrCompatibilityMode
        self.displayHDRActive = displayHDRActive
        self.isOriginalQuality = (item.mediaQuality == "original")
        super.init(frame: frame)

        wantsLayer = true
        layer?.masksToBounds = false
        layer?.shadowColor = NSColor.black.cgColor
        layer?.shadowOpacity = 0.40
        layer?.shadowRadius = 18
        layer?.shadowOffset = CGSize(width: 0, height: -8)

        contentContainer.frame = bounds
        contentContainer.autoresizingMask = [.width, .height]
        contentContainer.wantsLayer = true
        contentContainer.layer?.cornerRadius = cornerRadius
        contentContainer.layer?.cornerCurve = .continuous
        contentContainer.layer?.masksToBounds = true
        contentContainer.layer?.borderWidth = 1.25
        contentContainer.layer?.borderColor = NSColor.white.withAlphaComponent(0.32).cgColor
        addSubview(contentContainer)

        // Photo / video poster image (instant display, zero blank frames while streaming)
        imageView.frame = contentContainer.bounds
        imageView.autoresizingMask = [.width, .height]
        imageView.imageScaling = .scaleAxesIndependently
        if #available(macOS 14.0, *) {
            imageView.preferredImageDynamicRange = preferredNSImageDynamicRange()
        }
        let chosenCG = (!sdrCompatibilityMode ? item.hdrCGImage : nil) ?? item.srgbPreview
        imageView.image = NSImage(cgImage: chosenCG, size: bounds.size)
        contentContainer.addSubview(imageView)

        if isVideo && allowVideoPlayback {
            if let existingItem = item.videoPlayerItem {
                attachPlayerItem(
                    existingItem,
                    isLocal: item.isLocalAsset,
                    isOriginalQuality: isOriginalQuality,
                    sdrCompatibilityMode: sdrCompatibilityMode,
                    muted: muted
                )
            } else if let asset = item.videoAsset {
                attachPlayerItem(
                    AVPlayerItem(asset: asset),
                    isLocal: item.isLocalAsset,
                    isOriginalQuality: isOriginalQuality,
                    sdrCompatibilityMode: sdrCompatibilityMode,
                    muted: muted
                )
            }
        }
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) not supported")
    }

    override func layout() {
        super.layout()
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        playerLayer?.frame = contentContainer.bounds
        CATransaction.commit()
    }

    override func hitTest(_ point: NSPoint) -> NSView? {
        return nil // Clicks handled by DesktopInteractionPanel
    }

    func attachPlayerItem(
        _ templateItem: AVPlayerItem,
        isLocal: Bool,
        isOriginalQuality: Bool,
        sdrCompatibilityMode: Bool,
        muted: Bool
    ) {
        teardown()
        streamHasEnded = false
        self.isOriginalQuality = isOriginalQuality
        templateItem.preferredForwardBufferDuration = 4.0
        let effectiveMuted = isBoomerang ? true : muted

        let shouldLoop = VideoPlaybackPolicy.shouldAutoLoop(isLocalAsset: isLocal)
        let activePlayer: AVPlayer
        if shouldLoop {
            // Local asset: seamless forever loop with zero network traffic
            let qp = AVQueuePlayer()
            qp.isMuted = effectiveMuted
            qp.automaticallyWaitsToMinimizeStalling = true
            let loop = AVPlayerLooper(player: qp, templateItem: templateItem)
            self.queuePlayer = qp
            self.looper = loop
            activePlayer = qp
        } else {
            // iCloud stream: play once cleanly, then fade back to poster and surface Replay button
            let sp = AVPlayer(playerItem: templateItem)
            sp.isMuted = effectiveMuted
            sp.automaticallyWaitsToMinimizeStalling = true
            sp.actionAtItemEnd = .pause
            self.singlePlayer = sp
            activePlayer = sp

            endObserver = NotificationCenter.default.addObserver(
                forName: .AVPlayerItemDidPlayToEndTime,
                object: templateItem,
                queue: .main
            ) { [weak self] _ in
                Task { @MainActor [weak self] in
                    self?.handleStreamDidEnd()
                }
            }
        }

        statusObservation = templateItem.observe(\.status, options: [.new]) { [weak self] item, _ in
            guard item.status == .failed else { return }
            Task { @MainActor [weak self] in
                guard let self else { return }
                self.fadeOutToPoster()
            }
        }

        let pl = makePlayerLayer(for: activePlayer, sdrCompatibilityMode: sdrCompatibilityMode)
        pl.opacity = 0.0
        contentContainer.layer?.addSublayer(pl)
        self.playerLayer = pl

        if !isPaused {
            activePlayer.play()
        }
        CATransaction.begin()
        CATransaction.setAnimationDuration(0.28)
        pl.opacity = 1.0
        CATransaction.commit()
    }

    private func makePlayerLayer(for player: AVPlayer, sdrCompatibilityMode: Bool) -> AVPlayerLayer {
        self.sdrOnly = sdrCompatibilityMode
        let pl = AVPlayerLayer(player: player)
        pl.frame = contentContainer.bounds
        pl.videoGravity = .resizeAspectFill
        pl.cornerRadius = cornerRad
        pl.masksToBounds = true
        applyLayerDynamicRange(to: pl)
        return pl
    }

    private func detachPlayerLayerIfPresent() {
        guard let pl = playerLayer else { return }
        #if HAS_MACOS_26_SDK
        if #available(macOS 26.0, *) {
            pl.preferredDynamicRange = .standard
        }
        #else
        if #available(macOS 14.0, *) {
            pl.wantsExtendedDynamicRangeContent = false
        }
        #endif
        pl.isHidden = true
        pl.player = nil
        pl.removeFromSuperlayer()
        self.playerLayer = nil
    }

    private func handleStreamDidEnd() {
        streamHasEnded = true
        fadeOutToPoster(detachOnComplete: true)
        onStreamEnded?(itemID)
    }

    private func fadeOutToPoster(detachOnComplete: Bool = true) {
        guard let pl = playerLayer else { return }
        let capturedLayer = pl
        CATransaction.begin()
        CATransaction.setAnimationDuration(0.45)
        CATransaction.setCompletionBlock { [weak self] in
            Task { @MainActor [weak self] in
                guard let self, detachOnComplete, self.playerLayer === capturedLayer,
                      (self.streamHasEnded || self.singlePlayer?.currentItem?.status == .failed || self.queuePlayer?.currentItem?.status == .failed) else {
                    return
                }
                // Fully remove the finished AVPlayerLayer so WindowServer releases its HDR
                // video headroom allocation immediately and restores sibling HDR photos!
                self.detachPlayerLayerIfPresent()
            }
        }
        pl.opacity = 0.0
        CATransaction.commit()
    }

    func replayStream(muted: Bool) {
        guard let sp = singlePlayer else { return }
        streamHasEnded = false
        sp.isMuted = isBoomerang ? true : muted
        if playerLayer == nil {
            let pl = makePlayerLayer(for: sp, sdrCompatibilityMode: sdrOnly)
            pl.opacity = 0.0
            contentContainer.layer?.addSublayer(pl)
            self.playerLayer = pl
        }
        sp.seek(to: .zero, toleranceBefore: .zero, toleranceAfter: .zero) { [weak self] _ in
            Task { @MainActor [weak self] in
                guard let self else { return }
                if !self.isPaused {
                    self.singlePlayer?.play()
                }
                CATransaction.begin()
                CATransaction.setAnimationDuration(0.28)
                self.playerLayer?.opacity = 1.0
                CATransaction.commit()
            }
        }
    }

    func upgradePhotoImage(_ cgImage: CGImage, sdrCompatibilityMode: Bool) {
        guard !isVideo else { return }
        self.sdrOnly = sdrCompatibilityMode
        self.isOriginalQuality = true
        if #available(macOS 14.0, *) {
            imageView.preferredImageDynamicRange = preferredNSImageDynamicRange()
        }
        imageView.image = NSImage(cgImage: cgImage, size: bounds.size)
    }

    func setSDRCompatibilityMode(_ sdrOnly: Bool) {
        self.sdrOnly = sdrOnly
        refreshDynamicRange()
    }

    func setDisplayHDRActive(_ active: Bool) {
        guard self.displayHDRActive != active else { return }
        self.displayHDRActive = active
        refreshDynamicRange()
    }

    private func refreshDynamicRange() {
        if #available(macOS 14.0, *) {
            imageView.preferredImageDynamicRange = preferredNSImageDynamicRange()
        }
        if let pl = playerLayer {
            applyLayerDynamicRange(to: pl)
        }
    }

    func setMuted(_ muted: Bool) {
        let effective = isBoomerang ? true : muted
        queuePlayer?.isMuted = effective
        singlePlayer?.isMuted = effective
    }

    func setPaused(_ pause: Bool) {
        guard isPaused != pause else { return }
        isPaused = pause
        if pause {
            queuePlayer?.pause()
            singlePlayer?.pause()
        } else if !streamHasEnded {
            queuePlayer?.play()
            singlePlayer?.play()
        }
    }

    func setInteractionState(selected: Bool, hovered: Bool, accent: NSColor, totalCards: Int) {
        guard selected != isSelectedCard || hovered != isHoveredCard || accent != accentColor else { return }
        isSelectedCard = selected
        isHoveredCard = hovered
        accentColor = accent

        NSAnimationContext.runAnimationGroup { ctx in
            ctx.duration = 0.22
            ctx.timingFunction = CAMediaTimingFunction(name: .easeOut)
            let lift: CGFloat = selected ? 4.0 : (hovered ? 3.0 : 0.0)
            self.animator().frame = baseFrame.offsetBy(dx: 0, dy: lift)
            // Keep contentContainer strictly opaque (alpha 1.0) so CoreAnimation never flattens
            // unselected HDR photos/videos through a semi-transparent offscreen buffer!
            self.contentContainer.alphaValue = 1.0
        }

        if selected {
            layer?.shadowColor = accent.cgColor
            layer?.shadowOpacity = 0.55
            layer?.shadowRadius = 22
            layer?.shadowOffset = CGSize(width: 0, height: -2)
            contentContainer.layer?.borderWidth = 2.0
            contentContainer.layer?.borderColor = accent.blended(withFraction: 0.42, of: .white)?.cgColor ?? accent.cgColor
        } else if hovered {
            layer?.shadowColor = NSColor.black.cgColor
            layer?.shadowOpacity = 0.48
            layer?.shadowRadius = 20
            layer?.shadowOffset = CGSize(width: 0, height: -10)
            contentContainer.layer?.borderWidth = 1.6
            contentContainer.layer?.borderColor = NSColor.white.withAlphaComponent(0.55).cgColor
        } else {
            layer?.shadowColor = NSColor.black.cgColor
            layer?.shadowOpacity = 0.36
            layer?.shadowRadius = 16
            layer?.shadowOffset = CGSize(width: 0, height: -8)
            contentContainer.layer?.borderWidth = 1.25
            contentContainer.layer?.borderColor = NSColor.white.withAlphaComponent(0.30).cgColor
        }
    }

    func teardown() {
        if let obs = endObserver {
            NotificationCenter.default.removeObserver(obs)
            endObserver = nil
        }
        statusObservation?.invalidate()
        statusObservation = nil
        queuePlayer?.pause()
        singlePlayer?.pause()
        looper?.disableLooping()
        looper = nil
        detachPlayerLayerIfPresent()
        queuePlayer = nil
        singlePlayer = nil
    }
}

// MARK: - Native Media Wall Container (1-6 Cards + Hardware 120Hz Crossfade)

@MainActor
public final class NativeMediaWallView: NSView {
    public var onStreamEnded: ((String) -> Void)?

    private var activeCards: [NativeCardView] = []
    private var retiringCards: [NativeCardView] = []
    private var currentAccent: NSColor = .systemPink
    private var sdrCompatibilityMode = false
    private var displayHDRActive = false

    public var hasActiveVideoPlayer: Bool {
        return activeCards.contains { $0.hasActivePlayer }
    }

    public var hasEndedStreamVideo: Bool {
        return activeCards.contains { $0.isVideo && $0.streamHasEnded && $0.canReplayStream }
    }

    public override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        wantsLayer = true
        layer?.backgroundColor = NSColor.clear.cgColor
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) not supported")
    }

    public override func hitTest(_ point: NSPoint) -> NSView? {
        return nil
    }

    public func applyFrame(
        items: [LoadedMediaItem],
        slotsPhys: [CGRect],
        screenSizeLogical: CGSize,
        backingScale: CGFloat,
        accentHex: String,
        sdrCompatibilityMode: Bool,
        displayHDRActive: Bool,
        muted: Bool,
        crossfadeMs: Int,
        immediate: Bool,
        selectedIdx: Int = 0,
        allowVideoPlayback: Bool = true
    ) {
        self.sdrCompatibilityMode = sdrCompatibilityMode
        self.displayHDRActive = displayHDRActive
        let rgb = ColorMath.hexToRGB(accentHex)
        let accent = NSColor(srgbRed: rgb.r / 255.0, green: rgb.g / 255.0, blue: rgb.b / 255.0, alpha: 1.0)
        self.currentAccent = accent

        for old in retiringCards {
            old.teardown()
            old.removeFromSuperview()
        }
        retiringCards.removeAll()

        let scale = max(1.0, backingScale)
        var newCards: [NativeCardView] = []
        for (i, (item, slot)) in zip(items, slotsPhys).enumerated() {
            let x = slot.minX / scale
            let yTop = slot.minY / scale
            let w = slot.width / scale
            let h = slot.height / scale
            let rect = CGRect(x: x, y: screenSizeLogical.height - yTop - h, width: w, height: h)
            let card = NativeCardView(
                item: item,
                frame: rect,
                cornerRadius: 20.0,
                accentColor: accent,
                sdrCompatibilityMode: sdrCompatibilityMode,
                displayHDRActive: displayHDRActive,
                muted: muted,
                allowVideoPlayback: allowVideoPlayback,
                totalCards: items.count
            )
            card.onStreamEnded = { [weak self] id in self?.onStreamEnded?(id) }
            card.alphaValue = immediate ? 1.0 : 0.0
            card.setInteractionState(selected: i == selectedIdx, hovered: false, accent: accent, totalCards: items.count)
            addSubview(card)
            newCards.append(card)
        }

        let oldCards = activeCards
        activeCards = newCards

        if immediate || oldCards.isEmpty {
            for old in oldCards {
                old.teardown()
                old.removeFromSuperview()
            }
            for c in newCards { c.alphaValue = 1.0 }
            return
        }

        retiringCards = oldCards
        let dur = max(0.15, Double(crossfadeMs) / 1000.0)
        NSAnimationContext.runAnimationGroup({ ctx in
            ctx.duration = dur
            ctx.timingFunction = CAMediaTimingFunction(name: .easeInEaseOut)
            for old in oldCards { old.animator().alphaValue = 0.0 }
            for c in newCards { c.animator().alphaValue = 1.0 }
        }, completionHandler: { [weak self] in
            Task { @MainActor [weak self] in
                guard let self else { return }
                for old in self.retiringCards {
                    old.teardown()
                    old.removeFromSuperview()
                }
                self.retiringCards.removeAll()
            }
        })
    }

    public func upgradePhoto(itemID: String, hdrCGImage: CGImage) {
        if let card = activeCards.first(where: { $0.itemID == itemID }) {
            card.upgradePhotoImage(hdrCGImage, sdrCompatibilityMode: sdrCompatibilityMode)
        }
    }

    @discardableResult
    public func attachStreamingVideo(
        itemID: String,
        playerItem: AVPlayerItem,
        isLocal: Bool,
        isOriginalQuality: Bool,
        muted: Bool
    ) -> String? {
        if let card = activeCards.first(where: { $0.itemID == itemID && $0.isVideo }) {
            card.attachPlayerItem(
                playerItem,
                isLocal: isLocal,
                isOriginalQuality: isOriginalQuality,
                sdrCompatibilityMode: sdrCompatibilityMode,
                muted: muted
            )
            return card.currentLayerDynamicRangeName
        }
        return nil
    }

    public func replayEndedStream(muted: Bool) -> Bool {
        guard let card = activeCards.first(where: { $0.isVideo && $0.streamHasEnded && $0.canReplayStream }) else {
            return false
        }
        card.replayStream(muted: muted)
        return true
    }

    public func stopAllVideoPlayers() {
        for c in activeCards where c.isVideo {
            c.teardown()
        }
    }

    public func updateSelection(selectedIdx: Int, hoveredCardIdx: Int?) {
        let count = activeCards.count
        for (i, card) in activeCards.enumerated() {
            card.setInteractionState(selected: i == selectedIdx, hovered: hoveredCardIdx == i, accent: currentAccent, totalCards: count)
        }
    }

    public func setSDRCompatibilityMode(_ sdrOnly: Bool) {
        sdrCompatibilityMode = sdrOnly
        for c in activeCards { c.setSDRCompatibilityMode(sdrOnly) }
    }

    public func setDisplayHDRActive(_ active: Bool) {
        displayHDRActive = active
        for c in activeCards { c.setDisplayHDRActive(active) }
    }

    public func setMuted(_ muted: Bool) {
        for c in activeCards { c.setMuted(muted) }
    }

    public func setPaused(_ pause: Bool) {
        for c in activeCards { c.setPaused(pause) }
    }

    public func clearAll() {
        for c in activeCards + retiringCards {
            c.teardown()
            c.removeFromSuperview()
        }
        activeCards.removeAll()
        retiringCards.removeAll()
    }
}
