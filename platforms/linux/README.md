# LuminaDesk — Linux 平台藍圖（規劃中）

本目錄預留給 **Linux（Wayland / X11）** 原生桌面殼，與 Windows / macOS 共用同一套 `state.json` / `frame_<monitor>.json` 資料契約與 Apple Liquid Glass Shader 數學公式。

## 規劃技術棧

| 模組 | 規劃方案 |
| :--- | :--- |
| **桌面層掛載** | Wayland：`wlr-layer-shell`（`ZWLR_LAYER_SHELL_V1_LAYER_BACKGROUND`，支援 Hyprland / Sway / KDE Plasma）或 GNOME Shell 桌面層擴充；X11：`_NET_WM_WINDOW_TYPE_DESKTOP`。 |
| **GPU 渲染與 Shader** | GTK4 `GtkGLArea` / OpenGL 4.5 或 Vulkan，將 `assets/shaders/luminadesk.hlsl` 移植為 GLSL（Dual-Kawase + Apple Liquid Glass + 空間漸層 + Triangular-PDF Dither）。 |
| **HEIC / HDR 圖片** | `pillow-heif` (`libheif`) 保留 Display P3 與 Apple HDR Gain Map；於支援 `wp_color_management_v1` 的合成器輸出原生 HDR。 |
| **動態影片播放** | `libmpv`（`vo=gpu-next`）或 GStreamer VA-API / NVDEC 硬體解碼。 |
| **系統監控與溫度** | `/proc/stat`、`/proc/meminfo`、`/sys/class/hwmon`（`k10temp` / `coretemp`）、`libnvidia-ml.so.1`（NVIDIA NVML）與 `MPRIS` D-Bus 音樂介面。 |
| **開機自啟動** | `systemd --user` unit 或 XDG Autostart（`~/.config/autostart/luminadesk.desktop`）。 |

完整三平台契約請參考 [docs/architecture.md](../../docs/architecture.md)。
