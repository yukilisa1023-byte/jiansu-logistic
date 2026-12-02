"""目标亚马逊仓(FBA 仓库代码) → 国家 映射。

来源:已知库位种子 + 本地发货单历史(destination_fulfillment_center_id)按渠道国家归集。
预览/表单选仓用;未知国家仓库返回空,允许手动输入。
"""
SEED = {
    "DE": ["DTM1", "DTM2", "DTM9", "ITM8", "HAJ1", "BER8", "KSF7", "MHG9",
           "WRO1", "WRO2", "WRO5", "POZ1", "KTW5", "XPO1", "XWR1", "XWR3",
           "XSC1", "RLG1", "STR1", "STR2", "LEJ3", "XFK1", "DUS2", "DUS4",
           "XGEB", "XDEA", "XDEV", "IEUB", "XDU5", "XCD2"],
    "FR": ["CDG7", "CDG8", "XOR1"],
    "GB": ["BHX4", "BHX7", "BHX8", "LBA2", "LBA4", "LBA5", "LBA8",
           "EMA2", "EMA3", "EMA4", "EMA5", "MAN3", "MAN4", "LPL2",
           "LTN1", "LTN4", "LTN7", "EUK5", "XBH5", "XBH7", "XBH9",
           "XSE6", "CWL1", "DSA6", "DSA7", "XDS1", "XUKA", "XUKS",
           "BRS1", "BRS2"],
    "ES": ["BCN1", "BCN8", "ZAZ1"],
    "IT": ["MXP5", "FCO1"],
    "PL": ["POZ1", "KTW5", "WRO1", "WRO2", "WRO5"],
}


def _country_of_channel(name: str) -> str:
    from jiansu_logistics.quotes.raw_common import COUNTRY_TOKENS
    for cn, code in COUNTRY_TOKENS.items():
        if cn in (name or ""):
            return code
    return ""


def warehouses_by_country() -> dict[str, list[str]]:
    """国家 → 仓库代码列表(种子 + 历史发货单归集),排序去重。只做欧洲。"""
    from jiansu_logistics.quotes.raw_common import EUROPE_CODES
    out: dict[str, set[str]] = {k: set(v) for k, v in SEED.items()
                                if k in EUROPE_CODES}
    owner = {code.upper(): ctry for ctry, codes in SEED.items() for code in codes}
    try:
        from .models import Shipment
    except ImportError:
        Shipment = None
    if Shipment is not None:
        for chan, dest in Shipment.objects.exclude(destination_fulfillment_center_id="") \
                .values_list("logistics_channel_name", "destination_fulfillment_center_id"):
            ctry = _country_of_channel(chan)
            if not ctry or ctry not in EUROPE_CODES:
                continue
            for code in str(dest).split(","):
                code = code.strip().upper()
                if not code:
                    continue
                own = owner.get(code)
                if own and own != ctry:
                    continue  # 历史混票污染:已知属于别国的仓号不加
                out.setdefault(ctry, set()).add(code)
    return {k: sorted(v) for k, v in out.items() if v}


def find_country_of_warehouse(code: str) -> str:
    code = (code or "").strip().upper()
    for ctry, codes in warehouses_by_country().items():
        if code in codes:
            return ctry
    return ""
