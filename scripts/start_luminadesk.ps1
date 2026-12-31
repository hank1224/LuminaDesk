# Launch LuminaDesk on the Windows 11 desktop layer (100% signed Python + Microsoft D3D11/DirectComposition)
param(
    [switch]$Windowed,
    [switch]$Console
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$py = if ($Console) { Join-Path $root '.venv\Scripts\python.exe' } else { Join-Path $root '.venv\Scripts\pythonw.exe' }
if (-not (Test-Path $py)) {
    throw "LuminaDesk Python venv not found at $py"
}
$entry = Join-Path $root 'core\gpu_shell.py'
$argList = @($entry)
if ($Windowed) {
    $argList += '--windowed'
}

# Cleanly terminate any previous LuminaDesk gpu_shell.py instances (without touching PawnIO bridge)
Get-CimInstance Win32_Process -Filter "Name = 'pythonw.exe' OR Name = 'python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like '*gpu_shell.py*' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Milliseconds 300

Start-Process -FilePath $py -ArgumentList $argList -WorkingDirectory $root
Write-Output "LuminaDesk started ($py $entry)."
