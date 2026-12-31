import Foundation
import CoreGraphics

// MARK: - Color Space & HDR/SDR Spec Math (docs/hdr-sdr-spec.md)

public enum ColorMath {
    public struct RGB: Sendable, Equatable {
        public var r: Double
        public var g: Double
        public var b: Double
        public init(_ r: Double, _ g: Double, _ b: Double) {
            self.r = r; self.g = g; self.b = b
        }
    }

    public struct HLS: Sendable, Equatable {
        public var h: Double // [0..1]
        public var l: Double // [0..1]
        public var s: Double // [0..1]
        public init(_ h: Double, _ l: Double, _ s: Double) {
            self.h = h; self.l = l; self.s = s
        }
    }

    @inline(__always)
    public static func clamp01(_ x: Double) -> Double {
        return min(1.0, max(0.0, x))
    }

    public static func srgbToLinear(_ c: Double) -> Double {
        let v = clamp01(c)
        return v <= 0.04045 ? (v / 12.92) : pow((v + 0.055) / 1.055, 2.4)
    }

    public static func linearToSRGB(_ c: Double) -> Double {
        let v = clamp01(c)
        return v <= 0.0031308 ? (12.92 * v) : (1.055 * pow(v, 1.0 / 2.4) - 0.055)
    }

    public static func p3LinearToBT709(_ c: RGB) -> RGB {
        return RGB(
             1.2249401 * c.r - 0.2249402 * c.g,
            -0.0420569 * c.r + 1.0420571 * c.g,
            -0.0196376 * c.r - 0.0786361 * c.g + 1.0982736 * c.b
        )
    }

    public static func bt709LinearToP3(_ c: RGB) -> RGB {
        return RGB(
             0.8224621 * c.r + 0.1775380 * c.g,
             0.0331941 * c.r + 0.9668058 * c.g,
             0.0170827 * c.r + 0.0723974 * c.g + 0.9105199 * c.b
        )
    }

    public static func bt2020LinearToBT709(_ c: RGB) -> RGB {
        return RGB(
             1.6604910 * c.r - 0.5876411 * c.g - 0.0728499 * c.b,
            -0.1245505 * c.r + 1.1328999 * c.g - 0.0083494 * c.b,
            -0.0181508 * c.r - 0.1005789 * c.g + 1.1187297 * c.b
        )
    }

    // Exact parity with assets/shaders/luminadesk.metal & docs/hdr-sdr-spec.md §3
    public static func hlgOETFInv(_ v: Double) -> Double {
        let c = clamp01(v)
        if c <= 0.5 { return (c * c) / 3.0 }
        return (exp((c - 0.55991073) / 0.17883277) + 0.28466892) / 12.0
    }

    public static func pqEOTFNits(_ v: Double) -> Double {
        let c = clamp01(v)
        let m1 = 2610.0 / 16384.0
        let m2 = 2523.0 / 32.0
        let c1 = 3424.0 / 4096.0
        let c2 = 2413.0 / 128.0
        let c3 = 2392.0 / 128.0
        let vp = pow(max(c, 0.0), 1.0 / m2)
        let num = max(vp - c1, 0.0)
        let den = max(c2 - c3 * vp, 1e-6)
        return 10000.0 * pow(num / den, 1.0 / m1)
    }

    public static func hableCurve(_ x: Double) -> Double {
        let a = 0.15, b = 0.50, c = 0.10, d = 0.20, e = 0.02, f = 0.30
        return (x * (x * a + b * c) + d * e) / (x * (x * a + b) + d * f) - e / f
    }

    /// Reference HLG -> sRGB gray value [0..255] matching docs/hdr-sdr-spec.md §3.3 (npl=130, Hable desat=0, peak=10)
    public static func tonemapHLGGrayToSRGB255(_ hlgSignal: Double) -> Int {
        let e = hlgOETFInv(hlgSignal)
        let ys = e // gray: sum(weights) == 1
        let ootf = ys > 1e-8 ? (1000.0 * pow(ys, 0.2)) : 0.0
        let lin = (e * ootf) / 130.0
        let mapped = lin > 1e-6 ? clamp01(hableCurve(lin) / hableCurve(10.0)) : 0.0
        return Int((linearToSRGB(mapped) * 255.0).rounded())
    }

    /// Reference PQ -> sRGB gray value [0..255] matching docs/hdr-sdr-spec.md §3.3 (npl=130, Hable desat=0, peak=10)
    public static func tonemapPQNitsToSRGB255(_ nits: Double) -> Int {
        let lin = max(0.0, nits) / 130.0
        let mapped = lin > 1e-6 ? clamp01(hableCurve(lin) / hableCurve(10.0)) : 0.0
        return Int((linearToSRGB(mapped) * 255.0).rounded())
    }

    public static func relativeLuminance255(_ rgb: RGB) -> Double {
        return 0.2126 * srgbToLinear(rgb.r / 255.0)
             + 0.7152 * srgbToLinear(rgb.g / 255.0)
             + 0.0722 * srgbToLinear(rgb.b / 255.0)
    }

    public static func contrastRatio(_ l1: Double, _ l2: Double) -> Double {
        let hi = max(l1, l2)
        let lo = min(l1, l2)
        return (hi + 0.05) / (lo + 0.05)
    }

    public static func rgbToHex(_ rgb: RGB) -> String {
        let r = min(255, max(0, Int(rgb.r.rounded())))
        let g = min(255, max(0, Int(rgb.g.rounded())))
        let b = min(255, max(0, Int(rgb.b.rounded())))
        return String(format: "%02X%02X%02X", r, g, b)
    }

    public static func hexToRGB(_ hex: String) -> RGB {
        let s = hex.trimmingCharacters(in: CharacterSet(charactersIn: "# ")).uppercased()
        guard s.count == 6, let val = Int(s, radix: 16) else {
            return RGB(255, 255, 255)
        }
        return RGB(Double((val >> 16) & 0xFF), Double((val >> 8) & 0xFF), Double(val & 0xFF))
    }

    public static func rgbToHLS(_ rgb01: RGB) -> HLS {
        let r = clamp01(rgb01.r), g = clamp01(rgb01.g), b = clamp01(rgb01.b)
        let maxc = max(r, g, b), minc = min(r, g, b)
        let l = (minc + maxc) / 2.0
        if minc == maxc { return HLS(0, l, 0) }
        let s = l <= 0.5 ? (maxc - minc) / (maxc + minc) : (maxc - minc) / (2.0 - maxc - minc)
        let rc = (maxc - r) / (maxc - minc)
        let gc = (maxc - g) / (maxc - minc)
        let bc = (maxc - b) / (maxc - minc)
        var h: Double
        if r == maxc { h = bc - gc }
        else if g == maxc { h = 2.0 + rc - bc }
        else { h = 4.0 + gc - rc }
        h = (h / 6.0).truncatingRemainder(dividingBy: 1.0)
        if h < 0 { h += 1.0 }
        return HLS(h, l, s)
    }

    public static func hlsToRGB(_ hls: HLS) -> RGB {
        let h = ((hls.h.truncatingRemainder(dividingBy: 1.0)) + 1.0).truncatingRemainder(dividingBy: 1.0)
        let l = clamp01(hls.l), s = clamp01(hls.s)
        if s == 0 { return RGB(l, l, l) }
        let m2 = l <= 0.5 ? l * (1.0 + s) : l + s - l * s
        let m1 = 2.0 * l - m2
        func v(_ hue: Double) -> Double {
            var hh = hue.truncatingRemainder(dividingBy: 1.0)
            if hh < 0 { hh += 1.0 }
            if hh < 1.0 / 6.0 { return m1 + (m2 - m1) * hh * 6.0 }
            if hh < 0.5 { return m2 }
            if hh < 2.0 / 3.0 { return m1 + (m2 - m1) * (2.0 / 3.0 - hh) * 6.0 }
            return m1
        }
        return RGB(v(h + 1.0 / 3.0), v(h), v(h - 1.0 / 3.0))
    }

    public static func hueDist(_ h1: Double, _ h2: Double) -> Double {
        var d = abs(h1 - h2).truncatingRemainder(dividingBy: 1.0)
        if d < 0 { d += 1.0 }
        return min(d, 1.0 - d)
    }

    public static func hueLerp(_ h1: Double, _ h2: Double, _ t: Double) -> Double {
        var diff = ((h2 - h1 + 0.5).truncatingRemainder(dividingBy: 1.0)) - 0.5
        if diff < -0.5 { diff += 1.0 }
        var out = (h1 + diff * t).truncatingRemainder(dividingBy: 1.0)
        if out < 0 { out += 1.0 }
        return out
    }

    // MARK: - Pixel Sampling & 64-bit dHash

    public static func sampleRGBPixels(from image: CGImage, width: Int, height: Int, cropRect: CGRect? = nil) -> [UInt8] {
        let src: CGImage
        if let crop = cropRect, let cropped = image.cropping(to: crop) {
            src = cropped
        } else {
            src = image
        }
        var buf = [UInt8](repeating: 0, count: width * height * 4)
        let cs = CGColorSpace(name: CGColorSpace.sRGB) ?? CGColorSpaceCreateDeviceRGB()
        guard let ctx = CGContext(
            data: &buf,
            width: width,
            height: height,
            bitsPerComponent: 8,
            bytesPerRow: width * 4,
            space: cs,
            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
        ) else {
            return buf
        }
        ctx.interpolationQuality = .low
        ctx.draw(src, in: CGRect(x: 0, y: 0, width: width, height: height))
        return buf
    }

    public static func computeDHash64(from image: CGImage) -> UInt64 {
        let px = sampleRGBPixels(from: image, width: 9, height: 8)
        var hash: UInt64 = 0
        var bit = 0
        for y in 0..<8 {
            for x in 0..<8 {
                let i0 = (y * 9 + x) * 4
                let i1 = (y * 9 + x + 1) * 4
                let l0 = 0.299 * Double(px[i0]) + 0.587 * Double(px[i0 + 1]) + 0.114 * Double(px[i0 + 2])
                let l1 = 0.299 * Double(px[i1]) + 0.587 * Double(px[i1 + 1]) + 0.114 * Double(px[i1 + 2])
                if l1 > l0 {
                    hash |= (1 << bit)
                }
                bit += 1
            }
        }
        return hash
    }

    public static func hammingDistance(_ a: UInt64, _ b: UInt64) -> Int {
        return (a ^ b).nonzeroBitCount
    }

    // MARK: - Ambient Tone Extraction & Spatial Gradient + WCAG AA Theme

    private static func quantizeTones(from image: CGImage, crop: CGRect? = nil, maxBins: Int = 10) -> [(score: Double, hls: HLS, rgb: RGB, frac: Double)] {
        let px = sampleRGBPixels(from: image, width: 56, height: 56, cropRect: crop)
        let total = 56 * 56
        // 3-bit per channel quantization (512 bins) merges natural gradients cleanly like MEDIANCUT
        var buckets: [Int: (r: Double, g: Double, b: Double, n: Int)] = [:]
        for i in 0..<total {
            let r = Int(px[i * 4])
            let g = Int(px[i * 4 + 1])
            let b = Int(px[i * 4 + 2])
            let key = ((r >> 5) << 6) | ((g >> 5) << 3) | (b >> 5)
            let cur = buckets[key] ?? (0, 0, 0, 0)
            buckets[key] = (cur.r + Double(r), cur.g + Double(g), cur.b + Double(b), cur.n + 1)
        }
        let sorted = buckets.values.sorted { $0.n > $1.n }.prefix(maxBins * 2)
        var out: [(score: Double, hls: HLS, rgb: RGB, frac: Double)] = []
        for b in sorted {
            let n = Double(max(1, b.n))
            let rgb = RGB(b.r / n, b.g / n, b.b / n)
            let hls = rgbToHLS(RGB(rgb.r / 255.0, rgb.g / 255.0, rgb.b / 255.0))
            let frac = n / Double(total)
            if frac < 0.03 || hls.l < 0.03 || hls.l > 0.97 { continue }
            let satBoost = 0.20 + 0.80 * pow(min(hls.s, 0.90), 0.72)
            let lumWeight = 1.0 - abs(hls.l - 0.50) * 0.65
            let score = (0.20 + 0.80 * sqrt(frac)) * satBoost * lumWeight
            out.append((score, hls, rgb, frac))
        }
        out.sort { $0.score > $1.score }
        return out.isEmpty ? [(1.0, HLS(0.60, 0.28, 0.30), RGB(50, 72, 93), 1.0)] : out
    }

    public static func extractAmbientTones(from image: CGImage, crop: CGRect? = nil) -> [HLS] {
        let scored = quantizeTones(from: image, crop: crop)
        var distinct: [HLS] = []
        for item in scored {
            let hls = item.hls
            if distinct.allSatisfy({ hueDist(hls.h, $0.h) > 0.07 || abs(hls.l - $0.l) > 0.22 }) {
                distinct.append(hls)
            }
            if distinct.count >= 4 { break }
        }
        return distinct.isEmpty ? [scored[0].hls] : distinct
    }

    public static func extractDominantAccent(from image: CGImage, fallbackHex: String = "FF83AB") -> RGB {
        let scored = quantizeTones(from: image, crop: nil)
        var bestScore = -1.0
        var bestRGB: RGB?
        for item in scored {
            let hls = item.hls
            if hls.s < 0.18 || hls.l < 0.10 || hls.l > 0.92 { continue }
            // Match core/photoframe_win.py :: extract_dominant_accent fraction weighting
            let score = pow(hls.s, 1.4) * (0.25 + 0.75 * sqrt(item.frac)) * (1.0 - abs(hls.l - 0.52))
            if score > bestScore {
                bestScore = score
                bestRGB = item.rgb
            }
        }
        return bestRGB ?? hexToRGB(fallbackHex)
    }

    public static func tuneAccentForContrast(_ rgb: RGB, bgLum: Double, darkMode: Bool, minRatio: Double = 4.6) -> String {
        let hls = rgbToHLS(RGB(rgb.r / 255.0, rgb.g / 255.0, rgb.b / 255.0))
        let s = max(0.45, min(0.88, hls.s))
        let step = darkMode ? 0.025 : -0.025
        var curL = darkMode ? max(0.58, hls.l) : min(0.42, hls.l)
        for _ in 0..<36 {
            let rr = hlsToRGB(HLS(hls.h, curL, s))
            let cand = RGB((rr.r * 255.0).rounded(), (rr.g * 255.0).rounded(), (rr.b * 255.0).rounded())
            if contrastRatio(relativeLuminance255(cand), bgLum) >= minRatio {
                return rgbToHex(cand)
            }
            curL = max(0.08, min(0.95, curL + step))
        }
        let rr = hlsToRGB(HLS(hls.h, curL, s))
        return rgbToHex(RGB((rr.r * 255.0).rounded(), (rr.g * 255.0).rounded(), (rr.b * 255.0).rounded()))
    }

    private static func harmonizeHLS(_ hls: HLS, anchor: HLS, darkMode: Bool, pull: Double) -> RGB {
        let hOut = hueLerp(hls.h, anchor.h, pull)
        let sOut = max(darkMode ? 0.28 : 0.26, min(darkMode ? 0.66 : 0.52, hls.s * 0.92 + 0.18))
        let lTarget = darkMode
            ? max(0.18, min(0.42, 0.17 + hls.l * 0.28))
            : max(0.58, min(0.82, 0.58 + hls.l * 0.24))
        let lOut = lTarget * (1.0 - pull * 0.3) + anchor.l * (pull * 0.3)
        let c = hlsToRGB(HLS(hOut, lOut, sOut))
        return RGB(c.r * 255.0, c.g * 255.0, c.b * 255.0)
    }

    private static func pickDistinctTone(_ cands: [HLS], usedHues: [Double]) -> HLS {
        guard !usedHues.isEmpty, cands.count > 1 else { return cands[0] }
        let top = cands[0]
        if usedHues.allSatisfy({ hueDist(top.h, $0) >= 0.09 }) { return top }
        for cand in cands.dropFirst() {
            if cand.s >= 0.12 && usedHues.allSatisfy({ hueDist(cand.h, $0) >= 0.11 }) {
                return cand
            }
        }
        return top
    }

    public static func computeSpatialGradientAndTheme(
        images: [CGImage],
        slotsPhys: [CGRect],
        screenWidth: Double,
        screenHeight: Double,
        hudRect: CGRect,
        galleryRect: CGRect,
        layoutMode: String,
        fallbackAccentHex: String = "FF83AB"
    ) -> (GradientSpec, ThemeSpec) {
        let W = max(1.0, screenWidth)
        let H = max(1.0, screenHeight)
        let hasHUD = (layoutMode != "gallery_only" && hudRect.width > 0)

        var lums: [Double] = []
        for img in images.prefix(3) {
            let px = sampleRGBPixels(from: img, width: 24, height: 24)
            var sr = 0.0, sg = 0.0, sb = 0.0
            let n = 24 * 24
            for i in 0..<n {
                sr += Double(px[i * 4])
                sg += Double(px[i * 4 + 1])
                sb += Double(px[i * 4 + 2])
            }
            lums.append(relativeLuminance255(RGB(sr / Double(n), sg / Double(n), sb / Double(n))))
        }
        let avgLum = lums.reduce(0, +) / Double(max(1, lums.count))
        let darkMode = avgLum <= 0.44

        var rawAnchors: [(Double, Double, HLS, Double)] = []
        var usedHues: [Double] = []

        func addAnchor(img: CGImage, crop: CGRect?, nx: Double, ny: Double, w: Double) {
            let cands = extractAmbientTones(from: img, crop: crop)
            let chosen = pickDistinctTone(cands, usedHues: usedHues)
            usedHues.append(chosen.h)
            rawAnchors.append((nx, ny, chosen, w))
        }

        if images.count == 1, let img = images.first, let slot = slotsPhys.first {
            let iw = Double(img.width), ih = Double(img.height)
            let zones: [(CGRect, Double, Double, Double)] = [
                (CGRect(x: 0, y: 0, width: iw * 0.5, height: ih * 0.5), (slot.minX + slot.width * 0.20) / W, (slot.minY + slot.height * 0.18) / H, 1.15),
                (CGRect(x: iw * 0.5, y: 0, width: iw * 0.5, height: ih * 0.5), (slot.minX + slot.width * 0.85) / W, (slot.minY + slot.height * 0.20) / H, 1.15),
                (CGRect(x: 0, y: ih * 0.5, width: iw * 0.5, height: ih * 0.5), (slot.minX + slot.width * 0.20) / W, (slot.minY + slot.height * 0.84) / H, 1.10),
                (CGRect(x: iw * 0.5, y: ih * 0.5, width: iw * 0.5, height: ih * 0.5), (slot.minX + slot.width * 0.85) / W, (slot.minY + slot.height * 0.84) / H, 1.10),
            ]
            for (crop, nx, ny, w) in zones { addAnchor(img: img, crop: crop, nx: nx, ny: ny, w: w) }
        } else if images.count == 2 {
            for (img, slot) in zip(images, slotsPhys) {
                let iw = Double(img.width), ih = Double(img.height)
                let nx = (slot.minX + slot.width * 0.5) / W
                addAnchor(img: img, crop: CGRect(x: 0, y: 0, width: iw, height: ih * 0.5), nx: nx, ny: (slot.minY + slot.height * 0.18) / H, w: 1.20)
                addAnchor(img: img, crop: CGRect(x: 0, y: ih * 0.5, width: iw, height: ih * 0.5), nx: nx, ny: (slot.minY + slot.height * 0.84) / H, w: 1.15)
            }
        } else {
            let gArea = max(1.0, Double(galleryRect.width * galleryRect.height))
            for (img, slot) in zip(images, slotsPhys) {
                let nx = (slot.minX + slot.width * 0.5) / W
                let ny = (slot.minY + slot.height * 0.5) / H
                let areaW = max(0.85, min(1.45, sqrt(Double(slot.width * slot.height) / gArea) * 1.7))
                addAnchor(img: img, crop: nil, nx: nx, ny: ny, w: areaW)
            }
        }

        if rawAnchors.isEmpty {
            rawAnchors.append((0.5, 0.5, HLS(0.60, 0.25, 0.30), 1.0))
        }

        let first = rawAnchors[0].2
        let baseL = darkMode ? max(0.20, min(0.34, 0.20 + first.l * 0.16)) : max(0.62, min(0.79, 0.60 + first.l * 0.18))
        let anchorRef = HLS(first.h, baseL, max(0.30, min(0.55, first.s * 0.88 + 0.12)))

        var points: [GradientAnchor] = []
        for (idx, (nx, ny, hls, wPt)) in rawAnchors.prefix(5).enumerated() {
            let c = harmonizeHLS(hls, anchor: anchorRef, darkMode: darkMode, pull: idx == 0 ? 0.04 : 0.08)
            points.append(GradientAnchor(x: nx, y: ny, r: c.r / 255.0, g: c.g / 255.0, b: c.b / 255.0, w: wPt))
        }

        if hasHUD {
            let hudCX = (hudRect.minX + hudRect.width * 0.36) / W
            let hudTop = rawAnchors[0].2
            let hudBot = rawAnchors.count > 1 ? rawAnchors[1].2 : rawAnchors[rawAnchors.count - 1].2
            for (hy, src) in [(0.22, hudTop), (0.82, hudBot)] {
                let hlT = darkMode ? max(0.13, min(0.25, baseL - 0.05)) : min(0.83, baseL + 0.05)
                let hsT = max(0.24, min(0.48, src.s * 0.80 + 0.14))
                let rgb = hlsToRGB(HLS(src.h, hlT, hsT))
                points.append(GradientAnchor(x: hudCX, y: hy, r: rgb.r, g: rgb.g, b: rgb.b, w: 1.05))
            }
        }

        let hudRight = hasHUD ? (hudRect.minX + hudRect.width) : 0.0
        let fadeEnd = hasHUD ? min(W, hudRight + max(180.0, W * 0.12)) : 0.0
        let maxA = hasHUD ? ((darkMode ? 0.44 : 0.50) * 0.62) : 0.0
        let tintRGB = darkMode ? RGB(8, 12, 18) : RGB(255, 255, 255)
        let aspect = W / H
        let inv2Sig2 = 1.0 / (2.0 * 0.36 * 0.36)

        let evalRect = hasHUD ? hudRect : galleryRect
        var samples: [RGB] = []
        for syI in 0..<6 {
            let ny = (evalRect.minY + evalRect.height * (Double(syI) + 0.5) / 6.0) / H
            for sxI in 0..<4 {
                let pxX = evalRect.minX + evalRect.width * (Double(sxI) + 0.5) / 4.0
                let nx = pxX / W
                var sr = 0.0, sg = 0.0, sb = 0.0, swSum = 0.0
                for pt in points {
                    let dx = (nx - pt.x) * aspect
                    let dy = ny - pt.y
                    let wv = pt.w * exp(-(dx * dx + dy * dy) * inv2Sig2) + 1e-6
                    sr += pt.r * 255.0 * wv
                    sg += pt.g * 255.0 * wv
                    sb += pt.b * 255.0 * wv
                    swSum += wv
                }
                let cr = sr / swSum, cg = sg / swSum, cb = sb / swSum
                let a: Double
                if pxX <= hudRight * 0.72 {
                    a = maxA
                } else {
                    let u = (pxX - hudRight * 0.72) / max(1.0, fadeEnd - hudRight * 0.72)
                    let sm = 1.0 - (3.0 * u * u - 2.0 * u * u * u)
                    a = maxA * max(0.0, sm)
                }
                samples.append(RGB(
                    cr * (1.0 - a) + tintRGB.r * a,
                    cg * (1.0 - a) + tintRGB.g * a,
                    cb * (1.0 - a) + tintRGB.b * a
                ))
            }
        }
        let avgHUD = RGB(
            samples.map(\.r).reduce(0, +) / Double(samples.count),
            samples.map(\.g).reduce(0, +) / Double(samples.count),
            samples.map(\.b).reduce(0, +) / Double(samples.count)
        )
        let effLum = relativeLuminance255(avgHUD)

        let textHex = darkMode ? "FFFFFF" : "141A21"
        let mutedHex = darkMode ? "D6DFE8" : "384450"
        let warningHex = darkMode ? "FFCF70" : "A15C00"
        let criticalHex = darkMode ? "FF667D" : "BE123C"
        let rawAccent = images.first.map { extractDominantAccent(from: $0, fallbackHex: fallbackAccentHex) } ?? hexToRGB(fallbackAccentHex)
        let accentHex = tuneAccentForContrast(rawAccent, bgLum: effLum, darkMode: darkMode)
        let textCR = contrastRatio(relativeLuminance255(hexToRGB(textHex)), effLum)
        let accentCR = contrastRatio(relativeLuminance255(hexToRGB(accentHex)), effLum)

        let gradient = GradientSpec(
            darkMode: darkMode,
            sigma: 0.36,
            hudRightNorm: hudRight / W,
            fadeEndNorm: fadeEnd / W,
            scrimMaxAlpha: maxA,
            anchors: points
        )
        let theme = ThemeSpec(
            mode: darkMode ? "dark" : "light",
            accent: accentHex,
            text: textHex,
            muted: mutedHex,
            warning: warningHex,
            critical: criticalHex,
            cardFillAlpha: darkMode ? 0.14 : 0.24,
            cardStrokeAlpha: darkMode ? 0.52 : 0.44,
            luminance: effLum,
            textContrast: (textCR * 100).rounded() / 100,
            accentContrast: (accentCR * 100).rounded() / 100
        )
        return (gradient, theme)
    }
}
