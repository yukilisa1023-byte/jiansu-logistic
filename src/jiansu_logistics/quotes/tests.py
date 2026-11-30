from decimal import Decimal

from django.test import TestCase

from jiansu_logistics.carriers.models import Carrier

from .models import Quote, QuoteSource


class QuoteRoundTripTest(TestCase):
    def test_quote_keeps_raw_row_and_weight_lookup(self) -> None:
        carrier = Carrier.objects.create(name="第一卡航")
        source = QuoteSource.objects.create(kind="excel", ref="报价.xlsx")
        Quote.objects.create(
            carrier=carrier,
            channel="卡航普货",
            mode="truck",
            country="DE",
            weight_min=Decimal("21"),
            weight_max=Decimal("100"),
            price=Decimal("28.5"),
            min_charge=Decimal("300"),
            surcharge="眼镜+2/kg",
            source=source,
            raw_json={"原始列": "原始值"},
        )

        q = Quote.objects.get(country="DE")
        self.assertEqual(q.price, Decimal("28.5"))
        self.assertEqual(q.raw_json, {"原始列": "原始值"}, "raw_json 必须原样保存")
        self.assertEqual(str(q.carrier), "第一卡航")
