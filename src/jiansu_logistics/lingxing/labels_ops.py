"""第④步 箱唛:查 FBA 货件箱唛 PDF 并落盘。查询接口,不产生打印动作。

规格:PackageLabel_Thermal_AK100(热敏 100×100mm,用户指定)。
注意:货件变 SHIPPED 后 printFbaLabels 回 code 1000 —— 标签要在发货前拉。
"""
import base64
import re
from pathlib import Path

from django.conf import settings

from . import client

PRINT = "/erp/sc/storage/shipment/printFbaLabels"
PAGE_THERMAL_100 = "PackageLabel_Thermal_AK100"
LABEL_DIR = Path(settings.BASE_DIR) / "data" / "labels"


def fetch_labels(shipment_ids, page_type: str = PAGE_THERMAL_100, kind: str = "box"):
    """返回 (PDF bytes, 错误串)。kind: box=箱子标签 / card=卡板标签。"""
    if isinstance(shipment_ids, str):
        shipment_ids = [shipment_ids]
    data, err = client.call(PRINT, {
        "data": [{"shipment_id": s, "page_type": page_type} for s in shipment_ids],
        "type": kind})
    if err:
        return None, err
    b64 = (data or {}).get("file_base64")
    if not b64:
        return None, "接口没返回标签(货件可能还没确认分仓/没生成箱号,或已 SHIPPED)"
    return base64.b64decode(b64), None


def _fba_ids(plan_seq: str, shipment_ids) -> list[str]:
    """printFbaLabels 要 FBA 货件号(FBA…),内部 shipmentId(shb…)会报 data不能为空。"""
    ids = [shipment_ids] if isinstance(shipment_ids, str) else list(shipment_ids)
    if all(str(x).startswith("FBA") for x in ids):
        return ids
    from . import packing_ops, sta_ops
    link, err = packing_ops.sta_link(plan_seq)
    if err:
        return ids
    detail, _e = sta_ops.fetch_detail(link["sid"], link["inbound_plan_id"])
    mp = {s.get("shipmentId"): s.get("shipmentConfirmationId")
          for s in (detail or {}).get("shipmentList") or []}
    return [mp.get(x) or x for x in ids]


def save_labels(plan_seq: str, shipment_ids, out_dir: Path | None = None,
                page_type: str = PAGE_THERMAL_100, kind: str = "box"):
    """落盘到 data/labels/<批次号>/。返回 (路径, 错误串)。"""
    shipment_ids = _fba_ids(plan_seq, shipment_ids)
    pdf, err = fetch_labels(shipment_ids, page_type, kind)
    if err:
        return None, err
    out = Path(out_dir or LABEL_DIR) / re.sub(r'[\\/:*?"<>|\s]+', "", plan_seq)
    out.mkdir(parents=True, exist_ok=True)
    ids = [shipment_ids] if isinstance(shipment_ids, str) else list(shipment_ids)
    name = f"{ids[0][:12]}" + (f"_等{len(ids)}件" if len(ids) > 1 else "") + ".pdf"
    path = out / re.sub(r'[\\/:*?"<>|]', "_", name)
    path.write_bytes(pdf)
    return path, None
