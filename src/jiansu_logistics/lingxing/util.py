"""跨模块小工具。"""


def is_accepted(status) -> bool:
    """分仓方案状态判定:大小写不敏感,防接口小写/混合大小写。"""
    return str(status or "").strip().upper() == "ACCEPTED"
