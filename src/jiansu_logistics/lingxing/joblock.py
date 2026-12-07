# -*- coding: utf-8 -*-
"""重任务共享锁:自动同步 与 页面触发的重命令(sync/建单/商品/报关/审计/飞书)互斥,
避免并发打领星接口。"""
import threading

HEAVY = threading.Lock()
