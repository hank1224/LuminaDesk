# LuminaDesk — Linux 技術與建置指南（GNOME Shell 46–50 Wayland）

> **這份文件給開發者／自建者看**：記錄 Linux 原生殼的底層架構、GLSL Shader、systemd 服務與實機驗證流程。  
> 使用體驗、優缺點與前置提醒請見 [docs/platform-linux.md](../../docs/platform-linux.md)。

驗證環境：**Ubuntu 26.04.1 LTS · GNOME Shell 50.1 (Mutter 18) · Wayland 原生 HDR · NVIDIA RTX 3070 Ti (580.196.11)** 雙螢幕混搭（`DP-2` 2560×1440 @ 240Hz HDR ＋ `HDMI-1` 1920×1080 @ 60Hz SDR）。

---

## 核心技術架構

| 模組 | 實作方案 |
| :--- | :--- |
| **跨平台共核（SSoT）** | 與 Windows 共用 `core/color_spec.py`（[docs/hdr-sdr-spec.md](../../docs/hdr-sdr-spec.md) 唯一標準 `build_hdr_to_sdr_tonemap_vf()`、CWA 英文翻譯、`AlertState`）與 `core/collage_core.py`（1–6 張拼貼求解、Spatial RBF、WCAG AA、`RotationScheduler`、Fair Video Shuffle-Bag）。 |
| **桌面層掛載與多螢幕** | 原生 GNOME Shell 46–50 擴充（`platforms/linux/gnome-extension/luminadesk@local/`），於 `Main.layoutManager._backgroundGroup` 為每顆啟用螢幕建立獨立 `MonitorGalleryHost`，完整相容 Ubuntu DING 桌面圖示、Blur my Shell 與 Mission Control Overview。 |
| **GPU GLSL Shader** | `assets/shaders/luminadesk.glsl` 忠實移植自 `luminadesk.hlsl`，並於 Mutter 內部以 `Cogl.Pipeline` + `Cogl.Snippet`（`shaders.js`）繪製 8 錨點 Spatial Gaussian RBF 漸層（＋三角分布防色階抖動）與 8 張 Apple Liquid Glass 互動卡片（`regular` / `clear` / `frosted`、Snell 折射、微色散、WCAG AA 自適應暗底與游標追蹤高光邊框），搭配 `Clutter.OffscreenRedirect.ALWAYS` 離屏快取與 Uniform Dirty-Diff，60fps 影片播放時零重複重算靜態背景與玻璃。 |
| **真 16-bit 原生 HDR 照片** | 以 `ctypes` 直連 `libheif.so.1`（2 執行緒＋`MALLOC_ARENA_MAX=2`）解碼 Apple HEIC Display P3 ＋ HDR Gain Map；針對 HDR 螢幕透過 FFmpeg 純 16-bit planar 管線（`gbrp16le` → `mergeplanes=0x00010210:gbrap16le,premultiply=inplace=1` → `rgba64le`）逐卡輸出，並以 `St.ImageContent(RGBA_16161616_PRE)` ＋ `Clutter.ColorStateParams(P3, PQ)` 交由 Mutter 50 原生合成（對齊 BT.2408 `203.0 nits` 參考白與 EDID 峰值 headroom）。 |
| **原生 10-bit HDR 影片與 Boomerang** | `platforms/linux/core/video_linux.py` 透過單一隱藏 `mpv`（`--vo=gpu-next --hwdec=auto-safe --hidpi-window-scale=no` 1:1 實體像素、首幀就緒後自動 `win.minimize()` 徹底杜絕視窗重疊裁剪破圖）搭配 `Clutter.Clone` 與 `//!HOOK LINEAR` 線性光循環緩衝貼入拼貼格；HDR 螢幕自動以 Vulkan `waylandvk` + `wp_color_manager_v1` 直出 10-bit BT.2020 PQ（並於聚焦時顯示 `HDR` 徽章），短片（≤ 5s）自動編譯無聲往復 10-bit HDR / SDR Boomerang。 |
| **系統遙測與音樂** | `platforms/linux/core/collector_linux.py`（零外部 Python 依賴）：`/proc/stat` 1s 即時 CPU、`/sys/class/hwmon`（`k10temp`/`coretemp`）＋ `cpufreq` 時脈備援、`libnvidia-ml.so.1` NVML（＋AMD DRM sysfs 備援）、`playerctl` MPRIS 音樂與 CWA / MOENV / Open-Meteo 全英文氣象。 |
| **設定介面與頂部選單** | `platforms/linux/core/settings_ui_linux.py` 原生深色 GTK4 + Libadwaita (`Adw`) 全英文設定視窗，由 GNOME 頂部選單一鍵喚起，修改後透過 `ctrl/reload` ＋ `reload.req` 免重啟即時熱套用。 |

---

## 安裝、啟動、解除安裝與驗證指令

### 1. 安裝系統依賴（跨發行版）

| 發行版 | 完整依賴安裝指令（含選配 `libheif` / `playerctl`） |
| :--- | :--- |
| **Ubuntu / Debian** | `sudo apt install python3-pil python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 ffmpeg mpv libheif1 playerctl` |
| **Fedora**（若需完整 HEVC / `mpv`，請先啟用 RPM Fusion Free） | `sudo dnf install python3-pillow python3-gobject gtk4 libadwaita ffmpeg mpv libheif playerctl` |
| **Arch Linux / Manjaro / EndeavourOS** | `sudo pacman -S --needed python-pillow python-gobject gtk4 libadwaita ffmpeg mpv libheif playerctl` |

> **優雅降級說明**：
> - 未安裝 `playerctl` 時：音樂區塊自動顯示 `Unavailable`，不影響其餘遙測與相片牆，補裝後立即生效。
> - 未安裝 `libheif1` / `libheif` 時：Apple HEIC / HDR Gain Map 會嘗試退回 SDR 解碼器或略過 `.heic` 並記錄一次警告，其餘 `JPG / PNG / WebP / 影片` 皆正常運作。

### 2. 獨立路徑安裝、啟動與解除安裝

```bash
# 安裝獨立執行檔至 ~/.local/share/luminadesk、使用者設定至 ~/.config/luminadesk，
# 並複製 GNOME Shell 擴充與註冊 systemd --user 服務（安裝完成後可安全移動或刪除原始下載資料夾）
bash platforms/linux/scripts/install_linux.sh

# 啟動服務並啟用擴充
bash ~/.local/share/luminadesk/platforms/linux/scripts/start_linux.sh

# 執行自動化測試與端對端實機驗證
pytest tests/test_linux.py -v
python3 platforms/linux/scripts/verify_linux.py

# 完整解除安裝（保留 ~/.config/luminadesk 設定；加 --purge 連同設定一併移除）
bash ~/.local/share/luminadesk/platforms/linux/scripts/uninstall_linux.sh
```

### 常用控制指令

```bash
# 立刻換下一組相片／影片
python3 ~/.local/share/luminadesk/platforms/linux/core/photoframe_linux.py --next

# 切換目前播放影片聲音
python3 ~/.local/share/luminadesk/platforms/linux/core/photoframe_linux.py --toggle-mute

# 直接開啟 GTK4/Libadwaita 設定視窗
python3 ~/.local/share/luminadesk/platforms/linux/core/settings_ui_linux.py

# 檢視背景服務與 GNOME Shell 日誌
systemctl --user status luminadesk-collector.service luminadesk-gallery.service
journalctl --user -b /usr/bin/gnome-shell -p warning --no-pager -n 30
```

---

## v1.0 正式封裝評估（`.deb` vs `extensions.gnome.org`）

| 方案 | 優點 | 限制與結論 |
| :--- | :--- | :--- |
| **Debian / Ubuntu `.deb` 套件（v1.0 主力建議）** | 可於 `DEBIAN/control` 直接宣告 `Depends:`（`python3-pil`, `python3-gi`, `gir1.2-gtk-4.0`, `gir1.2-adw-1`, `ffmpeg`, `mpv`）與 `Recommends:`（`libheif1`, `playerctl`），單一 `apt install ./luminadesk_*.deb` 完成依賴解析與 `/usr/share/luminadesk` + `/usr/lib/systemd/user` 乾淨佈署，並由 GitHub Actions 自動建置。 | 僅涵蓋 Debian/Ubuntu 家族（Fedora / Arch 沿用獨立安裝腳本或社群 RPM / AUR）；系統層級擴充需將 UUID 自 `@local` 升級為正式網域 UUID（如 `luminadesk@hank1224.github.io`）。 |
| **GNOME Extensions (`extensions.gnome.org`, EGO)** | 可直接透過 GNOME Extension Manager 一鍵安裝／更新前端擴充。 | EGO **僅能發佈 JS 擴充本身**，無法打包或自動安裝 Python 背景服務、`systemd --user` 單元、`ffmpeg`、`mpv` 與 `libheif1`；且 EGO 審核嚴格限制 `session-modes: ["unlock-dialog"]`、外部指令呼叫與私密 `_backgroundGroup` 掛載。故不適合作為唯一發佈管道，待 v1.0 後端透過套件庫獨立發佈後再評估是否拆分上架。 |

完整三平台共享資料契約請參考 [docs/architecture.md](../../docs/architecture.md) 與 [docs/hdr-sdr-spec.md](../../docs/hdr-sdr-spec.md)。
