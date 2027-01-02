# Windows 11 — 使用體驗、優勢與取捨

> **這份文件給使用者看**：聚焦 Windows 11 實際用起來的強項、限制與前置提醒。  
> 若你想了解底層 D3D11 管線、腳本與開發操作，請見 [platforms/windows/README.md](../platforms/windows/README.md)。

---

## 一句話定位

**安靜、安全、通過 Smart App Control 驗證的 Windows 11 雙螢幕 HDR 原生桌面牆**——完整保留桌面圖示操作，並提供滑鼠靠近即發亮的液態玻璃質感。

---

## 你會喜歡的優點

- **下載解壓一鍵裝好、刪掉下載檔也不影響**：雙擊 `Install-LuminaDesk.cmd`（或執行 `scripts\install_windows.ps1`）會自動安裝至獨立目錄並建立開始功能表捷徑，裝完即可清空下載資料夾；想移除時也提供一鍵解除安裝。
- **裝起來放心、不相容問題少**：全程使用官方簽章元件，不會觸發 Windows 安全性封鎖，也不使用會衝突遊戲反作弊的驅動。
- **雙螢幕 HDR / SDR 亮度一致**：會自動配合你的 Windows HDR 亮度設定校準，主螢幕不偏暗，同時保留 iPhone 照片的 HDR 高光。
- **流暢的動態影片與玻璃互動**：硬體加速播放手機影片且低資源佔用；滑鼠掃過卡片與按鈕就有即時發亮的玻璃邊框回饋，也不會擋住桌面圖示。
- **媒體支援最完整**：只要 Windows 系統正在播放的音樂或影片（含瀏覽器、Spotify、Apple Music），左下角就能即時顯示。

---

## iCloud for Windows 設定圖文教學

Windows 無法像 macOS 一樣透過 PhotoKit 直接讀取雲端圖庫，必須由 **Microsoft Store 版 iCloud for Windows** 將相簿同步至本機資料夾。要完整發揮 LuminaDesk 的 **Display P3 廣色域、Apple HDR 高光與流暢影片播放**（並相容雙系統 Linux 讀取），請依照以下兩步完成設定：

> [!CAUTION]
> **不熟悉 iCloud 同步機制必讀：請勿刪除或移動此資料夾內的檔案！**  
> **iCloud 照片是「雙向同步」，不是單向備份。** 一旦你在 Windows 電腦上把 `iCloud Photos\Photos` 裡的照片或影片刪除、剪下或覆蓋，**你的 iPhone、iPad 與 iCloud 雲端上的原檔也會一併被刪除**！  
> 請把這個資料夾當作「唯讀相片來源」看待，平常不要去動裡面的檔案（LuminaDesk 全程僅唯讀開啟，絕不會修改或刪除你的任何相片）。

### 步驟一：開啟 iCloud App 的「照片設定」

打開 **iCloud for Windows** → 點選 **iCloud 照片** 右側箭頭進入「**照片設定**」，參考下圖確認四個項目：

<p align="center">
  <img src="../assets/demo/guide_icloud_win.png" alt="iCloud for Windows 照片設定參考畫面" width="680">
</p>

| 設定項目 | 建議狀態 | 具體意義 | 若沒開啟／沒設好會怎樣 |
| :--- | :---: | :--- | :--- |
| **1. iCloud 照片** | ✅ **開啟** | 啟用與 Apple 伺服器的相片庫同步 | 資料夾內不會同步任何照片／影片 |
| **2. 同步資料夾路徑** | 自訂（大容量建議放 **D 槽** 等資料碟） | 指定本機存放相簿的資料夾位置 | 相簿若達數十～數百 GB 放預設 C 槽容易塞爆系統碟；獨立放資料碟也更方便雙系統 Linux 唯讀掛載 |
| **3. 下載高效率格式照片和影片** | ✅ **勾選**<br>*(灰掉且已勾選屬正常)* | 下載 iPhone 原始 **HEIC（含 Display P3 與 Apple HDR Gain Map）** 與 **HEVC** 影片 | **不會報錯，但畫質降級**：iCloud 會轉檔成一般 8-bit JPEG，**永久失去 Apple HDR 高光與 `HDR` 徽章**、檔案體積反而大 1.5–2 倍。<br>*(註：勾選下方「下載 HDR 影片」或系統已裝 HEIF/HEVC 擴充時，此選項會自動鎖定為已勾選，屬正常現象)* |
| **4. 下載 HDR 影片** | ✅ **建議勾選** | 下載原始 **10-bit HLG / Dolby Vision** `.MOV` 影片 | 不勾會下載 8-bit SDR 轉檔版（純 SDR 螢幕且不想裝 FFmpeg 時也可用，但若日後使用 HDR 螢幕或雙系統 Linux 就無法點亮 10-bit 原生 HDR 影片） |

### 步驟二：在檔案總管開啟離線完整下載（「永遠保留在此裝置上」）

這一步**不在 iCloud App 視窗內**，必須到 Windows 檔案總管操作：

1. 打開 **檔案總管（File Explorer）**，前往步驟一設定的 `iCloud Photos` 上層資料夾，找到裡面的 **`Photos`（照片）** 資料夾。
2. 在 **`Photos`（照片）** 資料夾上按 **滑鼠右鍵** → 點選 **「永遠保留在此裝置上（Always keep on this device）」** 直到左側出現勾選符號（如下圖）：

   <p align="center">
     <img src="../assets/demo/guide_icloud_offline_win.png" alt="Windows 檔案總管右鍵勾選 Always keep on this device 示意圖" width="380">
   </p>

3. 等待 Windows 與 iCloud 在背景把照片／影片下載至本機硬碟——你可以在檔案總管的「狀態」欄位確認進度：
   - ☁️ **藍色雲朵（僅在雲端）**：尚未下載，只是佔位連結（Windows 離線時無法讀取，Linux 雙系統則完全無法讀取）。
   - 🔄 **雙箭頭（同步中）**：正在下載至本機。
   - 🟢 **實心綠色勾勾（永遠可用於此裝置）**：已完整下載至本機磁碟，**最佳狀態**！

> [!TIP]
> **還沒全部下載完成前就可以先開 LuminaDesk！**  
> LuminaDesk 內建輕量過渡保護：掃描時會自動辨識並安全略過尚未下載完成的雲端佔位符（**絕不會**觸發卡頓或背景偷下載），優先輪播已下載完成的本機照片，並於背景每分鐘自動偵測新下載完畢的相片補入；若初期 0 張已下載，則會暫時顯示內建示範圖庫，同時在 **Settings 視窗** 的 `Photo Folder` 下方清楚提示目前剩餘的雲端佔位檔數量。

---

## 其他使用前要知道的限制與提醒

| 項目 | 說明與建議 |
| :--- | :--- |
| **工作列全透明限制** | 在 Windows 11 26H2 上，內建的毛玻璃（`Acrylic`）可以正常運作；但「完全透明」會被系統覆寫，若有需求建議另外搭配官方商店的 **TranslucentTB**。 |
| **真實 CPU 溫度（選配）** | 預設會顯示 CPU 即時時脈（GHz），完全免裝驅動；若想顯示 AMD Ryzen（Family 17h/19h/1Ah）的真實 `°C` 核心溫度，需額外同意執行一次管理員安裝步驟（`scripts\setup_pawnio.ps1`）。 |
| **10-bit HDR 影片色調還原（選配）** | 內建即可播放大多數手機影片；若已勾選 iCloud「下載 HDR 影片」且在一般 SDR 螢幕上希望色彩還原更精準，建議選配安裝 FFmpeg（`winget install --id Gyan.FFmpeg -e --source winget`）。 |
