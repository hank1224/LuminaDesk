<#
.SYNOPSIS
    Optional AMD Ryzen CPU Temperature Bridge Setup (WHQL-signed PawnIO 2.2.0).
.DESCRIPTION
    Run as Administrator ONCE to:
      1. Detect CPU vendor/family before downloading anything (supported: AMD Family 17h/19h/1Ah).
      2. Download official PawnIO 2.2.0 installer and verify BOTH pinned SHA-256 hash and
         Authenticode signature before executing.
      3. Register silent SYSTEM Scheduled Task "LuminaDeskPawnIO" so standard-user LuminaDesk
         reads real CPU temperature (Tctl) 24/7 with zero UAC popups and zero WinRing0 risk.

    Non-supported CPUs (e.g. Intel, ARM64, older AMD) automatically use LuminaDesk's built-in
    driverless CPU Clock (GHz) mode via powrprof.dll with zero setup required.
#>
param(
    [switch]$Uninstall,
    [switch]$CheckOnly,
    [switch]$Force,
    [string]$InstallDir = ''
)

$ErrorActionPreference = 'Stop'

# Official pinned PawnIO 2.2.0 release metadata
$PawnIOVersion        = '2.2.0'
$PawnIODownloadUrl    = 'https://github.com/namazso/PawnIO.Setup/releases/download/2.2.0/PawnIO_setup.exe'
$PawnIOExpectedSha256 = '1F519A22E47187F70A1379A48CA604981C4FCF694F4E65B734AAA74A9FBA3032'
$PawnIOSignerPattern  = '*namazso*'
$ModuleExpectedSha256 = 'DAE74615761B78BDF064DFB3E136252DDCC6FC727D88F14738D0E5800D427A91'

function Test-IsAdmin {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-CpuCompatibility {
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
    $familyHex = if ($family -ge 0) { ('0x{0:X}' -f $family) } else { 'unknown' }

    # Upstream namazso/PawnIO.Modules AMDFamily17.p supports AMD x64 Family 0x17..0x1A (23..26)
    # SMN 0x59800 Tctl register matches Linux k10temp on Zen / Zen+ / Zen 2 / Zen 3 / Zen 4 / Zen 5.
    $isAmd = ($vendor.Trim() -eq 'AuthenticAMD')
    $isSupported = ($isAmd -and ($family -in @(23, 25, 26)))
    $tier = 'unsupported'
    if ($isAmd -and $family -eq 23) {
        $tier = 'verified_f17h'
    } elseif ($isAmd -and ($family -in @(25, 26))) {
        $tier = 'compatible_zen'
    }

    return [PSCustomObject]@{
        Vendor      = $vendor.Trim()
        Name        = $name.Trim()
        Identifier  = $ident.Trim()
        Family      = $family
        FamilyHex   = $familyHex
        Supported   = $isSupported
        Tier        = $tier
    }
}

function Get-Sha256HexUpper([string]$FilePath) {
    $sha = [System.Security.Cryptography.SHA256]::Create()
    $stream = [System.IO.File]::OpenRead($FilePath)
    try {
        $bytes = $sha.ComputeHash($stream)
        return (([System.BitConverter]::ToString($bytes) -replace '-', '').ToUpperInvariant())
    } finally {
        $stream.Dispose()
        $sha.Dispose()
    }
}

function Test-FileSha256AndSignature([string]$FilePath, [string]$ExpectedSha256, [string]$SignerPattern) {
    if (-not (Test-Path -LiteralPath $FilePath -PathType Leaf)) {
        throw "Verification target not found: $FilePath"
    }
    $actualHash = Get-Sha256HexUpper $FilePath
    $wantHash = $ExpectedSha256.ToUpperInvariant()
    if ($actualHash -ne $wantHash) {
        throw "SHA-256 mismatch for $FilePath! Expected $wantHash, got $actualHash."
    }

    $sig = Get-AuthenticodeSignature -LiteralPath $FilePath
    if (-not $sig -or $sig.Status -ne 'Valid') {
        $st = if ($sig) { $sig.Status } else { 'Missing' }
        throw "Authenticode signature verification failed for $FilePath (Status: $st)."
    }
    $subj = if ($sig.SignerCertificate) { [string]$sig.SignerCertificate.Subject } else { '' }
    if ($SignerPattern -and ($subj -notlike $SignerPattern)) {
        throw "Unexpected Authenticode signer for $FilePath`: '$subj' (expected '$SignerPattern')."
    }
    return [PSCustomObject]@{
        Sha256  = $actualHash
        Status  = [string]$sig.Status
        Subject = $subj
    }
}

# Handle -CheckOnly before admin check so users and automated tests can inspect CPU support safely
$cpuInfo = Get-CpuCompatibility
if ($CheckOnly) {
    Write-Output "CPU Name:     $($cpuInfo.Name)"
    Write-Output "CPU Vendor:   $($cpuInfo.Vendor)"
    Write-Output "CPU Family:   $($cpuInfo.Family) ($($cpuInfo.FamilyHex))"
    Write-Output "PawnIO Tier:  $($cpuInfo.Tier)"
    Write-Output "Supported:    $($cpuInfo.Supported)"
    if (-not $cpuInfo.Supported) {
        Write-Output 'Fallback:     LuminaDesk will use built-in driverless CPU Clock (GHz) via powrprof.dll.'
    }
    exit 0
}

if (-not (Test-IsAdmin)) {
    Write-Error 'Please run this script in an Administrator PowerShell window.'
    exit 1
}

if ($Uninstall) {
    Write-Output '=== Removing LuminaDeskPawnIO Scheduled Task ==='
    Stop-ScheduledTask -TaskName 'LuminaDeskPawnIO' -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName 'LuminaDeskPawnIO' -Confirm:$false -ErrorAction SilentlyContinue
    Write-Output "Removed Scheduled Task 'LuminaDeskPawnIO'. (PawnIO driver itself can be uninstalled via Windows Installed Apps if no longer needed.)"
    exit 0
}

# 1. CPU family compatibility gate (fail gracefully BEFORE downloading anything)
Write-Output '=== 1. Checking CPU Compatibility ==='
Write-Output "Detected CPU: $($cpuInfo.Name) ($($cpuInfo.Vendor), Family $($cpuInfo.Family) / $($cpuInfo.FamilyHex))"

if (-not $cpuInfo.Supported -and -not $Force) {
    Write-Warning "Bundled PawnIO module (AMDFamily17.bin) only supports AMD Ryzen Family 17h/19h/1Ah (Zen 1-5)."
    Write-Output 'Your CPU is not supported by AMDFamily17.bin; skipping PawnIO download and driver installation.'
    Write-Output 'No action is needed: LuminaDesk already displays driverless CPU Clock (GHz) natively via powrprof.dll.'
    exit 0
}
if ($cpuInfo.Tier -eq 'compatible_zen') {
    Write-Output "AMD Family $($cpuInfo.FamilyHex) (Zen 3/4/5) is accepted by AMDFamily17.bin SMN 0x59800 (verified primary target: Family 17h)."
}

# 2. Resolve LuminaDesk root (prefer explicit -InstallDir, else script root, else standalone app dir)
$scriptRoot = Split-Path -Parent $PSScriptRoot
if ($InstallDir) {
    $root = $InstallDir
} elseif (Test-Path -LiteralPath (Join-Path $scriptRoot '.venv\Scripts\pythonw.exe')) {
    $root = $scriptRoot
} else {
    $standalone = Join-Path $env:LOCALAPPDATA 'LuminaDesk\app'
    if (Test-Path -LiteralPath (Join-Path $standalone '.venv\Scripts\pythonw.exe')) {
        $root = $standalone
    } else {
        $root = $scriptRoot
    }
}

$pyw = Join-Path $root '.venv\Scripts\pythonw.exe'
$pawnScript = Join-Path $root 'core\pawnio_temp.py'
$moduleBin = Join-Path $root 'assets\pawnio\AMDFamily17.bin'
$tempOut = Join-Path $env:LOCALAPPDATA 'LuminaDesk\cache\cpu_temp.json'

if (-not (Test-Path -LiteralPath $pyw)) {
    Write-Error "LuminaDesk Python venv not found at $pyw. Run scripts\install_windows.ps1 first."
    exit 1
}
if (-not (Test-Path -LiteralPath $moduleBin)) {
    Write-Error "Bundled PawnIO module not found at $moduleBin."
    exit 1
}

$modHash = Get-Sha256HexUpper $moduleBin
if ($modHash -ne $ModuleExpectedSha256) {
    Write-Error "Bundled AMDFamily17.bin SHA-256 mismatch! Expected $ModuleExpectedSha256, got $modHash."
    exit 1
}

# 3. Download & verify PawnIO installer (SHA-256 + Authenticode) if not already installed
Write-Output ''
Write-Output "=== 2. Installing Microsoft WHQL-signed PawnIO $PawnIOVersion ==="
$pawnDll = 'C:\Program Files\PawnIO\PawnIOLib.dll'
if (-not (Test-Path -LiteralPath $pawnDll)) {
    $tmpExe = Join-Path $env:TEMP ("PawnIO_setup_{0}.exe" -f $PID)
    try {
        Write-Output "Downloading $PawnIODownloadUrl ..."
        & curl.exe -fsSL $PawnIODownloadUrl -o $tmpExe
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $tmpExe)) {
            throw "Failed to download PawnIO_setup.exe (curl exit $LASTEXITCODE)."
        }
        $verif = Test-FileSha256AndSignature -FilePath $tmpExe -ExpectedSha256 $PawnIOExpectedSha256 -SignerPattern $PawnIOSignerPattern
        Write-Output "Verified PawnIO_setup.exe SHA-256 ($($verif.Sha256.Substring(0,16))...) & Authenticode ($($verif.Status): $($verif.Subject))."

        Start-Process -FilePath $tmpExe -ArgumentList '-install -silent' -Wait
    } finally {
        Remove-Item -LiteralPath $tmpExe -Force -ErrorAction SilentlyContinue
    }
}

# 4. Verify installed PawnIOLib.dll Authenticode signature before registering SYSTEM task
if (-not (Test-Path -LiteralPath $pawnDll)) {
    Write-Warning 'PawnIOLib.dll not found after installer. If the PawnIO GUI opened, complete installation and re-run this script.'
    exit 1
}

$dllSig = Get-AuthenticodeSignature -LiteralPath $pawnDll
if (-not $dllSig -or $dllSig.Status -ne 'Valid') {
    Write-Error "Refusing to register SYSTEM task: $pawnDll does not have a valid Authenticode signature."
    exit 1
}
Write-Output "PawnIO installed & signature verified: $pawnDll ($($dllSig.SignerCertificate.Subject))"

# 5. Register silent SYSTEM Scheduled Task
Write-Output ''
Write-Output '=== 3. Registering silent SYSTEM sensor bridge (LuminaDeskPawnIO) ==='
$action = New-ScheduledTaskAction -Execute $pyw -Argument "`"$pawnScript`" --out `"$tempOut`"" -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -AtStartup
$principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
$tSettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName 'LuminaDeskPawnIO' -Action $action -Trigger $trigger -Principal $principal -Settings $tSettings -Force | Out-Null
Start-ScheduledTask -TaskName 'LuminaDeskPawnIO'
Start-Sleep -Seconds 2
if (Test-Path -LiteralPath $tempOut) {
    Write-Output 'Live AMD PawnIO reading:'
    Get-Content -LiteralPath $tempOut
} else {
    Write-Warning "Scheduled Task started, but $tempOut was not created within 2 seconds. Check Task Scheduler -> LuminaDeskPawnIO."
}
