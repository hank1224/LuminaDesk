<#
.SYNOPSIS
    LuminaDesk Windows 11 Uninstaller.
.DESCRIPTION
    Cleanly stops LuminaDesk, removes HKCU\...\Run\LuminaDesk, legacy Startup shortcut,
    optional LuminaDeskPawnIO Scheduled Task, Start Menu shortcuts, standalone app
    directory, and local cache. Preserves user config (settings.json / api_keys.json)
    unless -Purge is specified.
#>
param(
    [string]$InstallDir = '',
    [string]$ConfigDir = '',
    [string]$CacheDir = '',
    [string]$StartMenuDir = '',
    [switch]$Purge,
    [switch]$KeepCache,
    [switch]$SkipRegistry,
    [switch]$SkipScheduledTask,
    [switch]$SkipProcessStop
)

$ErrorActionPreference = 'Stop'
$DefaultBase = Join-Path $env:LOCALAPPDATA 'LuminaDesk'

if (-not $InstallDir)   { $InstallDir   = Join-Path $DefaultBase 'app' }
if (-not $ConfigDir)    { $ConfigDir    = Join-Path $DefaultBase 'config' }
if (-not $CacheDir)     { $CacheDir     = Join-Path $DefaultBase 'cache' }
if (-not $StartMenuDir) { $StartMenuDir = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\LuminaDesk' }

function Get-FullPathNormalized([string]$PathStr) {
    return ([System.IO.Path]::GetFullPath($PathStr)).TrimEnd('\')
}

function Test-SafeRemovalPath([string]$TargetPath) {
    if ([string]::IsNullOrWhiteSpace($TargetPath)) { return $false }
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
        return $false
    }
    return $true
}

function Remove-DirSafe([string]$TargetPath, [string]$Label) {
    if (-not (Test-SafeRemovalPath $TargetPath)) {
        Write-Warning "Skipping unsafe removal target ($Label): '$TargetPath'"
        return
    }
    if (Test-Path -LiteralPath $TargetPath) {
        Remove-Item -LiteralPath $TargetPath -Recurse -Force -ErrorAction SilentlyContinue
        if (Test-Path -LiteralPath $TargetPath) {
            Start-Sleep -Milliseconds 350
            Remove-Item -LiteralPath $TargetPath -Recurse -Force -ErrorAction SilentlyContinue
        }
        if (-not (Test-Path -LiteralPath $TargetPath)) {
            Write-Output "Removed $Label`: $TargetPath"
        } else {
            Write-Warning "Could not fully remove $Label (files in use): $TargetPath"
        }
    }
}

function Test-IsAdmin {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

$InstallNorm = Get-FullPathNormalized $InstallDir
$ConfigNorm = Get-FullPathNormalized $ConfigDir
$CacheNorm = Get-FullPathNormalized $CacheDir
$StartMenuNorm = Get-FullPathNormalized $StartMenuDir
$IsDefaultInstall = ($InstallNorm -eq (Get-FullPathNormalized (Join-Path $DefaultBase 'app')))

Write-Output '=== LuminaDesk Windows Uninstall ==='

# Ensure both PowerShell location AND Win32 process CurrentDirectory are outside InstallDir
# so Windows does not hold an open directory handle lock during self-removal.
try {
    $curDir = Get-FullPathNormalized (Get-Location).Path
    if ($curDir -like "$InstallNorm*") {
        Set-Location $env:TEMP
    }
    $winCurDir = Get-FullPathNormalized ([System.Environment]::CurrentDirectory)
    if ($winCurDir -like "$InstallNorm*") {
        [System.Environment]::CurrentDirectory = $env:TEMP
    }
} catch {}

# 1. Stop running LuminaDesk processes
if (-not $SkipProcessStop) {
    try {
        $procs = Get-CimInstance Win32_Process -Filter "Name = 'pythonw.exe' OR Name = 'python.exe'" -ErrorAction SilentlyContinue |
            Where-Object {
                ($_.CommandLine -like '*gpu_shell.py*' -or $_.CommandLine -like '*settings_ui.py*') -and (
                    $IsDefaultInstall -or ($_.CommandLine -like "*$InstallNorm*")
                )
            }
        foreach ($p in $procs) {
            Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
            Write-Output "Stopped LuminaDesk process (PID $($p.ProcessId))."
        }
        if ($procs) { Start-Sleep -Milliseconds 400 }
    } catch {}
}

# 2. Remove HKCU\...\Run\LuminaDesk and legacy Startup shortcut
if (-not $SkipRegistry) {
    $runKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
    $runVal = Get-ItemProperty -Path $runKey -Name 'LuminaDesk' -ErrorAction SilentlyContinue
    if ($null -ne $runVal) {
        Remove-ItemProperty -Path $runKey -Name 'LuminaDesk' -ErrorAction SilentlyContinue
        Write-Output 'Removed auto-start entry: HKCU\Software\Microsoft\Windows\CurrentVersion\Run\LuminaDesk'
    }
    $legacyLnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'LuminaDesk.lnk'
    if (Test-Path -LiteralPath $legacyLnk) {
        Remove-Item -LiteralPath $legacyLnk -Force -ErrorAction SilentlyContinue
        Write-Output "Removed legacy Startup shortcut: $legacyLnk"
    }
}

# 3. Remove optional LuminaDeskPawnIO Scheduled Task
if (-not $SkipScheduledTask) {
    $pawnTask = $null
    try {
        $pawnTask = Get-ScheduledTask -TaskName 'LuminaDeskPawnIO' -ErrorAction SilentlyContinue
    } catch {}
    if ($null -ne $pawnTask) {
        if (Test-IsAdmin) {
            Stop-ScheduledTask -TaskName 'LuminaDeskPawnIO' -ErrorAction SilentlyContinue
            Unregister-ScheduledTask -TaskName 'LuminaDeskPawnIO' -Confirm:$false -ErrorAction SilentlyContinue
            Write-Output "Removed Scheduled Task 'LuminaDeskPawnIO'."
            Write-Output 'Note: If you no longer need the PawnIO driver itself, remove it via Windows Settings -> Installed Apps.'
        } else {
            Write-Warning "Scheduled Task 'LuminaDeskPawnIO' exists and requires Administrator rights to remove."
            Write-Warning 'Run once in an Administrator PowerShell: Unregister-ScheduledTask -TaskName LuminaDeskPawnIO -Confirm:$false'
        }
    }
}

# 4. Remove Start Menu shortcuts
Remove-DirSafe $StartMenuNorm 'Start Menu shortcuts'

# 5. Remove local cache (unless -KeepCache)
if (-not $KeepCache) {
    Remove-DirSafe $CacheNorm 'local cache'
} else {
    Write-Output "Preserved cache directory: $CacheNorm"
}

# 6. Remove standalone app runtime
Remove-DirSafe $InstallNorm 'standalone install directory'

# 7. Preserve or purge user configuration
if ($Purge) {
    Remove-DirSafe $ConfigNorm 'user config directory'
} elseif (Test-Path -LiteralPath $ConfigNorm) {
    Write-Output "Preserved user config in $ConfigNorm (pass -Purge to delete settings.json / api_keys.json)."
}

# 8. Remove empty %LOCALAPPDATA%\LuminaDesk parent folder if nothing remains
$parentDir = Split-Path -Parent $InstallNorm
if ($parentDir -and (Test-SafeRemovalPath $parentDir) -and (Test-Path -LiteralPath $parentDir)) {
    $remaining = Get-ChildItem -LiteralPath $parentDir -Force -ErrorAction SilentlyContinue
    if (-not $remaining) {
        Remove-Item -LiteralPath $parentDir -Force -ErrorAction SilentlyContinue
        Write-Output "Removed empty parent folder: $parentDir"
    }
}

Write-Output 'LuminaDesk Windows uninstall complete.'
