import Foundation
import CoreGraphics

// MARK: - Canonical Paths & Atomic IO

public enum LuminaPaths {
    public static func cacheDirectory() -> URL {
        let base = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask).first
            ?? URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent("Library/Caches")
        return base.appendingPathComponent("LuminaDesk/cache", isDirectory: true)
    }

    public static func configDirectory() -> URL {
        if let repo = repoRoot() {
            return repo.appendingPathComponent("config", isDirectory: true)
        }
        let appSupport = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent("Library/Application Support")
        return appSupport.appendingPathComponent("LuminaDesk", isDirectory: true)
    }

    public static func settingsURL() -> URL {
        // Prefer repo config/settings.json when running from repository, otherwise Application Support
        if let repo = repoRoot() {
            let repoSettings = repo.appendingPathComponent("config/settings.json")
            if FileManager.default.fileExists(atPath: repoSettings.path) {
                return repoSettings
            }
            return repoSettings
        }
        return configDirectory().appendingPathComponent("settings.json")
    }

    public static func apiKeysURL() -> URL {
        return configDirectory().appendingPathComponent("api_keys.json")
    }

    public static func controlDirectory() -> URL {
        cacheDirectory().appendingPathComponent("ctrl", isDirectory: true)
    }

    public static func stateJSONURL() -> URL {
        cacheDirectory().appendingPathComponent("state.json")
    }

    public static func geocodeCacheURL() -> URL {
        cacheDirectory().appendingPathComponent("geocode_cache.json")
    }

    public static func logFileURL() -> URL {
        cacheDirectory().appendingPathComponent("luminadesk.log")
    }

    public static func repoRoot() -> URL? {
        let fm = FileManager.default
        var candidates: [URL] = []
        candidates.append(URL(fileURLWithPath: fm.currentDirectoryPath))
        if let execURL = Bundle.main.executableURL {
            var cur = execURL.deletingLastPathComponent()
            for _ in 0..<9 {
                candidates.append(cur)
                cur = cur.deletingLastPathComponent()
            }
        }
        for c in candidates {
            let shader = c.appendingPathComponent("assets/shaders/luminadesk.metal")
            let demo = c.appendingPathComponent("assets/demo/photos")
            if fm.fileExists(atPath: shader.path) && fm.fileExists(atPath: demo.path) {
                return c
            }
        }
        return nil
    }

    public static func metalShaderURL() -> URL? {
        if let bundled = Bundle.main.url(forResource: "luminadesk", withExtension: "metal") {
            return bundled
        }
        if let repo = repoRoot() {
            let url = repo.appendingPathComponent("assets/shaders/luminadesk.metal")
            if FileManager.default.fileExists(atPath: url.path) {
                return url
            }
        }
        return nil
    }

    public static func fontsDirectory() -> URL? {
        if let res = Bundle.main.resourceURL?.appendingPathComponent("fonts", isDirectory: true),
           FileManager.default.fileExists(atPath: res.path) {
            return res
        }
        if let repo = repoRoot() {
            let url = repo.appendingPathComponent("assets/fonts", isDirectory: true)
            if FileManager.default.fileExists(atPath: url.path) {
                return url
            }
        }
        return nil
    }

    public static func demoPhotosDirectory() -> URL? {
        if let res = Bundle.main.resourceURL?.appendingPathComponent("demo/photos", isDirectory: true),
           FileManager.default.fileExists(atPath: res.path) {
            return res
        }
        if let repo = repoRoot() {
            let url = repo.appendingPathComponent("assets/demo/photos", isDirectory: true)
            if FileManager.default.fileExists(atPath: url.path) {
                return url
            }
        }
        return nil
    }

    public static func atomicWrite(_ data: Data, to url: URL) throws {
        let fm = FileManager.default
        let dir = url.deletingLastPathComponent()
        try fm.createDirectory(at: dir, withIntermediateDirectories: true)
        let tmp = dir.appendingPathComponent(".tmp-\(UUID().uuidString)")
        try data.write(to: tmp, options: .atomic)
        if fm.fileExists(atPath: url.path) {
            _ = try fm.replaceItemAt(url, withItemAt: tmp)
        } else {
            try fm.moveItem(at: tmp, to: url)
        }
    }

    public static func atomicWriteJSON<T: Encodable>(_ value: T, to url: URL) throws {
        let enc = JSONEncoder()
        enc.outputFormatting = [.prettyPrinted, .sortedKeys]
        let data = try enc.encode(value)
        try atomicWrite(data, to: url)
    }
}

// MARK: - Settings Schema (Matches config/settings.example.json v4)

public struct AppSettings: Codable, Sendable {
    public struct DisplayConfig: Codable, Sendable {
        public var monitor: String = "primary"
        public var alignment: String = "middle_left"
        public var gapX: Double = 60
        public var gapY: Double = 0
        public var scale: String = "auto"

        enum CodingKeys: String, CodingKey {
            case monitor, alignment, scale
            case gapX = "gap_x"
            case gapY = "gap_y"
        }

        public init() {}
    }

    public struct MonitorEntry: Codable, Sendable {
        public var mode: String // "hud_and_gallery" | "gallery_only" | "off"
        public init(mode: String = "hud_and_gallery") { self.mode = mode }
    }

    public struct GlassConfig: Codable, Sendable {
        public var style: String = "regular" // "regular" | "clear" | "frosted"
        /// "native" (macOS 26+ NSGlassEffectView, automatic Metal fallback on older OS) or "metal"
        public var backend: String = "native"

        public init(style: String = "regular", backend: String = "native") {
            self.style = style
            self.backend = backend
        }

        public init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            self.style = try c.decodeIfPresent(String.self, forKey: .style) ?? "regular"
            self.backend = try c.decodeIfPresent(String.self, forKey: .backend) ?? "native"
        }
    }

    public struct WeatherConfig: Codable, Sendable {
        public var enabled: Bool = true
        public var latitude: Double = 25.0330
        public var longitude: Double = 121.5654
        public var model: String = "jma_seamless"
        public var refreshSeconds: Double = 120
        public var staleSeconds: Double = 1800

        enum CodingKeys: String, CodingKey {
            case enabled, latitude, longitude, model
            case refreshSeconds = "refresh_seconds"
            case staleSeconds = "stale_seconds"
        }

        public init() {}
    }

    public struct NetworkConfig: Codable, Sendable {
        public var interface: String = "auto"
        public init() {}
    }

    public struct TemperatureConfig: Codable, Sendable {
        public var provider: String = "auto"
        public var fallbackMetric: String = "clock"

        enum CodingKeys: String, CodingKey {
            case provider
            case fallbackMetric = "fallback_metric"
        }

        public init() {}
    }

    public struct MusicConfig: Codable, Sendable {
        public var enabled: Bool = true
        public var player: String = "auto"
        public var refreshSeconds: Double = 2

        enum CodingKeys: String, CodingKey {
            case enabled, player
            case refreshSeconds = "refresh_seconds"
        }

        public init() {}
    }

    public struct AlertThreshold: Codable, Sendable {
        public var warning: Double
        public var critical: Double
        public var holdSeconds: Double
        public var hysteresis: Double

        enum CodingKeys: String, CodingKey {
            case warning, critical, hysteresis
            case holdSeconds = "hold_seconds"
        }

        public init(warning: Double, critical: Double, holdSeconds: Double, hysteresis: Double) {
            self.warning = warning
            self.critical = critical
            self.holdSeconds = holdSeconds
            self.hysteresis = hysteresis
        }
    }

    public struct AlertsConfig: Codable, Sendable {
        public var cpu: AlertThreshold = .init(warning: 80, critical: 95, holdSeconds: 5, hysteresis: 5)
        public var ram: AlertThreshold = .init(warning: 85, critical: 95, holdSeconds: 3, hysteresis: 3)
        public var temperature: AlertThreshold = .init(warning: 80, critical: 90, holdSeconds: 3, hysteresis: 3)
        public init() {}
    }

    public struct ThemeConfig: Codable, Sendable {
        public var accent: String = "FF83AB"
        public var warning: String = "FFCF70"
        public var critical: String = "FF667D"
        public var text: String = "FFFFFF"
        public var muted: String = "CFD7DD"
        public init() {}
    }

    public struct PhotoFrameConfig: Codable, Sendable {
        public var enabled: Bool = true
        /// macOS extension: "photos_library" (native PhotoKit iCloud Photos) or "folder"
        public var sourceMode: String = "photos_library"
        public var sourceDir: String = "assets/demo/photos"
        public var intervalSeconds: Double = 600
        public var includeVideos: Bool = true
        public var videoProbability: Double = 0.22
        public var maxVideoDurationSeconds: Double = 600 // 10 minutes
        public var preferLocalCloudAssets: Bool = false
        /// macOS iCloud video playback mode: "stream" (fast 720p preview, plays once) or "original" (download full original, loops locally)
        public var icloudVideoMode: String = "stream"
        /// Opt-in for Mac mini / uncalibrated external SDR monitors (default OFF: native Apple EDR)
        public var sdrCompatibilityMode: Bool = false
        /// Allow clicking photo cards above Finder's desktop icon layer (default ON; turn OFF if icons sit under cards)
        public var allowCardClicks: Bool = true
        public var boomerangEnabled: Bool = true
        public var boomerangMaxSeconds: Double = 5
        public var countWeights: [Double] = [20, 30, 22, 14, 9, 5]
        public var adaptiveTheme: Bool = true
        public var backdropStyle: String = "spatial_gradient"
        public var hdrOutput: String = "auto" // "auto" | "on" | "off"
        public var hdrVideoMode: String = "tonemap"
        public var geocodeLanguage: String = "en"
        public var crossfadeMs: Int = 1400

        enum CodingKeys: String, CodingKey {
            case enabled
            case sourceMode = "source_mode"
            case sourceDir = "source_dir"
            case intervalSeconds = "interval_seconds"
            case includeVideos = "include_videos"
            case videoProbability = "video_probability"
            case maxVideoDurationSeconds = "max_video_duration_seconds"
            case preferLocalCloudAssets = "prefer_local_cloud_assets"
            case icloudVideoMode = "icloud_video_mode"
            case sdrCompatibilityMode = "sdr_compatibility_mode"
            case allowCardClicks = "allow_card_clicks"
            case boomerangEnabled = "boomerang_enabled"
            case boomerangMaxSeconds = "boomerang_max_seconds"
            case countWeights = "count_weights"
            case adaptiveTheme = "adaptive_theme"
            case backdropStyle = "backdrop_style"
            case hdrOutput = "hdr_output"
            case hdrVideoMode = "hdr_video_mode"
            case geocodeLanguage = "geocode_language"
            case crossfadeMs = "crossfade_ms"
        }

        public init() {}

        public init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            self.enabled = try c.decodeIfPresent(Bool.self, forKey: .enabled) ?? true
            self.sourceMode = try c.decodeIfPresent(String.self, forKey: .sourceMode) ?? "photos_library"
            self.sourceDir = try c.decodeIfPresent(String.self, forKey: .sourceDir) ?? "assets/demo/photos"
            self.intervalSeconds = try c.decodeIfPresent(Double.self, forKey: .intervalSeconds) ?? 600
            self.includeVideos = try c.decodeIfPresent(Bool.self, forKey: .includeVideos) ?? true
            self.videoProbability = try c.decodeIfPresent(Double.self, forKey: .videoProbability) ?? 0.22
            self.maxVideoDurationSeconds = try c.decodeIfPresent(Double.self, forKey: .maxVideoDurationSeconds) ?? 600
            self.preferLocalCloudAssets = try c.decodeIfPresent(Bool.self, forKey: .preferLocalCloudAssets) ?? false
            self.icloudVideoMode = try c.decodeIfPresent(String.self, forKey: .icloudVideoMode) ?? "stream"
            self.sdrCompatibilityMode = try c.decodeIfPresent(Bool.self, forKey: .sdrCompatibilityMode) ?? false
            self.allowCardClicks = try c.decodeIfPresent(Bool.self, forKey: .allowCardClicks) ?? true
            self.boomerangEnabled = try c.decodeIfPresent(Bool.self, forKey: .boomerangEnabled) ?? true
            self.boomerangMaxSeconds = try c.decodeIfPresent(Double.self, forKey: .boomerangMaxSeconds) ?? 5
            self.countWeights = try c.decodeIfPresent([Double].self, forKey: .countWeights) ?? [20, 30, 22, 14, 9, 5]
            self.adaptiveTheme = try c.decodeIfPresent(Bool.self, forKey: .adaptiveTheme) ?? true
            self.backdropStyle = try c.decodeIfPresent(String.self, forKey: .backdropStyle) ?? "spatial_gradient"
            self.hdrOutput = try c.decodeIfPresent(String.self, forKey: .hdrOutput) ?? "auto"
            self.hdrVideoMode = try c.decodeIfPresent(String.self, forKey: .hdrVideoMode) ?? "tonemap"
            self.geocodeLanguage = try c.decodeIfPresent(String.self, forKey: .geocodeLanguage) ?? "en"
            self.crossfadeMs = try c.decodeIfPresent(Int.self, forKey: .crossfadeMs) ?? 1400
        }
    }

    public var display: DisplayConfig = .init()
    public var glass: GlassConfig = .init()
    public var weather: WeatherConfig = .init()
    public var network: NetworkConfig = .init()
    public var temperature: TemperatureConfig = .init()
    public var music: MusicConfig = .init()
    public var alerts: AlertsConfig = .init()
    public var theme: ThemeConfig = .init()
    public var photoFrame: PhotoFrameConfig = .init()
    public var monitorModes: [String: String] = ["DISPLAY1": "hud_and_gallery"]
    public var syncGallery: Bool = false

    enum CodingKeys: String, CodingKey {
        case display, glass, weather, network, temperature, music, alerts, theme, monitors
        case photoFrame = "photo_frame"
    }

    public init() {}

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.display = try c.decodeIfPresent(DisplayConfig.self, forKey: .display) ?? .init()
        self.glass = try c.decodeIfPresent(GlassConfig.self, forKey: .glass) ?? .init()
        self.weather = try c.decodeIfPresent(WeatherConfig.self, forKey: .weather) ?? .init()
        self.network = try c.decodeIfPresent(NetworkConfig.self, forKey: .network) ?? .init()
        self.temperature = try c.decodeIfPresent(TemperatureConfig.self, forKey: .temperature) ?? .init()
        self.music = try c.decodeIfPresent(MusicConfig.self, forKey: .music) ?? .init()
        self.alerts = try c.decodeIfPresent(AlertsConfig.self, forKey: .alerts) ?? .init()
        self.theme = try c.decodeIfPresent(ThemeConfig.self, forKey: .theme) ?? .init()
        self.photoFrame = try c.decodeIfPresent(PhotoFrameConfig.self, forKey: .photoFrame) ?? .init()
        if let rawMonitors = try c.decodeIfPresent([String: MonitorAnyValue].self, forKey: .monitors) {
            for (k, v) in rawMonitors {
                if k == "sync_gallery", let b = v.boolValue {
                    self.syncGallery = b
                } else if let mode = v.modeValue {
                    self.monitorModes[k] = mode
                }
            }
        }
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(display, forKey: .display)
        try c.encode(glass, forKey: .glass)
        try c.encode(weather, forKey: .weather)
        try c.encode(network, forKey: .network)
        try c.encode(temperature, forKey: .temperature)
        try c.encode(music, forKey: .music)
        try c.encode(alerts, forKey: .alerts)
        try c.encode(theme, forKey: .theme)
        try c.encode(photoFrame, forKey: .photoFrame)
        var rawMonitors: [String: MonitorAnyValue] = ["sync_gallery": .bool(syncGallery)]
        for (k, v) in monitorModes {
            rawMonitors[k] = .entry(MonitorEntry(mode: v))
        }
        try c.encode(rawMonitors, forKey: .monitors)
    }

    private enum MonitorAnyValue: Codable {
        case bool(Bool)
        case entry(MonitorEntry)

        var boolValue: Bool? {
            if case .bool(let b) = self { return b }
            return nil
        }

        var modeValue: String? {
            if case .entry(let e) = self { return e.mode }
            return nil
        }

        init(from decoder: Decoder) throws {
            let single = try decoder.singleValueContainer()
            if let b = try? single.decode(Bool.self) {
                self = .bool(b)
            } else {
                self = .entry(try single.decode(MonitorEntry.self))
            }
        }

        func encode(to encoder: Encoder) throws {
            var single = encoder.singleValueContainer()
            switch self {
            case .bool(let b): try single.encode(b)
            case .entry(let e): try single.encode(e)
            }
        }
    }

    public static func load() -> AppSettings {
        let settingsFile = LuminaPaths.settingsURL()
        if let data = try? Data(contentsOf: settingsFile),
           let decoded = try? JSONDecoder().decode(AppSettings.self, from: data) {
            return decoded
        }
        if let repo = LuminaPaths.repoRoot() {
            let example = repo.appendingPathComponent("config/settings.example.json")
            if let data = try? Data(contentsOf: example),
               var decoded = try? JSONDecoder().decode(AppSettings.self, from: data) {
                // On macOS, default to native Photos app library (falls back cleanly to demo if unauthorized).
                decoded.photoFrame.sourceMode = "photos_library"
                return decoded
            }
        }
        return AppSettings()
    }

    public func save() throws {
        try LuminaPaths.atomicWriteJSON(self, to: LuminaPaths.settingsURL())
    }

    public func glassStyleID() -> Float {
        switch glass.style.lowercased() {
        case "clear": return 1.0
        case "frosted": return 2.0
        default: return 0.0
        }
    }
}

// MARK: - Canonical JSON Contracts (docs/architecture.md)

public struct TelemetryState: Codable, Sendable {
    public struct GPUState: Codable, Sendable {
        public var percent: Double?
        public var celsius: Double?
        public var vramUsed: Int64?
        public var vramTotal: Int64?
        public var vramPercent: Double?

        enum CodingKeys: String, CodingKey {
            case percent, celsius
            case vramUsed = "vram_used"
            case vramTotal = "vram_total"
            case vramPercent = "vram_percent"
        }

        public init(percent: Double? = nil, celsius: Double? = nil, vramUsed: Int64? = nil, vramTotal: Int64? = nil, vramPercent: Double? = nil) {
            self.percent = percent
            self.celsius = celsius
            self.vramUsed = vramUsed
            self.vramTotal = vramTotal
            self.vramPercent = vramPercent
        }
    }

    public struct RAMState: Codable, Sendable {
        public var used: Int64?
        public var total: Int64?
        public var percent: Double?
        public var pressureLevel: Int?
        public var swapUsed: Int64?
        public var swapTotal: Int64?

        enum CodingKeys: String, CodingKey {
            case used, total, percent
            case pressureLevel = "pressure_level"
            case swapUsed = "swap_used"
            case swapTotal = "swap_total"
        }

        public init(
            used: Int64? = nil,
            total: Int64? = nil,
            percent: Double? = nil,
            pressureLevel: Int? = nil,
            swapUsed: Int64? = nil,
            swapTotal: Int64? = nil
        ) {
            self.used = used
            self.total = total
            self.percent = percent
            self.pressureLevel = pressureLevel
            self.swapUsed = swapUsed
            self.swapTotal = swapTotal
        }
    }

    public struct TemperatureState: Codable, Sendable {
        public var celsius: Double?
        public var label: String
        public var source: String
        public var clockGHz: Double?
        public var pCoreCount: Int?
        public var eCoreCount: Int?
        public var systemPowerW: Double?

        enum CodingKeys: String, CodingKey {
            case celsius, label, source
            case clockGHz = "clock_ghz"
            case pCoreCount = "p_core_count"
            case eCoreCount = "e_core_count"
            case systemPowerW = "system_power_w"
        }

        public init(
            celsius: Double? = nil,
            label: String = "SoC",
            source: String = "thermal_state",
            clockGHz: Double? = nil,
            pCoreCount: Int? = nil,
            eCoreCount: Int? = nil,
            systemPowerW: Double? = nil
        ) {
            self.celsius = celsius
            self.label = label
            self.source = source
            self.clockGHz = clockGHz
            self.pCoreCount = pCoreCount
            self.eCoreCount = eCoreCount
            self.systemPowerW = systemPowerW
        }
    }

    public struct BatteryState: Codable, Sendable {
        public var present: Bool
        public var percent: Double?
        public var charging: Bool
        public var externalPower: Bool
        public var healthPercent: Double?
        public var cycleCount: Int?
        public var systemWatts: Double?

        enum CodingKeys: String, CodingKey {
            case present, percent, charging
            case externalPower = "external_power"
            case healthPercent = "health_percent"
            case cycleCount = "cycle_count"
            case systemWatts = "system_watts"
        }

        public init(
            present: Bool = false,
            percent: Double? = nil,
            charging: Bool = false,
            externalPower: Bool = false,
            healthPercent: Double? = nil,
            cycleCount: Int? = nil,
            systemWatts: Double? = nil
        ) {
            self.present = present
            self.percent = percent
            self.charging = charging
            self.externalPower = externalPower
            self.healthPercent = healthPercent
            self.cycleCount = cycleCount
            self.systemWatts = systemWatts
        }
    }

    public struct NetworkState: Codable, Sendable {
        public var interfaceName: String
        public var up: Bool
        public var rx: Double?
        public var tx: Double?

        enum CodingKeys: String, CodingKey {
            case up, rx, tx
            case interfaceName = "interface"
        }

        public init(interfaceName: String = "--", up: Bool = false, rx: Double? = nil, tx: Double? = nil) {
            self.interfaceName = interfaceName
            self.up = up
            self.rx = rx
            self.tx = tx
        }
    }

    public struct AlertsState: Codable, Sendable {
        public var cpu: String
        public var ram: String
        public var temperature: String

        public init(cpu: String = "normal", ram: String = "normal", temperature: String = "normal") {
            self.cpu = cpu
            self.ram = ram
            self.temperature = temperature
        }
    }

    public struct WeatherState: Codable, Sendable {
        public var temperature: Double?
        public var feels: Double?
        public var humidity: Double?
        public var rain: Double?
        public var rainProb: Int?
        public var wind: Double?
        public var direction: String?
        public var aqi: Double?
        public var pm25: Double?
        public var uvIndex: Double?
        public var sunrise: String?
        public var sunset: String?
        public var description: String?
        public var fetchedAt: Double?

        enum CodingKeys: String, CodingKey {
            case temperature, feels, humidity, rain, wind, direction, aqi, pm25, sunrise, sunset, description
            case rainProb = "rain_prob"
            case uvIndex = "uv_index"
            case fetchedAt = "fetched_at"
        }

        public init() {}
    }

    public struct ClockState: Codable, Sendable {
        public var date: String
        public init(date: String) { self.date = date }
    }

    public var updatedAt: Double
    public var cpu: Double?
    public var gpu: GPUState
    public var ram: RAMState
    public var temperature: TemperatureState
    public var network: NetworkState
    public var alerts: AlertsState
    public var battery: BatteryState?
    public var telemetrySource: String?
    public var weather: WeatherState?
    public var clock: ClockState?

    enum CodingKeys: String, CodingKey {
        case cpu, gpu, ram, temperature, network, alerts, battery, weather, clock
        case updatedAt = "updated_at"
        case telemetrySource = "telemetry_source"
    }

    public init(
        updatedAt: Double = Date().timeIntervalSince1970,
        cpu: Double? = nil,
        gpu: GPUState = .init(),
        ram: RAMState = .init(),
        temperature: TemperatureState = .init(),
        network: NetworkState = .init(),
        alerts: AlertsState = .init(),
        battery: BatteryState? = nil,
        telemetrySource: String? = nil,
        weather: WeatherState? = nil,
        clock: ClockState? = nil
    ) {
        self.updatedAt = updatedAt
        self.cpu = cpu
        self.gpu = gpu
        self.ram = ram
        self.temperature = temperature
        self.network = network
        self.alerts = alerts
        self.battery = battery
        self.telemetrySource = telemetrySource
        self.weather = weather
        self.clock = clock
    }
}

public struct MusicState: Codable, Sendable, Equatable {
    public var status: String
    public var player: String
    public var title: String
    public var artist: String
    public var album: String

    public init(status: String = "No player", player: String = "", title: String = "", artist: String = "", album: String = "") {
        self.status = status
        self.player = player
        self.title = title
        self.artist = artist
        self.album = album
    }
}

public struct GradientAnchor: Codable, Sendable {
    public var x: Double
    public var y: Double
    public var r: Double
    public var g: Double
    public var b: Double
    public var w: Double

    public init(x: Double, y: Double, r: Double, g: Double, b: Double, w: Double) {
        self.x = x; self.y = y; self.r = r; self.g = g; self.b = b; self.w = w
    }
}

public struct GradientSpec: Codable, Sendable {
    public var darkMode: Bool
    public var sigma: Double
    public var hudRightNorm: Double
    public var fadeEndNorm: Double
    public var scrimMaxAlpha: Double
    public var anchors: [GradientAnchor]

    enum CodingKeys: String, CodingKey {
        case sigma, anchors
        case darkMode = "dark_mode"
        case hudRightNorm = "hud_right_norm"
        case fadeEndNorm = "fade_end_norm"
        case scrimMaxAlpha = "scrim_max_alpha"
    }

    public init(darkMode: Bool, sigma: Double, hudRightNorm: Double, fadeEndNorm: Double, scrimMaxAlpha: Double, anchors: [GradientAnchor]) {
        self.darkMode = darkMode
        self.sigma = sigma
        self.hudRightNorm = hudRightNorm
        self.fadeEndNorm = fadeEndNorm
        self.scrimMaxAlpha = scrimMaxAlpha
        self.anchors = anchors
    }
}

public struct ThemeSpec: Codable, Sendable {
    public var mode: String // "dark" | "light"
    public var accent: String
    public var text: String
    public var muted: String
    public var warning: String
    public var critical: String
    public var cardFillAlpha: Double
    public var cardStrokeAlpha: Double
    public var luminance: Double
    public var textContrast: Double
    public var accentContrast: Double

    enum CodingKeys: String, CodingKey {
        case mode, accent, text, muted, warning, critical, luminance
        case cardFillAlpha = "card_fill_alpha"
        case cardStrokeAlpha = "card_stroke_alpha"
        case textContrast = "text_contrast"
        case accentContrast = "accent_contrast"
    }

    public init(
        mode: String = "dark",
        accent: String = "FF83AB",
        text: String = "FFFFFF",
        muted: String = "D6DFE8",
        warning: String = "FFCF70",
        critical: String = "FF667D",
        cardFillAlpha: Double = 0.14,
        cardStrokeAlpha: Double = 0.52,
        luminance: Double = 0.05,
        textContrast: Double = 14.0,
        accentContrast: Double = 6.5
    ) {
        self.mode = mode
        self.accent = accent
        self.text = text
        self.muted = muted
        self.warning = warning
        self.critical = critical
        self.cardFillAlpha = cardFillAlpha
        self.cardStrokeAlpha = cardStrokeAlpha
        self.luminance = luminance
        self.textContrast = textContrast
        self.accentContrast = accentContrast
    }
}

public struct FrameItemContract: Codable, Sendable {
    public var kind: String // "photo" | "video"
    public var slotPhys: [Int]
    public var colorspace: String // "display_p3" | "srgb"
    public var isHDR: Bool
    public var sourceIsHDR: Bool
    public var hasGainMap: Bool
    public var hasAudio: Bool
    public var boomerang: Bool
    public var time: String?
    public var date: String?
    public var weekday: String?
    public var takenTs: Double?
    public var location: String?
    public var resolution: String?
    public var megapixels: String?
    public var format: String?
    public var device: String?
    public var specs: String?
    public var fileSize: String?
    /// Optional macOS quality indicator: "original" | "cached" | "stream" | "loading"
    public var mediaQuality: String?
    /// Optional live iCloud download progress percentage (0...100) while mediaQuality == "loading"
    public var downloadProgress: Int?

    enum CodingKeys: String, CodingKey {
        case kind, colorspace, boomerang, time, date, weekday, location, resolution, megapixels, format, device, specs
        case slotPhys = "slot_phys"
        case isHDR = "is_hdr"
        case sourceIsHDR = "source_is_hdr"
        case hasGainMap = "has_gainmap"
        case hasAudio = "has_audio"
        case takenTs = "taken_ts"
        case fileSize = "file_size"
        case mediaQuality = "media_quality"
        case downloadProgress = "download_progress"
    }

    public init(
        kind: String,
        slotPhys: [Int],
        colorspace: String,
        isHDR: Bool,
        sourceIsHDR: Bool = false,
        hasGainMap: Bool = false,
        hasAudio: Bool = false,
        boomerang: Bool = false,
        time: String? = nil,
        date: String? = nil,
        weekday: String? = nil,
        takenTs: Double? = nil,
        location: String? = nil,
        resolution: String? = nil,
        megapixels: String? = nil,
        format: String? = nil,
        device: String? = nil,
        specs: String? = nil,
        fileSize: String? = nil,
        mediaQuality: String? = nil,
        downloadProgress: Int? = nil
    ) {
        self.kind = kind
        self.slotPhys = slotPhys
        self.colorspace = colorspace
        self.isHDR = isHDR
        self.sourceIsHDR = sourceIsHDR
        self.hasGainMap = hasGainMap
        self.hasAudio = hasAudio
        self.boomerang = boomerang
        self.time = time
        self.date = date
        self.weekday = weekday
        self.takenTs = takenTs
        self.location = location
        self.resolution = resolution
        self.megapixels = megapixels
        self.format = format
        self.device = device
        self.specs = specs
        self.fileSize = fileSize
        self.mediaQuality = mediaQuality
        self.downloadProgress = downloadProgress
    }
}

public struct FrameContract: Codable, Sendable {
    public var updatedAt: Double
    public var monitor: String
    public var layoutMode: String
    public var hudRect: [Int]
    public var galleryRect: [Int]
    public var gradient: GradientSpec
    public var theme: ThemeSpec
    public var items: [FrameItemContract]

    enum CodingKeys: String, CodingKey {
        case monitor, gradient, theme, items
        case updatedAt = "updated_at"
        case layoutMode = "layout_mode"
        case hudRect = "hud_rect"
        case galleryRect = "gallery_rect"
    }

    public init(
        updatedAt: Double = Date().timeIntervalSince1970,
        monitor: String,
        layoutMode: String,
        hudRect: [Int],
        galleryRect: [Int],
        gradient: GradientSpec,
        theme: ThemeSpec,
        items: [FrameItemContract]
    ) {
        self.updatedAt = updatedAt
        self.monitor = monitor
        self.layoutMode = layoutMode
        self.hudRect = hudRect
        self.galleryRect = galleryRect
        self.gradient = gradient
        self.theme = theme
        self.items = items
    }
}
