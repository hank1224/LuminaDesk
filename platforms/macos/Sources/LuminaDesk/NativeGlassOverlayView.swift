import Foundation
import AppKit
import CoreGraphics
import LuminaDeskCore

// MARK: - HUD Image Slicer + Bottom-Layer Non-Card Header View
//
// On macOS 26/27 Native Glass mode, all 8 interactive `NSGlassEffectView` cards live inside
// floating `.nonactivatingPanel`s above Finder (`DesktopInteractionPanel`) so macOS directly
// delivers real OS-driven `effectIsInteractive` hover glow & press bounce to every card!
// This view remains in the bottom visual window and renders ONLY the non-card header text
// (date, clock, weather, music header) so zero clicks on blank header space are blocked.

@MainActor
public final class NativeGlassOverlayView: NSView {
    public static var isSupported: Bool {
        #if HAS_MACOS_26_SDK
        if #available(macOS 26.0, *) { return true }
        #endif
        return false
    }

    public struct SlicedHUD: @unchecked Sendable {
        public let headerImage: CGImage?
        public let cardSlices: [String: CGImage]
    }

    private let headerImageView = NSImageView()
    private var currentHUDRectLogical: CGRect = .zero

    public override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        wantsLayer = true
        layer?.backgroundColor = NSColor.clear.cgColor
        headerImageView.imageScaling = .scaleAxesIndependently
        headerImageView.imageAlignment = .alignCenter
        addSubview(headerImageView)
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) not supported")
    }

    public override func hitTest(_ point: NSPoint) -> NSView? {
        return nil
    }

    public func updateLayout(
        hudRectPhys: CGRect,
        screenSizeLogical: CGSize,
        backingScale: CGFloat,
        visible: Bool
    ) {
        self.isHidden = !visible
        guard visible, hudRectPhys.width > 0 else { return }
        let scale = max(1.0, backingScale)
        let hx = hudRectPhys.minX / scale
        let hyTop = hudRectPhys.minY / scale
        let hw = hudRectPhys.width / scale
        let hh = hudRectPhys.height / scale
        let hudFrame = CGRect(x: hx, y: screenSizeLogical.height - hyTop - hh, width: hw, height: hh)
        self.currentHUDRectLogical = hudFrame
        headerImageView.frame = hudFrame
    }

    public func updateHeaderImage(_ cgImage: CGImage?) {
        guard let cgImage else {
            headerImageView.image = nil
            return
        }
        let size = currentHUDRectLogical.size.width > 0
            ? currentHUDRectLogical.size
            : NSSize(width: cgImage.width, height: cgImage.height)
        headerImageView.image = NSImage(cgImage: cgImage, size: size)
    }

    /// Slices the rendered HUD CGImage into 8 exact card textures + a header-only CGImage
    /// (with card rects cleared so nothing ever draws twice).
    public static func sliceHUDImage(_ cgImage: CGImage) -> SlicedHUD {
        let imgW = CGFloat(cgImage.width)
        let imgH = CGFloat(cgImage.height)
        let sx = imgW / HUDLayout.designW
        let sy = imgH / HUDLayout.designH

        var slices: [String: CGImage] = [:]
        for def in HUDLayout.glassCards {
            let cropRect = CGRect(
                x: floor(def.rect.minX * sx),
                y: floor(def.rect.minY * sy),
                width: ceil(def.rect.width * sx),
                height: ceil(def.rect.height * sy)
            ).intersection(CGRect(x: 0, y: 0, width: imgW, height: imgH))
            if let sub = cgImage.cropping(to: cropRect) {
                slices[def.id] = sub
            }
        }

        var headerOut: CGImage?
        if let cs = cgImage.colorSpace ?? CGColorSpace(name: CGColorSpace.sRGB),
           let ctx = CGContext(
            data: nil,
            width: cgImage.width,
            height: cgImage.height,
            bitsPerComponent: 8,
            bytesPerRow: 0,
            space: cs,
            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
           ) {
            ctx.draw(cgImage, in: CGRect(x: 0, y: 0, width: imgW, height: imgH))
            for def in HUDLayout.glassCards {
                let clearRect = CGRect(
                    x: def.rect.minX * sx,
                    y: imgH - (def.rect.maxY * sy),
                    width: def.rect.width * sx,
                    height: def.rect.height * sy
                )
                ctx.clear(clearRect)
            }
            headerOut = ctx.makeImage()
        }
        return SlicedHUD(headerImage: headerOut ?? cgImage, cardSlices: slices)
    }
}
