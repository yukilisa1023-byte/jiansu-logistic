from .roles import can_write, is_admin


def roles(request):
    """模板可见 can_write / is_admin,与后端装饰器同一口径。"""
    return {"can_write": can_write(request.user),
            "is_admin": is_admin(request.user)}
