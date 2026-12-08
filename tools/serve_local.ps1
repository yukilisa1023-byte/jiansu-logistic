# Jiansu logistics - local LAN server
# Usage: run this script, or point a Startup shortcut at it.
# ASCII-only comments: Windows PowerShell 5.1 reads BOM-less files as ANSI,
# Chinese path literals would be garbled. Paths derive from $PSScriptRoot.
# Why not uv's python: the firewall only allows inbound for Python313\python.exe
# (rules match the exe path; changing rules needs admin, admin is locked).
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$env:DJANGO_DEBUG = '0'
$env:DJANGO_SSL_REDIRECT = '0'      # plain HTTP on LAN
$env:DJANGO_COOKIE_SECURE = '0'     # otherwise login cookie is not stored
$env:DJANGO_ALLOWED_HOSTS = '192.168.0.157,127.0.0.1,localhost'
$env:AUTO_SYNC = '1'                # plans every 30s, shipments every 10min
# Lingxing API needs the SOCKS tunnel (ssh -D 1080 to the cloud server).
$env:HTTPS_PROXY = 'socks5h://127.0.0.1:1080'
$env:HTTP_PROXY = 'socks5h://127.0.0.1:1080'
$env:NO_PROXY = '127.0.0.1,localhost'
$env:PYTHONPATH = "$root\.venv\Lib\site-packages;$root\src"

$py = 'C:\Users\admin\AppData\Local\Programs\Python\Python313\python.exe'
& $py -m waitress --listen=0.0.0.0:8010 --threads=8 jiansu_logistics.wsgi:application
