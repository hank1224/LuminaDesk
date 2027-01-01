import Foundation
import CoreGraphics

// MARK: - Alert Hysteresis (Exact port of core/collector_win.py :: AlertState)

public final class AlertState: @unchecked Sendable {
    private let warning: Double
    private let critical: Double
    private let holdSeconds: Double
    private let hysteresis: Double

    private var level: String = "normal"
    private var pendingLevel: String?
    private var pendingSince: Double = 0

    public init(warning: Double, critical: Double, holdSeconds: Double, hysteresis: Double) {
        self.warning = warning
        self.critical = critical
        self.holdSeconds = holdSeconds
        self.hysteresis = hysteresis
    }

    public convenience init(_ threshold: AppSettings.AlertThreshold) {
        self.init(
            warning: threshold.warning,
            critical: threshold.critical,
            holdSeconds: threshold.holdSeconds,
            hysteresis: threshold.hysteresis
        )
    }

    public func update(value: Double?, now: Double) -> String {
        guard let v = value, v.isFinite else {
            level = "unknown"
            pendingLevel = nil
            return level
        }
        if level == "unknown" {
            level = "normal"
        }

        let target: String
        if v >= critical {
            target = "critical"
        } else if v >= warning {
            if level == "critical" && v > (critical - hysteresis) {
                target = "critical"
            } else {
                target = "warning"
            }
        } else if level == "critical" && v > (critical - hysteresis) {
            target = "critical"
        } else if level == "warning" && v > (warning - hysteresis) {
            target = "warning"
        } else {
            target = "normal"
        }

        let order = ["normal": 0, "warning": 1, "critical": 2]
        let curRank = order[level] ?? 0
        let tgtRank = order[target] ?? 0

        if tgtRank > curRank {
            if pendingLevel != target {
                pendingLevel = target
                pendingSince = now
            }
            if (now - pendingSince) >= holdSeconds {
                level = target
                pendingLevel = nil
            }
        } else {
            level = target
            pendingLevel = nil
        }
        return level
    }
}

// MARK: - HUD Badge Contract (docs/hdr-sdr-spec.md §5)

public enum HDRBadgePolicy {
    /// Returns true if and only if ALL four canonical §5 conditions hold:
    /// 1. photoDisplayHDR == true
    /// 2. kind == "photo" (not HDR->SDR tonemapped video)
    /// 3. isHDR == true
    /// 4. hasGainMap == true
    public static func shouldShowBadge(
        photoDisplayHDR: Bool,
        kind: String,
        isHDR: Bool,
        hasGainMap: Bool
    ) -> Bool {
        return photoDisplayHDR && kind.lowercased() == "photo" && isHDR && hasGainMap
    }
}

// MARK: - Video Playback & Zero-Waste Replay Policy

public enum VideoPlaybackPolicy {
    /// Local files & locally cached PhotoKit videos loop seamlessly with zero network cost.
    /// Cloud streaming videos play once, return to poster, and turn the audio button into Replay.
    public static func shouldAutoLoop(isLocalAsset: Bool) -> Bool {
        return isLocalAsset
    }

    public enum RightButtonMode: Equatable, Sendable {
        case replay
        case soundOff
        case soundOn
        case disabled
    }

    public static func rightButtonMode(
        streamEnded: Bool,
        hasAudibleMedia: Bool,
        videoMuted: Bool
    ) -> RightButtonMode {
        if streamEnded { return .replay }
        if hasAudibleMedia { return videoMuted ? .soundOff : .soundOn }
        return .disabled
    }
}

// MARK: - Media Source Quality Badge Policy (4-State Original vs Cached / Stream)

public enum MediaQualityBadgePolicy {
    public struct Badge: Equatable, Sendable {
        public let text: String
        public let accent: Bool

        public init(text: String, accent: Bool) {
            self.text = text
            self.accent = accent
        }
    }

    /// Maps the 4 rendered media states (+ live iCloud fetch progress) to concise HUD badges:
    ///   1. Photo (full original)        -> "ORIGINAL" (muted)
    ///   2. Photo (screen-sized cache)   -> "CACHED"   (muted)  [while upgrading: "LOADING"]
    ///   3. Video (full original)        -> "ORIGINAL" (muted)
    ///   4. Video (iCloud 720p stream)   -> "STREAM"   (accent) [while downloading original: "DL xx%"]
    public static func badge(
        kind: String,
        mediaQuality: String?,
        downloadProgress: Int? = nil
    ) -> Badge? {
        guard let q = mediaQuality?.lowercased(), !q.isEmpty else { return nil }
        let isVideo = (kind.lowercased() == "video")
        switch q {
        case "original":
            return Badge(text: "ORIGINAL", accent: false)
        case "cached":
            return Badge(text: "CACHED", accent: false)
        case "stream":
            return Badge(text: "STREAM", accent: true)
        case "loading":
            if isVideo, let pct = downloadProgress, pct > 0, pct < 100 {
                return Badge(text: "DL \(pct)%", accent: true)
            }
            return Badge(text: "LOADING", accent: isVideo)
        default:
            return nil
        }
    }
}

// MARK: - Per-Monitor Native Dynamic Range Policy

public enum DynamicRangePolicy {
    public enum Level: Equatable, Sendable {
        case standard
        case constrainedHigh
        case high
    }

    /// Determines the safe AppKit / CoreAnimation dynamic range level:
    /// - Always `.standard` when `sdrCompatibilityMode == true` OR the monitor is SDR (`!displayHDRActive`).
    ///   (Per Apple CALayer.h, non-standard preferredDynamicRange skips normal SDR tonemapping.)
    /// - iCloud 720p streaming proxy videos (`isVideo && !isOriginalQuality`) use `.standard` so
    ///   server-transcoded proxies match the SDR poster cleanly without washed-out/clipped HDR.
    /// - Full-original photos and full-original videos on HDR displays use `.high` (single card)
    ///   or `.constrainedHigh` (multi-card frames so sibling HDR cards keep headroom).
    public static func level(
        sdrCompatibilityMode: Bool,
        displayHDRActive: Bool,
        totalCards: Int,
        isVideo: Bool,
        isOriginalQuality: Bool
    ) -> Level {
        if sdrCompatibilityMode || !displayHDRActive { return .standard }
        if isVideo && !isOriginalQuality { return .standard }
        return (totalCards > 1) ? .constrainedHigh : .high
    }
}
