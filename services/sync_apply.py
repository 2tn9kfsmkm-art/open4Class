"""把「服务器当天最小展示快照」应用到 open4Class 本地数据（独立模块）。

尚未接入 main_v2 / 教室端界面。接入时由上层在同步模式下调用，职责边界：
- 快照→本地数据结构的转换是纯函数，可单测；
- SQLite 写入走 ``SqliteRepository.apply_display_snapshot``（单事务）；
- 设置只合并云端班级字段，保留 apps / 更新设置 / cloud_server / today_weekday 等本机字段。
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import date, datetime

from core.models import MessageEntry, OndutyEntry
from services.backend_sync import DisplaySnapshot

CLOUD_SETTING_KEYS: tuple[str, ...] = (
    "onduty_jobs",
    "onduty_daily_template",
    "countdowns",
    "theme_color",
    "reminders",
    "reminder_sound",
    "reminders_paused",
)

__all__ = [
    "CLOUD_SETTING_KEYS", "SyncChanges", "snapshot_to_changes",
    "apply_display_snapshot", "merge_cloud_settings", "parse_pb_datetime",
]


@dataclass(frozen=True)
class SyncChanges:
    """已经转换成 open4Class 本地约定的快照数据。"""

    day: date
    weekday: int
    classlist: tuple[tuple[int, str], ...]
    lesson_times: tuple[tuple[str, str], ...]
    onduty: tuple[OndutyEntry, ...]
    messages: tuple[MessageEntry, ...]


def parse_pb_datetime(value: str) -> datetime:
    """把 PocketBase 的 UTC 时间字符串转成本地 naive datetime（供本地 SQLite 存）。"""
    text = str(value or "").strip()
    if not text:
        return datetime.now()
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return datetime.now()
    if moment.tzinfo is not None:
        moment = moment.astimezone().replace(tzinfo=None)
    return moment


def snapshot_to_changes(snapshot: DisplaySnapshot) -> SyncChanges:
    """把 DisplaySnapshot 转为本地约定：onduty.slot_index 1 基 → 0 基。"""
    day = date.fromisoformat(snapshot.date)
    classlist = tuple((int(idx), str(name or "")) for idx, name in snapshot.classlist)
    lesson_times = tuple((str(start), str(end)) for start, end in snapshot.lesson_times)
    onduty = []
    for item in snapshot.onduty:
        slot = int(item.get("slot_index") or 0)
        if slot < 1:
            continue
        onduty.append(OndutyEntry(
            date=day,
            slot=slot - 1,
            student=str(item.get("student_name") or ""),
            job=str(item.get("job") or ""),
        ))
    messages = []
    for item in snapshot.messages:
        created = parse_pb_datetime(str(item.get("created_at") or ""))
        messages.append(MessageEntry(
            id=None,
            title=str(item.get("title") or ""),
            body=str(item.get("body") or ""),
            author=str(item.get("author") or ""),
            created_at=created,
        ))
    return SyncChanges(
        day=day,
        weekday=int(snapshot.weekday),
        classlist=classlist,
        lesson_times=lesson_times,
        onduty=tuple(onduty),
        messages=tuple(messages),
    )


def apply_display_snapshot(repo, snapshot: DisplaySnapshot) -> SyncChanges:
    """把快照写入本地 SQLite（单事务）；返回转换后的变化摘要。"""
    changes = snapshot_to_changes(snapshot)
    repo.apply_display_snapshot(
        changes.day,
        changes.weekday,
        list(changes.classlist),
        list(changes.lesson_times),
        list(changes.onduty),
        list(changes.messages),
    )
    return changes


def merge_cloud_settings(local_settings: dict, snapshot: DisplaySnapshot) -> dict:
    """合并云端班级设置：只覆盖云端字段，保留所有设备本地字段。

    不修改传入的 ``local_settings``，返回一份新 dict；调用方自行落盘。
    """
    result = copy.deepcopy(local_settings) if isinstance(local_settings, dict) else {}
    cloud = snapshot.settings if isinstance(snapshot.settings, dict) else {}
    for key in CLOUD_SETTING_KEYS:
        if key in cloud:
            result[key] = copy.deepcopy(cloud[key])
    info = snapshot.class_info if isinstance(snapshot.class_info, dict) else {}
    if "short_name" in info:
        result["class_short_name"] = str(info.get("short_name") or "")
    if "name" in info:
        result["class_full_name"] = str(info.get("name") or "")
    if "school" in info:
        result["school_name"] = str(info.get("school") or "")
    return result
