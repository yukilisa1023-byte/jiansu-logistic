"""角色口径(前后端共用):写权限 = 超管 或 属于这几个组。"""

WRITE_GROUPS = ("管理员", "运营", "采购")


def can_write(user) -> bool:
    return bool(user.is_authenticated and (
        user.is_superuser or user.groups.filter(name__in=WRITE_GROUPS).exists()))


ADMIN_GROUP = "管理员"


def is_admin(user) -> bool:
    """操作审计等管理面:超管或「管理员」组。运营/采购/只读都看不到。"""
    return bool(user.is_authenticated and (
        user.is_superuser or user.groups.filter(name=ADMIN_GROUP).exists()))
