# 见素物流 · 本机局域网服务
# 用法: 右键"用 PowerShell 运行",或启动文件夹放快捷方式指向本脚本
# 为什么不用 uv 的 python: 本机防火墙只对 C:\...\Python313\python.exe 有入站放行规则
#(Windows 防火墙规则按进程路径匹配;改规则需管理员,该机管理员账号被锁)
$ErrorActionPreference = 'Stop'
Set-Location 'D:\见素物流板块'
$env:DJANGO_DEBUG = '0'
$env:DJANGO_SSL_REDIRECT = '0'      # 局域网纯 HTTP
$env:DJANGO_COOKIE_SECURE = '0'     # 同上,否则登录态写不进 cookie
$env:DJANGO_ALLOWED_HOSTS = '192.168.0.157,127.0.0.1,localhost'
$env:AUTO_SYNC = '1'   # 计划每30秒、发货单每10分钟自动同步
$env:PYTHONPATH = 'D:\见素物流板块\.venv\Lib\site-packages;D:\见素物流板块\src'
$py = 'C:\Users\admin\AppData\Local\Programs\Python\Python313\python.exe'
& $py -m waitress --listen=0.0.0.0:8010 --threads=8 jiansu_logistics.wsgi:application
