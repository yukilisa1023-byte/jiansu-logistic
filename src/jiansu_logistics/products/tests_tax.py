import io

from django.core.management import call_command
from django.test import TestCase

from .models import ShopTax, Unclaimed
from .tax_ids import clear_missing, lookup, note_missing, resolve


class ShopTaxTest(TestCase):
    def setUp(self):
        ShopTax.objects.create(sid=7, shop_name="Demo-DE", country="FR",
                               vat="FR90910819259", eori="FRCN910819259",
                               reg_company="Demo GmbH")

    def test_lookup_by_sid_then_name(self) -> None:
        self.assertEqual(lookup(7, "", "FR")["vat"], "FR90910819259")
        self.assertEqual(lookup(None, "Demo-DE", "fr")["eori"], "FRCN910819259")
        self.assertEqual(lookup(7, "", "GB"), {})

    def test_resolve_explicit_beats_db(self) -> None:
        vat, eori, how = resolve(7, "", "FR", vat="OVERRIDE", eori="")
        self.assertEqual(vat, "OVERRIDE")
        self.assertEqual(eori, "FRCN910819259")
        self.assertEqual(how, "命令行")
        vat, eori, how = resolve(7, "", "FR")
        self.assertEqual((vat, eori, how),
                         ("FR90910819259", "FRCN910819259", "店铺税号档案"))

    def test_missing_reminder_created_and_cleared(self) -> None:
        key = note_missing(7, "", "GB", "RP1/FBA1")
        self.assertTrue(Unclaimed.objects.filter(key=key).exists())
        self.assertIn("暂时缺失", Unclaimed.objects.get(key=key).reason)
        ShopTax.objects.create(sid=7, country="GB", vat="GBV", eori="GBE")
        clear_missing(7, "", "GB")
        self.assertFalse(Unclaimed.objects.filter(key=key).exists())

    def test_command_upsert_and_list(self) -> None:
        call_command("shop_tax", country="GB", shop_name="Demo-UK",
                     vat="GB468647929", eori="GB468647929000",
                     stdout=io.StringIO())
        row = ShopTax.objects.get(shop_name="Demo-UK", country="GB")
        self.assertEqual(row.vat, "GB468647929")
        out = io.StringIO()
        call_command("shop_tax", country="GB", stdout=out)
        self.assertIn("Demo-UK", out.getvalue())
