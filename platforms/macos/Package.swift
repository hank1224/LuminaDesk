// swift-tools-version: 6.0
import Foundation
import PackageDescription

func detectMacOSSDKMajorVersion() -> Int {
    if let forced = ProcessInfo.processInfo.environment["LUMINADESK_FORCE_SDK_MAJOR"],
       let v = Int(forced.trimmingCharacters(in: .whitespacesAndNewlines)) {
        return v
    }
    let proc = Process()
    proc.executableURL = URL(fileURLWithPath: "/usr/bin/xcrun")
    proc.arguments = ["--show-sdk-version"]
    let pipe = Pipe()
    proc.standardOutput = pipe
    proc.standardError = FileHandle.nullDevice
    do {
        try proc.run()
        proc.waitUntilExit()
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        if let raw = String(data: data, encoding: .utf8)?
            .trimmingCharacters(in: .whitespacesAndNewlines),
           let first = raw.split(separator: ".").first,
           let major = Int(first) {
            return major
        }
    } catch {
        // Fallback to conservative macOS 14 baseline when xcrun is unavailable
    }
    return 14
}

let sdkMajor = detectMacOSSDKMajorVersion()
var appSwiftSettings: [SwiftSetting] = []
if sdkMajor >= 26 {
    appSwiftSettings.append(.define("HAS_MACOS_26_SDK"))
}
if sdkMajor >= 27 {
    appSwiftSettings.append(.define("HAS_MACOS_27_SDK"))
}

let package = Package(
    name: "LuminaDesk",
    platforms: [
        .macOS(.v14)
    ],
    products: [
        .library(name: "LuminaDeskCore", targets: ["LuminaDeskCore"]),
        .executable(name: "LuminaDesk", targets: ["LuminaDesk"])
    ],
    targets: [
        .target(
            name: "LuminaDeskCore",
            path: "Sources/LuminaDeskCore",
            linkerSettings: [
                .linkedFramework("Foundation"),
                .linkedFramework("CoreGraphics"),
                .linkedFramework("CoreImage"),
                .linkedFramework("CoreText"),
                .linkedFramework("ImageIO"),
                .linkedFramework("AVFoundation"),
                .linkedFramework("CoreMedia"),
                .linkedFramework("CoreVideo"),
                .linkedFramework("Photos"),
                .linkedFramework("IOKit"),
                .linkedFramework("AppKit")
            ]
        ),
        .executableTarget(
            name: "LuminaDesk",
            dependencies: ["LuminaDeskCore"],
            path: "Sources/LuminaDesk",
            swiftSettings: appSwiftSettings,
            linkerSettings: [
                .linkedFramework("AppKit"),
                .linkedFramework("Metal"),
                .linkedFramework("QuartzCore"),
                .linkedFramework("AVFoundation"),
                .linkedFramework("CoreVideo"),
                .linkedFramework("CoreImage"),
                .linkedFramework("CoreText"),
                .linkedFramework("Photos"),
                .linkedFramework("ServiceManagement")
            ]
        ),
        .testTarget(
            name: "LuminaDeskCoreTests",
            dependencies: ["LuminaDeskCore"],
            path: "Tests/LuminaDeskCoreTests"
        )
    ]
)
