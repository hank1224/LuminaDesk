# LuminaDesk — Windows 11 平台指南

Windows 11 版本已完成實作並於 **Windows 11 Pro 26H2 (Build 26300)** 雙螢幕混搭環境（主螢幕 2560×1440 240Hz HDR + 副螢幕 1920×1080 60Hz SDR）實機驗證。

## 技術亮點

- **Smart App Control 100% 相容**：不依賴未簽章的自編譯 `.exe`/`.dll`，全程透過 PSF 官方簽章 Python 3.12 呼叫微軟簽章系統 DLL（`d3d11.dll`、`dxgi.dll`、`dcomp.dll`、`d3dcompiler_47.dll`、`mfplat.dll`、`mfreadwrite.dll`、`nvml.dll`）。
- **Win11 24H2 / 26H2 `Progman` Z-Order 保護**：每個螢幕視窗皆建立為 `Progman` 的 `WS_CHILD` 並設定 `WS_EX_TRANSPARENT`、`WM_NCHITTEST -> HTTRANSPARENT` 與 DirectComposition `topmost=False`，固定排列於 `SHELLDLL_DefView` 下方、`WorkerW` 上方，完整保留桌面圖示與右鍵選單。
- **零外部依賴影片播放**：直接透過微軟內建 `IMFSourceReader`（NV12 硬解）播放 `.MOV`/`.MP4`/`.M4V`；若系統有 `ffmpeg` 則自動優先採用以獲得 10-bit HLG/Dolby Vision HDR 色調映射。
- **CPU 溫度安全讀取**：優先讀取微軟 WHQL 簽章 **PawnIO** 橋接（`assets/pawnio/AMDFamily17.bin`，免 UAC、無 12 小時限制、不觸發 Riot Vanguard），未安裝驅動時自動以 Windows 原生 `CallNtPowerInformation` 顯示 CPU 即時時脈（GHz）。

## 常用腳本

| 腳本 | 用途 | 權限需求 |
| :--- | :--- | :---: |
| `scripts\start_luminadesk.ps1` | 啟動／重啟 LuminaDesk 背景常駐 | 一般使用者 |
| `scripts\install_autostart.ps1` | 寫入 `HKCU\...\Run\LuminaDesk` 開機自啟動 | 一般使用者 |
| `scripts\setup_pawnio_and_cleanup.ps1` | 安裝 WHQL 簽章 PawnIO 並註冊靜默系統感測器工作 | 系統管理員（僅需一次） |
| `scripts\verify_visual_win.py` | 端對端遙測、雙螢幕版面與 GPU Backbuffer 截圖自檢 | 一般使用者 |
| `scripts\record_demo_gif.py` | 使用公開示範圖庫錄製 GPU 動畫 GIF 與預覽圖 | 一般使用者 |

## 已知平台行為（Windows 11 26H2）

- **底部系統工作列**：內建 `Acrylic` 毛玻璃在雙螢幕工作列皆可即時生效；`Clear` 全透明會被 Win11 26H2 XAML 工作列覆寫，若需完全透明建議搭配 Microsoft Store 官方簽章的 **TranslucentTB**。
- **執行日誌**：位於 `%LOCALAPPDATA%\LuminaDesk\cache\luminadesk.log`（亦可在 Settings 視窗左下角直接點「開啟執行日誌」查看）。
