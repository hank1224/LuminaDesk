# LuminaDesk 跨平台分離開發流程（v1.0 穩定線 vs. v2.0 演進線）

> **目的**：確保 Windows 11、macOS、Linux 三台開發機在並行開發與交接給 Coding Agent 時，**已發佈的 `v1.0.x` 穩定維護線與 `v2.0` 模組化演進線徹底隔離、零互相污染**，同時跨三平台自動共享最新規格、CI 與 GitHub Milestone 追蹤。

---

## 1. 分支拓樸與責任邊界

```mermaid
gitGraph
    commit id: "v1.0.0 (main)" tag: "v1.0.0"
    branch v2-dev
    checkout v2-dev
    commit id: "sync v1.0.0 & align v2 spec"
    branch feat/v2-grid-core
    checkout feat/v2-grid-core
    commit id: "Stage 1: Grid & Widget schema"
    checkout v2-dev
    merge feat/v2-grid-core
    checkout main
    branch release/v1.0
    checkout release/v1.0
    commit id: "optional v1.0.x hotfix"
    checkout v2-dev
    merge release/v1.0 id: "backport hotfix into v2-dev"
    checkout main
    merge v2-dev tag: "v2.0.0"
```

| 分支 | 定位 | 允許合入的內容 | 嚴格禁止 |
| :--- | :--- | :--- | :--- |
| **`main`** | **最新正式穩定主線（目前為 `v1.0.0`）** | `v1.0.x` 緊急修正、封裝與文件修正；待 v2.0 三平台驗收完畢後才合入 `v2-dev` | **禁止**提早合入尚未三平台齊平的 v2.0 程式碼 |
| **`release/v1.0`** | v1.0 長期維護分支（按需建立） | 首次需要 `v1.0.1` 修補時自 `v1.0.0` tag 切出，僅收錄 `v1.0.x` 關鍵修復 | 禁止新增 v2.0 功能 |
| **`v2-dev`** | **v2.0 公開整合主線（含規格基線與三平台 CI）** | `docs/specs/v2-*.md`、`feat/v2-*` 功能 PR、以及由 `main` / `release/v1.0` 單向同步過來的穩定性修復 | 在 v2.0 三平台齊平通過驗收前，**禁止**合併回 `main` |
| **`fix/v1-*`** | v1.0.x 短期修補分支（切自 `main` / `release/v1.0`） | 單一平台修復 PR → 合回 `main`（並視需要同步至 `v2-dev`） | — |
| **`feat/v2-*`** | v2.0 短期功能分支（切自 `v2-dev`） | 單一子系統實作或規格修訂 PR → 合回 `v2-dev` | 禁止直接以 `main` 為 PR 目標 |

---

## 2. 跨三台電腦（Win / Mac / Linux）日常開發 SOP

### 情境 A：處理 `v1.0.x` 線上修復（不影響 v2.0）
1. 在目標作業系統電腦上切到 `main`（或 `release/v1.0`）並拉取最新進度：
   ```bash
   git checkout main && git pull origin main
   ```
2. 開立短期分支 `fix/v1-<platform>-<topic>` 實作並跑該平台驗證腳本與 CI（`.github/workflows/{windows,macos,linux}.yml`）：
   - Windows：`.venv\Scripts\python.exe -m pytest tests\test_core.py tests\test_windows_install.py -v` ＋ `scripts\verify_visual_win.py`
   - macOS：`bash platforms/macos/scripts/verify_macos.sh`
   - Linux：`.venv/bin/python -m pytest tests/test_linux.py -v` ＋ `python3 platforms/linux/scripts/verify_linux.py`
3. 驗證通過後合入 `main` 並透過 `.github/workflows/release.yml` 發佈 `v1.0.x`。
4. 若修復涉及共享核心（如 `core/color_spec.py`、`core/collage_core.py`、`docs/hdr-sdr-spec.md`、安裝器或 `library_health`），單向同步進 `v2-dev`：
   ```bash
   git checkout v2-dev && git pull origin v2-dev && git merge main
   ```

### 情境 B：推進 v2.0 規格修訂與功能開發
1. 在任意一台電腦切到 `v2-dev` 並拉取最新進度（自動取得最新規格書與 v1.0.0 基底）：
   ```bash
   git checkout v2-dev && git pull origin v2-dev
   ```
2. **Spec-First 原則**：
   - 若實作過程中發現某平台需要調整 Grid 數學、JSON Schema 或 macOS Mode 2B 行為，**必須先更新 `docs/specs/v2-modular-widgets.md`**，再修改各平台實作，確保三平台永遠對齊同一份契約。
3. **四階段推進順序（對應 GitHub `v2.0` Milestone）**：
   - **Stage 1（純邏輯共核與驗證 CLI）**：在 `v2-dev` 先實作跨平台 Grid Layout Solver、JSON Schema 驗證器、v2 工作區初始化／自檢 CLI（`init-workspace` / `validate-layout` / `validate-widget` / `reload`）與跨語言 Golden Fixtures 單元測試（無 OS 視窗依賴，三平台 CI 直接驗證）。
   - **Stage 2（單平台垂直試點 + Agent Dogfooding）**：先在單一平台完成完整串接，實際用 Coding Agent 依 `CUSTOMIZE.md` 現場開發 1–2 張全新 Widget 驗證開發手感與隔離性。
   - **Stage 3（三平台對齊與 macOS Mode 2B 驗證）**：依鎖定契約補齊另兩平台、macOS `native_coexistence` 雙檔輪替桌布聯動與三平台獨立安裝器升級無覆蓋驗證。
   - **Stage 4（發佈 `v2.0.0`）**：確認 `release/v1.0` 已保護（如仍有維護需求）且三平台全數通過自動化 CI 與實機驗收後，將 `v2-dev` 合入 `main` 並透過 `.github/workflows/release.yml` 釋出 `v2.0.0`。

---

## 3. GitHub Milestone 與 CI 追蹤規範

* **Milestone `v1.0`（已結案）**：Issues `#1`、`#2`、`#3` 全數完成並隨 `v1.0.0`（`17fb07f`）發佈結案。
* **Milestone `v2.0`（進行中）**：按 Stage 1–4 追蹤 v2.0 各階段交付進度，所有 PR 以 `v2-dev` 為目標並自動觸發 `.github/workflows/{windows,macos,linux}.yml` 三平台回歸測試。
