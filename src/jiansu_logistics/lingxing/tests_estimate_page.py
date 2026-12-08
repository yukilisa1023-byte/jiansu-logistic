from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse


class EstimatePageTest(TestCase):
    def setUp(self) -> None:
        self.admin = User.objects.create_superuser("超管", "a@example.com", "x")
        self.client.force_login(self.admin)
        self.url = reverse("lingxing:estimate")

    def test_get_renders(self) -> None:
        r = self.client.get(self.url)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "运费预估")

    @patch("jiansu_logistics.lingxing.views._run_cmd", return_value="dry ok")
    def test_dry_run_parses_sns_and_rates(self, run) -> None:
        self.client.post(self.url, {
            "action": "dry", "sns": "SP1, SP2\nSP3", "rates": "SP2=21\n",
        })
        run.assert_called_once_with("estimate_fees",
                                    sn=["SP1", "SP2", "SP3"], rate=["SP2=21"])

    @patch("jiansu_logistics.lingxing.views._run_cmd", return_value="")
    def test_write_requires_confirm(self, run) -> None:
        r = self.client.post(self.url, {
            "action": "write", "sns": "SP1", "confirm": "",
        })
        run.assert_not_called()
        self.assertContains(r, "写库要填")

    @patch("jiansu_logistics.lingxing.views._run_cmd", return_value="已写 SP1")
    def test_write_passes_confirm(self, run) -> None:
        self.client.post(self.url, {
            "action": "write", "sns": "SP1", "confirm": "SP1",
        })
        run.assert_called_once_with("estimate_fees", sn=["SP1"],
                                    write=True, confirm="SP1")

    @patch("jiansu_logistics.lingxing.views._run_cmd", return_value="")
    def test_bad_rate_line_rejected(self, run) -> None:
        r = self.client.post(self.url, {
            "action": "dry", "sns": "SP1", "rates": "SP1=abc",
        })
        run.assert_not_called()
        self.assertContains(r, "格式应为")

    @patch("jiansu_logistics.lingxing.views._run_cmd", return_value="")
    def test_readonly_staff_cannot_write(self, run) -> None:
        user = User.objects.create_user("只读", password="x", is_staff=True)
        self.client.force_login(user)
        r = self.client.post(self.url, {
            "action": "write", "sns": "SP1", "confirm": "SP1",
        })
        run.assert_not_called()
        self.assertContains(r, "只读账号无写权限")
