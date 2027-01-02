# AGENTS.md — LuminaDesk Automated Setup & Operations Runbook

> **Audience**: AI Coding Agents (Antigravity, Claude Code, Cursor, Codex, Gemini CLI).  
> Human users are directed to [README.md](README.md). Follow this runbook step-by-step when asked to install, configure, troubleshoot, or verify **LuminaDesk**.  
> **v2.0 Branch Notice (`v2-dev`)**: You are on the isolated **v2.0 development branch**. Before making any architectural or widget-system changes, strictly read [docs/specs/v2-modular-widgets.md](docs/specs/v2-modular-widgets.md) and [docs/development-workflow.md](docs/development-workflow.md). Never merge `v2-dev` into `main` (v1.0 track) prematurely.

---

## 1. Hard Safety & Environment Constraints (Read First)

1. **Windows 11 Smart App Control (SAC) Compliance**:
   - **NEVER** compile or run unsigned local `.exe` / `.dll` binaries (e.g., `rustc`, `cl.exe`, PyInstaller, or unsigned `uv` shims), as SAC blocks them with `0xc0e90002` / error `4551`.
   - **ALWAYS** use the official PSF-signed **Python 3.12** installer from python.org (`py -3.12 -m venv .venv`).
2. **Anti-Cheat & Driver Safety**:
   - **NEVER** install or load `WinRing0` (conflicts with Riot Vanguard / EAC and triggers Defender).
   - For AMD Ryzen real CPU temperature (`Tctl`), use **ONLY** Microsoft WHQL-signed **PawnIO** (`scripts/setup_pawnio.ps1`), which runs cleanly under a SYSTEM Scheduled Task without UAC popups or 12-hour limits.
   - Without PawnIO, LuminaDesk natively displays driverless CPU clock speed (`GHz`) via `powrprof.dll` — never block installation on driver setup.
3. **Privacy & Git Hygiene**:
   - **NEVER** commit `config/settings.json`, `config/api_keys.json`, personal photo paths, personal GPS coordinates, or screenshots containing user photos.
   - Keep `config/settings.example.json` and `config/api_keys.example.json` free of secrets/PII.
4. **Windows Shell Rules**:
   - Remember Windows PowerShell 5.1 does not support `&&`; chain commands with `;` and check `$LASTEXITCODE`.
   - `winget` user-scope packages must be run in a **non-admin** PowerShell; PawnIO installation requires an **Administrator** PowerShell.

---

## 2. Step-by-Step Windows 11 Installation Procedure

### Step 1 — Standalone One-Click Install (Recommended for End Users)
For ordinary users downloading a Release ZIP (`LuminaDesk-vX.Y.Z-windows.zip`) or cloning into Downloads, run the SAC-compliant standalone installer (non-admin PowerShell):
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_windows.ps1
```
This automatically:
- Verifies an official PSF-signed **Python 3.12** (checking Authenticode signature) or installs `Python.Python.3.12` via `winget`.
- Deploys immutable runtime files to `%LOCALAPPDATA%\LuminaDesk\app`, strips Mark-of-the-Web (`Unblock-File`), creates `.venv`, and installs signed wheels (`requirements.txt`).
- Initializes/migrates user config to `%LOCALAPPDATA%\LuminaDesk\config\settings.json` (never overwrites existing user settings).
- Creates Start Menu shortcuts (`LuminaDesk`, `LuminaDesk Settings`, `Uninstall LuminaDesk`), registers `HKCU\...\Run\LuminaDesk`, and launches LuminaDesk so the downloaded folder can be safely moved or deleted afterward.

For **developer in-place setup** inside a git clone (with `pytest`), pass `-InPlace -Dev -NoAutostart -NoShortcuts -NoLaunch`:
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_windows.ps1 -InPlace -Dev -NoAutostart -NoShortcuts -NoLaunch
```
To cleanly uninstall standalone installs (preserves `%LOCALAPPDATA%\LuminaDesk\config` unless `-Purge` is added):
```powershell
powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\LuminaDesk\app\scripts\uninstall_windows.ps1"
```

### Step 2 — Discover User's Photo Folder & Personalize `settings.json`
1. Config location: `%LOCALAPPDATA%\LuminaDesk\config\settings.json` (standalone install) or `config\settings.json` (dev in-place checkout).
2. Probe common local **iCloud Photos** directories (read-only check):
   - `$env:USERPROFILE\Pictures\iCloud Photos\Photos`
   - `D:\Pictures\iCloud Photos\Photos`
   - `D:\Photos\iCloud Photos\Photos`
   - `$env:USERPROFILE\Pictures`
   - **Important iCloud for Windows prerequisites**: Remind the user to:
     1. In **iCloud for Windows → Photos Settings**, enable **"Download High Efficiency format photos and videos"** (preserves HEIC Display P3 + Apple HDR Gain Map; grayed-out checked is normal) and optionally **"Download HDR videos"** (recommended for HDR displays / Linux dual-boot).
     2. In Explorer, right-click the **iCloud Photos\Photos** folder → enable **"Always keep on this device" (永遠保留在此裝置上)** and wait for the solid green check so files are real local copies rather than cloud placeholders (LuminaDesk skips unhydrated placeholders safely and re-scans every 60s during download).
     3. Warn that **iCloud Photos is two-way sync**: deleting files inside that PC folder also deletes them from iPhone/iCloud — never delete or move files inside it (LuminaDesk is strictly read-only).
3. Ask the user concisely to confirm:
   - Which photo/iCloud folder path to use (or keep built-in `assets/demo/photos` for a quick test).
   - Multi-monitor layout preference (`DISPLAY1`: `hud_and_gallery`, `DISPLAY2`: `gallery_only` with zero HUD/zero whitespace, or `off`; independent vs synced groups).
   - Weather coordinates (latitude/longitude) — works zero-key globally via **Open-Meteo**; if the user is in Taiwan and wants CWA + MOENV AQI/PM2.5, copy `config/api_keys.example.json` to `api_keys.json` in the config directory and let the user fill in their own keys locally.
   - Whether to enable Windows login auto-start (`HKCU\Software\Microsoft\Windows\CurrentVersion\Run\LuminaDesk`).

### Step 3 — Automated Self-Verification (Mandatory Before Launch in Dev Mode)
Run the unit test suites and the end-to-end GPU visual verification script:
```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_core.py tests\test_windows_install.py -v
.\.venv\Scripts\python.exe scripts\verify_visual_win.py
```
**Pass criteria**:
- All tests in `tests/test_core.py` and `tests/test_windows_install.py` pass (`0` failures).
- `verify_visual_win.py` exits `0` and logs:
  - Per-monitor HDR calibration (`SDR=XXXnits (X.XXx)` on HDR monitors, `1.00x` on SDR monitors).
  - `gallery_only` monitors have `hud_rect=[0, 0, 0, 0]`.
  - `%LOCALAPPDATA%\LuminaDesk\cache\verify_zorder.json` confirms `[Z=0] SHELLDLL_DefView` sits **above** all `LuminaDeskHost` (`transparent: true`) windows.
  - Backbuffer screenshots `verify_DISPLAY*.png` are generated cleanly.

### Step 4 — Optional Enhancements
- **AMD Ryzen Real CPU Temperature (`Tctl`)**: Check compatibility first (`powershell -ExecutionPolicy Bypass -File .\scripts\setup_pawnio.ps1 -CheckOnly` — non-admin). Supported on AMD Ryzen Family 17h/19h/1Ah (non-supported CPUs skip download and keep driverless CPU Clock GHz). On supported AMD CPUs, run ONCE in an **Administrator PowerShell** (verifies pinned SHA-256 + Authenticode signature of `PawnIO_setup.exe` v2.2.0 and `PawnIOLib.dll`):
  ```powershell
  powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\LuminaDesk\app\scripts\setup_pawnio.ps1"
  ```
- **10-bit HLG / Dolby Vision HDR Video Tonemapping**: Native Windows Media Foundation (`video_win.py`) already plays `.MOV` / `.MP4` with zero external tools. For 10-bit HDR video tonemapping, optionally install FFmpeg in a **non-admin** PowerShell:
  ```powershell
  winget install --id Gyan.FFmpeg -e --source winget
  ```
- **Fully Transparent Win11 26H2 Taskbar**: Built-in `Acrylic` works natively on Win11 26H2 (`Build 26300`); for full `Clear` transparency (which Win11 26H2 XAML overrides), recommend keeping LuminaDesk taskbar on `default` and pairing with Microsoft Store signed **TranslucentTB**.

---

## 3. Troubleshooting Cheat Sheet for Agents

| Symptom | Diagnostic File / Check | Fix |
| :--- | :--- | :--- |
| App didn't appear after boot | `%LOCALAPPDATA%\LuminaDesk\cache\luminadesk.log` | Verify `HKCU\...\Run\LuminaDesk` points to `.venv\Scripts\pythonw.exe` + `core\gpu_shell.py`. |
| Desktop icons / right-click blocked | `%LOCALAPPDATA%\LuminaDesk\cache\verify_zorder.json` | Confirm `LuminaDeskHost` has `WS_EX_TRANSPARENT` and sits below `SHELLDLL_DefView` with DirectComposition `topmost=False`. |
| HDR monitor looks dimmer than SDR | `luminadesk.log` (`SDR=...nits`) | Ensure `gpu_shell.py` passes `sdr_white_scale = sdr_white_nits / 80.0` to all 4 HLSL passes; user can also toggle `HDR 輸出` in Settings. |
| Music text shows garbled CJK | `core/smtc_win.py` | Must use UTF-8 Base64 (`B64:...`) over PowerShell stdout to bypass Windows OEM codepages (CP950/CP932). |
| Settings changes don't apply | `%LOCALAPPDATA%\LuminaDesk\cache\reload.req` | Ensure running `gpu_shell.py` sees `reload.req` and `photoframe_win.py` receives `ctrl/cmd_*.txt` (`reload`). |

---

## 4. Platform Expansion & Color Pipeline Guidelines (macOS & Linux)

When implementing the **macOS** (`platforms/macos/`) or **Linux** (`platforms/linux/`) native GPU shells, or modifying video/photo color handling:
- **Strictly adhere to [docs/hdr-sdr-spec.md](docs/hdr-sdr-spec.md)** — never change HDR→SDR tonemapping parameters (`npl=130, hable, desat=0, iec61966-2-1, m=gbr:r=pc`), duplicate filter strings across files, or relax the output-aware `HDR` badge contract without updating the spec and passing `test_hdr_video_sdr_tonemap_baseline_and_parity`.
- Preserve the exact JSON contracts in [docs/architecture.md](docs/architecture.md) (`state.json`, `frame_<monitor>.json`, and `library_health.json` including the Win/Linux cloud-placeholder zero-hydration & demo-fallback rules).
- Port `assets/shaders/luminadesk.hlsl` faithfully to Metal (`luminadesk.metal`) or GLSL so Apple Liquid Glass refraction, WCAG AA tint floors, linear-light card dimming, and spatial RBF gradients remain visually identical across all three platforms.

---

## 5. Step-by-Step macOS Setup & Operations Procedure (Apple Silicon)

### Step 1 — Verify Command Line Tools (No Full Xcode Required)
```bash
git clone https://github.com/hank1224/LuminaDesk.git
cd LuminaDesk
swift --version
```
If `swift` is missing, prompt the user to run `xcode-select --install`.

### Step 2 — Run Automated Build, Tests & Metal Verification
```bash
bash platforms/macos/scripts/verify_macos.sh
```
**Pass criteria**:
- All Swift Testing unit tests pass (`13/13`, `0` failures).
- Release bundle `platforms/macos/build/LuminaDesk.app` builds and ad-hoc signs cleanly.
- All 9 Metal pipeline states compile, 3-mood offscreen verification passes, and `EDR Orientation Check: PASS`.

### Step 3 — Launch & Grant Photos Permission
```bash
open platforms/macos/build/LuminaDesk.app
```
- Optional flags: `--demo` (built-in 9 demo photos, no TCC prompt), `--open-settings` (opens dark Settings window immediately).
- **TCC Note**: Rebuilding with ad-hoc signing changes the app's CDHash, so macOS will ask for **Photos** access once again via **Settings… → `Grant Photos Access`**.
- Optional Taiwan weather stations: copy `config/api_keys.example.json` to `config/api_keys.json` (gitignored) and let the user fill in `cwa_api_key`, `moenv_api_key`, and station names locally; otherwise Open-Meteo works automatically with zero keys.

### Step 4 — macOS Troubleshooting Cheat Sheet

| Symptom | Diagnostic File / Check | Fix |
| :--- | :--- | :--- |
| App falls back to 9 demo photos | `~/Library/Caches/LuminaDesk/cache/luminadesk.log` | Ad-hoc rebuild reset CDHash; click `Settings… → Grant Photos Access` once. |
| External HDR monitor dims next to video | `frame_DISPLAY*.json` + `NativeMediaWallView.swift` | Ensure multi-card frames use `.constrainedHigh` (`.high` only when `totalCards == 1`), `contentContainer.alphaValue = 1.0`, and finished `AVPlayerLayer` is removed from superlayer. |
| Video stops on poster with `Replay Video` | `btn_audio` HUD button | Intentional for iCloud-only streaming clips (plays 1× then returns to poster to avoid wasting bandwidth); local videos loop seamlessly. |
| High idle CPU in telemetry | `sample` on `LuminaDesk` | Confirm `IOHIDThermalReader` caches up to 4 `PMU tdie` sensors and throttles sampling to every 3 seconds with balanced CF ownership. |

---

## 6. Step-by-Step Linux Setup & Operations Procedure (Ubuntu / GNOME Shell 46–50 Wayland)

### Step 1 — Verify System Packages (Zero pip runtime deps required)
```bash
git clone https://github.com/hank1224/LuminaDesk.git
cd LuminaDesk
python3 -c "import PIL, gi; gi.require_version('Gtk', '4.0'); gi.require_version('Adw', '1')"
which ffmpeg ffprobe mpv playerctl
```
If any package is missing:
- Ubuntu / Debian: `sudo apt install python3-pil python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 ffmpeg mpv libheif1 playerctl`
- Fedora: `sudo dnf install python3-pillow python3-gobject gtk4 libadwaita ffmpeg mpv libheif playerctl` (enable RPM Fusion Free if `ffmpeg`/`mpv`/HEVC are missing)
- Arch Linux: `sudo pacman -S --needed python-pillow python-gobject gtk4 libadwaita ffmpeg mpv libheif playerctl`

(`libheif1`/`libheif` and `playerctl` are optional and degrade gracefully if omitted.)

### Step 2 — Run Automated Linux & Color-Spec Tests
```bash
uv venv --python /usr/bin/python3 --system-site-packages .venv
uv pip install --python .venv/bin/python pytest
.venv/bin/python -m pytest tests/test_linux.py -v
```
**Pass criteria**:
- All tests in `tests/test_linux.py` pass (`0` failures), including live FFmpeg 10-bit HLG / PQ / 8-bit SDR swatch checks and `docs/hdr-sdr-spec.md` SSoT parity.

### Step 3 — Standalone Install, Configure Monitors, and Launch
```bash
bash platforms/linux/scripts/install_linux.sh
bash ~/.local/share/luminadesk/platforms/linux/scripts/start_linux.sh
```
- `install_linux.sh` installs standalone runtime files to `~/.local/share/luminadesk/` and user config to `~/.config/luminadesk/settings.json` (migrating any existing repo `config/settings.json` / `config/api_keys.json` once and removing legacy `repo_root`), so the cloned repo can be moved or deleted afterwards.
- Note: On a fresh GNOME Wayland session where `luminadesk@local` did not previously exist in `~/.local/share/gnome-shell/extensions/`, GNOME Shell may require a one-time log-out/log-in before `gnome-extensions enable luminadesk@local` discovers it.
- To personalize monitors (e.g., `HDMI-1` = `hud_and_gallery`, `DP-2` = `gallery_only`), photo folder, or optional read-only NTFS `disk_uuid` + `relative_dir`, edit `~/.config/luminadesk/settings.json` or open the native GTK4 Settings UI:
  ```bash
  python3 ~/.local/share/luminadesk/platforms/linux/core/settings_ui_linux.py
  ```
- To cleanly remove all systemd services, GNOME extension files, `gsettings` entries, runtime files, and cache (add `--purge` to also delete `~/.config/luminadesk/`):
  ```bash
  bash ~/.local/share/luminadesk/platforms/linux/scripts/uninstall_linux.sh
  ```

### Step 4 — End-to-End Live Verification
```bash
python3 platforms/linux/scripts/verify_linux.py
```
**Pass criteria**:
- Telemetry reports live CPU, RAM, hwmon temp / clock, NVML GPU/VRAM, and 100% ASCII English weather description.
- Per-monitor `frame_<connector>.json` confirms `gallery_only` monitors have `hud_rect_phys == {0,0,0,0}` and `scrim_max_alpha == 0.0`.
- Live `Shell.Screenshot` capture succeeds for every active monitor with `gpu_shaders_active == True`, `8` Liquid Glass cards on `hud_and_gallery`, `0` on `gallery_only`, PQ `ColorState` on HDR photo cards (and `video_minimized == True` + BT.2020 PQ `ColorState` when native HDR video plays), and zero `luminadesk` errors in `journalctl`.

### Step 5 — Linux Troubleshooting Cheat Sheet

| Symptom | Diagnostic File / Check | Fix |
| :--- | :--- | :--- |
| Extension not listed by `gnome-extensions list` | `~/.local/share/gnome-shell/extensions/luminadesk@local` | Verify directory was copied by `install_linux.sh` (never symlinked); on Wayland, log out & back in once so GNOME Shell scans newly added extensions. |
| HDR photos look washed out or SDR | `~/.cache/luminadesk/verify_state.json` | Ensure display has HDR enabled (`color-mode: 1` in Mutter DisplayConfig) and `libheif1` + `ffmpeg` are installed. Never use `mpv` or `rgb48le`/`alphamerge` for static HDR photos. |
| HDR video lacks `HDR` badge or overlaps glitch | `verify_state.json` (`video_minimized`, `video_pq_bt2020`) | Re-run `install_linux.sh` so `~/.local/share/gnome-shell/extensions/luminadesk@local/` matches the repo, then log out & back in once so GNOME Shell reloads the ESM modules. |
| Desktop icons / right-click blocked | `videoBridge.js` (`isActorOnDesktop`) | All LuminaDesk actors in `_backgroundGroup` must remain `reactive: false`; interaction uses DING-piercing `global.get_pointer()` polling. |
| Settings changes don't hot-reload | `~/.cache/luminadesk/reload.req` + `ctrl/` | Confirm `luminadesk-gallery.service` is running and `luminadesk@local` is enabled. |
