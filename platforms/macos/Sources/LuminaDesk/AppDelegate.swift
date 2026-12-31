import Foundation
import AppKit
import Photos
import LuminaDeskCore

@MainActor
public final class AppDelegate: NSObject, NSApplicationDelegate {
    private var statusItem: NSStatusItem?
    private var host: DesktopHostController?
    private var settingsWC: SettingsWindowController?
    private let forceDemo: Bool
    private let testVideoURL: URL?
    private let openSettingsOnLaunch: Bool

    public init(forceDemo: Bool = false, testVideoURL: URL? = nil, openSettingsOnLaunch: Bool = false) {
        self.forceDemo = forceDemo
        self.testVideoURL = testVideoURL
        self.openSettingsOnLaunch = openSettingsOnLaunch
        super.init()
    }

    public func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory) // Menu bar app, zero Dock clutter
        let settings = AppSettings.load()
        let controller = DesktopHostController(settings: settings, forceDemo: forceDemo, testVideoURL: testVideoURL)
        self.host = controller
        controller.onStatusChanged = { [weak self] in self?.rebuildMenu() }
        setupStatusItem()
        controller.start()
        if openSettingsOnLaunch {
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { [weak self] in
                self?.openSettings()
            }
        }

        // Automatically request PhotoKit access on launch when user selected Photos Library
        if !forceDemo && settings.photoFrame.sourceMode.lowercased() == "photos_library"
            && MediaLibrary.currentPhotosAuthStatus() == .notDetermined {
            Task {
                let status = await MediaLibrary.requestPhotosAuthorization()
                if status == .authorized || status == .limited {
                    await MainActor.run {
                        controller.reloadLibraryAndFrame(immediate: false)
                    }
                }
            }
        }
    }

    public func applicationWillTerminate(_ notification: Notification) {
        host?.stop()
    }

    private func setupStatusItem() {
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        if let btn = item.button {
            btn.image = NSImage(systemSymbolName: "photo.on.rectangle.angled", accessibilityDescription: "LuminaDesk")
            btn.toolTip = "LuminaDesk"
        }
        self.statusItem = item
        rebuildMenu()
    }

    private func rebuildMenu() {
        let menu = NSMenu()
        if let host {
            let hdrTag = host.hdrActive ? "EDR \(String(format: "%.1fx", host.headroom))" : "SDR"
            let status = NSMenuItem(title: "LuminaDesk · \(host.activeSourceName) · \(hdrTag)", action: nil, keyEquivalent: "")
            status.isEnabled = false
            menu.addItem(status)
            let mons = NSMenuItem(title: "Displays: \(host.monitorSummary)", action: nil, keyEquivalent: "")
            mons.isEnabled = false
            menu.addItem(mons)
            menu.addItem(.separator())
        }

        let nextAll = NSMenuItem(title: "Next Photo (All Displays)", action: #selector(doNext), keyEquivalent: "n")
        nextAll.target = self
        menu.addItem(nextAll)

        if let host, host.monitorIDs.count > 1 {
            for mid in host.monitorIDs {
                let item = NSMenuItem(title: "Next Photo (\(mid))", action: #selector(doNextMonitor(_:)), keyEquivalent: "")
                item.target = self
                item.representedObject = mid
                menu.addItem(item)
            }
        }

        let pauseTitle = (host?.userPaused ?? false) ? "Resume Slideshow" : "Pause Slideshow"
        let pauseItem = NSMenuItem(title: pauseTitle, action: #selector(doTogglePause), keyEquivalent: "p")
        pauseItem.target = self
        menu.addItem(pauseItem)

        let audioTitle: String
        let audioEnabled: Bool
        if host?.anyStreamEnded ?? false {
            audioTitle = "Replay Video"
            audioEnabled = true
        } else {
            audioTitle = (host?.videoMuted ?? true) ? "Unmute Video Audio" : "Mute Video Audio"
            audioEnabled = host?.hasAudibleMedia ?? false
        }
        let audio = NSMenuItem(title: audioTitle, action: #selector(doToggleAudio), keyEquivalent: "m")
        audio.target = self
        audio.isEnabled = audioEnabled
        menu.addItem(audio)

        menu.addItem(.separator())
        let prefs = NSMenuItem(title: "Settings…", action: #selector(openSettings), keyEquivalent: ",")
        prefs.target = self
        menu.addItem(prefs)

        let quit = NSMenuItem(title: "Quit LuminaDesk", action: #selector(doQuit), keyEquivalent: "q")
        quit.target = self
        menu.addItem(quit)

        statusItem?.menu = menu
    }

    @objc private func doNext() { host?.nextPhoto() }
    @objc private func doNextMonitor(_ sender: NSMenuItem) {
        if let mid = sender.representedObject as? String {
            host?.nextPhoto(monitorID: mid)
        }
    }
    @objc private func doTogglePause() { host?.togglePause() }
    @objc private func doToggleAudio() { host?.toggleAudioOrReplay() }
    @objc private func doQuit() { NSApp.terminate(nil) }

    @objc private func openSettings() {
        guard let host else { return }
        if settingsWC == nil {
            settingsWC = SettingsWindowController(settings: host.settings) { [weak host] updated, reload in
                host?.updateSettings(updated, reloadMedia: reload)
            }
        }
        settingsWC?.syncFromSettings()
        settingsWC?.showWindow(nil)
        NSApp.activate(ignoringOtherApps: true)
    }
}
