# Create a Startup-folder shortcut for serve_local.ps1 (autostart on logon).
# ASCII-only: the project path is derived from $PSScriptRoot, so no literal
# Chinese path is needed inside this file.
$ErrorActionPreference = 'Stop'
$script = Join-Path $PSScriptRoot 'serve_local.ps1'
$lnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'jiansu-logistics.lnk'

$w = New-Object -ComObject WScript.Shell
$s = $w.CreateShortcut($lnk)
$s.TargetPath = 'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'
$s.Arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$script`""
$s.WorkingDirectory = Split-Path -Parent $PSScriptRoot
$s.WindowStyle = 7
$s.Description = 'Jiansu logistics LAN server :8010'
$s.Save()

$check = $w.CreateShortcut($lnk)
Write-Output ("created: " + $lnk)
Write-Output ("target:  " + $check.TargetPath)
Write-Output ("args:    " + $check.Arguments)
Write-Output ("script:  " + $script + " exists=" + (Test-Path $script))
