import Foundation
import AVFoundation
import CoreVideo
import CoreMedia
import Metal

// MARK: - Zero-Copy GPU Video Decoder (AVFoundation -> CVMetalTextureCache P010/NV12)
// Mirrors Windows Tier-1 zero-copy pipeline (video_win.py :: D3D11ZeroCopyVideoPlayer)
// and feeds Metal videoCardFragment implementing docs/hdr-sdr-spec.md.

@MainActor
public final class MetalVideoPlayer {
    public struct FrameTextures {
        public let yTexture: MTLTexture
        public let uvTexture: MTLTexture
        public let texWidth: Float
        public let texHeight: Float
        public let activeWidth: Float
        public let activeHeight: Float
        public let isP010: Bool
        public let isFullRange: Bool
        public let transferMode: Int // 0=SDR BT.709, 1=HLG BT.2020, 2=PQ BT.2020
        public let rotSteps: Int     // 0,1,2,3 CW 90°
        public let dimFactor: Float  // 1.0 normal; end-fade cushion 1.0 -> 0.28 -> 1.0
    }

    private struct AssetBox: @unchecked Sendable {
        let asset: AVAsset
    }

    private let player: AVPlayer
    private let videoOutput: AVPlayerItemVideoOutput
    private var textureCache: CVMetalTextureCache?
    nonisolated(unsafe) private var endObserver: NSObjectProtocol?
    private var currentYRef: CVMetalTexture?
    private var currentUVRef: CVMetalTexture?
    private var latestFrame: FrameTextures?
    private let duration: Double
    private let boomerang: Bool
    private var rotSteps: Int = 0
    private var transferMode: Int = 0
    private var isFullRange: Bool = false
    private let startTime = ProcessInfo.processInfo.systemUptime
    private var paused = false

    public var isMuted: Bool {
        didSet {
            if !boomerang {
                player.isMuted = isMuted
            }
        }
    }

    public init?(asset: AVAsset, prebuiltItem: AVPlayerItem? = nil, device: MTLDevice, boomerang: Bool, muted: Bool, duration: Double) {
        self.boomerang = boomerang
        self.isMuted = muted
        self.duration = max(0.1, duration)

        var cache: CVMetalTextureCache?
        guard CVMetalTextureCacheCreate(kCFAllocatorDefault, nil, device, nil, &cache) == kCVReturnSuccess else {
            return nil
        }
        self.textureCache = cache

        let attrs: [String: Any] = [
            kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_420YpCbCr10BiPlanarVideoRange,
            kCVPixelBufferMetalCompatibilityKey as String: true,
        ]
        // Request 10-bit P010; AVFoundation automatically handles 8-bit NV12 sources as well.
        self.videoOutput = AVPlayerItemVideoOutput(pixelBufferAttributes: attrs)
        let item = prebuiltItem ?? AVPlayerItem(asset: asset)
        item.preferredForwardBufferDuration = 4.0
        item.add(videoOutput)
        self.player = AVPlayer(playerItem: item)
        self.player.automaticallyWaitsToMinimizeStalling = true
        self.player.actionAtItemEnd = .none
        self.player.isMuted = boomerang ? true : muted

        let box = AssetBox(asset: asset)
        Task { @MainActor [weak self] in
            guard let self else { return }
            if let track = try? await box.asset.loadTracks(withMediaType: .video).first {
                if let tf = try? await track.load(.preferredTransform) {
                    let angle = atan2(tf.b, tf.a)
                    let deg = Int((angle * 180.0 / .pi).rounded())
                    self.rotSteps = ((deg / 90) % 4 + 4) % 4
                }
                if let descs = try? await track.load(.formatDescriptions) {
                    for d in descs {
                        if let tr = CMFormatDescriptionGetExtension(d, extensionKey: kCMFormatDescriptionExtension_TransferFunction) as? String {
                            if tr == (kCVImageBufferTransferFunction_ITU_R_2100_HLG as String) {
                                self.transferMode = 1
                            } else if tr == (kCVImageBufferTransferFunction_SMPTE_ST_2084_PQ as String) {
                                self.transferMode = 2
                            }
                        }
                    }
                }
            }
        }

        if !boomerang {
            self.endObserver = NotificationCenter.default.addObserver(
                forName: .AVPlayerItemDidPlayToEndTime,
                object: item,
                queue: .main
            ) { [weak player] _ in
                player?.seek(to: .zero, toleranceBefore: .zero, toleranceAfter: .zero)
                player?.play()
            }
            self.player.play()
        } else {
            self.player.pause()
        }
    }

    deinit {
        if let endObserver {
            NotificationCenter.default.removeObserver(endObserver)
        }
        player.pause()
    }

    public func setPaused(_ pause: Bool) {
        guard paused != pause else { return }
        paused = pause
        if pause {
            player.pause()
        } else if !boomerang {
            player.play()
        }
    }

    public func pollFrame() -> FrameTextures? {
        if boomerang && !paused {
            // Smooth forward + reverse ping-pong loop (IG-style Boomerang)
            let period = max(0.8, duration * 2.0)
            let phase = (ProcessInfo.processInfo.systemUptime - startTime).truncatingRemainder(dividingBy: period)
            let t = phase <= duration ? phase : (period - phase)
            let cm = CMTime(seconds: min(max(0, t), duration), preferredTimescale: 600)
            player.seek(to: cm, toleranceBefore: CMTime(seconds: 0.04, preferredTimescale: 600), toleranceAfter: CMTime(seconds: 0.04, preferredTimescale: 600))
        }

        let itemTime = videoOutput.itemTime(forHostTime: CACurrentMediaTime())
        if videoOutput.hasNewPixelBuffer(forItemTime: itemTime),
           let pb = videoOutput.copyPixelBuffer(forItemTime: itemTime, itemTimeForDisplay: nil),
           let cache = textureCache {
            let fmt = CVPixelBufferGetPixelFormatType(pb)
            let isP010 = (fmt == kCVPixelFormatType_420YpCbCr10BiPlanarVideoRange
                       || fmt == kCVPixelFormatType_420YpCbCr10BiPlanarFullRange)
            let isFull = (fmt == kCVPixelFormatType_420YpCbCr8BiPlanarFullRange
                       || fmt == kCVPixelFormatType_420YpCbCr10BiPlanarFullRange)
            let w = CVPixelBufferGetWidthOfPlane(pb, 0)
            let h = CVPixelBufferGetHeightOfPlane(pb, 0)
            let cw = CVPixelBufferGetWidthOfPlane(pb, 1)
            let ch = CVPixelBufferGetHeightOfPlane(pb, 1)

            let yFmt: MTLPixelFormat = isP010 ? .r16Unorm : .r8Unorm
            let uvFmt: MTLPixelFormat = isP010 ? .rg16Unorm : .rg8Unorm

            var yRef: CVMetalTexture?
            var uvRef: CVMetalTexture?
            let s1 = CVMetalTextureCacheCreateTextureFromImage(kCFAllocatorDefault, cache, pb, nil, yFmt, w, h, 0, &yRef)
            let s2 = CVMetalTextureCacheCreateTextureFromImage(kCFAllocatorDefault, cache, pb, nil, uvFmt, cw, ch, 1, &uvRef)
            if s1 == kCVReturnSuccess, s2 == kCVReturnSuccess,
               let yRef, let uvRef,
               let yTex = CVMetalTextureGetTexture(yRef),
               let uvTex = CVMetalTextureGetTexture(uvRef) {
                currentYRef = yRef
                currentUVRef = uvRef
                let curSec = itemTime.seconds.isFinite ? max(0, itemTime.seconds) : 0
                let dim = endFadeFactor(curSec: curSec)
                latestFrame = FrameTextures(
                    yTexture: yTex,
                    uvTexture: uvTex,
                    texWidth: Float(w),
                    texHeight: Float(h),
                    activeWidth: Float(w),
                    activeHeight: Float(h),
                    isP010: isP010,
                    isFullRange: isFull,
                    transferMode: transferMode,
                    rotSteps: rotSteps,
                    dimFactor: dim
                )
            }
        } else if let prev = latestFrame {
            let curSec = player.currentTime().seconds
            let dim = curSec.isFinite ? endFadeFactor(curSec: max(0, curSec)) : 1.0
            return FrameTextures(
                yTexture: prev.yTexture,
                uvTexture: prev.uvTexture,
                texWidth: prev.texWidth,
                texHeight: prev.texHeight,
                activeWidth: prev.activeWidth,
                activeHeight: prev.activeHeight,
                isP010: prev.isP010,
                isFullRange: prev.isFullRange,
                transferMode: prev.transferMode,
                rotSteps: prev.rotSteps,
                dimFactor: dim
            )
        }
        return latestFrame
    }

    /// Apple 0.5s end fade cushion for normal loops (1.0 -> 0.28 -> 1.0) per docs/hdr-sdr-spec.md §4.
    private func endFadeFactor(curSec: Double) -> Float {
        if boomerang || duration < 1.2 { return 1.0 }
        let fade = 0.5
        if curSec > duration - fade {
            let u = min(1.0, max(0.0, (curSec - (duration - fade)) / fade))
            return Float(1.0 - 0.72 * u)
        }
        if curSec < 0.25 {
            let u = min(1.0, max(0.0, curSec / 0.25))
            return Float(0.28 + 0.72 * u)
        }
        return 1.0
    }
}
