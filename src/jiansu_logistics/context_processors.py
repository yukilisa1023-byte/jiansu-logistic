from .roles import can_write


def roles(request):
    """所有模板可见 can_write,与后端 staff_write_required 同一口径。"""
    return {"can_write": can_write(request.user)}
