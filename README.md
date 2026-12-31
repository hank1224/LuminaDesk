# LuminaDesk

<p align="center">
  <strong>把你 iPhone 隨手拍的 iCloud 相簿，變成會呼吸的電腦桌面照片牆</strong><br>
  Apple Liquid Glass 透明玻璃質感 × 隨照片動態變換環境色 × 原生 HDR 高光 × 多螢幕獨立展示
</p>

<p align="center">
  <img src="assets/demo/demo.gif" alt="LuminaDesk 紅・藍・綠三組動態環境色與 Apple Liquid Glass 展示" width="900">
</p>
<p align="center">
  <sub>▲ 實機 GPU 錄製：切換不同色系照片時（紅 → 藍 → 綠），桌面環境漸層、玻璃反光與主題強調色會依照片色彩即時流動調和</sub>
</p>

---

## 💡 為什麼做 LuminaDesk？

我們每天用 iPhone 隨手拍下旅行、日常、美食與風景，卻大多只躺在手機相簿裡很少回顧。  
只要在電腦開啟 **iCloud Photos 同步**，LuminaDesk 就會把你手機拍下的照片與影片直接變成**活在桌布層的動態雜誌照片牆**——這也是目前 **Google Photos** 與 **macOS 內建桌布** 都還做不到的體驗：

| 體驗比較 | LuminaDesk | macOS 內建桌布 | Google Photos |
| :--- | :---: | :---: | :---: |
| **直拍＋橫拍智慧 1–5 張雜誌拼貼（絕不硬裁切）** | ✅ 完整保留構圖 | ❌ 單張滿版易裁切 | ❌ 無原生桌布引擎 |
| **依照片自動運算動態環境漸層（紅 / 藍 / 綠即時跟色）** | ✅ 32-bit GPU 即時漸層 | ❌ 單純黑邊或靜態 | ❌ 無 |
| **iCloud 相簿同步直讀 + 原生 Apple HDR Gain Map 高光** | ✅ 完整保留 HDR 與廣色域 | ⚠️ 單張靜態為主 | ❌ 雲端壓縮、非本機桌布 |
| **點擊任一照片查看拍攝日期、地點與 iPhone 相機參數** | ✅ 跨螢幕點擊焦點連動 | ❌ 無法互動 | ❌ 需開瀏覽器 |
| **雙螢幕獨立配置（主螢幕資訊牆＋副螢幕純照片零留白）** | ✅ 各自獨立或同步切換 | ⚠️ 僅基礎單圖設定 | ❌ 無 |
| **動態抽播手機 `.MOV` / `.MP4` 影片 + 系統即時儀表板** | ✅ 零外部依賴原生硬解 | ❌ 桌布無法混播相簿影片 | ❌ 無 |

---

## ✨ 你會在桌面上感受到的細節

- **隨照片呼吸的動態背景色**：GPU 即時從每組照片抽取出多點調和色，當照片從**京都紅楓**切到**瑞士雪夜藍**再切到**阿里山森綠**，整片桌面背景、毛玻璃色調與卡片重點色都會在線性光空間中如液體般平順過渡。
- **Apple Liquid Glass 透明玻璃介面**：Dual-Kawase 毛玻璃、邊緣光學折射高光、跟隨游標流動的邊框反光，以及自動確保文字清晰的 WCAG AA 對比保護（可在設定切換 `Balanced Regular` / `Clear Luminous` / `Frosted`）。
- **HDR 與 SDR 混搭雙螢幕亮度一致**：自動讀取 Windows HDR 螢幕的 SDR 亮度滑桿（`SDRWhiteLevel`）精準校準，HDR 主螢幕不再偏暗，同時保留 iPhone HDR 照片的通透高光。
- **完全不干擾日常操作**：桌面圖示、框選拖曳、原生右鍵選單 100% 保留；當你開全螢幕遊戲、看影片或鎖定電腦時自動暫停渲染省電。
- **系統匣即時設定**：右下角雙擊或右鍵圖示即可調整雙螢幕模式、換圖頻率、玻璃質感、影片機率、底部工作列毛玻璃與開機自動啟動，按一下立即熱套用。

---

## 🖼️ 實機畫面一覽

### 主螢幕：iPhone 照片牆 × Apple Liquid Glass 即時儀表板
<p align="center">
  <img src="assets/demo/preview_primary.png" alt="LuminaDesk 主螢幕預覽" width="880">
</p>

### 副螢幕：純照片滿版牆（移除監控區、零留白）
<p align="center">
  <img src="assets/demo/preview_secondary.png" alt="LuminaDesk 副螢幕純照片滿版預覽" width="820">
</p>

### 深色設定視窗（免重啟即時套用）
<p align="center">
  <img src="assets/demo/preview_settings.png" alt="LuminaDesk 深色設定視窗" width="640">
</p>

---

## 🤖 安裝方式：直接交給你的 AI Agent 完成

本專案採用**人機分層文件設計**——你不需要自己記指令、處理虛擬環境或查路徑。  
打開你慣用的 AI 助手（**Antigravity / Claude Code / Cursor / Codex**），直接複製貼上這句話即可：

> **請幫我安裝並設定 `https://github.com/hank1224/LuminaDesk`，嚴格依照 repo 內的 [`AGENTS.md`](AGENTS.md) 完成環境建置、幫我連結本機 iCloud Photos 相簿資料夾並啟動驗證。**

AI Agent 會自動讀取 [`AGENTS.md`](AGENTS.md)，替你處理 Python 環境、相片來源綁定、開機自啟動、視覺驗證與選配的 CPU 溫度感測器。

<details>
<summary>🔧 想自己手動安裝？（點此展開 3 步驟快速指令）</summary>

```powershell
# 1. 下載專案並建立官方 Python 3.12 虛擬環境
git clone https://github.com/hank1224/LuminaDesk.git
cd LuminaDesk
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 2. 立即啟動（內建 9 張紅／藍／綠示範照片，開箱即用！）
powershell -ExecutionPolicy Bypass -File .\scripts\start_luminadesk.ps1

# 3. 雙擊右下角系統匣 LuminaDesk 圖示 -> 將「相片資料夾」指向你的 iCloud Photos 資料夾即可！
```

</details>

---

## 🌐 三平台發展藍圖（Windows / macOS / Linux）

LuminaDesk 以「共用照片牆與色彩核心 ＋ 各平台原生 GPU 渲染殼」設計，讓不同系統都能享受同等流暢的低耗電原生體驗：

| 平台 | 目前進度 | 平台特性與取捨 | 技術文件 |
| :--- | :---: | :---: | :--- |
| **Windows 11（24H2 / 26H2+）** | ✅ **已完成並實機驗證** | `docs/platform-windows.md`（規劃彙整） | [platforms/windows/README.md](platforms/windows/README.md) |
| **macOS 14+ / 26+（Apple Silicon）** | 🚧 **開發與實機驗證中（Metal EDR + PhotoKit）** | [docs/platform-macos.md](docs/platform-macos.md) | [platforms/macos/README.md](platforms/macos/README.md) |
| **Linux（Wayland / X11）** | 🚧 **規劃開發中（Layer-Shell + OpenGL/Vulkan）** | `docs/platform-linux.md`（規劃彙整） | [platforms/linux/README.md](platforms/linux/README.md) |

---

## 📚 分層文件導覽

- 👤 **給使用者（你正在看這裡）**：[README.md](README.md) — 產品理念、視覺展示與一句話召喚 Agent 安裝。
- 🤖 **給 AI Agent**：[AGENTS.md](AGENTS.md) — 完整自動化安裝、環境檢查、設定引導、安全紅線與驗證腳本。
- 🏗️ **給開發者與跨平台貢獻者**：[docs/architecture.md](docs/architecture.md) — 三平台共享契約、HDR 亮度校準數學與 Shader 管線設計。

---

## 🔒 隱私與安心承諾

- **照片完全留在你的電腦**：LuminaDesk 直接讀取本機同步好的 iCloud Photos 資料夾，絕不上傳任何私人照片或影片。
- **100% 官方簽章、相容防毒與反作弊**：Windows 版全程使用 PSF 官方簽章 Python、微軟原生系統元件與 WHQL 簽章 PawnIO，通過 Smart App Control，絕不使用會觸發遊戲反作弊的 `WinRing0`。
- **金鑰與個人設定隔離**：`config/settings.json` 與 `config/api_keys.json` 皆預設排除於版本控制之外。

## 📄 授權條款

採用 [MIT License](LICENSE) 開源釋出。
