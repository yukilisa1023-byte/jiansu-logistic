"""货代会话:失效时自动无头重登一次(桥接 meayll-kol 的 Playwright 登录)。

多线程查单时同一货代只重登一次,其余线程等锁后直接重试。
"""
import os
import subprocess
import threading
from pathlib import Path

from .sites import FORWARDERS, YDT_HOME

# 登录脚本要 playwright,项目 venv 没装 —— 用装了 playwright 的解释器
_GLOBAL_PY = Path(r"C:\Users\admin\AppData\Local\Programs\Python\Python313\python.exe")

_LOCK = threading.Lock()
_LOGGED: set[str] = set()


def login_python() -> str:
    if os.environ.get("YDT_PYTHON"):
        return os.environ["YDT_PYTHON"]
    if _GLOBAL_PY.exists():
        return str(_GLOBAL_PY)
    raise RuntimeError("找不到装了 playwright 的 Python:设 YDT_PYTHON 指向它")


def login(site: str) -> tuple[bool, str]:
    """跑一次 Playwright 登录;返回 (成功, 错误串)。"""
    if not (YDT_HOME / "influencers" / "ydt_portal.py").exists():
        return False, f"{YDT_HOME} 下没有 influencers/ydt_portal.py,检查 YDT_HOME"
    try:
        code = subprocess.call(
            [login_python(), "-m", "influencers.ydt_portal",
             "login", "--site", site, "--url", FORWARDERS[site]],
            cwd=str(YDT_HOME))
    except (OSError, RuntimeError) as e:
        return False, f"登录进程起不来: {e}"
    if code != 0:
        return False, f"登录失败(exit {code});重跑或到浏览器里手工登录后复制会话"
    return True, ""


def relogin_once(site: str) -> tuple[bool, str]:
    """会话失效后重登;本进程内同一货代只尝试一次。"""
    with _LOCK:
        if site in _LOGGED:
            return True, ""
        ok, err = login(site)
        if ok:
            _LOGGED.add(site)
        return ok, err


def call(site: str, fn):
    """执行货代只读查询;SessionExpired 时自动重登一次再试。

    重登后仍失效就清掉本进程的「已重登」标记,下次调用还能再登(长驻服务会跨天)。
    """
    from . import portal

    try:
        return fn()
    except portal.SessionExpired:
        ok, _err = relogin_once(site)
        if not ok:
            raise
        try:
            return fn()
        except portal.SessionExpired:
            with _LOCK:
                _LOGGED.discard(site)
            raise
