#!/usr/bin/env python3
"""LuminaDesk v2.0 Canonical JSON Schema Validators & Secret Isolation Guards.

Pure Python (stdlib + Pillow for custom_image dimensions) implementation of
docs/specs/v2-modular-widgets.md §6, §9, §11:
- Validates layout.json, widget.json, and widget_output.json (Track A declarative + Track B custom_image).
- Enforces action whitelist (core.photo_next, core.photo_toggle_audio, core.photo_toggle_pause,
  core.widget_refresh, core.open_url with http/https only).
- Blocks '..' / absolute path traversal, 4 MB / 2048x2048 custom_image resource limits,
  shell-string command injection, and abusive refresh intervals (< 5s / < 30s for HTTP).
- Injects ${secret:KEY} from secrets.json and redacts secret values from all logs/errors.
"""
from __future__ import annotations

import copy
import math
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlparse

from PIL import Image, UnidentifiedImageError

from grid_solver import STANDARD_WIDGET_SIZES, compute_photo_wall_min_span, solve_layout
from workspace_paths import (
    SCHEMA_VERSION,
    detect_os_name,
    is_safe_relative_path,
    read_json,
    resolve_safe_subpath,
)

VALID_PLATFORMS = ("windows", "macos", "linux")
VALID_SIZES = tuple(STANDARD_WIDGET_SIZES.keys()) + ("custom",)
VALID_RENDER_MODES = ("declarative", "custom_image")
VALID_SOURCE_TYPES = ("builtin", "http", "command")
VALID_BUILTIN_STREAMS = ("clock", "weather", "telemetry", "network", "now_playing", "photo_focus", "library_health")
VALID_TONES = ("normal", "muted", "accent", "warning", "critical")
VALID_STATUSES = ("ok", "loading", "error", "stale")
VALID_IMAGE_FORMATS = ("png", "jpg", "jpeg", "webp")
VALID_IMAGE_FITS = ("contain", "cover", "fill")
VALID_ACTIONS = (
    "core.photo_next",
    "core.photo_toggle_audio",
    "core.photo_toggle_pause",
    "core.widget_refresh",
    "core.open_url",
)
VALID_MACOS_MODES = ("full_stage", "native_coexistence")

MIN_REFRESH_SECONDS = 5
MIN_HTTP_REFRESH_SECONDS = 30
MAX_TIMEOUT_SECONDS = 60
MAX_SPARKLINE_POINTS = 60
MAX_KEY_VALUE_ROWS = 6
MAX_ACTION_BUTTONS = 2
MAX_METRIC_ROW_ITEMS = 2
MAX_CUSTOM_IMAGE_BYTES = 4 * 1024 * 1024  # 4 MB
MAX_CUSTOM_IMAGE_DIM = 2048  # 2048 x 2048 px

_WIDGET_ID_RE = re.compile(r"^[a-z][a-z0-9_.-]{1,63}$")
_SECRET_PLACEHOLDER_RE = re.compile(r"\$\{secret:([A-Za-z_][A-Za-z0-9_]*)\}")
_LIKELY_HARDCODED_SECRET_RE = re.compile(
    r"(?:ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9]{20,}|AIza[0-9A-Za-z\-_]{30,}|xox[baprs]-[0-9A-Za-z\-]{10,})"
)


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


def _validate_url(url: Any, *, field: str, errors: list[str]) -> bool:
    if not isinstance(url, str) or not url.strip():
        errors.append(f"{field}: must be a non-empty URL string.")
        return False
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        errors.append(f"{field}: only 'http://' and 'https://' URLs with a valid host are allowed.")
        return False
    return True


def validate_action(action: Any, *, field: str, errors: list[str]) -> None:
    """Validate a single action object against spec §6.4 whitelist."""
    if not isinstance(action, dict):
        errors.append(f"{field}: action must be an object.")
        return
    atype = action.get("type")
    if atype not in VALID_ACTIONS:
        errors.append(f"{field}.type: '{atype}' is not in whitelisted actions {list(VALID_ACTIONS)}.")
        return
    if atype == "core.open_url":
        _validate_url(action.get("url"), field=f"{field}.url", errors=errors)


# ---------------------------------------------------------------------------
# Secrets Management & Log Redaction
# ---------------------------------------------------------------------------

def load_secrets(workspace_dir: Path) -> dict[str, str]:
    """Load <WORKSPACE_DIR>/secrets.json as {key: str_value}."""
    raw = read_json(Path(workspace_dir) / "secrets.json", fallback={})
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in raw.items():
        if isinstance(k, str) and isinstance(v, (str, int, float)) and not isinstance(v, bool):
            out[k] = str(v)
    return out


def find_referenced_secrets(obj: Any) -> set[str]:
    """Find all ${secret:KEY} names referenced inside a JSON-like object."""
    found: set[str] = set()
    if isinstance(obj, str):
        found.update(_SECRET_PLACEHOLDER_RE.findall(obj))
    elif isinstance(obj, dict):
        for v in obj.values():
            found.update(find_referenced_secrets(v))
    elif isinstance(obj, list):
        for item in obj:
            found.update(find_referenced_secrets(item))
    return found


def resolve_secrets_in_obj(obj: Any, secrets: dict[str, str]) -> tuple[Any, list[str]]:
    """Deep-substitute ${secret:KEY} placeholders. Returns (resolved_obj, missing_keys)."""
    missing: list[str] = []

    def _walk(val: Any) -> Any:
        if isinstance(val, str):
            def _repl(match: re.Match[str]) -> str:
                key = match.group(1)
                if key not in secrets or secrets[key] == "":
                    if key not in missing:
                        missing.append(key)
                    return match.group(0)
                return secrets[key]

            return _SECRET_PLACEHOLDER_RE.sub(_repl, val)
        if isinstance(val, dict):
            return {k: _walk(v) for k, v in val.items()}
        if isinstance(val, list):
            return [_walk(v) for v in val]
        return copy.deepcopy(val)

    return _walk(obj), missing


def redact_secrets(text: str, secrets: dict[str, str]) -> str:
    """Mask every non-empty secret value in text so secrets never leak to logs or CLI output."""
    out = str(text)
    # Sort longest-first to avoid partial replacement artifacts
    for val in sorted({v for v in secrets.values() if isinstance(v, str) and len(v) >= 4}, key=len, reverse=True):
        out = out.replace(val, "***")
    return out


# ---------------------------------------------------------------------------
# layout.json Validator (Spec §6.1)
# ---------------------------------------------------------------------------

def validate_layout_doc(
    doc: Any,
    *,
    monitors: list[dict[str, Any]] | None = None,
    os_name: str | None = None,
) -> dict[str, Any]:
    """Validate layout.json schema and optionally solve concrete monitor geometry.

    Returns {ok, errors, warnings, solved}.
    """
    errors: list[str] = []
    warnings: list[str] = []

    if not isinstance(doc, dict):
        return {"ok": False, "errors": ["layout.json root must be a JSON object."], "warnings": [], "solved": None}

    if doc.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version must be {SCHEMA_VERSION} (got {doc.get('schema_version')!r}).")

    macos_cfg = doc.get("macos")
    if macos_cfg is not None:
        if not isinstance(macos_cfg, dict):
            errors.append("macos must be an object when provided.")
        else:
            mode = macos_cfg.get("desktop_mode", "full_stage")
            if mode not in VALID_MACOS_MODES:
                errors.append(f"macos.desktop_mode must be one of {list(VALID_MACOS_MODES)} (got {mode!r}).")
            if "sync_system_wallpaper" in macos_cfg and not isinstance(macos_cfg["sync_system_wallpaper"], bool):
                errors.append("macos.sync_system_wallpaper must be a boolean.")

    mons_cfg = doc.get("monitors")
    if not isinstance(mons_cfg, dict) or not mons_cfg:
        errors.append("monitors must be a non-empty object.")
    else:
        for mon_key, mcfg in mons_cfg.items():
            prefix = f"monitors.{mon_key}"
            if not isinstance(mcfg, dict):
                errors.append(f"{prefix}: must be an object.")
                continue
            if "enabled" in mcfg and not isinstance(mcfg["enabled"], bool):
                errors.append(f"{prefix}.enabled: must be a boolean.")

            gov = mcfg.get("grid_override")
            if gov is not None:
                if not isinstance(gov, dict):
                    errors.append(f"{prefix}.grid_override: must be null or an object.")
                else:
                    for dim in ("cols", "rows"):
                        if dim in gov and gov[dim] is not None and (not _is_int(gov[dim]) or gov[dim] < 1):
                            errors.append(f"{prefix}.grid_override.{dim}: must be a positive integer.")

            rz = mcfg.get("reserved_zones", [])
            if not isinstance(rz, list):
                errors.append(f"{prefix}.reserved_zones: must be an array.")
            else:
                for i, z in enumerate(rz):
                    zp = f"{prefix}.reserved_zones[{i}]"
                    if not isinstance(z, dict):
                        errors.append(f"{zp}: must be an object.")
                        continue
                    for k in ("col", "row", "w", "h"):
                        if not _is_int(z.get(k)):
                            errors.append(f"{zp}.{k}: must be an integer.")
                    if _is_int(z.get("col")) and z["col"] < 0:
                        errors.append(f"{zp}.col: must be >= 0.")
                    if _is_int(z.get("row")) and z["row"] < 0:
                        errors.append(f"{zp}.row: must be >= 0.")
                    if _is_int(z.get("w")) and z["w"] < 1:
                        errors.append(f"{zp}.w: must be >= 1.")
                    if _is_int(z.get("h")) and z["h"] < 1:
                        errors.append(f"{zp}.h: must be >= 1.")

            pw = mcfg.get("photo_wall")
            if pw is not None:
                if not isinstance(pw, dict):
                    errors.append(f"{prefix}.photo_wall: must be null or an object.")
                else:
                    if "enabled" in pw and not isinstance(pw["enabled"], bool):
                        errors.append(f"{prefix}.photo_wall.enabled: must be a boolean.")
                    if pw.get("enabled", True):
                        for k in ("col", "row", "w", "h"):
                            if not _is_int(pw.get(k)):
                                errors.append(f"{prefix}.photo_wall.{k}: must be an integer.")
                        if _is_int(pw.get("col")) and pw["col"] < 0:
                            errors.append(f"{prefix}.photo_wall.col: must be >= 0.")
                        if _is_int(pw.get("row")) and pw["row"] < 0:
                            errors.append(f"{prefix}.photo_wall.row: must be >= 0.")
                        if _is_int(pw.get("w")) and pw["w"] < 1:
                            errors.append(f"{prefix}.photo_wall.w: must be >= 1.")
                        if _is_int(pw.get("h")) and pw["h"] < 1:
                            errors.append(f"{prefix}.photo_wall.h: must be >= 1.")
                        mco = pw.get("max_cards_override")
                        if mco is not None and (not _is_int(mco) or not (1 <= mco <= 6)):
                            errors.append(f"{prefix}.photo_wall.max_cards_override: must be null or integer 1..6.")

            widgets = mcfg.get("widgets", [])
            if not isinstance(widgets, list):
                errors.append(f"{prefix}.widgets: must be an array.")
            else:
                seen_inst: set[str] = set()
                for i, w in enumerate(widgets):
                    wp = f"{prefix}.widgets[{i}]"
                    if not isinstance(w, dict):
                        errors.append(f"{wp}: must be an object.")
                        continue
                    inst_id = w.get("instance_id")
                    if not isinstance(inst_id, str) or not inst_id.strip():
                        errors.append(f"{wp}.instance_id: must be a non-empty string.")
                    elif inst_id in seen_inst:
                        errors.append(f"{wp}.instance_id: duplicate instance_id '{inst_id}'.")
                    else:
                        seen_inst.add(inst_id)
                    wid = w.get("widget_id")
                    if not isinstance(wid, str) or not _WIDGET_ID_RE.match(wid.strip()):
                        errors.append(f"{wp}.widget_id: invalid widget_id '{wid}'.")
                    sz = w.get("size")
                    if sz not in VALID_SIZES:
                        errors.append(f"{wp}.size: must be one of {list(VALID_SIZES)} (got {sz!r}).")
                    elif sz == "custom":
                        if not _is_int(w.get("w")) or w["w"] < 1 or not _is_int(w.get("h")) or w["h"] < 1:
                            errors.append(f"{wp}: size='custom' requires positive integer w and h.")
                    for k in ("col", "row"):
                        if not _is_int(w.get(k)) or w[k] < 0:
                            errors.append(f"{wp}.{k}: must be an integer >= 0.")

    solved = None
    if monitors and not errors:
        solved = solve_layout(doc, monitors, os_name=os_name)
        for conn, mres in solved["monitors"].items():
            grid = mres["grid"]
            min_w, min_h = compute_photo_wall_min_span(grid["cols"], grid["rows"])
            for w in mres["warnings"]:
                code = w.get("code")
                msg = f"[{conn}] {w.get('message')}"
                if code == "photo_wall_min_span_clamped":
                    # Spec §4.1: validator MUST report an error when photo_wall < min_span
                    errors.append(f"[{conn}] photo_wall smaller than required min_span ({min_w}x{min_h}): {w.get('message')}")
                else:
                    warnings.append(msg)

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "solved": solved,
    }


# ---------------------------------------------------------------------------
# widget.json Manifest Validator (Spec §6.2)
# ---------------------------------------------------------------------------

def _scan_hardcoded_secrets(obj: Any, path: str, errors: list[str]) -> None:
    if isinstance(obj, str):
        if _LIKELY_HARDCODED_SECRET_RE.search(obj):
            errors.append(f"{path}: appears to contain a hardcoded API token/secret; store it in secrets.json and use ${{secret:KEY}}.")
    elif isinstance(obj, dict):
        for k, v in obj.items():
            _scan_hardcoded_secrets(v, f"{path}.{k}", errors)
    elif isinstance(obj, list):
        for idx, v in enumerate(obj):
            _scan_hardcoded_secrets(v, f"{path}[{idx}]", errors)


def validate_widget_manifest(
    manifest: Any,
    *,
    widget_dir: Path | None = None,
    current_os: str | None = None,
) -> dict[str, Any]:
    """Validate widget.json manifest per docs/specs/v2-modular-widgets.md §6.2 & §9."""
    errors: list[str] = []
    warnings: list[str] = []
    target_os = detect_os_name(current_os) if current_os else detect_os_name()

    if not isinstance(manifest, dict):
        return {"ok": False, "errors": ["widget.json root must be a JSON object."], "warnings": []}

    if manifest.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version must be {SCHEMA_VERSION}.")

    wid = manifest.get("id")
    if not isinstance(wid, str) or not _WIDGET_ID_RE.match(wid.strip()):
        errors.append(f"id: '{wid}' must match ^[a-z][a-z0-9_.-]{{1,63}}$.")

    for req_str in ("name", "version", "author"):
        v = manifest.get(req_str)
        if not isinstance(v, str) or not v.strip():
            errors.append(f"{req_str}: must be a non-empty string.")

    platforms = manifest.get("platforms")
    if not isinstance(platforms, list) or not platforms:
        errors.append("platforms: must be a non-empty array of 'windows'|'macos'|'linux'.")
    else:
        bad_p = [p for p in platforms if p not in VALID_PLATFORMS]
        if bad_p:
            errors.append(f"platforms: unsupported values {bad_p}; allowed {list(VALID_PLATFORMS)}.")
        elif target_os not in platforms:
            warnings.append(f"Widget declares platforms={platforms}, which does not include current OS '{target_os}'.")

    sizes = manifest.get("supported_sizes")
    if not isinstance(sizes, list) or not sizes:
        errors.append("supported_sizes: must be a non-empty array.")
    else:
        bad_s = [s for s in sizes if s not in VALID_SIZES]
        if bad_s:
            errors.append(f"supported_sizes: unsupported sizes {bad_s}.")

    rmode = manifest.get("render_mode")
    if rmode not in VALID_RENDER_MODES:
        errors.append(f"render_mode: must be one of {list(VALID_RENDER_MODES)} (got {rmode!r}).")

    source = manifest.get("source")
    src_type = source.get("type") if isinstance(source, dict) else None
    if not isinstance(source, dict) or src_type not in VALID_SOURCE_TYPES:
        errors.append(f"source.type: must be one of {list(VALID_SOURCE_TYPES)}.")
    else:
        if src_type == "builtin":
            stream = source.get("stream")
            if stream not in VALID_BUILTIN_STREAMS:
                errors.append(f"source.stream: must be one of {list(VALID_BUILTIN_STREAMS)}.")
        elif src_type == "http":
            _validate_url(source.get("url"), field="source.url", errors=errors)
            headers = source.get("headers")
            if headers is not None and not isinstance(headers, dict):
                errors.append("source.headers: must be an object.")
            mapping = source.get("mapping")
            if mapping is not None and not isinstance(mapping, dict):
                errors.append("source.mapping: must be an object.")
        elif src_type == "command":
            argv = source.get("argv")
            if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a.strip() for a in argv):
                errors.append("source.argv: command source must specify a non-empty string array (shell string prohibited).")
            if "shell" in source and source["shell"]:
                errors.append("source.shell: shell execution is prohibited; pass explicit argv array.")
            if widget_dir is not None and isinstance(argv, list) and len(argv) >= 2:
                # If second argument looks like a local script path, ensure no traversal
                arg1 = argv[1]
                if ("/" in arg1 or "\\" in arg1 or arg1.endswith((".py", ".sh", ".ps1", ".js"))) and not arg1.startswith("-"):
                    if not is_safe_relative_path(arg1):
                        errors.append(f"source.argv[1]: unsafe script path '{arg1}' (must be relative without '..').")

    refresh = manifest.get("refresh_seconds")
    if not _is_num(refresh):
        errors.append("refresh_seconds: must be a number.")
    else:
        min_ref = MIN_HTTP_REFRESH_SECONDS if src_type == "http" else (1 if src_type == "builtin" else MIN_REFRESH_SECONDS)
        if float(refresh) < min_ref:
            errors.append(f"refresh_seconds: must be >= {min_ref} for source.type='{src_type}' (got {refresh}).")

    timeout = manifest.get("timeout_seconds", 10)
    if not _is_num(timeout) or not (1 <= float(timeout) <= MAX_TIMEOUT_SECONDS):
        errors.append(f"timeout_seconds: must be a number in [1, {MAX_TIMEOUT_SECONDS}] (got {timeout!r}).")

    actions = manifest.get("actions")
    if actions is not None:
        if not isinstance(actions, dict):
            errors.append("actions: must be an object.")
        else:
            if "on_click" in actions and actions["on_click"] is not None:
                validate_action(actions["on_click"], field="actions.on_click", errors=errors)

    _scan_hardcoded_secrets(manifest, "widget.json", errors)

    return {"ok": len(errors) == 0, "errors": errors, "warnings": warnings}


# ---------------------------------------------------------------------------
# widget_output.json Validator (Spec §6.3)
# ---------------------------------------------------------------------------

def _validate_block(block: Any, idx: int, errors: list[str]) -> None:
    prefix = f"blocks[{idx}]"
    if not isinstance(block, dict):
        errors.append(f"{prefix}: block must be an object.")
        return
    btype = block.get("type")

    if btype == "metric_row":
        items = block.get("items")
        if not isinstance(items, list) or not (1 <= len(items) <= MAX_METRIC_ROW_ITEMS):
            errors.append(f"{prefix}.items: metric_row requires 1..{MAX_METRIC_ROW_ITEMS} items.")
            return
        for j, it in enumerate(items):
            ip = f"{prefix}.items[{j}]"
            if not isinstance(it, dict):
                errors.append(f"{ip}: must be an object.")
                continue
            if not isinstance(it.get("label"), str) or not isinstance(it.get("value"), str):
                errors.append(f"{ip}: requires string 'label' and 'value'.")
            for prog_key in ("progress", "ring"):
                if prog_key in it and it[prog_key] is not None:
                    if not _is_num(it[prog_key]) or not (0.0 <= float(it[prog_key]) <= 1.0):
                        errors.append(f"{ip}.{prog_key}: must be a number in [0.0, 1.0].")
            tone = it.get("tone", "normal")
            if tone not in VALID_TONES:
                errors.append(f"{ip}.tone: invalid tone '{tone}'.")

    elif btype == "progress_bar":
        if not isinstance(block.get("label"), str):
            errors.append(f"{prefix}.label: must be a string.")
        prog = block.get("progress")
        if not _is_num(prog) or not (0.0 <= float(prog) <= 1.0):
            errors.append(f"{prefix}.progress: must be a number in [0.0, 1.0].")
        tone = block.get("tone", "normal")
        if tone not in VALID_TONES:
            errors.append(f"{prefix}.tone: invalid tone '{tone}'.")

    elif btype == "sparkline":
        vals = block.get("values")
        if not isinstance(vals, list) or not (1 <= len(vals) <= MAX_SPARKLINE_POINTS):
            errors.append(f"{prefix}.values: sparkline requires 1..{MAX_SPARKLINE_POINTS} numeric points.")
        elif not all(_is_num(v) for v in vals):
            errors.append(f"{prefix}.values: all sparkline points must be finite numbers.")
        tone = block.get("tone", "accent")
        if tone not in VALID_TONES:
            errors.append(f"{prefix}.tone: invalid tone '{tone}'.")

    elif btype == "key_value_list":
        rows = block.get("rows")
        if not isinstance(rows, list) or not (1 <= len(rows) <= MAX_KEY_VALUE_ROWS):
            errors.append(f"{prefix}.rows: key_value_list requires 1..{MAX_KEY_VALUE_ROWS} rows.")
            return
        for j, row in enumerate(rows):
            rp = f"{prefix}.rows[{j}]"
            if not isinstance(row, dict):
                errors.append(f"{rp}: must be an object.")
                continue
            if not isinstance(row.get("key"), str) or not isinstance(row.get("value"), str):
                errors.append(f"{rp}: requires string 'key' and 'value'.")
            tone = row.get("tone", "normal")
            if tone not in VALID_TONES:
                errors.append(f"{rp}.tone: invalid tone '{tone}'.")

    elif btype == "text_block":
        if "title" in block and block["title"] is not None and not isinstance(block["title"], str):
            errors.append(f"{prefix}.title: must be a string.")
        if not isinstance(block.get("body"), str):
            errors.append(f"{prefix}.body: must be a string.")
        tone = block.get("tone", "normal")
        if tone not in VALID_TONES:
            errors.append(f"{prefix}.tone: invalid tone '{tone}'.")

    elif btype == "action_row":
        buttons = block.get("buttons")
        if not isinstance(buttons, list) or not (1 <= len(buttons) <= MAX_ACTION_BUTTONS):
            errors.append(f"{prefix}.buttons: action_row requires 1..{MAX_ACTION_BUTTONS} buttons.")
            return
        for j, btn in enumerate(buttons):
            bp = f"{prefix}.buttons[{j}]"
            if not isinstance(btn, dict):
                errors.append(f"{bp}: must be an object.")
                continue
            if not isinstance(btn.get("id"), str) or not btn["id"].strip():
                errors.append(f"{bp}.id: must be a non-empty string.")
            if not isinstance(btn.get("label"), str) or not btn["label"].strip():
                errors.append(f"{bp}.label: must be a non-empty string.")
            validate_action(btn.get("action"), field=f"{bp}.action", errors=errors)

    else:
        errors.append(
            f"{prefix}.type: unsupported block type '{btype}' "
            "(allowed: metric_row, progress_bar, sparkline, key_value_list, text_block, action_row)."
        )


def validate_widget_output(
    output: Any,
    *,
    widget_dir: Path | None = None,
    cache_dir: Path | None = None,
    check_image_file: bool = True,
) -> dict[str, Any]:
    """Validate Track A (declarative) or Track B (custom_image) widget_output.json."""
    errors: list[str] = []
    warnings: list[str] = []

    if not isinstance(output, dict):
        return {"ok": False, "errors": ["widget_output.json root must be a JSON object."], "warnings": []}

    if output.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version must be {SCHEMA_VERSION}.")

    rmode = output.get("render_mode")
    if rmode not in VALID_RENDER_MODES:
        errors.append(f"render_mode: must be one of {list(VALID_RENDER_MODES)} (got {rmode!r}).")

    if not _is_num(output.get("updated_at")):
        errors.append("updated_at: must be a finite Unix timestamp number.")

    status = output.get("status")
    if status not in VALID_STATUSES:
        errors.append(f"status: must be one of {list(VALID_STATUSES)} (got {status!r}).")

    if rmode == "declarative":
        header = output.get("header")
        if header is not None:
            if not isinstance(header, dict):
                errors.append("header: must be an object.")
            else:
                if "title" in header and not isinstance(header["title"], str):
                    errors.append("header.title: must be a string.")
                badge = header.get("badge")
                if badge is not None:
                    if not isinstance(badge, dict) or not isinstance(badge.get("text"), str):
                        errors.append("header.badge: must be an object with string 'text'.")
                    elif badge.get("tone", "normal") not in VALID_TONES:
                        errors.append(f"header.badge.tone: invalid tone '{badge.get('tone')}'.")
        blocks = output.get("blocks")
        if not isinstance(blocks, list) or not blocks:
            errors.append("blocks: declarative output must include a non-empty 'blocks' array.")
        else:
            for idx, blk in enumerate(blocks):
                _validate_block(blk, idx, errors)

    elif rmode == "custom_image":
        img_cfg = output.get("image")
        if not isinstance(img_cfg, dict):
            errors.append("image: custom_image output requires an 'image' object.")
        else:
            rel_path = img_cfg.get("path")
            if not isinstance(rel_path, str) or not is_safe_relative_path(rel_path):
                errors.append(f"image.path: unsafe or invalid relative path '{rel_path}' (traversal '..' and absolute paths are forbidden).")
            fmt = str(img_cfg.get("format", "png")).lower()
            if fmt not in VALID_IMAGE_FORMATS:
                errors.append(f"image.format: must be one of {list(VALID_IMAGE_FORMATS)} (got {fmt!r}).")
            fit = img_cfg.get("fit", "contain")
            if fit not in VALID_IMAGE_FITS:
                errors.append(f"image.fit: must be one of {list(VALID_IMAGE_FITS)} (got {fit!r}).")
            pad = img_cfg.get("padding_pt", 0)
            if not _is_num(pad) or float(pad) < 0.0:
                errors.append("image.padding_pt: must be a non-negative number.")

            if check_image_file and isinstance(rel_path, str) and is_safe_relative_path(rel_path):
                roots = [r for r in (widget_dir, cache_dir) if r is not None]
                resolved_img: Path | None = None
                for root in roots:
                    cand = resolve_safe_subpath(rel_path, [root])
                    if cand is not None and cand.is_file():
                        resolved_img = cand
                        break
                if resolved_img is None:
                    errors.append(f"image.path: file '{rel_path}' not found inside allowed widget/cache directories.")
                else:
                    size_bytes = resolved_img.stat().st_size
                    if size_bytes > MAX_CUSTOM_IMAGE_BYTES:
                        errors.append(
                            f"image.path: file size {size_bytes} bytes exceeds 4 MB limit ({MAX_CUSTOM_IMAGE_BYTES} bytes)."
                        )
                    else:
                        try:
                            with Image.open(resolved_img) as im:
                                w_px, h_px = im.size
                            if w_px > MAX_CUSTOM_IMAGE_DIM or h_px > MAX_CUSTOM_IMAGE_DIM:
                                errors.append(
                                    f"image.path: resolution {w_px}x{h_px} exceeds {MAX_CUSTOM_IMAGE_DIM}x{MAX_CUSTOM_IMAGE_DIM} px limit."
                                )
                        except (OSError, UnidentifiedImageError) as exc:
                            errors.append(f"image.path: unable to decode image ({exc}).")

    return {"ok": len(errors) == 0, "errors": errors, "warnings": warnings}
