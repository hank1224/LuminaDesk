import Foundation
import CoreGraphics
import CoreText

// MARK: - Font Bank (Loads bundled TTFs from assets/fonts/)

public final class FontBank: @unchecked Sendable {
    private let lock = NSLock()
    private var registered = false
    private var fontCache: [String: CTFont] = [:]
    private var fileMap: [String: URL] = [:]

    public init(fontsDir: URL? = LuminaPaths.fontsDirectory()) {
        guard let dir = fontsDir,
              let files = try? FileManager.default.contentsOfDirectory(at: dir, includingPropertiesForKeys: nil) else {
            return
        }
        for url in files where url.pathExtension.lowercased() == "ttf" {
            let name = url.deletingPathExtension().lastPathComponent
            fileMap[name] = url
            CTFontManagerRegisterFontsForURL(url as CFURL, .process, nil)
        }
        registered = true
    }

    public func font(family: String, size: CGFloat, bold: Bool = false, text: String = "") -> CTFont {
        let hasCJK = text.unicodeScalars.contains { $0.value >= 0x2E80 }
        let chosenKey: String
        if hasCJK {
            chosenKey = bold ? "YuPearl-SemiBold" : "YuPearl-Medium"
        } else {
            switch family {
            case "Metropolis":
                chosenKey = bold ? "Metropolis Extra Bold" : "Metropolis Medium"
            case "Carlito":
                chosenKey = bold ? "Carlito-Bold" : "Carlito-Regular"
            case "YuPearl":
                chosenKey = bold ? "YuPearl-SemiBold" : "YuPearl-Medium"
            case "League Spartan":
                chosenKey = "league-spartan.bold"
            default:
                chosenKey = bold ? "Carlito-Bold" : "Carlito-Regular"
            }
        }
        let cacheKey = "\(chosenKey)|\(Int((size * 2).rounded()))"
        lock.lock()
        if let hit = fontCache[cacheKey] {
            lock.unlock()
            return hit
        }
        lock.unlock()

        let created: CTFont
        if registered, let url = fileMap[chosenKey],
           let descs = CTFontManagerCreateFontDescriptorsFromURL(url as CFURL) as? [CTFontDescriptor],
           let desc = descs.first {
            created = CTFontCreateWithFontDescriptor(desc, size, nil)
        } else {
            let sysName = bold ? "HelveticaNeue-Bold" : "HelveticaNeue-Medium"
            created = CTFontCreateWithName(sysName as CFString, size, nil)
        }

        lock.lock()
        fontCache[cacheKey] = created
        lock.unlock()
        return created
    }
}

// MARK: - Pure CoreGraphics / CoreText HUD Foreground Renderer (480x944 Grid)

public final class HudCanvasRenderer: @unchecked Sendable {
    private let fonts: FontBank

    public init(fontsDir: URL? = LuminaPaths.fontsDirectory()) {
        self.fonts = FontBank(fontsDir: fontsDir)
    }

    public func renderImage(
        width: Int,
        height: Int,
        settings: AppSettings,
        state: TelemetryState?,
        music: MusicState?,
        frame: FrameContract?,
        selectedIdx: Int = 0,
        videoMuted: Bool = true,
        photoDisplayHDR: Bool = false,
        hasAudibleMedia: Bool? = nil,
        streamEnded: Bool = false
    ) -> CGImage? {
        let rw = max(64, width)
        let rh = max(64, height)
        let scale = min(CGFloat(rw) / HUDLayout.designW, CGFloat(rh) / HUDLayout.designH)

        let cs = CGColorSpace(name: CGColorSpace.sRGB) ?? CGColorSpaceCreateDeviceRGB()
        guard let ctx = CGContext(
            data: nil,
            width: rw,
            height: rh,
            bitsPerComponent: 8,
            bytesPerRow: rw * 4,
            space: cs,
            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
        ) else {
            return nil
        }
        // Flip coordinate system to top-left origin matching core/hud_canvas.py
        ctx.translateBy(x: 0, y: CGFloat(rh))
        ctx.scaleBy(x: 1, y: -1)
        ctx.setShouldAntialias(true)
        ctx.setAllowsAntialiasing(true)
        ctx.setShouldSmoothFonts(true)
        ctx.textMatrix = CGAffineTransform(scaleX: 1, y: -1)

        let adaptive = (frame != nil && settings.photoFrame.enabled && settings.photoFrame.adaptiveTheme) ? frame?.theme : nil
        let theme = adaptive ?? ThemeSpec(
            mode: "dark",
            accent: settings.theme.accent,
            text: settings.theme.text,
            muted: settings.theme.muted,
            warning: settings.theme.warning,
            critical: settings.theme.critical
        )
        let darkMode = theme.mode.lowercased() != "light"
        let shadowCol = darkMode
            ? CGColor(srgbRed: 0, green: 0, blue: 0, alpha: 0.36)
            : CGColor(srgbRed: 1, green: 1, blue: 1, alpha: 0.43)

        func sx(_ v: CGFloat) -> CGFloat { v * scale }
        func rgba(_ hex: String, _ alpha: Double = 1.0) -> CGColor {
            let c = ColorMath.hexToRGB(hex)
            return CGColor(srgbRed: c.r / 255.0, green: c.g / 255.0, blue: c.b / 255.0, alpha: max(0, min(1, alpha)))
        }
        func statusColor(_ level: String, _ normal: String) -> String {
            switch level {
            case "critical": return theme.critical
            case "warning": return theme.warning
            case "unknown": return theme.muted
            default: return normal
            }
        }
        func fmt(_ v: Double?, _ prec: Int = 1) -> String {
            guard let v, v.isFinite else { return "--" }
            return String(format: "%.\(prec)f", v)
        }
        func gib(_ bytes: Int64?) -> String {
            guard let b = bytes, b >= 0 else { return "--" }
            return String(format: "%.1f", Double(b) / 1_073_741_824.0)
        }
        func speed(_ bps: Double?) -> String {
            guard let v = bps, v.isFinite else { return "--" }
            if v >= 1_073_741_824 { return String(format: "%.1f GiB/s", v / 1_073_741_824.0) }
            if v >= 1_048_576 { return String(format: "%.1f MiB/s", v / 1_048_576.0) }
            if v >= 1024 { return String(format: "%.1f KiB/s", v / 1024.0) }
            return String(format: "%.0f B/s", max(0, v))
        }

        func makeLine(_ str: String, font: CTFont, color: CGColor) -> CTLine {
            let attrs: [NSAttributedString.Key: Any] = [
                kCTFontAttributeName as NSAttributedString.Key: font,
                kCTForegroundColorAttributeName as NSAttributedString.Key: color,
            ]
            return CTLineCreateWithAttributedString(NSAttributedString(string: str, attributes: attrs))
        }

        func lineWidth(_ str: String, font: CTFont) -> CGFloat {
            guard !str.isEmpty else { return 0 }
            let line = makeLine(str, font: font, color: CGColor(srgbRed: 1, green: 1, blue: 1, alpha: 1))
            return CGFloat(CTLineGetTypographicBounds(line, nil, nil, nil))
        }

        func ellipsize(_ s: String, font: CTFont, maxWPx: CGFloat) -> String {
            if s.isEmpty || lineWidth(s, font: font) <= maxWPx { return s }
            let chars = Array(s)
            var lo = 0, hi = chars.count
            while lo < hi {
                let mid = (lo + hi + 1) / 2
                let cand = String(chars[0..<mid]) + "…"
                if lineWidth(cand, font: font) <= maxWPx { lo = mid } else { hi = mid - 1 }
            }
            return String(chars[0..<lo]) + "…"
        }

        @discardableResult
        func drawText(_ text: String, x: CGFloat, baselineY: CGFloat, size: CGFloat, family: String, hex: String, maxW: CGFloat? = nil, bold: Bool = false, alpha: Double = 1.0) -> CGFloat {
            guard !text.isEmpty else { return 0 }
            let f = fonts.font(family: family, size: sx(size), bold: bold, text: text)
            let s = maxW.map { ellipsize(text, font: f, maxWPx: sx($0)) } ?? text
            let pxX = sx(x), pxY = sx(baselineY)
            if alpha >= 0.55 {
                let shLine = makeLine(s, font: f, color: shadowCol)
                ctx.textPosition = CGPoint(x: pxX, y: pxY + max(1, sx(1)))
                CTLineDraw(shLine, ctx)
            }
            let line = makeLine(s, font: f, color: rgba(hex, alpha))
            ctx.textPosition = CGPoint(x: pxX, y: pxY)
            CTLineDraw(line, ctx)
            return CGFloat(CTLineGetTypographicBounds(line, nil, nil, nil)) / scale
        }

        @discardableResult
        func drawTextRight(_ text: String, rightX: CGFloat, baselineY: CGFloat, size: CGFloat, family: String, hex: String, maxW: CGFloat? = nil, bold: Bool = false, alpha: Double = 1.0) -> CGFloat {
            guard !text.isEmpty else { return 0 }
            let f = fonts.font(family: family, size: sx(size), bold: bold, text: text)
            let s = maxW.map { ellipsize(text, font: f, maxWPx: sx($0)) } ?? text
            let wLog = lineWidth(s, font: f) / scale
            return drawText(s, x: rightX - wLog, baselineY: baselineY, size: size, family: family, hex: hex, maxW: nil, bold: bold, alpha: alpha)
        }

        func drawTextCentered(_ text: String, rect: CGRect, size: CGFloat, family: String, hex: String, bold: Bool = true, alpha: Double = 1.0, shadow: Bool = true) {
            guard !text.isEmpty else { return }
            let f = fonts.font(family: family, size: sx(size), bold: bold, text: text)
            let line = makeLine(text, font: f, color: rgba(hex, alpha))
            var asc: CGFloat = 0, desc: CGFloat = 0, lead: CGFloat = 0
            let w = CGFloat(CTLineGetTypographicBounds(line, &asc, &desc, &lead))
            let pxX = sx(rect.midX) - w * 0.5
            let pxY = sx(rect.midY) + (asc - desc) * 0.5
            if shadow {
                let shLine = makeLine(text, font: f, color: shadowCol)
                ctx.textPosition = CGPoint(x: pxX, y: pxY + max(1, sx(0.8)))
                CTLineDraw(shLine, ctx)
            }
            ctx.textPosition = CGPoint(x: pxX, y: pxY)
            CTLineDraw(line, ctx)
        }

        func drawFitted(_ text: String, x: CGFloat, baselineY: CGFloat, size: CGFloat, family: String, maxW: CGFloat, hex: String) {
            guard !text.isEmpty else { return }
            let f = fonts.font(family: family, size: sx(size), bold: true, text: text)
            let wLog = lineWidth(text, font: f) / scale
            let finalSz = (wLog > maxW && wLog > 0) ? max(size * 0.75, size * maxW / wLog) : size
            drawText(text, x: x, baselineY: baselineY, size: finalSz, family: family, hex: hex, maxW: maxW, bold: true)
        }

        func drawRing(cx: CGFloat, cy: CGFloat, value: Double?, hex: String) {
            let r = sx(12.6)
            let lw = max(2, sx(5.2))
            let center = CGPoint(x: sx(cx), y: sx(cy))
            ctx.setLineWidth(lw)
            ctx.setLineCap(.round)
            ctx.setStrokeColor(rgba(theme.text, 0.18))
            ctx.addArc(center: center, radius: r, startAngle: 0, endAngle: .pi * 2, clockwise: false)
            ctx.strokePath()
            if let v = value, v.isFinite, v > 0.5 {
                let clamped = min(100.0, max(0.0, v))
                let start = -CGFloat.pi * 0.5
                let end = start + CGFloat(clamped / 100.0) * .pi * 2.0
                ctx.setStrokeColor(rgba(hex, 1.0))
                ctx.addArc(center: center, radius: r, startAngle: start, endAngle: end, clockwise: false)
                ctx.strokePath()
            }
        }

        func drawArrow(x: CGFloat, y: CGFloat, dir: CGFloat, hex: String) {
            ctx.setStrokeColor(rgba(hex, 1.0))
            ctx.setLineWidth(max(1.2, sx(1.8)))
            ctx.setLineCap(.round)
            ctx.setLineJoin(.round)
            ctx.move(to: CGPoint(x: sx(x), y: sx(y - 6 * dir)))
            ctx.addLine(to: CGPoint(x: sx(x), y: sx(y + 6 * dir)))
            ctx.move(to: CGPoint(x: sx(x - 4), y: sx(y + 2 * dir)))
            ctx.addLine(to: CGPoint(x: sx(x), y: sx(y + 6 * dir)))
            ctx.addLine(to: CGPoint(x: sx(x + 4), y: sx(y + 2 * dir)))
            ctx.strokePath()
        }

        // ---- Clock & Date ----
        let now = Date()
        let nowSec = now.timeIntervalSince1970
        let age = nowSec - (state?.updatedAt ?? 0)
        let stale = age > 8.0 || age < -8.0

        let dfDate = DateFormatter()
        dfDate.locale = Locale(identifier: "en_US_POSIX")
        dfDate.dateFormat = "EEEE, dd MMMM yyyy"
        let dfTime = DateFormatter()
        dfTime.locale = Locale(identifier: "en_US_POSIX")
        dfTime.dateFormat = "HH:mm:ss"

        let dateStr = stale ? dfDate.string(from: now) : (state?.clock?.date ?? dfDate.string(from: now))
        drawFitted(dateStr, x: 12, baselineY: 28, size: 25, family: "Metropolis", maxW: 456, hex: theme.text)
        drawFitted(dfTime.string(from: now), x: 12, baselineY: 98, size: 60, family: "Metropolis", maxW: 456, hex: theme.text)

        // ---- Weather ----
        if let w = state?.weather {
            let wAge = max(0, nowSec - (w.fetchedAt ?? 0))
            let cached = wAge > settings.weather.staleSeconds
            drawFitted("\(fmt(w.temperature))°C | \(w.description ?? "--")", x: 12, baselineY: 154, size: 23, family: "Metropolis", maxW: 456, hex: theme.text)
            let c1: CGFloat = 12, c2: CGFloat = 104, c3: CGFloat = 242, c4: CGFloat = 330
            drawText("Feels Like", x: c1, baselineY: 184, size: 16, family: "Carlito", hex: theme.muted)
            drawText("\(fmt(w.feels)) °C", x: c2, baselineY: 184, size: 16, family: "Carlito", hex: theme.text)
            drawText("Humidity", x: c1, baselineY: 207, size: 16, family: "Carlito", hex: theme.muted)
            drawText("\(fmt(w.humidity, 0)) %", x: c2, baselineY: 207, size: 16, family: "Carlito", hex: theme.text)
            drawText("Rainfall", x: c1, baselineY: 230, size: 16, family: "Carlito", hex: theme.muted)
            drawText("\(fmt(w.rain, 2)) mm", x: c2, baselineY: 230, size: 16, family: "Carlito", hex: theme.text)
            drawText("Rain Chance", x: c1, baselineY: 253, size: 16, family: "Carlito", hex: theme.muted)
            drawText("\(w.rainProb ?? 0) %", x: c2, baselineY: 253, size: 16, family: "Carlito", hex: theme.text)
            drawText("Wind", x: c1, baselineY: 276, size: 16, family: "Carlito", hex: theme.muted)
            drawText("\(fmt(w.wind)) km/h \(w.direction ?? "")", x: c2, baselineY: 276, size: 16, family: "Carlito", hex: theme.text)

            drawText("Air Quality", x: c3, baselineY: 184, size: 16, family: "Carlito", hex: theme.muted)
            drawText(fmt(w.aqi, 0), x: c4, baselineY: 184, size: 16, family: "Carlito", hex: theme.text)
            drawText("PM2.5", x: c3, baselineY: 207, size: 16, family: "Carlito", hex: theme.muted)
            drawText("\(fmt(w.pm25, 1)) μg/m³", x: c4, baselineY: 207, size: 16, family: "Carlito", hex: theme.text)
            drawText("UV Index", x: c3, baselineY: 230, size: 16, family: "Carlito", hex: theme.muted)
            drawText(fmt(w.uvIndex, 1), x: c4, baselineY: 230, size: 16, family: "Carlito", hex: theme.text)
            drawText("Sunrise", x: c3, baselineY: 253, size: 16, family: "Carlito", hex: theme.muted)
            drawText(w.sunrise ?? "--:--", x: c4, baselineY: 253, size: 16, family: "Carlito", hex: theme.text)
            drawText("Sunset", x: c3, baselineY: 276, size: 16, family: "Carlito", hex: theme.muted)
            drawText(w.sunset ?? "--:--", x: c4, baselineY: 276, size: 16, family: "Carlito", hex: theme.text)
            if cached {
                drawText("Weather: cached / refresh unavailable", x: 12, baselineY: 291, size: 11, family: "Carlito", hex: theme.warning, maxW: 456)
            }
        } else {
            let msg = settings.weather.enabled ? "Weather unavailable" : "Weather disabled"
            drawText(msg, x: 12, baselineY: 154, size: 23, family: "League Spartan", hex: theme.muted, maxW: 456, bold: true)
            drawText("Waiting for a valid cached or online update", x: 12, baselineY: 184, size: 16, family: "Carlito", hex: theme.muted, maxW: 456)
        }

        // ---- System Metrics Foreground (Apple Silicon Native 4-Card Layout) ----
        let cpuVal = stale ? nil : state?.cpu
        let ram = stale ? nil : state?.ram
        let gpu = stale ? nil : state?.gpu
        let temp = stale ? nil : state?.temperature
        let battery = stale ? nil : state?.battery
        let cpuLvl = stale ? "unknown" : (state?.alerts.cpu ?? "unknown")
        let ramLvl = stale ? "unknown" : (state?.alerts.ram ?? "unknown")
        let tempLvl = stale ? "unknown" : (state?.alerts.temperature ?? "unknown")

        // Card 1: CPU (utilization % + live die temp)
        drawRing(cx: 48, cy: 339, value: cpuVal, hex: statusColor(cpuLvl, theme.accent))
        drawText("CPU", x: 84, baselineY: 323, size: 12, family: "Carlito", hex: theme.muted, bold: true)
        drawText("\(fmt(cpuVal, 0))%", x: 84, baselineY: 347, size: 23, family: "Metropolis", hex: statusColor(cpuLvl, theme.text), maxW: 130, bold: true)
        let cpuSub: String
        if let c = temp?.celsius {
            cpuSub = "Die  \(fmt(c, 0)) °C"
        } else if let g = temp?.clockGHz {
            cpuSub = "Clock  \(fmt(g, 2)) GHz"
        } else {
            cpuSub = "Thermal  \(temp?.label ?? "Nominal")"
        }
        drawText(cpuSub, x: 84, baselineY: 366, size: 13.5, family: "Carlito", hex: statusColor(tempLvl, theme.muted), maxW: 132)

        // Card 2: MEMORY (Unified Memory % + Used/Total + OK or Swap > 100 MiB)
        drawRing(cx: 286, cy: 339, value: ram?.percent, hex: statusColor(ramLvl, theme.text))
        drawText("MEMORY", x: 322, baselineY: 323, size: 12, family: "Carlito", hex: theme.muted, bold: true)
        drawText("\(fmt(ram?.percent, 0))%", x: 322, baselineY: 347, size: 23, family: "Metropolis", hex: statusColor(ramLvl, theme.text), maxW: 130, bold: true)
        let memRatio: String
        if let used = ram?.used, let total = ram?.total, total > 0 {
            let uG = Double(used) / 1_073_741_824.0
            let tG = Int((Double(total) / 1_073_741_824.0).rounded())
            memRatio = String(format: "%.1f/%dG", uG, tG)
        } else {
            memRatio = "--"
        }
        let swapBytes = ram?.swapUsed ?? 0
        let memStatus: String
        if (ram?.pressureLevel ?? 1) >= 4 {
            memStatus = "Crit"
        } else if (ram?.pressureLevel ?? 1) >= 2 {
            memStatus = "Warn"
        } else if swapBytes > 104_857_600 { // > 100 MiB
            memStatus = String(format: "Swap %.1fG", Double(swapBytes) / 1_073_741_824.0)
        } else {
            memStatus = "OK"
        }
        drawText("\(memRatio) · \(memStatus)", x: 322, baselineY: 366, size: 12.8, family: "Carlito", hex: statusColor(ramLvl, theme.muted), maxW: 138)

        // Card 3: GPU (Metal % + active GPU memory or temp)
        drawRing(cx: 48, cy: 427, value: gpu?.percent, hex: theme.accent)
        drawText("GPU", x: 84, baselineY: 411, size: 12, family: "Carlito", hex: theme.muted, bold: true)
        drawText("\(fmt(gpu?.percent, 0))%", x: 84, baselineY: 435, size: 23, family: "Metropolis", hex: theme.text, maxW: 130, bold: true)
        let gpuSub: String
        if let gt = gpu?.celsius {
            gpuSub = "Temp  \(fmt(gt, 0)) °C"
        } else if let gMem = gpu?.vramUsed, gMem > 0 {
            gpuSub = "Mem  \(gib(gMem)) GiB"
        } else {
            gpuSub = "Metal · Unified"
        }
        drawText(gpuSub, x: 84, baselineY: 454, size: 13.5, family: "Carlito", hex: theme.muted, maxW: 132)

        // Card 4: POWER (MacBook battery % + live System Watts) or SYSTEM (Desktop Mac)
        if let b = battery, b.present {
            let lowBatt = !b.externalPower && (b.percent ?? 100) < 20
            let pwrHex = lowBatt ? theme.warning : theme.text
            drawRing(cx: 286, cy: 427, value: b.percent, hex: pwrHex)
            drawText("POWER", x: 322, baselineY: 411, size: 12, family: "Carlito", hex: theme.muted, bold: true)
            drawText("\(fmt(b.percent, 0))%", x: 322, baselineY: 435, size: 23, family: "Metropolis", hex: pwrHex, maxW: 130, bold: true)
            let stateTag = b.charging ? "Chg" : (b.externalPower ? "AC" : "Bat")
            let pwrSub: String
            if let w = b.systemWatts {
                pwrSub = String(format: "%@ · %.1f W", stateTag, w)
            } else if let h = b.healthPercent {
                pwrSub = String(format: "%@ · %.0f%% Health", stateTag, h)
            } else {
                pwrSub = b.charging ? "Charging" : (b.externalPower ? "AC Power" : "On Battery")
            }
            drawText(pwrSub, x: 322, baselineY: 454, size: 13.5, family: "Carlito", hex: lowBatt ? theme.warning : theme.muted, maxW: 138)
        } else {
            let tLabel = temp?.label ?? "Nominal"
            let gaugePct: Double
            let sysHex: String
            switch tLabel {
            case "Critical": gaugePct = 100; sysHex = theme.critical
            case "Serious":  gaugePct = 82;  sysHex = theme.warning
            case "Fair":     gaugePct = 55;  sysHex = theme.text
            default:         gaugePct = 22;  sysHex = theme.accent
            }
            drawRing(cx: 286, cy: 427, value: gaugePct, hex: sysHex)
            drawText("SYSTEM", x: 322, baselineY: 411, size: 12, family: "Carlito", hex: theme.muted, bold: true)
            drawText(tLabel, x: 322, baselineY: 435, size: 20, family: "Metropolis", hex: theme.text, maxW: 132, bold: true)
            let sysSub: String
            if let c = temp?.celsius {
                sysSub = "AC · Die \(fmt(c, 0)) °C"
            } else if let w = temp?.systemPowerW {
                sysSub = String(format: "AC · %.1f W", w)
            } else {
                sysSub = "AC Power"
            }
            drawText(sysSub, x: 322, baselineY: 454, size: 13.5, family: "Carlito", hex: theme.muted, maxW: 138)
        }

        // Network
        let net = stale ? nil : state?.network
        let netUp = net?.up ?? false
        let netCol = netUp ? theme.text : theme.warning
        let ifName = net?.interfaceName ?? "--"
        drawText("NETWORK  /  \(ifName)\(netUp ? "" : "  /  link unavailable")", x: 28, baselineY: 496, size: 11, family: "Carlito", hex: netCol, maxW: 424, bold: true)
        drawArrow(x: 32, y: 523, dir: 1.0, hex: theme.accent)
        drawArrow(x: 263, y: 523, dir: -1.0, hex: theme.accent)
        drawText(speed(net?.rx), x: 48, baselineY: 529, size: 18, family: "Carlito", hex: netCol, maxW: 176, bold: true)
        drawText(speed(net?.tx), x: 279, baselineY: 529, size: 18, family: "Carlito", hex: netCol, maxW: 169, bold: true)

        if stale {
            drawText("Telemetry warming up...", x: 12, baselineY: 562, size: 12, family: "Carlito", hex: theme.warning, maxW: 456)
        }

        // Music Now Playing
        let mStatus = settings.music.enabled ? (music?.status ?? "No player") : "Disabled"
        let mPlayer = music?.player ?? ""
        let mHdr = "MUSIC  /  \(mStatus)" + (mPlayer.isEmpty ? "" : " · \(mPlayer)")
        drawText(mHdr, x: 12, baselineY: 582, size: 12, family: "Carlito", hex: theme.muted, maxW: 456, bold: true)
        drawText((music?.title.isEmpty == false ? music!.title : "No music playing"), x: 12, baselineY: 616, size: 25, family: "YuPearl", hex: theme.text, maxW: 456, bold: true)
        drawText(music?.artist ?? "", x: 12, baselineY: 643, size: 17, family: "YuPearl", hex: theme.muted, maxW: 456)
        drawText(music?.album ?? "", x: 12, baselineY: 665, size: 14, family: "YuPearl", hex: theme.muted, maxW: 456)

        // Divider
        ctx.setStrokeColor(rgba(theme.text, 0.22))
        ctx.setLineWidth(max(1, sx(1.0)))
        ctx.move(to: CGPoint(x: sx(12), y: sx(694)))
        ctx.addLine(to: CGPoint(x: sx(468), y: sx(694)))
        ctx.strokePath()

        // Photo / Video Info Card
        let items = frame?.items ?? []
        let sel = items.isEmpty ? 0 : max(0, min(selectedIdx, items.count - 1))
        let item = items.isEmpty ? nil : items[sel]
        let isVideo = (item?.kind.lowercased() == "video")
        let isBoomerang = isVideo && (item?.boomerang ?? false)
        let badge = isBoomerang ? "VIDEO · BOOMERANG" : (isVideo ? "VIDEO" : "PHOTO")
        drawText(badge, x: 28, baselineY: 740, size: 11, family: "Carlito", hex: theme.accent, maxW: 190, bold: true)

        if let item {
            // Strict docs/hdr-sdr-spec.md §5 contract!
            let showHDR = HDRBadgePolicy.shouldShowBadge(
                photoDisplayHDR: photoDisplayHDR,
                kind: item.kind,
                isHDR: item.isHDR,
                hasGainMap: item.hasGainMap
            )
            var rx: CGFloat = 452
            var hasRightBadge = false
            if showHDR {
                let hw = drawTextRight("HDR", rightX: rx, baselineY: 740, size: 11, family: "Metropolis", hex: theme.accent, maxW: 42, bold: true)
                rx -= hw
                hasRightBadge = true
            }
            if let qBadge = MediaQualityBadgePolicy.badge(
                kind: item.kind,
                mediaQuality: item.mediaQuality,
                downloadProgress: item.downloadProgress
            ) {
                if hasRightBadge {
                    let sw = drawTextRight(" · ", rightX: rx, baselineY: 740, size: 11, family: "Carlito", hex: theme.muted, maxW: 20, alpha: 0.72)
                    rx -= sw
                }
                let qw = drawTextRight(
                    qBadge.text,
                    rightX: rx,
                    baselineY: 740,
                    size: 10.5,
                    family: "Metropolis",
                    hex: qBadge.accent ? theme.accent : theme.muted,
                    maxW: 78,
                    bold: true,
                    alpha: qBadge.accent ? 1.0 : 0.90
                )
                rx -= qw
                hasRightBadge = true
            }
            let metaTags = [item.megapixels, item.format].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · ")
            if !metaTags.isEmpty {
                let pref = hasRightBadge ? "\(metaTags) · " : metaTags
                let maxMetaW = max(72, rx - 156)
                drawTextRight(pref, rightX: rx, baselineY: 740, size: 11, family: "Carlito", hex: theme.muted, maxW: maxMetaW, alpha: 0.88)
            }

            let ageStr = relativeAge(item.takenTs)
            let rightDate = [item.weekday, ageStr].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · ")
            let rightDateW = rightDate.isEmpty ? 0 : drawTextRight(rightDate, rightX: 452, baselineY: 772, size: 13, family: "Carlito", hex: theme.muted, maxW: 132, alpha: 0.85)
            let timeDate = [item.time, item.date].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · ")
            drawText(timeDate.isEmpty ? "--" : timeDate, x: 28, baselineY: 773, size: 20.5, family: "Metropolis", hex: theme.text, maxW: max(180, 424 - rightDateW - 12), bold: true)

            let resW = (item.resolution?.isEmpty == false)
                ? drawTextRight(item.resolution!, rightX: 452, baselineY: 800, size: 12.5, family: "Carlito", hex: theme.muted, maxW: 112, alpha: 0.82)
                : 0
            let loc = (item.location?.isEmpty == false) ? item.location! : "Location unavailable"
            drawText(loc, x: 28, baselineY: 801, size: 17.5, family: "Metropolis", hex: theme.text, maxW: max(180, 424 - resW - 12), bold: true, alpha: item.location != nil ? 1.0 : 0.65)

            ctx.setStrokeColor(rgba(theme.text, 0.16))
            ctx.setLineWidth(max(1, sx(1.0)))
            ctx.move(to: CGPoint(x: sx(28), y: sx(818)))
            ctx.addLine(to: CGPoint(x: sx(452), y: sx(818)))
            ctx.strokePath()

            let sizeW = (item.fileSize?.isEmpty == false)
                ? drawTextRight(item.fileSize!, rightX: 452, baselineY: 845, size: 12.5, family: "Carlito", hex: theme.muted, maxW: 78, alpha: 0.82)
                : 0
            let devSpecs = [item.device, item.specs].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · ")
            drawText(devSpecs.isEmpty ? "--" : devSpecs, x: 28, baselineY: 845, size: 13, family: "Carlito", hex: theme.muted, maxW: max(200, 424 - sizeW - 12))
        }

        // Bottom 2-button bar labels
        drawTextCentered("Next Photo", rect: HUDLayout.btnNext, size: 16, family: "Carlito", hex: theme.text, bold: true, alpha: 1.0, shadow: true)
        let canAudio = hasAudibleMedia ?? (isVideo && !isBoomerang && (item?.hasAudio ?? false))
        let btnMode = VideoPlaybackPolicy.rightButtonMode(streamEnded: streamEnded, hasAudibleMedia: canAudio, videoMuted: videoMuted)
        let audioLabel: String
        let audioHex: String
        let audioAlpha: CGFloat
        let audioActive: Bool
        switch btnMode {
        case .replay:
            audioLabel = "Replay Video"
            audioHex = theme.accent
            audioAlpha = 1.0
            audioActive = true
        case .soundOn:
            audioLabel = "Sound On"
            audioHex = theme.accent
            audioAlpha = 1.0
            audioActive = true
        case .soundOff:
            audioLabel = "Sound Off"
            audioHex = theme.text
            audioAlpha = 1.0
            audioActive = true
        case .disabled:
            audioLabel = "No Audible Media"
            audioHex = theme.text
            audioAlpha = 0.42
            audioActive = false
        }
        drawTextCentered(
            audioLabel,
            rect: HUDLayout.btnAudio,
            size: 16,
            family: "Carlito",
            hex: audioHex,
            bold: true,
            alpha: audioAlpha,
            shadow: audioActive
        )

        return ctx.makeImage()
    }

    private func relativeAge(_ takenTs: Double?) -> String? {
        guard let ts = takenTs, ts > 0 else { return nil }
        let days = Int((Date().timeIntervalSince1970 - ts) / 86_400)
        if days <= 0 { return "Today" }
        if days == 1 { return "Yesterday" }
        if days < 30 { return "\(days)d ago" }
        if days < 365 { return "\(days / 30)mo ago" }
        return "\(days / 365)y ago"
    }
}
