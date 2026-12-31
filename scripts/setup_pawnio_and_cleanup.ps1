# Run as Administrator ONCE to:
# 1. Remove unneeded HWiNFO64 and Visual Studio Build Tools 2022 (keeps Python 3.12!)
# 2. Download & install Microsoft WHQL-signed PawnIO 2.2.0 (unlimited AMD Ryzen 9 3900X Tctl temp)
# 3. Register silent SYSTEM Scheduled Task "LuminaDeskPawnIO" so standard-user LuminaDesk reads
#    real CPU temperature 24/7 with zero UAC popups and zero 12-hour limit.
param(
    [switch]$SkipUninstall,
    [switch]$SkipPawnIO
)

$ErrorActionPreference = 'Continue'
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Write-Error "Please run this script in an Administrator PowerShell window."
    exit 1
}

$root = Split-Path -Parent $PSScriptRoot
$pyw = Join-Path $root '.venv\Scripts\pythonw.exe'
$pawnScript = Join-Path $root 'core\pawnio_temp.py'
$tempOut = Join-Path $env:LOCALAPPDATA 'LuminaDesk\cache\cpu_temp.json'

if (-not $SkipUninstall) {
    Write-Output "=== 1. Removing HWiNFO64 & Visual Studio Build Tools 2022 ==="
    Get-Process HWiNFO64 -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
    winget uninstall --id REALiX.HWiNFO --silent --accept-source-agreements 2>$null
    winget uninstall --id Microsoft.VisualStudio.2022.BuildTools --silent --accept-source-agreements 2>$null
    # Fallback official VS Installer uninstall if winget didn't match
    $vsInst = 'C:\Program Files (x86)\Microsoft Visual Studio\Installer\setup.exe'
    $vsPath = 'C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools'
    if ((Test-Path $vsInst) -and (Test-Path $vsPath)) {
        Write-Output "Running Visual Studio Installer uninstall..."
        Start-Process -FilePath $vsInst -ArgumentList "uninstall --installPath `"$vsPath`" --quiet --norestart" -Wait
    }
    Write-Output "Cleanup step complete (Python 3.12 kept intact)."
}

if (-not $SkipPawnIO) {
    Write-Output "`n=== 2. Installing Microsoft WHQL-signed PawnIO 2.2.0 ==="
    if (-not (Test-Path 'C:\Program Files\PawnIO\PawnIOLib.dll')) {
        $tmpExe = Join-Path $env:TEMP 'PawnIO_setup.exe'
        curl.exe -sL 'https://github.com/namazso/PawnIO.Setup/releases/download/2.2.0/PawnIO_setup.exe' -o $tmpExe
        Start-Process -FilePath $tmpExe -ArgumentList '-install -silent' -Wait
        Remove-Item $tmpExe -Force -ErrorAction SilentlyContinue
    }
    if (Test-Path 'C:\Program Files\PawnIO\PawnIOLib.dll') {
        Write-Output "PawnIO installed OK: C:\Program Files\PawnIO\PawnIOLib.dll"
        Write-Output "`n=== 3. Registering silent SYSTEM sensor bridge (LuminaDeskPawnIO) ==="
        $action = New-ScheduledTaskAction -Execute $pyw -Argument "`"$pawnScript`" --out `"$tempOut`"" -WorkingDirectory $root
        $trigger = New-ScheduledTaskTrigger -AtStartup
        $principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
        $tSettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
        Register-ScheduledTask -TaskName 'LuminaDeskPawnIO' -Action $action -Trigger $trigger -Principal $principal -Settings $tSettings -Force | Out-Null
        Start-ScheduledTask -TaskName 'LuminaDeskPawnIO'
        Start-Sleep -Seconds 2
        if (Test-Path $tempOut) {
            Write-Output "Live Ryzen 9 3900X PawnIO reading:"
            Get-Content $tempOut
        }
    } else {
        Write-Warning "PawnIOLib.dll not found after installer. If the PawnIO GUI opened, complete installation and re-run with -SkipUninstall."
    }
}
