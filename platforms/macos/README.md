# LuminaDesk — macOS 技術與建置指南

> **這份文件給開發者／自建者看**：記錄 macOS 14+ / 26+（Apple Silicon）原生殼的架構、指令與技術細節（**無須完整 Xcode**，僅需 Command Line Tools）。  
> 使用體驗、優缺點與前置提醒請見 [docs/platform-macos.md](../../docs/platform-macos.md)。

| 模組 | 實作方案（主力預設） |
| :--- | :--- |
| **原生 HDR / SDR 照片** | **`NSImageView`**（單張 `.high`／多張並存 `.constrainedHigh`）＋ **`ImageIO kCGImageSourceDecodeToHDR`**。HDR HEIC Gain Map 直接原生綻放高光；SDR 照片原樣對應系統 `1.0` SDR 參考白，**免手動轉碼、免翻轉**。 |
| **原生 HDR / 60fps 影片** | **`AVPlayerLayer` + `AVQueuePlayer` + `AVPlayerLooper`**。本機與下載完成之原檔影片（`ORIGINAL`）於 HDR 螢幕原生播放並無縫循環；預設 iCloud 720p 串流（`STREAM`）走穩定 SDR 單播進海報＋`Replay Video`。 |
| **桌面互動層** | 底層視覺（`.desktopWindow + 1`、`ignoresMouseEvents = true`）＋ 高於 Finder 桌面圖示（`-2147483602`）的迷你非啟用 `.nonactivatingPanel`，點擊按鈕／卡片**不觸發 macOS「跳到桌面」**，空白桌布與圖示拖曳 100% 保留原生行為。 |
| **透明液態玻璃** | **macOS 26/27 原生 `NSGlassEffectView`**（支援原生 `.clear` / `.regular` 切換 ＋ `effectIsInteractive = true` 全 8 張互動玻璃卡）；Settings 亦可切換 Custom Metal Shader。 |
| **系統遙測** | **零依賴、免 `sudo`** 原生 Darwin API（`IOHIDEventSystemClient` 真實晶片溫度、`AppleSmartBattery` 電量與即時瓦數、記憶體壓力與 Swap），上方四卡為 **`CPU` / `MEMORY` / `GPU` / `POWER`**（桌機自動切 `SYSTEM`）。 |
| **相片來源（iCloud）** | 原生 **PhotoKit**（< 1s 秒開索引），獨立集中於設定視窗 **`iCloud Photos & Media Quality (macOS)`** 卡片：支援選擇照片原檔（`ORIGINAL`）或快取（`CACHED`）、以及影片 720p 串流（`STREAM`）或背景下載完整原檔（`DL %` → `ORIGINAL`，換頁即時取消下載）；預設跳過 > **10 分鐘**長影片。 |
| **Mac mini / SDR 相容** | Settings 內選配 **`External non-HDR display fix`**（預設關閉）。 |
| **設定介面** | 全英文原生深色視窗（`--open-settings` 可直接開啟），每個設定旁附藍色 **`?`** 白話說明，預設 **10 分鐘（600s）** 輪播。 |
| **系統與跨 SDK 相容** | 優先支援 **Apple Silicon (`arm64`)**；`Package.swift` 會依本機 macOS SDK（14–27）自動切換編譯旗標（`HAS_MACOS_26_SDK` / `HAS_MACOS_27_SDK`），舊 SDK 編譯自動退回 Metal Glass 與 `wantsExtendedDynamicRangeContent`，不中斷建置。 |

## 四態品質標示與 macOS 專屬 iCloud 設定

HUD 資訊卡右上角緊鄰 `HDR` 顯示目前實際渲染品質（`FrameItemContract.media_quality` / `download_progress`），並在設定視窗將 macOS 專屬雲端選項獨立集中於 **`iCloud Photos & Media Quality (macOS)`** 卡片：

| 媒體 | 完整原始規格 | 非原始規格（快取／串流） | 對應設定（`config/settings.json`） |
| :--- | :--- | :--- | :--- |
| **照片** | **`ORIGINAL`**（本機原檔或完成 Stage 2 下載，含完整 EXIF / Gain Map） | **`CACHED`**（開啟僅快取模式或下載失敗；Stage 2 下載中暫顯 **`LOADING`**） | `photo_frame.prefer_local_cloud_assets`（預設 `false`） |
| **影片** | **`ORIGINAL`**（本機原檔或完成 iCloud 原檔下載；HDR 螢幕原生 HDR＋無縫循環） | **`STREAM`**（預設 720p 串流代理，固定 `.standard` SDR 單播＋`Replay`；下載原檔中顯 **`DL xx%`** 且換頁即取消） | `photo_frame.icloud_video_mode`（`"stream"` 預設 ｜ `"original"`） |

> 逐螢幕動態範圍閘門（`DynamicRangePolicy`）：凡 SDR 螢幕（`!displayHDRActive`）、勾選 `sdr_compatibility_mode`、或播放 720p 串流代理時皆強制 `.standard`，避免 `CALayer.preferredDynamicRange != .standard` 停用系統正常 SDR tone mapping。

## 建置、驗證與啟動

```bash
# 1. 執行單元測試、打包 LuminaDesk.app 並執行 Metal 驗證
bash platforms/macos/scripts/verify_macos.sh

# 2. 啟動（首次開啟會詢問「照片」權限）
open platforms/macos/build/LuminaDesk.app

# （免授權示範模式 / 測試指定影片）
platforms/macos/build/LuminaDesk.app/Contents/MacOS/LuminaDesk --demo
platforms/macos/build/LuminaDesk.app/Contents/MacOS/LuminaDesk --demo --test-video /path/to/clip.mov

# 3. 產出 GitHub Release 壓縮 DMG 與 SHA-256（含版本號注入）
bash platforms/macos/scripts/pack_release_macos.sh --version v1.0.0
```

> **下載 Release `.dmg` 首次啟動說明**：因本開源版本採本機／CI ad-hoc 簽章（未含付費 Apple Developer ID 公證），將 `LuminaDesk.app` 拖入 `/Applications` 後若遇 macOS Gatekeeper 隔離提示，執行一次 `xattr -cr /Applications/LuminaDesk.app` 即可正常啟動。
