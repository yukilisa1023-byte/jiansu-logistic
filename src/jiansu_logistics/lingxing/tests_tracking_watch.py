import tempfile
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from . import tracking_watch


class WatchTest(SimpleTestCase):
    def test_aggregates_only_pending_plans(self) -> None:
        rows = [
            {"plan": "RP1", "stage": "待追踪/待发货", "fba": "FBA1,FBA2"},
            {"plan": "RP2", "stage": "已发货", "fba": "FBA3"},
            {"plan": "RP3", "stage": "待下单/待同步", "fba": "FBA4"},
        ]
        pulled = {
            "RP1": {"FBA1": {"site": "百易", "sn": "BY1", "pairs": {"B1": "T1"},
                             "n_boxes": 2},
                    "FBA2": {"site": "百易", "sn": "BY2", "pairs": {},
                             "n_boxes": 1, "error": "还没下单"}},
            "RP3": {"FBA4": {"site": "", "sn": "", "pairs": {},
                             "n_boxes": 0, "error": "货代平台查不到,可能还没下单"}},
        }
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(tracking_watch, "CACHE", Path(tmp) / "w.json"), \
                patch.object(tracking_watch, "plan_stages", return_value=rows), \
                patch.object(tracking_watch, "pull_plan",
                             side_effect=lambda plan, fbas: pulled[plan]):
            data = tracking_watch.watch()
            self.assertEqual(len(data["rows"]), 3)
            self.assertEqual(data["rows"][0]["ready"], 1)
            self.assertEqual(data["rows"][0]["total"], 2)
            self.assertEqual(tracking_watch.load(), data)


class WatchPageTest(TestCase):
    def test_page_renders_cached(self) -> None:
        user = User.objects.create_user("_watch", password="x", is_staff=True)
        self.client.force_login(user)
        cached = {"ts": "2026-12-08 12:00:00", "rows": [
            {"plan": "RP1", "fba": "FBA1", "site": "百易", "sn": "BY1",
             "ready": 2, "total": 2, "error": ""}]}
        with patch("jiansu_logistics.lingxing.tracking_watch.load",
                   return_value=cached):
            resp = self.client.get(reverse("lingxing:track-watch"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "全部有码")

    def test_auto_run_writes_and_reports(self) -> None:
        user = User.objects.create_user("_watch_w", password="x", is_staff=True,
                                        is_superuser=True)
        self.client.force_login(user)
        with patch("jiansu_logistics.lingxing.tracking_watch.load",
                   return_value={"ts": "", "rows": []}), \
                patch("jiansu_logistics.lingxing.views._run_cmd",
                      return_value="追踪自动回填完成: 2 成功,0 跳过") as run:
            resp = self.client.post(reverse("lingxing:track-watch"),
                                    {"action": "auto_write"})
        self.assertEqual(resp.status_code, 200)
        run.assert_called_once_with("track_auto", dry_run=False)
        self.assertContains(resp, "2 成功")
