# LuminaDesk — Windows 11 技術與建置指南

> **這份文件給開發者／自建者看**：記錄 Windows 11 原生殼的底層實作、獨立安裝／解除安裝、PawnIO 驗證與 v1.0 封裝發佈流程。  
> 使用體驗、優缺點與前置提醒請見 [docs/platform-windows.md](../../docs/platform-windows.md)。

驗證環境：**Windows 11 Pro 26H2 (Build 26300)**（開啟 Smart App Control）雙螢幕混搭（2560×1440 240Hz HDR + 1920×1080 60Hz SDR）。

---

## 技術亮點

- **Smart App Control 100% 相容**：不依賴未簽章的自編譯 `.exe`/`.dll`，全程透過 PSF 官方簽章 Python 3.12 呼叫微軟簽章系統 DLL（`d3d11.dll`、`dxgi.dll`、`dcomp.dll`、`d3dcompiler_47.dll`、`mfplat.dll`、`mfreadwrite.dll`、`nvml.dll`）。
- **獨立安裝路徑（與下載資料夾解耦）**：`scripts\install_windows.ps1` 會將執行檔與 `.venv` 部署至 `%LOCALAPPDATA%\LuminaDesk\app`，使用者設定獨立存放於 `%LOCALAPPDATA%\LuminaDesk\config`（升級與預設解除安裝皆自動保留），快取與日誌位於 `%LOCALAPPDATA%\LuminaDesk\cache`。安裝完成後可安全移動或刪除原始下載／解壓資料夾。
- **Win11 24H2 / 26H2 `Progman` Z-Order 保護**：每個螢幕視窗皆建立為 `Progman` 的 `WS_CHILD` 並設定 `WS_EX_TRANSPARENT`、`WM_NCHITTEST -> HTTRANSPARENT` 與 DirectComposition `topmost=False`，固定排列於 `SHELLDLL_DefView` 下方、`WorkerW` 上方，完整保留桌面圖示與右鍵選單。
- **零外部依賴影片播放**：直接透過微軟內建 `IMFSourceReader`（NV12 硬解）播放 `.MOV`/`.MP4`/`.M4V`；若系統有 `ffmpeg` 則自動優先採用以獲得 10-bit HLG/Dolby Vision HDR 色調映射。
- **CPU 溫度安全讀取（含 CPU 家族偵測與雜湊／簽章驗證）**：`scripts\setup_pawnio.ps1` 在下載前會先偵測 CPU 廠商與家族（目前內建 `assets/pawnio/AMDFamily17.bin` 支援 AMD Ryzen Family 17h / 19h / 1Ah，主力實測 Family 17h；Intel／ARM／其他 CPU 提前提示並安全略過），下載 `PawnIO_setup.exe` v2.2.0 後強制驗證固定 **SHA-256** 與 **Authenticode 數位簽章**（並驗證 `PawnIOLib.dll` 簽章與內建 `AMDFamily17.bin` 雜湊）才註冊 `LuminaDeskPawnIO` 系統感測工作。未安裝驅動時自動以 Windows 原生 `CallNtPowerInformation` 顯示 CPU 即時時脈（GHz）。

---

## 前置作業（iCloud for Windows）

- 在 **iCloud for Windows** 開啟 Photos 同步後，**請右鍵該 Photos 資料夾 → 勾選「永遠保留在此裝置上（Always keep on this device）」**，確保照片與影片都是實際下載好的本機檔案，而不是雲端佔位連結（Files On-Demand）。

---

## 一鍵安裝、啟動與解除安裝

### 1. 一般使用者（從下載資料夾安裝，安裝後可刪下載檔）

```powershell
# 自動檢查／透過 winget 安裝 PSF 官方簽章 Python 3.12、部署至 %LOCALAPPDATA%\LuminaDesk\app、
# 建立 .venv、初始化設定、建立開始功能表捷徑、註冊開機自啟並啟動
powershell -ExecutionPolicy Bypass -File .\scripts\install_windows.ps1
```

> 若下載的是 GitHub Release 發行包 `LuminaDesk-vX.Y.Z-windows.zip`，解壓後直接**雙擊 `Install-LuminaDesk.cmd`** 即可（若瀏覽器下載標記觸發 Windows SmartScreen 提示，點「其他資訊 → 仍要執行」或改用上方 PowerShell 一行指令即可；安裝腳本會自動對安裝目錄執行 `Unblock-File`）。

### 2. 開發者就地模式（保留於 `git clone` 目錄內開發）

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_windows.ps1 -InPlace -Dev -NoAutostart -NoShortcuts -NoLaunch
.\.venv\Scripts\python.exe -m pytest tests\test_core.py tests\test_windows_install.py -v
.\.venv\Scripts\python.exe scripts\verify_visual_win.py
```

### 3. 完整解除安裝

```powershell
# 停止背景程序、移除 HKCU\...\Run\LuminaDesk、開始功能表捷徑、選配 PawnIO 排程工作（管理員權限時）、
# 本機快取與獨立安裝目錄（預設保留 %LOCALAPPDATA%\LuminaDesk\config 設定；加 -Purge 一併移除）
powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\LuminaDesk\app\scripts\uninstall_windows.ps1"
```

---

## 常用腳本

| 腳本 | 用途 | 權限需求 |
| :--- | :--- | :---: |
| `scripts\install_windows.ps1` | 一鍵獨立安裝（PSF Python 3.12、`.venv`、設定初始化、開始功能表捷徑、開機自啟） | 一般使用者 |
| `scripts\uninstall_windows.ps1` | 完整解除安裝（移除自啟、捷徑、快取、獨立安裝與選配 PawnIO 排程；`-Purge` 連設定清除） | 一般使用者（移排程需管理員） |
| `scripts\start_luminadesk.ps1` | 啟動／重啟 LuminaDesk 背景常駐（支援 `-Windowed` / `-Console` / `-OpenSettings`） | 一般使用者 |
| `scripts\install_autostart.ps1` | 單獨開啟或關閉 `HKCU\...\Run\LuminaDesk` 開機自啟動（`-Uninstall` 關閉） | 一般使用者 |
| `scripts\setup_pawnio.ps1` | 安裝 WHQL 簽章 PawnIO 2.2.0（含 CPU 家族偵測、SHA-256 與 Authenticode 驗證；支援 `-CheckOnly` / `-Uninstall`） | 系統管理員（`-CheckOnly` 免管理員） |
| `scripts\pack_release_windows.ps1` | 產出 v1.0+ GitHub Release 精簡安裝包 `dist\LuminaDesk-<ver>-windows.zip` 與 `.sha256` | 一般使用者 |
| `scripts\verify_visual_win.py` | 端對端遙測、雙螢幕版面與 GPU Backbuffer 截圖自檢 | 一般使用者 |
| `scripts\record_demo_gif.py` | 使用公開示範圖庫錄製 GPU 動畫 GIF 與預覽圖 | 一般使用者 |

---

## GitHub Release 發佈方式與 v1.0 封裝路線評估

### 產出 Release 壓縮檔與 SHA-256

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\pack_release_windows.ps1 -Version v1.0.0
```

會於 `dist\`（已加入 `.gitignore`）輸出：
- `LuminaDesk-v1.0.0-windows.zip`（約 12 MB，僅含 Windows 執行檔、HLSL Shader、內嵌中英字型、示範圖、已簽章 `AMDFamily17.bin`、設定範本、授權與外層雙擊入口 `Install-LuminaDesk.cmd` / `Uninstall-LuminaDesk.cmd` / `README-QuickStart.txt`，**絕不含**本機 `settings.json`、`api_keys.json` 或 `.venv`）
- `LuminaDesk-v1.0.0-windows.zip.sha256`（與 Linux `sha256sum` 格式相容，可直接彙整進 `SHA256SUMS.txt`）

### v1.0 封裝路線評估（Portable ZIP vs 簽章 MSIX / `winget`）

| 方案 | Smart App Control 相容 | 成本與維護 | 評估結論 |
| :--- | :---: | :--- | :--- |
| **Portable Release ZIP + 官方簽章 Python 3.12（`pack_release_windows.ps1`）** | ✅ 100% 通過（無未簽章 `.exe`/`.dll`） | 零憑證成本、GitHub Actions 可自動驗證 | **v1.0 主力方案**：解壓雙擊 `Install-LuminaDesk.cmd` 即可安裝至 `%LOCALAPPDATA%\LuminaDesk\app`，安裝完即可刪除下載資料夾 |
| **未簽章打包 `.exe`（PyInstaller / Inno Setup / NSIS）** | ❌ 遭 SAC 直接封鎖（`0xc0e90002`） | — | **明確排除**：違反 SAC 合規紅線 |
| **簽章 MSIX / Microsoft Store** | ✅ 商店／Trusted Signing 簽章通過 | 需 Microsoft Store 帳號審核或 Azure Trusted Signing 付費憑證；且需配置 `runFullTrust` 與非虛擬化檔案存取以相容 `Progman` 桌面掛載與任意磁碟 iCloud 相片路徑 | **v1.x 未來擴充**：待 v1.0 穩定且具備正式簽章管道時再行評估 |
| **`winget` Community Manifest** | 視上游安裝包簽章而定 | 可在 v1.0 GitHub Release 與 `SHA256SUMS.txt` 正式發佈後提交 `winget-pkgs` | **v1.x 搭配 MSIX 或正式 Release 後評估** |

### 未來 CPU 溫度感測擴充評估

- 目前 `assets/pawnio/AMDFamily17.bin` 涵蓋 AMD Ryzen Family 17h / 19h / 1Ah（Zen 1–5）；Intel CPU（`IntelMSR.bin` 讀取 `IA32_THERM_STATUS` / `MSR_TEMPERATURE_TARGET`）可於 v1.1+ 在實機 Intel 環境驗證後納入，v1.0 維持所有非支援 CPU 零驅動自動顯示 CPU 即時時脈（GHz）。

---

## 已知平台行為（Windows 11 26H2）

- **底部系統工作列**：內建 `Acrylic` 毛玻璃在雙螢幕工作列皆可即時生效；`Clear` 全透明會被 Win11 26H2 XAML 工作列覆寫，若需完全透明建議搭配 Microsoft Store 官方簽章的 **TranslucentTB**。
- **使用者設定與執行日誌**：獨立安裝模式下設定位於 `%LOCALAPPDATA%\LuminaDesk\config\settings.json`，執行日誌位於 `%LOCALAPPDATA%\LuminaDesk\cache\luminadesk.log`（亦可在 Settings 視窗左下角直接點「Open Log」查看）。
