"""团队账号:建/改 Django 账号并挂角色组。"""
import secrets

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand, CommandError

ROLES = {
    "admin": "管理员",
    "ops": "运营",
    "buyer": "采购",
    "viewer": "只读",
}


class Command(BaseCommand):
    help = "建/改团队账号(admin/ops/buyer/viewer),默认生成临时密码"

    def add_arguments(self, parser):
        parser.add_argument("--username", default="")
        parser.add_argument("--role", choices=list(ROLES), default="ops")
        parser.add_argument("--password", default="", help="不填则随机生成并打印一次")
        parser.add_argument("--name", default="", help="显示名")
        parser.add_argument("--list", dest="list_users", action="store_true", help="列出账号")

    def handle(self, *args, username: str, role: str, password: str,
               name: str, list_users: bool, **opts):
        User = get_user_model()
        if list_users:
            for u in User.objects.order_by("username"):
                groups = ",".join(g.name for g in u.groups.all())
                self.stdout.write(
                    f"{u.username}\t{u.get_full_name() or '-'}\t"
                    f"{'super' if u.is_superuser else role_of(u) or '-'}\t"
                    f"{groups or '-'}\t{'staff' if u.is_staff else 'no-staff'}")
            return
        if not username:
            raise CommandError("给 --username,或用 --list 看现有账号")

        user, created = User.objects.get_or_create(username=username)
        user.is_staff = True
        user.is_superuser = role == "admin"
        if name:
            user.first_name = name[:150]
        generated = False
        if password:
            user.set_password(password)
        elif created:
            password = secrets.token_urlsafe(9)
            user.set_password(password)
            generated = True
        user.save()
        group, _ = Group.objects.get_or_create(name=ROLES[role])
        user.groups.set([group])
        action = "已创建" if created else "已更新"
        self.stdout.write(self.style.SUCCESS(f"{action}: {username} / {ROLES[role]}"))
        if generated:
            self.stdout.write(self.style.WARNING(f"临时密码(只显示一次): {password}"))


def role_of(user) -> str:
    for g in user.groups.all():
        for key, label in ROLES.items():
            if g.name == label:
                return key
    return ""
