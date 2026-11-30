"""权限探测:用不存在的单号 SP000000000 打发货单写接口,验证 app 是否有权限。

零副作用:单号不存在,服务端只会回业务错误,不会锁库存/不会发货。
判读:回「不存在」= 有权限;回 403 / 权限不足 = 后台没勾。

运行(需要先开 SOCKS 隧道):
    ssh -i ~/.ssh/<你的密钥> -N -D 127.0.0.1:1080 <用户>@<云服务器IP>
    HTTPS_PROXY=socks5h://127.0.0.1:1080 HTTP_PROXY=socks5h://127.0.0.1:1080 \
      NO_PROXY=127.0.0.1,localhost uv run python tools/probe_shipment_api.py
"""
import os
import sys

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "jiansu_logistics.settings")
django.setup()

from jiansu_logistics.lingxing import client  # noqa: E402

FAKE = "SP000000000"
PROBES = [
    ("lockStock 分配库存", "/erp/sc/routing/storage/shipment/lockStock",
     {"shipment_nos": [FAKE], "is_auto_batch": 0}),
    ("sendGoods 发货", "/erp/sc/storage/shipment/sendGoods",
     {"shipment_nos": [FAKE]}),
    ("searchProcessResult 结果查询",
     "/erp/sc/routing/storage/shipment/searchProcessResult",
     {"request_flag": "probe-none"}),
]

failed = False
for name, path, body in PROBES:
    data, err = client.call(path, body)
    print(f"[{name}] " + (f"ERROR: {err}" if err else f"OK data={data}"))
    if err and ("403" in err or "权限" in err or "not allowed" in err):
        failed = True
print("判读: 业务错误(不存在)= 有权限; 403/权限不足 = 没权限")
sys.exit(1 if failed else 0)
