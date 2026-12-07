import io

from django.core.management import call_command
from django.test import TestCase

from .models import AuditLog, log_action


class AuditLogTest(TestCase):
    def test_log_action_writes(self) -> None:
        row = log_action("test.set", target="X", detail="d", after={"v": 1})
        self.assertEqual(row.actor, "cli")
        self.assertEqual(AuditLog.objects.count(), 1)

    def test_carrier_score_logs(self) -> None:
        from jiansu_logistics.carriers.models import Carrier
        Carrier.objects.create(name="审计物流")
        call_command("carrier_score", carrier="审计物流", score=60,
                     note="补录丢件", stdout=io.StringIO())
        row = AuditLog.objects.get(action="carrier_score.set")
        self.assertEqual(row.target, "审计物流")
        self.assertEqual(row.after["manual_score"], 60)


class DataAuditTest(TestCase):
    def test_reports_orphan_and_suspect(self) -> None:
        from jiansu_logistics.products.models import Customs, Listing
        Listing.objects.create(msku="M1", sid=1, sku="")
        Customs.objects.create(sku="NOT-IN-PRODUCTS", provider="野生货代",
                               country="DE", name_cn="孤儿", checked="suspect",
                               src_file="x.xls")
        Customs.objects.create(sku="", provider="野生货代", country="DE",
                               name_cn="未挂", src_file="y.xls")
        out = io.StringIO()
        call_command("data_audit", stdout=out)
        text = out.getvalue()
        self.assertIn("不在产品库", text)
        self.assertIn("未挂 SKU", text)
        self.assertIn("待人工核查", text)
        self.assertIn("货代未建档案", text)

    def test_reports_mixed_plan_needing_split(self) -> None:
        from jiansu_logistics.lingxing.sync import upsert_plan
        upsert_plan({"ispg_id": 77, "seq": "RP-MIX", "list": [
            {"isp_id": 1, "sku": "A", "msku": "M1", "nation": "德国", "status": 5},
            {"isp_id": 2, "sku": "B", "msku": "M2", "nation": "法国", "status": 5},
        ]})
        out = io.StringIO()
        call_command("data_audit", stdout=out)
        text = out.getvalue()
        self.assertIn("混国家/多STA", text)
        self.assertIn("RP-MIX", text)

    def test_same_msku_across_shops_not_flagged(self) -> None:
        # 同 MSKU 在不同店铺挂不同 SKU 是正常情况(唯一键 msku+sid)
        from jiansu_logistics.products.models import Listing
        Listing.objects.create(msku="M-SHOP", sid=1, sku="SKU-A")
        Listing.objects.create(msku="M-SHOP", sid=2, sku="SKU-B")
        out = io.StringIO()
        call_command("data_audit", stdout=out)
        self.assertNotIn("对应多个 SKU", out.getvalue())
