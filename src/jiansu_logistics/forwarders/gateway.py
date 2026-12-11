"""货代平台统一入口:nextsls 系走 portal,嘀嗒嘀走独立适配器。"""
from . import didadi, portal

DIDADI = "嘀嗒嘀"


def is_didadi(site: str) -> bool:
    return site == DIDADI


def find_by_fba(site: str, fba: str, include_cancelled: bool = False):
    if is_didadi(site):
        return didadi.shipment_rows(fba)
    return portal.find_by_fba(site, fba, include_cancelled=include_cancelled)


def find_by_sn(site: str, sn: str):
    if is_didadi(site):
        return didadi.find_by_sn(sn)
    return portal.find_by_sn(site, sn)


def box_tracking_map(site: str, sn: str, row_id=None):
    if is_didadi(site):
        if row_id is None:
            hit = didadi.find_by_sn(sn)
            row_id = (hit or {}).get("_id")
        return didadi.box_tracking(row_id)
    return portal.box_tracking_map(site, sn, row_id=row_id)


def download_labels(site: str, ids: list, out_dir, plan: str = ""):
    if is_didadi(site):
        dst = didadi.download_labels(list(ids), out_dir)
        return dst, ""
    return portal.download_labels(site, list(ids), out_dir)
