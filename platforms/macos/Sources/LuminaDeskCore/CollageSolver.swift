import Foundation
import CoreGraphics

// MARK: - HUD Logical Layout Constants (Shared between HUD renderer & Liquid Glass shader)

public enum HUDLayout {
    public static let designW: CGFloat = 480
    public static let designH: CGFloat = 944

    public struct GlassCardDef: Sendable {
        public let id: String
        public let rect: CGRect
        public let radius: CGFloat
    }

    public static let btnNext = CGRect(x: 12, y: 882, width: 218, height: 50)
    public static let btnAudio = CGRect(x: 250, y: 882, width: 218, height: 50)

    public static let glassCards: [GlassCardDef] = [
        .init(id: "cpu", rect: CGRect(x: 12, y: 300, width: 218, height: 78), radius: 22),
        .init(id: "ram", rect: CGRect(x: 250, y: 300, width: 218, height: 78), radius: 22),
        .init(id: "gpu", rect: CGRect(x: 12, y: 388, width: 218, height: 78), radius: 22),
        .init(id: "vram", rect: CGRect(x: 250, y: 388, width: 218, height: 78), radius: 22),
        .init(id: "network", rect: CGRect(x: 12, y: 476, width: 456, height: 70), radius: 22),
        .init(id: "photo_info", rect: CGRect(x: 12, y: 716, width: 456, height: 150), radius: 20),
        .init(id: "btn_next", rect: btnNext, radius: 18),
        .init(id: "btn_audio", rect: btnAudio, radius: 18),
    ]
}

// MARK: - Multi-Monitor Layout Geometry (Exact port of core/photoframe_win.py)

public enum CollageSolver {
    public struct Geometry: Sendable, Equatable {
        public var hudRect: CGRect
        public var galleryRect: CGRect
        public init(hudRect: CGRect, galleryRect: CGRect) {
            self.hudRect = hudRect
            self.galleryRect = galleryRect
        }
    }

    public static func computeLayoutGeometry(
        physicalWidth: CGFloat,
        physicalHeight: CGFloat,
        backingScale: CGFloat,
        dockHeightPhys: CGFloat,
        menuBarHeightPhys: CGFloat,
        gapXLogical: CGFloat = 60,
        layoutMode: String = "hud_and_gallery"
    ) -> Geometry {
        let W = physicalWidth
        let H = physicalHeight
        let mscale = max(1.0, backingScale)
        let marginT = max(menuBarHeightPhys + round(20 * mscale), round(40 * mscale))
        let marginB = max(dockHeightPhys + round(24 * mscale), round(40 * mscale))
        let usableH = max(360, H - marginT - marginB)

        if layoutMode == "gallery_only" {
            let marginX = round(44 * mscale)
            return Geometry(
                hudRect: .zero,
                galleryRect: CGRect(x: marginX, y: marginT, width: max(320, W - marginX * 2), height: usableH)
            )
        }

        let hudScale = min(usableH / (HUDLayout.designH * mscale), 1.0)
        let hudW = round(HUDLayout.designW * hudScale * mscale)
        let hudH = round(HUDLayout.designH * hudScale * mscale)
        let hudX = round(gapXLogical * mscale)
        let hudY = marginT + floor((usableH - hudH) * 0.5)

        let marginR = round(52 * mscale)
        let galleryX = hudX + hudW + round(48 * mscale)
        let galleryW = max(320, W - galleryX - marginR)
        return Geometry(
            hudRect: CGRect(x: hudX, y: hudY, width: hudW, height: hudH),
            galleryRect: CGRect(x: galleryX, y: hudY, width: galleryW, height: hudH)
        )
    }

    // MARK: - 1-6 Card Weighted Magazine Collage Solver

    public static func containSize(ratio: Double, slotW: CGFloat, slotH: CGFloat) -> (CGFloat, CGFloat) {
        let r = max(0.15, ratio)
        let sr = Double(slotW / max(1, slotH))
        if sr > r {
            let h = slotH
            return (max(1, round(h * CGFloat(r))), h)
        } else {
            let w = slotW
            return (w, max(1, round(w / CGFloat(r))))
        }
    }

    private static func splitRow(x: CGFloat, y: CGFloat, w: CGFloat, h: CGFloat, ratios: [Double], gap: CGFloat) -> [CGRect] {
        let n = ratios.count
        let availW = w - gap * CGFloat(n - 1)
        let totalR = max(0.001, ratios.reduce(0, +))
        var slots: [CGRect] = []
        var curX = x
        for (i, r) in ratios.enumerated() {
            let sw = (i == n - 1)
                ? max(60, availW - (curX - x - gap * CGFloat(i)))
                : max(60, round(availW * CGFloat(r / totalR)))
            slots.append(CGRect(x: curX, y: y, width: sw, height: h))
            curX += sw + gap
        }
        return slots
    }

    private static func splitCol(x: CGFloat, y: CGFloat, w: CGFloat, h: CGFloat, ratios: [Double], gap: CGFloat) -> [CGRect] {
        let n = ratios.count
        let availH = h - gap * CGFloat(n - 1)
        let inv = ratios.map { 1.0 / max(0.25, $0) }
        let totalInv = max(0.001, inv.reduce(0, +))
        var slots: [CGRect] = []
        var curY = y
        for (i, iv) in inv.enumerated() {
            let sh = (i == n - 1)
                ? max(60, availH - (curY - y - gap * CGFloat(i)))
                : max(60, round(availH * CGFloat(iv / totalInv)))
            slots.append(CGRect(x: x, y: curY, width: w, height: sh))
            curY += sh + gap
        }
        return slots
    }

    private static func candidateLayouts(ratios: [Double], rect: CGRect, gap: CGFloat) -> [([Int], [CGRect])] {
        let x = rect.minX, y = rect.minY, w = rect.width, h = rect.height
        let n = ratios.count
        var out: [([Int], [CGRect])] = []

        switch n {
        case 1:
            out.append(([0], [rect]))
        case 2:
            out.append(([0, 1], splitRow(x: x, y: y, w: w, h: h, ratios: [ratios[0], ratios[1]], gap: gap)))
            out.append(([0, 1], splitCol(x: x, y: y, w: w, h: h, ratios: [ratios[0], ratios[1]], gap: gap)))
        case 3:
            out.append(([0, 1, 2], splitRow(x: x, y: y, w: w, h: h, ratios: ratios, gap: gap)))
            for hero in 0..<3 {
                let others = (0..<3).filter { $0 != hero }
                let rh = ratios[hero]
                let ro = [ratios[others[0]], ratios[others[1]]]
                let leftFrac = CGFloat(max(0.34, min(0.56, rh / (rh + (ro[0] + ro[1]) / 2.6))))
                let lw = round((w - gap) * leftFrac)
                let rw = w - gap - lw
                out.append(([hero, others[0], others[1]], [CGRect(x: x, y: y, width: lw, height: h)] + splitCol(x: x + lw + gap, y: y, w: rw, h: h, ratios: ro, gap: gap)))
                out.append(([others[0], others[1], hero], splitCol(x: x, y: y, w: rw, h: h, ratios: ro, gap: gap) + [CGRect(x: x + rw + gap, y: y, width: lw, height: h)]))
                let topFrac = CGFloat(max(0.38, min(0.58, (1.0 / rh) / ((1.0 / rh) + 1.0 / (ro[0] + ro[1])))))
                let th = round((h - gap) * topFrac)
                let bh = h - gap - th
                out.append(([hero, others[0], others[1]], [CGRect(x: x, y: y, width: w, height: th)] + splitRow(x: x, y: y + th + gap, w: w, h: bh, ratios: ro, gap: gap)))
            }
        case 4:
            for perm in [[0, 1, 2, 3], [0, 2, 1, 3], [0, 3, 1, 2]] {
                let th = round((h - gap) * 0.5)
                let bh = h - gap - th
                let slots = splitRow(x: x, y: y, w: w, h: th, ratios: [ratios[perm[0]], ratios[perm[1]]], gap: gap)
                          + splitRow(x: x, y: y + th + gap, w: w, h: bh, ratios: [ratios[perm[2]], ratios[perm[3]]], gap: gap)
                out.append((perm, slots))
            }
            for hero in 0..<4 {
                let others = (0..<4).filter { $0 != hero }
                let lw = round((w - gap) * 0.36)
                let rw = w - gap - lw
                let th = round((h - gap) * 0.48)
                let bh = h - gap - th
                let slots = [CGRect(x: x, y: y, width: lw, height: h), CGRect(x: x + lw + gap, y: y, width: rw, height: th)]
                          + splitRow(x: x + lw + gap, y: y + th + gap, w: rw, h: bh, ratios: [ratios[others[1]], ratios[others[2]]], gap: gap)
                out.append(([hero, others[0], others[1], others[2]], slots))
            }
        case 5:
            for shift in 0..<5 {
                let perm = (0..<5).map { ($0 + shift) % 5 }
                let th = round((h - gap) * 0.5)
                let bh = h - gap - th
                out.append((perm,
                    splitRow(x: x, y: y, w: w, h: th, ratios: [ratios[perm[0]], ratios[perm[1]]], gap: gap)
                    + splitRow(x: x, y: y + th + gap, w: w, h: bh, ratios: [ratios[perm[2]], ratios[perm[3]], ratios[perm[4]]], gap: gap)))
                let lw = round((w - gap) * 0.35)
                let rw = w - gap - lw
                out.append((perm,
                    [CGRect(x: x, y: y, width: lw, height: h)]
                    + splitRow(x: x + lw + gap, y: y, w: rw, h: th, ratios: [ratios[perm[1]], ratios[perm[2]]], gap: gap)
                    + splitRow(x: x + lw + gap, y: y + th + gap, w: rw, h: bh, ratios: [ratios[perm[3]], ratios[perm[4]]], gap: gap)))
            }
        default: // 6
            let th = round((h - gap) * 0.5)
            let bh = h - gap - th
            for perm in [[0, 1, 2, 3, 4, 5], [0, 2, 4, 1, 3, 5], [0, 3, 1, 4, 2, 5], [1, 3, 5, 0, 2, 4]] {
                out.append((perm,
                    splitRow(x: x, y: y, w: w, h: th, ratios: [ratios[perm[0]], ratios[perm[1]], ratios[perm[2]]], gap: gap)
                    + splitRow(x: x, y: y + th + gap, w: w, h: bh, ratios: [ratios[perm[3]], ratios[perm[4]], ratios[perm[5]]], gap: gap)))
            }
            let r1 = round((h - 2 * gap) / 3.0)
            let r2 = r1
            let r3 = h - 2 * gap - r1 - r2
            for perm in [[0, 1, 2, 3, 4, 5], [0, 3, 1, 4, 2, 5]] {
                out.append((perm,
                    splitRow(x: x, y: y, w: w, h: r1, ratios: [ratios[perm[0]], ratios[perm[1]]], gap: gap)
                    + splitRow(x: x, y: y + r1 + gap, w: w, h: r2, ratios: [ratios[perm[2]], ratios[perm[3]]], gap: gap)
                    + splitRow(x: x, y: y + r1 + r2 + 2 * gap, w: w, h: r3, ratios: [ratios[perm[4]], ratios[perm[5]]], gap: gap)))
            }
            let lw = round((w - gap) * 0.34)
            let rw = w - gap - lw
            for hero in 0..<6 {
                let others = (0..<6).filter { $0 != hero }
                out.append(([hero] + others,
                    [CGRect(x: x, y: y, width: lw, height: h)]
                    + splitRow(x: x + lw + gap, y: y, w: rw, h: th, ratios: [ratios[others[0]], ratios[others[1]]], gap: gap)
                    + splitRow(x: x + lw + gap, y: y + th + gap, w: rw, h: bh, ratios: [ratios[others[2]], ratios[others[3]], ratios[others[4]]], gap: gap)))
            }
        }
        return out
    }

    /// Returns (orderedIndices, fittedContentSlotsPhys) preserving original photo aspect ratios (zero hard cropping!).
    public static func solve(ratios inputRatios: [Double], galleryRect: CGRect, gap: CGFloat) -> ([Int], [CGRect]) {
        guard !inputRatios.isEmpty else { return ([], []) }
        var curCount = min(6, inputRatios.count)
        let totalArea = Double(galleryRect.width * galleryRect.height)

        while curCount >= 1 {
            let ratios = Array(inputRatios.prefix(curCount))
            var bestScore = -1.0
            var bestOrder: [Int]?
            var bestSlots: [CGRect]?
            let minFrac: CGFloat = curCount >= 6 ? 0.17 : (curCount == 5 ? 0.21 : 0.24)

            for (order, slots) in candidateLayouts(ratios: ratios, rect: galleryRect, gap: gap) {
                var areas: [Double] = []
                var fitted: [CGRect] = []
                var minDim: CGFloat = 1e9
                for (idx, slot) in zip(order, slots) {
                    let (cw, ch) = containSize(ratio: ratios[idx], slotW: slot.width, slotH: slot.height)
                    let fx = slot.minX + floor((slot.width - cw) * 0.5)
                    let fy = slot.minY + floor((slot.height - ch) * 0.5)
                    fitted.append(CGRect(x: fx, y: fy, width: cw, height: ch))
                    areas.append(Double(cw * ch))
                    minDim = min(minDim, cw, ch)
                }
                if curCount >= 3 && minDim < min(galleryRect.width, galleryRect.height) * minFrac {
                    continue
                }
                let coverage = areas.reduce(0, +) / max(1.0, totalArea)
                let maxA = areas.max() ?? 0
                let minA = areas.min() ?? 0
                let balance = maxA > 0 ? (minA / maxA) : 0
                let score = coverage * (0.78 + 0.22 * balance)
                if score > bestScore {
                    bestScore = score
                    bestOrder = order
                    bestSlots = fitted
                }
            }
            if let o = bestOrder, let s = bestSlots {
                return (o, s)
            }
            curCount -= 1
        }

        let (cw, ch) = containSize(ratio: inputRatios[0], slotW: galleryRect.width, slotH: galleryRect.height)
        return ([0], [CGRect(
            x: galleryRect.minX + floor((galleryRect.width - cw) * 0.5),
            y: galleryRect.minY + floor((galleryRect.height - ch) * 0.5),
            width: cw,
            height: ch
        )])
    }

    public static func pickCardCount(weights: [Double]) -> Int {
        let fallback = [20.0, 30.0, 22.0, 14.0, 9.0, 5.0]
        let ws = (weights.isEmpty ? fallback : Array(weights.prefix(6))).map { max(0.0, $0) }
        let total = ws.reduce(0, +)
        guard total > 0 else { return 2 }
        var r = Double.random(in: 0..<total)
        for (i, w) in ws.enumerated() {
            r -= w
            if r <= 0 { return i + 1 }
        }
        return ws.count
    }
}

// MARK: - Fair Shuffle-Bag (Zero immediate repeats)

public final class ShuffleBag<T: Hashable>: @unchecked Sendable {
    private let lock = NSLock()
    private var pool: [T] = []
    private var queue: [T] = []
    private var recent: [T] = []
    private let maxRecent: Int

    public init(maxRecent: Int = 24) {
        self.maxRecent = maxRecent
    }

    public func updatePool(_ items: [T]) {
        lock.lock()
        defer { lock.unlock() }
        if items != pool {
            pool = items
            queue = items.shuffled()
        }
    }

    public func next(excluding: Set<T> = []) -> T? {
        lock.lock()
        defer { lock.unlock() }
        guard !pool.isEmpty else { return nil }
        if queue.isEmpty {
            let avoid = Set(recent).union(excluding)
            var fresh = pool.filter { !avoid.contains($0) }
            if fresh.isEmpty { fresh = pool.filter { !excluding.contains($0) } }
            if fresh.isEmpty { fresh = pool }
            queue = fresh.shuffled()
        }
        if let idx = queue.firstIndex(where: { !excluding.contains($0) }) {
            let item = queue.remove(at: idx)
            recordLocked(item)
            return item
        }
        let item = queue.removeFirst()
        recordLocked(item)
        return item
    }

    private func recordLocked(_ item: T) {
        recent.append(item)
        if recent.count > maxRecent {
            recent.removeFirst(recent.count - maxRecent)
        }
    }
}
