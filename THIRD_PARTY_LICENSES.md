# Third-Party Licenses & Notices

LuminaDesk itself is licensed under the [MIT License](LICENSE).  
This repository also bundles third-party assets that remain governed by their respective licenses:

## 1. PawnIO AMD Ryzen Module (`assets/pawnio/`)

- **Files**: `assets/pawnio/AMDFamily17.bin`
- **Project**: [PawnIO / PawnIO.Modules](https://github.com/namazso/PawnIO.Modules)
- **License**: GNU Lesser General Public License v2.1 (LGPL-2.1) — full license text included in [`assets/pawnio/COPYING`](assets/pawnio/COPYING).
- **Usage**: Optional signed sensor module loaded dynamically via `PawnIOLib.dll` on Windows for AMD Ryzen (Family 17h / 19h / 1Ah) CPU temperature telemetry.

## 2. Bundled Fonts (`assets/fonts/`)

| Font Family | Files | Upstream License |
| :--- | :--- | :--- |
| **Carlito** | `Carlito-Regular.ttf`, `Carlito-Bold.ttf` | SIL Open Font License 1.1 (OFL-1.1) |
| **League Spartan** | `league-spartan.bold.ttf` | SIL Open Font License 1.1 (OFL-1.1) |
| **Metropolis** | `Metropolis Light.ttf`, `Metropolis Medium.ttf`, `Metropolis Extra Bold.ttf`, `Metropolis Black.ttf` | Unlicense / Public Domain (original Metropolis typeface by Chris Simpson) |
| **YuPearl (圓珍珠體)** | `YuPearl-Regular.ttf`, `YuPearl-Medium.ttf`, `YuPearl-SemiBold.ttf` | SIL Open Font License 1.1 (OFL-1.1) |

## 3. Runtime & Optional External Dependencies (Not Bundled)

- **Python packages (Windows)**: `Pillow` (MIT-CMU), `pillow-heif` (BSD-3-Clause, wrapping `libheif` LGPL-3.0).
- **System tools (Linux / optional Windows)**: `FFmpeg` (LGPL/GPL), `mpv` (GPL-2.0+/LGPL-2.1+), `libheif` (LGPL-3.0), `playerctl` (LGPL-3.0), `GTK4` / `Libadwaita` (LGPL-2.1+).
