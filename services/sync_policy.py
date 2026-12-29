"""教室展示端的修改权限（纯逻辑模块）。

服务端会在每个写接口再次校验；这里的解析只用于未来 UI 层决定显示/隐藏
本机修改入口，不能替代服务端检查。
"""

from __future__ import annotations

from typing import Any, Mapping

CAP_EDIT_TODAY_ONDUTY = "edit_today_onduty"
CAP_EDIT_TODAY_CLASSLIST = "edit_today_classlist"
CAP_EDIT_TODAY_LESSON_TIMES = "edit_today_lesson_times"
CAP_EDIT_WEEKLY_CLASSLIST = "edit_weekly_classlist"
CAP_EDIT_WEEKLY_LESSON_TIMES = "edit_weekly_lesson_times"
CAP_EDIT_MESSAGES = "edit_messages"

CAPABILITIES: tuple[str, ...] = (
    CAP_EDIT_TODAY_ONDUTY,
    CAP_EDIT_TODAY_CLASSLIST,
    CAP_EDIT_TODAY_LESSON_TIMES,
    CAP_EDIT_WEEKLY_CLASSLIST,
    CAP_EDIT_WEEKLY_LESSON_TIMES,
    CAP_EDIT_MESSAGES,
)

CAPABILITY_LABELS: dict[str, str] = {
    CAP_EDIT_TODAY_ONDUTY: "修改今日值日",
    CAP_EDIT_TODAY_CLASSLIST: "修改今日临时课表",
    CAP_EDIT_TODAY_LESSON_TIMES: "修改今日临时作息",
    CAP_EDIT_WEEKLY_CLASSLIST: "修改周课表模板",
    CAP_EDIT_WEEKLY_LESSON_TIMES: "修改周作息",
    CAP_EDIT_MESSAGES: "管理消息",
}

__all__ = [
    "CAPABILITIES", "CAPABILITY_LABELS", "CAP_EDIT_TODAY_ONDUTY",
    "CAP_EDIT_TODAY_CLASSLIST", "CAP_EDIT_TODAY_LESSON_TIMES",
    "CAP_EDIT_WEEKLY_CLASSLIST", "CAP_EDIT_WEEKLY_LESSON_TIMES",
    "CAP_EDIT_MESSAGES", "normalize_policy", "can_edit",
]


def normalize_policy(raw: Mapping[str, Any] | None) -> dict[str, bool]:
    """把服务端 policy 规整为固定 key 的布尔字典；缺省/非法一律 False（默认禁止）。"""
    source = raw if isinstance(raw, Mapping) else {}
    return {key: bool(source.get(key, False)) for key in CAPABILITIES}


def can_edit(policy: Mapping[str, Any] | None, capability: str) -> bool:
    """这项修改是否被老师允许；未知能力或非法输入返回 False。"""
    if capability not in CAPABILITIES:
        return False
    return bool(normalize_policy(policy).get(capability, False))
