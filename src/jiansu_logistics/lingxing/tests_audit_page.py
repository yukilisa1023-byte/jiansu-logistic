from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from jiansu_logistics.audit.models import AuditLog


class AuditPageTest(TestCase):
    def setUp(self) -> None:
        user = User.objects.create_user("_audit", password="x", is_staff=True)
        self.client.force_login(user)
        AuditLog.objects.create(actor="alice", action="placement.confirm",
                                target="RP1", detail="方案 A")
        AuditLog.objects.create(actor="bob", action="packing.save",
                                target="RP2", detail="2 箱")
        AuditLog.objects.create(actor="alice", action="sp.send",
                                target="SP1", detail="发货")

    def get(self, **params):
        return self.client.get(reverse("lingxing:audit"), params)

    def test_filters_by_actor_action_and_keyword(self) -> None:
        self.assertContains(self.get(actor="alice"), "RP1")
        self.assertNotContains(self.get(actor="alice"), "RP2")
        self.assertContains(self.get(action="packing"), "RP2")
        self.assertNotContains(self.get(action="packing"), "RP1")
        self.assertContains(self.get(q="SP1"), "sp.send")

    def test_bad_date_ignored(self) -> None:
        resp = self.get(date_from="not-a-date")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "packing.save")
