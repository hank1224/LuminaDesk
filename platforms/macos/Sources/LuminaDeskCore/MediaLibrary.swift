import Foundation
import AppKit
import CoreGraphics
import CoreImage
import ImageIO
@preconcurrency import AVFoundation
import CoreMedia
import Photos

// MARK: - Loaded Media Item (Shared between PhotoKit & Folder providers)

public struct LoadedMediaItem: @unchecked Sendable {
    public let id: String
    public let kind: String // "photo" | "video"
    public let srgbPreview: CGImage // Oriented base image for collage ratio, dHash, gradient & SDR display
    public let hdrCGImage: CGImage? // Native ImageIO HDR-decoded image (kCGImageSourceDecodeToHDR) when hasGainMap == true
    public let edrImage: CIImage?   // Optional CoreImage HDR-expanded image (kept for legacy Metal verification)
    public let isP3: Bool
    public let isHDR: Bool
    public let sourceIsHDR: Bool
    public let hasGainMap: Bool
    public let needsHDRUpgrade: Bool
    public let videoAsset: AVAsset?
    public let videoPlayerItem: AVPlayerItem?
    public let videoDuration: Double
    public let hasAudio: Bool
    public let boomerang: Bool
    public let isLocalAsset: Bool
    public let dHash: UInt64
    public let aspectRatio: Double
    public let timeText: String?
    public let dateText: String?
    public let weekdayText: String?
    public let takenTs: Double?
    public let latitude: Double?
    public let longitude: Double?
    public let locationText: String?
    public let resolutionText: String?
    public let megapixelsText: String?
    public let formatText: String?
    public let deviceText: String?
    public let specsText: String?
    public let fileSizeText: String?
    public let mediaQuality: String // "original" | "cached" | "stream" | "loading"
    public let trackDebugInfo: String?

    public func toContract(slotPhys: CGRect, displayLocation: String?) -> FrameItemContract {
        return FrameItemContract(
            kind: kind,
            slotPhys: [Int(slotPhys.minX), Int(slotPhys.minY), Int(slotPhys.width), Int(slotPhys.height)],
            colorspace: isP3 ? "display_p3" : "srgb",
            isHDR: isHDR,
            sourceIsHDR: sourceIsHDR,
            hasGainMap: hasGainMap,
            hasAudio: hasAudio,
            boomerang: boomerang,
            time: timeText,
            date: dateText,
            weekday: weekdayText,
            takenTs: takenTs,
            location: displayLocation ?? locationText,
            resolution: resolutionText,
            megapixels: megapixelsText,
            format: formatText,
            device: deviceText,
            specs: specsText,
            fileSize: fileSizeText,
            mediaQuality: mediaQuality,
            downloadProgress: nil
        )
    }
}

public enum MediaEntry: Hashable, Sendable {
    case photoAsset(localIdentifier: String, isVideo: Bool)
    case fileURL(url: URL, isVideo: Bool)

    public var id: String {
        switch self {
        case .photoAsset(let id, _): return "ph:\(id)"
        case .fileURL(let url, _): return "file:\(url.path)"
        }
    }

    public var isVideo: Bool {
        switch self {
        case .photoAsset(_, let v): return v
        case .fileURL(_, let v): return v
        }
    }
}

// MARK: - Reverse Geocoding Cache (~1.1 km grid matching core/photoframe_win.py)

public actor ReverseGeocoder {
    private var cache: [String: String] = [:]
    private var inFlight: Set<String> = []
    private var lastRequestTime: Date = .distantPast
    private let cacheURL = LuminaPaths.geocodeCacheURL()

    public init() {
        if let data = try? Data(contentsOf: cacheURL),
           let dict = try? JSONDecoder().decode([String: String].self, from: data) {
            self.cache = dict
        }
    }

    private func gridKey(lat: Double, lon: Double, lang: String) -> String {
        let rLat = (lat * 100.0).rounded() / 100.0
        let rLon = (lon * 100.0).rounded() / 100.0
        return "\(lang)|\(String(format: "%.2f", rLat)),\(String(format: "%.2f", rLon))"
    }

    public func lookupCached(lat: Double, lon: Double, lang: String) -> String? {
        return cache[gridKey(lat: lat, lon: lon, lang: lang)]
    }

    public func resolve(lat: Double, lon: Double, lang: String = "en") async -> String? {
        let key = gridKey(lat: lat, lon: lon, lang: lang)
        if let hit = cache[key] { return hit }
        if inFlight.contains(key) { return nil }
        inFlight.insert(key)
        defer { inFlight.remove(key) }

        // Respect Nominatim 1 req/sec courtesy policy
        let elapsed = Date().timeIntervalSince(lastRequestTime)
        if elapsed < 1.1 {
            try? await Task.sleep(nanoseconds: UInt64((1.1 - elapsed) * 1_000_000_000))
        }
        lastRequestTime = Date()

        var comps = URLComponents(string: "https://nominatim.openstreetmap.org/reverse")!
        comps.queryItems = [
            URLQueryItem(name: "format", value: "jsonv2"),
            URLQueryItem(name: "lat", value: String(format: "%.4f", lat)),
            URLQueryItem(name: "lon", value: String(format: "%.4f", lon)),
            URLQueryItem(name: "zoom", value: "14"),
            URLQueryItem(name: "accept-language", value: lang),
        ]
        guard let url = comps.url else { return nil }
        var req = URLRequest(url: url, timeoutInterval: 6.0)
        req.setValue("LuminaDesk-macOS/4.0 (local desktop photo wall)", forHTTPHeaderField: "User-Agent")
        guard let (data, resp) = try? await URLSession.shared.data(for: req),
              let http = resp as? HTTPURLResponse, http.statusCode == 200,
              let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let addr = json["address"] as? [String: Any] else {
            return nil
        }

        let locality = (addr["suburb"] as? String)
            ?? (addr["neighbourhood"] as? String)
            ?? (addr["town"] as? String)
            ?? (addr["village"] as? String)
            ?? (addr["city_district"] as? String)
            ?? (addr["borough"] as? String)
        let city = (addr["city"] as? String)
            ?? (addr["county"] as? String)
            ?? (addr["state"] as? String)
        let country = addr["country"] as? String

        var parts: [String] = []
        if let l = locality, !l.isEmpty { parts.append(l) }
        if let c = city, !c.isEmpty, c != locality { parts.append(c) }
        if parts.isEmpty, let co = country, !co.isEmpty { parts.append(co) }
        let label = parts.prefix(2).joined(separator: ", ")
        guard !label.isEmpty else { return nil }

        cache[key] = label
        if let out = try? JSONEncoder().encode(cache) {
            try? LuminaPaths.atomicWrite(out, to: cacheURL)
        }
        return label
    }
}

// MARK: - Unified Media Library (PhotoKit iCloud Photos + Folder Fallback)

public final class MediaLibrary: NSObject, PHPhotoLibraryChangeObserver, @unchecked Sendable {
    public enum ActiveSource: String, Sendable {
        case photosLibrary = "Photos Library (iCloud)"
        case folder = "Folder"
        case demo = "Built-in Demo"
    }

    private static let imageExts: Set<String> = ["heic", "heif", "jpg", "jpeg", "png", "webp", "avif"]
    private static let videoExts: Set<String> = ["mov", "mp4", "m4v"]

    public private(set) var activeSource: ActiveSource = .demo
    public private(set) var photoEntries: [MediaEntry] = []
    public private(set) var videoEntries: [MediaEntry] = []
    public private(set) var skippedLongVideoCount: Int = 0
    public private(set) var lastAuthStatus: PHAuthorizationStatus = .notDetermined
    public var onLibraryChanged: (@Sendable () -> Void)?
    private let cachingManager = PHCachingImageManager()
    private let geocoder = ReverseGeocoder()
    private var changeObserverRegistered = false
    private var lastFetchResult: PHFetchResult<PHAsset>?
    private var lastIncludeVideos = true
    private var lastMaxVideoDuration: Double = 600

    public override init() {
        super.init()
    }

    deinit {
        if changeObserverRegistered {
            PHPhotoLibrary.shared().unregisterChangeObserver(self)
        }
    }

    public func photoLibraryDidChange(_ changeInstance: PHChange) {
        guard let prev = lastFetchResult,
              changeInstance.changeDetails(for: prev) != nil else {
            return
        }
        _ = scanPhotoKit(includeVideos: lastIncludeVideos, maxVideoDuration: lastMaxVideoDuration)
        onLibraryChanged?()
    }

    public static func currentPhotosAuthStatus() -> PHAuthorizationStatus {
        return PHPhotoLibrary.authorizationStatus(for: .readWrite)
    }

    public static func requestPhotosAuthorization() async -> PHAuthorizationStatus {
        let cur = PHPhotoLibrary.authorizationStatus(for: .readWrite)
        if cur != .notDetermined { return cur }
        return await withCheckedContinuation { cont in
            PHPhotoLibrary.requestAuthorization(for: .readWrite) { status in
                cont.resume(returning: status)
            }
        }
    }

    public func refresh(settings: AppSettings, forceDemo: Bool = false) {
        if forceDemo {
            activeSource = .demo
            scanFolder(LuminaPaths.demoPhotosDirectory(), includeVideos: settings.photoFrame.includeVideos)
            return
        }

        let mode = settings.photoFrame.sourceMode.lowercased()
        if mode == "photos_library" {
            let status = PHPhotoLibrary.authorizationStatus(for: .readWrite)
            lastAuthStatus = status
            if status == .authorized || status == .limited {
                if scanPhotoKit(includeVideos: settings.photoFrame.includeVideos, maxVideoDuration: settings.photoFrame.maxVideoDurationSeconds) {
                    activeSource = .photosLibrary
                    return
                }
            }
        }

        // Configured custom folder or fallback to built-in demo
        let rawDir = settings.photoFrame.sourceDir
        let folderURL: URL?
        if rawDir == "assets/demo/photos" || rawDir.isEmpty {
            folderURL = LuminaPaths.demoPhotosDirectory()
            activeSource = .demo
        } else {
            let expanded = (rawDir as NSString).expandingTildeInPath
            let url = URL(fileURLWithPath: expanded)
            if FileManager.default.fileExists(atPath: url.path) {
                folderURL = url
                activeSource = .folder
            } else {
                folderURL = LuminaPaths.demoPhotosDirectory()
                activeSource = .demo
            }
        }
        scanFolder(folderURL, includeVideos: settings.photoFrame.includeVideos)
    }

    public func preferredPhotoEntries(preferLocal: Bool) -> [MediaEntry] {
        // All photos remain eligible so iCloud library items are always represented;
        // `preferLocal` instead gates Stage 2 full-original downloads to locally cached items only.
        return photoEntries
    }

    public func preferredVideoEntries(preferLocal: Bool) -> [MediaEntry] {
        // All videos (within maxVideoDurationSeconds) remain eligible and stream progressively via .mediumQualityFormat.
        return videoEntries
    }

    private func scanPhotoKit(includeVideos: Bool, maxVideoDuration: Double) -> Bool {
        let opts = PHFetchOptions()
        opts.sortDescriptors = [NSSortDescriptor(key: "creationDate", ascending: false)]
        opts.includeHiddenAssets = false
        opts.includeAssetSourceTypes = [.typeUserLibrary, .typeCloudShared, .typeiTunesSynced]
        if includeVideos {
            opts.predicate = NSPredicate(format: "mediaType == %d OR mediaType == %d",
                                         PHAssetMediaType.image.rawValue,
                                         PHAssetMediaType.video.rawValue)
        } else {
            opts.predicate = NSPredicate(format: "mediaType == %d", PHAssetMediaType.image.rawValue)
        }

        // Fast metadata-only scan (< 50 ms even for 15k+ assets): NO synchronous PHAssetResource XPC per asset!
        let fetched = PHAsset.fetchAssets(with: opts)
        var photos: [MediaEntry] = []
        var videos: [MediaEntry] = []
        var skippedLong = 0
        photos.reserveCapacity(fetched.count)
        fetched.enumerateObjects { asset, _, _ in
            if asset.mediaType == .video {
                if maxVideoDuration > 0 && asset.duration > maxVideoDuration {
                    skippedLong += 1
                    return
                }
                videos.append(.photoAsset(localIdentifier: asset.localIdentifier, isVideo: true))
            } else if asset.mediaType == .image {
                photos.append(.photoAsset(localIdentifier: asset.localIdentifier, isVideo: false))
            }
        }
        guard !photos.isEmpty || !videos.isEmpty else { return false }
        self.lastFetchResult = fetched
        self.lastIncludeVideos = includeVideos
        self.lastMaxVideoDuration = maxVideoDuration
        self.photoEntries = photos
        self.videoEntries = videos
        self.skippedLongVideoCount = skippedLong
        if !changeObserverRegistered {
            PHPhotoLibrary.shared().register(self)
            changeObserverRegistered = true
        }
        return true
    }

    private static func isAssetLocallyAvailable(_ asset: PHAsset, isVideo: Bool) -> Bool {
        // Fast check using PHAssetResource KVC 'locallyAvailable' (never triggers download)
        let targetType: PHAssetResourceType = isVideo ? .video : .photo
        let resources = PHAssetResource.assetResources(for: asset)
        for res in resources where res.type == targetType || res.type == .fullSizePhoto || res.type == .fullSizeVideo {
            if let local = res.value(forKey: "locallyAvailable") as? Bool {
                return local
            }
        }
        return false
    }

    private func scanFolder(_ dir: URL?, includeVideos: Bool) {
        var photos: [MediaEntry] = []
        var videos: [MediaEntry] = []
        if let dir, let en = FileManager.default.enumerator(
            at: dir,
            includingPropertiesForKeys: [.fileSizeKey, .isRegularFileKey],
            options: [.skipsHiddenFiles]
        ) {
            for case let url as URL in en {
                guard let rv = try? url.resourceValues(forKeys: [.isRegularFileKey, .fileSizeKey]),
                      rv.isRegularFile == true,
                      (rv.fileSize ?? 0) >= 4096 else { continue }
                let ext = url.pathExtension.lowercased()
                if Self.imageExts.contains(ext) {
                    photos.append(.fileURL(url: url, isVideo: false))
                } else if includeVideos && Self.videoExts.contains(ext) {
                    videos.append(.fileURL(url: url, isVideo: true))
                }
            }
        }
        self.photoEntries = photos.sorted { $0.id < $1.id }
        self.videoEntries = videos.sorted { $0.id < $1.id }
    }

    public func cachedLocation(lat: Double?, lon: Double?, lang: String) async -> String? {
        guard let lat, let lon else { return nil }
        return await geocoder.lookupCached(lat: lat, lon: lon, lang: lang)
    }

    public func resolveLocation(lat: Double?, lon: Double?, lang: String) async -> String? {
        guard let lat, let lon else { return nil }
        return await geocoder.resolve(lat: lat, lon: lon, lang: lang)
    }

    public func loadItem(_ entry: MediaEntry, maxDimension: CGFloat = 2400, settings: AppSettings) async -> LoadedMediaItem? {
        switch entry {
        case .fileURL(let url, let isVideo):
            if isVideo {
                return await loadVideo(url: url, asset: nil, entryID: entry.id, creationDate: nil, location: nil, formatHint: url.pathExtension.uppercased(), settings: settings)
            }
            return loadImageFile(url: url, entryID: entry.id, creationDate: nil, location: nil)
        case .photoAsset(let localID, let isVideo):
            let res = PHAsset.fetchAssets(withLocalIdentifiers: [localID], options: nil)
            guard let asset = res.firstObject else { return nil }
            if isVideo {
                return await loadPhotoKitVideo(asset: asset, entryID: entry.id, settings: settings)
            }
            return await loadPhotoKitImage(asset: asset, entryID: entry.id, maxDimension: maxDimension, settings: settings)
        }
    }

    // MARK: - Two-Stage Image Loading & Deferred HDR Gain Map Upgrade

    private struct UncheckedCGImageBox: @unchecked Sendable {
        let image: CGImage?
    }

    private func requestQuickCGImage(asset: PHAsset, targetSize: CGSize) async -> CGImage? {
        let opts = PHImageRequestOptions()
        opts.isNetworkAccessAllowed = true
        opts.deliveryMode = .highQualityFormat
        opts.resizeMode = .fast
        opts.version = .current
        opts.isSynchronous = false

        let box: UncheckedCGImageBox = await withCheckedContinuation { cont in
            let lock = NSLock()
            var resumed = false
            cachingManager.requestImage(
                for: asset,
                targetSize: targetSize,
                contentMode: .aspectFit,
                options: opts
            ) { nsImage, info in
                lock.lock()
                defer { lock.unlock() }
                guard !resumed else { return }
                let degraded = (info?[PHImageResultIsDegradedKey] as? Bool) ?? false
                let cancelled = (info?[PHImageCancelledKey] as? Bool) ?? false
                if degraded && !cancelled { return }
                resumed = true
                var rect = CGRect.zero
                let cg = nsImage?.cgImage(forProposedRect: &rect, context: nil, hints: nil)
                cont.resume(returning: UncheckedCGImageBox(image: cg))
            }
        }
        return box.image
    }

    private func loadPhotoKitImage(asset: PHAsset, entryID: String, maxDimension: CGFloat, settings: AppSettings) async -> LoadedMediaItem? {
        // Stage 1: Request display-sized proxy only (never downloads full 48MP original!)
        let target = CGSize(width: maxDimension, height: maxDimension)
        guard let cgImg = await requestQuickCGImage(asset: asset, targetSize: target) else { return nil }

        let csName = cgImg.colorSpace?.name as String? ?? ""
        let isP3 = csName.localizedCaseInsensitiveContains("P3")
        let origW = asset.pixelWidth > 0 ? asset.pixelWidth : cgImg.width
        let origH = asset.pixelHeight > 0 ? asset.pixelHeight : cgImg.height
        let mp = Double(origW * origH) / 1_000_000.0
        let mpText = mp < 1.0 ? String(format: "%.1f MP", max(0.1, mp)) : String(format: "%.0f MP", mp.rounded())
        let (tStr, dStr, wStr) = formatDateParts(asset.creationDate)
        let dhash = ColorMath.computeDHash64(from: cgImg)
        let ratio = Double(cgImg.width) / max(1.0, Double(cgImg.height))
        // Check local availability only for the 1-6 selected assets (< 1 ms each) so Stage 2 never
        // secretly downloads full 24-48MP cloud originals when preferLocalCloudAssets is enabled.
        let isLocal = Self.isAssetLocallyAvailable(asset, isVideo: false)
        let allowStage2 = isLocal || !settings.photoFrame.preferLocalCloudAssets

        return LoadedMediaItem(
            id: entryID,
            kind: "photo",
            srgbPreview: cgImg,
            hdrCGImage: nil,
            edrImage: nil,
            isP3: isP3,
            isHDR: false,
            sourceIsHDR: false,
            hasGainMap: false,
            needsHDRUpgrade: allowStage2,
            videoAsset: nil,
            videoPlayerItem: nil,
            videoDuration: 0,
            hasAudio: false,
            boomerang: false,
            isLocalAsset: isLocal,
            dHash: dhash,
            aspectRatio: ratio,
            timeText: tStr,
            dateText: dStr,
            weekdayText: wStr,
            takenTs: asset.creationDate?.timeIntervalSince1970,
            latitude: asset.location?.coordinate.latitude,
            longitude: asset.location?.coordinate.longitude,
            locationText: nil,
            resolutionText: "\(origW) × \(origH)",
            megapixelsText: mpText,
            formatText: "HEIC",
            deviceText: allowStage2 ? nil : "iCloud Cache",
            specsText: nil,
            fileSizeText: nil,
            mediaQuality: allowStage2 ? "loading" : "cached",
            trackDebugInfo: nil
        )
    }

    public struct HDRUpgradeResult: @unchecked Sendable {
        public let hdrCGImage: CGImage?
        public let edrImage: CIImage?
        public let isP3: Bool
        public let hasGainMap: Bool
        public let formatText: String?
        public let deviceText: String?
        public let specsText: String?
        public let fileSizeText: String?
    }

    /// Stage 2 (Non-blocking background upgrade): fetches full asset data only after Stage 1 is visible,
    /// extracting Apple HDR Gain Map & detailed EXIF metadata without stalling frame switches.
    public func loadHDRAndMetadataUpgrade(for entry: MediaEntry, maxDimension: CGFloat = 2200, allowNetwork: Bool = false) async -> HDRUpgradeResult? {
        guard case .photoAsset(let localID, false) = entry else { return nil }
        let res = PHAsset.fetchAssets(withLocalIdentifiers: [localID], options: nil)
        guard let asset = res.firstObject else { return nil }

        let reqOpts = PHImageRequestOptions()
        reqOpts.isNetworkAccessAllowed = allowNetwork
        reqOpts.deliveryMode = .highQualityFormat
        reqOpts.version = .current
        reqOpts.isSynchronous = false

        let rawData: (Data, String?)? = await withCheckedContinuation { cont in
            let lock = NSLock()
            var resumed = false
            PHImageManager.default().requestImageDataAndOrientation(for: asset, options: reqOpts) { data, uti, _, info in
                lock.lock()
                defer { lock.unlock() }
                guard !resumed else { return }
                let degraded = (info?[PHImageResultIsDegradedKey] as? Bool) ?? false
                if degraded { return }
                resumed = true
                cont.resume(returning: data.map { ($0, uti) })
            }
        }
        guard let (data, uti) = rawData,
              let decoded = decodeImageData(
                data,
                entryID: entry.id,
                formatHint: formatFromUTI(uti),
                creationDate: asset.creationDate,
                location: asset.location.map { ($0.coordinate.latitude, $0.coordinate.longitude) },
                maxDimension: maxDimension
              ) else {
            return nil
        }
        return HDRUpgradeResult(
            hdrCGImage: decoded.hdrCGImage,
            edrImage: decoded.edrImage,
            isP3: decoded.isP3,
            hasGainMap: decoded.hasGainMap,
            formatText: decoded.formatText,
            deviceText: decoded.deviceText,
            specsText: decoded.specsText,
            fileSizeText: decoded.fileSizeText
        )
    }

    /// Prefetch thumbnail proxies from local cache ONLY (never downloads unshown cloud originals).
    public func prefetchThumbnails(for entries: [MediaEntry], targetSize: CGSize = CGSize(width: 2200, height: 2200)) {
        let ids = entries.compactMap { e -> String? in
            if case .photoAsset(let id, _) = e { return id }
            return nil
        }
        guard !ids.isEmpty else { return }
        let fetched = PHAsset.fetchAssets(withLocalIdentifiers: ids, options: nil)
        var assets: [PHAsset] = []
        fetched.enumerateObjects { a, _, _ in assets.append(a) }
        guard !assets.isEmpty else { return }
        let opts = PHImageRequestOptions()
        opts.isNetworkAccessAllowed = false
        opts.deliveryMode = .opportunistic
        opts.resizeMode = .fast
        cachingManager.startCachingImages(for: assets, targetSize: targetSize, contentMode: .aspectFit, options: opts)
    }

    private func loadImageFile(url: URL, entryID: String, creationDate: Date?, location: (Double, Double)?) -> LoadedMediaItem? {
        guard let data = try? Data(contentsOf: url) else { return nil }
        let fileSize = (try? FileManager.default.attributesOfItem(atPath: url.path)[.size] as? Int64) ?? Int64(data.count)
        return decodeImageData(
            data,
            entryID: entryID,
            formatHint: url.pathExtension.uppercased(),
            creationDate: creationDate,
            location: location,
            maxDimension: 2400,
            fileSizeBytes: fileSize
        )
    }

    public func decodeImageData(
        _ data: Data,
        entryID: String,
        formatHint: String?,
        creationDate: Date?,
        location: (Double, Double)?,
        maxDimension: CGFloat = 2400,
        fileSizeBytes: Int64? = nil
    ) -> LoadedMediaItem? {
        guard let src = CGImageSourceCreateWithData(data as CFData, nil) else { return nil }
        let thumbOpts: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceThumbnailMaxPixelSize: Int(maxDimension),
            kCGImageSourceShouldCacheImmediately: true,
        ]
        guard let cgImg = CGImageSourceCreateThumbnailAtIndex(src, 0, thumbOpts as CFDictionary) else { return nil }

        // Detect Display P3 colorspace
        let csName = cgImg.colorSpace?.name as String? ?? ""
        let isP3 = csName.localizedCaseInsensitiveContains("P3")

        // Detect genuine Apple HDR Gain Map (docs/hdr-sdr-spec.md §5!)
        // Use Apple native ImageIO kCGImageSourceDecodeToHDR (macOS 14+) — guaranteed orientation & Apple Photos parity!
        var hasGainMap = false
        var hdrCGImage: CGImage?
        var edrImage: CIImage?
        if let aux = CGImageSourceCopyAuxiliaryDataInfoAtIndex(src, 0, kCGImageAuxiliaryDataTypeHDRGainMap) as? [CFString: Any],
           aux[kCGImageAuxiliaryDataInfoData] != nil {
            hasGainMap = true
            let hdrOpts: [CFString: Any] = [
                kCGImageSourceCreateThumbnailFromImageAlways: true,
                kCGImageSourceCreateThumbnailWithTransform: true,
                kCGImageSourceThumbnailMaxPixelSize: Int(maxDimension),
                kCGImageSourceShouldCacheImmediately: true,
                kCGImageSourceDecodeRequest: kCGImageSourceDecodeToHDR,
            ]
            hdrCGImage = CGImageSourceCreateThumbnailAtIndex(src, 0, hdrOpts as CFDictionary)
            if hdrCGImage == nil {
                // Graceful fallback to CoreImage if ImageIO HDR decode unavailable
                let ciOpts: [CIImageOption: Any] = [
                    .applyOrientationProperty: true,
                    .expandToHDR: true,
                ]
                if let ci = CIImage(data: data, options: ciOpts) {
                    let scale = min(1.0, maxDimension / max(1.0, max(ci.extent.width, ci.extent.height)))
                    edrImage = scale < 0.99 ? ci.transformed(by: CGAffineTransform(scaleX: scale, y: scale)) : ci
                } else {
                    hasGainMap = false
                }
            }
        }

        // Parse EXIF / TIFF / GPS metadata
        let props = (CGImageSourceCopyPropertiesAtIndex(src, 0, nil) as? [CFString: Any]) ?? [:]
        let exif = (props[kCGImagePropertyExifDictionary] as? [CFString: Any]) ?? [:]
        let tiff = (props[kCGImagePropertyTIFFDictionary] as? [CFString: Any]) ?? [:]
        let gps = (props[kCGImagePropertyGPSDictionary] as? [CFString: Any]) ?? [:]

        let origW = (props[kCGImagePropertyPixelWidth] as? Int) ?? cgImg.width
        let origH = (props[kCGImagePropertyPixelHeight] as? Int) ?? cgImg.height
        let mp = (Double(origW * origH) / 1_000_000.0)
        let mpText = mp < 1.0 ? String(format: "%.1f MP", max(0.1, mp)) : String(format: "%.0f MP", mp.rounded())

        let takenDate = parseExifDate(exif[kCGImagePropertyExifDateTimeOriginal] as? String)
            ?? creationDate
        let (tStr, dStr, wStr) = formatDateParts(takenDate)

        var lat = location?.0
        var lon = location?.1
        if lat == nil, let rawLat = gps[kCGImagePropertyGPSLatitude] as? Double {
            let ref = (gps[kCGImagePropertyGPSLatitudeRef] as? String)?.uppercased()
            lat = (ref == "S") ? -rawLat : rawLat
        }
        if lon == nil, let rawLon = gps[kCGImagePropertyGPSLongitude] as? Double {
            let ref = (gps[kCGImagePropertyGPSLongitudeRef] as? String)?.uppercased()
            lon = (ref == "W") ? -rawLon : rawLon
        }

        let model = (tiff[kCGImagePropertyTIFFModel] as? String)?.trimmingCharacters(in: .whitespaces)
        var specParts: [String] = []
        if let f = exif[kCGImagePropertyExifFNumber] as? Double, f > 0 {
            specParts.append(String(format: "f/%.1f", f).replacingOccurrences(of: ".0", with: ""))
        }
        if let exp = exif[kCGImagePropertyExifExposureTime] as? Double, exp > 0 {
            specParts.append(exp >= 0.5 ? String(format: "%.1fs", exp).replacingOccurrences(of: ".0s", with: "s") : "1/\(max(1, Int((1.0 / exp).rounded())))s")
        }
        if let isos = exif[kCGImagePropertyExifISOSpeedRatings] as? [Int], let iso = isos.first, iso > 0 {
            specParts.append("ISO \(iso)")
        }
        if let fl = exif[kCGImagePropertyExifFocalLength] as? Double, fl > 0 {
            specParts.append(String(format: "%.0fmm", fl.rounded()))
        }

        let sizeBytes = fileSizeBytes ?? Int64(data.count)
        let dhash = ColorMath.computeDHash64(from: cgImg)
        let ratio = Double(cgImg.width) / max(1.0, Double(cgImg.height))

        return LoadedMediaItem(
            id: entryID,
            kind: "photo",
            srgbPreview: cgImg,
            hdrCGImage: hdrCGImage,
            edrImage: edrImage,
            isP3: isP3,
            isHDR: hasGainMap,
            sourceIsHDR: hasGainMap,
            hasGainMap: hasGainMap,
            needsHDRUpgrade: false,
            videoAsset: nil,
            videoPlayerItem: nil,
            videoDuration: 0,
            hasAudio: false,
            boomerang: false,
            isLocalAsset: true,
            dHash: dhash,
            aspectRatio: ratio,
            timeText: tStr,
            dateText: dStr,
            weekdayText: wStr,
            takenTs: takenDate?.timeIntervalSince1970,
            latitude: lat,
            longitude: lon,
            locationText: nil,
            resolutionText: "\(origW) × \(origH)",
            megapixelsText: mpText,
            formatText: (formatHint?.isEmpty == false ? formatHint : "IMG"),
            deviceText: model,
            specsText: specParts.isEmpty ? nil : specParts.joined(separator: " · "),
            fileSizeText: formatFileSize(sizeBytes),
            mediaQuality: "original",
            trackDebugInfo: nil
        )
    }

    // MARK: - Streaming & Original Cloud Video Loading (PhotoKit PlayerItem + Folder URL)

    private struct UncheckedPlayerItemBox: @unchecked Sendable {
        let item: AVPlayerItem?
    }

    private final class PhotoRequestBox: @unchecked Sendable {
        private let lock = NSLock()
        private var reqID: PHImageRequestID = PHInvalidImageRequestID
        private var cancelled = false

        func setRequestID(_ id: PHImageRequestID) {
            lock.lock()
            reqID = id
            let shouldCancel = cancelled
            lock.unlock()
            if shouldCancel && id != PHInvalidImageRequestID {
                PHImageManager.default().cancelImageRequest(id)
            }
        }

        func cancel() {
            lock.lock()
            cancelled = true
            let id = reqID
            lock.unlock()
            if id != PHInvalidImageRequestID {
                PHImageManager.default().cancelImageRequest(id)
            }
        }
    }

    public struct StreamingVideoResult: @unchecked Sendable {
        public let playerItem: AVPlayerItem
        public let hasAudio: Bool
        public let boomerang: Bool
        public let sourceIsHDR: Bool
        public let isOriginal: Bool
        public let trackDebugInfo: String
        public let resolutionText: String?
    }

    private static func fourCCString(_ code: FourCharCode) -> String {
        let bytes: [UInt8] = [
            UInt8((code >> 24) & 0xff),
            UInt8((code >> 16) & 0xff),
            UInt8((code >> 8) & 0xff),
            UInt8(code & 0xff),
        ]
        let s = String(bytes: bytes, encoding: .ascii) ?? "?"
        return s.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private static func inspectVideoTrack(_ track: AVAssetTrack?) async -> (isHDR: Bool, debug: String, width: Int?, height: Int?) {
        guard let vt = track else {
            return (false, "codec=none", nil, nil)
        }
        var w: Int?
        var h: Int?
        if let ns = try? await vt.load(.naturalSize), let tf = try? await vt.load(.preferredTransform) {
            let sz = ns.applying(tf)
            w = max(1, Int(abs(sz.width).rounded()))
            h = max(1, Int(abs(sz.height).rounded()))
        }
        var isHDR = false
        var codec = "?"
        var primaries = "none"
        var transfer = "none"
        var matrix = "none"
        if let descs = try? await vt.load(.formatDescriptions), let d = descs.first {
            codec = fourCCString(CMFormatDescriptionGetMediaSubType(d))
            if let p = CMFormatDescriptionGetExtension(d, extensionKey: kCMFormatDescriptionExtension_ColorPrimaries) as? String {
                primaries = p
            }
            if let tr = CMFormatDescriptionGetExtension(d, extensionKey: kCMFormatDescriptionExtension_TransferFunction) as? String {
                transfer = tr
                if tr == (kCVImageBufferTransferFunction_ITU_R_2100_HLG as String) ||
                   tr == (kCVImageBufferTransferFunction_SMPTE_ST_2084_PQ as String) {
                    isHDR = true
                }
            }
            if let m = CMFormatDescriptionGetExtension(d, extensionKey: kCMFormatDescriptionExtension_YCbCrMatrix) as? String {
                matrix = m
            }
        }
        let dimStr = (w != nil && h != nil) ? "\(w!)x\(h!)" : "?x?"
        let debug = "codec=\(codec) size=\(dimStr) primaries=\(primaries) transfer=\(transfer) matrix=\(matrix)"
        return (isHDR, debug, w, h)
    }

    /// Asynchronously fetches either a progressive 720p streaming AVPlayerItem ("stream") or
    /// the full original AVPlayerItem ("original") from iCloud Photos, with instant Task cancellation
    /// (`PHImageManager.cancelImageRequest`) and throttled download progress updates.
    public func loadCloudVideoPlayerItem(
        for entry: MediaEntry,
        mode: String,
        settings: AppSettings,
        onProgress: (@Sendable (Int) -> Void)? = nil
    ) async -> StreamingVideoResult? {
        guard case .photoAsset(let localID, true) = entry else { return nil }
        let res = PHAsset.fetchAssets(withLocalIdentifiers: [localID], options: nil)
        guard let asset = res.firstObject else { return nil }

        let wantsOriginal = (mode.lowercased() == "original")
        let vOpts = PHVideoRequestOptions()
        vOpts.isNetworkAccessAllowed = true
        vOpts.deliveryMode = wantsOriginal ? .highQualityFormat : .mediumQualityFormat
        vOpts.version = .current

        if wantsOriginal, let onProgress {
            let progressLock = NSLock()
            var lastReported = -10
            vOpts.progressHandler = { progress, _, _, _ in
                let pct = max(0, min(99, Int((progress * 100.0).rounded())))
                progressLock.lock()
                let shouldEmit = (pct - lastReported >= 5) || (pct == 0 && lastReported < 0)
                if shouldEmit { lastReported = pct }
                progressLock.unlock()
                if shouldEmit {
                    onProgress(pct)
                }
            }
        }

        let reqBox = PhotoRequestBox()
        let box: UncheckedPlayerItemBox = await withTaskCancellationHandler {
            await withCheckedContinuation { cont in
                let lock = NSLock()
                var resumed = false
                let reqID = PHImageManager.default().requestPlayerItem(forVideo: asset, options: vOpts) { item, _ in
                    lock.lock()
                    defer { lock.unlock() }
                    guard !resumed else { return }
                    resumed = true
                    cont.resume(returning: UncheckedPlayerItemBox(item: item))
                }
                reqBox.setRequestID(reqID)
            }
        } onCancel: {
            reqBox.cancel()
        }

        if Task.isCancelled { return nil }
        guard let playerItem = box.item else { return nil }
        let av = await MainActor.run { playerItem.asset }
        let duration = asset.duration > 0 ? asset.duration : ((try? await av.load(.duration))?.seconds ?? 0)
        let aTracks = (try? await av.loadTracks(withMediaType: .audio)) ?? []
        let vTracks = (try? await av.loadTracks(withMediaType: .video)) ?? []
        let trackInfo = await Self.inspectVideoTrack(vTracks.first)
        let isBoomerang = settings.photoFrame.boomerangEnabled && duration > 0.4 && duration <= settings.photoFrame.boomerangMaxSeconds
        let hasAudio = !isBoomerang && !aTracks.isEmpty
        let resText = (trackInfo.width != nil && trackInfo.height != nil) ? "\(trackInfo.width!) × \(trackInfo.height!)" : nil
        return StreamingVideoResult(
            playerItem: playerItem,
            hasAudio: hasAudio,
            boomerang: isBoomerang,
            sourceIsHDR: trackInfo.isHDR,
            isOriginal: wantsOriginal,
            trackDebugInfo: trackInfo.debug,
            resolutionText: resText
        )
    }

    /// Backwards-compatible convenience wrapper for 720p iCloud streaming.
    public func loadStreamingPlayerItem(for entry: MediaEntry, settings: AppSettings) async -> StreamingVideoResult? {
        return await loadCloudVideoPlayerItem(for: entry, mode: "stream", settings: settings, onProgress: nil)
    }

    private func loadPhotoKitVideo(asset: PHAsset, entryID: String, settings: AppSettings) async -> LoadedMediaItem? {
        // Grab poster image immediately so frame transitions stay instant even for iCloud-only videos!
        guard let poster = await requestQuickCGImage(asset: asset, targetSize: CGSize(width: 1280, height: 1280)) else {
            return nil
        }

        let isLocal = Self.isAssetLocallyAvailable(asset, isVideo: true)
        if !isLocal {
            // Poster-first for cloud-only videos: DesktopHostController attaches either the 720p stream
            // or downloads the full original asynchronously per settings.photoFrame.icloudVideoMode.
            let wantsOriginal = settings.photoFrame.icloudVideoMode.lowercased() == "original"
            let duration = asset.duration
            let isBoomerang = settings.photoFrame.boomerangEnabled && duration > 0.4 && duration <= settings.photoFrame.boomerangMaxSeconds
            let (tStr, dStr, wStr) = formatDateParts(asset.creationDate)
            let dhash = ColorMath.computeDHash64(from: poster)
            let ratio = Double(poster.width) / max(1.0, Double(poster.height))
            let origW = max(1, asset.pixelWidth > 0 ? asset.pixelWidth : poster.width)
            let origH = max(1, asset.pixelHeight > 0 ? asset.pixelHeight : poster.height)
            return LoadedMediaItem(
                id: entryID,
                kind: "video",
                srgbPreview: poster,
                hdrCGImage: nil,
                edrImage: nil,
                isP3: false,
                isHDR: false,
                sourceIsHDR: false,
                hasGainMap: false,
                needsHDRUpgrade: false,
                videoAsset: nil,
                videoPlayerItem: nil,
                videoDuration: duration,
                hasAudio: !isBoomerang,
                boomerang: isBoomerang,
                isLocalAsset: false,
                dHash: dhash,
                aspectRatio: ratio,
                timeText: tStr,
                dateText: dStr,
                weekdayText: wStr,
                takenTs: asset.creationDate?.timeIntervalSince1970,
                latitude: asset.location?.coordinate.latitude,
                longitude: asset.location?.coordinate.longitude,
                locationText: nil,
                resolutionText: "\(origW) × \(origH)",
                megapixelsText: duration > 0 ? String(format: "%.1fs", duration) : nil,
                formatText: "MOV",
                deviceText: wantsOriginal ? "Downloading Original (iCloud)" : "iCloud 720p Stream",
                specsText: nil,
                fileSizeText: nil,
                mediaQuality: wantsOriginal ? "loading" : "stream",
                trackDebugInfo: nil
            )
        }

        // Local video: explicitly request highQualityFormat with no network download so we always play the true original.
        let vOpts = PHVideoRequestOptions()
        vOpts.isNetworkAccessAllowed = false
        vOpts.deliveryMode = .highQualityFormat
        vOpts.version = .current

        let box: UncheckedPlayerItemBox = await withCheckedContinuation { cont in
            let lock = NSLock()
            var resumed = false
            PHImageManager.default().requestPlayerItem(forVideo: asset, options: vOpts) { item, _ in
                lock.lock()
                defer { lock.unlock() }
                guard !resumed else { return }
                resumed = true
                cont.resume(returning: UncheckedPlayerItemBox(item: item))
            }
        }
        guard let playerItem = box.item else { return nil }
        let loc = asset.location.map { ($0.coordinate.latitude, $0.coordinate.longitude) }
        return await loadVideo(
            url: nil,
            asset: playerItem.asset,
            prebuiltItem: playerItem,
            posterOverride: poster,
            entryID: entryID,
            creationDate: asset.creationDate,
            location: loc,
            formatHint: "MOV",
            settings: settings
        )
    }

    private func loadVideo(
        url: URL?,
        asset: AVAsset?,
        prebuiltItem: AVPlayerItem? = nil,
        posterOverride: CGImage? = nil,
        entryID: String,
        creationDate: Date?,
        location: (Double, Double)?,
        formatHint: String,
        settings: AppSettings
    ) async -> LoadedMediaItem? {
        let av = asset ?? url.map { AVURLAsset(url: $0) }
        guard let av else { return nil }

        let poster: CGImage
        if let po = posterOverride {
            poster = po
        } else {
            let gen = AVAssetImageGenerator(asset: av)
            gen.appliesPreferredTrackTransform = true
            gen.maximumSize = CGSize(width: 1280, height: 1280)
            guard let img = try? gen.copyCGImage(at: .zero, actualTime: nil) else { return nil }
            poster = img
        }

        let duration = (try? await av.load(.duration))?.seconds ?? 0
        let vTracks = (try? await av.loadTracks(withMediaType: .video)) ?? []
        let aTracks = (try? await av.loadTracks(withMediaType: .audio)) ?? []
        let trackInfo = await Self.inspectVideoTrack(vTracks.first)
        let sourceIsHDR = trackInfo.isHDR
        let origW = trackInfo.width ?? poster.width
        let origH = trackInfo.height ?? poster.height

        let isBoomerang = settings.photoFrame.boomerangEnabled && duration > 0.4 && duration <= settings.photoFrame.boomerangMaxSeconds
        let hasAudio = !isBoomerang && !aTracks.isEmpty
        let (tStr, dStr, wStr) = formatDateParts(creationDate)
        let dhash = ColorMath.computeDHash64(from: poster)
        let ratio = Double(poster.width) / max(1.0, Double(poster.height))

        return LoadedMediaItem(
            id: entryID,
            kind: "video",
            srgbPreview: poster,
            hdrCGImage: nil,
            edrImage: nil,
            isP3: false,
            // Per docs/hdr-sdr-spec.md §2 & §5: video HDR badge stays gated by §5 contract
            isHDR: false,
            sourceIsHDR: sourceIsHDR,
            hasGainMap: false,
            needsHDRUpgrade: false,
            videoAsset: av,
            videoPlayerItem: prebuiltItem,
            videoDuration: duration,
            hasAudio: hasAudio,
            boomerang: isBoomerang,
            isLocalAsset: true,
            dHash: dhash,
            aspectRatio: ratio,
            timeText: tStr,
            dateText: dStr,
            weekdayText: wStr,
            takenTs: creationDate?.timeIntervalSince1970,
            latitude: location?.0,
            longitude: location?.1,
            locationText: nil,
            resolutionText: "\(origW) × \(origH)",
            megapixelsText: duration > 0 ? String(format: "%.1fs", duration) : nil,
            formatText: formatHint,
            deviceText: sourceIsHDR ? "Original HDR Video" : "Original Video",
            specsText: nil,
            fileSizeText: nil,
            mediaQuality: "original",
            trackDebugInfo: trackInfo.debug
        )
    }

    // MARK: - Formatting Helpers

    private func formatFromUTI(_ uti: String?) -> String {
        guard let u = uti?.lowercased() else { return "IMG" }
        if u.contains("heic") { return "HEIC" }
        if u.contains("heif") { return "HEIF" }
        if u.contains("jpeg") || u.contains("jpg") { return "JPG" }
        if u.contains("png") { return "PNG" }
        if u.contains("raw") || u.contains("dng") { return "RAW" }
        return "IMG"
    }

    private func parseExifDate(_ s: String?) -> Date? {
        guard let s, !s.isEmpty else { return nil }
        let df = DateFormatter()
        df.locale = Locale(identifier: "en_US_POSIX")
        df.dateFormat = "yyyy:MM:dd HH:mm:ss"
        return df.date(from: s)
    }

    private func formatDateParts(_ date: Date?) -> (String?, String?, String?) {
        guard let date else { return (nil, nil, nil) }
        let tf = DateFormatter()
        tf.locale = Locale(identifier: "en_US_POSIX")
        tf.dateFormat = "HH:mm"
        let df = DateFormatter()
        df.locale = Locale(identifier: "en_US_POSIX")
        df.dateFormat = "dd MMM yyyy"
        let wf = DateFormatter()
        wf.locale = Locale(identifier: "en_US_POSIX")
        wf.dateFormat = "EEEE"
        return (tf.string(from: date), df.string(from: date), wf.string(from: date))
    }

    private func formatFileSize(_ bytes: Int64) -> String {
        if bytes >= 1_048_576 {
            return String(format: "%.1f MB", Double(bytes) / 1_048_576.0)
        }
        return String(format: "%.0f KB", max(1.0, Double(bytes) / 1024.0))
    }
}
