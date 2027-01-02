<h1 align="center">LuminaDesk</h1>

<p align="center">
  讓相簿裡那些平凡又珍貴的瞬間，安靜地回到你的辦公桌上<br>
  像一顆顆發光的金色記憶球，在工作空檔突然提醒你：原來生活裡有這麼多值得回味的畫面
</p>

<p align="center">
  <strong>「將你的 iCloud 高清原彩照片與影片，原生搬上 Windows / macOS / Linux 電腦桌面牆」</strong>
</p>

<p align="center">
  <img src="assets/demo/demo.gif" alt="LuminaDesk 動態環境色與 Liquid Glass 展示" width="840">
</p>

## 💡 為什麼做 LuminaDesk？

相簿裡最常讓人微笑的，往往不是刻意修過的風景大片——而是某個轉角的陽光、一場朋友的聚會、一張記下當時心情的收據、一段嘻笑的短片，或是一首捨不得刪的演唱會錄影。

但它們大多永遠躺在手機深處。我們試過所有現成方案，卻卡在三個最痛的現實：

1. **Google Photos 既沒有桌面桌布 API，也給不了真正無損的原生播放**  
   雲端相簿沒有提供把相簿直接變成電腦桌布的能力；就算開啟「原始畫質」備份，跨平台瀏覽與串流播放仍會經過雲端轉檔或重新編碼，無法像本機原生相片一樣保留原始畫質、廣色域與 Apple HDR 高光層次。
2. **macOS / Windows / Linux 內建桌布只會「單張輪播」，比例不合就暴力裁切或留黑邊**  
   系統內建永遠只顯示一張圖。直拍照片、正方形紀錄、超寬全景放進 16:9 / 16:10 螢幕，不是切掉半張主體，就是塞滿死板黑框，完全無法同時把不同比例的日常拼成一面自然的畫面牆。
3. **內建桌布不能播放影片，那些「會動的記憶」從此不見天日**  
   朋友大笑的幾秒短片、Live Photo、演唱會的長片錄影——它們同樣是生活的一部分，卻被所有作業系統的桌布機制拒之門外。

LuminaDesk 就是為了解決這三件事而生：**不強迫你挑選「夠好看的桌布」，而是把你真實的生活片段（照片＋影片、直拍＋橫拍、HDR＋SDR）以原生畫質、零硬裁切、不打擾工作的方式，優雅地鋪滿你的桌面。**

---

## ✨ 你會在桌面上感受到的細節

- **隨手混搭 1–6 張照片，絕不硬裁切**：不管直拍、橫拍、正方形還是影片，都會自動排成舒服的雜誌版面（預設每 **10 分鐘** 換一批，張數比例與間隔都能自己調）。
- **跟著照片變色的柔和背景**：每換一組新照片，桌面背景與卡片色調就會自然跟著轉換成調和的顏色，同時自動維持文字清晰好讀。
- **鮮活的原彩畫質與動態短片**：保留手機原本明亮立體的高光層次；短片會像動態相片一樣安靜循環播放，有聲長片也能隨時開啟聲音。雙螢幕同時最多只播 1 部影片，不怕聲音打架。
- **通透的玻璃質感，完全不擋你工作**：桌面圖示、拖曳框選、右鍵選單全都跟平常一樣；開全螢幕程式、看影片或鎖定電腦時會自動暫停省電。
- **雙螢幕各司其職，點一下就能回顧細節**：主螢幕放時鐘、天氣、音樂與電腦狀態，副螢幕可以完全淨空鋪滿照片。看到某張有感覺的瞬間，點一下就能知道是哪一天、在哪裡、用哪支手機拍的。

---

## 🖼️ 實機畫面一覽

### 雙螢幕並列展示

<p align="center">
  <img src="assets/demo/preview_primary.png" alt="LuminaDesk 主螢幕（HUD＋照片牆）" width="49%">
  <img src="assets/demo/preview_secondary.png" alt="LuminaDesk 副螢幕（純照片滿版牆）" width="49%">
</p>
<p align="center">
  <sub>左：主螢幕（儀表板＋照片牆） ｜ 右：副螢幕（純照片滿版牆）</sub>
</p>

### 深色設定介面（免重啟即時套用）

<p align="center">
  <img src="assets/demo/preview_settings.png" alt="Windows 11 設定視窗" height="420">&nbsp;&nbsp;<img src="assets/demo/preview_settings_macos.png" alt="macOS 設定視窗" height="420">
</p>
<p align="center">
  <sub>左：Windows 11 設定視窗 ｜ 右：macOS 設定視窗</sub>
</p>

---

## 🤖 安裝方式：直接交給你的 AI Agent 完成

本專案採用**人機分層文件設計**——你不需要自己記指令、處理環境或查路徑。  
打開你慣用的 AI 助手（**Antigravity / Claude Code / Cursor / Codex**），直接貼上這句話即可：

> **請幫我安裝並設定 `https://github.com/hank1224/LuminaDesk`，依照 [`AGENTS.md`](AGENTS.md)**  
> **判斷我的作業系統（Windows 11、macOS 或 Linux），完成環境建置、相片來源綁定與驗證後啟動。**

> [!IMPORTANT]
> **Windows / Linux 前置條件**：本軟體的最佳體驗環境為 **iCloud 相片庫已全數離線下載至本機**（開啟高效率格式＋「永遠保留在此裝置上」）。詳細圖文設定請見 [Windows 平台說明](docs/platform-windows.md#icloud-for-windows-設定圖文教學) 與 [Linux 雙系統說明](docs/platform-linux.md#雙系統讀取-windows-icloud-ntfs-相片庫必要前置)；macOS 透過系統 PhotoKit 原生直讀，無須此步驟。

<details>
<summary>🔧 想自己手動安裝？（展開查看 Windows 11 / macOS / Linux 快速指令）</summary>

#### Windows 11
- **Release 發行包（推薦一般使用者）**：前往 [GitHub Releases](https://github.com/hank1224/LuminaDesk/releases) 下載 `LuminaDesk-vX.Y.Z-windows.zip` 解壓後，雙擊 **`Install-LuminaDesk.cmd`**（自動檢查／安裝官方簽章 Python 3.12 並獨立安裝至 `%LOCALAPPDATA%\LuminaDesk\app`，完成後可安全刪除下載資料夾）。
- **原始碼安裝**：
```powershell
git clone https://github.com/hank1224/LuminaDesk.git
cd LuminaDesk
powershell -ExecutionPolicy Bypass -File .\scripts\install_windows.ps1
```
雙擊右下角系統匣 LuminaDesk 圖示（或開始功能表 `LuminaDesk Settings`），將「Photo Folder」指向已離線下載完成的 iCloud Photos 資料夾即可（詳細設定圖文見 [docs/platform-windows.md](docs/platform-windows.md#icloud-for-windows-設定圖文教學)）。

#### macOS（Apple Silicon，僅需 Command Line Tools、免裝完整 Xcode）
- **Release 發行包（推薦一般使用者）**：前往 [GitHub Releases](https://github.com/hank1224/LuminaDesk/releases) 下載 `LuminaDesk-vX.Y.Z-macos-arm64.dmg`，拖曳 `LuminaDesk.app` 至 `Applications`（若首次開啟遇 Gatekeeper 提示，在終端機執行一次 `xattr -cr /Applications/LuminaDesk.app`）。
- **原始碼建置**：
```bash
git clone https://github.com/hank1224/LuminaDesk.git
cd LuminaDesk
bash platforms/macos/scripts/verify_macos.sh
open platforms/macos/build/LuminaDesk.app
```
首次啟動時點擊允許「照片」存取即可直讀 iCloud 照片圖庫（也可加 `--demo` 先用內建示範圖體驗）。

#### Linux（Ubuntu 24.04 / 26.04 · GNOME Shell 46–50 Wayland）
- **Release 發行包（推薦一般使用者）**：前往 [GitHub Releases](https://github.com/hank1224/LuminaDesk/releases) 下載 `LuminaDesk-vX.Y.Z-linux-gnome.tar.gz`，解壓後執行 `./install.sh && bash ~/.local/share/luminadesk/platforms/linux/scripts/start_linux.sh`（免 `git`，裝完可刪除下載資料夾）。
- **原始碼安裝**：
```bash
git clone https://github.com/hank1224/LuminaDesk.git
cd LuminaDesk
bash platforms/linux/scripts/install_linux.sh
bash platforms/linux/scripts/start_linux.sh
```
點擊 GNOME 頂部狀態列的 LuminaDesk 圖示即可開啟原生深色 GTK4 設定視窗，自由配置多螢幕模式、相片來源與液態玻璃風格；若採雙系統唯讀掛載 Windows NTFS iCloud 相片庫，請先於 Windows 端完成離線下載前置（見 [docs/platform-linux.md](docs/platform-linux.md#雙系統讀取-windows-icloud-ntfs-相片庫必要前置)）。

</details>

---

## 🌐 三平台狀態與對照

LuminaDesk 採用 **「演算法與契約共核 ＋ 各平台原生 GPU 渲染殼」** 設計。點進 **使用體驗與取捨** 可了解各系統的優缺點與前置提醒；點進 **技術與建置指南** 則提供開發與指令細節：

| 平台 | 狀態 | 使用體驗與取捨 | 技術與建置指南 |
| :--- | :---: | :---: | :---: |
| **Windows 11**（24H2 / 26H2+） | ✅&nbsp;**已完成** | [查看說明](docs/platform-windows.md) | [建置指南](platforms/windows/README.md) |
| **macOS 14+ / 26+**（Apple Silicon） | ✅&nbsp;**已完成** | [查看說明](docs/platform-macos.md) | [建置指南](platforms/macos/README.md) |
| **Linux**（GNOME Wayland HDR） | ✅&nbsp;**已完成** | [查看說明](docs/platform-linux.md) | [建置指南](platforms/linux/README.md) |

---

## 📚 分層文件導覽

- 👤 **使用者指南**：[README.md](README.md)（本頁）— 產品理念、痛點、安裝與三平台對照。
- 🤖 **AI Agent 手冊**：[AGENTS.md](AGENTS.md) — Windows 11 / macOS / Linux 自動化建置、安全紅線、驗證與排錯。
- ⚖️ **平台特性與取捨**：[docs/platform-windows.md](docs/platform-windows.md) · [docs/platform-macos.md](docs/platform-macos.md) · [docs/platform-linux.md](docs/platform-linux.md)
- 🏗️ **開發者架構文件**：[docs/architecture.md](docs/architecture.md) — 三平台共享 JSON 契約、HDR 校準與渲染管線。
- 🎨 **HDR / SDR 色彩規範**：[docs/hdr-sdr-spec.md](docs/hdr-sdr-spec.md) — 跨平台色調映射與 `HDR` 徽章顯示基準。
- 🧩 **v2.0 模組化規格基線（`v2-dev`）**：[docs/specs/v2-modular-widgets.md](docs/specs/v2-modular-widgets.md) · [開發流程](docs/development-workflow.md) — Desktop Grid、可客製化 Widget 與 macOS 雙模式規範。

---

## 🔒 隱私與安心承諾

- **照片完全留在你的裝置**：直接讀取本機同步資料夾（Windows / Linux，支援唯讀 NTFS 掛載）或透過系統 PhotoKit 讀取（macOS），絕不上傳任何私人照片、影片或定位資訊。
- **乾淨安全、不碰高風險驅動**：
  - Windows 全程使用 PSF 官方簽章 Python、微軟簽章 DLL 與 WHQL 簽章 PawnIO，通過 Smart App Control，絕不使用會衝突反作弊的 `WinRing0`。
  - macOS 全程免 `sudo`、免裝背景常駐 daemon 或第三方監控套件。
  - Linux 僅使用發行版官方套件與 `systemd --user` 使用者服務，免裝高風險核心驅動，雙系統相片槽全程以唯讀模式掛載。
- **金鑰與個人設定隔離**：`config/settings.json` 與 `config/api_keys.json` 皆預設排除於版本控制之外。

---

## 📄 授權條款

採用 [MIT License](LICENSE) 開源釋出；隨附之第三方字型與選配模組授權請見 [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)。
