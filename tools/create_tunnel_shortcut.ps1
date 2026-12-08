# Create a Startup-folder shortcut that keeps the Lingxing SOCKS tunnel up.
# SSH dynamic forward to the cloud server (its IP is whitelisted by Lingxing).
# ASCII-only: paths derive from the user profile, no Chinese literals needed.
$ErrorActionPreference = 'Stop'
$key = Join-Path $env:USERPROFILE '.ssh\aliyun_key'
$gitSsh = 'C:\Program Files\Git\usr\bin\ssh.exe'
$winSsh = Join-Path $env:WINDIR 'System32\OpenSSH\ssh.exe'
$ssh = if (Test-Path $gitSsh) { $gitSsh } else { $winSsh }

$lnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'jiansu-tunnel.lnk'
$w = New-Object -ComObject WScript.Shell
$s = $w.CreateShortcut($lnk)
$s.TargetPath = $ssh
$s.Arguments = "-i `"$key`" -o BatchMode=yes -o StrictHostKeyChecking=no " +
               "-o ServerAliveInterval=30 -o ExitOnForwardFailure=yes " +
               "-N -D 127.0.0.1:1080 root@120.24.36.83"
$s.WorkingDirectory = $env:USERPROFILE
$s.WindowStyle = 7
$s.Description = 'Jiansu logistics SOCKS tunnel 1080 for Lingxing API'
$s.Save()

$check = $w.CreateShortcut($lnk)
Write-Output ("created: " + $lnk)
Write-Output ("target:  " + $check.TargetPath)
Write-Output ("args:    " + $check.Arguments)
Write-Output ("key:     " + $key + " exists=" + (Test-Path $key))
