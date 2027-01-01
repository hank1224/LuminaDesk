# LuminaDesk 跨平台分離開發流程（v1.0 穩定線 vs. v2.0 演進線）

> **目的**：確保 Windows 11、macOS、Linux 三台開發機在並行開發與交接給 Coding Agent 時，**v1.0 正式封裝與 v2.0 模組化重構徹底隔離、零互相污染**，同時不需手動跨機搬運規格文件。

---

## 1. 分支拓樸與責任邊界

```mermaid
gitGraph
    commit id: "main (v1.0 pre-release)"
    branch v2-dev
    checkout v2-dev
    commit id: "docs: v2.0 spec baseline"
    checkout main
    branch fix/v1-win-installer
    checkout fix/v1-win-installer
    commit id: "fix #1/#2/#3"
    checkout main
    merge fix/v1-win-installer tag: "v1.0.0"
    branch release/v1.0
    checkout v2-dev
    merge main id: "sync v1.0 fixes into v2-dev"
    branch feat/v2-grid-core
    checkout feat/v2-grid-core
    commit id: "implement Grid & Widget runtime"
    checkout v2-dev
    merge feat/v2-grid-core
    checkout main
    merge v2-dev tag: "v2.0.0"
```

| 分支 | 定位 | 允許合入的內容 | 嚴格禁止 |
| :--- | :--- | :--- | :--- |
| **`main`** | **v1.0 穩定主線** | Issues `#1`、`#2`、`#3`、安全性修復、文件修正、v1.0 封裝腳本 | **禁止**提早合入任何未完成的 v2.0 規格或重構程式碼 |
| **`release/v1.0`** | v1.0 發佈後長期維護分支 | 僅限 `v1.0.x` 嚴重錯誤修補（發佈 `v1.0.0` 後建立） | 禁止新增 v2.0 功能 |
| **`v2-dev`** | **v2.0 整合主線（含規格基線）** | `docs/specs/v2-*.md`、`feat/v2-*` 功能 PR、以及由 `main` 單向同步過來的 v1.0 重要修復 | 在 v2.0 三平台齊平通過驗收前，**禁止**將 `v2-dev` 合併回 `main` |
| **`fix/v1-*`** | v1.0 短期任務分支（切自 `main`） | 單一平台安裝／簽章／修復 PR → 合回 `main` | — |
| **`feat/v2-*`** | v2.0 短期功能分支（切自 `v2-dev`） | 單一子系統實作或規格修訂 PR → 合回 `v2-dev` | 禁止直接以 `main` 為 PR 目標 |

---

## 2. 跨三台電腦（Win / Mac / Linux）日常開發 SOP

### 情境 A：處理 v1.0 收尾（打包、簽章、安裝修復）
1. 在目標作業系統電腦上切到 `main` 並拉取最新進度：
   ```bash
   git checkout main && git pull origin main
   ```
2. 開立短期分支 `fix/v1-<platform>-<topic>` 實作並跑該平台驗證腳本：
   - Windows：`.venv\Scripts\python.exe -m pytest tests\test_core.py -v` ＋ `scripts\verify_visual_win.py`
   - macOS：`bash platforms/macos/scripts/verify_macos.sh`
   - Linux：`.venv/bin/python -m pytest tests/test_linux.py -v` ＋ `python3 platforms/linux/scripts/verify_linux.py`
3. 驗證通過後合入 `main` 並關閉對應 `v1.0` Milestone Issue。
4. 若該修復涉及共享核心（如 `core/color_spec.py`、`core/collage_core.py`、`docs/hdr-sdr-spec.md`），視時機在 `v2-dev` 執行單向同步：
   ```bash
   git checkout v2-dev && git pull origin v2-dev && git merge main
   ```

### 情境 B：推進 v2.0 規格修訂或功能開發
1. 在任意一台電腦切到 `v2-dev` 並拉取最新進度（自動取得最新規格書，無須手動搬運）：
   ```bash
   git checkout v2-dev && git pull origin v2-dev
   ```
2. **Spec-First 原則**：
   - 若實作過程中發現某平台需要調整 Grid 數學、JSON Schema 或 macOS Mode 2B 行為，**必須先更新 `docs/specs/v2-modular-widgets.md`**，再修改各平台實作，確保三平台永遠對齊同一份契約。
3. **建議推進順序（降低三平台同時大改風險）**：
   - **Stage 1（純邏輯共核與驗證 CLI）**：在 `v2-dev` 先實作跨平台 Grid Layout Solver、JSON Schema 驗證器、`v1→v2` 遷移工具與完整單元測試（無 OS 視窗依賴，三平台都能直接跑測試）。
   - **Stage 2（單平台垂直試點 + Agent Dogfooding）**：先在單一平台完成完整串接，實際用 Coding Agent 依 `CUSTOMIZE.md` 現場開發 1–2 張全新 Widget 驗證開發手感與隔離性。
   - **Stage 3（三平台對齊與 macOS Mode 2B 驗證）**：依鎖定契約補齊另兩平台與 macOS `native_coexistence` 桌布聯動實機驗證。
   - **Stage 4（發佈 `v2.0.0`）**：確認 `v1.0.0` 已打 tag 且有 `release/v1.0` 分支保護後，將三平台全數通過驗收的 `v2-dev` 合入 `main` 並釋出 `v2.0.0`。

---

## 3. GitHub 追蹤規範

* **Milestone `v1.0`**：只放 v1.0 正式封裝前必須收尾的實機議題（`#1` Windows、`#2` macOS、`#3` Linux）。
* **v2.0 任務追蹤**：待 `v1.0.0` 釋出或準備公開推進 v2.0 時，再於 GitHub 啟用 `v2.0` Milestone 並依 Stage 1–4 拆票，平時所有設計細節集中保留於 `v2-dev` 分支的 `docs/specs/v2-modular-widgets.md`。
