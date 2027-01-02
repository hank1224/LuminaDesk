"""Automated tests for LuminaDesk Windows 11 installer, uninstaller, PawnIO hardening, and v1.0 release ZIP."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core"))

import collector_win as col  # noqa: E402


pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows-only installation & packaging tests")


def _run_ps(script: Path, *args: str, cwd: Path | None = None, env: dict | None = None) -> subprocess.CompletedProcess:
    run_env = dict(env if env is not None else os.environ)
    # Clear PSModulePath so Windows PowerShell 5.1 does not inherit PowerShell 7 (pwsh) modules
    run_env.pop("PSModulePath", None)
    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script),
        *args,
    ]
    return subprocess.run(
        cmd,
        cwd=str(cwd or ROOT),
        env=run_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=240,
        check=False,
    )


def test_powershell_scripts_syntax_valid():
    """All Windows PowerShell scripts must parse cleanly under Windows PowerShell 5.1 with zero syntax errors."""
    ps_check = (
        "$ErrorActionPreference = 'Stop'; "
        "$scripts = Get-ChildItem -Path 'scripts' -Filter '*.ps1'; "
        "if (-not $scripts) { throw 'No ps1 scripts found' }; "
        "foreach ($s in $scripts) { "
        "  $t = $null; $e = $null; "
        "  [System.Management.Automation.Language.Parser]::ParseFile($s.FullName, [ref]$t, [ref]$e) | Out-Null; "
        "  if ($e -and $e.Count -gt 0) { throw ($s.Name + ': ' + ($e | ForEach-Object { $_.Message } | Out-String)) }; "
        "  Write-Output ('OK:' + $s.Name) "
        "}"
    )
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command", ps_check],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"Syntax check failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    for expected in (
        "OK:install_windows.ps1",
        "OK:uninstall_windows.ps1",
        "OK:setup_pawnio.ps1",
        "OK:start_luminadesk.ps1",
        "OK:install_autostart.ps1",
        "OK:pack_release_windows.ps1",
    ):
        assert expected in proc.stdout


def test_windows_config_and_cache_resolution_priority(tmp_path, monkeypatch):
    """Explicit arg > env var > install_meta.json > default standalone/dev path."""
    fake_root = tmp_path / "app"
    fake_root.mkdir()
    (fake_root / "config").mkdir()
    (fake_root / "config" / "settings.example.json").write_text(
        json.dumps({"photo_frame": {"source_dir": "assets/demo/photos"}}),
        encoding="utf-8",
    )

    monkeypatch.delenv("LUMINADESK_CONFIG_DIR", raising=False)
    monkeypatch.delenv("LUMINADESK_CACHE_DIR", raising=False)

    # 1. Plain checkout without install_meta.json -> <root>/config
    assert col.resolve_config_dir(fake_root) == (fake_root / "config").resolve()

    # 2. install_meta.json redirects both config_dir and cache_dir
    meta_cfg = tmp_path / "standalone_cfg"
    meta_cache = tmp_path / "standalone_cache"
    (fake_root / "install_meta.json").write_text(
        json.dumps({"config_dir": str(meta_cfg), "cache_dir": str(meta_cache)}),
        encoding="utf-8",
    )
    assert col.resolve_config_dir(fake_root) == meta_cfg.resolve()
    assert col.resolve_cache_dir(fake_root) == meta_cache.resolve()

    # 3. Environment variable overrides install_meta.json
    env_cfg = tmp_path / "env_cfg"
    env_cache = tmp_path / "env_cache"
    monkeypatch.setenv("LUMINADESK_CONFIG_DIR", str(env_cfg))
    monkeypatch.setenv("LUMINADESK_CACHE_DIR", str(env_cache))
    assert col.resolve_config_dir(fake_root) == env_cfg.resolve()
    assert col.resolve_cache_dir(fake_root) == env_cache.resolve()

    # 4. Explicit argument overrides env var
    explicit_cfg = tmp_path / "explicit_cfg"
    explicit_cache = tmp_path / "explicit_cache"
    assert col.resolve_config_dir(fake_root, explicit_cfg) == explicit_cfg.resolve()
    assert col.resolve_cache_dir(fake_root, explicit_cache) == explicit_cache.resolve()

    # 5. load_settings bootstraps settings.json into resolved config_dir
    loaded = col.load_settings(fake_root, explicit_cfg)
    assert loaded["photo_frame"]["source_dir"] == "assets/demo/photos"
    assert (explicit_cfg / "settings.json").is_file()


def test_setup_pawnio_cpu_check_and_hash_guard():
    """setup_pawnio.ps1 -CheckOnly works without admin and reports CPU compatibility cleanly."""
    proc = _run_ps(ROOT / "scripts" / "setup_pawnio.ps1", "-CheckOnly")
    assert proc.returncode == 0, f"setup_pawnio -CheckOnly failed:\n{proc.stdout}\n{proc.stderr}"
    assert "CPU Vendor:" in proc.stdout
    assert "CPU Family:" in proc.stdout
    assert "Supported:" in proc.stdout

    # Verify pinned SHA-256 constants match bundled AMDFamily17.bin and official PawnIO 2.2.0
    script_text = (ROOT / "scripts" / "setup_pawnio.ps1").read_text(encoding="utf-8")
    mod_sha = hashlib.sha256((ROOT / "assets" / "pawnio" / "AMDFamily17.bin").read_bytes()).hexdigest().upper()
    assert mod_sha in script_text
    assert "1F519A22E47187F70A1379A48CA604981C4FCF694F4E65B734AAA74A9FBA3032" in script_text
    assert "Get-AuthenticodeSignature" in script_text


def test_pack_release_windows_and_full_downloads_folder_lifecycle(tmp_path):
    """End-to-end simulation of an ordinary user downloading v1.0 ZIP into a CJK Downloads folder:
    1. Build LuminaDesk-v1.0.0-windows.zip + .sha256 via pack_release_windows.ps1
    2. Verify archive contents (no personal secrets/settings, no .venv, has Install/Uninstall .cmd)
    3. Extract ZIP into simulated 'Downloads/下載 測試' folder with CJK + spaces
    4. Run Install-LuminaDesk.cmd into isolated InstallDir / ConfigDir / CacheDir / StartMenuDir
    5. Delete the simulated Downloads folder completely
    6. Verify standalone app works independently (config resolution, Start Menu .lnk, uninstall preserves config, -Purge removes all)
    """
    out_dir = tmp_path / "dist"
    pack = _run_ps(
        ROOT / "scripts" / "pack_release_windows.ps1",
        "-Version",
        "v1.0.0-test",
        "-OutDir",
        str(out_dir),
    )
    assert pack.returncode == 0, f"pack_release_windows failed:\n{pack.stdout}\n{pack.stderr}"

    archive = out_dir / "LuminaDesk-v1.0.0-test-windows.zip"
    sha_file = out_dir / "LuminaDesk-v1.0.0-test-windows.zip.sha256"
    assert archive.is_file() and archive.stat().st_size > 100_000
    assert sha_file.is_file()

    # Verify SHA-256 sidecar matches archive
    expected_hex, expected_name = sha_file.read_text(encoding="utf-8").strip().split()
    actual_hex = hashlib.sha256(archive.read_bytes()).hexdigest().lower()
    assert actual_hex == expected_hex
    assert expected_name == archive.name

    # Verify ZIP contents hygiene
    with zipfile.ZipFile(archive, "r") as zf:
        names = [n.replace("\\", "/") for n in zf.namelist()]
    prefix = "LuminaDesk-v1.0.0-test-windows/"
    assert f"{prefix}Install-LuminaDesk.cmd" in names
    assert f"{prefix}Uninstall-LuminaDesk.cmd" in names
    assert f"{prefix}README-QuickStart.txt" in names
    assert f"{prefix}VERSION" in names
    assert f"{prefix}core/gpu_shell.py" in names
    assert f"{prefix}core/collector_win.py" in names
    assert f"{prefix}core/photoframe_win.py" in names
    assert f"{prefix}assets/shaders/luminadesk.hlsl" in names
    assert f"{prefix}assets/pawnio/AMDFamily17.bin" in names
    assert f"{prefix}config/settings.example.json" in names
    assert f"{prefix}scripts/install_windows.ps1" in names
    assert f"{prefix}scripts/uninstall_windows.ps1" in names

    # Must NEVER leak personal config, secrets, .venv, macOS/Linux files, or __pycache__
    assert not any(n.endswith("/config/settings.json") for n in names)
    assert not any(n.endswith("/config/api_keys.json") for n in names)
    assert not any("/.venv/" in n for n in names)
    assert not any("__pycache__" in n for n in names)
    assert not any("/platforms/macos/" in n or "/platforms/linux/" in n for n in names)

    # Simulate ordinary user extracting ZIP inside a CJK + spaces Downloads folder
    downloads_dir = tmp_path / "模擬 下載 資料夾"
    downloads_dir.mkdir(parents=True)
    with zipfile.ZipFile(archive, "r") as zf:
        zf.extractall(downloads_dir)

    extracted = downloads_dir / "LuminaDesk-v1.0.0-test-windows"
    assert (extracted / "Install-LuminaDesk.cmd").is_file()

    # Isolated standalone targets (never touch host live %LOCALAPPDATA%\LuminaDesk or HKCU Run!)
    install_dir = tmp_path / "LocalAppData" / "LuminaDesk" / "app"
    config_dir = tmp_path / "LocalAppData" / "LuminaDesk" / "config"
    cache_dir = tmp_path / "LocalAppData" / "LuminaDesk" / "cache"
    start_menu_dir = tmp_path / "StartMenu" / "LuminaDesk"

    env = os.environ.copy()
    env["LUMINADESK_NO_PAUSE"] = "1"

    # Run via the exact double-click entry point Install-LuminaDesk.cmd!
    cmd_run = subprocess.run(
        [
            "cmd.exe",
            "/c",
            str(extracted / "Install-LuminaDesk.cmd"),
            "-InstallDir",
            str(install_dir),
            "-ConfigDir",
            str(config_dir),
            "-CacheDir",
            str(cache_dir),
            "-StartMenuDir",
            str(start_menu_dir),
            "-PythonExe",
            sys.executable,
            "-SkipWinget",
            "-NoAutostart",
            "-NoLaunch",
        ],
        cwd=str(extracted),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=240,
        check=False,
    )
    assert cmd_run.returncode == 0, f"Install-LuminaDesk.cmd failed:\nSTDOUT:\n{cmd_run.stdout}\nSTDERR:\n{cmd_run.stderr}"

    # Verify standalone install artifacts
    venv_py = install_dir / ".venv" / "Scripts" / "python.exe"
    assert venv_py.is_file()
    assert (install_dir / "install_meta.json").is_file()
    assert (config_dir / "settings.json").is_file()
    assert (start_menu_dir / "LuminaDesk.lnk").is_file()
    assert (start_menu_dir / "LuminaDesk Settings.lnk").is_file()
    assert (start_menu_dir / "Uninstall LuminaDesk.lnk").is_file()

    # Record a custom user setting so we verify reinstall & default uninstall preserve user settings!
    user_cfg_path = config_dir / "settings.json"
    user_cfg = json.loads(user_cfg_path.read_text(encoding="utf-8"))
    user_cfg["glass"]["style"] = "frosted"
    user_cfg_path.write_text(json.dumps(user_cfg, indent=2) + "\n", encoding="utf-8")

    # CRITICAL: Delete the entire simulated Downloads folder + ZIP!
    shutil.rmtree(downloads_dir)
    archive.unlink()
    assert not downloads_dir.exists()

    # Verify standalone app runs cleanly AFTER Downloads folder is completely gone
    probe = subprocess.run(
        [
            str(venv_py),
            "-c",
            (
                "import sys; sys.path.insert(0, r'core'); "
                "import collector_win as col; "
                "cfg = col.load_settings(); "
                "assert cfg['glass']['style'] == 'frosted', cfg['glass']; "
                "print('STANDALONE_OK', col.resolve_config_dir(), col.resolve_cache_dir())"
            ),
        ],
        cwd=str(install_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert probe.returncode == 0 and "STANDALONE_OK" in probe.stdout, f"Standalone probe failed:\n{probe.stdout}\n{probe.stderr}"

    # Run photoframe_win --once from standalone install (must read demo photos & write to isolated cache_dir)
    pf_once = subprocess.run(
        [str(venv_py), str(install_dir / "core" / "photoframe_win.py"), "--once"],
        cwd=str(install_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    assert pf_once.returncode == 0, f"Standalone photoframe_win --once failed:\n{pf_once.stdout}\n{pf_once.stderr}"
    assert (cache_dir / "frame.json").is_file()

    # Run uninstaller from INSIDE install_dir (default: preserves config_dir, removes app/cache/Start Menu)
    uninst = _run_ps(
        install_dir / "scripts" / "uninstall_windows.ps1",
        "-InstallDir",
        str(install_dir),
        "-ConfigDir",
        str(config_dir),
        "-CacheDir",
        str(cache_dir),
        "-StartMenuDir",
        str(start_menu_dir),
        "-SkipRegistry",
        "-SkipScheduledTask",
        "-SkipProcessStop",
        cwd=install_dir,
    )
    assert uninst.returncode == 0, f"Uninstall failed:\n{uninst.stdout}\n{uninst.stderr}"
    assert not install_dir.exists()
    assert not cache_dir.exists()
    assert not start_menu_dir.exists()
    # User config MUST be preserved by default!
    assert user_cfg_path.is_file()
    assert json.loads(user_cfg_path.read_text(encoding="utf-8"))["glass"]["style"] == "frosted"

    # Run uninstaller with -Purge -> removes config_dir and empty parent folder cleanly
    uninst_purge = _run_ps(
        ROOT / "scripts" / "uninstall_windows.ps1",
        "-InstallDir",
        str(install_dir),
        "-ConfigDir",
        str(config_dir),
        "-CacheDir",
        str(cache_dir),
        "-StartMenuDir",
        str(start_menu_dir),
        "-Purge",
        "-SkipRegistry",
        "-SkipScheduledTask",
        "-SkipProcessStop",
    )
    assert uninst_purge.returncode == 0, f"Uninstall -Purge failed:\n{uninst_purge.stdout}\n{uninst_purge.stderr}"
    assert not config_dir.exists()


def test_win_cloud_placeholder_detection_and_zero_hydration(tmp_path, monkeypatch):
    """Cloud-only placeholders must be detected via st_file_attributes without ever calling open()."""
    from types import SimpleNamespace
    import collage_core as cc
    import photoframe_win as pf

    assert pf.is_win_cloud_placeholder(SimpleNamespace(st_file_attributes=cc.WIN_ATTR_RECALL_ON_DATA_ACCESS)) is True
    assert pf.is_win_cloud_placeholder(SimpleNamespace(st_file_attributes=cc.WIN_ATTR_RECALL_ON_OPEN)) is True
    assert pf.is_win_cloud_placeholder(SimpleNamespace(st_file_attributes=cc.WIN_ATTR_OFFLINE)) is True
    assert pf.is_win_cloud_placeholder(SimpleNamespace(st_file_attributes=0x20)) is False

    cloud_file = tmp_path / "IMG_CLOUD.HEIC"
    cloud_file.write_bytes(b"fake" * 2048)

    orig_stat = Path.stat

    def _fake_stat(self, *args, **kwargs):
        if self == cloud_file:
            return SimpleNamespace(st_size=3_500_000, st_file_attributes=cc.WIN_ATTR_RECALL_ON_DATA_ACCESS | 0x20)
        return orig_stat(self, *args, **kwargs)

    def _forbid_open(self, *args, **kwargs):
        raise AssertionError(f"open() must NEVER be called on cloud placeholder {self}")

    monkeypatch.setattr(Path, "stat", _fake_stat)
    monkeypatch.setattr(Path, "open", _forbid_open)
    assert pf.is_readable_media(cloud_file) is False


def test_icloud_jpeg_only_vs_regular_jpeg_folder_hint():
    """Only iCloud-like paths with >=10 JPEGs and 0 HEIC should show the High Efficiency hint."""
    import collage_core as cc

    icloud_h = cc.build_library_health(
        r"D:\Photos\iCloud Photos\Photos",
        folder_exists=True,
        local_photos=25,
        local_videos=2,
        cloud_placeholders=0,
        heic_count=0,
        jpg_count=25,
        platform_hint="windows",
    )
    assert icloud_h["severity"] == "info"
    assert any("Download High Efficiency" in w for w in icloud_h["warnings"])

    regular_h = cc.build_library_health(
        r"D:\Wallpapers\Favorites",
        folder_exists=True,
        local_photos=25,
        local_videos=0,
        cloud_placeholders=0,
        heic_count=0,
        jpg_count=25,
        platform_hint="windows",
    )
    assert regular_h["severity"] == "ok"
    assert regular_h["warnings"] == []


def test_all_placeholder_folder_graceful_demo_fallback(tmp_path, monkeypatch):
    """When all files in a folder are cloud placeholders, MediaLibrary falls back to demo photos cleanly."""
    from types import SimpleNamespace
    import collage_core as cc
    import photoframe_win as pf

    icloud_dir = tmp_path / "iCloud Photos" / "Photos"
    icloud_dir.mkdir(parents=True)
    for i in range(5):
        (icloud_dir / f"IMG_{i:04d}.HEIC").write_bytes(b"\x00" * 16)

    orig_is_cloud = pf.is_win_cloud_placeholder

    class _FakeEntry:
        def __init__(self, real_entry):
            self._e = real_entry
            self.name = real_entry.name
            self.path = real_entry.path

        def is_dir(self, follow_symlinks=False):
            return self._e.is_dir(follow_symlinks=follow_symlinks)

        def is_file(self, follow_symlinks=False):
            return self._e.is_file(follow_symlinks=follow_symlinks)

        def stat(self, follow_symlinks=False):
            if str(icloud_dir) in self.path:
                return SimpleNamespace(st_size=2_500_000, st_file_attributes=cc.WIN_ATTR_RECALL_ON_DATA_ACCESS)
            return self._e.stat(follow_symlinks=follow_symlinks)

    orig_scandir = os.scandir

    class _FakeScandir:
        def __init__(self, path):
            self._ctx = orig_scandir(path)

        def __enter__(self):
            return [_FakeEntry(e) for e in self._ctx.__enter__()]

        def __exit__(self, *args):
            return self._ctx.__exit__(*args)

    monkeypatch.setattr(os, "scandir", _FakeScandir)
    assert orig_is_cloud(SimpleNamespace(st_file_attributes=cc.WIN_ATTR_RECALL_ON_DATA_ACCESS)) is True

    cache_dir = tmp_path / "cache"
    lib = pf.MediaLibrary()
    health = lib.scan(icloud_dir, fallback_demo_dir=ROOT / "assets" / "demo" / "photos", cache=cache_dir)

    assert lib.using_demo_fallback is True
    assert lib.cloud_placeholder_count == 5
    assert len(lib.photos) >= 1
    assert health["severity"] == "warning"
    assert health["using_demo_fallback"] is True
    assert health["cloud_placeholders"] == 5
    assert any("Always keep on this device" in w for w in health["warnings"])

    written = json.loads((cache_dir / "library_health.json").read_text(encoding="utf-8"))
    assert written["cloud_placeholders"] == 5
    assert written["using_demo_fallback"] is True


def test_real_ntfs_offline_attribute_and_progressive_download_lifecycle(tmp_path):
    """End-to-end real Win32 NTFS FILE_ATTRIBUTE_OFFLINE test (NO mocking!) across 4 stages:
    1. All files marked OFFLINE -> skipped safely, demo fallback active, prepare_next_frame() renders cleanly.
    2. Partial download (2 local + 3 OFFLINE) -> switches off demo fallback, renders ONLY local photos, warning stays.
    3. All downloaded (5 local + 0 OFFLINE) -> severity returns to 'ok', warnings cleared.
    4. Missing / empty folder -> graceful demo fallback with clear warning.
    """
    import ctypes
    from PIL import Image
    import photoframe_win as pf

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.SetFileAttributesW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
    k32.SetFileAttributesW.restype = ctypes.c_int

    FILE_ATTRIBUTE_NORMAL = 0x80
    FILE_ATTRIBUTE_OFFLINE = 0x1000

    icloud_dir = tmp_path / "iCloud Photos" / "Photos"
    icloud_dir.mkdir(parents=True)
    files: list[Path] = []
    for i in range(5):
        p = icloud_dir / f"IMG_{i:04d}.jpg"
        Image.new("RGB", (800, 600), (30 + i * 40, 80, 160)).save(p, format="JPEG", quality=92)
        assert k32.SetFileAttributesW(str(p), FILE_ATTRIBUTE_OFFLINE) != 0
        files.append(p)

    cache_dir = tmp_path / "cache"
    demo_dir = ROOT / "assets" / "demo" / "photos"
    cfg = col.read_json(ROOT / "config" / "settings.example.json")
    geo = pf.ReverseGeocoder(cache_dir / "geo.json")
    mon = dict(connector="DISPLAY1", primary=True, x=0, y=0, scale=1.0, physical_w=1920, physical_h=1080, taskbar_h=48)

    try:
        # Stage 1: 100% real NTFS OFFLINE placeholders -> zero local files, demo fallback renders valid frame
        lib = pf.MediaLibrary()
        h1 = lib.scan(icloud_dir, fallback_demo_dir=demo_dir, cache=cache_dir)
        assert h1["cloud_placeholders"] == 5
        assert h1["local_photos"] == 0
        assert h1["using_demo_fallback"] is True
        assert h1["severity"] == "warning"
        assert lib.using_demo_fallback is True and len(lib.photos) >= 1
        for f in files:
            assert pf.is_readable_media(f) is False

        bundle1 = pf.prepare_next_frame(lib, geo, cfg, cache_dir, monitor=mon, layout_mode="hud_and_gallery", allow_video=False)
        assert len(bundle1["payload"]["items"]) >= 1

        # Stage 2: 2 files finish downloading (normal NTFS attr), 3 remain OFFLINE
        for f in files[:2]:
            assert k32.SetFileAttributesW(str(f), FILE_ATTRIBUTE_NORMAL) != 0

        h2 = lib.scan(icloud_dir, fallback_demo_dir=demo_dir, cache=cache_dir, clear_bad_paths=True)
        assert h2["local_photos"] == 2
        assert h2["cloud_placeholders"] == 3
        assert h2["using_demo_fallback"] is False
        assert h2["severity"] == "warning"
        assert {Path(e["path"]).name for e in lib.photos} == {"IMG_0000.jpg", "IMG_0001.jpg"}

        bundle2 = pf.prepare_next_frame(lib, geo, cfg, cache_dir, monitor=mon, layout_mode="hud_and_gallery", allow_video=False)
        picked_names = {Path(it["path"]).name for it in bundle2["payload"]["items"]}
        assert picked_names.issubset({"IMG_0000.jpg", "IMG_0001.jpg"})

        # Stage 3: All 5 finish downloading -> full happy path
        for f in files[2:]:
            assert k32.SetFileAttributesW(str(f), FILE_ATTRIBUTE_NORMAL) != 0

        h3 = lib.scan(icloud_dir, fallback_demo_dir=demo_dir, cache=cache_dir, clear_bad_paths=True)
        assert h3["local_photos"] == 5
        assert h3["cloud_placeholders"] == 0
        assert h3["using_demo_fallback"] is False
        assert h3["severity"] == "ok"
        assert h3["warnings"] == []

        # Stage 4: Missing directory & empty directory both fall back cleanly
        missing_h = lib.scan(tmp_path / "DoesNotExist", fallback_demo_dir=demo_dir, cache=cache_dir)
        assert missing_h["folder_exists"] is False
        assert missing_h["using_demo_fallback"] is True
        assert missing_h["severity"] == "warning"

        empty_dir = tmp_path / "EmptyFolder"
        empty_dir.mkdir()
        empty_h = lib.scan(empty_dir, fallback_demo_dir=demo_dir, cache=cache_dir)
        assert empty_h["folder_exists"] is True
        assert empty_h["using_demo_fallback"] is True
        assert empty_h["severity"] == "warning"
    finally:
        for f in files:
            k32.SetFileAttributesW(str(f), FILE_ATTRIBUTE_NORMAL)


def test_icloud_jpeg_only_and_combined_placeholder_scenarios(tmp_path):
    """Verify real filesystem iCloud JPEG-only (no High Efficiency) and combined JPEG + OFFLINE warnings."""
    import ctypes
    from PIL import Image
    import photoframe_win as pf

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.SetFileAttributesW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
    k32.SetFileAttributesW.restype = ctypes.c_int

    icloud_jpg_dir = tmp_path / "iCloud Photos" / "Photos"
    icloud_jpg_dir.mkdir(parents=True)
    jpgs: list[Path] = []
    for i in range(12):
        p = icloud_jpg_dir / f"IMG_{i:04d}.jpg"
        Image.new("RGB", (640, 480), (20 + i * 15, 110, 140)).save(p, format="JPEG")
        jpgs.append(p)

    # 1. Pure JPEG inside iCloud folder (High Efficiency OFF) -> info hint, still renders SDR cleanly
    h_info = pf.inspect_library_folder(icloud_jpg_dir)
    assert h_info["severity"] == "info"
    assert h_info["local_photos"] == 12 and h_info["heic_count"] == 0 and h_info["jpg_count"] == 12
    assert any("Download High Efficiency" in w for w in h_info["warnings"])

    cache_dir = tmp_path / "cache"
    cfg = col.read_json(ROOT / "config" / "settings.example.json")
    geo = pf.ReverseGeocoder(cache_dir / "geo.json")
    mon = dict(connector="DISPLAY1", primary=True, x=0, y=0, scale=1.0, physical_w=1920, physical_h=1080, taskbar_h=48)
    lib = pf.MediaLibrary()
    lib.scan(icloud_jpg_dir, cache=cache_dir)
    bundle = pf.prepare_next_frame(lib, geo, cfg, cache_dir, monitor=mon, layout_mode="hud_and_gallery", allow_video=False)
    assert len(bundle["payload"]["items"]) >= 1
    assert all(it["is_hdr"] is False for it in bundle["payload"]["items"])

    # 2. Combined: 10 local JPEGs + 2 OFFLINE placeholders -> severity stays 'warning' AND emits BOTH warnings
    try:
        for p in jpgs[:2]:
            assert k32.SetFileAttributesW(str(p), 0x1000) != 0
        h_both = pf.inspect_library_folder(icloud_jpg_dir)
        assert h_both["severity"] == "warning"
        assert h_both["local_photos"] == 10 and h_both["cloud_placeholders"] == 2
        assert len(h_both["warnings"]) == 2
        assert any("Always keep on this device" in w for w in h_both["warnings"])
        assert any("Download High Efficiency" in w for w in h_both["warnings"])
    finally:
        for p in jpgs[:2]:
            k32.SetFileAttributesW(str(p), 0x80)


def test_collector_win_hot_reloads_settings_without_restart(tmp_path):
    """Updating settings.json (e.g. toggling weather off) must hot-reload in collector_win.run()."""
    import threading
    import time

    cfg_dir = tmp_path / "config"
    cache_dir = tmp_path / "cache"
    cfg_dir.mkdir()
    cache_dir.mkdir()

    base = col.read_json(ROOT / "config" / "settings.example.json")
    base["weather"]["enabled"] = True
    settings_path = cfg_dir / "settings.json"
    settings_path.write_text(json.dumps(base, indent=2) + "\n", encoding="utf-8")
    # Seed valid weather cache so test runs offline without waiting on Open-Meteo
    (cache_dir / "weather.json").write_text(
        json.dumps(
            {
                "temperature": 22.0,
                "feels": 21.5,
                "humidity": 65.0,
                "rain": 0.0,
                "wind": 2.0,
                "description": "Clear",
                "fetched_at": time.time(),
            }
        ),
        encoding="utf-8",
    )

    # Run collector in a thread with a short loop stop via monkeypatched time.sleep? Better: run --once before & after,
    # AND test live mtime hot-reload using a subprocess that runs for ~2.5s while we toggle weather.enabled -> False.
    proc = subprocess.Popen(
        [
            sys.executable,
            str(ROOT / "core" / "collector_win.py"),
            "--root",
            str(ROOT),
            "--config-dir",
            str(cfg_dir),
            "--cache",
            str(cache_dir),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        state_path = cache_dir / "state.json"
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline and not state_path.is_file():
            time.sleep(0.1)
        assert state_path.is_file()
        st1 = json.loads(state_path.read_text(encoding="utf-8"))
        assert st1["weather"] is not None

        # Toggle weather.enabled -> False (ensure mtime advances)
        time.sleep(0.05)
        base["weather"]["enabled"] = False
        settings_path.write_text(json.dumps(base, indent=2) + "\n", encoding="utf-8")
        os.utime(settings_path, (time.time() + 2.0, time.time() + 2.0))

        # Wait up to 4s for hot-reloaded state.json to reflect weather == None
        reloaded = False
        deadline2 = time.monotonic() + 4.5
        while time.monotonic() < deadline2:
            st2 = col.read_json(state_path)
            if isinstance(st2, dict) and st2.get("weather") is None:
                reloaded = True
                break
            time.sleep(0.15)
        assert reloaded, "collector_win.py did not hot-reload weather.enabled=False from settings.json"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()



