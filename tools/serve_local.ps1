# Jiansu logistics - local LAN server (bundles the Lingxing SOCKS tunnel)
# Usage: run this script, or point a Startup shortcut at it.
# ASCII-only comments: Windows PowerShell 5.1 reads BOM-less files as ANSI,
# Chinese path literals would be garbled. Paths derive from $PSScriptRoot.
# Why not uv's python: the firewall only allows inbound for Python313\python.exe
# (rules match the exe path; changing rules needs admin, admin is locked).
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

# --- 1) Lingxing SOCKS tunnel (ssh -D 1080 to the IP-whitelisted server) ---
# Start it only if 1080 is not already listening, so reruns never double-up.
try {
    $listening = Get-NetTCPConnection -LocalPort 1080 -State Listen -ErrorAction SilentlyContinue
    if (-not $listening) {
        $key = Join-Path $env:USERPROFILE '.ssh\aliyun_key'
        $gitSsh = 'C:\Program Files\Git\usr\bin\ssh.exe'
        $winSsh = Join-Path $env:WINDIR 'System32\OpenSSH\ssh.exe'
        $ssh = if (Test-Path $gitSsh) { $gitSsh } else { $winSsh }
        Start-Process -FilePath $ssh -WindowStyle Hidden -ArgumentList @(
            '-i', ('"' + $key + '"'), '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=no',
            '-o', 'ServerAliveInterval=30', '-o', 'ExitOnForwardFailure=yes',
            '-N', '-D', '127.0.0.1:1080', 'root@120.24.36.83')
        for ($i = 0; $i -lt 20; $i++) {
            Start-Sleep -Milliseconds 500
            if (Get-NetTCPConnection -LocalPort 1080 -State Listen -ErrorAction SilentlyContinue) { break }
        }
    }
} catch {
    # Tunnel failure must not block the web UI; Lingxing calls will show errors.
}

# --- 1b) Reverse tunnel for the AstrBot quote bridge ---
# Server's WeChat bot posts quote Excel to http://127.0.0.1:18010/quotes/bot/;
# this forwards it back to the local Django on 8010. A duplicate start exits
# harmlessly (ExitOnForwardFailure) while the existing tunnel keeps running.
try {
    $key = Join-Path $env:USERPROFILE '.ssh\aliyun_key'
    $gitSsh = 'C:\Program Files\Git\usr\bin\ssh.exe'
    $winSsh = Join-Path $env:WINDIR 'System32\OpenSSH\ssh.exe'
    $revSsh = if (Test-Path $gitSsh) { $gitSsh } else { $winSsh }
    Start-Process -FilePath $revSsh -WindowStyle Hidden -ArgumentList @(
        '-i', ('"' + $key + '"'), '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=no',
        '-o', 'ServerAliveInterval=30', '-o', 'ExitOnForwardFailure=yes',
        '-N', '-R', '127.0.0.1:18010:127.0.0.1:8010', 'root@120.24.36.83')
} catch {
    # Keep the web UI up even if the bot tunnel cannot start.
}

# --- 2) Django via waitress ---
# threads=16:领星/货代单请求慢,线程太少时几个长请求就把页面全堵死
$env:DJANGO_DEBUG = '0'
$env:DJANGO_SSL_REDIRECT = '0'      # plain HTTP on LAN
$env:DJANGO_COOKIE_SECURE = '0'     # otherwise login cookie is not stored
$env:DJANGO_ALLOWED_HOSTS = '192.168.0.157,127.0.0.1,localhost'
$env:AUTO_SYNC = '1'                # plans every 30s, shipments every 10min
# Write-side automation stays OFF until 发货单 flow is signed off:
$env:SP_AUTO = '0'                  # no auto-create of shipment orders
$env:AUTO_SHIP = '0'                # never auto-ship
$env:HTTPS_PROXY = 'socks5h://127.0.0.1:1080'
$env:HTTP_PROXY = 'socks5h://127.0.0.1:1080'
$env:NO_PROXY = '127.0.0.1,localhost'
$env:PYTHONPATH = "$root\.venv\Lib\site-packages;$root\src"

$py = 'C:\Users\admin\AppData\Local\Programs\Python\Python313\python.exe'
& $py -m waitress --listen=0.0.0.0:8010 --threads=16 jiansu_logistics.wsgi:application
