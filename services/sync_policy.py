"""教室展示端的修改权限（纯逻辑模块）。

服务端会在每个写接口再次校验；这里的解析供 UI 层判断是否启用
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

CAP_EDIT_STUDENTS = "edit_students"
CAP_EDIT_COURSES = "edit_courses"
CAP_EDIT_COUNTDOWNS = "edit_countdowns"

# 编辑器键、服务端能力和设置页文案共用一张表。
EDITORS = {
    "classlist": (CAP_EDIT_TODAY_CLASSLIST, "调整今日课表"),
    "lesson-times": (CAP_EDIT_TODAY_LESSON_TIMES, "调整今日作息"),
    "onduty": (CAP_EDIT_TODAY_ONDUTY, "调整今日值日"),
    "messages": (CAP_EDIT_MESSAGES, "发布班级通知"),
    "weekly_classlist": (CAP_EDIT_WEEKLY_CLASSLIST, "每周课表"),
    "weekly_lesson_times": (CAP_EDIT_WEEKLY_LESSON_TIMES, "每周作息"),
    "countdowns": (CAP_EDIT_COUNTDOWNS, "倒计时"),
    "students": (CAP_EDIT_STUDENTS, "学生名单"),
    "courses": (CAP_EDIT_COURSES, "课程管理"),
}
CAPABILITIES = tuple(key for key, _ in EDITORS.values())


def capability(editor: str) -> str:
    return EDITORS.get(editor, ("", ""))[0]


def normalize_policy(raw: Mapping[str, Any] | None) -> dict[str, bool]:
    """把服务端 policy 规整为固定 key 的布尔字典；缺省/非法一律 False（默认禁止）。"""
    source = raw if isinstance(raw, Mapping) else {}
    return {key: source.get(key) is True for key in CAPABILITIES}


def can_edit(policy: Mapping[str, Any] | None, capability: str) -> bool:
    """这项修改是否被老师允许；未知能力或非法输入返回 False。"""
    if capability not in CAPABILITIES:
        return False
    return bool(normalize_policy(policy).get(capability, False))
