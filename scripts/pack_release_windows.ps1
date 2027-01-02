<#
.SYNOPSIS
    LuminaDesk Windows 11 Portable Release ZIP Builder (v1.0+).
.DESCRIPTION
    Produces a clean, lightweight (~12 MB) Windows 11 release ZIP and SHA-256 sidecar
    for GitHub Releases containing ONLY Windows runtime files, shaders, fonts, demo photos,
    signed PawnIO AMD module, template configs, and double-click top-level Install/Uninstall
    launchers. Strictly excludes local config/settings.json, config/api_keys.json, .venv,
    __pycache__, and macOS/Linux files.
#>
param(
    [string]$Version = '',
    [string]$OutDir = ''
)

$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $PSScriptRoot
if (-not $OutDir) {
    $OutDir = Join-Path $RepoRoot 'dist'
}

if (-not $Version) {
    $git = Get-Command git.exe -ErrorAction SilentlyContinue
    if ($git) {
        try {
            $desc = & git.exe -C $RepoRoot describe --tags --always --dirty 2>$null
            if ($LASTEXITCODE -eq 0 -and $desc) {
                $Version = ($desc | Select-Object -First 1).Trim()
            }
        } catch {}
    }
    if (-not $Version) { $Version = 'dev' }
}

# Sanitize version label for safe filenames
$SafeVersion = ($Version -replace '[^A-Za-z0-9._-]+', '-').Trim('-')
if (-not $SafeVersion) { $SafeVersion = 'dev' }

$PkgName = "LuminaDesk-$SafeVersion-windows"
$ArchiveName = "$PkgName.zip"

New-Item -ItemType Directory -Path $OutDir -Force | Out-Null
$OutDirFull = ([System.IO.Path]::GetFullPath($OutDir)).TrimEnd('\')
$ArchivePath = Join-Path $OutDirFull $ArchiveName
$ShaPath = "$ArchivePath.sha256"

function Write-Utf8NoBom([string]$PathStr, [string]$Content) {
    $parent = Split-Path -Parent $PathStr
    if ($parent -and -not (Test-Path -LiteralPath $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    $enc = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($PathStr, $Content, $enc)
}

function Write-CrLfAscii([string]$PathStr, [string[]]$Lines) {
    $parent = Split-Path -Parent $PathStr
    if ($parent -and -not (Test-Path -LiteralPath $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    $text = ($Lines -join "`r`n") + "`r`n"
    $enc = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($PathStr, $text, $enc)
}

function Get-Sha256HexLower([string]$FilePath) {
    $sha = [System.Security.Cryptography.SHA256]::Create()
    $stream = [System.IO.File]::OpenRead($FilePath)
    try {
        $bytes = $sha.ComputeHash($stream)
        return (([System.BitConverter]::ToString($bytes) -replace '-', '').ToLowerInvariant())
    } finally {
        $stream.Dispose()
        $sha.Dispose()
    }
}

function Copy-DirClean([string]$Src, [string]$Dst) {
    if (-not (Test-Path -LiteralPath $Src)) { return }
    New-Item -ItemType Directory -Path $Dst -Force | Out-Null
    Get-ChildItem -LiteralPath $Src -Force | ForEach-Object {
        if ($_.Name -eq '__pycache__' -or $_.Name -like '*.pyc' -or $_.Name -like '*.pyo') {
            return
        }
        $target = Join-Path $Dst $_.Name
        if ($_.PSIsContainer) {
            Copy-DirClean $_.FullName $target
        } else {
            Copy-Item -LiteralPath $_.FullName -Destination $target -Force
        }
    }
}

$TmpWork = Join-Path ([System.IO.Path]::GetTempPath()) ("luminadesk-pack-win-" + [Guid]::NewGuid().ToString('N').Substring(0, 8))
$Stage = Join-Path $TmpWork $PkgName

try {
    New-Item -ItemType Directory -Path $Stage -Force | Out-Null

    # Legal, requirements, and Windows docs
    foreach ($f in @('LICENSE', 'THIRD_PARTY_LICENSES.md', 'requirements.txt')) {
        $srcF = Join-Path $RepoRoot $f
        if (Test-Path -LiteralPath $srcF) {
            Copy-Item -LiteralPath $srcF -Destination (Join-Path $Stage $f) -Force
        }
    }
    $winReadme = Join-Path $RepoRoot 'platforms\windows\README.md'
    if (Test-Path -LiteralPath $winReadme) {
        $dstDocDir = Join-Path $Stage 'platforms\windows'
        New-Item -ItemType Directory -Path $dstDocDir -Force | Out-Null
        Copy-Item -LiteralPath $winReadme -Destination (Join-Path $dstDocDir 'README.md') -Force
    }
    Write-Utf8NoBom (Join-Path $Stage 'VERSION') ($SafeVersion + "`n")

    # Shared & Windows core modules
    Copy-DirClean (Join-Path $RepoRoot 'core') (Join-Path $Stage 'core')

    # Template configs ONLY (strictly never include local settings.json or api_keys.json)
    $cfgDst = Join-Path $Stage 'config'
    New-Item -ItemType Directory -Path $cfgDst -Force | Out-Null
    foreach ($tmpl in @('settings.example.json', 'api_keys.example.json')) {
        $tSrc = Join-Path $RepoRoot (Join-Path 'config' $tmpl)
        if (Test-Path -LiteralPath $tSrc) {
            Copy-Item -LiteralPath $tSrc -Destination (Join-Path $cfgDst $tmpl) -Force
        }
    }

    # Windows runtime assets (HLSL shader, fonts, demo photos, signed PawnIO AMD module)
    $hlslSrc = Join-Path $RepoRoot 'assets\shaders\luminadesk.hlsl'
    if (Test-Path -LiteralPath $hlslSrc) {
        $shaderDst = Join-Path $Stage 'assets\shaders'
        New-Item -ItemType Directory -Path $shaderDst -Force | Out-Null
        Copy-Item -LiteralPath $hlslSrc -Destination (Join-Path $shaderDst 'luminadesk.hlsl') -Force
    }
    Copy-DirClean (Join-Path $RepoRoot 'assets\fonts') (Join-Path $Stage 'assets\fonts')
    Copy-DirClean (Join-Path $RepoRoot 'assets\demo\photos') (Join-Path $Stage 'assets\demo\photos')
    Copy-DirClean (Join-Path $RepoRoot 'assets\pawnio') (Join-Path $Stage 'assets\pawnio')

    # Windows operational scripts
    $scDst = Join-Path $Stage 'scripts'
    New-Item -ItemType Directory -Path $scDst -Force | Out-Null
    $winScripts = @(
        'install_windows.ps1',
        'uninstall_windows.ps1',
        'start_luminadesk.ps1',
        'install_autostart.ps1',
        'setup_pawnio.ps1',
        'verify_visual_win.py'
    )
    foreach ($sc in $winScripts) {
        $scSrc = Join-Path $RepoRoot (Join-Path 'scripts' $sc)
        if (Test-Path -LiteralPath $scSrc) {
            Copy-Item -LiteralPath $scSrc -Destination (Join-Path $scDst $sc) -Force
        }
    }

    # Top-level double-click Install wrapper (bypasses PowerShell ExecutionPolicy cleanly)
    Write-CrLfAscii (Join-Path $Stage 'Install-LuminaDesk.cmd') @(
        '@echo off',
        'setlocal',
        'chcp 65001 >nul',
        'set "PSModulePath="',
        'title LuminaDesk Windows 11 Setup',
        'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install_windows.ps1" %*',
        'set "EXIT_CODE=%ERRORLEVEL%"',
        'if not "%LUMINADESK_NO_PAUSE%"=="1" (',
        '    echo.',
        '    if "%EXIT_CODE%"=="0" (',
        '        echo Setup finished successfully. You may now close this window and delete this downloaded folder.',
        '    ) else (',
        '        echo Setup exited with error code %EXIT_CODE%. Review the messages above.',
        '    )',
        '    pause',
        ')',
        'exit /b %EXIT_CODE%'
    )

    # Top-level double-click Uninstall wrapper
    Write-CrLfAscii (Join-Path $Stage 'Uninstall-LuminaDesk.cmd') @(
        '@echo off',
        'setlocal',
        'chcp 65001 >nul',
        'set "PSModulePath="',
        'title LuminaDesk Windows 11 Uninstaller',
        'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\uninstall_windows.ps1" %*',
        'set "EXIT_CODE=%ERRORLEVEL%"',
        'if not "%LUMINADESK_NO_PAUSE%"=="1" (',
        '    echo.',
        '    pause',
        ')',
        'exit /b %EXIT_CODE%'
    )

    # Plain-text Quick Start right next to the launchers
    Write-CrLfAscii (Join-Path $Stage 'README-QuickStart.txt') @(
        'LuminaDesk for Windows 11 (Smart App Control Compliant)',
        '=======================================================',
        '',
        '1. Extract this entire ZIP folder anywhere (for example, inside Downloads).',
        '2. Double-click "Install-LuminaDesk.cmd" (or run in PowerShell:',
        '     powershell -ExecutionPolicy Bypass -File .\scripts\install_windows.ps1',
        '   ).',
        '3. Setup will verify/install official PSF-signed Python 3.12, install LuminaDesk',
        '   into %LOCALAPPDATA%\LuminaDesk\app, create Start Menu shortcuts, enable login',
        '   auto-start, and launch LuminaDesk with built-in demo photos.',
        '4. After setup completes, you can safely DELETE this downloaded ZIP and folder!',
        '5. Double-click the LuminaDesk tray icon (or Start Menu -> LuminaDesk Settings)',
        '   to point Photo Folder to your iCloud Photos or personal photo folder.',
        '   (iCloud for Windows tip: right-click your Photos folder -> "Always keep on this device".)',
        '',
        'To uninstall anytime:',
        '  Start Menu -> LuminaDesk -> Uninstall LuminaDesk',
        '  (or run Uninstall-LuminaDesk.cmd; add -Purge to also delete settings.json).'
    )

    # Create ZIP archive with top-level folder LuminaDesk-<version>-windows/
    if (Test-Path -LiteralPath $ArchivePath) {
        Remove-Item -LiteralPath $ArchivePath -Force
    }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [System.IO.Compression.ZipFile]::CreateFromDirectory(
        $TmpWork,
        $ArchivePath,
        [System.IO.Compression.CompressionLevel]::Optimal,
        $false
    )

    $hash = Get-Sha256HexLower $ArchivePath
    $shaLine = "$hash  $ArchiveName`n"
    Write-Utf8NoBom $ShaPath $shaLine

    $sizeMb = [Math]::Round((Get-Item -LiteralPath $ArchivePath).Length / 1MB, 2)
    Write-Output 'Built Windows release archive:'
    Write-Output "  Archive:  $ArchivePath ($sizeMb MB)"
    Write-Output "  SHA-256:  $($shaLine.Trim())"
} finally {
    if (Test-Path -LiteralPath $TmpWork) {
        Remove-Item -LiteralPath $TmpWork -Recurse -Force -ErrorAction SilentlyContinue
    }
}
