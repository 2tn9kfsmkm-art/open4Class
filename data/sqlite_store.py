"""Store 的 SQLite 实现：把 Repository 的对象模型转回界面需要的 DataFrame。

转换规则与 CSV 完全对齐，这样切换存储时上层代码零改动：
- 课表：列 = 周一~周五，行 = 节次
- 值日：列 = 日期，行 = 位置（行数 = 所有日期里的最大位置数，不再固定 5）
- 应用：列 = 软件链接 / path
"""

import os
from datetime import date, datetime

from pandas import DataFrame

from config import CLASS_WEEKDAYS, DB_PATH
from core.models import AppEntry, MessageEntry, OndutyEntry
from core.onduty_cell import format_cell, split_cell
from data.sqlite_repo import SqliteRepository
from data.store import APPS_COLUMNS, ONDUTY_PLACEHOLDER, Store

DB_FILENAME = 'classmanager.db'


def default_db_path() -> str:
    return DB_PATH


class SqliteStore(Store):
    """基于 SqliteRepository 的实现。"""

    def __init__(self, path: str | None = None, repo: SqliteRepository | None = None):
        if repo is not None:
            self._repo = repo
            self.path = repo.path
        else:
            self.path = path or default_db_path()
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            self._repo = SqliteRepository(self.path)

    # ---------------- 名单 ----------------
    def load_names(self) -> DataFrame:
        return DataFrame({'name': self._repo.list_students()})

    def save_names(self, df: DataFrame) -> None:
        column = 'name' if 'name' in df.columns else df.columns[0]
        names = [str(v).strip() for v in df[column].tolist() if str(v).strip()]
        self._repo.replace_students(names)

    # ---------------- 课程单 ----------------
    def load_courses(self) -> DataFrame:
        return DataFrame({'课程': self._repo.list_courses()})

    def save_courses(self, df: DataFrame) -> None:
        names = [str(v).strip() for v in df.iloc[:, 0].tolist() if str(v).strip()]
        self._repo.replace_courses(names)

    # ---------------- 课表 ----------------
    def load_classlist(self) -> DataFrame:
        template = self._repo.get_classlist_template()
        if not template:
            return DataFrame(columns=CLASS_WEEKDAYS)
        lessons = max(lesson for _, lesson in template)
        rows = []
        for lesson in range(1, lessons + 1):
            rows.append([template.get((weekday, lesson), '')
                         for weekday in range(1, 6)])
        return DataFrame(rows, columns=CLASS_WEEKDAYS)

    def save_classlist(self, df: DataFrame) -> None:
        rows = []
        for weekday in range(1, 6):
            if weekday - 1 >= df.shape[1]:
                continue
            for lesson, value in enumerate(df.iloc[:, weekday - 1].tolist(), start=1):
                text = '' if value is None or str(value) == 'nan' else str(value).strip()
                if text:
                    rows.append((weekday, lesson, text))
        self._repo.save_classlist_template(rows)

    def load_classlist_for_date(self, d: date) -> list[str]:
        return self._repo.get_classlist_for_date(d)

    def save_classlist_override(self, d: date, courses: list[str]) -> None:
        self._repo.save_classlist_override(
            d, ['' if c is None else str(c) for c in courses])

    def delete_classlist_override(self, d: date) -> None:
        self._repo.delete_classlist_override(d)

    def has_classlist_override(self, d: date) -> bool:
        return self._repo.has_classlist_override(d)

    # ---------------- 作息 ----------------
    def load_lesson_times(self):
        return self._repo.list_lesson_times()

    def save_lesson_times(self, mapping):
        self._repo.replace_lesson_times(mapping)

    def load_lesson_time_overrides(self, d: date) -> list[tuple[str, str]]:
        return self._repo.get_lesson_time_overrides(d)

    def save_lesson_time_overrides(self, d: date, slots) -> None:
        self._repo.save_lesson_time_overrides(d, slots)

    def delete_lesson_time_overrides(self, d: date) -> None:
        self._repo.delete_lesson_time_overrides(d)

    def has_lesson_time_override(self, d: date) -> bool:
        return self._repo.has_lesson_time_override(d)

    # ---------------- 值日 ----------------
    def load_onduty(self) -> DataFrame:
        entries = self._repo.list_onduty()
        if not entries:
            return DataFrame()
        days = sorted({e.date for e in entries})
        # 行数按所有日期里的最大位置数动态计算：某天 6 人就显示 6 行，
        # 人数少的日期末尾补空串（DataFrame 必须等长）。
        n_rows = max(e.slot for e in entries) + 1
        by_day = {}
        for entry in entries:
            by_day.setdefault(entry.date, {})[entry.slot] = entry
        columns = {}
        for day in days:
            column = []
            for slot in range(n_rows):
                entry = by_day[day].get(slot)
                column.append(
                    format_cell(entry.student, entry.job) if entry else '')
            columns[day.isoformat()] = column
        return DataFrame(columns)

    def _onduty_vocab(self, jobs, names):
        """职务词表 / 名单：调用方没给就自己去 settings 和库里取。

        store 层不该依赖界面，但值日单元格的解析**需要**职务词表才切得准
        （"擦 黑板" 这种职务里带空格的），所以在方法内惰性读取，失败就退回
        纯空白切分。
        """
        if jobs is None:
            jobs = []
            try:
                from config import load_user_settings
                cfg = load_user_settings()
                jobs = list(cfg.get('onduty_jobs') or [])
                jobs += list(cfg.get('onduty_daily_template') or [])
            except Exception:                   # noqa: BLE001
                jobs = []
        if names is None:
            try:
                names = self.load_names()['name'].tolist()
            except Exception:                   # noqa: BLE001
                names = []
        return jobs, names

    def save_onduty(self, df: DataFrame, *, jobs=None, names=None) -> None:
        jobs, names = self._onduty_vocab(jobs, names)
        entries = []
        for column in df.columns:
            try:
                day = date.fromisoformat(str(column).strip())
            except ValueError:
                continue
            for slot, cell in enumerate(df[column].tolist()):
                entry = self._parse_cell(day, slot, cell, jobs, names)
                if entry is not None:
                    entries.append(entry)
        self._repo.replace_onduty(entries)

    def _parse_cell(self, day: date, slot: int, cell,
                    jobs, names) -> OndutyEntry | None:
        """解析一格 ``"{姓名} {职务}"``；空行与占位文本返回 None。

        统一走 ``core.onduty_cell.split_cell``，规则只有这一份。
        """
        text = '' if cell is None or str(cell) == 'nan' else str(cell).strip()
        if not text or text == ONDUTY_PLACEHOLDER:
            return None
        name, job = split_cell(text, jobs=jobs, names=names)
        if not name and not job:
            return None
        return OndutyEntry(day, slot, name, job)

    def save_onduty_for_date(self, d: date, df: DataFrame,
                             jobs=None, names=None) -> None:
        """只保存某一天的这一列，不碰其他日期。

        比整体 ``save_onduty`` 更安全：主页双击值日只改当天，不能因为
        编辑窗口里只有一天的数据就把未来整张表覆盖掉。
        """
        jobs, names = self._onduty_vocab(jobs, names)
        entries = []
        column = self._pick_date_column(df, d)
        if column is not None:
            for slot, cell in enumerate(df[column].tolist()):
                entry = self._parse_cell(d, slot, cell, jobs, names)
                if entry is not None:
                    entries.append(entry)
        self._repo.replace_onduty_for_date(d, entries)

    @staticmethod
    def _pick_date_column(df: DataFrame, d: date):
        """找当天那一列；找不到就退回唯一/第一列（编辑器只加载一天）。"""
        if df.shape[1] == 0:
            return None
        target = d.isoformat()
        for column in df.columns:
            if str(column).strip() == target:
                return column
        return df.columns[0]

    # ---------------- 应用链接 ----------------
    def load_apps(self) -> DataFrame:
        apps = self._repo.list_apps()
        return DataFrame([(a.name, a.path) for a in apps], columns=APPS_COLUMNS)

    def save_apps(self, df: DataFrame) -> None:
        apps = []
        for _, row in df.iterrows():
            name = str(row[APPS_COLUMNS[0]]).strip()
            path = str(row[APPS_COLUMNS[1]]).strip()
            if name and path and path != 'nan':
                apps.append(AppEntry(name, path))
        self._repo.replace_apps(apps)

    # ---------------- 消息 ----------------
    def load_messages(self) -> list[MessageEntry]:
        return self._repo.list_messages()

    def save_message(self, message_id, title: str, body: str, author: str,
                     created_at=None) -> int:
        stamp = created_at or datetime.now()
        if message_id is None:
            return self._repo.add_message(title, body, author, stamp)
        self._repo.update_message(int(message_id), title, body, author, stamp)
        return int(message_id)

    def receive_notice(self, uid, title, body, author, created_at):
        self._repo.receive_notice(uid, title, body, author, created_at)

    def delete_message(self, message_id: int) -> None:
        self._repo.delete_message(message_id)

    # ---------------- 生命周期 ----------------
    def close(self) -> None:
        self._repo.close()
