# LuminaDesk

<p align="center">
  <strong>跨平台 Apple Liquid Glass 透明玻璃質感 × 原生 HDR 動態照片牆 × 系統即時監控桌面引擎</strong><br>
  Windows 11（已完整實作並驗證）｜ macOS（架構規劃中）｜ Linux（架構規劃中）
</p>

<p align="center">
  <img src="assets/demo/demo.gif" alt="LuminaDesk Apple Liquid Glass Demo" width="900">
</p>

---

## ✨ 核心特色

- **Apple Liquid Glass 光學玻璃材質**：GPU 即時渲染 Dual-Kawase 毛玻璃模糊、Snell 定律邊緣折射與微色散、Fresnel 頂部高光、游標追蹤流光反光，以及依背景明暗自動微調的 **WCAG AA 對比度保護**（支援 `Balanced Regular` / `Clear Luminous` / `Frosted High-Contrast` 三種風格）。
- **原生 16-bit scRGB HDR 與混搭螢幕亮度校準**：
  - 主動偵測每顆螢幕的 HDR 狀態、EDID 峰值亮度與 Windows「SDR 內容亮度滑桿（`DISPLAYCONFIG_SDR_WHITE_LEVEL`）」，將 HDR 螢幕的 SDR 基準白精準對齊 Windows 桌面亮度，不再偏暗；同時完整保留 iPhone HEIC **Display P3 廣色域與 Apple HDR Gain Map** 高光動態範圍。
  - 副螢幕為 SDR 時獨立使用 8-bit sRGB SwapChain，雙螢幕混搭零色差、零壓暗。
- **雙螢幕獨立顯示（支援無留白全幅純照片）**：
  - 每顆螢幕可獨立設定為 **`HUD + 照片拼貼`**、**`純照片滿版（無監控、無留白）`** 或 **`關閉`**，並支援雙螢幕獨立抽組或同步同一組。
  - 1–5 張動態雜誌感拼貼演算法，搭配 240Hz 彈簧物理微縮放／上浮動效與線性光空間轉場。
  - **跨螢幕焦點連動**：點擊任一螢幕上的照片，焦點高光會即時切換至該張照片並在主螢幕 Photo 卡片顯示拍攝時間、地點與相機參數；按下 `Next Photo` 同步切換所有螢幕。
- **零外部依賴動態影片播放（`.MOV` / `.MP4` / `.M4V`）**：
  - 內建微軟官方簽章 **Windows Media Foundation (`IMFSourceReader`)** 硬體解碼管線，無需安裝 `ffmpeg` 或 `mpv` 即可直接抽播動態影片（若系統已安裝 `ffmpeg`，則自動升級啟用 10-bit HLG/Dolby Vision HDR 色調映射）。
- **完整保留原生桌面互動**：
  - 嚴格鎖定 Windows 11 `Progman` Z-Order（`SHELLDLL_DefView` 置頂於圖示層、`LuminaDeskHost` 設為 `WS_EX_TRANSPARENT` 與 DirectComposition `topmost=False`），桌面圖示、框選與原生右鍵選單 100% 正常運作；全螢幕應用程式遮蔽螢幕或鎖屏時自動暫停渲染省電。
- **100% 官方簽章元件（通過 Windows 11 Smart App Control）**：
  - 全程採用官方簽章 Python 3.12 + 微軟內建 D3D11 / DXGI / DirectComposition / HLSL / Media Foundation + NVIDIA NVML + 微軟 WHQL 簽章 **PawnIO**（讀取 AMD Ryzen 真實 `Tctl` 溫度，無 12 小時限制、不使用被反作弊封鎖的 `WinRing0`）。
- **原生深色狀態列設定介面（即時熱重載）**：
  - 系統匣雙擊或右鍵 → `Settings...` 即可即時切換雙螢幕模式、照片資料夾、影片機率、玻璃風格、HDR 輸出、工作列 `Acrylic` 樣式與開機自啟動，無需重啟。

---

## 🖼️ 實機畫面預覽

### 主螢幕：Apple Liquid Glass HUD + 雜誌拼貼
<p align="center">
  <img src="assets/demo/preview_primary.png" alt="LuminaDesk Primary Monitor Preview" width="880">
</p>

### 副螢幕：純照片滿版模式（零監控、零留白）
<p align="center">
  <img src="assets/demo/preview_secondary.png" alt="LuminaDesk Secondary Monitor Gallery Only Preview" width="820">
</p>

### 原生深色設定介面（支援高 DPI 捲動與即時熱套用）
<p align="center">
  <img src="assets/demo/preview_settings.png" alt="LuminaDesk Dark Settings UI" width="640">
</p>

---

## 🌐 三平台支援藍圖（Windows / macOS / Linux）

LuminaDesk 採用 **「共用演算法核心 + 各平台原生 GPU 渲染殼」** 架構，完整技術設計請見 [docs/architecture.md](docs/architecture.md)。

| 平台 | 狀態 | 原生渲染技術棧 | 平台文件 |
| :--- | :---: | :--- | :--- |
| **Windows 11 (24H2 / 26H2+)** | ✅ **已完成** | Direct3D 11 (`scRGB 16F`) + DirectComposition + HLSL + Media Foundation + PawnIO + WinRT SMTC | [platforms/windows/README.md](platforms/windows/README.md) |
| **macOS 15+ (Apple Silicon)** | 🚧 **規劃中** | Swift 6 + AppKit (`desktopWindow`) + Metal (`CAMetalLayer` EDR 16F) + CoreImage + AVPlayer + IOReport | [platforms/macos/README.md](platforms/macos/README.md) |
| **Linux (Wayland / X11)** | 🚧 **規劃中** | GTK4 / Layer-Shell + OpenGL/Vulkan Shader + `sysfs` / NVML + MPRIS | [platforms/linux/README.md](platforms/linux/README.md) |

---

## 🚀 快速開始（Windows 11）

### 1. 環境需求
- **Windows 11**（建議 24H2 / 26H2 以上）
- **官方 Python 3.12**（[python.org](https://www.python.org/downloads/)，建議使用官方安裝版以相容 Smart App Control）

### 2. 下載與建立虛擬環境
```powershell
git clone https://github.com/hank1224/LuminaDesk.git
cd LuminaDesk

py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 3. 立即啟動（內建公開展示照片，開箱即用！）
首次執行時若尚未建立 `config/settings.json`，系統會自動從 `config/settings.example.json` 初始化並使用內建的 `assets/demo/photos` 啟動：
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\start_luminadesk.ps1
```
啟動後點擊右下角系統匣的 **LuminaDesk 圖示**（雙擊或右鍵 → `Settings...`），即可將「相片資料夾」改為你自己的照片／iCloud 資料夾並調整雙螢幕配置！

### 4. 開機自動啟動（可選）
可在 `Settings...` 內直接勾選「開機登入 Windows 時自動啟動」，或執行：
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_autostart.ps1
```

### 5. AMD Ryzen 真實 CPU 溫度（微軟 WHQL 簽章 PawnIO，可選）
未安裝驅動時，CPU 卡片會自動無縫顯示零驅動即時時脈（`Clock X.XX GHz`）。若使用 AMD Ryzen（Family 17h/19h）並希望 24/7 顯示真實 `Tctl` 溫度，請以**系統管理員 PowerShell** 執行一次：
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\setup_pawnio_and_cleanup.ps1 -SkipUninstall
```

### 6. 台灣天氣與空氣品質 API Key（可選）
未設定 API Key 時會自動使用免金鑰的 **Open-Meteo** 全球氣象資料。若需串接台灣中央氣象署（CWA）與環境部（MOENV）即時測站與 PM2.5／AQI，請複製範本並填入你自己的金鑰（`config/api_keys.json` 已列入 `.gitignore`，絕不會被提交）：
```powershell
Copy-Item .\config\api_keys.example.json .\config\api_keys.json
```

---

## 📁 專案目錄結構

```text
LuminaDesk/
├── core/                        # 核心演算法、Windows D3D11/DirectComposition GPU 殼、設定介面與感測器
├── platforms/
│   ├── windows/                 # Windows 11 平台指南與建置細節
│   ├── macos/                   # macOS Metal EDR / Swift 6 移植規格
│   └── linux/                   # Linux Wayland / X11 移植規格
├── assets/
│   ├── fonts/                   # 內建排版字型（Metropolis / Carlito / YuPearl / League Spartan）
│   ├── shaders/                 # luminadesk.hlsl（Dual-Kawase + Apple Liquid Glass + scRGB HDR）
│   ├── pawnio/                  # 官方簽章 PawnIO AMDFamily17 模組與授權
│   └── demo/                    # 公開展示照片、Demo GIF 與介面截圖
├── config/
│   ├── settings.example.json    # 公開預設範本（不含個人路徑與住家座標）
│   └── api_keys.example.json    # 空白 API Key 範本
├── docs/
│   └── architecture.md          # 三平台共享契約與渲染管線說明
├── scripts/                     # 啟動、開機自啟動、PawnIO 安裝、視覺驗證與 Demo 錄製腳本
└── tests/                       # pytest 自動化單元測試
```

---

## 🔒 隱私與資安說明

- **零外部上傳**：照片、影片、系統監控與音樂資訊全程於本機處理（反地理編碼與氣象僅依設定查詢公開 API）。
- **金鑰與個資隔離**：`config/api_keys.json` 與 `config/settings.json` 預設由 `.gitignore` 嚴格忽略，避免個人 API Key、照片資料夾路徑與精確座標外洩。
- **反作弊相容**：絕不使用老舊且不安全的 `WinRing0` 驅動，完全相容 Riot Vanguard、EAC 等反作弊系統。

---

## 📄 授權條款

本專案採用 [MIT License](LICENSE) 釋出。`assets/pawnio/` 內之簽章模組依其附帶之 `COPYING` 授權條款分發。
