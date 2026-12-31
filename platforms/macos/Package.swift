// swift-tools-version: 6.0
import PackageDescription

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
