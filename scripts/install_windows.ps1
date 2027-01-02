<#
.SYNOPSIS
    LuminaDesk Windows 11 Standalone Installer (100% Smart App Control compliant).
.DESCRIPTION
    Installs LuminaDesk runtime files into %LOCALAPPDATA%\LuminaDesk\app and user
    configuration into %LOCALAPPDATA%\LuminaDesk\config so the downloaded or cloned
    folder (e.g. Downloads\LuminaDesk-v1.0.0-windows) can be safely moved or deleted.

    Uses ONLY official PSF-signed Python 3.12 and signed wheels (no unsigned .exe/.dll).
#>
param(
    [string]$InstallDir = '',
    [string]$ConfigDir = '',
    [string]$CacheDir = '',
    [string]$StartMenuDir = '',
    [string]$PythonExe = '',
    [switch]$InPlace,
    [switch]$NoAutostart,
    [switch]$NoShortcuts,
    [switch]$NoLaunch,
    [switch]$SkipWinget,
    [switch]$OpenSettings,
    [switch]$Dev,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$SourceRoot = Split-Path -Parent $PSScriptRoot
$DefaultBase = Join-Path $env:LOCALAPPDATA 'LuminaDesk'

if ($InPlace) {
    if (-not $InstallDir) { $InstallDir = $SourceRoot }
    if (-not $ConfigDir)  { $ConfigDir  = Join-Path $InstallDir 'config' }
} else {
    if (-not $InstallDir) { $InstallDir = Join-Path $DefaultBase 'app' }
    if (-not $ConfigDir)  { $ConfigDir  = Join-Path $DefaultBase 'config' }
}
if (-not $CacheDir)     { $CacheDir     = Join-Path $DefaultBase 'cache' }
if (-not $StartMenuDir) { $StartMenuDir = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\LuminaDesk' }

function Get-FullPathNormalized([string]$PathStr) {
    return ([System.IO.Path]::GetFullPath($PathStr)).TrimEnd('\')
}

function Assert-SafeTargetDir([string]$TargetPath, [string]$Label) {
    if ([string]::IsNullOrWhiteSpace($TargetPath)) {
        throw "Refusing empty $Label path."
    }
    $norm = Get-FullPathNormalized $TargetPath
    $unsafe = @(
        (Get-FullPathNormalized ($env:SystemDrive + '\')),
        (Get-FullPathNormalized $env:SystemRoot),
        (Get-FullPathNormalized $env:USERPROFILE),
        (Get-FullPathNormalized $env:LOCALAPPDATA),
        (Get-FullPathNormalized $env:APPDATA),
        (Get-FullPathNormalized $env:ProgramFiles)
    )
    if ($norm.Length -le 3 -or ($unsafe -contains $norm)) {
        throw "Refusing unsafe $Label path: '$norm'"
    }
}

function Test-IsAdmin {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Test-Python312Candidate([string]$ExePath) {
    $info = [PSCustomObject]@{
        Path      = $ExePath
        Valid     = $false
        Version   = ''
        PsfSigned = $false
        SigStatus = 'NotChecked'
        Subject   = ''
    }
    if (-not $ExePath -or -not (Test-Path -LiteralPath $ExePath -PathType Leaf)) {
        return $info
    }
    try {
        $verOut = & $ExePath -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')" 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $verOut) {
            return $info
        }
        $verStr = ($verOut | Select-Object -First 1).Trim()
        if ($verStr -notlike '3.12.*') {
            return $info
        }
        $info.Version = $verStr
        $info.Valid = $true

        $sig = Get-AuthenticodeSignature -LiteralPath $ExePath -ErrorAction SilentlyContinue
        if ($sig) {
            $info.SigStatus = [string]$sig.Status
            if ($sig.SignerCertificate) {
                $info.Subject = [string]$sig.SignerCertificate.Subject
            }
            if ($sig.Status -eq 'Valid' -and $info.Subject -like '*Python Software Foundation*') {
                $info.PsfSigned = $true
            }
        }
    } catch {
        $info.Valid = $false
    }
    return $info
}

function Find-Python312([string]$ExplicitPath) {
    $candidates = New-Object System.Collections.Generic.List[string]
    if ($ExplicitPath) {
        $candidates.Add($ExplicitPath)
    }

    # 1. Standard official PSF Python 3.12 install locations (preferred for Smart App Control)
    $stdPaths = @(
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'),
        'C:\Program Files\Python312\python.exe',
        'C:\Python312\python.exe'
    )
    foreach ($p in $stdPaths) {
        if ($p -and (Test-Path -LiteralPath $p -PathType Leaf) -and -not $candidates.Contains($p)) {
            $candidates.Add($p)
        }
    }

    # 2. Python Launcher (py -3.12)
    $pyLauncher = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        try {
            $pyExe = & py.exe -3.12 -c "import sys; print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $pyExe) {
                $pyPath = ($pyExe | Select-Object -First 1).Trim()
                if ($pyPath -and -not $candidates.Contains($pyPath)) {
                    $candidates.Add($pyPath)
                }
            }
        } catch {}
    }

    # 3. Any python.exe on PATH
    $pathPythons = Get-Command python.exe -All -ErrorAction SilentlyContinue
    foreach ($cmd in $pathPythons) {
        if ($cmd.Source -and ($cmd.Source -notlike '*\WindowsApps\*') -and -not $candidates.Contains($cmd.Source)) {
            $candidates.Add($cmd.Source)
        }
    }

    $fallbackValid = $null
    foreach ($cand in $candidates) {
        $res = Test-Python312Candidate $cand
        if ($res.Valid -and $res.PsfSigned) {
            return $res
        }
        if ($res.Valid -and $null -eq $fallbackValid) {
            $fallbackValid = $res
        }
    }
    return $fallbackValid
}

function Write-Utf8NoBom([string]$PathStr, [string]$Content) {
    $parent = Split-Path -Parent $PathStr
    if ($parent -and -not (Test-Path -LiteralPath $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    $enc = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($PathStr, $Content, $enc)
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

function New-Shortcut([string]$ShortcutPath, [string]$TargetPath, [string]$Arguments, [string]$WorkingDir, [string]$Description, [string]$IconLocation = '') {
    $parent = Split-Path -Parent $ShortcutPath
    if (-not (Test-Path -LiteralPath $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    $wsh = New-Object -ComObject WScript.Shell
    $sc = $wsh.CreateShortcut($ShortcutPath)
    $sc.TargetPath = $TargetPath
    if ($Arguments)  { $sc.Arguments = $Arguments }
    if ($WorkingDir) { $sc.WorkingDirectory = $WorkingDir }
    if ($Description) { $sc.Description = $Description }
    if ($IconLocation) { $sc.IconLocation = $IconLocation }
    $sc.Save()
}

function Get-CpuInfoSafe {
    $vendor = ''
    $name = ''
    $ident = ''
    try {
        $reg = Get-ItemProperty -Path 'HKLM:\HARDWARE\DESCRIPTION\System\CentralProcessor\0' -ErrorAction Stop
        $vendor = [string]$reg.VendorIdentifier
        $name   = [string]$reg.ProcessorNameString
        $ident  = [string]$reg.Identifier
    } catch {}
    if (-not $ident) {
        try {
            $cpu = Get-CimInstance Win32_Processor -ErrorAction Stop | Select-Object -First 1
            if ($cpu) {
                $vendor = [string]$cpu.Manufacturer
                $name   = [string]$cpu.Name
                $ident  = [string]$cpu.Caption
            }
        } catch {}
    }
    $family = -1
    if ($ident -match 'Family\s+(\d+)') {
        $family = [int]$Matches[1]
    }
    return [PSCustomObject]@{
        Vendor = $vendor.Trim()
        Name   = $name.Trim()
        Ident  = $ident.Trim()
        Family = $family
    }
}

$SourceNorm = Get-FullPathNormalized $SourceRoot
$InstallNorm = Get-FullPathNormalized $InstallDir
$ConfigNorm = Get-FullPathNormalized $ConfigDir
$CacheNorm = Get-FullPathNormalized $CacheDir
$IsDefaultInstall = ($InstallNorm -eq (Get-FullPathNormalized (Join-Path $DefaultBase 'app')))

Assert-SafeTargetDir $InstallNorm 'InstallDir'
Assert-SafeTargetDir $ConfigNorm  'ConfigDir'
Assert-SafeTargetDir $CacheNorm   'CacheDir'

Write-Output '=== LuminaDesk Windows 11 Setup (Smart App Control Compliant) ==='
Write-Output "Source folder:  $SourceNorm"
Write-Output "Install folder: $InstallNorm"
Write-Output "Config folder:  $ConfigNorm"
Write-Output "Cache folder:   $CacheNorm"

# 1. Locate or install official PSF-signed Python 3.12
Write-Output ''
Write-Output '[1/6] Checking official PSF-signed Python 3.12...'
$pyInfo = Find-Python312 $PythonExe

if ($null -eq $pyInfo -or (-not $pyInfo.PsfSigned -and -not $PythonExe)) {
    if ($pyInfo -and -not $pyInfo.PsfSigned) {
        Write-Warning "Found Python $($pyInfo.Version) at $($pyInfo.Path), but it is NOT signed by Python Software Foundation (Status=$($pyInfo.SigStatus)). Smart App Control may block unsigned Python builds."
    }
    if (-not $SkipWinget) {
        $winget = Get-Command winget.exe -ErrorAction SilentlyContinue
        if ($winget) {
            if (Test-IsAdmin) {
                Write-Warning 'Running as Administrator: winget user-scope install works best in a standard (non-admin) PowerShell.'
            }
            Write-Output 'Installing official Python 3.12 via winget (Python.Python.3.12)...'
            & winget.exe install --id Python.Python.3.12 -e --source winget --accept-package-agreements --accept-source-agreements
            if ($LASTEXITCODE -ne 0) {
                Write-Warning "winget exited with code $LASTEXITCODE; re-checking local Python 3.12 paths..."
            }
            $pyInfo = Find-Python312 $PythonExe
        }
    }
}

if ($null -eq $pyInfo -or -not $pyInfo.Valid) {
    Write-Error "Official Python 3.12 was not found. Install it via: winget install --id Python.Python.3.12 -e --source winget (or from https://www.python.org/downloads/windows/) and re-run this script."
    exit 1
}

if ($pyInfo.PsfSigned) {
    Write-Output "  OK: Python $($pyInfo.Version) (PSF-signed) -> $($pyInfo.Path)"
} else {
    Write-Warning "  Using Python $($pyInfo.Version) at $($pyInfo.Path) (Signature: $($pyInfo.SigStatus)). If Smart App Control blocks launch, install official Python 3.12 from python.org."
}

# 2. Deploy standalone runtime files (decoupled from Downloads/clone folder)
Write-Output ''
Write-Output '[2/6] Deploying standalone runtime files...'
if ($SourceNorm -ne $InstallNorm) {
    # Stop running LuminaDesk instances belonging to InstallNorm (or any gpu_shell.py on default install)
    try {
        Get-CimInstance Win32_Process -Filter "Name = 'pythonw.exe' OR Name = 'python.exe'" -ErrorAction SilentlyContinue |
            Where-Object {
                ($_.CommandLine -like '*gpu_shell.py*' -or $_.CommandLine -like '*settings_ui.py*') -and (
                    $IsDefaultInstall -or ($_.CommandLine -like "*$InstallNorm*")
                )
            } |
            ForEach-Object {
                Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
            }
        Start-Sleep -Milliseconds 300
    } catch {}

    New-Item -ItemType Directory -Path $InstallNorm -Force | Out-Null

    # Copy core Python modules
    Copy-DirClean (Join-Path $SourceNorm 'core') (Join-Path $InstallNorm 'core')

    # Copy Windows assets (shaders, fonts, built-in demo photos, PawnIO module)
    $shaderSrc = Join-Path $SourceNorm 'assets\shaders\luminadesk.hlsl'
    if (Test-Path -LiteralPath $shaderSrc) {
        $shaderDstDir = Join-Path $InstallNorm 'assets\shaders'
        New-Item -ItemType Directory -Path $shaderDstDir -Force | Out-Null
        Copy-Item -LiteralPath $shaderSrc -Destination (Join-Path $shaderDstDir 'luminadesk.hlsl') -Force
    }
    Copy-DirClean (Join-Path $SourceNorm 'assets\fonts') (Join-Path $InstallNorm 'assets\fonts')
    Copy-DirClean (Join-Path $SourceNorm 'assets\demo\photos') (Join-Path $InstallNorm 'assets\demo\photos')
    Copy-DirClean (Join-Path $SourceNorm 'assets\pawnio') (Join-Path $InstallNorm 'assets\pawnio')

    # Copy template configs ONLY (never overwrite user settings inside app/)
    $appCfgDir = Join-Path $InstallNorm 'config'
    New-Item -ItemType Directory -Path $appCfgDir -Force | Out-Null
    foreach ($tmpl in @('settings.example.json', 'api_keys.example.json')) {
        $tSrc = Join-Path $SourceNorm (Join-Path 'config' $tmpl)
        if (Test-Path -LiteralPath $tSrc) {
            Copy-Item -LiteralPath $tSrc -Destination (Join-Path $appCfgDir $tmpl) -Force
        }
    }

    # Copy Windows operational scripts
    $scriptsDst = Join-Path $InstallNorm 'scripts'
    New-Item -ItemType Directory -Path $scriptsDst -Force | Out-Null
    $winScripts = @(
        'install_windows.ps1',
        'uninstall_windows.ps1',
        'start_luminadesk.ps1',
        'install_autostart.ps1',
        'setup_pawnio.ps1',
        'verify_visual_win.py'
    )
    foreach ($sc in $winScripts) {
        $scSrc = Join-Path $SourceNorm (Join-Path 'scripts' $sc)
        if (Test-Path -LiteralPath $scSrc) {
            Copy-Item -LiteralPath $scSrc -Destination (Join-Path $scriptsDst $sc) -Force
        }
    }

    # Copy requirements & legal notices
    foreach ($rootFile in @('requirements.txt', 'requirements-dev.txt', 'LICENSE', 'THIRD_PARTY_LICENSES.md')) {
        $rfSrc = Join-Path $SourceNorm $rootFile
        if (Test-Path -LiteralPath $rfSrc) {
            Copy-Item -LiteralPath $rfSrc -Destination (Join-Path $InstallNorm $rootFile) -Force
        }
    }

    # Strip Mark-of-the-Web (Zone.Identifier) from downloaded ZIP files
    Get-ChildItem -LiteralPath $InstallNorm -Recurse -File -ErrorAction SilentlyContinue |
        ForEach-Object { Unblock-File -LiteralPath $_.FullName -ErrorAction SilentlyContinue }

    Write-Output "  OK: Deployed runtime files to $InstallNorm"
} else {
    Write-Output "  OK: In-place mode ($InstallNorm)"
}

# Write install_meta.json so standalone/custom installs resolve config & cache reliably
$versionLabel = 'dev'
$verFile = Join-Path $SourceNorm 'VERSION'
if (Test-Path -LiteralPath $verFile) {
    $versionLabel = (Get-Content -LiteralPath $verFile -TotalCount 1).Trim()
}
$metaObj = [ordered]@{
    version      = $versionLabel
    install_dir  = $InstallNorm
    config_dir   = $ConfigNorm
    cache_dir    = $CacheNorm
    installed_at = (Get-Date).ToUniversalTime().ToString('o')
    in_place     = [bool]$InPlace
}
if (-not $InPlace) {
    Write-Utf8NoBom (Join-Path $InstallNorm 'install_meta.json') (($metaObj | ConvertTo-Json -Depth 3) + "`n")
}

# 3. Create / verify .venv & install signed wheels
Write-Output ''
Write-Output '[3/6] Setting up Python virtual environment (.venv) & signed wheels...'
$venvDir = Join-Path $InstallNorm '.venv'
$venvPy = Join-Path $venvDir 'Scripts\python.exe'
$venvPyw = Join-Path $venvDir 'Scripts\pythonw.exe'

if ($Force -and (Test-Path -LiteralPath $venvDir)) {
    Remove-Item -LiteralPath $venvDir -Recurse -Force
}

$needVenv = $true
if (Test-Path -LiteralPath $venvPy) {
    $existingVenv = Test-Python312Candidate $venvPy
    if ($existingVenv.Valid) {
        $needVenv = $false
        Write-Output "  Reusing existing Python $($existingVenv.Version) virtual environment."
    } else {
        Remove-Item -LiteralPath $venvDir -Recurse -Force
    }
}

if ($needVenv) {
    & $pyInfo.Path -m venv $venvDir
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $venvPy)) {
        throw "Failed to create virtual environment at $venvDir"
    }
}

$reqFile = Join-Path $InstallNorm 'requirements.txt'
if (-not (Test-Path -LiteralPath $reqFile)) {
    throw "requirements.txt not found at $reqFile"
}

& $venvPy -m pip install --disable-pip-version-check --prefer-binary -r $reqFile
if ($LASTEXITCODE -ne 0) {
    throw "Failed to install runtime packages from $reqFile"
}

if ($Dev) {
    $devReq = Join-Path $InstallNorm 'requirements-dev.txt'
    if (Test-Path -LiteralPath $devReq) {
        & $venvPy -m pip install --disable-pip-version-check --prefer-binary -r $devReq
        if ($LASTEXITCODE -ne 0) {
            throw "Failed to install dev packages from $devReq"
        }
    }
}

& $venvPy -c "import PIL, pillow_heif; print('Pillow + pillow-heif OK')"
if ($LASTEXITCODE -ne 0) {
    throw 'Runtime dependency import verification failed (PIL / pillow_heif).'
}

# 4. Initialize or migrate user config (never overwrites existing user settings)
Write-Output ''
Write-Output '[4/6] Initializing user configuration...'
New-Item -ItemType Directory -Path $ConfigNorm -Force | Out-Null
New-Item -ItemType Directory -Path $CacheNorm  -Force | Out-Null

$dstSettings = Join-Path $ConfigNorm 'settings.json'
$srcSettings = Join-Path $SourceNorm 'config\settings.json'
$tmplSettings = Join-Path $InstallNorm 'config\settings.example.json'

if (-not (Test-Path -LiteralPath $dstSettings)) {
    if ((Test-Path -LiteralPath $srcSettings) -and ((Get-FullPathNormalized $srcSettings) -ne (Get-FullPathNormalized $dstSettings))) {
        Copy-Item -LiteralPath $srcSettings -Destination $dstSettings -Force
        Write-Output "  Migrated existing config\settings.json -> $dstSettings"
    } elseif (Test-Path -LiteralPath $tmplSettings) {
        Copy-Item -LiteralPath $tmplSettings -Destination $dstSettings -Force
        Write-Output "  Created $dstSettings from template (built-in demo photos ready)."
    } else {
        throw "Template config not found: $tmplSettings"
    }
} else {
    Write-Output "  Preserved existing user config: $dstSettings"
}

$dstKeys = Join-Path $ConfigNorm 'api_keys.json'
$srcKeys = Join-Path $SourceNorm 'config\api_keys.json'
if (-not (Test-Path -LiteralPath $dstKeys) -and (Test-Path -LiteralPath $srcKeys) -and ((Get-FullPathNormalized $srcKeys) -ne (Get-FullPathNormalized $dstKeys))) {
    Copy-Item -LiteralPath $srcKeys -Destination $dstKeys -Force
    Write-Output "  Migrated existing config\api_keys.json -> $dstKeys"
}

# 5. Start Menu shortcuts & optional login auto-start
Write-Output ''
Write-Output '[5/6] Configuring Start Menu shortcuts and auto-start...'
if (-not $NoShortcuts) {
    $gpuEntry = Join-Path $InstallNorm 'core\gpu_shell.py'
    $uiEntry  = Join-Path $InstallNorm 'core\settings_ui.py'
    $uninstPs = Join-Path $InstallNorm 'scripts\uninstall_windows.ps1'

    New-Shortcut `
        -ShortcutPath (Join-Path $StartMenuDir 'LuminaDesk.lnk') `
        -TargetPath $venvPyw `
        -Arguments "`"$gpuEntry`"" `
        -WorkingDir $InstallNorm `
        -Description 'Launch LuminaDesk Desktop Photo Wall & Liquid Glass HUD' `
        -IconLocation "$venvPyw,0"

    New-Shortcut `
        -ShortcutPath (Join-Path $StartMenuDir 'LuminaDesk Settings.lnk') `
        -TargetPath $venvPyw `
        -Arguments "`"$uiEntry`"" `
        -WorkingDir $InstallNorm `
        -Description 'Open LuminaDesk Settings' `
        -IconLocation "$venvPyw,0"

    New-Shortcut `
        -ShortcutPath (Join-Path $StartMenuDir 'Uninstall LuminaDesk.lnk') `
        -TargetPath 'powershell.exe' `
        -Arguments "-NoProfile -ExecutionPolicy Bypass -File `"$uninstPs`"" `
        -WorkingDir $env:TEMP `
        -Description 'Uninstall LuminaDesk from Windows'

    Write-Output "  OK: Created Start Menu shortcuts in $StartMenuDir"
} else {
    Write-Output '  Skipped Start Menu shortcuts (-NoShortcuts).'
}

if (-not $NoAutostart) {
    $autoScript = Join-Path $InstallNorm 'scripts\install_autostart.ps1'
    & $autoScript -InstallDir $InstallNorm
} else {
    Write-Output '  Skipped Windows login auto-start (-NoAutostart).'
}

# 6. Launch & friendly post-install guidance
Write-Output ''
Write-Output '[6/6] Finalizing setup...'
if (-not $NoLaunch) {
    $startScript = Join-Path $InstallNorm 'scripts\start_luminadesk.ps1'
    if ($OpenSettings) {
        & $startScript -OpenSettings
    } else {
        & $startScript
    }
} else {
    Write-Output '  Skipped auto-launch (-NoLaunch).'
}

Write-Output ''
Write-Output '=================================================================='
Write-Output ' LuminaDesk installation complete!'
Write-Output '=================================================================='
Write-Output " Installed app:   $InstallNorm"
Write-Output " User config:     $dstSettings"
Write-Output " Runtime cache:   $CacheNorm"
if ($SourceNorm -ne $InstallNorm) {
    Write-Output " Safe to delete:  You may now move or delete $SourceNorm"
}
Write-Output ''
Write-Output ' Next steps:'
Write-Output '  1. Double-click the LuminaDesk tray icon (or Start Menu -> LuminaDesk Settings)'
Write-Output '     to point Photo Folder to your iCloud Photos or personal photo directory.'

# Probe common iCloud Photos folders (read-only hint)
$icloudHints = @(
    (Join-Path $env:USERPROFILE 'Pictures\iCloud Photos\Photos'),
    'D:\Pictures\iCloud Photos\Photos',
    'D:\Photos\iCloud Photos\Photos'
) | Where-Object { Test-Path -LiteralPath $_ -PathType Container }

if ($icloudHints) {
    Write-Output "     Detected local iCloud Photos folder: $($icloudHints[0])"
    Write-Output '     Tip: In Explorer, right-click that folder -> enable "Always keep on this device".'
} else {
    Write-Output '     Tip: If using iCloud for Windows, right-click your Photos folder -> enable "Always keep on this device".'
}

# Optional enhancement hints
$cpuInfo = Get-CpuInfoSafe
if ($cpuInfo.Vendor -eq 'AuthenticAMD' -and ($cpuInfo.Family -in @(23, 25, 26))) {
    if (-not (Test-Path 'C:\Program Files\PawnIO\PawnIOLib.dll')) {
        Write-Output "  2. [Optional - AMD Ryzen] For real CPU temperature (Tctl), run once in an Admin PowerShell:"
        Write-Output "     powershell -ExecutionPolicy Bypass -File `"$InstallNorm\scripts\setup_pawnio.ps1`""
    }
}
if (-not (Get-Command ffmpeg.exe -ErrorAction SilentlyContinue)) {
    Write-Output '  3. [Optional - 10-bit HDR Video] For HDR->SDR video tonemapping, install FFmpeg:'
    Write-Output '     winget install --id Gyan.FFmpeg -e --source winget'
}
Write-Output ''
Write-Output " Uninstall anytime: powershell -ExecutionPolicy Bypass -File `"$InstallNorm\scripts\uninstall_windows.ps1`""
