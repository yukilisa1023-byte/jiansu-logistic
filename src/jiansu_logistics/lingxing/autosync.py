# -*- coding: utf-8 -*-
"""自动同步守护线程:计划每 30 秒、发货单每 10 分钟拉一次领星。

- 仅当环境变量 AUTO_SYNC=1 时启用(生产脚本设置;测试/管理命令默认不跑,避免打接口)
- 状态写 data/sync_state.json,页面可显示"最后同步时间"
- 同步失败不崩线程,只记日志 data/auto_sync.log
"""
import datetime
import json
import os
import threading
import time
from pathlib import Path

from django.conf import settings

DATA = Path(settings.BASE_DIR) / "data"
LOG = DATA / "auto_sync.log"
STATE = DATA / "sync_state.json"

PLANS_EVERY = 30       # 秒(用户定:计划 30s 一轮)
SHIPS_EVERY = 600


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default


BACKUP_EVERY = max(60, _env_int("BACKUP_EVERY_SECONDS", 86400))  # 默认每天
BACKUP_KEEP = max(1, _env_int("BACKUP_KEEP", 14))                # 保留份数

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
    while True:
        t0 = time.time()
        _run("sync_master", only="plans")
        if time.time() - last_ships >= SHIPS_EVERY:
            _run("sync_shipments")
            last_ships = time.time()
        if time.time() - last_backup_check >= 3600:
            last_backup_check = time.time()
            mt = last_backup_mtime()
            if mt is None or time.time() - mt >= BACKUP_EVERY:
                _run("db_backup", keep=BACKUP_KEEP)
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
