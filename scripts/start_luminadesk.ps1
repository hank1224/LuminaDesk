# Launch LuminaDesk on the Windows 11 desktop layer (100% signed Python + Microsoft D3D11/DirectComposition)
param(
    [switch]$Windowed,
    [switch]$Console,
    [switch]$OpenSettings,
    [string]$InstallDir = '',
    [string]$ConfigDir = '',
    [string]$CacheDir = ''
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

$py = if ($Console) { Join-Path $root '.venv\Scripts\python.exe' } else { Join-Path $root '.venv\Scripts\pythonw.exe' }
if (-not (Test-Path -LiteralPath $py)) {
    throw "LuminaDesk Python venv not found at $py. Run scripts\install_windows.ps1 first."
}
$entry = Join-Path $root 'core\gpu_shell.py'
$argList = @("`"$entry`"")
if ($Windowed) {
    $argList += '--windowed'
}
if ($ConfigDir) {
    $argList += '--config-dir'
    $argList += "`"$ConfigDir`""
}
if ($CacheDir) {
    $argList += '--cache'
    $argList += "`"$CacheDir`""
}

# Cleanly terminate any previous LuminaDesk gpu_shell.py instances (without touching PawnIO bridge)
try {
    Get-CimInstance Win32_Process -Filter "Name = 'pythonw.exe' OR Name = 'python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like '*gpu_shell.py*' } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Milliseconds 300
} catch {}

Start-Process -FilePath $py -ArgumentList ($argList -join ' ') -WorkingDirectory $root
Write-Output "LuminaDesk started ($py $entry)."

if ($OpenSettings) {
    $pyw = Join-Path $root '.venv\Scripts\pythonw.exe'
    $uiEntry = Join-Path $root 'core\settings_ui.py'
    $uiArgs = @("`"$uiEntry`"")
    if ($ConfigDir) {
        $uiArgs += '--config-dir'
        $uiArgs += "`"$ConfigDir`""
    }
    if ($CacheDir) {
        $uiArgs += '--cache'
        $uiArgs += "`"$CacheDir`""
    }
    Start-Process -FilePath $pyw -ArgumentList ($uiArgs -join ' ') -WorkingDirectory $root
}
