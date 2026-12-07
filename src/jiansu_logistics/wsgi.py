import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "jiansu_logistics.settings")

application = get_wsgi_application()

# 自动同步守护(仅 AUTO_SYNC=1 时启用;本地服务脚本已设置)
try:
    from jiansu_logistics.lingxing import autosync
    autosync.start()
except Exception:  # 同步守护失败不能影响服务启动
    pass
