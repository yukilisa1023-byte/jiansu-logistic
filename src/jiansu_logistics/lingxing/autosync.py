# -*- coding: utf-8 -*-
"""自动同步守护线程:计划每 30 秒、发货单每 10 分钟拉一次领星。

- 仅当环境变量 AUTO_SYNC=1 时启用(生产脚本设置;测试/管理命令默认不跑,避免打接口)
- 状态写 data/sync_state.json,页面可显示"最后同步时间"
- 同步失败不崩线程,只记日志 data/auto_sync.log
"""
import datetime
import json
import os
import socket
import subprocess
import threading
import time
from pathlib import Path

from django.conf import settings

DATA = Path(settings.BASE_DIR) / "data"
LOG = DATA / "auto_sync.log"
STATE = DATA / "sync_state.json"

PLANS_EVERY = 30       # 秒(用户定:计划 30s 一轮)
SHIPS_EVERY = 600
INVENTORY_EVERY = 600  # 本地库存 10 分钟一轮(采购补货后预检能看到新库存)


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default


BACKUP_EVERY = max(60, _env_int("BACKUP_EVERY_SECONDS", 86400))  # 默认每天
BACKUP_KEEP = max(1, _env_int("BACKUP_KEEP", 14))                # 保留份数
TUNNEL_EVERY = 300                                               # 隧道检查 5 分钟
TRACK_AUTO_EVERY = max(600, _env_int("TRACK_AUTO_EVERY_SECONDS", 43200))  # 半天
SP_AUTO_EVERY = max(600, _env_int("SP_AUTO_EVERY_SECONDS", 1800))        # 建发货单
SHIP_AUTO_EVERY = max(600, _env_int("SHIP_AUTO_EVERY_SECONDS", 1800))    # 自动发货
# 写领星的自动化默认关闭,必须显式 SP_AUTO=1 / AUTO_SHIP=1 才跑(fail-safe)
SP_AUTO = os.environ.get("SP_AUTO", "0") == "1"                          # 自动建发货单
AUTO_SHIP = os.environ.get("AUTO_SHIP", "0") == "1"                      # 自动发货


def _port_open(port: int = 1080) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            return True
    except OSError:
        return False


def _ssh_path() -> str:
    for p in (r"C:\Program Files\Git\usr\bin\ssh.exe",
              os.path.join(os.environ.get("WINDIR", r"C:\Windows"),
                           "System32", "OpenSSH", "ssh.exe")):
        if os.path.exists(p):
            return p
    return ""


def ensure_tunnel() -> bool:
    """1080 不通就后台拉起 ssh -D(与开机脚本同一套参数)。

    返回 True=已通或已尝试拉起;False=找不到 ssh/密钥或拉起失败。
    """
    if _port_open():
        return True
    ssh = _ssh_path()
    key = os.path.expanduser("~/.ssh/aliyun_key")
    if not ssh or not os.path.exists(key):
        _log("[tunnel] 1080 不通且找不到 ssh 或密钥,跳过")
        return False
    try:
        subprocess.Popen(
            [ssh, "-i", key, "-o", "BatchMode=yes",
             "-o", "StrictHostKeyChecking=no", "-o", "ServerAliveInterval=30",
             "-o", "ExitOnForwardFailure=yes", "-N", "-D", "127.0.0.1:1080",
             "root@120.24.36.83"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as e:
        _log(f"[tunnel] 拉起失败: {e}")
        return False
    _log("[tunnel] 1080 不通,已拉起 SSH 隧道")
    return True

_started = False
_lock = threading.Lock()


def _log(text: str) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as fh:
        fh.write(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {text}\n")
        fh.write("") if False else None


def _state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _mark(key: str, ok: bool, note: str = "") -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    st = _state()
    st[key] = {"ts": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
               "ok": ok, "note": note}
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")


def state_snapshot() -> dict:
    return _state()


def _run(name: str, **kwargs) -> None:
    import io
    from django.core.management import call_command
    from .joblock import HEAVY
    if not HEAVY.acquire(blocking=False):
        _log(f"[{name}] skip —— 有人正在跑重任务(页面同步/建单等)")
        return
    buf = io.StringIO()
    try:
        call_command(name, stdout=buf, stderr=buf, **kwargs)
        tail = " | ".join(x for x in buf.getvalue().strip().splitlines()[-2:])
        _mark(name + (":" + ",".join(f"{k}={v}" for k, v in kwargs.items()) if kwargs else ""),
              True, tail)
        _log(f"[{name}] ok {tail}")
    except Exception as e:  # noqa: BLE001 —— 守护线程不能死
        _mark(name, False, str(e))
        _log(f"[{name}] FAIL {e}")
    finally:
        HEAVY.release()


def _loop() -> None:
    from .management.commands.db_backup import last_backup_mtime

    last_ships = time.time()   # 启动先只拉计划,发货单等满 10 分钟再拉,避免每次重启全量风暴
    last_backup_check = 0.0    # 每小时检查一次;按最近备份文件的年龄判断,重启不重复备
    last_tunnel_check = 0.0    # 启动先查;之后每 5 分钟
    last_track = time.time()   # 追踪自动回填:启动不立刻跑,之后每 6 小时
    last_sp = time.time()      # 自动建发货单:启动不立刻跑
    last_ship = time.time()    # 自动发货:启动不立刻跑
    last_inventory = 0.0       # 本地库存:启动立即刷一轮,之后每 10 分钟
    while True:
        t0 = time.time()
        if time.time() - last_tunnel_check >= TUNNEL_EVERY:
            last_tunnel_check = time.time()
            ensure_tunnel()
        _run("sync_master", only="plans")
        if time.time() - last_ships >= SHIPS_EVERY:
            _run("sync_shipments")
            last_ships = time.time()
        if time.time() - last_inventory >= INVENTORY_EVERY:
            _run("sync_master", only="inventory")
            last_inventory = time.time()
        if time.time() - last_track >= TRACK_AUTO_EVERY:
            _run("track_auto")
            last_track = time.time()
        if SP_AUTO and time.time() - last_sp >= SP_AUTO_EVERY:
            _run("sp_auto", dry_run=False)
            last_sp = time.time()
        if AUTO_SHIP and time.time() - last_ship >= SHIP_AUTO_EVERY:
            _run("ship_auto", dry_run=False)
            last_ship = time.time()
        if time.time() - last_backup_check >= 3600:
            last_backup_check = time.time()
            mt = last_backup_mtime()
            if mt is None or time.time() - mt >= BACKUP_EVERY:
                _run("db_backup", keep=BACKUP_KEEP)
                _run("audit_prune")
        sleep_left = max(5.0, PLANS_EVERY - (time.time() - t0))
        time.sleep(sleep_left)


def start() -> None:
    """幂等启动守护线程。AUTO_SYNC != 1 时什么都不做。"""
    global _started
    if os.environ.get("AUTO_SYNC", "0") != "1":
        return
    with _lock:
        if _started:
            return
        _started = True
    threading.Thread(target=_loop, name="auto-sync", daemon=True).start()
    _log("auto-sync started (plans 30s / shipments 600s)")
