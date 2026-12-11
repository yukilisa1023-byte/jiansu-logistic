"""货代平台(nextsls 系)站点表。登录桥接 meayll-kol(Playwright 只用于登录)。"""
import os
from pathlib import Path

FORWARDERS = {
    "运达通": "http://smtgyl.nextsls.com",
    # 2026-10-13 欧克换门户: shunou -> sheu56, 改 https
    "欧克": "https://sheu56.nextsls.com",
    "百易": "http://baiyix.nextsls.com",
    "第一卡航": "http://szdykh.nextsls.com",
    "开源通达": "http://kaiytd.nextsls.com",
    # 博易 bygjwl.nextsls.com —— 用户基本不用, 不接
}
DEFAULT_SITE = "运达通"
HOME_PATH = "/tms/wos"

# 领星物流商名 -> 平台
PROVIDER_TO_SITE = {
    "运达通卡航": "运达通",
    "欧克国际": "欧克",
    "百易卡航": "百易",
    "第一卡航": "第一卡航",
    "开源通达": "开源通达",
    "嘀嗒嘀": "嘀嗒嘀",       # 独立 SaaS,见 forwarders/didadi.py
}
DIDADI_SITE = "嘀嗒嘀"

# 会话/账密沿用 meayll-kol(那一份已验证; 本仓库不复制密钥)
YDT_HOME = Path(os.environ.get("YDT_HOME") or r"D:\Claude\meayll-kol")
CREDS = YDT_HOME / ".ydt_credentials"


def state_path(site: str) -> Path:
    return YDT_HOME / (".ydt_state.%s.json" % site)


def site_for_provider(provider_name: str) -> str | None:
    """领星货代名 → 平台站点。只认显式映射,不做名字包含猜测;
    没登记就返回 None,由调用方报「未接入」。"""
    n = (provider_name or "").strip()
    return PROVIDER_TO_SITE.get(n) or None


def unknown_site_hint(provider_name: str) -> str:
    return (f"货代「{provider_name or '-'}」没有接入平台(已接入: "
            f"{'/'.join(FORWARDERS)}/嘀嗒嘀);新货代先在 sites.py 登记,表单先 template_scan")
