# LuminaDesk — macOS 平台藍圖（規劃中）

本目錄預留給 **macOS 15+ (Apple Silicon)** 原生渲染殼（`Swift 6` + `AppKit` + `Metal`），將直接共用 LuminaDesk 演算法核心與 `state.json` / `frame_<monitor>.json` 契約。

## 規劃技術棧

| 模組 | 規劃方案 |
| :--- | :--- |
| **桌面層掛載** | `NSWindow`（`level = CGWindowLevelForKey(.desktopWindow) + 1`、`collectionBehavior = [.canJoinAllSpaces, .stationary, .ignoresCycle]`），依 `NSScreen` 列表為每顆螢幕建立獨立視窗。 |
| **原生 HDR 相片** | `CoreImage`（`CIImage(contentsOf:options:[.expandToHDR: true])`）直接解碼 Apple HEIC Gain Map ＋ `CAMetalLayer`（`rgba16Float`, `extendedLinearDisplayP3`, `wantsExtendedDynamicRangeContent = true`）。 |
| **Apple Liquid Glass Shader** | 將 `assets/shaders/luminadesk.hlsl` 一對一移植為 Metal Shader（Dual-Kawase + Snell 邊緣折射 + WCAG AA 對比保護 + 120Hz ProMotion 彈簧動效）。 |
| **動態影片播放** | `AVFoundation`（`AVPlayer` + `AVPlayerLayer` VideoToolbox 硬體解碼 HEVC / Dolby Vision，支援原生圓角與覆蓋自動暫停）。 |
| **相片來源** | 原生 `PhotoKit`（`PHPhotoLibrary` 直讀 iCloud Photos）＋ 本機資料夾雙支援。 |
| **系統監控與溫度** | `host_processor_info` / `vm_statistics64` / `getifaddrs` ＋ `IOReport`（Apple Silicon 免 `sudo` 讀取 GPU 與晶片溫度）。 |
| **音樂 Now Playing** | `ScriptingBridge` / AppleScript（Apple Music、Spotify）。 |
| **開機自啟動** | `SMAppService.mainApp` 原生 Login Item。 |

歡迎有興趣共同開發 macOS 原生殼的貢獻者參考 [docs/architecture.md](../../docs/architecture.md) 中的資料契約！
