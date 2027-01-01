# LuminaDesk 三平台系統架構設計（Windows / macOS / Linux）

LuminaDesk 的核心設計原則是 **「演算法共核（Shared Core）＋ 各平台原生 GPU 渲染殼（Native Shell）」**，以確保三大桌面作業系統都能達到原生 16-bit HDR 色彩準確度、極低常駐資源消耗（< 1% GPU / 零 WebView 負擔）以及 100% 相容系統原生桌面圖示與右鍵互動。

---

## 1. 整體架構圖

```mermaid
flowchart TB
    subgraph Core["Shared Core（跨平台演算法與資料契約）"]
        C1["MediaLibrary & 1–6 張雜誌拼貼求解 + 64-bit dHash"]
        C2["空間漸層控制點（Spatial RBF Anchors）+ Material You WCAG AA"]
        C3["EXIF / 反地理編碼快取 / 氣象 (Open-Meteo, CWA, MOENV) / 警戒遲滯"]
        C4["Canonical Contract: state.json + frame_<monitor>.json + ctrl/"]
    end

    subgraph Win["Windows 11 Native Shell（已完成）"]
        W1["Win32 Progman Z-Order Host\nSHELLDLL_DefView(Z=0) > LuminaDeskHost(Z=1..N) > WorkerW"]
        W2["D3D11 SwapChain (scRGB 16F / sRGB 8-bit)\nper-monitor SDRWhiteLevel 校準 + Apple HEIC Gain Map"]
        W3["HLSL Shader: Dual-Kawase + Apple Liquid Glass + 240Hz 彈簧物理"]
        W4["零拷貝 D3D11 硬解 (Media Foundation P010/NV12 + PSVideoCard HLSL)\n＋ FFmpeg Ring-Buffer 自動備援（鎖定 60fps / ~0.3% CPU）"]
        W5["PDH + nvml.dll + PawnIO (WHQL) + WinRT SMTC (UTF-8 Base64)"]
    end

    subgraph Mac["macOS 14+ / 26+ Native Shell（已完成）"]
        M1["底層視覺 NSWindow (.desktopWindow + 1)\n＋ 互動卡片 .nonactivatingPanel (.desktopIconWindow + 1)"]
        M2["NSImageView EDR (.high / .constrainedHigh)\nImageIO kCGImageSourceDecodeToHDR 原生解 Gain Map"]
        M3["原生 NSGlassEffectView (.clear / .regular + effectIsInteractive)\n＋ Metal 16-bit Spatial RBF 漸層（可選 Metal 玻璃）"]
        M4["AVPlayerLayer + AVPlayerLooper（本地／原檔循環；720p 串流走 .standard 單播＋Replay）"]
        M5["零依賴 Darwin + IOHIDEventSystemClient (PMU tdie °C)\nAppleSmartBattery (W) + 記憶體壓力/Swap + PhotoKit + AppleScript"]
    end

    subgraph Lin["Linux Native Shell（已完成）"]
        L1["GNOME Shell 46-50 _backgroundGroup Per-Monitor Host\n（預留 Wayland wlr-layer-shell 契約擴充）"]
        L2["Mutter 18 原生 16-bit P3 PQ HDR (Clutter.ColorStateParams)\n＋ libheif.so.1 Gain Map ＋ EDID Peak 校準 (203 nits ref)"]
        L3["GLSL Shader (Cogl.Snippet): 移植自 luminadesk.hlsl\nGPU Spatial RBF + Apple Liquid Glass (.regular/.clear/.frosted)"]
        L4["隱藏 mpv (gpu-next / Vulkan 10-bit PQ HDR) win.minimize() + Clutter.Clone + Boomerang"]
        L5["/proc + hwmon + cpufreq + libnvidia-ml.so.1 + MPRIS + GTK4/Adw Settings"]
    end

    Core --> Win
    Core --> Mac
    Core --> Lin
```

---

## 2. 三平台共享 JSON 資料契約

所有原生 GPU 渲染殼只需要讀取本機快取目錄中的兩類原子寫入 JSON 檔，即可無縫共用同一個核心後端：

### 2.1 `state.json`（系統與氣象遙測；macOS 為保護 SSD 寫入降頻至 60s 落盤）
```json
{
  "updated_at": 1798682935.7,
  "cpu": 18.4,
  "gpu": { "percent": 24.0, "celsius": 46.0, "vram_used": 1820000000, "vram_total": 8589934592, "vram_percent": 21.2 },
  "ram": { "used": 10400000000, "total": 34259927040, "percent": 30.4 },
  "temperature": { "celsius": 51.2, "label": "Tctl", "source": "pawnio_bridge", "clock_ghz": 4.15 },
  "network": { "interface": "Ethernet", "up": true, "rx": 1480000.0, "tx": 264000.0 },
  "alerts": { "cpu": "normal", "ram": "normal", "temperature": "normal" },
  "weather": { "temperature": 21.5, "feels": 20.8, "humidity": 68.0, "aqi": 42.0, "pm25": 14.5 }
}
```
> macOS 額外輸出向下相容的選配欄位：`ram.pressure_level`、`ram.swap_used`、`ram.swap_total`、`temperature.p_core_count`、`temperature.e_core_count`、`temperature.system_power_w`、`battery`（`present`、`percent`、`charging`、`external_power`、`health_percent`、`cycle_count`、`system_watts`）與 `telemetry_source`（`native_iohid`）。

### 2.2 `frame_<monitor>.json`（每顆螢幕獨立的拼貼、漸層控制點與主題）
- `layout_mode`: `"hud_and_gallery"`（左側 480×944 HUD + 右側拼貼）或 `"gallery_only"`（`hud_rect = [0, 0, 0, 0]`、`scrim_max_alpha = 0.0` 全幅無留白）。
- `gradient.anchors`: 最多 8 個調和色彩錨點 `{x, y, r, g, b, w}`，直接送入 GPU Fragment/Pixel Shader 在 16-bit 浮點緩衝區即時烘焙，避免寫入大型 PNG 並徹底消除 OLED 暗部色階。
- `items[]`: 每張照片的實體像素座標 `slot_phys`、`colorspace`（`display_p3` / `srgb`）、`base_rgba_path` 與可選的 `gainmap_path`（8-bit Apple HDR Gain Map）。
  - **macOS 選填品質契約（向下相容 Win/Linux，缺省不顯示）**：
    - `media_quality`: `"original"`（完整原檔照片或影片）｜ `"cached"`（螢幕尺寸快取縮圖）｜ `"stream"`（iCloud 720p 串流代理）｜ `"loading"`（Stage 2 原圖升級或 iCloud 原檔影片下載中）。
    - `download_progress`: `0..100`（選填，僅於 iCloud 原始影片背景下載中提供，每前進 ≥ 5% 更新 HUD 並隨換頁以 `PHImageManager.cancelImageRequest` 立即取消）。
    - HUD 右上角緊鄰 `HDR` 依四態呈現小標示：照片完整原檔 **`ORIGINAL`**、照片螢幕快取 **`CACHED`**（載入中 **`LOADING`**）、影片完整原檔 **`ORIGINAL`**、iCloud 串流影片 **`STREAM`**（原檔下載中 **`DL xx%`**）。
  - **macOS 專屬設定隔離**：僅 macOS 具 iCloud 快取／串流概念，設定視窗獨立出 **`iCloud Photos & Media Quality (macOS)`** 卡片集中管理 `prefer_local_cloud_assets` 與 `icloud_video_mode`（`"stream"` / `"original"`），不與跨平台通用設定混放。

---

## 3. HDR 與混搭螢幕亮度校準規範

> 完整的 6 × 2 媒體色彩轉換矩陣、HDR 影片（HLG / PQ）→ SDR 標準還原濾鏡公式、防過曝反模式與自動化測試門檻，請務必遵守唯一基準文件：**[HDR / SDR 色彩與亮度基準規範（docs/hdr-sdr-spec.md）](hdr-sdr-spec.md)**。

不同作業系統的 HDR 參考白定義不同，原生渲染殼必須嚴格遵守：

- **Windows 11 (`scRGB 16F`, `DXGI_COLOR_SPACE_RGB_FULL_G10_NONE_P709`)**：
  - 數值 `1.0` 固定代表 **80 nits**，而非使用者的 SDR 白點。
  - 必須透過 `DisplayConfigGetDeviceInfo(DISPLAYCONFIG_DEVICE_INFO_GET_SDR_WHITE_LEVEL)` 取得該螢幕專屬的 `sdr_white_nits`（例如 240 nits → `sdr_white_scale = 3.0`），在所有輸出至 SwapChain 的 Pass 乘上 `sdr_white_scale`，才能與 SDR 副螢幕及 Windows 桌面亮度一致；HDR 照片高光再乘上 `headroom = (max_luminance * 0.975) / sdr_white_nits` 精準對齊螢幕峰值。
- **macOS (`CAMetalLayer`, `rgba16Float`, `extendedLinearDisplayP3`)**：
  - 數值 `1.0` 原生對應系統 SDR 白點，直接使用 `NSScreen.maximumExtendedDynamicRangeColorComponentValue` 作為 `headroom`。
  - 逐螢幕動態範圍閘門（`DynamicRangePolicy`）：凡 SDR 螢幕（`!displayHDRActive`）、勾選 `sdr_compatibility_mode`、或 iCloud 720p 串流代理影片（`media_quality == "stream"`），`NSImageView` / `AVPlayerLayer` 一律鎖定 `.standard`（避免 `CALayer.preferredDynamicRange != .standard` 關閉系統正常 SDR tone mapping）；僅 HDR 螢幕上的完整原檔照片與完整原檔影片啟用 `.high`（單卡）或 `.constrainedHigh`（多卡並存）。
- **Linux (Wayland `wp_color_manager_v1` / Mutter 18)**：
  - SDR 螢幕直接輸出 `sRGB`（HDR 影片走 §3 標準 SDR Tonemap）；啟用 Wayland HDR 時對齊 BT.2408 `203 nits` 參考白與 EDID 峰值 headroom，靜態照片以 16-bit Display P3 PQ (`RGBA_16161616_PRE`) 合成、HDR 影片以 10-bit BT.2020 PQ (`waylandvk`) 原生直出。

---

## 4. 演進路線

1. **Phase 1（已完成）**：Python 共核 + Windows 11 原生 D3D11/DirectComposition 殼（100% 官方簽章、免編譯、過 Smart App Control）。
2. **Phase 2（已完成）**：macOS Swift 6 / Metal / `NSGlassEffectView` 原生殼（直讀 PhotoKit iCloud、零依賴 `IOHID` + `AppleSmartBattery` 遙測、全英文設定介面）。
3. **Phase 3（已完成）**：Linux GNOME Shell 46–50 Wayland 原生 GPU 殼（Cogl GLSL Liquid Glass + Spatial RBF + 16-bit P3 PQ HDR + GTK4/Libadwaita 設定視窗 + 共用 `color_spec.py` / `collage_core.py`），並完整相容 `state.json` / `frame_<monitor>.json` 契約供未來 `wlr-layer-shell` 擴充。
