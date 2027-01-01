# Run as Administrator ONCE to:
# 1. Download & install Microsoft WHQL-signed PawnIO 2.2.0 (AMD Family 17h Tctl temp)
# 2. Register silent SYSTEM Scheduled Task "LuminaDeskPawnIO" so standard-user LuminaDesk reads
#    real CPU temperature 24/7 with zero UAC popups and zero 12-hour limit.
#
# Note: Only AMD Family 17h (Zen / Zen 2) is currently supported via assets/pawnio/AMDFamily17.bin.
#       Other CPUs automatically fall back to driverless CPU Clock (GHz) in LuminaDesk.
param(
    [switch]$Uninstall
)

$ErrorActionPreference = 'Continue'
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Write-Error "Please run this script in an Administrator PowerShell window."
    exit 1
}

if ($Uninstall) {
    Write-Output "=== Removing LuminaDeskPawnIO Scheduled Task ==="
    Stop-ScheduledTask -TaskName 'LuminaDeskPawnIO' -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName 'LuminaDeskPawnIO' -Confirm:$false -ErrorAction SilentlyContinue
    Write-Output "Removed Scheduled Task 'LuminaDeskPawnIO'. (PawnIO driver itself can be uninstalled via Windows Installed Apps if no longer needed.)"
    exit 0
}

$root = Split-Path -Parent $PSScriptRoot
$pyw = Join-Path $root '.venv\Scripts\pythonw.exe'
$pawnScript = Join-Path $root 'core\pawnio_temp.py'
$tempOut = Join-Path $env:LOCALAPPDATA 'LuminaDesk\cache\cpu_temp.json'

if (-not (Test-Path $pyw)) {
    Write-Error "LuminaDesk Python venv not found at $pyw. Create .venv and install requirements.txt first."
    exit 1
}

Write-Output "=== 1. Installing Microsoft WHQL-signed PawnIO 2.2.0 ==="
if (-not (Test-Path 'C:\Program Files\PawnIO\PawnIOLib.dll')) {
    $tmpExe = Join-Path $env:TEMP 'PawnIO_setup.exe'
    curl.exe -sL 'https://github.com/namazso/PawnIO.Setup/releases/download/2.2.0/PawnIO_setup.exe' -o $tmpExe
    Start-Process -FilePath $tmpExe -ArgumentList '-install -silent' -Wait
    Remove-Item $tmpExe -Force -ErrorAction SilentlyContinue
}

if (Test-Path 'C:\Program Files\PawnIO\PawnIOLib.dll') {
    Write-Output "PawnIO installed OK: C:\Program Files\PawnIO\PawnIOLib.dll"
    Write-Output "`n=== 2. Registering silent SYSTEM sensor bridge (LuminaDeskPawnIO) ==="
    $action = New-ScheduledTaskAction -Execute $pyw -Argument "`"$pawnScript`" --out `"$tempOut`"" -WorkingDirectory $root
    $trigger = New-ScheduledTaskTrigger -AtStartup
    $principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
    $tSettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
    Register-ScheduledTask -TaskName 'LuminaDeskPawnIO' -Action $action -Trigger $trigger -Principal $principal -Settings $tSettings -Force | Out-Null
    Start-ScheduledTask -TaskName 'LuminaDeskPawnIO'
    Start-Sleep -Seconds 2
    if (Test-Path $tempOut) {
        Write-Output "Live AMD Family 17h PawnIO reading:"
        Get-Content $tempOut
    }
} else {
    Write-Warning "PawnIOLib.dll not found after installer. If the PawnIO GUI opened, complete installation and re-run this script."
}
