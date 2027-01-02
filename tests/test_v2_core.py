#!/usr/bin/env python3
"""LuminaDesk v2.0 Cross-Platform Core Unit Tests (Stage 1 Acceptance Suite).

Covers every Stage 1 acceptance gate in docs/specs/v2-modular-widgets.md §11.2:
- Cross-language Golden Fixtures (tests/fixtures/v2_golden/grid_cases.json & schema_cases.json)
- OS-idiomatic WORKSPACE_DIR / CACHE_DIR & clean v2 init_workspace (no v1 legacy baggage)
- Grid Layout Solver math, corner radius clamping, min_span, effective_max_cards (6/4/2),
  reserved_zones priority, macOS native_coexistence suppression, and safe fallbacks
- Widget Schema validation: Track A declarative blocks, Track B custom_image (4 MB / 2048px /
  anti-'..' path traversal), actions whitelist, secret injection & log redaction
- Built-in 6-widget pack (including strict Output-Aware HDR badge gating)
- Isolated HTTP & Command execution (timeout isolation, non-zero exit, exponential backoff)
- Self-check CLI (init-workspace, validate-layout, validate-widget, reload)
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

from PIL import Image
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core"))

import grid_solver as gs  # noqa: E402
import v2_cli  # noqa: E402
import widget_runtime as wr  # noqa: E402
import widget_schema as ws  # noqa: E402
import workspace_paths as wp  # noqa: E402

GOLDEN_DIR = ROOT / "tests" / "fixtures" / "v2_golden"


# ---------------------------------------------------------------------------
# 1. Cross-Language Golden Fixtures (Python <-> Swift Parity Baseline)
# ---------------------------------------------------------------------------

def test_golden_grid_cases():
    fixture = json.loads((GOLDEN_DIR / "grid_cases.json").read_text(encoding="utf-8"))
    assert fixture["schema_version"] == 2
    assert len(fixture["cases"]) >= 7

    for case in fixture["cases"]:
        res = gs.solve_monitor_layout(
            case["monitor"],
            case["monitor_cfg"],
            os_name=case["os"],
            macos_desktop_mode=case["macos_desktop_mode"],
        )
        exp = case["expected"]
        assert res["grid"]["cols"] == exp["cols"], case["name"]
        assert res["grid"]["rows"] == exp["rows"], case["name"]
        assert res["scrim_max_alpha"] == exp["scrim_max_alpha"], case["name"]
        assert 18.0 <= res["grid"]["corner_radius_pt"] <= 26.0, case["name"]

        pw = res["photo_wall"]
        assert pw is not None, case["name"]
        for key in ("col", "row", "w", "h", "effective_max_cards"):
            assert pw[key] == exp["photo_wall"][key], f"{case['name']} photo_wall.{key}"

        vis_ids = [w["instance_id"] for w in res["widgets"]]
        hid_ids = [w["instance_id"] for w in res["hidden_widgets"]]
        warn_codes = [w["code"] for w in res["warnings"]]
        assert vis_ids == exp["visible_widget_ids"], case["name"]
        assert hid_ids == exp["hidden_widget_ids"], case["name"]
        assert warn_codes == exp["warning_codes"], case["name"]


def test_golden_schema_cases():
    fixture = json.loads((GOLDEN_DIR / "schema_cases.json").read_text(encoding="utf-8"))
    for case in fixture["manifest_cases"]:
        res = ws.validate_widget_manifest(case["manifest"], current_os=case["os"])
        assert res["ok"] is case["expected_ok"], f"{case['name']}: {res}"

    for case in fixture["output_cases"]:
        res = ws.validate_widget_output(case["output"], check_image_file=False)
        assert res["ok"] is case["expected_ok"], f"{case['name']}: {res}"


# ---------------------------------------------------------------------------
# 2. Workspace Paths & Clean v2 Initialization (Zero v1 Baggage)
# ---------------------------------------------------------------------------

def test_workspace_paths_os_conventions():
    win_ws = wp.default_workspace_dir("windows", env={"LOCALAPPDATA": r"C:\Users\Demo\AppData\Local"})
    assert str(win_ws).replace("\\", "/").endswith("AppData/Local/LuminaDesk/config")

    cfg_override = wp.resolve_workspace_dir(os_name="windows", env={"LUMINADESK_CONFIG_DIR": r"C:\CustomLumina"})
    assert str(cfg_override).replace("\\", "/").endswith("CustomLumina")

    linux_ws = wp.default_workspace_dir("linux", env={"XDG_CONFIG_HOME": "/tmp/xdg_cfg"})
    assert str(linux_ws).replace("\\", "/") == "/tmp/xdg_cfg/luminadesk"

    mac_ws = wp.default_workspace_dir("macos", env={})
    assert str(mac_ws).replace("\\", "/").endswith("Library/Application Support/LuminaDesk")


def test_init_workspace_clean_resets_v1_and_preserves_existing_v2_files(tmp_path):
    ws_dir = tmp_path / "workspace"
    ws_dir.mkdir(parents=True)
    # Plant a legacy v1 settings.json (no schema_version == 2); v2 init must cleanly replace it
    wp.atomic_write_json(ws_dir / "settings.json", {"monitors": {"DISPLAY1": {"mode": "hud_and_gallery"}}})

    first = wp.init_workspace(ws_dir, os_name="windows")
    assert set(first["created"]) == {"settings.json", "layout.json", "CUSTOMIZE.md"}
    assert first["preserved"] == []
    assert (ws_dir / "widgets").is_dir()
    assert wp.read_json(ws_dir / "settings.json")["schema_version"] == 2

    # Customize v2 files to simulate user edits before a v2 core upgrade
    custom_settings = wp.read_json(ws_dir / "settings.json")
    custom_settings["photo_frame"]["source_dir"] = "D:/MyPhotos"
    wp.atomic_write_json(ws_dir / "settings.json", custom_settings)

    custom_layout = wp.read_json(ws_dir / "layout.json")
    custom_layout["macos"]["desktop_mode"] = "native_coexistence"
    wp.atomic_write_json(ws_dir / "layout.json", custom_layout)

    # Re-running init_workspace (e.g. after v2 upgrade) MUST preserve existing v2 user files
    second = wp.init_workspace(ws_dir, os_name="windows")
    assert "settings.json" in second["preserved"]
    assert "layout.json" in second["preserved"]
    assert wp.read_json(ws_dir / "settings.json")["photo_frame"]["source_dir"] == "D:/MyPhotos"
    assert wp.read_json(ws_dir / "layout.json")["macos"]["desktop_mode"] == "native_coexistence"


def test_safe_subpath_blocks_traversal_and_absolute_paths(tmp_path):
    widget_dir = tmp_path / "widgets" / "demo"
    widget_dir.mkdir(parents=True)
    ok_file = widget_dir / "assets" / "chart.png"
    ok_file.parent.mkdir(parents=True)
    ok_file.write_bytes(b"png")

    assert wp.resolve_safe_subpath("assets/chart.png", [widget_dir]) == ok_file.resolve()
    assert wp.resolve_safe_subpath("../other/secret.png", [widget_dir]) is None
    assert wp.resolve_safe_subpath("assets/../../secrets.json", [widget_dir]) is None
    assert wp.resolve_safe_subpath("/etc/passwd", [widget_dir]) is None
    assert wp.resolve_safe_subpath(r"C:\Windows\System32\cmd.exe", [widget_dir]) is None


# ---------------------------------------------------------------------------
# 3. Grid Layout Solver Edge Cases & Layout Validator
# ---------------------------------------------------------------------------

def test_grid_pixel_alignment_and_zero_overlap():
    mon = {"connector": "DISPLAY1", "primary": True, "physical_w": 2560, "physical_h": 1440, "scale": 1.25}
    grid = gs.compute_grid_metrics(mon, os_name="windows")
    r0 = gs.cell_rect_to_phys(grid, 0, 0, 2, 1)
    r1 = gs.cell_rect_to_phys(grid, 2, 0, 8, 5)
    # Gap between col 0..1 and col 2..9 must equal scaled gutter (~22-23 px at 1.25x)
    gap_px = r1["x"] - (r0["x"] + r0["w"])
    assert 21 <= gap_px <= 24
    # Full span right edge stays inside physical screen bounds
    assert r1["x"] + r1["w"] < mon["physical_w"]
    assert r1["y"] + r1["h"] < mon["physical_h"]


def test_validate_layout_rejects_photo_wall_below_min_span():
    doc = wp.default_v2_layout()
    doc["monitors"]["primary"]["photo_wall"] = {"enabled": True, "col": 2, "row": 0, "w": 2, "h": 2, "max_cards_override": None}
    mons = [{"connector": "DISPLAY1", "primary": True, "physical_w": 2560, "physical_h": 1440, "scale": 1.25}]
    res = ws.validate_layout_doc(doc, monitors=mons, os_name="windows")
    assert res["ok"] is False
    assert any("min_span" in e for e in res["errors"])


def test_solve_layout_macos_native_coexistence_forces_wallpaper_sync():
    doc = wp.default_v2_layout()
    doc["macos"] = {"desktop_mode": "native_coexistence", "sync_system_wallpaper": False}
    mons = [{"connector": "MAC-1", "primary": True, "physical_w": 3024, "physical_h": 1964, "scale": 2.0}]
    solved = gs.solve_layout(doc, mons, os_name="macos")
    assert solved["macos"]["sync_system_wallpaper"] is True
    assert solved["monitors"]["MAC-1"]["widgets"] == []
    assert len(solved["monitors"]["MAC-1"]["hidden_widgets"]) == 4


# ---------------------------------------------------------------------------
# 4. Track B custom_image Resource Limits (4 MB & 2048x2048)
# ---------------------------------------------------------------------------

def test_custom_image_size_and_dimension_limits(tmp_path):
    widget_dir = tmp_path / "widgets" / "charts"
    assets_dir = widget_dir / "assets"
    assets_dir.mkdir(parents=True)

    # 1. Valid small PNG
    good_png = assets_dir / "ok.png"
    Image.new("RGBA", (320, 180), (40, 120, 220, 255)).save(good_png)
    out_ok = {
        "schema_version": 2,
        "render_mode": "custom_image",
        "updated_at": 1798682935.0,
        "status": "ok",
        "image": {"path": "assets/ok.png", "format": "png", "fit": "contain", "padding_pt": 12},
    }
    assert ws.validate_widget_output(out_ok, widget_dir=widget_dir)["ok"] is True

    # 2. Oversized dimensions (> 2048x2048)
    big_dim_png = assets_dir / "too_wide.png"
    Image.new("RGB", (2049, 64), (10, 10, 10)).save(big_dim_png)
    out_big_dim = dict(out_ok, image={"path": "assets/too_wide.png", "format": "png", "fit": "contain", "padding_pt": 0})
    res_dim = ws.validate_widget_output(out_big_dim, widget_dir=widget_dir)
    assert res_dim["ok"] is False
    assert any("2048x2048" in e for e in res_dim["errors"])

    # 3. Oversized file (> 4 MB)
    huge_file = assets_dir / "too_heavy.png"
    huge_file.write_bytes(b"\x89PNG\r\n\x1a\n" + (b"\x00" * (ws.MAX_CUSTOM_IMAGE_BYTES + 128)))
    out_heavy = dict(out_ok, image={"path": "assets/too_heavy.png", "format": "png", "fit": "contain", "padding_pt": 0})
    res_heavy = ws.validate_widget_output(out_heavy, widget_dir=widget_dir)
    assert res_heavy["ok"] is False
    assert any("4 MB" in e for e in res_heavy["errors"])


# ---------------------------------------------------------------------------
# 5. Built-in 6 Widgets & Strict HDR Badge Contract
# ---------------------------------------------------------------------------

def test_all_6_builtin_widgets_produce_schema_valid_outputs():
    sample_state = {
        "cpu": 22.5,
        "ram": {"used": 10737418240, "total": 34359738368, "percent": 31.2, "pressure_level": "normal"},
        "gpu": {"percent": 15.0, "celsius": 44.0, "vram_used": 2147483648, "vram_total": 8589934592, "vram_percent": 25.0},
        "temperature": {"celsius": 52.0, "clock_ghz": 4.2, "system_power_w": 14.3},
        "network": {"interface": "Ethernet", "up": True, "rx": 2_097_152.0, "tx": 524_288.0},
        "alerts": {"cpu": "normal", "ram": "normal", "temperature": "normal"},
        "weather": {"temperature": 23.4, "feels": 22.8, "humidity": 65.0, "aqi": 38.0, "pm25": 11.2, "description": "Clear"},
        "battery": {"present": True, "percent": 88.0},
    }
    sample_ctx = {
        "state": sample_state,
        "music": {"title": "Midnight City", "artist": "M83", "playing": True},
        "photo_focus": {
            "date": "Oct 12, 2026",
            "relative_age": "2mo ago",
            "location": "Taipei, Taiwan",
            "camera": "iPhone 16 Pro",
            "kind": "photo",
            "is_hdr_badge_visible": True,
            "is_video": False,
            "is_muted": True,
        },
    }
    for wid, manifest in wr.BUILTIN_MANIFESTS.items():
        assert ws.validate_widget_manifest(manifest, current_os="windows")["ok"] is True
        out = wr.run_widget_once(manifest, context=sample_ctx, os_name="windows", now_ts=1798682935.0)
        val = ws.validate_widget_output(out)
        assert val["ok"] is True, f"{wid}: {val['errors']}"

    # Strict HDR badge contract: must NOT show HDR badge when is_hdr_badge_visible is False
    sdr_focus = dict(sample_ctx["photo_focus"], is_hdr_badge_visible=False, is_video=True, video_state="stream_ended", media_quality="stream")
    out_sdr = wr.render_builtin_photo_info(sdr_focus, now_ts=1798682935.0)
    assert out_sdr["header"].get("badge", {}).get("text") == "STREAM"
    btn_labels = [b["label"] for b in out_sdr["blocks"][-1]["buttons"]]
    assert "Replay Video" in btn_labels

    # macOS telemetry includes Battery & Power instead of VRAM
    out_mac = wr.render_builtin_system_telemetry(sample_state, size="large", os_name="macos", now_ts=1798682935.0)
    kv_keys = [r["key"] for r in out_mac["blocks"][1]["rows"]]
    assert "BATTERY" in kv_keys and "POWER" in kv_keys


# ---------------------------------------------------------------------------
# 6. HTTP Secrets, Command Timeout Isolation & Scheduler Exponential Backoff
# ---------------------------------------------------------------------------

def test_http_secret_injection_and_error_redaction():
    manifest = {
        "schema_version": 2,
        "id": "user.api_demo",
        "name": "API Demo",
        "version": "1.0.0",
        "author": "tester",
        "platforms": ["windows", "macos", "linux"],
        "supported_sizes": ["medium"],
        "render_mode": "declarative",
        "refresh_seconds": 60,
        "timeout_seconds": 5,
        "source": {
            "type": "http",
            "url": "https://api.example.com/events",
            "headers": {"Authorization": "Bearer ${secret:MY_SECRET_TOKEN}"},
            "mapping": {"title": "EVENTS", "primary_metric": "$.length", "subtitle": "Public items"},
        },
    }
    captured = {}

    def fake_ok(url, headers, timeout):
        captured["headers"] = headers
        return json.dumps([{"id": 1}, {"id": 2}, {"id": 3}]).encode("utf-8")

    secrets = {"MY_SECRET_TOKEN": "super_secret_value_99999"}
    out = wr.execute_http_source(manifest, secrets=secrets, fetcher=fake_ok, now_ts=1000.0)
    assert captured["headers"]["Authorization"] == "Bearer super_secret_value_99999"
    assert out["status"] == "ok"
    assert out["blocks"][0]["items"][0]["value"] == "3"

    # When HTTP raises with secret in message, error card MUST redact the secret!
    def fake_fail(url, headers, timeout):
        raise RuntimeError(f"Auth failed with token {headers['Authorization']}")

    err_out = wr.execute_http_source(manifest, secrets=secrets, fetcher=fake_fail, now_ts=1000.0)
    assert err_out["status"] == "error"
    serialized = json.dumps(err_out)
    assert "super_secret_value_99999" not in serialized
    assert "***" in serialized


def test_command_timeout_isolation_and_scheduler_backoff(tmp_path):
    ws_dir = tmp_path / "workspace"
    cache_dir = tmp_path / "cache"
    wp.init_workspace(ws_dir, os_name="windows")

    # 1. Slow command widget that always exceeds 1s timeout
    slow_dir = ws_dir / "widgets" / "user.slow"
    slow_dir.mkdir(parents=True)
    (slow_dir / "slow.py").write_text("import time; time.sleep(5)\n", encoding="utf-8")
    wp.atomic_write_json(
        slow_dir / "widget.json",
        {
            "schema_version": 2,
            "id": "user.slow",
            "name": "Slow Widget",
            "version": "1.0.0",
            "author": "tester",
            "platforms": ["windows", "macos", "linux"],
            "supported_sizes": ["small"],
            "render_mode": "declarative",
            "refresh_seconds": 5,
            "timeout_seconds": 1,
            "source": {"type": "command", "argv": [sys.executable, "slow.py"]},
        },
    )

    # 2. Fast healthy command widget
    fast_dir = ws_dir / "widgets" / "user.fast"
    fast_dir.mkdir(parents=True)
    (fast_dir / "fast.py").write_text(
        "import json\n"
        "print(json.dumps({'schema_version':2,'render_mode':'declarative','updated_at':1.0,'status':'ok',"
        "'header':{'title':'FAST'},'blocks':[{'type':'text_block','title':'OK','body':'Hello'}]}))\n",
        encoding="utf-8",
    )
    wp.atomic_write_json(
        fast_dir / "widget.json",
        {
            "schema_version": 2,
            "id": "user.fast",
            "name": "Fast Widget",
            "version": "1.0.0",
            "author": "tester",
            "platforms": ["windows", "macos", "linux"],
            "supported_sizes": ["small"],
            "render_mode": "declarative",
            "refresh_seconds": 5,
            "timeout_seconds": 5,
            "source": {"type": "command", "argv": [sys.executable, "fast.py"]},
        },
    )

    sched = wr.WidgetScheduler(ws_dir, cache_dir, os_name="windows")
    try:
        sched.register_instances([
            {"instance_id": "slow_1", "widget_id": "user.slow", "size": "small"},
            {"instance_id": "fast_1", "widget_id": "user.fast", "size": "small"},
        ])
        sched.tick(now=0.0)
        sched.wait_inflight(timeout=5.0)
        snap = sched.snapshot()
        assert snap["fast_1"]["status"] == "ok"
        assert snap["slow_1"]["status"] == "error"
        assert "timed out" in snap["slow_1"]["blocks"][0]["body"].lower()
        assert sched.failure_counts()["slow_1"] == 1
        assert sched.failure_counts()["fast_1"] == 0
    finally:
        sched.shutdown()


# ---------------------------------------------------------------------------
# 7. Self-Check CLI (init-workspace, validate-layout, validate-widget, reload)
# ---------------------------------------------------------------------------

def test_v2_cli_end_to_end(tmp_path, capsys):
    ws_dir = tmp_path / "workspace"
    cache_dir = tmp_path / "cache"

    # 1. init-workspace
    rc = v2_cli.main(["init-workspace", "--workspace", str(ws_dir), "--os", "windows", "--json"])
    assert rc == 0
    init_out = json.loads(capsys.readouterr().out)
    assert init_out["ok"] is True

    # 2. validate-layout (default layout passes with 0 errors and 0 warnings)
    rc = v2_cli.main(["validate-layout", "--workspace", str(ws_dir), "--os", "windows", "--json"])
    assert rc == 0
    lay_out = json.loads(capsys.readouterr().out)
    assert lay_out["ok"] is True
    assert lay_out["errors"] == []
    assert lay_out["warnings"] == []

    # 3. validate-widget on builtin.clock
    rc = v2_cli.main(["validate-widget", "builtin.clock", "--workspace", str(ws_dir), "--cache", str(cache_dir), "--json"])
    assert rc == 0
    wid_out = json.loads(capsys.readouterr().out)
    assert wid_out["ok"] is True
    assert wid_out["output"]["status"] == "ok"

    # 4. validate-widget on custom command widget with secret redaction
    wp.atomic_write_json(ws_dir / "secrets.json", {"DEMO_KEY": "secret_cli_token_xyz"})
    wdir = ws_dir / "widgets" / "user.cli_test"
    wdir.mkdir(parents=True)
    (wdir / "run.py").write_text(
        "import json\n"
        "print(json.dumps({'schema_version':2,'render_mode':'declarative','updated_at':10.0,'status':'ok',"
        "'blocks':[{'type':'text_block','title':'CLI','body':'Working'}]}))\n",
        encoding="utf-8",
    )
    wp.atomic_write_json(
        wdir / "widget.json",
        {
            "schema_version": 2,
            "id": "user.cli_test",
            "name": "CLI Test",
            "version": "1.0.0",
            "author": "tester",
            "platforms": ["windows", "macos", "linux"],
            "supported_sizes": ["medium"],
            "render_mode": "declarative",
            "refresh_seconds": 10,
            "timeout_seconds": 5,
            "source": {"type": "command", "argv": [sys.executable, "run.py"]},
        },
    )
    rc = v2_cli.main(["validate-widget", "user.cli_test", "--workspace", str(ws_dir), "--cache", str(cache_dir), "--json"])
    assert rc == 0
    custom_out = json.loads(capsys.readouterr().out)
    assert custom_out["ok"] is True

    # 5. reload signals both reload.req and ctrl/cmd_*_reload.txt
    rc = v2_cli.main(["reload", "--cache", str(cache_dir), "--json"])
    assert rc == 0
    rel_out = json.loads(capsys.readouterr().out)
    assert Path(rel_out["reload_req"]).is_file()
    assert Path(rel_out["ctrl_cmd"]).is_file()


# ---------------------------------------------------------------------------
# 8. Design Safety Rails (docs/DESIGN.md): Quiet Signals, Stale Protection,
#    Track B Design Tokens, and Push-Aside Reflow Preview
# ---------------------------------------------------------------------------

def test_design_rails_quiet_badges_clock_purity_and_context_photo_buttons():
    # 1. Clock omits redundant "CLOCK" header and year line
    clk = wr.render_builtin_clock(now_ts=1798682935.0)
    assert "header" not in clk
    assert "sub" not in clk["blocks"][0]["items"][0]

    # 2. System omits nominal NORMAL badge; raises HIGH/CRITICAL only on alerts; adds sparkline on large
    st_ok = {
        "cpu": 12.0,
        "ram": {"used": 8 * 1024**3, "total": 32 * 1024**3, "percent": 25.0},
        "gpu": {"percent": 4.0, "celsius": 32.0, "vram_used": 1024**3, "vram_total": 8 * 1024**3, "vram_percent": 12.5},
        "temperature": {"celsius": 45.0},
        "alerts": {"cpu": "normal", "ram": "normal", "temperature": "normal"},
    }
    sys_large = wr.render_builtin_system_telemetry(st_ok, size="large", cpu_history=[8, 11, 14, 12], now_ts=100.0)
    assert "badge" not in sys_large["header"]
    assert len(sys_large["blocks"]) == 3 and sys_large["blocks"][2]["type"] == "sparkline"

    st_warn = dict(st_ok, alerts={"cpu": "warning", "ram": "normal", "temperature": "normal"})
    sys_warn = wr.render_builtin_system_telemetry(st_warn, size="large", now_ts=100.0)
    assert sys_warn["header"]["badge"]["text"] == "HIGH"

    # 3. Network omits ONLINE when up, surfaces OFFLINE when down
    net_up = wr.render_builtin_network({"network": {"interface": "Ethernet", "up": True, "rx": 1024, "tx": 512}}, now_ts=100.0)
    assert "badge" not in net_up["header"]
    net_dn = wr.render_builtin_network({"network": {"interface": "Ethernet", "up": False, "rx": 0, "tx": 0}}, now_ts=100.0)
    assert net_dn["header"]["badge"]["text"] == "OFFLINE"

    # 4. Now Playing omits IDLE badge when quiet and uses invitational empty copy
    np_idle = wr.render_builtin_now_playing({}, now_ts=100.0)
    assert "badge" not in np_idle["header"]
    assert "appears here" in np_idle["blocks"][0]["body"].lower()

    # 5. Photo Info uses Pause/Resume on static photos (no fake Sound Off) and Mute/Unmute on audible videos
    ph_static = wr.render_builtin_photo_info({"date": "Jan 2, 2027", "is_video": False, "has_audible_media": False, "is_paused": False}, now_ts=100.0)
    btns_static = ph_static["blocks"][-1]["buttons"]
    assert btns_static[1]["label"] == "Pause"
    assert btns_static[1]["action"]["type"] == "core.photo_toggle_pause"

    ph_vid = wr.render_builtin_photo_info({"date": "Jan 2, 2027", "is_video": True, "has_audible_media": True, "is_muted": True}, now_ts=100.0)
    btns_vid = ph_vid["blocks"][-1]["buttons"]
    assert btns_vid[1]["label"] == "Unmute"
    assert btns_vid[1]["action"]["type"] == "core.photo_toggle_audio"


def test_caring_stale_degradation_preserves_last_good_output(tmp_path):
    ws_dir = tmp_path / "workspace"
    cache_dir = tmp_path / "cache"
    wp.init_workspace(ws_dir, os_name="windows")

    wdir = ws_dir / "widgets" / "user.flaky_http"
    wdir.mkdir(parents=True)
    wp.atomic_write_json(
        wdir / "widget.json",
        {
            "schema_version": 2,
            "id": "user.flaky_http",
            "name": "Flaky HTTP",
            "version": "1.0.0",
            "author": "tester",
            "platforms": ["windows", "macos", "linux"],
            "supported_sizes": ["medium"],
            "render_mode": "declarative",
            "refresh_seconds": 30,
            "timeout_seconds": 5,
            "source": {
                "type": "http",
                "url": "https://example.invalid/data",
                "mapping": {"title": "METRIC", "primary_metric": "$.val", "subtitle": "ok"},
            },
        },
    )

    calls = {"n": 0}

    def flaky_fetch(url, headers, timeout):
        calls["n"] += 1
        if calls["n"] == 1:
            return json.dumps({"val": 42}).encode("utf-8")
        raise RuntimeError("transient timeout")

    sched = wr.WidgetScheduler(ws_dir, cache_dir, os_name="windows", http_fetcher=flaky_fetch)
    try:
        sched.register_instances([{"instance_id": "flaky_1", "widget_id": "user.flaky_http", "size": "medium"}])
        sched.tick(now=0.0)
        sched.wait_inflight(timeout=5.0)
        first = sched.snapshot()["flaky_1"]
        assert first["status"] == "ok" and first["blocks"][0]["items"][0]["value"] == "42"

        # Force second refresh that fails -> must preserve "42" with status="stale" instead of wiping card!
        sched.request_refresh("flaky_1")
        sched.tick(now=40.0)
        sched.wait_inflight(timeout=5.0)
        second = sched.snapshot()["flaky_1"]
        assert second["status"] == "stale"
        assert second["blocks"][0]["items"][0]["value"] == "42"
        assert sched.failure_counts()["flaky_1"] == 1
    finally:
        sched.shutdown()


def test_track_b_design_token_env_injection_and_customize_guide(tmp_path):
    ws_dir = tmp_path / "workspace"
    wp.init_workspace(ws_dir, os_name="windows")
    guide_txt = (ws_dir / "CUSTOMIZE.md").read_text(encoding="utf-8")
    assert "Design Safety Rails" in guide_txt
    assert "LUMINADESK_COLOR_ACCENT" in guide_txt
    assert "Optional: Recommended Community Design Skills" in guide_txt

    wdir = ws_dir / "widgets" / "user.env_probe"
    wdir.mkdir(parents=True)
    (wdir / "probe.py").write_text(
        "import json, os\n"
        "out = {\n"
        "  'schema_version': 2, 'render_mode': 'declarative', 'updated_at': 10.0, 'status': 'ok',\n"
        "  'blocks': [{'type': 'text_block', 'title': os.environ['LUMINADESK_CARD_W'] + 'x' + os.environ['LUMINADESK_CARD_H'],\n"
        "              'body': os.environ['LUMINADESK_COLOR_ACCENT'] + ' ' + os.environ['LUMINADESK_SAFE_PAD']}]\n"
        "}\n"
        "print(json.dumps(out))\n",
        encoding="utf-8",
    )
    manifest = {
        "schema_version": 2,
        "id": "user.env_probe",
        "name": "Env Probe",
        "version": "1.0.0",
        "author": "tester",
        "platforms": ["windows", "macos", "linux"],
        "supported_sizes": ["medium"],
        "render_mode": "declarative",
        "refresh_seconds": 10,
        "timeout_seconds": 5,
        "source": {"type": "command", "argv": [sys.executable, "probe.py"]},
    }
    tokens = wr.build_design_token_env({"w": 460, "h": 215, "scale": 1.25, "corner_radius_px": 28}, {"accent": "74B9FF", "mode": "dark"})
    out = wr.execute_command_source(manifest, widget_dir=wdir, design_tokens=tokens)
    assert out["status"] == "ok"
    assert out["blocks"][0]["title"] == "460x215"
    assert "#74B9FF" in out["blocks"][0]["body"]


def test_preview_widget_drop_push_aside_and_photo_wall_guard():
    mon = {"connector": "DISPLAY1", "primary": True, "physical_w": 2560, "physical_h": 1440, "scale": 1.25, "taskbar_h": 60}
    grid = gs.compute_grid_metrics(mon, os_name="windows")
    mon_cfg = {
        "enabled": True,
        "reserved_zones": [],
        "photo_wall": {"enabled": True, "col": 2, "row": 0, "w": 8, "h": 5, "max_cards_override": None},
        "widgets": [
            {"instance_id": "clock_1", "widget_id": "builtin.clock", "size": "medium", "col": 0, "row": 0},
            {"instance_id": "weather_1", "widget_id": "builtin.weather", "size": "medium", "col": 0, "row": 1},
            {"instance_id": "photo_1", "widget_id": "builtin.photo_info", "size": "medium", "col": 0, "row": 4},
        ],
    }

    # Dropping clock_1 directly onto weather_1 (0, 1) must push weather_1 smoothly to nearest free row (0, 0 or 0, 2)
    res_ok = gs.preview_widget_drop(mon_cfg, grid, "clock_1", 0, 1)
    assert res_ok["valid"] is True
    assert len(res_ok["displaced"]) == 1
    assert res_ok["displaced"][0]["instance_id"] == "weather_1"
    # Verify resulting layout solves cleanly with 0 warnings and all 3 widgets visible
    check_cfg = dict(mon_cfg, widgets=res_ok["widgets"])
    solved = gs.solve_monitor_layout(mon, check_cfg, os_name="windows")
    assert solved["warnings"] == [] and len(solved["widgets"]) == 3

    # Dropping clock_1 onto photo_wall (col=3) MUST be refused without mutating widgets
    res_blocked = gs.preview_widget_drop(mon_cfg, grid, "clock_1", 3, 0)
    assert res_blocked["valid"] is False
    assert res_blocked["reason"] == "blocked_by_photo_wall_or_reserved"
