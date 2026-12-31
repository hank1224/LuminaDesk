# LuminaDesk — macOS 平台特性、技術取捨與優缺點

> 本文件供整理至根目錄 [README.md](../README.md) 進行三平台（Windows / macOS / Linux）橫向比較，忠實記錄 **macOS 原生版**（`platforms/macos/`）為了對標 Apple 生態與 iCloud 體驗所做的技術選擇、優勢與已知取捨。

---

## 一句話定位

**專為 Apple Silicon 與 iCloud 照片圖庫打造的零轉碼原生桌面相框**——照片、影片、液態玻璃與雲端串流皆優先走 Apple 系統原生 API，以「最佳照片品質」與「針對最佳化 Mac 儲存空間優化」為優先。

---

## 優勢（Pros）

- **直讀 iCloud 照片圖庫（PhotoKit）**：不需使用者手動同步資料夾，15,000+ 筆照片／影片以輕量 metadata `< 1s` 秒開，並支援背景增量更新。
- **零轉碼原生 HDR 照片品質**：`NSImageView`（`preferredImageDynamicRange = .high`）搭配 `ImageIO kCGImageSourceDecodeToHDR` 直接展開 Apple HDR Gain Map；SDR 照片原樣對應系統參考白，與 iOS / macOS「照片」App 一致。
- **原生硬體影片播放**：`AVPlayerLayer` + `AVQueuePlayer` + `AVPlayerLooper` 走 VideoToolbox 硬解（Dolby Vision / HLG / PQ / SDR、方向資訊與本地無縫循環），CPU/GPU 極低。
- **為「最佳化 Mac 儲存空間」深度保護 SSD 與流量**：
  - Stage 1 依卡片像素大小要圖（絕不盲拉 48MP 原檔）。
  - Stage 2（HDR Gain Map ＋ 完整 EXIF）預設僅對**已在本地**的照片觸發。
  - 雲端影片先秒出縮圖海報，再以 `.mediumQualityFormat`（720p）動態串流；**播完 1 次淡回海報並把聲音鍵變成 `Replay Video`**，避免重複吃串流流量。
  - 預取禁用觸網、`state.json` 寫入降頻至 60 秒／次、不建大型 RAM 圖片快取（避免 16 GB 統一記憶體觸發 Swap 傷 SSD）。
- **Apple 原生液態玻璃**：直接使用 macOS 26/27 `NSGlassEffectView`（支援原生 `.clear` / `.regular` 切換、`effectIsInteractive = true`），保留系統純正美學與點擊回彈。
- **免安裝完整 Xcode**：僅需 Command Line Tools（SwiftPM + 執行期 Metal 編譯）即可建置。

---

## 限制、取捨與缺點（Trade-offs & Limitations）

| 面向 | 系統限制 / 設計取捨 | 實際影響與對應做法 |
| :--- | :--- | :--- |
| **桌面圖示層與互動** | macOS Finder 全螢幕桌面圖示視窗（`-2147483603`）覆蓋整張螢幕，且預設開啟「點一下桌布跳到桌面（Reveal Desktop）」。 | 為不強迫使用者改系統設定，將 8 張互動 HUD 玻璃卡與選配照片點擊區放在 `-2147483602` 的迷你 `.nonactivatingPanel`。**缺點**：若某個桌面圖示剛好擺在左側 8 張 HUD 卡片下方會被遮蓋。 |
| **`NSGlassEffectView` 互動與折射** | ① macOS 27.3 `NSGlassEffectView` 在非作用中桌面面板上無法跨視窗折射 Finder 底下的背景。<br>② `effectIsInteractive` 官方規格在非作用中面板上主要於**點擊／按壓**產生光暈與回彈，不呈現積極的游標 hover 亮邊。 | 我們改將同配方的 Spatial RBF 漸層裁切切片直接掛在每張玻璃卡後方確保質感無損；互動則完全交由 Apple 原生點擊回彈驅動，不再自己重造 fake hover。 |
| **純雲端照片的 HDR 與 EXIF** | 若要每張照片都呈現完整 HDR Gain Map 與詳細 EXIF，需下載原檔；若想減少 SSD 寫入與流量，可開啟「僅下載本地已快取照片的原檔」。 | 預設為**關閉（一律視需要抓原檔以享受完整 HDR 體驗）**；一般日常使用對 SSD 壽命影響不大，對容量／寫入有疑慮者可於 Settings 自行開啟，此時純雲端照片維持清晰的 `1920–2600 px` 優化圖。 |
| **純雲端影片重播** | 若對尚未完整快取的雲端串流影片無限重播，可能反覆消耗流量與硬碟寫入。 | 本機影片無限無縫重播；**純雲端串流影片播完 1 次後停在海報幀，聲音按鈕轉為 `Replay Video`**，由使用者按需重播（預設亦跳過 > 10 分鐘長影片）。 |
| **免憑證 ad-hoc 簽章** | 若未以付費 Developer ID 或本機自簽憑證簽章，每次重編 `LuminaDesk.app` 會更新 CDHash。 | **開發者／自建使用者**：每次 rebuild 後 macOS TCC 會要求重新授權一次「照片」權限。 |
| **SDR 外接螢幕相容** | 主力針對 Apple HDR/XDR 螢幕最佳化。 | 搭配 Mac mini 或非 HDR 螢幕時，需於 Settings 手動開啟選配的 `External SDR Compatibility`。 |
| **系統遙測與溫度** | 針對 Apple Silicon 統一記憶體架構，使用 **CPU / MEMORY / GPU / POWER** 四張卡片（桌機自動切換為 `SYSTEM`）。 | **零依賴、免 `sudo`**：透過內建 `IOHIDEventSystemClient` 讀真實晶片溫度（`PMU tdie` `°C`）、`AppleSmartBattery` 讀電量與整機即時功耗（`W`），並整合 macOS 記憶體壓力等級與 Swap。 |

---

## 與 Windows / Linux 實現方式差異對照

| 模組 | Windows 11（已完成） | macOS 14+ / 26+（開發中） | Linux（規劃中） |
| :--- | :--- | :--- | :--- |
| **相片來源** | 本機同步資料夾（iCloud for Windows） | **PhotoKit 原生直讀 iCloud**（可選資料夾） | 本機資料夾 |
| **HDR 照片** | D3D11 scRGB 16F + `SDRWhiteLevel` + 自解 Gain Map | **`NSImageView` EDR + `ImageIO kCGImageSourceDecodeToHDR`** | Vulkan / OpenGL HDR WSI + `libheif` |
| **影片播放** | Media Foundation 零拷貝 P010/NV12 + FFmpeg 備援（HDR→SDR tonemap） | **`AVPlayerLayer` + `AVPlayerLooper`**（本地循環／串流單播進海報＋重播） | GStreamer / `libmpv` |
| **玻璃介面** | 自研 HLSL Dual-Kawase + 游標跟隨 hover 亮邊 | **原生 `NSGlassEffectView`（`.clear` / `.regular` + `effectIsInteractive`）**（可選 Metal fallback） | GLSL Dual-Kawase |
| **背景漸層** | 16-bit HLSL Spatial RBF 漸層 | **16-bit Metal Spatial RBF 漸層（與 Windows 同配方）** | GLSL Spatial RBF 漸層 |
| **桌面層與互動** | `Progman` 下層（低於 `SHELLDLL_DefView`）+ 全域游標輪詢 | 底層視覺（`-2147483622`）+ 迷你 `.nonactivatingPanel`（`-2147483602`） | `wlr-layer-shell` / X11 desktop |
| **系統溫度／遙測** | PDH + NVML + WHQL PawnIO（真實 `°C`） | 零依賴 Darwin + `IOHIDEventSystemClient`（`°C`）+ `AppleSmartBattery`（`W`）+ 記憶體壓力 | `/proc` + `sysfs hwmon` + NVML |
| **音樂整合** | WinRT SMTC（UTF-8 Base64） | AppleScript（Apple Music / Spotify） | MPRIS D-Bus |
| **免重授簽章** | 官方 PSF Python 簽章（過 Smart App Control） | ad-hoc 重編會重設 Photos TCC | 無 TCC 限制 |
