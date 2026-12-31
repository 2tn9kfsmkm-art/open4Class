"""将 PocketBase 快照转换为展示数据，不写本地班级表，也不依赖 Qt。"""
from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class DisplayMessage:
    id: str
    title: str
    body: str
    author: str
    created_at: datetime


@dataclass(frozen=True)
class SyncChanges:
    classlist: tuple[str, ...]
    lesson_times: tuple[tuple[str, str], ...]
    onduty: tuple[tuple[str, str], ...]
    messages: tuple[DisplayMessage, ...]


def parse_pb_datetime(value: str) -> datetime:
    """保留时区，拒绝无效时间，避免用当前时间冒充通知发布时间。"""
    moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    return moment.astimezone()


def _periods(rows, key, value, empty):
    indexed = {}
    for row in rows:
        i = row[key]
        if type(i) is not int or not 1 <= i <= 50 or i in indexed:
            raise ValueError("节次无效或重复")
        indexed[i] = value(row)
    return tuple(indexed.get(i, empty) for i in range(1, max(indexed, default=0)+1))


def snapshot_to_changes(snapshot: dict) -> SyncChanges:
    """服务端节次从 1 开始。空节保留原位置，云端消息保留字符串 ID。"""
    return SyncChanges(
        classlist=_periods(snapshot["classlist"], "lesson_index", lambda r: r["course_name"], ""),
        lesson_times=_periods(snapshot["lesson_times"], "period_index",
                              lambda r: (r["start_time"], r["end_time"]), ("00:00", "00:00")),
        onduty=tuple((r["student_name"], r["job"]) for r in snapshot["onduty"]),
        messages=tuple(DisplayMessage(m["id"], m["title"], m["body"], m["author"],
                                      parse_pb_datetime(m["created_at"]))
                       for m in snapshot["messages"]),
    )
