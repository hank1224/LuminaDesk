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
        C4["Canonical Contract: state.json + frame_<monitor>.json + library_health.json + ctrl/"]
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

### 2.3 `library_health.json` 與無圖／雲端佔位檔過渡防呆規範（Windows & Linux 共通）

Windows 與 Linux 皆仰賴本機實體檔案（macOS 則透過 PhotoKit 原生管理 iCloud）。為確保「主力全離線本機路徑零負擔」且在「尚未下載完成、忘記開離線保留、NTFS 未掛載或資料夾無可讀檔」時不卡頓、不黑屏、不偷吃頻寬，Windows 與 Linux 後端**必須共用** `core/collage_core.py` 的 `build_library_health()` 與 `WIN_CLOUD_PLACEHOLDER_MASK`，並遵守以下契約：

#### A. 雲端佔位符辨識基準（唯讀、零喚回 I/O）
- 共用 Win32 Cloud Filter 屬性遮罩（`core/collage_core.py`）：
  - `WIN_ATTR_OFFLINE = 0x00001000`
  - `WIN_ATTR_RECALL_ON_OPEN = 0x00040000`
  - `WIN_ATTR_RECALL_ON_DATA_ACCESS = 0x00400000`
- **Windows（`core/photoframe_win.py`）**：
  - 掃描階段使用 `os.scandir()` + `st_file_attributes` 直接判定；**嚴禁對雲端佔位符呼叫 `open()`**（避免觸發 `cldflt.sys` 同步下載卡死），亦**嚴禁**自動執行 `attrib +P` 強制下載塞爆使用者磁碟。
- **Linux 雙系統 NTFS（`platforms/linux/core/photoframe_linux.py`）**：
  - 掃描階段首次以唯讀 `os.getxattr(path, "system.ntfs_attrib")` 探測是否為 `ntfs3` 掛載（解析 4-byte little-endian `uint32` 比對同一遮罩）；非 NTFS 檔案系統首次探測回傳 `OSError` 即關閉 xattr 檢查（零額外開銷）。
  - 抽樣階段 `is_readable_media()` 先檢查 xattr 再試讀前 16 bytes，提前攔截 `ntfs3` / `ntfs-3g` 無法喚回的佔位檔，絕不送入 `libheif` / `ffprobe`，亦絕不寫入 NTFS 掛載槽。

#### B. 四種媒體庫狀態與過渡防呆矩陣

| 媒體庫狀態 | 條件 | 後端處理規範（Win / Linux） | `severity` 與呈現方式 |
| :--- | :--- | :--- | :--- |
| **1. 全本機就緒（主力）** | `local_total > 0` 且 `cloud_placeholders == 0` | 全速輪播；零背景高頻重掃（Linux 1800s，Windows 僅路徑變更／reload 重掃） | `"ok"`：Settings UI 顯示就緒檔數摘要 |
| **2. 部分下載中（混雜佔位檔）** | `local_total > 0` 且 `cloud_placeholders > 0` | 僅將本機實體檔放入抽樣池、安全略過佔位符；啟動較短背景重掃（Win 60s / Linux 120s）自動納入新下載完成的檔案 | `"warning"`：寫入 `library_health.json` ＋ 單次去重日誌 ＋ Settings UI 警示提示開啟「永遠保留在此裝置上」 |
| **3. 無可讀檔／全為佔位檔／資料夾缺失** | `local_total == 0`（含 100% 雲端佔位檔、空資料夾或 NTFS 尚未掛載） | **不得黑屏或反覆崩潰**：daemon 模式自動優雅退回內建 `assets/demo/photos`（`using_demo_fallback: true`）並定期重掃（Win 60s / Linux 120s）；一旦偵測到本機實體檔即清空預取快取並立即無縫切回真實相片庫 | `"warning"`：同上，明確告知目前暫用示範圖庫與修復方式 |
| **4. iCloud 疑似未開高效率格式** | 路徑含 `icloud`（不分大小寫）且 `jpg_count >= 10`、`heic_count == 0` | 正常播放現有 JPEG，不阻擋運作（非 iCloud 一般純 JPEG 資料夾**不得誤報**） | `"info"`（不覆蓋既有 `"warning"`）：Settings UI 溫和提示開啟 iCloud「下載高效率格式照片和影片」 |

> **桌面美感紅線**：所有健康狀態與提醒僅寫入快取 `library_health.json`、系統日誌（同狀態去重不洗版）與 Settings 視窗內嵌提示列，**嚴禁在桌面 HUD 疊加警示橫幅**。

#### C. `library_health.json` 欄位格式
```json
{
  "source_dir": "D:\\Photos\\iCloud Photos\\Photos",
  "folder_exists": true,
  "local_photos": 3420,
  "local_videos": 412,
  "cloud_placeholders": 0,
  "heic_count": 2980,
  "jpg_count": 440,
  "using_demo_fallback": false,
  "truncated": false,
  "severity": "ok",
  "summary": "Ready: 3,420 local photos (2,980 HEIC) · 412 videos",
  "warnings": [],
  "updated_at": 1798869691.1
}
```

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

1. **Phase 1–3（`v1.0.0` 已發佈）**：完成 Windows 11（D3D11/DirectComposition + SAC 獨立安裝）、macOS（Swift 6 / Metal / `NSGlassEffectView` / 四態品質徽章 / `DynamicRangePolicy`）與 Linux（GNOME Shell 46–50 Wayland 16-bit P3 PQ HDR + 獨立安裝）三平台原生殼與自動化發行管線。
2. **Phase 4（`v2.0` 規劃與演進中，`v2-dev`）**：將「固定照片牆核心」與「使用者／Coding Agent 可客製化 Widget 層」徹底解耦，導入對齊 macOS 風格之 Desktop Grid 與 macOS 原生共存模式（`native_coexistence`）。完整基線契約請見 **[docs/specs/v2-modular-widgets.md](specs/v2-modular-widgets.md)** 與 **[docs/development-workflow.md](development-workflow.md)**。
