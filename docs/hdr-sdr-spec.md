# LuminaDesk HDR / SDR 色彩與亮度基準規範（Canonical Color Pipeline Spec）

> **用途**：本文件定義 LuminaDesk 在所有螢幕模式（HDR / SDR）與所有媒體類型（sRGB 照片、Display P3 照片、Apple HDR Gain Map 照片、SDR 影片、HLG / PQ HDR 影片）下的**唯一權威色彩與亮度基準**。  
> **強制原則**：任何程式修改、Shader 調整、影片濾鏡變更或跨平台移植（macOS / Linux）皆不得偏離本基準；所有關鍵不變量均由 `tests/test_core.py` 自動回歸測試把關。

---

## 1. 螢幕輸出模式與參考白校準（Per-Monitor Output Calibration）

每顆螢幕各自獨立偵測與建立渲染管線，**嚴禁**將主螢幕的 HDR 狀態套用到副螢幕。

| 項目 | Windows HDR 輸出 (`hdr_active = True`) | Windows SDR 輸出 (`hdr_active = False`) |
| :--- | :--- | :--- |
| **偵測 API** | `DISPLAYCONFIG_GET_ADVANCED_COLOR_INFO` (`type=9`, bit `0x2`) ＋ `IDXGIOutput6::GetDesc1()` (`G2084_NONE_P2020`) | 非 HDR 狀態或設定 `hdr_output = "off"` |
| **SwapChain 格式** | `DXGI_FORMAT_R16G16B16A16_FLOAT` (16-bit 浮點) | `DXGI_FORMAT_B8G8R8A8_UNORM` (8-bit 整數) |
| **SwapChain 色彩空間** | `DXGI_COLOR_SPACE_RGB_FULL_G10_NONE_P709` (線性 scRGB，`1.0 = 80 nits`) | `DXGI_COLOR_SPACE_RGB_FULL_G22_NONE_P709` (全範圍 sRGB `[0..1]`) |
| **SDR 參考白係數 (`sdr_white_scale`)** | `DisplayConfigGetDeviceInfo(GET_SDR_WHITE_LEVEL)` 取得該螢幕 `sdr_white_nits` → `sdr_white_scale = max(1.0, sdr_white_nits / 80.0)` | 固定 `1.0` |
| **HDR 高光餘裕 (`headroom`)** | `clamp((max_luminance_nits * 0.975) / max(80.0, sdr_white_nits), 1.25, 2.55)` | 固定 `1.0` |
| **背景 / Glass / HUD 輸出** | 全部在線性光計算後乘上 `sdr_white_scale`，使混搭 HDR + SDR 雙螢幕白點亮度一致 | 直接輸出 `[0..1]` sRGB |

### 跨平台參考對齊
- **macOS (`CAMetalLayer`, `rgba16Float`, `extendedLinearDisplayP3`)**：數值 `1.0` 原生即對應系統 SDR 參考白，無須乘 `sdr_white_nits / 80`，直接使用 `NSScreen.maximumExtendedDynamicRangeColorComponentValue` 作為 `headroom`。此外，原生卡片層（`NSImageView` / `AVPlayerLayer`）必須遵守逐螢幕 `DynamicRangePolicy`：在 SDR 螢幕（`!displayHDRActive`）、啟用 `sdr_compatibility_mode`、或播放 iCloud 720p 串流代理影片時一律設為 `.standard`（依 `CALayer.h`，非 `.standard` 會關閉系統 SDR tone mapping）；僅 HDR 螢幕上的完整原檔照片與完整原檔影片使用 `.high`（單卡）或 `.constrainedHigh`（多卡並存）。
- **Linux (Wayland `wp_color_management_v1`)**：依 compositor 回報之參考白亮度對齊；非 HDR compositor 走 SDR `sRGB` 管線。

---

## 2. 媒體 × 螢幕完整色彩轉換矩陣（6 × 2 Matrix）

所有卡片最終經由 `assets/shaders/luminadesk.hlsl` 的 `PSCard` 渲染：

| 媒體類型 | 解碼輸出格式（CPU / FFmpeg） | 在 **HDR 螢幕 (`hdr_mode=True`)** 的處理 | 在 **SDR 螢幕 (`hdr_mode=False`)** 的處理 | HUD `HDR` 徽章 |
| :--- | :--- | :--- | :--- | :--- |
| **1. sRGB 照片** | 8-bit full-range sRGB RGBA (`is_p3=False, has_gm=False`) | `srgb_to_linear(base) * dim * sdr_white_scale` | `dim >= 0.999` 直接原樣輸出 `base`；`dim < 0.999` 轉線性乘 `dim` 再 `linear_to_srgb` | **不顯示** |
| **2. Display P3 照片** | 8-bit Display P3 編碼 RGBA (`is_p3=True, has_gm=False`) | `p3_linear_to_scrgb(srgb_to_linear(base)) * dim * sdr_white_scale`（完整保留廣色域，不裁切負值分量） | `linear_to_srgb(saturate(p3_linear_to_scrgb(srgb_to_linear(base)) * dim))`（精確轉 BT.709 並安全夾限至 `[0..1]`） | **不顯示** |
| **3. Apple HDR Gain Map 照片（HEIC）** | Base 圖（P3 或 sRGB）＋ 8-bit Gain Map (`R8_UNORM`) (`has_gm=True`) | Base 轉線性 scRGB 後乘上 `1.0 + (headroom - 1.0) * srgb_to_linear(gm)`，再乘 `dim * sdr_white_scale` | **完全忽略 Gain Map**，僅依 Base 圖（P3→sRGB 或 sRGB）輸出 Apple 原生 SDR 基準層，零過曝 | **僅在 HDR 螢幕顯示** |
| **4. SDR 影片（BT.709 / sRGB）** | FFmpeg `swscale`（Lanczos + `accurate_rnd` + `full_chroma_int`）自動將 TV 範圍 `16–235` 展開為 full-range `0–255` sRGB RGBA (`is_p3=False`) | 同 sRGB 照片，精準對齊 `sdr_white_scale` | 同 sRGB 照片，零色偏、零灰階壓縮 | **不顯示** |
| **5. HDR 影片 — HLG (`arib-std-b67` / iPhone Dolby Vision 8.4)** | **SDR 還原模式 (`tonemap`)**：走 **§3 標準 HDR→SDR Tonemap 管線**輸出 full-range sRGB (`is_hdr=False, source_is_hdr=True`)<br>**Linux 原生 HDR 模式 (`auto` / `native`)**：`mpv --vo=gpu-next --gpu-api=vulkan --gpu-context=waylandvk --hwdec=auto-safe` 10-bit `p010` 硬解（含 Dolby Vision RPU） | **原生 HDR 模式**：經 `wp_color_manager_v1` 輸出 10-bit BT.2020 PQ（`--target-colorspace-hint=yes`, `ref=203 nits`, `--target-peak=round(sdr_white*headroom)`），線性光域循環暗化（`//!HOOK LINEAR`），與 16-bit HDR 照片亮度對齊<br>**SDR 還原模式 (`tonemap`)**：以精準 SDR 基準亮度 (`sdr_white_scale`) 呈現，無過曝 | 統一走 **§3 標準 HDR→SDR Tonemap 管線**，以校準後 full-range sRGB 呈現，對比、中間調與高光滾降與 `libplacebo(spline)` 基準一致 | **僅在 HDR 螢幕＋原生 HDR 模式顯示**（SDR 還原模式絕不顯示） |
| **6. HDR 影片 — PQ (`smpte2084` / HDR10)** | 同上（HDR 螢幕可走 Linux 原生 10-bit PQ 直出；SDR 螢幕或 `tonemap` 模式一律走 **§3 標準管線**） | 同上 | 同上 | **僅在 HDR 螢幕＋原生 HDR 模式顯示** |

### 精確 Display P3 (D65) → scRGB / BT.709 線性 3×3 矩陣
```hlsl
// assets/shaders/luminadesk.hlsl :: p3_linear_to_scrgb
R_709 =  1.2249401 * R_p3 - 0.2249402 * G_p3
G_709 = -0.0420569 * R_p3 + 1.0420571 * G_p3
B_709 = -0.0196376 * R_p3 - 0.0786361 * G_p3 + 1.0982736 * B_p3
```

---

## 3. 標準 HDR → SDR 影片還原管線（Single Source of Truth）

### 3.1 唯一實作入口（嚴禁重複定義）
- 定義位置：`core/color_spec.py`（由 `core/video_win.py` 與 `platforms/linux/core/video_linux.py` 共同匯入，嚴禁重複定義）
  - `HDR_TRANSFER_FUNCTIONS = ("arib-std-b67", "smpte2084")`
  - `HDR_TO_SDR_NPL = 130`
  - `HDR_TO_SDR_TONEMAP = "hable"`
  - `HDR_TO_SDR_DESAT = 0`
  - `HDR_TO_SDR_OUTPUT_TRC = "iec61966-2-1"`
  - `build_hdr_to_sdr_tonemap_vf(output_pix_fmt: str = "rgba") -> str`
- 共用呼叫點（確保靜態預覽圖與動態串流色調 100% 一致）：
  1. **Tier 1 零拷貝 GPU 管線**（`core/video_win.py :: D3D11ZeroCopyVideoPlayer` ＋ `assets/shaders/luminadesk.hlsl :: PSVideoCard`）：直接將硬體解碼之 10-bit `DXGI_FORMAT_P010` / 8-bit `DXGI_FORMAT_NV12` 紋理保留在顯存，於 GPU 32-bit 浮點 Shader 執行完全一致的 BT.2020 YUV→RGB → HLG/PQ EOTF → `÷130` → BT.2020→BT.709 → `Hable(desat=0, peak=10.0)` → sRGB 還原（±1 灰階數學對齊），搭配自適應 2×2 超取樣防鋸齒與精準 100ns PTS 單調時鐘（1080p60 / 4K60 皆為 0.0% 掉幀、~0.3% CPU）。
  2. **Tier 2 通用 FFmpeg 備援與 Boomerang**（`core/video_win.py :: AsyncVideoPlayer._build_ffmpeg_vf()`，`rgba`，搭配 6 幀 Ring Buffer 單調時鐘）。
  3. **靜態海報與背景抽色**（`core/photoframe_win.py :: extract_video_frame()`，`rgb24`）。

### 3.2 標準 FFmpeg Filter Chain
```text
zscale=t=linear:npl=130,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,zscale=t=iec61966-2-1:m=gbr:r=pc,format=<rgba|rgb24>
```

### 3.3 校準依據與實測基準值（Reference Anchors）
在 10-bit `yuv420p10le` (`tv` range `64–940`, `bt2020nc`, `bt2020`) 合成標準灰階色塊下，與業界參考實作 `libplacebo(tonemapping=spline, color_trc=iec61966-2-1, range=full)` 對比結果如下：

| 測試訊號 | 輸入參考點 | LuminaDesk 標準 (`npl=130, hable, desat=0, sRGB`) | `libplacebo(spline, sRGB)` 參考 | 舊版過曝錯誤 (`npl=203, mobius, bt709`) |
| :--- | :--- | :--- | :--- | :--- |
| **HLG (`arib-std-b67`)** | `[0.00, 0.38, 0.50, 0.75, 1.00]` | **`[0, 79, 106, 176, 248]`** | `[0, 77, 102, 174, 253]` | `[0, 109, 144, 216, 250]`（中間調過曝 +0.6 EV） |
| **PQ (`smpte2084`)** | `[0, 18, 100, 203, 1000 nits]` | **`[0, 66, 138, 176, 248]`** | `[0, 56, 117, 160, 254]` | `[0, 93, 184, 216, 250]`（嚴重過曝） |
| **SDR (`bt709`, 8-bit TV)** | `Y = [16, 64, 126, 180, 235]` | **`[0, 56, 128, 191, 255]`** | `[0, 56, 128, 191, 255]` | — |

真實 iPhone HLG 實拍片（聖伯多祿大殿金色穹頂、戶外晴天廣場、陰天戶外演唱會）三組實測中，本標準輸出與 `libplacebo(spline, sRGB)` 的平均亮度誤差 **< 3 個 sRGB 灰階**、高光裁切（`>245`）皆 **≤ 0.2%**，且不依賴 Vulkan 初始化延遲，串流效能達 **105+ FPS**。

### 3.4 明確禁止的反模式（Anti-Patterns — Never Reintroduce）
1. **禁止將 HLG/PQ 輸出轉移函數設為 `t=bt709`**：BT.709 相機 OETF（toe 斜率 4.5x）是給暗房 BT.1886 電視使用，直接送到 Windows sRGB 桌面會使暗部與中間調整體抬升泛白。輸出端**必須**使用 `t=iec61966-2-1`（sRGB）＋ `m=gbr:r=pc`（全範圍 `0–255`）。
2. **禁止在 `zscale` + `tonemap=mobius` 組合中使用 `npl=203`**：`mobius` 在轉折點以下為 1:1 線性，會將 HLG 0.50 中間調推升至 `144`（過曝泛白）。
3. **禁止在 `tonemap=hable` 啟用 `desat > 0`**：`desat=2` 會將金色/暖色高光漂白為死白（實測 `>245` 過曝面積暴增至 9.4%）。
4. **禁止在 YUV 4:2:0 空間裁切奇數寬高**：奇數尺寸必須先以偶數縮放裁切、轉為 4:4:4 `rgba` 後，再進行最終奇數 `crop`，避免 Raw RGBA 幀位元組步距錯位產生斜向撕裂。
5. **禁止靜態抽幀與動態串流分頭硬編碼濾鏡字串**：兩處必須共同呼叫 `video_win.build_hdr_to_sdr_tonemap_vf()`。

---

## 4. 亮度衰減與視覺一致性規則（Perceptual Dimming Parity）

- 未選中卡片微暗（`dim_factor = 0.91`）與一般影片循環結尾 0.5s 淡出緩衝（`dim_factor: 1.0 → 0.28 → 1.0`）：
  - 在 HDR 與 SDR 螢幕上**皆於線性光域乘上 `dim_factor`**（`PSCard` 於 SDR 分支當 `dim_factor < 0.999` 時先 `srgb_to_linear`、乘 `dim_factor`、再 `linear_to_srgb`），確保兩顆螢幕的視覺暗化深度完全對等。
  - 當 `dim_factor >= 0.999` 且為 sRGB 內容時，SDR 分支直接輸出 `base_srgb`（零量化誤差）。

---

## 5. `HDR` 徽章顯示契約（Output-Aware Badge Contract）

HUD 左側 Photo Info Card 右上角的 `HDR` 標示**必須且僅能**在以下條件成立時顯示（`core/hud_canvas.py` / `hudPainter.js`）：

1. **必要前提**：`photo_display_hdr == True`（焦點卡片所在的實體螢幕確實以 HDR 模式輸出）
2. **並滿足以下任一真實 HDR 輸出路徑**：
   - **Apple HDR Gain Map 照片**：`kind == "photo"` 且 `item["is_hdr"] == True` 且 `bool(item.get("gainmap_path"))`（確實載入有效 Gain Map 並於 GPU 展開高光）。
   - **原生 HDR 影片直出（Linux Wayland `wp_color_manager_v1` 10-bit PQ）**：`kind == "video"` 且 `item.get("source_is_hdr") == True` 且 `item.get("native_hdr_video") == True`（確實以原生 10-bit PQ / BT.2020 輸出至 HDR 螢幕，而非 SDR tonemap 還原）。

> **嚴格防誤標不變量**：經由 §3 SDR Tonemap 還原的影片（`native_hdr_video` 為 `False` 或未設定）、SDR 影片、以及任何顯示於 SDR 螢幕（`photo_display_hdr == False`）的卡片，**絕不可**顯示 `HDR` 徽章。

---

## 6. 自動化回歸測試守門（Regression Gate）

`tests/test_core.py` 強制驗證以下項目（`pytest tests/test_core.py -v`）：
- `test_hdr_sdr_white_calibration_and_example_config`：驗證 `DISPLAY1` `SDRWhiteLevel` 校準範圍。
- `test_output_aware_hdr_badge_only_on_hdr_display`：驗證 `HDR` 徽章僅在 HDR 螢幕 + HDR Gain Map 照片出現，SDR 螢幕與 SDR 還原影片絕不誤標。
- `test_hdr_video_sdr_tonemap_baseline_and_parity`：
  1. 驗證 `video_win` 與 `photoframe_win` 共用唯一標準 `build_hdr_to_sdr_tonemap_vf()`（`npl=130`, `hable`, `desat=0`, `t=iec61966-2-1`, `m=gbr:r=pc`）。
  2. 以合成 10-bit HLG、10-bit PQ 與 8-bit SDR BT.709 標準色塊實測 FFmpeg 輸出，驗證黑位（`0`）、中間調（HLG `0.50` 落在 `[96..118]`、絕不過曝至 `>130`）、漫反射白（HLG `0.75` 與 PQ `203 nits` 落在 `[165..200]`、絕不裁切死白）與峰值高光（`240..255`）。
  3. 驗證 `PSCard` HLSL Shader 通過 `d3dcompiler_47.dll` 編譯且維持線性暗化一致性。
