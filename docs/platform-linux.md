# Linux（Ubuntu GNOME Wayland）— 使用體驗、優勢與取捨

> **這份文件給使用者看**：聚焦 Linux（Ubuntu 26.04 / GNOME Shell 46–50 Wayland）實際用起來的強項、限制與前置提醒。  
> 若你想了解底層 GLSL Shader、GNOME 擴充架構、systemd 服務與除錯細節，請見 [platforms/linux/README.md](../platforms/linux/README.md)。

---

## 一句話定位

**專為現代 Linux Wayland HDR 桌面打造的零外掛依賴原生相片牆**——直接在 GNOME Shell / Mutter GPU 合成管線內呈現真 16-bit Display P3 PQ 原生 HDR、Apple Liquid Glass 液態玻璃、1–6 張拼貼與嵌入式動態影片／Boomerang。

---

## 你會喜歡的優點

- **真 16-bit 原生 HDR 照片＋10-bit 原生 HDR 影片**：透過 GNOME Shell 50 / Mutter 18 原生 `Clutter.ColorStateParams(P3, PQ)` 與 Wayland `wp_color_manager_v1` 10-bit Vulkan PQ 直出，讓支援 HDR 的 OLED／Mini-LED 螢幕（如 240Hz HDR 螢幕）直接綻放 iPhone Apple HDR Gain Map 照片與 Dolby Vision / HLG / PQ 影片高光，同時讓一般 SDR 螢幕維持自然準確的 sRGB 色彩，兩顆螢幕互不干擾（設定視窗可隨時在 `Auto (Native HDR)` 與 `SDR Tonemap` 間切換）。
- **GPU 液態玻璃與零色階漸層**：背景空間漸層與 8 張 HUD 液態玻璃卡片（`regular` / `clear` / `frosted`）直接在 GPU GLSL 即時計算並套用三角分布防色階抖動，不寫入大型 PNG 耗損 SSD，並隨游標即時產生邊緣高光與卡片輕浮回饋。
- **雙螢幕靈活分工＋跨螢幕點選**：可自由為每顆螢幕獨立選擇「儀表板＋照片牆」、「純照片滿版牆（零留白）」或「關閉（保留系統桌布／外部動態桌布）」。點擊任一螢幕的照片，左側 Photo Info 卡片會即時同步更新，並嚴格依照該螢幕是否為真 HDR 決定是否顯示 `HDR` 徽章。
- **原生深色 GTK4 / Libadwaita 設定視窗與頂部選單**：點一下 GNOME 頂部狀態列的 LuminaDesk 圖示即可開設定、換下一組、切換影片聲音、互換雙螢幕模式或暫停輪播，所有變更免重啟即時套用。
- **零外部 Python 套件、原生硬體感測**：直接讀取 `/proc`、`/sys/class/hwmon`（`k10temp` / `coretemp`）、`libnvidia-ml.so.1`（NVIDIA NVML）、`libheif.so.1` 與 MPRIS 音樂，免裝 `sudo` 驅動或背景 WebView。

---

## 使用前要知道的限制與提醒

| 項目 | 說明與建議 |
| :--- | :--- |
| **桌面環境支援** | 目前主力原生支援 **GNOME Shell 46–50（Wayland）**（已於 Ubuntu 26.04.1 LTS + GNOME Shell 50.1 雙螢幕實機驗證）。其他合成器（Hyprland / Sway / KDE Plasma `wlr-layer-shell`）可透過共享的 `state.json` / `frame_<monitor>.json` 契約接入。 |
| **iCloud 相片來源（雙系統使用者友善）** | Linux 沒有官方 iCloud 用戶端，可直接指向任意本機相片資料夾；若為 Windows＋Linux 雙系統使用者，亦可在 `~/.config/luminadesk/settings.json` 設定 `disk_uuid` 與 `relative_dir`，LuminaDesk 會自動以**唯讀模式**（`udisksctl mount -o ro`）安全掛載 Windows NTFS 相片槽，免 `sudo` 且不傷 Windows 檔案系統（詳細雙系統前置請見下方圖文提醒）。 |
| **獨立安裝與乾淨移除** | `install_linux.sh` 會將執行檔獨立安裝至 `~/.local/share/luminadesk/`、使用者設定獨立存放在 `~/.config/luminadesk/`，安裝完成後即可安全移動或刪除原始下載資料夾；日後執行 `uninstall_linux.sh`（或加 `--purge` 連同設定清除）即可完整停用並移除所有服務、擴充與 `gsettings` 項目。 |
| **桌布動態影片與全螢幕省電** | 內建以硬體解碼 `mpv` 在拼貼卡片內直接播放原生 10-bit PQ HDR／SDR 影片與 IG 風格 Boomerang 短片（視窗覆蓋時透過隱藏最小化機制維持零破圖）；被全螢幕／最大化視窗蓋住或鎖屏時，該螢幕會自動暫停影片並**凍結輪播倒數**，回到桌面再給予 15 秒緩衝期。 |
| **首次啟用 GNOME 擴充** | 若為全新安裝擴充套件，GNOME Wayland 可能需要登出重登一次讓 GNOME Shell 掃描新加入的 `luminadesk@local` 目錄，之後即可由 `gnome-extensions enable luminadesk@local` 或頂部選單隨時切換。 |

---

## 雙系統讀取 Windows iCloud NTFS 相片庫必要前置

Linux 核心的 `ntfs3` / `ntfs-3g` 驅動**無法呼叫 Windows Cloud Filter 喚回雲端佔位符**，因此在 Windows 端完成離線下載是雙系統順暢運作的必要條件：

1. **先回到 Windows 完成 iCloud 兩步設定**（完整說明見 [Windows iCloud 圖文教學](platform-windows.md#icloud-for-windows-設定圖文教學)）：
   - 在 iCloud 照片設定中確認勾選「**下載高效率格式照片和影片**」與「**下載 HDR 影片**」，切到 Linux 後才能完整啟用 16-bit Display P3 PQ HDR 照片與 10-bit PQ HDR 影片。
   - 在 Windows 檔案總管右鍵 `iCloud Photos\Photos` 資料夾 → 勾選 **「永遠保留在此裝置上（Always keep on this device）」**，並等到狀態圖示變成**實心綠勾**再關機切回 Linux（同時建議關閉 Windows 快速啟動以避免 NTFS 處於休眠鎖定狀態）：

   <p align="center">
     <img src="../assets/demo/guide_icloud_offline_win.png" alt="Windows 檔案總管右鍵勾選 Always keep on this device 示意圖" width="360">
   </p>

2. **切勿刪除同步資料夾內檔案**：iCloud Photos 是**雙向同步**，在 Windows 刪除檔案會同步移除 iPhone 與雲端原檔；Linux 端 LuminaDesk 會自動以**唯讀模式（`ro`）**掛載 NTFS 分區，完全不會更動你的相片槽。
3. **尚未下載完成或無圖時的自動防呆**：LuminaDesk 會自動透過唯讀 `system.ntfs_attrib` xattr 與檔頭檢查跳過尚未下載完的 Windows 雲端佔位符；若整個資料夾目前 0 張可讀檔（或 NTFS 尚未掛載），會自動優雅退回內建示範圖庫避免黑畫面，並將狀態記錄於 `~/.cache/luminadesk/library_health.json` 與 GTK4 設定視窗中（完整跨平台契約見 [docs/architecture.md](architecture.md#23-library_healthjson-與無圖雲端佔位檔過渡防呆規範windows--linux-共通)）。
