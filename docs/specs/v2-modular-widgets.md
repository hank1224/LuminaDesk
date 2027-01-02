# LuminaDesk v2.0 模組化網格與客製化 Widget 基準規格（Canonical Architecture & Contract Spec）

> **用途**：本文件為 **LuminaDesk v2.0** 跨三平台（Windows 11 / macOS / Linux）的**唯一權威設計基線（Single Source of Truth）**。  
> **強制原則**：所有 v2.0 實作、Grid 排版計算、Widget Runtime、macOS 雙模式行為與 Coding Agent 客製化協作皆必須嚴格對齊本文件；色彩、HDR/SDR 校準與 `HDR` 徽章顯示則繼續無條件遵守 [docs/hdr-sdr-spec.md](../hdr-sdr-spec.md)。  
> **分支隔離**：本規格僅用於 `v2-dev` 分支演進，**不得**混入 `main`（v1.0 穩定主線）。詳見 [docs/development-workflow.md](../development-workflow.md)。

---

## 1. 產品定位、核心訴求與不可變邊界

LuminaDesk v2.0 要同時滿足兩個傳統桌面軟體經常互斥的目標：
1. **對一般使用者容易安裝與安心升級**：下載官方封裝好的穩定核心引擎即可開箱使用，升級時直接覆蓋核心程式，**絕不破壞個人排版與客製化卡片**。
2. **保留 Coding Agent 高度客製化空間**：將「照片牆核心體驗」與「資訊卡片呈現」徹底解耦——使用者或 Coding Agent（Antigravity / Claude Code / Cursor / Codex）只需編輯獨立使用者目錄中的純文字設定與輕量腳本，即可自由設計專屬資訊卡片，**完全免重編主程式、不破壞 Windows Smart App Control、macOS ad-hoc CDHash（避免重置 Photos TCC 權限）或未來 Apple Developer ID 公證簽章**。

### 1.1 雙層不可變邊界（Core Stage vs. Hackable Workspace）

```mermaid
flowchart TB
    subgraph Core["Layer 1: Immutable Core Engine（固定核心 · 專案招牌特色）"]
        PW["Photo Wall 核心模組\n1–6 張零硬裁切拼貼 · 16-bit HDR / Gain Map · 60fps 影片 & Boomerang"]
        BG["Spatial RBF 8 錨點動態漸層 + Material You WCAG AA 主題引擎"]
        GR["Desktop Grid Layout Solver\n對齊 macOS 桌面小工具比例 · 防重疊 · 安全區保護"]
        GL["原生液態玻璃卡片容器\n折射 / 游標發亮 / Z-Order 桌面保護 / 全螢幕自動暫停"]
        WR["Widget Runtime\n執行排程 · 逾時隔離 · Declarative Primitives 與 custom_image 渲染"]
    end

    subgraph Builtin["Layer 2: Built-in Widget Pack（內建範例 · 預設開箱即用）"]
        B1["photo_info & media_controls（訂閱核心焦點照片事件流）"]
        B2["clock / weather / system_telemetry / network / now_playing"]
    end

    subgraph User["Layer 3: User Hackable Workspace（OS 慣例路徑 · Coding Agent 主戰場）"]
        U1["layout.json（每螢幕 Grid 配置、照片牆範圍、安全留白區與 Widget 實例）"]
        U2["widgets/<widget_id>/（widget.json + 可選資料腳本與資產）"]
        U3["secrets.json（個人 API 金鑰隔離檔，僅注入給指定 Widget）"]
        U4["CUSTOMIZE.md（內建給 Coding Agent 的客製化指南與自檢命令）"]
    end

    User --> WR
    Builtin --> WR
    GR --> PW
    GR --> GL
    BG --> GL
    WR --> GL
```

| 邊界層 | 擁有者 | 允許修改方式 | 核心承諾 |
| :--- | :--- | :--- | :--- |
| **Layer 1：Core Engine** | 官方發佈（唯讀安裝路徑） | 隨版本更新替換，**禁止**使用者或 Agent 直接改動其二進位／核心腳本 | 永遠保底原生 HDR 色彩、60fps 影片流暢度、桌面圖示不卡死與低資源佔用 |
| **Layer 2：Built-in Widget Pack** | 隨引擎內建（唯讀範本） | 可於 `layout.json` 自由開關／移位，或複製至 User Workspace 作為改寫起點 | 提供開箱即用的完整儀表板，並以 Dogfooding 作為 Agent 最佳活教材 |
| **Layer 3：User Hackable Workspace** | 使用者 ＋ Coding Agent | 自由新增、修改、刪除，透過熱重載（Hot-Reload）即時生效 | 核心引擎升級時**絕不覆蓋**此目錄；任何單一 Widget 報錯絕不拖垮照片牆 |

---

## 2. 三平台一致性矩陣與允許分歧點

LuminaDesk v2.0 採取 **「設計語言與契約一致、底層擁抱各 OS 原生優勢」** 的原則，不強行抹平作業系統本質差異。

### 2.1 必須嚴格對齊的項目（三平台共享基準）
1. **視覺與色彩語言**：Spatial RBF 動態環境色、WCAG AA 文字對比底線（`>= 4.5:1`）、液態玻璃三風格（`regular` / `clear` / `frosted`）、圓角比例與間距、`docs/hdr-sdr-spec.md` 所有色彩、`DynamicRangePolicy` 與 `HDR` 徽章不變量。
2. **Grid 佈局語意**：統一對齊 macOS Desktop Widget 風格尺寸（`small` / `medium` / `large` / `extraLarge`）與 Photo Wall 邊界約束。
3. **契約結構**：`layout.json`、`widget.json`、`widget_output.json` 與 `secrets.json` 採用同一份 Schema 定義（為未來外掛生態／分享平台上架預留標準格式）。

### 2.2 明確允許分歧的平台原生行為

| 面向 | Windows 11 | Linux (GNOME Wayland) | macOS (Apple Silicon) |
| :--- | :--- | :--- | :--- |
| **執行模式** | 單一整合模式 (`full_stage`) | 單一整合模式 (`full_stage`) | **雙模式可選**：<br>1. `full_stage`（預設）<br>2. `native_coexistence`（原生共存） |
| **照片／影片來源** | 本機同步資料夾（含 iCloud for Windows 離線檔 ＋ 雲端佔位檔零喚回防護），影片無限循環 | 本機資料夾或唯讀 NTFS 掛載（含 `ntfs3` xattr / `ntfs-3g` EIO 防護），影片無限循環 | 原生 PhotoKit 直讀 iCloud；支援照片原檔 (`ORIGINAL`)／快取 (`CACHED`) 與雙影片模式（`"stream"` 720p 單播＋`Replay` ｜ `"original"` 背景下載 `DL xx%` → 原生 HDR 無縫循環） |
| **桌面圖示層級** | 全程位於 `SHELLDLL_DefView` 下方，零遮擋桌面圖示 | 全程位於 `_backgroundGroup` 下方，與 DING 桌面圖示共存 | `full_stage`：卡片浮層高於 Finder 以啟用原生互動玻璃（透過留白區避開原生圖示/Widget）<br>`native_coexistence`：**無浮層**，照片牆全程穿透於 Finder 與原生 Widget 下方 |
| **系統遙測範例 Widget** | CPU / RAM / GPU / VRAM / PawnIO 溫度或時脈 | CPU / RAM / NVML GPU / VRAM / hwmon 溫度或時脈 | CPU / 記憶體壓力 & Swap / GPU / 晶片溫度 & 整機瓦數 / 電池 |
| **建置與自訂腳本執行** | Python 3.12 / PowerShell / 任意可執行檔（100% SAC 合規） | Python 3 / Shell / 任意可執行檔 | 維持 `Package.swift` 跨 SDK 編譯旗標（`HAS_MACOS_26_SDK` / `HAS_MACOS_27_SDK`）；`builtin` 與 `http` 零外部相依，`command` 依使用者本機直譯器（`sh` / `python3` / `node` 等） |

---

## 3. macOS 風格 Desktop Grid 數學規範

Windows、Linux 以及 macOS（`full_stage`）三平台共用同一套對齊 macOS Desktop Widget 視覺比例的網格演算法。

### 3.1 安全區（`safe_rect`）與格數計算
每顆啟用螢幕各自獨立計算物理像素與邏輯點數（`pt = physical_px / backing_scale`）：
1. **扣除系統保留邊距**：
   - Windows：頂部 `28 pt`、左右 `32 pt`、底部 `taskbar_pt + 28 pt`。
   - macOS：頂部 `menu_bar_pt + 20 pt`、左右 `32 pt`、底部 `dock_pt + 24 pt`。
   - Linux (GNOME)：頂部 `panel_pt + 20 pt`、左右 `32 pt`、底部 `dock_pt + 24 pt`。
2. **網格單元基準尺寸**：
   - 基準格距：`cell_target_pt = 170.0`（對齊 macOS `small` Widget `~170×170 pt` 視覺尺度），卡片間距：`gutter_pt = 18.0`。
   - 動態計算整數格數：
     ```text
     cols = clamp(floor((safe_w_pt + gutter_pt) / (cell_target_pt + gutter_pt)), 4, 14)
     rows = clamp(floor((safe_h_pt + gutter_pt) / (cell_target_pt + gutter_pt)), 3, 10)
     ```
   - 實際單格寬高依安全區精確均分（確保左右上下邊界對齊零畸零空隙）：
     ```text
     cell_w_pt = (safe_w_pt - gutter_pt * (cols - 1)) / cols
     cell_h_pt = (safe_h_pt - gutter_pt * (rows - 1)) / rows
     ```
   - 參考解析度示例：
     - `2560×1440 @ 1.25x`（`2048×1152 pt`）→ 約 `10 × 5` 格
     - `1920×1080 @ 1.00x`（`1920×1080 pt`）→ 約 `9 × 5` 格
     - `1512×982 pt`（MacBook Pro 14" 預設縮放）→ 約 `7 × 4` 格
     - 直立螢幕（`1080×1920 @ 1.00x`）→ 約 `5 × 9` 格
3. **格子座標轉換為實體像素矩形**：
   - 格位座標 `(col, row)` 以 `0` 起始（左上角為 `(0, 0)`），跨度 `(w, h)`：
     ```text
     x_pt = safe_x_pt + col * (cell_w_pt + gutter_pt)
     y_pt = safe_y_pt + row * (cell_h_pt + gutter_pt)
     w_pt = w * cell_w_pt + (w - 1) * gutter_pt
     h_pt = h * cell_h_pt + (h - 1) * gutter_pt
     ```
   - 統一圓角比例：`corner_radius_pt = clamp(min(cell_w_pt, cell_h_pt) * 0.14, 18.0, 26.0)`（對齊 macOS continuous corner 視覺語言）。

### 3.2 標準 Widget 尺寸家族

| 尺寸代稱 | 格數 `(w × h)` | 對應 macOS 語意 | 適用範例 |
| :--- | :---: | :--- | :--- |
| `small` | `1 × 1` | System Small | 單一指標（CPU / 電池 / 番茄鐘 / 迷你時鐘） |
| `medium` | `2 × 1` | System Medium | 氣象摘要、網路速率、音樂播放控制、雙指標卡 |
| `large` | `2 × 2` | System Large | 今日行程、待辦清單、Photo Info 詳情卡、系統總覽 |
| `extraLarge` | `4 × 2` | System Extra Large | 股市走勢、GitHub 貢獻圖、寬幅儀表板 |
| `custom` | 任意合法整數 `w × h` | 進階彈性格位 | 僅限客製化進階排版；仍受限於不越界、不重疊規則 |

### 3.3 防重疊、保留區（`reserved_zones`）與安全回退規則
* **`reserved_zones`**：使用者（特別是 macOS `full_stage` 使用者）可在 `layout.json` 宣告保留給系統原生 Widget 或桌面資料夾的格子區域（例如右側 2 欄留給 Finder 資料夾），LuminaDesk 不得在該區域渲染任何卡片或照片牆。
* **佔格衝突與越界處理（永不閃退原則）**：
  1. 優先權順序：`reserved_zones` > `photo_wall` > `widgets[]`（依陣列先後順序）。
  2. 若解析度變動（例如外接螢幕拔插）導致某個 Widget 越界或與高優先權區域重疊，引擎應**自動將該 Widget 標記為暫時隱藏並記錄 warning log**，絕不可因佈局衝突而崩潰或覆蓋照片牆。
  3. 若 `photo_wall` 座標越界，自動夾限並重算至合法最大可用矩形。

### 3.4 背景暗幕（Scrim）從「單邊固定」演進為「逐卡自適應」
* v1.0 的 Spatial RBF 背景在左側繪製固定平滑暗幕（`hud_right_norm`）。
* v2.0 允許 Widget 擺放於螢幕任意合法格位，因此**必須移除單邊寫死暗幕（`scrim_max_alpha = 0.0`）**，統一由每張液態玻璃卡片各自的 **WCAG AA 自適應壓暗層（Adaptive Tint Floor）** 獨立計算卡片背景亮度並壓暗至保證前景文字對比度 `>= 4.5:1`。

---

## 4. Photo Wall 核心模組規範

Photo Wall 是 LuminaDesk 不可動搖的核心特色，在 Grid 系統中是一個**受邊界保護的一等公民模組**。

### 4.1 邊界約束（`min_span` / `max_span`）
* 每顆啟用螢幕**至多 1 個** `photo_wall` 模組。
* **`min_span`（硬底線）**：
  * `w >= max(3, ceil(cols * 0.5))` 且 `h >= max(3, ceil(rows * 0.6))`（確保直拍與橫拍混排仍有足夠面積呈現雜誌比例）。
  * 若使用者手動把 `photo_wall` 設得比 `min_span` 還小，驗證器應報錯並於執行期自動夾回 `min_span`。
* **`max_span`（上限）**：可達整顆螢幕 `cols × rows`（零留白滿版純照片牆，取代 v1.0 的 `gallery_only` 專用分支）。

### 4.2 面積聯動照片張數上限（`effective_max_cards`）
[`solve_collage()`](../../core/collage_core.py#L282-L315) 保持現有 1–6 張零硬裁切拼貼演算法，並依 `area_ratio = (pw_w * pw_h) / (cols * rows)` 自動收斂單組照片張數上限（再與使用者設定的 `count_weights` 取交集）：

| `photo_wall` 佔螢幕格網面積比例 (`area_ratio`) | 典型場景 | `effective_max_cards` |
| :--- | :--- | :---: |
| `>= 0.75` | 副螢幕滿版牆、macOS `native_coexistence` 大幅牆 | **6 張**（完整 1–6 張權重） |
| `0.50 <= area_ratio < 0.75` | 主螢幕左側 2–3 欄 Widget ＋ 右側約 2/3 照片牆 | **4 張**（自動過濾 5–6 張避免單張過小） |
| `< 0.50` | 緊湊型照片牆 | **2 張**（維持單張清晰可辨） |

### 4.3 色彩、`DynamicRangePolicy` 與四態品質／`HDR` 徽章不變量
* Photo Wall 模組對所有 6×2 媒體×螢幕組合、HDR→SDR 標準 Tonemap（`npl=130, hable, desat=0, iec61966-2-1, m=gbr:r=pc`）、線性暗化一致性、macOS 逐螢幕動態範圍閘門（`DynamicRangePolicy`：SDR 螢幕、`sdr_compatibility_mode` 與 720p `stream` 代理一律鎖 `.standard`）以及輸出感知 `HDR` 徽章（4 項條件），**無條件繼承 [docs/hdr-sdr-spec.md](../hdr-sdr-spec.md)**，不得因模組化重構而有任何降級。
* 焦點照片更新時，Photo Wall 核心向 Widget Runtime 發布標準唯讀事件流 `photo_focus`（含 `date`, `relative_age`, `location`, `camera`, `kind`, `is_hdr_badge_visible`, `media_quality`, `download_progress`, `quality_badge`, `is_video`, `is_muted`, `video_state`），供內建或自訂的 Photo Info / 媒體控制 Widget 完整呈現 `HDR` 與 macOS 四態品質標示（`ORIGINAL` / `CACHED` / `STREAM` / `DL xx%`）。

### 4.4 媒體庫健康度與雲端佔位檔防呆不變量（Windows & Linux）
* Photo Wall 核心無條件繼承 [docs/architecture.md](../architecture.md) §2.3 的 **`library_health.json`** 與零喚回（zero-recall）掃描契約：
  * Windows 嚴禁對 `WIN_CLOUD_PLACEHOLDER_MASK` 佔位檔執行 `open()` 或自動 `attrib +P`；Linux 雙系統 NTFS 嚴格遵守 `ntfs3` xattr 與 `ntfs-3g` 前置試讀攔截，絕不寫入唯讀掛載槽。
  * 當資料夾全為雲端佔位檔、空資料夾或 NTFS 尚未掛載（`local_total == 0`）時，核心自動優雅退回內建 `assets/demo/photos`（`using_demo_fallback: true`）並背景定期重掃，不得黑屏或崩潰。
  * 健康度提示預設僅呈現於 `CACHE_DIR/library_health.json`、去重日誌與 Settings 視窗，**核心絕不主動於桌面 Grid 疊加警示橫幅**（但允許使用者或 Agent 明確訂閱 `builtin` 的 `library_health` 資料流自建卡片）。

---

## 5. 使用者工作區目錄規範（對齊 v1.0.0 獨立安裝之 OS 慣例）

使用者工作區與核心程式安裝目錄**徹底分離**，直接承接 v1.0.0 三平台獨立安裝器確立的 OS 慣例路徑（便於系統備份、覆蓋升級零搬移與未來外掛生態上架安裝）：

| 平台 | 使用者客製化工作區（`WORKSPACE_DIR`） | 執行期暫存快取（`CACHE_DIR`） | 核心程式安裝目錄（唯讀，升級覆蓋） |
| :--- | :--- | :--- | :--- |
| **Windows 11** | `%LOCALAPPDATA%\LuminaDesk\config\` | `%LOCALAPPDATA%\LuminaDesk\cache\` | `%LOCALAPPDATA%\LuminaDesk\app\`（SAC 合規獨立安裝＋`.venv`；未來可選 MSIX） |
| **macOS** | `~/Library/Application Support/LuminaDesk/` | `~/Library/Caches/LuminaDesk/cache/` | `/Applications/LuminaDesk.app` |
| **Linux** | `${XDG_CONFIG_HOME:-~/.config}/luminadesk/` | `${XDG_CACHE_HOME:-~/.cache}/luminadesk/` | `${XDG_DATA_HOME:-~/.local/share}/luminadesk/`（或系統套件路徑） |

* **環境變數覆寫與安裝中繼檔**：Windows 與 Linux 繼續支援 v1.0.0 的 `LUMINADESK_CONFIG_DIR`、`LUMINADESK_CACHE_DIR` 覆寫與 Windows `install_meta.json` 路徑解析；開發模式（從 git checkout 啟動且無獨立安裝標記時）仍可回退至 repo 內 `config/` 以利測試。

### 5.1 `WORKSPACE_DIR` 標準目錄樹

```text
<WORKSPACE_DIR>/
├── settings.json           # 核心設定（相片來源、輪播間隔、HDR 模式、macOS iCloud 品質與雙模式等）
├── layout.json             # 每螢幕 Grid 配置、Photo Wall 範圍、保留區與 Widget 擺放
├── secrets.json            # 選配：個人 API 金鑰（權限 0600，嚴禁納入分享外掛包；v1 api_keys.json 由此承接）
├── CUSTOMIZE.md            # 隨首次啟動自動生成／更新的 Coding Agent 客製化指南
└── widgets/                # 使用者安裝或由 Coding Agent 撰寫的客製化 Widget
    └── <widget_id>/
        ├── widget.json     # Widget Manifest（含版本、支援平台、資料來源、尺寸）
        ├── fetch.py        # （選配）command 模式資料腳本（可為 .py/.sh/.ps1 等）
        └── assets/         # （選配）靜態圖示或 custom_image 輸出目標
```

> **未來外掛分享／生態預留**：每個 `<widget_id>` 資料夾即是一個自包含的 Widget Package（含 `id`、`version`、`author`、`platforms`、`min_engine_version`），未來若要建立社群外掛目錄或透過 GitHub / 現有套件平台分發安裝，只需解壓至 `<WORKSPACE_DIR>/widgets/<widget_id>/` 即可零設定識別。

---

## 6. 核心 JSON 契約（Canonical Schemas）

所有契約檔均採 UTF-8 編碼與原子寫入（先寫 `.tmp` 再 rename）。

### 6.1 `layout.json`（每螢幕 Grid 與模組配置）

```json
{
  "schema_version": 2,
  "macos": {
    "desktop_mode": "full_stage",
    "sync_system_wallpaper": false
  },
  "monitors": {
    "primary": {
      "enabled": true,
      "grid_override": null,
      "reserved_zones": [
        { "col": 8, "row": 0, "w": 2, "h": 5, "reason": "finder_icons" }
      ],
      "photo_wall": {
        "enabled": true,
        "col": 2,
        "row": 0,
        "w": 6,
        "h": 5,
        "max_cards_override": null
      },
      "widgets": [
        { "instance_id": "clock_1", "widget_id": "builtin.clock", "size": "medium", "col": 0, "row": 0 },
        { "instance_id": "weather_1", "widget_id": "builtin.weather", "size": "medium", "col": 0, "row": 1 },
        { "instance_id": "sys_1", "widget_id": "builtin.system_telemetry", "size": "large", "col": 0, "row": 2 },
        { "instance_id": "photo_1", "widget_id": "builtin.photo_info", "size": "medium", "col": 0, "row": 4 }
      ]
    },
    "secondary": {
      "enabled": true,
      "grid_override": null,
      "reserved_zones": [],
      "photo_wall": {
        "enabled": true,
        "col": 0,
        "row": 0,
        "w": 9,
        "h": 5,
        "max_cards_override": null
      },
      "widgets": []
    }
  }
}
```

* `monitors` 鍵值支援精確連接埠名稱（`DISPLAY1`、`DP-2`、`HDMI-1`、macOS Display UUID）以及通用別名 `primary` / `secondary`（沿用既有 `resolve_monitor_modes` 向下相容邏輯）。
* `macos.desktop_mode` 僅接受 `"full_stage"`（預設）或 `"native_coexistence"`（Mode 2B）；當為 `"native_coexistence"` 時，`widgets[]` 暫不渲染於桌面，`sync_system_wallpaper` 預設強制為 `true`。

### 6.2 `widget.json`（Widget Manifest）

```json
{
  "schema_version": 2,
  "id": "user.github_contrib",
  "name": "GitHub Activity",
  "version": "1.0.0",
  "author": "hank1224",
  "min_engine_version": "2.0.0",
  "platforms": ["windows", "macos", "linux"],
  "supported_sizes": ["medium", "large"],
  "render_mode": "declarative",
  "refresh_seconds": 300,
  "timeout_seconds": 10,
  "source": {
    "type": "http",
    "url": "https://api.github.com/users/hank1224/events/public",
    "headers": {
      "Accept": "application/vnd.github+json",
      "Authorization": "Bearer ${secret:GITHUB_TOKEN}"
    },
    "mapping": {
      "title": "GITHUB",
      "primary_metric": "$.length",
      "subtitle": "Recent public events"
    }
  },
  "actions": {
    "on_click": { "type": "open_url", "url": "https://github.com/hank1224" }
  }
}
```

* **`platforms`**：明確宣告此 Widget 驗證通過的平台陣列（`windows` / `macos` / `linux`）。若某使用者在未列出的平台上載入該 Widget，引擎應在設定與日誌中顯示相容性提醒，而非默默失敗。
* **`source.type`** 支援三種模式：
  1. `"builtin"`：直接訂閱核心內部資料流（`telemetry`、`weather`、`photo_focus`、`now_playing`、`library_health`）。
  2. `"http"`：引擎內建非同步 HTTP GET（支援 `${secret:KEY}` 佔位符由 `secrets.json` 注入），零外部語言相依。
  3. `"command"`：執行指定指令陣列（例如 `["python3", "fetch.py"]`，禁止透過未轉義 shell 字串拼接執行），工作目錄鎖定於該 Widget 目錄，由 stdout 讀取 `widget_output.json`。
* **`render_mode`**：`"declarative"`（軌道 A）或 `"custom_image"`（軌道 B）。

### 6.3 `widget_output.json`（雙軌渲染輸出契約）

#### 軌道 A：Declarative Primitives（主力，核心原生渲染）

```json
{
  "schema_version": 2,
  "render_mode": "declarative",
  "updated_at": 1798682935.7,
  "status": "ok",
  "header": {
    "title": "SYSTEM",
    "badge": { "text": "NORMAL", "tone": "accent" }
  },
  "blocks": [
    {
      "type": "metric_row",
      "items": [
        { "label": "CPU", "value": "18%", "sub": "4.2 GHz", "progress": 0.18, "tone": "normal" },
        { "label": "RAM", "value": "30%", "sub": "10.4 / 32 GB", "progress": 0.30, "tone": "normal" }
      ]
    },
    {
      "type": "sparkline",
      "label": "CPU 60s",
      "values": [12, 15, 22, 18, 25, 19, 18],
      "tone": "accent"
    },
    {
      "type": "key_value_list",
      "rows": [
        { "key": "GPU", "value": "24% · 46°C" },
        { "key": "NET", "value": "↓ 1.4 MiB/s  ↑ 260 KiB/s" }
      ]
    },
    {
      "type": "action_row",
      "buttons": [
        { "id": "next", "label": "Next Photo", "action": { "type": "core.photo_next" } },
        { "id": "mute", "label": "Mute", "action": { "type": "core.photo_toggle_audio" } }
      ]
    }
  ]
}
```

支援的標準 `blocks[].type` 清單（三平台原生文字與圖形管線必須完整實作）：
* `metric_row`（1–2 個大指標＋可選圓環 `ring` 或水平進度條 `progress`）
* `progress_bar`（單條橫向進度條＋左右標籤）
* `sparkline`（最多 60 點輕量折線圖）
* `key_value_list`（最多 6 列鍵值對，支援右對齊數值與狀態色 `tone`: `normal` / `muted` / `accent` / `warning` / `critical`）
* `text_block`（標題＋最多 3 行自動截斷摘要）
* `action_row`（最多 2 顆互動按鈕）

#### 軌道 B：`custom_image` 插槽（逃生艙，任意視覺客製化）

```json
{
  "schema_version": 2,
  "render_mode": "custom_image",
  "updated_at": 1798682935.7,
  "status": "ok",
  "image": {
    "path": "cache/radar_chart.png",
    "format": "png",
    "fit": "contain",
    "padding_pt": 12
  },
  "accessibility_label": "Weekly focus radar chart"
}
```

* 核心引擎負責繪製外層液態玻璃底板、圓角裁切、游標光暈與 `on_click` 互動；`image.path` 僅接受相對路徑（解析限制於該 Widget 目錄或 `CACHE_DIR` 內，禁止 `..` 路徑穿越）。
* **資源防護上限**：單張 `custom_image` 檔案上限 `4 MB`、解析度上限 `2048×2048` px（超過則自動拒絕並顯示錯誤狀態卡，防止 GPU 紋理 OOM）。

### 6.4 允許的互動事件（`actions` 白名單）
為避免惡意或寫壞的 Widget 執行危險操作，互動按鈕僅支援白名單動作：
* `core.photo_next`（切換下一組照片）
* `core.photo_toggle_audio`（切換影片靜音 / macOS 雲端影片 `Replay Video`）
* `core.photo_toggle_pause`（暫停／恢復輪播）
* `core.widget_refresh`（立即重新抓取該 Widget 資料）
* `core.open_url`（僅允許 `https://` 或 `http://`）

---

## 7. 內建範例 Widget Pack（v1.0 → v2.0 對應表）

現有 v1.0 的左側 8 張固定卡片全部以同一套 Widget 契約實作為**內建範例 Widget**，開箱即可用，同時可讓 Coding Agent 直接參考其結構進行客製化：

| v2.0 內建 `widget_id` | 取代之 v1.0 固定區塊 | 預設尺寸 | 說明 |
| :--- | :--- | :---: | :--- |
| `builtin.clock` | 左上大時鐘與日期 | `medium` (`2×1`) | 1s 刷新，支援 12/24h 與時區設定 |
| `builtin.weather` | 氣象與 AQI / PM2.5 區 | `medium` (`2×1`) | Open-Meteo（免金鑰）＋ 選配台灣 CWA / MOENV（金鑰存於 `secrets.json`） |
| `builtin.system_telemetry` | CPU / RAM / GPU / VRAM 四卡 | `large` (`2×2`) 或拆為多張 `small` | 自動依 OS 輸出對應硬體指標（見 §2.2） |
| `builtin.network` | 網路上下行卡片 | `medium` (`2×1`) | 即時下行／上行速率＋介面狀態 |
| `builtin.now_playing` | 媒體播放資訊（SMTC / AppleScript / MPRIS） | `medium` (`2×1`) | 標題、演出者、播放狀態（無播放時可選自動淡隱） |
| `builtin.photo_info` | Photo Info 卡 ＋ `HDR`／四態品質徽章 ＋ 控制按鈕 | `large` (`2×2`) 或 `medium` (`2×1`) | 訂閱核心 `photo_focus` 事件流，嚴格依 §4.3 規則顯示 `HDR` 與 macOS 四態品質徽章（`ORIGINAL` / `CACHED` / `STREAM` / `DL xx%`），內嵌 `Next` / `Mute-Replay` 按鈕 |

---

## 8. macOS Mode 2（`native_coexistence` / 2B）完整技術規格

專為習慣使用 **macOS 原生桌面 Widget** 與 **桌面擺放大量 Finder 資料夾** 的使用者設計，在完全不犧牲 LuminaDesk 核心照片牆體驗的前提下達到 100% 原生共存。

### 8.1 視窗 Z-Order 與互動隔離

```text
[ Layer 3 ] 一般應用程式視窗
[ Layer 2 ] Finder 桌面資料夾  ＋  macOS 原生 Desktop Widgets（100% 原生點擊、拖曳、右鍵、框選）
[ Layer 1 ] LuminaDesk Photo Wall 視窗（.desktopWindow + 1，全程 ignoresMouseEvents = true 穿透）
[ Layer 0 ] macOS 系統桌布（由 LuminaDesk 透過 setDesktopImageURL 同步 Spatial RBF 漸層）
```

* 切換至 `native_coexistence` 時：
  1. **銷毀或停用所有 `DesktopInteractionPanel` 浮層視窗**（桌面圖示層上方零自建視窗）。
  2. Photo Wall 視窗僅繪製照片牆區域（其餘區域完全透明露出底層系統桌布），且 `ignoresMouseEvents = true`。
  3. 使用者可在 Settings 或 `layout.json` 調整 Photo Wall 佔據位置（例如右半 2/3 或滿版），把左側或右側空出來擺放 macOS 原生 Widget 與桌面資料夾。
  4. **保留 100% 核心體驗**：原生 `NSImageView` EDR HDR 高光、60fps `AVPlayerLayer` HDR 影片（含 `"stream"` 與 `"original"` 雙模式）、逐螢幕 `DynamicRangePolicy`、1–6 張拼貼與線性光淡入淡出皆完整保留。

### 8.2 系統桌布聯動契約（`setDesktopImageURL`）
* 每次 Spatial RBF 漸層控制點更新時：
  1. 依每顆啟用螢幕各自烘焙一張平滑漸層圖（建議 `1600×900` 或對應螢幕比例，套用 Triangular-PDF 防色階抖動，PNG 格式體積約 100–300 KB）。
  2. **雙檔輪替機制**：因 macOS 會依 URL 快取桌布，每顆螢幕必須在 `CACHE_DIR/wall_<display_id>_a.png` 與 `wall_<display_id>_b.png` 間交替寫入，再呼叫 `NSWorkspace.shared.setDesktopImageURL(_:for:options:)`。
  3. **節流與省電**：僅在換組完成時觸發 1 次（預設每 10 分鐘 1 次，全天寫入 < 40 MB，對 SSD 壽命影響趨近於零）；全螢幕遮蔽或休眠期間不更新桌布。
  4. **退出還原（選配）**：首次覆寫前記錄使用者原本的桌布 URL，使用者關閉 `sync_system_wallpaper` 或解除安裝時提供一鍵還原。

### 8.3 控制與照片資訊呈現
* 因桌面全程穿透、不擺放按鈕與 Photo Info 卡片，以下功能統一集中於 **macOS Menu Bar 圖示選單**（並可選綁定全域快捷鍵）：
  * 顯示目前焦點照片摘要（拍攝日期、地點、相機機型、`HDR` 狀態與四態品質標示 `ORIGINAL` / `CACHED` / `STREAM` / `DL xx%`）
  * `Next Photo`（立即換下一組）
  * `Mute / Unmute / Replay Video`（影片聲音與雲端單播重播）
  * `Pause / Resume Rotation`
  * 快速切換 `Full Stage` ↔ `Native Coexistence`（免重啟熱切換）

---

## 9. Coding Agent 客製化協作契約（`CUSTOMIZE.md` 與驗證工具）

為實現「一般人好裝、AI 助手好改」，v2.0 引擎首次啟動時會在 `<WORKSPACE_DIR>/CUSTOMIZE.md` 自動放置一份精簡的 Agent 操作手冊，並內建 CLI 驗證指令：

1. **Agent 可修改範圍（白名單）**：
   - `<WORKSPACE_DIR>/layout.json`
   - `<WORKSPACE_DIR>/widgets/<user_widget_id>/*`
2. **Agent 禁止事項（紅線）**：
   - 禁止修改引擎安裝目錄內的任何執行檔、Shader 或系統權限設定。
   - 禁止把 API Key / Token 寫入 `widget.json` 或腳本中（必須引導使用者存入 `secrets.json` 並以 `${secret:KEY}` 參照）。
   - 禁止設定 `refresh_seconds < 5`（`http` 類不得小於 `30`）以免耗電或觸發 API 限流。
3. **強制自檢 CLI（Agent 改完必跑）**：
   - `luminadesk validate-layout`：檢查 Grid 座標、Photo Wall `min_span`、`reserved_zones` 衝突並回報各螢幕實際格數。
   - `luminadesk validate-widget <widget_id>`：檢查 `widget.json` Schema、單次乾跑資料來源並驗證輸出的 `widget_output.json`（含超時與圖片上限檢查）。
   - `luminadesk reload`：觸發執行中引擎即時熱重載，免重啟。

---

## 10. 遷移與跨平台移植指南

### 10.1 v1.0 → v2.0 自動無損遷移與覆蓋升級保護
v2.0 引擎啟動時若在 `<WORKSPACE_DIR>`（或開發模式的 `<repo>/config/`）偵測到既有 v1.0 `settings.json` 但尚未建立 `layout.json`：
1. **完整保留 v1.0 所有個人設定**：包括相片來源（`photo_frame.*`）、macOS 專屬 iCloud 選項（`icloud_video_mode`、`prefer_local_cloud_assets`、`sdr_compatibility_mode`）、氣象座標、HDR 設定與玻璃風格。
2. 依 v1.0 `monitors.*.mode` 自動生成等價的 v2.0 `layout.json`：
   - `hud_and_gallery` → 左側自動配置預設 6 個內建範例 Widget（`clock`, `weather`, `system_telemetry`, `network`, `now_playing`, `photo_info`），右側剩餘空間配置 `photo_wall`。
   - `gallery_only` → `widgets: []`，`photo_wall` 佔滿整個螢幕 `cols × rows`。
   - `off` → `enabled: false`。
3. 既有 `<WORKSPACE_DIR>/api_keys.json`（或 dev checkout 的 `config/api_keys.json`）欄位自動遷移至 `<WORKSPACE_DIR>/secrets.json`（保留舊檔以便回退）。
4. **獨立安裝器覆蓋升級紅線**：`install_windows.ps1`、`install_linux.sh` 與 macOS DMG 覆蓋更新核心安裝目錄時，**嚴禁刪除或覆寫** `<WORKSPACE_DIR>` 內的 `settings.json`、`layout.json`、`secrets.json` 與 `widgets/`。

### 10.2 自訂 Widget 跨平台移植指南
LuminaDesk **不保證所有使用者客製化 Widget 皆可零修改跨三平台執行**，外掛依可移植性分為兩級：

| 等級 | 資料來源類型 | 跨平台移植性 | 移植說明 |
| :--- | :--- | :---: | :--- |
| **Tier 1：原生跨平台** | `builtin` / `http` ＋ `declarative` 渲染 | ⭐⭐⭐⭐⭐ 直接複製即用 | 只需將 `<WORKSPACE_DIR>/widgets/<id>/` 整個資料夾複製到另一台電腦的對應 OS 工作區目錄（見 §5），並在 `layout.json` 加入該實例即可；若有金鑰，於新機器的 `secrets.json` 補齊同名鍵值即可 |
| **Tier 2：平台相關腳本** | `command` 或 OS 專屬 CLI / API | ⭐⭐ 需小幅適配 | 1. 檢查 `widget.json` 的 `platforms` 欄位。<br>2. 確認目標機器有對應直譯器（macOS 預設無保證安裝 Python 3；Windows PowerShell 5.1 不支援 `&&`）。<br>3. 替換系統專屬指令（例如 macOS `osascript` / Linux `systemctl` / Windows `powershell`）與路徑分隔符（一律改用 `pathlib` 或相對路徑）。<br>4. 在目標機器執行 `luminadesk validate-widget <id>` 確認通過後再掛上桌面 |

---

## 11. 禁止的反模式（Anti-Patterns）與自動化驗收門檻

### 11.1 明確禁止的反模式
1. **禁止引入常駐 WebView / Electron / Chromium 來渲染卡片**：會徹底摧毀 LuminaDesk 的低功耗（<1% GPU）、免肥大依賴與原生 16-bit HDR 優勢。
2. **禁止為了新增客製化 Widget 而重編核心 App 或修改已簽章二進位檔**：會破壞 Windows Smart App Control、改變 macOS ad-hoc CDHash（導致 Photos TCC 權限重置）或破壞未來 Apple Developer ID 公證簽章。
3. **禁止讓單一 Widget 的例外、死循環或超時阻塞主渲染執行緒或照片牆換圖**：所有 `http` / `command` Widget 必須於隔離背景 worker 執行並受硬性 `timeout_seconds` 與退避重試（exponential backoff）管控。
4. **禁止在 `native_coexistence` 模式下建立任何高於 Finder 的視窗或攔截滑鼠事件**。
5. **禁止核心引擎自動在桌面 Grid 疊加未經請求的健康警示橫幅**：媒體庫健康度與雲端佔位檔提示須維持 [docs/architecture.md](../architecture.md) §2.3 紅線（僅存於 `library_health.json`、去重日誌與 Settings UI，除非使用者主動配置訂閱 `library_health` 的 Widget）。
6. **禁止為配合 v2.0 重構而放寬 [docs/hdr-sdr-spec.md](../hdr-sdr-spec.md) 的任何色彩、`DynamicRangePolicy` 與 `HDR` 徽章回歸門檻**。

### 11.2 v2.0 跨平台自動化回歸驗收門檻（實作階段必過）
* **Grid Layout Solver 單元測試**：
  - 覆蓋 16:9 / 16:10 / Ultrawide / 直立螢幕與不同縮放比，驗證 `cols × rows` 計算、圓角與像素對齊。
  - 驗證 `photo_wall` `min_span` 夾限、面積聯動 `effective_max_cards`（`6 / 4 / 2`）、`reserved_zones` 衝突退避、異常 `layout.json` 安全回退。
* **Widget Schema & Runtime 測試**：
  - 驗證合法與非法 `widget.json` / `widget_output.json`（含 `..` 路徑穿越攔截、`custom_image` 超限攔截、`command` 超時隔離、`secrets.json` 注入與日誌脫敏）。
* **v1.0 → v2.0 遷移與升級覆蓋測試**：
  - 驗證既有 `settings.example.json`、v1.0 獨立安裝路徑設定與 `api_keys.json` 能無損轉換為合法 `layout.json` / `secrets.json`，且三平台獨立安裝器覆蓋升級時保留 `widgets/` 與個人配置。
* **平台專屬實機驗證（沿用三平台 CI 與 `verify_*`）**：
  - **Windows / Linux**：驗證零單邊暗幕 + 逐卡 WCAG AA 對比度 `>= 4.5:1`、桌面圖示 Z-Order 保護、`library_health.json` 雲端佔位檔零喚回與 HDR/SDR 回歸測試全過。
  - **macOS**：驗證跨 SDK 編譯保護、`full_stage`（留白安全區不壓到預留區）與 `native_coexistence`（零浮層視窗、雙檔輪替桌布生效、Menu Bar 四態品質摘要控制、`DynamicRangePolicy` 與原生 HDR 照片/影片正常播放）。
