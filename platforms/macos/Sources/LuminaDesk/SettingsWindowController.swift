import Foundation
import AppKit
import Photos
import ServiceManagement
import LuminaDeskCore

// MARK: - Helper Views (Flipped scroll container + Rounded dark card)

private final class FlippedDocumentView: NSView {
    override var isFlipped: Bool { true }
}

private final class CardBoxView: NSView {
    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        wantsLayer = true
        layer?.backgroundColor = NSColor(srgbRed: 0.125, green: 0.145, blue: 0.180, alpha: 1.0).cgColor
        layer?.cornerRadius = 12
        layer?.borderWidth = 1.0
        layer?.borderColor = NSColor(srgbRed: 0.184, green: 0.216, blue: 0.275, alpha: 1.0).cgColor
    }
    required init?(coder: NSCoder) { fatalError("init(coder:) not supported") }
}

private final class HelpButton: NSButton {
    let helpTitle: String
    let helpBody: String

    init(title: String, body: String, target: AnyObject, action: Selector) {
        self.helpTitle = title
        self.helpBody = body
        super.init(frame: .zero)
        self.bezelStyle = .inline
        self.isBordered = false
        self.image = NSImage(systemSymbolName: "questionmark.circle.fill", accessibilityDescription: "Help for \(title)")
        self.contentTintColor = NSColor(srgbRed: 0.23, green: 0.62, blue: 1.0, alpha: 1.0)
        self.target = target
        self.action = action
        self.toolTip = "Click for help"
        self.translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([
            widthAnchor.constraint(equalToConstant: 20),
            heightAnchor.constraint(equalToConstant: 20),
        ])
    }
    required init?(coder: NSCoder) { fatalError("init(coder:) not supported") }
}

// MARK: - macOS Native Dark Settings Window (Windows-Parity Structure + Per-Setting Help Popovers)

@MainActor
public final class SettingsWindowController: NSWindowController {
    private var settings: AppSettings
    private let onApply: (AppSettings, Bool) -> Void
    private var helpPopover: NSPopover?

    // Colors matching core/settings_ui.py
    private let bgColor = NSColor(srgbRed: 0.086, green: 0.098, blue: 0.122, alpha: 1.0)
    private let footerColor = NSColor(srgbRed: 0.106, green: 0.125, blue: 0.157, alpha: 1.0)
    private let borderColor = NSColor(srgbRed: 0.184, green: 0.216, blue: 0.275, alpha: 1.0)
    private let accentColor = NSColor(srgbRed: 0.455, green: 0.725, blue: 1.0, alpha: 1.0)
    private let successColor = NSColor(srgbRed: 0.431, green: 0.906, blue: 0.718, alpha: 1.0)
    private let warnColor = NSColor(srgbRed: 0.984, green: 0.749, blue: 0.141, alpha: 1.0)

    // Controls
    private var monitorPopups: [String: NSPopUpButton] = [:]
    private var connectedMonitorIDs: [String] = []
    private let syncGalleryCheck = NSButton(checkboxWithTitle: "Sync the same photo group across monitors", target: nil, action: nil)

    private let sourcePopup = NSPopUpButton()
    private let authLabel = NSTextField(labelWithString: "")
    private let includeVideosCheck = NSButton(checkboxWithTitle: "Include videos in collage (.MOV / .MP4)", target: nil, action: nil)
    private let videoChanceSlider = NSSlider(value: 22, minValue: 0, maxValue: 100, target: nil, action: nil)
    private let videoChanceLabel = NSTextField(labelWithString: "22%")
    private let maxVidPopup = NSPopUpButton()
    private let boomerangCheck = NSButton(checkboxWithTitle: "Loop short clips & Live Photos silently", target: nil, action: nil)
    private let boomerangSlider = NSSlider(value: 5, minValue: 1, maxValue: 15, target: nil, action: nil)
    private let boomerangLabel = NSTextField(labelWithString: "<= 5s")
    private let allowCardClicksCheck = NSButton(checkboxWithTitle: "Allow clicking photo cards on desktop", target: nil, action: nil)

    // macOS-only iCloud & Media Quality controls (isolated in dedicated card)
    private let icloudHintLabel = NSTextField(labelWithString: "Applies when Photo Source is set to Apple Photos Library (iCloud).")
    private let icloudPhotoPopup = NSPopUpButton()
    private let icloudVideoPopup = NSPopUpButton()

    private var weightSliders: [NSSlider] = []
    private var weightPctLabels: [NSTextField] = []

    private let glassPopup = NSPopUpButton()
    private let glassBackendPopup = NSPopUpButton()
    private let sdrCompatCheck = NSButton(checkboxWithTitle: "External non-HDR display fix (Mac mini / standard monitor)", target: nil, action: nil)
    private let adaptiveCheck = NSButton(checkboxWithTitle: "Match background colors to current photos", target: nil, action: nil)
    private let intervalField = NSTextField(string: "600")
    private let crossfadeField = NSTextField(string: "1400")

    private let loginCheck = NSButton(checkboxWithTitle: "Start LuminaDesk automatically at login", target: nil, action: nil)
    private let weatherCheck = NSButton(checkboxWithTitle: "Show weather & air quality", target: nil, action: nil)
    private let musicCheck = NSButton(checkboxWithTitle: "Show now playing music (Apple Music / Spotify)", target: nil, action: nil)

    private let statusLabel = NSTextField(labelWithString: "Click Apply & Save or OK to update immediately. Click any blue ? for details.")

    private static let modeKeys = ["hud_and_gallery", "gallery_only", "off"]
    private static let modeTitles = [
        "HUD + Photo Collage",
        "Full-Bleed Collage Only (Zero HUD)",
        "Off (Keep Native Wallpaper)",
    ]

    public init(settings: AppSettings, onApply: @escaping (AppSettings, Bool) -> Void) {
        self.settings = settings
        self.onApply = onApply

        let win = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 700, height: 780),
            styleMask: [.titled, .closable, .resizable, .miniaturizable],
            backing: .buffered,
            defer: false
        )
        win.title = "LuminaDesk Settings"
        win.appearance = NSAppearance(named: .darkAqua)
        win.backgroundColor = NSColor(srgbRed: 0.086, green: 0.098, blue: 0.122, alpha: 1.0)
        win.minSize = NSSize(width: 600, height: 520)
        win.center()
        win.isReleasedWhenClosed = false
        super.init(window: win)

        buildUI()
        syncFromSettings()
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) not supported")
    }

    // MARK: - Build Layout (Pinned Header + Scrollable Cards + Pinned Footer)

    private func buildUI() {
        guard let root = window?.contentView else { return }
        root.wantsLayer = true
        root.layer?.backgroundColor = bgColor.cgColor

        // 1. Pinned Header
        let header = NSView()
        header.translatesAutoresizingMaskIntoConstraints = false
        root.addSubview(header)
        let titleLbl = NSTextField(labelWithString: "LuminaDesk Settings")
        titleLbl.font = .systemFont(ofSize: 19, weight: .bold)
        titleLbl.textColor = .white
        titleLbl.translatesAutoresizingMaskIntoConstraints = false
        let subLbl = NSTextField(labelWithString: "macOS Native · iCloud Photos · Liquid Glass")
        subLbl.font = .systemFont(ofSize: 12, weight: .medium)
        subLbl.textColor = .secondaryLabelColor
        subLbl.translatesAutoresizingMaskIntoConstraints = false
        header.addSubview(titleLbl)
        header.addSubview(subLbl)

        // 2. Pinned Footer
        let divider = NSView()
        divider.wantsLayer = true
        divider.layer?.backgroundColor = borderColor.cgColor
        divider.translatesAutoresizingMaskIntoConstraints = false
        root.addSubview(divider)

        let footer = NSView()
        footer.wantsLayer = true
        footer.layer?.backgroundColor = footerColor.cgColor
        footer.translatesAutoresizingMaskIntoConstraints = false
        root.addSubview(footer)

        statusLabel.font = .systemFont(ofSize: 11.5)
        statusLabel.textColor = .secondaryLabelColor
        statusLabel.lineBreakMode = .byTruncatingTail
        statusLabel.translatesAutoresizingMaskIntoConstraints = false
        footer.addSubview(statusLabel)

        let openCacheBtn = NSButton(title: "Open Cache / Log", target: self, action: #selector(openCache))
        let closeBtn = NSButton(title: "Close", target: self, action: #selector(closeClicked))
        let okBtn = NSButton(title: "OK", target: self, action: #selector(okClicked))
        let applyBtn = NSButton(title: "Apply & Save", target: self, action: #selector(applyClicked))
        applyBtn.keyEquivalent = "\r"
        applyBtn.bezelStyle = .rounded
        applyBtn.hasDestructiveAction = false

        let btnBar = NSStackView(views: [openCacheBtn, NSView(), applyBtn, okBtn, closeBtn])
        btnBar.orientation = .horizontal
        btnBar.spacing = 8
        btnBar.translatesAutoresizingMaskIntoConstraints = false
        footer.addSubview(btnBar)

        // 3. Scrollable Body
        let scroll = NSScrollView()
        scroll.hasVerticalScroller = true
        scroll.drawsBackground = false
        scroll.translatesAutoresizingMaskIntoConstraints = false
        root.addSubview(scroll)

        let docView = FlippedDocumentView()
        docView.translatesAutoresizingMaskIntoConstraints = false
        scroll.documentView = docView

        let bodyStack = NSStackView()
        bodyStack.orientation = .vertical
        bodyStack.alignment = .leading
        bodyStack.spacing = 12
        bodyStack.edgeInsets = NSEdgeInsets(top: 6, left: 18, bottom: 16, right: 18)
        bodyStack.translatesAutoresizingMaskIntoConstraints = false
        docView.addSubview(bodyStack)

        NSLayoutConstraint.activate([
            header.topAnchor.constraint(equalTo: root.topAnchor),
            header.leadingAnchor.constraint(equalTo: root.leadingAnchor),
            header.trailingAnchor.constraint(equalTo: root.trailingAnchor),
            header.heightAnchor.constraint(equalToConstant: 52),
            titleLbl.leadingAnchor.constraint(equalTo: header.leadingAnchor, constant: 20),
            titleLbl.centerYAnchor.constraint(equalTo: header.centerYAnchor),
            subLbl.trailingAnchor.constraint(equalTo: header.trailingAnchor, constant: -20),
            subLbl.centerYAnchor.constraint(equalTo: header.centerYAnchor),

            footer.bottomAnchor.constraint(equalTo: root.bottomAnchor),
            footer.leadingAnchor.constraint(equalTo: root.leadingAnchor),
            footer.trailingAnchor.constraint(equalTo: root.trailingAnchor),
            divider.bottomAnchor.constraint(equalTo: footer.topAnchor),
            divider.leadingAnchor.constraint(equalTo: root.leadingAnchor),
            divider.trailingAnchor.constraint(equalTo: root.trailingAnchor),
            divider.heightAnchor.constraint(equalToConstant: 1),

            statusLabel.topAnchor.constraint(equalTo: footer.topAnchor, constant: 10),
            statusLabel.leadingAnchor.constraint(equalTo: footer.leadingAnchor, constant: 20),
            statusLabel.trailingAnchor.constraint(equalTo: footer.trailingAnchor, constant: -20),
            btnBar.topAnchor.constraint(equalTo: statusLabel.bottomAnchor, constant: 10),
            btnBar.leadingAnchor.constraint(equalTo: footer.leadingAnchor, constant: 20),
            btnBar.trailingAnchor.constraint(equalTo: footer.trailingAnchor, constant: -20),
            btnBar.bottomAnchor.constraint(equalTo: footer.bottomAnchor, constant: -12),

            scroll.topAnchor.constraint(equalTo: header.bottomAnchor),
            scroll.leadingAnchor.constraint(equalTo: root.leadingAnchor),
            scroll.trailingAnchor.constraint(equalTo: root.trailingAnchor),
            scroll.bottomAnchor.constraint(equalTo: divider.topAnchor),

            docView.topAnchor.constraint(equalTo: scroll.contentView.topAnchor),
            docView.leadingAnchor.constraint(equalTo: scroll.contentView.leadingAnchor),
            docView.trailingAnchor.constraint(equalTo: scroll.contentView.trailingAnchor),
            docView.widthAnchor.constraint(equalTo: scroll.contentView.widthAnchor),

            bodyStack.topAnchor.constraint(equalTo: docView.topAnchor),
            bodyStack.leadingAnchor.constraint(equalTo: docView.leadingAnchor),
            bodyStack.trailingAnchor.constraint(equalTo: docView.trailingAnchor),
            bodyStack.bottomAnchor.constraint(equalTo: docView.bottomAnchor),
        ])

        // Helpers
        func makeCard(_ title: String) -> NSStackView {
            let box = CardBoxView()
            let inner = NSStackView()
            inner.orientation = .vertical
            inner.alignment = .leading
            inner.spacing = 8
            inner.edgeInsets = NSEdgeInsets(top: 12, left: 16, bottom: 12, right: 16)
            inner.translatesAutoresizingMaskIntoConstraints = false
            box.addSubview(inner)
            NSLayoutConstraint.activate([
                inner.topAnchor.constraint(equalTo: box.topAnchor),
                inner.leadingAnchor.constraint(equalTo: box.leadingAnchor),
                inner.trailingAnchor.constraint(equalTo: box.trailingAnchor),
                inner.bottomAnchor.constraint(equalTo: box.bottomAnchor),
            ])
            let sec = NSTextField(labelWithString: title)
            sec.font = .systemFont(ofSize: 12.5, weight: .semibold)
            sec.textColor = accentColor
            inner.addArrangedSubview(sec)
            bodyStack.addArrangedSubview(box)
            box.translatesAutoresizingMaskIntoConstraints = false
            box.widthAnchor.constraint(equalTo: bodyStack.widthAnchor, constant: -36).isActive = true
            return inner
        }

        func makeHelp(_ title: String, _ body: String) -> HelpButton {
            return HelpButton(title: title, body: body, target: self, action: #selector(showHelp(_:)))
        }

        func addLabeledRow(to stack: NSStackView, label: String, control: NSView, helpTitle: String, helpBody: String, labelWidth: CGFloat = 148) {
            let lbl = NSTextField(labelWithString: label)
            lbl.font = .systemFont(ofSize: 12.5, weight: .medium)
            lbl.textColor = .labelColor
            lbl.translatesAutoresizingMaskIntoConstraints = false
            lbl.widthAnchor.constraint(equalToConstant: labelWidth).isActive = true
            control.setContentHuggingPriority(.defaultLow, for: .horizontal)
            control.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)

            let help = makeHelp(helpTitle, helpBody)
            let row = NSStackView(views: [lbl, control, help])
            row.orientation = .horizontal
            row.alignment = .centerY
            row.spacing = 8
            stack.addArrangedSubview(row)
            row.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -32).isActive = true
        }

        func addCheckRow(to stack: NSStackView, check: NSButton, helpTitle: String, helpBody: String) {
            let help = makeHelp(helpTitle, helpBody)
            let spacer = NSView()
            let row = NSStackView(views: [check, spacer, help])
            row.orientation = .horizontal
            row.alignment = .centerY
            row.spacing = 8
            stack.addArrangedSubview(row)
            row.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -32).isActive = true
        }

        // ---- Card 1: Multi-Monitor Layout ----
        let cMon = makeCard("Multi-Monitor Layout")
        let orderedScreens = NSScreen.screens.sorted { a, b in
            let aMain = (a.frame.origin == .zero)
            let bMain = (b.frame.origin == .zero)
            if aMain != bMain { return aMain }
            if a.frame.minX != b.frame.minX { return a.frame.minX < b.frame.minX }
            return a.frame.minY < b.frame.minY
        }
        connectedMonitorIDs.removeAll()
        monitorPopups.removeAll()
        for (i, s) in orderedScreens.enumerated() {
            let mid = "DISPLAY\(i + 1)"
            connectedMonitorIDs.append(mid)
            let pxW = Int(round(s.frame.width * max(1, s.backingScaleFactor)))
            let pxH = Int(round(s.frame.height * max(1, s.backingScaleFactor)))
            let edr = max(1.0, s.maximumExtendedDynamicRangeColorComponentValue)
            let hdrTag = edr > 1.05 ? "HDR" : "SDR"
            let popup = NSPopUpButton()
            popup.addItems(withTitles: Self.modeTitles)
            monitorPopups[mid] = popup
            addLabeledRow(
                to: cMon,
                label: "\(mid) · \(pxW)×\(pxH) · \(hdrTag)",
                control: popup,
                helpTitle: "\(mid) Display Mode (\(s.localizedName))",
                helpBody: "• HUD + Photo Collage: Shows the clock, weather, system stats, and photo info on the left with your photo collage on the right.\n• Full-Bleed Collage Only: Fills the entire screen with photos and no side panel (great for a second display).\n• Off: Leaves your regular macOS wallpaper untouched.\n\nOnly one video plays at a time across all displays so audio never overlaps.",
                labelWidth: 235
            )
        }
        let syncHelp = makeHelp(
            "Sync Photos Across Monitors",
            "• Off (default): Each monitor picks and rotates its own independent set of photos.\n• On: All monitors show the same photo group at the same time (tailored to each screen's shape). If a video is included, it only plays motion on the main display."
        )
        var syncViews: [NSView] = [syncGalleryCheck, NSView()]
        if orderedScreens.count >= 2 {
            let swapBtn = NSButton(title: "Swap Monitor Modes", target: self, action: #selector(swapMonitors))
            swapBtn.bezelStyle = .rounded
            syncViews.append(swapBtn)
        }
        syncViews.append(syncHelp)
        let syncRow = NSStackView(views: syncViews)
        syncRow.orientation = .horizontal
        syncRow.alignment = .centerY
        syncRow.spacing = 8
        cMon.addArrangedSubview(syncRow)
        syncRow.widthAnchor.constraint(equalTo: cMon.widthAnchor, constant: -32).isActive = true

        // ---- Card 2: Photo Source & Videos (Cross-Platform) ----
        let cGal = makeCard("Photo Source & Videos")

        sourcePopup.addItems(withTitles: ["Apple Photos Library (iCloud)", "Built-in Sample Photos", "Custom Folder"])
        sourcePopup.target = self
        sourcePopup.action = #selector(sourcePopupChanged)
        addLabeledRow(
            to: cGal,
            label: "Photo Source",
            control: sourcePopup,
            helpTitle: "Where Photos Come From",
            helpBody: "• Apple Photos Library (iCloud): Reads directly from the macOS Photos app, including iCloud libraries. Opens quickly without copying your whole library.\n• Built-in Sample Photos: Uses included demo photos for testing.\n• Custom Folder: Picks photos and videos from any folder on your Mac."
        )

        authLabel.font = .systemFont(ofSize: 11.5)
        authLabel.textColor = .tertiaryLabelColor
        let authBtn = NSButton(title: "Grant Photos Access", target: self, action: #selector(requestPhotos))
        let folderBtn = NSButton(title: "Choose Folder…", target: self, action: #selector(chooseFolder))
        let authHelp = makeHelp(
            "Photos Permission & Folder",
            "• Grant Photos Access: Lets LuminaDesk display pictures and videos from your Apple Photos app. If the app is rebuilt during development, macOS may ask you to allow access once again.\n• Choose Folder…: Selects a local folder when using the Custom Folder source."
        )
        let authRow = NSStackView(views: [authLabel, NSView(), authBtn, folderBtn, authHelp])
        authRow.orientation = .horizontal
        authRow.alignment = .centerY
        authRow.spacing = 8
        cGal.addArrangedSubview(authRow)
        authRow.widthAnchor.constraint(equalTo: cGal.widthAnchor, constant: -32).isActive = true

        addCheckRow(
            to: cGal,
            check: includeVideosCheck,
            helpTitle: "Include Videos in Collage",
            helpBody: "Occasionally mixes one .MOV or .MP4 video into your photo wall (at most one video plays across all screens at a time).\n• Videos already saved on this Mac loop smoothly with no extra downloads.\n• iCloud-only videos show a still preview first, stream once from iCloud, then return to the preview with a Replay Video button so they don't keep using bandwidth."
        )

        videoChanceSlider.target = self
        videoChanceSlider.action = #selector(videoChanceChanged)
        videoChanceLabel.font = .monospacedDigitSystemFont(ofSize: 12, weight: .semibold)
        videoChanceLabel.textColor = accentColor
        videoChanceLabel.alignment = .right
        videoChanceLabel.widthAnchor.constraint(equalToConstant: 44).isActive = true
        let vidRowInner = NSStackView(views: [videoChanceSlider, videoChanceLabel])
        vidRowInner.orientation = .horizontal
        vidRowInner.spacing = 8
        addLabeledRow(
            to: cGal,
            label: "Video Chance",
            control: vidRowInner,
            helpTitle: "How Often Videos Appear",
            helpBody: "Sets the chance (0–100%) that a video is included each time the collage changes (default: 22%). Set to 0% to show only still photos."
        )

        maxVidPopup.addItems(withTitles: ["3 min max", "10 min max (default)", "30 min max", "Unlimited"])
        addLabeledRow(
            to: cGal,
            label: "Max Video Length",
            control: maxVidPopup,
            helpTitle: "Skip Very Long Videos",
            helpBody: "Videos longer than this limit are skipped automatically (default: 10 minutes). This keeps streaming snappy and avoids buffering very large clips."
        )

        addCheckRow(
            to: cGal,
            check: boomerangCheck,
            helpTitle: "Silent Looping for Short Clips",
            helpBody: "Brief clips and Live Photos shorter than the limit below always play silently, keeping your desktop calm while still feeling alive."
        )

        boomerangSlider.target = self
        boomerangSlider.action = #selector(boomerangChanged)
        boomerangLabel.font = .monospacedDigitSystemFont(ofSize: 12, weight: .semibold)
        boomerangLabel.textColor = accentColor
        boomerangLabel.alignment = .right
        boomerangLabel.widthAnchor.constraint(equalToConstant: 52).isActive = true
        let boomRowInner = NSStackView(views: [boomerangSlider, boomerangLabel])
        boomRowInner.orientation = .horizontal
        boomRowInner.spacing = 8
        addLabeledRow(
            to: cGal,
            label: "Short Clip Limit",
            control: boomRowInner,
            helpTitle: "Short Clip Length Cutoff",
            helpBody: "Any video shorter than or equal to this duration (1–15 seconds, default: 5s) is treated as a silent looping clip."
        )

        addCheckRow(
            to: cGal,
            check: allowCardClicksCheck,
            helpTitle: "Clickable Desktop Photo Cards",
            helpBody: "• On (default): Clicking any photo card selects it to view its date, location, and camera details without hiding your open windows to reveal the desktop.\n• Off: Leaves the photo area completely click-through, which is handy if you keep desktop files placed over that side of the screen."
        )

        // ---- Card 3: iCloud Photos & Media Quality (macOS Exclusive) ----
        let cCloud = makeCard("iCloud Photos & Media Quality (macOS)")
        icloudHintLabel.font = .systemFont(ofSize: 11.5)
        icloudHintLabel.textColor = .secondaryLabelColor
        cCloud.addArrangedSubview(icloudHintLabel)

        icloudPhotoPopup.addItems(withTitles: [
            "Download full originals (HDR + EXIF · default)",
            "Use screen-sized cache only (save data & SSD)",
        ])
        addLabeledRow(
            to: cCloud,
            label: "iCloud Photo Quality",
            control: icloudPhotoPopup,
            helpTitle: "iCloud Photo Originals vs Cache",
            helpBody: "For everyday use, the difference in SSD wear and storage is usually small with either option.\n\n• Download full originals (default): Downloads full original files as needed so every photo displays complete HDR highlights, full camera details (lens, aperture, shutter, ISO), and the ORIGINAL badge. Trade-off: uses more temporary Photos cache and network data for iCloud-only photos.\n• Use screen-sized cache only: Still shows crisp screen-sized photos, but skips downloading full originals for iCloud-only photos (marked CACHED on the HUD). Useful on metered connections or tight disk space."
        )

        icloudVideoPopup.addItems(withTitles: [
            "Stream 720p preview (fast, plays once · default)",
            "Download full original video (full quality & HDR, loops locally)",
        ])
        addLabeledRow(
            to: cCloud,
            label: "iCloud Video Playback",
            control: icloudVideoPopup,
            helpTitle: "iCloud Video Streaming vs Full Original",
            helpBody: "Controls how iCloud-only videos (not yet stored on this Mac) are played:\n\n• Stream 720p preview (default): Starts quickly with low data use, displays the STREAM badge in balanced SDR colors, plays once, then returns to the still preview with a Replay Video button.\n• Download full original video: Shows the still preview first while downloading the full original file in the background (progress shown as DL % on the HUD). Switching photos cancels any unfinished download immediately. Once ready, it switches to the ORIGINAL badge, supports native HDR on HDR displays, and loops seamlessly from local cache.\n\nTrade-off: Original videos can be large (100–500 MB+); pairing with a 3–10 min Max Video Length is recommended."
        )

        // ---- Card 3: Collage Photo Count (1–6 Photos) ----
        let cCnt = makeCard("Collage Photo Count (1–6 Photos · Auto-Normalized)")
        let cntNote = NSTextField(labelWithString: "Drag sliders to adjust how often each count appears. Percentages always add up to 100%. Set a slider to 0 to turn it off.")
        cntNote.font = .systemFont(ofSize: 11.5)
        cntNote.textColor = .secondaryLabelColor
        let cntNoteRow = NSStackView(views: [cntNote, NSView(), makeHelp(
            "Photo Count Sliders",
            "Controls how often LuminaDesk shows 1 through 6 photos at a time. Higher sliders appear more often; setting a slider to 0 disables that layout count."
        )])
        cntNoteRow.orientation = .horizontal
        cntNoteRow.alignment = .centerY
        cntNoteRow.spacing = 8
        cCnt.addArrangedSubview(cntNoteRow)
        cntNoteRow.widthAnchor.constraint(equalTo: cCnt.widthAnchor, constant: -32).isActive = true

        weightSliders.removeAll()
        weightPctLabels.removeAll()
        for i in 0..<6 {
            let lbl = NSTextField(labelWithString: i == 0 ? "1 Photo" : "\(i + 1) Photos")
            lbl.font = .systemFont(ofSize: 12.5, weight: .medium)
            lbl.widthAnchor.constraint(equalToConstant: 72).isActive = true
            let sl = NSSlider(value: 20, minValue: 0, maxValue: 100, target: self, action: #selector(weightSliderChanged))
            let pct = NSTextField(labelWithString: "0%")
            pct.font = .monospacedDigitSystemFont(ofSize: 12, weight: .semibold)
            pct.textColor = accentColor
            pct.alignment = .right
            pct.widthAnchor.constraint(equalToConstant: 50).isActive = true
            weightSliders.append(sl)
            weightPctLabels.append(pct)
            let row = NSStackView(views: [lbl, sl, pct])
            row.orientation = .horizontal
            row.alignment = .centerY
            row.spacing = 10
            cCnt.addArrangedSubview(row)
            row.widthAnchor.constraint(equalTo: cCnt.widthAnchor, constant: -32).isActive = true
        }

        let pBalanced = NSButton(title: "Balanced (1–6)", target: self, action: #selector(presetBalanced))
        let pSingle = NSButton(title: "Single Focus", target: self, action: #selector(presetSingle))
        let pWall = NSButton(title: "Gallery Wall (3–6)", target: self, action: #selector(presetWall))
        let presetHelp = makeHelp(
            "Layout Presets",
            "Quick starting mixes for collage density:\n• Balanced (1–6): Everyday variety (default [20, 30, 22, 14, 9, 5]).\n• Single Focus: Mostly 1–2 large feature photos.\n• Gallery Wall (3–6): Always shows 3 to 6 photos together."
        )
        let presetRow = NSStackView(views: [NSTextField(labelWithString: "Presets:"), pBalanced, pSingle, pWall, NSView(), presetHelp])
        presetRow.orientation = .horizontal
        presetRow.alignment = .centerY
        presetRow.spacing = 6
        cCnt.addArrangedSubview(presetRow)
        presetRow.widthAnchor.constraint(equalTo: cCnt.widthAnchor, constant: -32).isActive = true

        // ---- Card 4: Appearance, Glass & Timing ----
        let cApp = makeCard("Appearance, Glass & Timing")

        glassPopup.addItems(withTitles: ["Regular (Balanced)", "Clear (Airy)", "Frosted (Higher Contrast)"])
        addLabeledRow(
            to: cApp,
            label: "Glass Style",
            control: glassPopup,
            helpTitle: "Card Glass Appearance",
            helpBody: "• Clear: Uses Apple's clearest native glass style for the most airy, transparent look.\n• Regular (default): Uses Apple's standard native frosted glass with no extra tint.\n• Frosted: Uses Apple's standard native glass plus a subtle tinted layer to make text easier to read in bright rooms."
        )

        glassBackendPopup.addItems(withTitles: ["Apple Native Glass", "Cross-Platform Shader"])
        addLabeledRow(
            to: cApp,
            label: "Glass Engine",
            control: glassBackendPopup,
            helpTitle: "How Glass Cards Are Drawn",
            helpBody: "• Apple Native Glass (default): Uses macOS's built-in Liquid Glass panels with native click feedback and low power use.\n• Cross-Platform Shader: Uses LuminaDesk's custom glass effect (similar to the Windows version) with cursor-reactive edge highlights."
        )

        addCheckRow(
            to: cApp,
            check: sdrCompatCheck,
            helpTitle: "External Non-HDR Display Fix",
            helpBody: "Keep this OFF on MacBook screens and HDR monitors for the most accurate natural brightness.\nOnly turn it ON if you connect a Mac mini or MacBook to a standard non-HDR external monitor and photos look overly bright or washed out."
        )

        addCheckRow(
            to: cApp,
            check: adaptiveCheck,
            helpTitle: "Adaptive Background Colors",
            helpBody: "Automatically picks harmonious colors from the current photo group to create a smooth background gradient behind the collage and glass cards."
        )

        intervalField.widthAnchor.constraint(equalToConstant: 84).isActive = true
        let intervalRowInner = NSStackView(views: [intervalField, NSTextField(labelWithString: "seconds"), NSView()])
        intervalRowInner.orientation = .horizontal
        intervalRowInner.alignment = .centerY
        intervalRowInner.spacing = 6
        addLabeledRow(
            to: cApp,
            label: "Change Photos Every",
            control: intervalRowInner,
            helpTitle: "Slideshow Rotation Interval",
            helpBody: "How long each photo group stays on screen before rotating (15–7200 seconds; default: 600s = 10 minutes). Longer intervals save battery, bandwidth, and disk writes."
        )

        crossfadeField.widthAnchor.constraint(equalToConstant: 84).isActive = true
        let fadeRowInner = NSStackView(views: [crossfadeField, NSTextField(labelWithString: "ms"), NSView()])
        fadeRowInner.orientation = .horizontal
        fadeRowInner.alignment = .centerY
        fadeRowInner.spacing = 6
        addLabeledRow(
            to: cApp,
            label: "Fade Duration",
            control: fadeRowInner,
            helpTitle: "Transition Fade Length",
            helpBody: "How smoothly one photo group fades into the next (300–4000 ms; default: 1400 ms). Lower values feel snappier; higher values feel calmer."
        )

        // ---- Card 5: Weather, Music & Startup ----
        let cSys = makeCard("Weather, Music & Startup")
        addCheckRow(
            to: cSys,
            check: loginCheck,
            helpTitle: "Start Automatically at Login",
            helpBody: "Adds LuminaDesk to your macOS login items so it starts automatically when you sign in. Available when running the packaged .app."
        )
        addCheckRow(
            to: cSys,
            check: weatherCheck,
            helpTitle: "Weather & Air Quality",
            helpBody: "Shows local temperature, rain chance, UV, air quality, and sunrise/sunset. If local weather station keys are configured, LuminaDesk uses those first; otherwise it automatically uses free global weather data with no account required."
        )
        addCheckRow(
            to: cSys,
            check: musicCheck,
            helpTitle: "Now Playing Music",
            helpBody: "Displays the current song title, artist, and album from Apple Music or Spotify when music is playing."
        )
    }

    // MARK: - Sync & Actions

    public func syncFromSettings() {
        for (mid, popup) in monitorPopups {
            let def = (mid == "DISPLAY1") ? "hud_and_gallery" : "gallery_only"
            let mode = settings.monitorModes[mid] ?? def
            let idx = Self.modeKeys.firstIndex(of: mode) ?? 0
            popup.selectItem(at: idx)
        }
        syncGalleryCheck.state = settings.syncGallery ? .on : .off

        switch settings.photoFrame.sourceMode.lowercased() {
        case "photos_library": sourcePopup.selectItem(at: 0)
        case "folder":
            sourcePopup.selectItem(at: settings.photoFrame.sourceDir == "assets/demo/photos" ? 1 : 2)
        default:
            sourcePopup.selectItem(at: 0)
        }

        includeVideosCheck.state = settings.photoFrame.includeVideos ? .on : .off
        videoChanceSlider.doubleValue = round(max(0, min(100, settings.photoFrame.videoProbability * 100.0)))
        videoChanceLabel.stringValue = "\(Int(videoChanceSlider.doubleValue))%"

        let mv = settings.photoFrame.maxVideoDurationSeconds
        if mv <= 0 { maxVidPopup.selectItem(at: 3) }
        else if mv <= 200 { maxVidPopup.selectItem(at: 0) }
        else if mv <= 700 { maxVidPopup.selectItem(at: 1) }
        else { maxVidPopup.selectItem(at: 2) }

        boomerangCheck.state = settings.photoFrame.boomerangEnabled ? .on : .off
        boomerangSlider.doubleValue = round(max(1, min(15, settings.photoFrame.boomerangMaxSeconds)))
        boomerangLabel.stringValue = "<= \(Int(boomerangSlider.doubleValue))s"

        allowCardClicksCheck.state = settings.photoFrame.allowCardClicks ? .on : .off
        icloudPhotoPopup.selectItem(at: settings.photoFrame.preferLocalCloudAssets ? 1 : 0)
        icloudVideoPopup.selectItem(at: settings.photoFrame.icloudVideoMode.lowercased() == "original" ? 1 : 0)
        updateICloudControlsEnabled()

        let ws = settings.photoFrame.countWeights
        for i in 0..<6 {
            weightSliders[i].doubleValue = (i < ws.count) ? max(0, ws[i]) : 0
        }
        refreshWeightPercentages()

        switch settings.glass.style.lowercased() {
        case "clear": glassPopup.selectItem(at: 1)
        case "frosted": glassPopup.selectItem(at: 2)
        default: glassPopup.selectItem(at: 0)
        }
        glassBackendPopup.selectItem(at: settings.glass.backend.lowercased() == "metal" ? 1 : 0)
        sdrCompatCheck.state = settings.photoFrame.sdrCompatibilityMode ? .on : .off
        adaptiveCheck.state = settings.photoFrame.adaptiveTheme ? .on : .off
        intervalField.stringValue = "\(Int(settings.photoFrame.intervalSeconds.rounded()))"
        crossfadeField.stringValue = "\(settings.photoFrame.crossfadeMs)"

        weatherCheck.state = settings.weather.enabled ? .on : .off
        musicCheck.state = settings.music.enabled ? .on : .off

        if Bundle.main.bundleURL.pathExtension == "app" {
            loginCheck.isEnabled = true
            loginCheck.state = (SMAppService.mainApp.status == .enabled) ? .on : .off
        } else {
            loginCheck.isEnabled = false
            loginCheck.state = .off
        }
        updateAuthLabel()
    }

    private func refreshWeightPercentages() {
        let raw = weightSliders.map { max(0.0, $0.doubleValue) }
        let sum = raw.reduce(0, +)
        for (i, lbl) in weightPctLabels.enumerated() {
            guard sum > 0 else {
                lbl.stringValue = "0%"
                continue
            }
            let pct = raw[i] * 100.0 / sum
            lbl.stringValue = (pct > 0 && pct < 10) ? String(format: "%.1f%%", pct) : "\(Int(pct.rounded()))%"
        }
    }

    private func updateAuthLabel() {
        switch MediaLibrary.currentPhotosAuthStatus() {
        case .authorized: authLabel.stringValue = "Photos: Full Access"
        case .limited: authLabel.stringValue = "Photos: Limited Access"
        case .denied, .restricted: authLabel.stringValue = "Photos: Denied (Demo fallback)"
        case .notDetermined: authLabel.stringValue = "Photos: Not requested"
        @unknown default: authLabel.stringValue = "Photos: Unknown"
        }
    }

    @objc private func showHelp(_ sender: HelpButton) {
        helpPopover?.close()
        let pop = NSPopover()
        pop.behavior = .transient
        let vc = NSViewController()
        let wrap = NSView()
        wrap.translatesAutoresizingMaskIntoConstraints = false

        let t = NSTextField(labelWithString: sender.helpTitle)
        t.font = .systemFont(ofSize: 13, weight: .bold)
        t.textColor = accentColor
        t.translatesAutoresizingMaskIntoConstraints = false

        let b = NSTextField(wrappingLabelWithString: sender.helpBody)
        b.font = .systemFont(ofSize: 12)
        b.textColor = .labelColor
        b.preferredMaxLayoutWidth = 310
        b.translatesAutoresizingMaskIntoConstraints = false

        wrap.addSubview(t)
        wrap.addSubview(b)
        NSLayoutConstraint.activate([
            t.topAnchor.constraint(equalTo: wrap.topAnchor, constant: 12),
            t.leadingAnchor.constraint(equalTo: wrap.leadingAnchor, constant: 14),
            t.trailingAnchor.constraint(equalTo: wrap.trailingAnchor, constant: -14),
            b.topAnchor.constraint(equalTo: t.bottomAnchor, constant: 6),
            b.leadingAnchor.constraint(equalTo: wrap.leadingAnchor, constant: 14),
            b.trailingAnchor.constraint(equalTo: wrap.trailingAnchor, constant: -14),
            b.bottomAnchor.constraint(equalTo: wrap.bottomAnchor, constant: -12),
            wrap.widthAnchor.constraint(equalToConstant: 340),
        ])
        vc.view = wrap
        vc.view.appearance = NSAppearance(named: .darkAqua)
        pop.contentViewController = vc
        pop.appearance = NSAppearance(named: .darkAqua)
        pop.show(relativeTo: sender.bounds, of: sender, preferredEdge: .maxX)
        self.helpPopover = pop
    }

    @objc private func sourcePopupChanged() {
        updateICloudControlsEnabled()
    }

    private func updateICloudControlsEnabled() {
        let isPhotosLib = (sourcePopup.indexOfSelectedItem == 0)
        icloudPhotoPopup.isEnabled = isPhotosLib
        icloudVideoPopup.isEnabled = isPhotosLib
        icloudHintLabel.stringValue = isPhotosLib
            ? "Applies when Photo Source is set to Apple Photos Library (iCloud)."
            : "Only used when Photo Source is Apple Photos Library (iCloud)."
    }

    @objc private func videoChanceChanged() {
        videoChanceSlider.doubleValue = round(videoChanceSlider.doubleValue)
        videoChanceLabel.stringValue = "\(Int(videoChanceSlider.doubleValue))%"
    }

    @objc private func boomerangChanged() {
        boomerangSlider.doubleValue = round(boomerangSlider.doubleValue)
        boomerangLabel.stringValue = "<= \(Int(boomerangSlider.doubleValue))s"
    }

    @objc private func weightSliderChanged() {
        refreshWeightPercentages()
    }

    @objc private func presetBalanced() {
        applyWeightPreset([20, 30, 22, 14, 9, 5])
    }

    @objc private func presetSingle() {
        applyWeightPreset([65, 25, 10, 0, 0, 0])
    }

    @objc private func presetWall() {
        applyWeightPreset([0, 10, 30, 25, 20, 15])
    }

    private func applyWeightPreset(_ vals: [Double]) {
        for i in 0..<min(6, vals.count) {
            weightSliders[i].doubleValue = vals[i]
        }
        refreshWeightPercentages()
    }

    @objc private func swapMonitors() {
        guard connectedMonitorIDs.count >= 2,
              let p0 = monitorPopups[connectedMonitorIDs[0]],
              let p1 = monitorPopups[connectedMonitorIDs[1]] else { return }
        let idx0 = p0.indexOfSelectedItem
        p0.selectItem(at: p1.indexOfSelectedItem)
        p1.selectItem(at: idx0)
    }

    @objc private func requestPhotos() {
        Task {
            _ = await MediaLibrary.requestPhotosAuthorization()
            await MainActor.run {
                self.updateAuthLabel()
                self.settings.photoFrame.sourceMode = "photos_library"
                self.sourcePopup.selectItem(at: 0)
                self.updateICloudControlsEnabled()
                self.onApply(self.settings, true)
            }
        }
    }

    @objc private func chooseFolder() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        if panel.runModal() == .OK, let url = panel.url {
            settings.photoFrame.sourceMode = "folder"
            settings.photoFrame.sourceDir = url.path
            sourcePopup.selectItem(at: 2)
            updateICloudControlsEnabled()
        }
    }

    @objc private func openCache() {
        NSWorkspace.shared.open(LuminaPaths.cacheDirectory())
    }

    @objc private func closeClicked() {
        window?.close()
    }

    @objc private func okClicked() {
        if applySettings() {
            window?.close()
        }
    }

    @objc private func applyClicked() {
        _ = applySettings()
    }

    private func applySettings() -> Bool {
        let rawWeights = weightSliders.map { ($0.doubleValue * 10.0).rounded() / 10.0 }
        if rawWeights.reduce(0, +) <= 0.0 {
            statusLabel.textColor = warnColor
            statusLabel.stringValue = "Please keep at least one photo count slider above 0."
            return false
        }
        guard let iv = Int(intervalField.stringValue.trimmingCharacters(in: .whitespaces)),
              let fm = Int(crossfadeField.stringValue.trimmingCharacters(in: .whitespaces)) else {
            statusLabel.textColor = warnColor
            statusLabel.stringValue = "Change Photos Every and Fade Duration must be whole numbers."
            return false
        }

        let clampedIV = max(15, min(7200, iv))
        let clampedFM = max(300, min(4000, fm))
        intervalField.stringValue = "\(clampedIV)"
        crossfadeField.stringValue = "\(clampedFM)"

        let prevMode = settings.photoFrame.sourceMode
        for (mid, popup) in monitorPopups {
            let idx = max(0, min(Self.modeKeys.count - 1, popup.indexOfSelectedItem))
            settings.monitorModes[mid] = Self.modeKeys[idx]
        }
        settings.syncGallery = (syncGalleryCheck.state == .on)

        switch sourcePopup.indexOfSelectedItem {
        case 0: settings.photoFrame.sourceMode = "photos_library"
        case 1:
            settings.photoFrame.sourceMode = "folder"
            settings.photoFrame.sourceDir = "assets/demo/photos"
        default:
            settings.photoFrame.sourceMode = "folder"
        }

        settings.photoFrame.includeVideos = (includeVideosCheck.state == .on)
        settings.photoFrame.videoProbability = (max(0, min(100, videoChanceSlider.doubleValue)) / 100.0 * 100.0).rounded() / 100.0
        settings.photoFrame.maxVideoDurationSeconds = [180, 600, 1800, 0][max(0, maxVidPopup.indexOfSelectedItem)]
        settings.photoFrame.boomerangEnabled = (boomerangCheck.state == .on)
        settings.photoFrame.boomerangMaxSeconds = max(1, min(15, boomerangSlider.doubleValue.rounded()))
        settings.photoFrame.preferLocalCloudAssets = (icloudPhotoPopup.indexOfSelectedItem == 1)
        settings.photoFrame.icloudVideoMode = (icloudVideoPopup.indexOfSelectedItem == 1) ? "original" : "stream"
        settings.photoFrame.allowCardClicks = (allowCardClicksCheck.state == .on)
        settings.photoFrame.countWeights = rawWeights

        settings.glass.style = ["regular", "clear", "frosted"][max(0, glassPopup.indexOfSelectedItem)]
        settings.glass.backend = (glassBackendPopup.indexOfSelectedItem == 1) ? "metal" : "native"
        settings.photoFrame.sdrCompatibilityMode = (sdrCompatCheck.state == .on)
        settings.photoFrame.adaptiveTheme = (adaptiveCheck.state == .on)
        settings.photoFrame.intervalSeconds = Double(clampedIV)
        settings.photoFrame.crossfadeMs = clampedFM

        settings.weather.enabled = (weatherCheck.state == .on)
        settings.music.enabled = (musicCheck.state == .on)

        if Bundle.main.bundleURL.pathExtension == "app" {
            do {
                if loginCheck.state == .on {
                    try SMAppService.mainApp.register()
                } else {
                    try SMAppService.mainApp.unregister()
                }
            } catch {
                // Non-fatal in ad-hoc signed builds
            }
        }

        try? settings.save()
        onApply(settings, prevMode != settings.photoFrame.sourceMode)
        statusLabel.textColor = successColor
        statusLabel.stringValue = "Saved and applied to LuminaDesk."
        return true
    }
}
