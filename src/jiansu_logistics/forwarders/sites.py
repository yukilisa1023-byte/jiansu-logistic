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
}

# 会话/账密沿用 meayll-kol(那一份已验证; 本仓库不复制密钥)
YDT_HOME = Path(os.environ.get("YDT_HOME") or r"D:\Claude\meayll-kol")
CREDS = YDT_HOME / ".ydt_credentials"


def state_path(site: str) -> Path:
    return YDT_HOME / (".ydt_state.%s.json" % site)


def site_for_provider(provider_name: str) -> str | None:
    """领星货代名 → 平台站点。显式映射优先,其次按站点名包含兜底
    (欧克国际/运达通卡航/百易卡航这类多了后缀的写法不用逐个登记)。"""
    n = (provider_name or "").strip()
    if not n:
        return None
    if n in PROVIDER_TO_SITE:
        return PROVIDER_TO_SITE[n]
    for site in FORWARDERS:
        if site in n:
            return site
    return None


def unknown_site_hint(provider_name: str) -> str:
    return (f"货代「{provider_name or '-'}」没有接入平台(已接入: "
            f"{'/'.join(FORWARDERS)});新货代先在 sites.py 登记,表单先 template_scan")
