#!/usr/bin/env python3
"""LuminaDesk v2.0 OS-Idiomatic Workspace Paths, Safe Subpath Guards & Clean Initialization.

Strictly follows docs/specs/v2-modular-widgets.md §5 and §10.1:
- User workspace is completely decoupled from the immutable core engine install directory.
- v2.0 starts clean directly inside WORKSPACE_DIR (no v1 legacy config migration or baggage).
- Existing v2.0 user files inside WORKSPACE_DIR are NEVER overwritten on upgrade/init.
- Pure Python standard library only (100% Smart App Control compliant).
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from typing import Any

SCHEMA_VERSION = 2
ENGINE_VERSION = "2.0.0"


def detect_os_name(platform_str: str | None = None) -> str:
    """Normalize sys.platform into canonical spec platform name ('windows'|'macos'|'linux')."""
    p = (platform_str or sys.platform).lower()
    if p.startswith("win"):
        return "windows"
    if p == "darwin" or p.startswith("mac"):
        return "macos"
    return "linux"


def default_workspace_dir(os_name: str | None = None, env: dict[str, str] | None = None) -> Path:
    """Return canonical WORKSPACE_DIR per docs/specs/v2-modular-widgets.md §5."""
    target = detect_os_name(os_name) if os_name else detect_os_name()
    environ = os.environ if env is None else env
    if target == "windows":
        base = environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "LuminaDesk" / "config"
    if target == "macos":
        return Path.home() / "Library" / "Application Support" / "LuminaDesk"
    xdg_cfg = environ.get("XDG_CONFIG_HOME", "").strip()
    base_dir = Path(xdg_cfg).expanduser() if xdg_cfg else (Path.home() / ".config")
    return base_dir / "luminadesk"


def default_cache_dir(os_name: str | None = None, env: dict[str, str] | None = None) -> Path:
    """Return canonical CACHE_DIR per docs/specs/v2-modular-widgets.md §5."""
    target = detect_os_name(os_name) if os_name else detect_os_name()
    environ = os.environ if env is None else env
    if target == "windows":
        base = environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "LuminaDesk" / "cache"
    if target == "macos":
        return Path.home() / "Library" / "Caches" / "LuminaDesk" / "cache"
    xdg_cache = environ.get("XDG_CACHE_HOME", "").strip()
    base_dir = Path(xdg_cache).expanduser() if xdg_cache else (Path.home() / ".cache")
    return base_dir / "luminadesk"


def resolve_workspace_dir(
    workspace_dir: str | Path | None = None,
    *,
    os_name: str | None = None,
    env: dict[str, str] | None = None,
) -> Path:
    """Resolve active v2 WORKSPACE_DIR (explicit arg > LUMINADESK_WORKSPACE_DIR > LUMINADESK_CONFIG_DIR > OS default)."""
    if workspace_dir is not None:
        return Path(workspace_dir).expanduser().resolve()
    environ = os.environ if env is None else env
    for key in ("LUMINADESK_WORKSPACE_DIR", "LUMINADESK_CONFIG_DIR"):
        override = environ.get(key, "").strip()
        if override:
            return Path(override).expanduser().resolve()
    return default_workspace_dir(os_name=os_name, env=environ).resolve()


def resolve_cache_dir(
    cache_dir: str | Path | None = None,
    *,
    os_name: str | None = None,
    env: dict[str, str] | None = None,
) -> Path:
    """Resolve active v2 CACHE_DIR (explicit arg > LUMINADESK_CACHE_DIR > OS default)."""
    if cache_dir is not None:
        return Path(cache_dir).expanduser().resolve()
    environ = os.environ if env is None else env
    override = environ.get("LUMINADESK_CACHE_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return default_cache_dir(os_name=os_name, env=environ).resolve()


def atomic_write_text(path: Path, text: str) -> None:
    """Atomically write UTF-8 text to disk (temp file + os.replace with Windows retry)."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        for attempt in range(6):
            try:
                os.replace(tmp_name, target)
                return
            except PermissionError:
                if attempt == 5:
                    raise
                time.sleep(0.015 * (attempt + 1))
    finally:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass


def atomic_write_json(path: Path, data: Any) -> None:
    """Atomically write formatted UTF-8 JSON to disk."""
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def read_json(path: Path, fallback: Any = None) -> Any:
    """Read UTF-8 JSON safely, returning fallback on missing or invalid file."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return fallback


def is_safe_relative_path(raw_path: str) -> bool:
    """Return True iff raw_path is a clean relative path without traversal ('..') or drive prefix."""
    if not isinstance(raw_path, str):
        return False
    cleaned = raw_path.strip()
    if not cleaned:
        return False
    if "\x00" in cleaned:
        return False
    # Reject Unix absolute, Windows UNC, Windows drive letter (C:\ or C:foo)
    if cleaned.startswith(("/", "\\")):
        return False
    if len(cleaned) >= 2 and cleaned[1] == ":" and cleaned[0].isalpha():
        return False
    norm = cleaned.replace("\\", "/")
    parts = [p for p in norm.split("/") if p != ""]
    if not parts:
        return False
    if any(p == ".." for p in parts):
        return False
    return True


def resolve_safe_subpath(raw_path: str, allowed_roots: list[Path]) -> Path | None:
    """Resolve a relative path strictly inside one of allowed_roots.

    Blocks '..' segments, absolute paths, drive letters, and symlink escapes.
    Returns the resolved Path if valid and contained within an allowed root, else None.
    """
    if not is_safe_relative_path(raw_path):
        return None
    rel_parts = [p for p in raw_path.strip().replace("\\", "/").split("/") if p not in ("", ".")]
    if not rel_parts:
        return None

    for root in allowed_roots:
        if root is None:
            continue
        root_resolved = Path(root).expanduser().resolve()
        candidate = root_resolved.joinpath(*rel_parts).resolve()
        try:
            candidate.relative_to(root_resolved)
        except ValueError:
            continue
        return candidate
    return None


def default_v2_settings() -> dict[str, Any]:
    """Return clean v2.0 default settings.json document."""
    return {
        "schema_version": SCHEMA_VERSION,
        "glass": {
            "style": "regular",
        },
        "taskbar": {
            "style": "default",
        },
        "weather": {
            "enabled": True,
            "latitude": 25.0330,
            "longitude": 121.5654,
            "model": "jma_seamless",
            "refresh_seconds": 120,
            "stale_seconds": 1800,
        },
        "network": {
            "interface": "auto",
        },
        "temperature": {
            "provider": "auto",
            "fallback_metric": "clock",
        },
        "music": {
            "enabled": True,
            "player": "auto",
            "refresh_seconds": 2,
        },
        "alerts": {
            "cpu": {"warning": 80, "critical": 95, "hold_seconds": 5, "hysteresis": 5},
            "ram": {"warning": 85, "critical": 95, "hold_seconds": 3, "hysteresis": 3},
            "temperature": {"warning": 80, "critical": 90, "hold_seconds": 3, "hysteresis": 3},
        },
        "theme": {
            "accent": "FF83AB",
            "warning": "FFCF70",
            "critical": "FF667D",
            "text": "FFFFFF",
            "muted": "CFD7DD",
        },
        "photo_frame": {
            "enabled": True,
            "source_dir": "assets/demo/photos",
            "interval_seconds": 600,
            "include_videos": True,
            "video_probability": 0.22,
            "boomerang_enabled": True,
            "boomerang_max_seconds": 5,
            "count_weights": [20, 30, 22, 14, 9, 5],
            "adaptive_theme": True,
            "backdrop_style": "spatial_gradient",
            "hdr_output": "auto",
            "hdr_video_mode": "auto",
            "geocode_language": "en",
            "crossfade_ms": 1400,
            "sync_gallery": False,
        },
    }


def default_v2_layout() -> dict[str, Any]:
    """Return clean v2.0 default layout.json matching docs/specs/v2-modular-widgets.md §6.1.

    Uses generic 'primary' / 'secondary' monitor aliases so it works out-of-the-box on
    Windows (DISPLAY1/DISPLAY2), Linux (DP-2/HDMI-1), and macOS (Display UUIDs).
    """
    return {
        "schema_version": SCHEMA_VERSION,
        "macos": {
            "desktop_mode": "full_stage",
            "sync_system_wallpaper": False,
        },
        "monitors": {
            "primary": {
                "enabled": True,
                "grid_override": None,
                "reserved_zones": [],
                "photo_wall": {
                    "enabled": True,
                    "col": 2,
                    "row": 0,
                    "w": 8,
                    "h": 5,
                    "max_cards_override": None,
                },
                "widgets": [
                    {"instance_id": "clock_1", "widget_id": "builtin.clock", "size": "medium", "col": 0, "row": 0},
                    {"instance_id": "weather_1", "widget_id": "builtin.weather", "size": "medium", "col": 0, "row": 1},
                    {"instance_id": "sys_1", "widget_id": "builtin.system_telemetry", "size": "large", "col": 0, "row": 2},
                    {"instance_id": "photo_1", "widget_id": "builtin.photo_info", "size": "medium", "col": 0, "row": 4},
                ],
            },
            "secondary": {
                "enabled": True,
                "grid_override": None,
                "reserved_zones": [],
                "photo_wall": {
                    "enabled": True,
                    "col": 0,
                    "row": 0,
                    "w": 9,
                    "h": 5,
                    "max_cards_override": None,
                },
                "widgets": [],
            },
        },
    }


def render_customize_guide(workspace_dir: Path) -> str:
    """Generate the Coding Agent customization handbook (CUSTOMIZE.md) per spec §9."""
    ws = str(workspace_dir)
    return f"""# LuminaDesk v2.0 — Coding Agent Customization Guide

This workspace (`{ws}`) is the **User Hackable Workspace** for LuminaDesk v2.0.
Core engine binaries, shaders, and signed files live in a separate read-only install directory and are safely replaced on upgrades without touching anything in this folder.

## 1. Allowed Files (Whitelist)
- `layout.json` — Per-monitor Grid placement, `photo_wall` bounds, `reserved_zones`, and widget instances.
- `widgets/<user_widget_id>/` — Custom widget packages (`widget.json` + optional data scripts/assets).
- `settings.json` — Core preferences (photo folder, weather coordinates, glass style, HDR mode).

## 2. Hard Rules (Never Violate)
1. **Never** modify files inside the LuminaDesk core installation directory, shaders, or OS permission settings.
2. **Never** hardcode API keys or tokens inside `widget.json` or scripts. Ask the user to place keys in `secrets.json` and reference them as `${{secret:KEY_NAME}}`.
3. **Never** set `refresh_seconds < 5` (for `"http"` sources, minimum is `30` seconds).
4. **Never** use `shell=True` strings in `source.command` — always pass an explicit argument array like `["python3", "fetch.py"]`.
5. **Never** use `..` or absolute paths in `custom_image` outputs (`<= 4 MB`, `<= 2048x2048` px).

## 3. Built-in Widgets (Reference IDs)
- `builtin.clock` (`medium` 2x1, `small` 1x1)
- `builtin.weather` (`medium` 2x1, `small` 1x1)
- `builtin.system_telemetry` (`large` 2x2, `medium` 2x1, `small` 1x1)
- `builtin.network` (`medium` 2x1, `small` 1x1)
- `builtin.now_playing` (`medium` 2x1)
- `builtin.photo_info` (`large` 2x2, `medium` 2x1)

## 4. Supported Declarative Blocks (`render_mode: "declarative"`)
- `metric_row` (1–2 items with `label`, `value`, optional `sub`, `progress` 0..1 or `ring` 0..1, `tone`)
- `progress_bar` (`label`, `value_label`, `progress` 0..1, `tone`)
- `sparkline` (`label`, `values` up to 60 numbers, `tone`)
- `key_value_list` (`rows` up to 6 `{{key, value, tone}}`)
- `text_block` (`title`, `body` max 3 lines, `tone`)
- `action_row` (`buttons` up to 2 using whitelisted actions: `core.photo_next`, `core.photo_toggle_audio`, `core.photo_toggle_pause`, `core.widget_refresh`, `core.open_url`)

## 5. Design Safety Rails ("A Quiet Wall of Returning Memories")
LuminaDesk is an ambient memory wall — **personal photos are the protagonist; widgets whisper quietly beside them**. Follow these guardrails whenever creating or editing a widget:
1. **Density cap**: Keep `small` (1x1) to 1 hero metric, `medium` (2x1) to 1–2 metrics or 2–3 key/value rows, and `large` (2x2) to at most 3–4 blocks. Avoid cramming dense dashboard tables onto a photo wallpaper.
2. **Quiet signal badges**: Do **not** render a header badge when everything is normal (`NORMAL`, `ONLINE`, `OK`). Reserve badges for states that genuinely need attention (`HIGH`, `CRITICAL`, `OFFLINE`, `HDR`, `PLAYING`).
3. **Skip redundant headers**: If the value speaks for itself (like a big clock `18:11`), omit an obvious title like `"CLOCK"`.
4. **Honest affordances**: Only include an `action_row` button when that action is meaningful right now — never leave dead or decorative buttons on a card.
5. **Caring error & empty states**: On transient fetch failures, keep your last good output with `"status": "stale"` instead of wiping the card. Write calm, blame-free copy (`"Waiting to reconnect"`, `"Music appears here when playing"`), never harsh `"ERROR"` shouts.
6. **Track B (`custom_image`) native look**: Render on a **transparent RGBA background**, respect inner breathing padding, and read the runtime-injected design tokens (`LUMINADESK_CARD_W`, `LUMINADESK_CARD_H`, `LUMINADESK_SCALE`, `LUMINADESK_SAFE_PAD`, `LUMINADESK_THEME_MODE`, `LUMINADESK_COLOR_TEXT`, `LUMINADESK_COLOR_MUTED`, `LUMINADESK_COLOR_ACCENT`) instead of hardcoding neon colors or opaque boxes.

## 6. Mandatory Self-Check CLI (Run After Every Edit)
```bash
luminadesk validate-layout
luminadesk validate-widget <widget_id>
luminadesk reload
```

## 7. Optional: Recommended Community Design Skills (Not Required)
The guardrails above work out of the box with any Coding Agent. If you want your own Coding Agent to have even deeper UX, emotional copy, and motion-craft instincts across projects, you may optionally install these curated skills in your local agent environment (requires Node.js):
- `interaction-design` (`npx skills add ans-4175/interaction-design-skills`) — UX laws (Fitts, Hick, Norman, Gestalt) & flow audits.
- `interfaces-that-feel` (`npx skills add https://github.com/owl-listener/designer-skills --skill interfaces-that-feel`) — warm, blame-free microcopy & emotional pacing.
- `emil-design-eng` & `apple-design` (`npx skills add emilkowalski/skills --skill emil-design-eng --skill apple-design`) — restrained motion, optical alignment, and translucent surface craft.
"""


def _is_v2_json(path: Path) -> bool:
    doc = read_json(path)
    return isinstance(doc, dict) and doc.get("schema_version") == SCHEMA_VERSION


def init_workspace(
    workspace_dir: str | Path | None = None,
    *,
    os_name: str | None = None,
    refresh_guide: bool = True,
) -> dict[str, Any]:
    """Initialize a clean v2.0 WORKSPACE_DIR.

    - Preserves existing v2.0 (schema_version == 2) user settings.json and layout.json.
    - Never migrates or preserves legacy v1 configs: any non-v2 settings.json is cleanly
      replaced with v2.0 defaults (per docs/specs/v2-modular-widgets.md §10.1).
    """
    ws = resolve_workspace_dir(workspace_dir, os_name=os_name)
    ws.mkdir(parents=True, exist_ok=True)
    widgets_dir = ws / "widgets"
    widgets_dir.mkdir(parents=True, exist_ok=True)

    created: list[str] = []
    preserved: list[str] = []

    settings_path = ws / "settings.json"
    if settings_path.is_file() and _is_v2_json(settings_path):
        preserved.append("settings.json")
    else:
        atomic_write_json(settings_path, copy.deepcopy(default_v2_settings()))
        created.append("settings.json")

    layout_path = ws / "layout.json"
    if layout_path.is_file() and _is_v2_json(layout_path):
        preserved.append("layout.json")
    else:
        atomic_write_json(layout_path, copy.deepcopy(default_v2_layout()))
        created.append("layout.json")

    guide_path = ws / "CUSTOMIZE.md"
    if refresh_guide or not guide_path.is_file():
        atomic_write_text(guide_path, render_customize_guide(ws))
        created.append("CUSTOMIZE.md")
    else:
        preserved.append("CUSTOMIZE.md")

    return {
        "workspace_dir": str(ws),
        "widgets_dir": str(widgets_dir),
        "created": created,
        "preserved": preserved,
    }
