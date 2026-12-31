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
