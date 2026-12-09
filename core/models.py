"""领域数据结构（无 Qt 依赖）。"""

from dataclasses import dataclass
from datetime import date, datetime


@dataclass(frozen=True)
class OndutyEntry:
    """一条值日记录：某天某个位置上的某位学生。"""

    date: date
    slot: int
    student: str
    job: str


@dataclass(frozen=True)
class AppEntry:
    """一个应用链接。"""

    name: str
    path: str


@dataclass(frozen=True)
class MessageEntry:
    """一条班级消息。id 为 None 表示尚未入库。"""

    id: int | None
    title: str
    body: str
    author: str
    created_at: datetime
