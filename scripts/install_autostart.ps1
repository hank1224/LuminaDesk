# Enable or disable LuminaDesk auto-start at Windows login via HKCU\...\Run (zero admin required)
param(
    [switch]$Uninstall,
    [string]$InstallDir = ''
)

$ErrorActionPreference = 'Stop'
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

$runKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
$name = 'LuminaDesk'

# Remove legacy Startup folder shortcut if present
$legacyLnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'LuminaDesk.lnk'
if (Test-Path -LiteralPath $legacyLnk) { Remove-Item -LiteralPath $legacyLnk -Force -ErrorAction SilentlyContinue }

if ($Uninstall) {
    Remove-ItemProperty -Path $runKey -Name $name -ErrorAction SilentlyContinue
    Write-Output 'Disabled LuminaDesk Windows auto-start.'
    exit 0
}

$pyw = Join-Path $root '.venv\Scripts\pythonw.exe'
$entry = Join-Path $root 'core\gpu_shell.py'
if (-not (Test-Path -LiteralPath $pyw)) {
    throw "Python venv not found: $pyw"
}

$cmd = "`"$pyw`" `"$entry`""
Set-ItemProperty -Path $runKey -Name $name -Value $cmd
Write-Output "Enabled LuminaDesk auto-start (HKCU Run): $cmd"
