import Foundation

// MARK: - macOS Now Playing Monitor (Apple Music + Spotify via AppleScript)

public final class MusicMonitor: @unchecked Sendable {
    private let lock = NSLock()
    private var latest = MusicState()
    private var lastPoll: Double = 0
    private var inFlight = false

    public init() {}

    public func current(settings: AppSettings) -> MusicState {
        guard settings.music.enabled else {
            return MusicState(status: "Disabled")
        }
        let mono = ProcessInfo.processInfo.systemUptime
        let interval = max(1.5, settings.music.refreshSeconds)
        lock.lock()
        let state = latest
        let shouldPoll = !inFlight && (mono - lastPoll) >= interval
        if shouldPoll {
            inFlight = true
            lastPoll = mono
        }
        lock.unlock()

        if shouldPoll {
            DispatchQueue.global(qos: .utility).async { [weak self] in
                let next = Self.queryNowPlaying()
                guard let self else { return }
                self.lock.lock()
                self.latest = next
                self.inFlight = false
                self.lock.unlock()
            }
        }
        return state
    }

    private static func queryNowPlaying() -> MusicState {
        let script = """
        set sep to "|||"
        if application "Music" is running then
            try
                tell application "Music"
                    if player state is playing then
                        return "Playing" & sep & "Apple Music" & sep & (name of current track) & sep & (artist of current track) & sep & (album of current track)
                    end if
                end tell
            end try
        end if
        if application "Spotify" is running then
            try
                tell application "Spotify"
                    if player state is playing then
                        return "Playing" & sep & "Spotify" & sep & (name of current track) & sep & (artist of current track) & sep & (album of current track)
                    end if
                end tell
            end try
        end if
        return ""
        """
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
        proc.arguments = ["-e", script]
        let pipe = Pipe()
        proc.standardOutput = pipe
        proc.standardError = Pipe()
        do {
            try proc.run()
            proc.waitUntilExit()
            guard proc.terminationStatus == 0 else { return MusicState() }
            let data = pipe.fileHandleForReading.readDataToEndOfFile()
            guard let raw = String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines),
                  !raw.isEmpty else {
                return MusicState(status: "Paused")
            }
            let parts = raw.components(separatedBy: "|||")
            if parts.count >= 5 {
                return MusicState(
                    status: parts[0],
                    player: parts[1],
                    title: parts[2],
                    artist: parts[3],
                    album: parts[4]
                )
            }
        } catch {
            return MusicState()
        }
        return MusicState()
    }
}
