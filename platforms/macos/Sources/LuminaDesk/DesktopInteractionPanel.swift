import Foundation
import AppKit
import CoreGraphics
import LuminaDeskCore

// MARK: - Native Interactive Desktop Panels (Above Finder Desktop Icon Layer)
//
// Layer stack verified on macOS 27.3:
//   desktopWindow      (-2147483623) — system wallpaper
//   LuminaDesk Visual  (-2147483622) — PhotoWash + MediaWall + HUD header text (ignoresMouseEvents = true)
//   Finder Desktop     (-2147483603) — desktop icons & blank wallpaper
//   THIS panels        (-2147483602) — (1) 8 HUD cards hosting REAL NSGlassEffectView(effectIsInteractive = true)
//                                      (2) Optional transparent photo card click hit regions (card_0..N)
//
// Because each HUD card's real NSGlassEffectView sits above Finder in a `.nonactivatingPanel`:
//   - Apple macOS 27 itself drives authentic Liquid Glass hover glow, edge shimmer & press bounce on ALL 8 cards!
//   - Zero focus stealing (`canBecomeKey = false`), zero Reveal Desktop on clicks.
//   - Blank wallpaper, clock/weather header, right-click menu & lasso selection remain 100% native Finder.

final class NonActivatingHitPanel: NSPanel {
    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
}

final class RegionHitView: NSView {
    let regionID: String
    var onClick: ((String) -> Void)?
    var onHoverChanged: ((String?) -> Void)?
    var onPressChanged: ((String?) -> Void)?

    private var isPressed = false
    private var trackingArea: NSTrackingArea?

    init(frame: NSRect, regionID: String) {
        self.regionID = regionID
        super.init(frame: frame)
        wantsLayer = true
        layer?.backgroundColor = NSColor(white: 0, alpha: 0.01).cgColor
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) not supported")
    }

    override func draw(_ dirtyRect: NSRect) {
        NSColor(white: 0, alpha: 0.01).setFill()
        bounds.fill()
    }

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let ta = trackingArea { removeTrackingArea(ta) }
        let ta = NSTrackingArea(
            rect: bounds,
            options: [.mouseEnteredAndExited, .activeAlways, .inVisibleRect],
            owner: self,
            userInfo: nil
        )
        addTrackingArea(ta)
        trackingArea = ta
    }

    override func mouseEntered(with event: NSEvent) { onHoverChanged?(regionID) }
    override func mouseExited(with event: NSEvent) { onHoverChanged?(nil) }
    override func mouseDown(with event: NSEvent) {
        isPressed = true
        onPressChanged?(regionID)
    }

    override func mouseUp(with event: NSEvent) {
        defer {
            if isPressed {
                isPressed = false
                onPressChanged?(nil)
            }
        }
        guard isPressed else { return }
        let pt = convert(event.locationInWindow, from: nil)
        if bounds.contains(pt) {
            onClick?(regionID)
        }
    }
}

/// Interactive wrapper view hosted inside `NSGlassEffectView.contentView`.
/// Uses NSClickGestureRecognizer (delaysPrimaryMouseButtonEvents = false) so Apple's native
/// `effectIsInteractive` hover glow and press bounce always receive full OS events uninterrupted!
final class GlassCardContentView: NSView {
    let cardID: String
    let imageView = NSImageView()
    var isActionButton: Bool { cardID == "btn_next" || cardID == "btn_audio" }
    var onAction: ((String) -> Void)?

    init(frame: NSRect, cardID: String) {
        self.cardID = cardID
        super.init(frame: frame)
        imageView.frame = bounds
        imageView.autoresizingMask = [.width, .height]
        imageView.imageScaling = .scaleAxesIndependently
        imageView.imageAlignment = .alignCenter
        addSubview(imageView)

        if isActionButton {
            let gr = NSClickGestureRecognizer(target: self, action: #selector(handleClick))
            gr.delaysPrimaryMouseButtonEvents = false
            addGestureRecognizer(gr)
        }
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) not supported")
    }

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    override func resetCursorRects() {
        if isActionButton {
            addCursorRect(bounds, cursor: .pointingHand)
        }
    }

    @objc private func handleClick() {
        onAction?(cardID)
    }
}

@MainActor
public final class DesktopInteractionPanel {
    private var cardHitPanels: [String: NonActivatingHitPanel] = [:]
    private var glassPanels: [String: NonActivatingHitPanel] = [:]
    private var glassViews: [String: NSView] = [:]
    private var glassBackdrops: [String: NSImageView] = [:]
    private var glassContents: [String: GlassCardContentView] = [:]
    private var glassRectsNorm: [String: CGRect] = [:]
    private weak var attachedScreen: NSScreen?
    private var usingNativeGlassPanels = false

    public var onAction: ((String) -> Void)?
    public var onHoverChanged: ((String?) -> Void)?
    public var onPressChanged: ((String?) -> Void)?

    public init() {}

    public func attach(to screen: NSScreen) {
        self.attachedScreen = screen
    }

    public func updateRegions(
        hudRectPhys: CGRect,
        cardSlotsPhys: [CGRect],
        screenSizeLogical: CGSize,
        backingScale: CGFloat,
        includeCards: Bool = true,
        useNativeGlass: Bool = true,
        settings: AppSettings,
        theme: ThemeSpec?,
        alerts: TelemetryState.AlertsState?,
        videoMuted: Bool,
        hasAudibleMedia: Bool,
        streamEnded: Bool
    ) {
        guard let screen = attachedScreen else { return }
        let scale = max(1.0, backingScale)
        let origin = screen.frame.origin
        let hitLevel = NSWindow.Level(Int(CGWindowLevelForKey(.desktopIconWindow)) + 1)
        let showGlassHUD = useNativeGlass && NativeGlassOverlayView.isSupported && hudRectPhys.width > 0
        self.usingNativeGlassPanels = showGlassHUD

        func toGlobalAppKit(_ r: CGRect) -> CGRect {
            let x = r.minX / scale
            let yTop = r.minY / scale
            let w = r.width / scale
            let h = r.height / scale
            return CGRect(
                x: origin.x + x,
                y: origin.y + (screenSizeLogical.height - yTop - h),
                width: max(1, w),
                height: max(1, h)
            )
        }

        // 1. Native Interactive Glass HUD Cards (ALL 8 cards at desktopIconWindow + 1!)
        #if HAS_MACOS_26_SDK
        if showGlassHUD, #available(macOS 26.0, *) {
            let hx = hudRectPhys.minX, hy = hudRectPhys.minY
            let sx = hudRectPhys.width / HUDLayout.designW
            let sy = hudRectPhys.height / HUDLayout.designH
            let darkMode = (theme?.mode.lowercased() ?? "dark") != "light"
            let appAppearance = NSAppearance(named: darkMode ? .darkAqua : .aqua)
            let styleKey = settings.glass.style.lowercased()

            for def in HUDLayout.glassCards {
                let pr = CGRect(x: hx + def.rect.minX * sx, y: hy + def.rect.minY * sy, width: def.rect.width * sx, height: def.rect.height * sy)
                let frame = toGlobalAppKit(pr)
                let cornerR = def.radius * min(sx, sy) / scale

                let panel: NonActivatingHitPanel
                let gv: NSGlassEffectView
                let backdrop: NSImageView
                let content: GlassCardContentView
                if let existingP = glassPanels[def.id],
                   let existingGV = glassViews[def.id] as? NSGlassEffectView,
                   let existingB = glassBackdrops[def.id],
                   let existingC = glassContents[def.id] {
                    panel = existingP
                    gv = existingGV
                    backdrop = existingB
                    content = existingC
                    panel.level = hitLevel
                    panel.setFrame(frame, display: true)
                    panel.contentView?.frame = NSRect(origin: .zero, size: frame.size)
                    backdrop.frame = NSRect(origin: .zero, size: frame.size)
                    gv.frame = NSRect(origin: .zero, size: frame.size)
                    content.frame = gv.bounds
                } else {
                    panel = NonActivatingHitPanel(
                        contentRect: frame,
                        styleMask: [.borderless, .nonactivatingPanel],
                        backing: .buffered,
                        defer: false,
                        screen: nil
                    )
                    panel.setFrame(frame, display: false)
                    panel.level = hitLevel
                    panel.collectionBehavior = [.canJoinAllSpaces, .stationary, .ignoresCycle, .fullScreenAuxiliary]
                    panel.isOpaque = false
                    panel.backgroundColor = .clear
                    panel.hasShadow = false
                    panel.ignoresMouseEvents = false
                    panel.isReleasedWhenClosed = false
                    panel.hidesOnDeactivate = false

                    let root = NSView(frame: NSRect(origin: .zero, size: frame.size))
                    root.wantsLayer = true
                    root.layer?.masksToBounds = true
                    root.layer?.cornerCurve = .continuous

                    // Exact pixel-aligned slice of the blurred photo wash behind this card
                    // so NSGlassEffectView ALWAYS refracts authentic Opt 4 colors inside its own window!
                    backdrop = NSImageView(frame: root.bounds)
                    backdrop.autoresizingMask = [.width, .height]
                    backdrop.imageScaling = .scaleAxesIndependently
                    root.addSubview(backdrop)

                    gv = NSGlassEffectView(frame: root.bounds)
                    gv.autoresizingMask = [.width, .height]
                    #if HAS_MACOS_27_SDK
                    if #available(macOS 27.0, *) {
                        // ALL 8 HUD cards receive authentic OS-driven macOS 27 hover glow & press bounce!
                        gv.effectIsInteractive = true
                    }
                    #endif
                    content = GlassCardContentView(frame: gv.bounds, cardID: def.id)
                    content.autoresizingMask = [.width, .height]
                    gv.contentView = content
                    root.addSubview(gv)
                    panel.contentView = root

                    glassPanels[def.id] = panel
                    glassViews[def.id] = gv
                    glassBackdrops[def.id] = backdrop
                    glassContents[def.id] = content
                }

                // Record normalized top-left screen coords [0..1] for cropping the wash backdrop
                let scrW = max(1.0, screenSizeLogical.width * scale)
                let scrH = max(1.0, screenSizeLogical.height * scale)
                glassRectsNorm[def.id] = CGRect(
                    x: pr.minX / scrW,
                    y: pr.minY / scrH,
                    width: pr.width / scrW,
                    height: pr.height / scrH
                )

                panel.appearance = appAppearance
                panel.contentView?.layer?.cornerRadius = cornerR
                gv.cornerRadius = cornerR
                gv.style = (styleKey == "clear") ? .clear : .regular
                content.onAction = { [weak self] id in self?.onAction?(id) }
                panel.orderFront(nil)
            }
            updateGlassStyles(
                settings: settings,
                theme: theme,
                alerts: alerts,
                videoMuted: videoMuted,
                hasAudibleMedia: hasAudibleMedia,
                streamEnded: streamEnded
            )
        } else {
            for p in glassPanels.values { p.close() }
            glassPanels.removeAll()
            glassViews.removeAll()
            glassBackdrops.removeAll()
            glassContents.removeAll()
            glassRectsNorm.removeAll()
        }
        #else
        for p in glassPanels.values { p.close() }
        glassPanels.removeAll()
        glassViews.removeAll()
        glassBackdrops.removeAll()
        glassContents.removeAll()
        glassRectsNorm.removeAll()
        #endif

        // 2. Hit Panels (buttons only when Metal glass is used; photo cards when includeCards is ON)
        var desiredHits: [(id: String, frame: CGRect)] = []
        if !showGlassHUD && hudRectPhys.width > 0 {
            let hx = hudRectPhys.minX, hy = hudRectPhys.minY
            let sx = hudRectPhys.width / HUDLayout.designW
            let sy = hudRectPhys.height / HUDLayout.designH
            for (bid, rect) in [("btn_next", HUDLayout.btnNext), ("btn_audio", HUDLayout.btnAudio)] {
                let pr = CGRect(x: hx + rect.minX * sx, y: hy + rect.minY * sy, width: rect.width * sx, height: rect.height * sy)
                desiredHits.append((bid, toGlobalAppKit(pr)))
            }
        }
        if includeCards {
            for (i, slot) in cardSlotsPhys.enumerated() {
                desiredHits.append(("card_\(i)", toGlobalAppKit(slot)))
            }
        }

        let keepIDs = Set(desiredHits.map(\.id))
        for (id, panel) in cardHitPanels where !keepIDs.contains(id) {
            panel.close()
            cardHitPanels.removeValue(forKey: id)
        }

        for item in desiredHits {
            if let existing = cardHitPanels[item.id] {
                existing.level = hitLevel
                existing.setFrame(item.frame, display: true)
                if let hv = existing.contentView as? RegionHitView {
                    hv.frame = NSRect(origin: .zero, size: item.frame.size)
                    hv.onClick = { [weak self] id in self?.onAction?(id) }
                    hv.onHoverChanged = { [weak self] id in self?.onHoverChanged?(id) }
                    hv.onPressChanged = { [weak self] id in self?.onPressChanged?(id) }
                }
                existing.orderFront(nil)
            } else {
                let p = NonActivatingHitPanel(
                    contentRect: item.frame,
                    styleMask: [.borderless, .nonactivatingPanel],
                    backing: .buffered,
                    defer: false,
                    screen: nil
                )
                p.setFrame(item.frame, display: false)
                p.level = hitLevel
                p.collectionBehavior = [.canJoinAllSpaces, .stationary, .ignoresCycle, .fullScreenAuxiliary]
                p.isOpaque = false
                p.backgroundColor = .clear
                p.hasShadow = false
                p.ignoresMouseEvents = false
                p.isReleasedWhenClosed = false
                p.hidesOnDeactivate = false

                let hv = RegionHitView(frame: NSRect(origin: .zero, size: item.frame.size), regionID: item.id)
                hv.autoresizingMask = [.width, .height]
                hv.onClick = { [weak self] id in self?.onAction?(id) }
                hv.onHoverChanged = { [weak self] id in self?.onHoverChanged?(id) }
                hv.onPressChanged = { [weak self] id in self?.onPressChanged?(id) }
                p.contentView = hv
                p.orderFront(nil)
                cardHitPanels[item.id] = p
            }
        }
    }

    public func updateGlassStyles(
        settings: AppSettings,
        theme: ThemeSpec?,
        alerts: TelemetryState.AlertsState?,
        videoMuted: Bool,
        hasAudibleMedia: Bool,
        streamEnded: Bool
    ) {
        #if HAS_MACOS_26_SDK
        guard usingNativeGlassPanels, #available(macOS 26.0, *) else { return }
        let darkMode = (theme?.mode.lowercased() ?? "dark") != "light"
        let styleKey = settings.glass.style.lowercased()
        let warnRGB = ColorMath.hexToRGB(theme?.warning ?? settings.theme.warning)
        let critRGB = ColorMath.hexToRGB(theme?.critical ?? settings.theme.critical)
        let accRGB = ColorMath.hexToRGB(theme?.accent ?? settings.theme.accent)
        let warnColor = NSColor(srgbRed: warnRGB.r / 255.0, green: warnRGB.g / 255.0, blue: warnRGB.b / 255.0, alpha: 0.24)
        let critColor = NSColor(srgbRed: critRGB.r / 255.0, green: critRGB.g / 255.0, blue: critRGB.b / 255.0, alpha: 0.32)
        let accTint = NSColor(srgbRed: accRGB.r / 255.0, green: accRGB.g / 255.0, blue: accRGB.b / 255.0, alpha: 0.20)
        let frostedTint = darkMode
            ? NSColor(srgbRed: 0.05, green: 0.07, blue: 0.10, alpha: 0.24)
            : NSColor(srgbRed: 0.96, green: 0.98, blue: 1.0, alpha: 0.26)

        let cpuLevel = alerts?.cpu ?? "normal"
        let tempLevel = alerts?.temperature ?? "normal"
        let cpuAlert = (cpuLevel == "critical" || tempLevel == "critical")
            ? "critical"
            : ((cpuLevel == "warning" || tempLevel == "warning") ? "warning" : "normal")
        let ramAlert = alerts?.ram ?? "normal"

        let btnMode = VideoPlaybackPolicy.rightButtonMode(streamEnded: streamEnded, hasAudibleMedia: hasAudibleMedia, videoMuted: videoMuted)

        for def in HUDLayout.glassCards {
            guard let gv = glassViews[def.id] as? NSGlassEffectView else { continue }
            var tint: NSColor? = (styleKey == "frosted") ? frostedTint : nil
            var alpha: CGFloat = 1.0

            if def.id == "cpu" {
                if cpuAlert == "critical" { tint = critColor }
                else if cpuAlert == "warning" { tint = warnColor }
            } else if def.id == "ram" {
                if ramAlert == "critical" { tint = critColor }
                else if ramAlert == "warning" { tint = warnColor }
            } else if def.id == "btn_audio" {
                switch btnMode {
                case .replay, .soundOn:
                    tint = accTint
                    alpha = 1.0
                case .soundOff:
                    alpha = 1.0
                case .disabled:
                    alpha = 0.56
                }
            }

            gv.style = (styleKey == "clear") ? .clear : .regular
            gv.tintColor = tint
            gv.alphaValue = alpha
        }
        #endif
    }

    public func updateGlassBackdrop(_ compositedWash: CGImage?) {
        guard usingNativeGlassPanels, let wash = compositedWash else { return }
        let ww = CGFloat(wash.width)
        let wh = CGFloat(wash.height)
        for (id, norm) in glassRectsNorm {
            guard let backdrop = glassBackdrops[id] else { continue }
            let crop = CGRect(
                x: max(0, norm.minX * ww),
                y: max(0, norm.minY * wh),
                width: max(2, norm.width * ww),
                height: max(2, norm.height * wh)
            ).intersection(CGRect(x: 0, y: 0, width: ww, height: wh))
            if let sub = wash.cropping(to: crop) {
                backdrop.image = NSImage(cgImage: sub, size: backdrop.bounds.size)
            }
        }
    }

    public func updateGlassSlices(_ slices: [String: CGImage]) {
        guard usingNativeGlassPanels else { return }
        for (id, cg) in slices {
            if let content = glassContents[id] {
                content.imageView.image = NSImage(cgImage: cg, size: content.imageView.bounds.size)
            }
        }
    }

    public func close() {
        for p in glassPanels.values { p.close() }
        glassPanels.removeAll()
        glassViews.removeAll()
        glassBackdrops.removeAll()
        glassContents.removeAll()
        glassRectsNorm.removeAll()
        for p in cardHitPanels.values { p.close() }
        cardHitPanels.removeAll()
    }
}
