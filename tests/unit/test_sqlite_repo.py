"""data/ 层：迁移与 Repository 行为。

全部在临时目录里建库，不碰真实数据。
"""

import sqlite3
from datetime import date

import pytest

import data.migrations.migrate as migrate
from core.models import AppEntry, OndutyEntry
from data.db import connect
from data.migrations.migrate import (
    MigrationError, apply_pending, current_version, pending,
)
from data.sqlite_repo import SqliteRepository


@pytest.fixture
def db_path(tmp_dir):
    return str(tmp_dir / "classmanager.db")


@pytest.fixture
def repo(db_path):
    r = SqliteRepository(db_path)
    yield r
    r.close()


# ------------------------------------------------------------------ 迁移

class TestMigrations:
    def test_fresh_db_is_version_zero(self, db_path):
        conn = connect(db_path)
        try:
            assert current_version(conn) == 0
        finally:
            conn.close()

    def test_apply_brings_to_latest(self, db_path):
        conn = connect(db_path)
        try:
            assert apply_pending(conn) == migrate.MIGRATIONS[-1][0]
        finally:
            conn.close()

    def test_apply_is_idempotent(self, db_path):
        conn = connect(db_path)
        try:
            first = apply_pending(conn)
            second = apply_pending(conn)
            assert first == second
            rows = conn.execute('SELECT COUNT(*) AS n FROM schema_migrations').fetchone()
            assert rows['n'] == len(migrate.MIGRATIONS)
        finally:
            conn.close()

    def test_missing_file_raises(self, db_path, monkeypatch):
        monkeypatch.setattr(
            migrate, 'MIGRATIONS', [(99, 'broken', 'm9999_missing.sql')])
        conn = connect(db_path)
        try:
            with pytest.raises(MigrationError):
                apply_pending(conn)
        finally:
            conn.close()

    def test_bad_sql_rolls_back(self, db_path, tmp_dir, monkeypatch):
        bad = tmp_dir / 'm9999_bad.sql'
        bad.write_text(
            'CREATE TABLE good_one (a INTEGER);\nTHIS IS NOT SQL;\n',
            encoding='utf-8')
        monkeypatch.setattr(
            migrate, 'MIGRATIONS', [(99, 'bad', bad.name)])
        monkeypatch.setattr(migrate, 'HERE', str(tmp_dir))

        conn = connect(db_path)
        try:
            with pytest.raises(MigrationError):
                apply_pending(conn)
            # 事务回滚：坏脚本里的建表不应留下
            tables = {r['name'] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            assert 'good_one' not in tables
        finally:
            conn.close()


# ------------------------------------------------------------------ 学生/课程

class TestStudentsAndCourses:
    def test_students_keep_order(self, repo):
        repo.replace_students(["丙", "甲", "乙"])
        assert repo.list_students() == ["丙", "甲", "乙"]

    def test_replace_students_is_full_replacement(self, repo):
        repo.replace_students(["甲", "乙"])
        repo.replace_students(["丙"])
        assert repo.list_students() == ["丙"]

    def test_courses_roundtrip(self, repo):
        repo.replace_courses(["语文", "数学", "语文"])
        assert repo.list_courses() == ["语文", "数学"]


# ------------------------------------------------------------------ 课表

class TestClasslist:
    def test_template_roundtrip(self, repo):
        repo.save_classlist_template([(1, 1, "语文"), (5, 8, "班会")])
        assert repo.get_classlist_template() == {(1, 1): "语文", (5, 8): "班会"}

    def test_date_falls_back_to_template(self, repo):
        repo.save_classlist_template([(1, 1, "语文"), (1, 2, "数学")])
        # 2026-11-02 是周一
        assert repo.get_classlist_for_date(date(2026, 11, 2)) == ["语文", "数学"]

    def test_override_wins_over_template(self, repo):
        repo.save_classlist_template([(1, 1, "语文"), (1, 2, "数学")])
        repo.save_classlist_override(date(2026, 11, 2), ["体育", "自习"])
        assert repo.get_classlist_for_date(date(2026, 11, 2)) == ["体育", "自习"]

    def test_delete_override_restores_template(self, repo):
        repo.save_classlist_template([(1, 1, "语文")])
        repo.save_classlist_override(date(2026, 11, 2), ["体育"])
        repo.delete_classlist_override(date(2026, 11, 2))
        assert repo.get_classlist_for_date(date(2026, 11, 2)) == ["语文"]

    def test_weekend_has_no_template(self, repo):
        repo.save_classlist_template([(1, 1, "语文")])
        assert repo.get_classlist_for_date(date(2026, 11, 7)) == []   # 周六

    def test_empty_cells_survive(self, repo):
        repo.save_classlist_template([(1, 1, ""), (1, 2, "数学")])
        assert repo.get_classlist_for_date(date(2026, 11, 2)) == ["", "数学"]


# ------------------------------------------------------------------ 作息（周模板 + 当天覆盖）

class TestLessonTimes:
    def test_weekly_roundtrip(self, repo):
        repo.replace_lesson_times({
            1: [("07:40", "08:20"), ("08:30", "09:10")],
            5: [("09:00", "09:40")],
        })
        assert repo.list_lesson_times() == {
            1: [("07:40", "08:20"), ("08:30", "09:10")],
            5: [("09:00", "09:40")],
        }


class TestLessonTimeOverrides:
    """m0005：按日期存临时作息，只影响当天，不写周模板 lesson_times。"""

    def test_migration_creates_table(self, db_path):
        conn = connect(db_path)
        try:
            assert apply_pending(conn) == LATEST_VERSION
            row = conn.execute(
                "SELECT name FROM sqlite_master"
                " WHERE type='table' AND name='lesson_time_overrides'").fetchone()
            assert row is not None
        finally:
            conn.close()

    def test_period_index_must_be_positive(self, db_path):
        conn = connect(db_path)
        try:
            apply_pending(conn)
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO lesson_time_overrides"
                    " (date, period_index, start_time, end_time)"
                    " VALUES ('2026-11-02', 0, '07:00', '07:40')")
        finally:
            conn.close()

    def test_roundtrip_in_period_order(self, repo):
        day = date(2026, 11, 2)
        slots = [("08:00", "08:40"), ("08:50", "09:30"), ("09:40", "10:20")]
        repo.save_lesson_time_overrides(day, slots)
        assert repo.get_lesson_time_overrides(day) == slots
        assert repo.has_lesson_time_override(day) is True

    def test_no_override_returns_empty(self, repo):
        assert repo.get_lesson_time_overrides(date(2026, 11, 2)) == []
        assert repo.has_lesson_time_override(date(2026, 11, 2)) is False

    def test_save_only_touches_that_date(self, repo):
        d1, d2 = date(2026, 11, 2), date(2026, 11, 3)
        repo.save_lesson_time_overrides(d1, [("07:00", "07:40")])
        repo.save_lesson_time_overrides(d2, [("08:00", "08:40")])
        repo.save_lesson_time_overrides(d1, [("09:00", "09:40")])
        assert repo.get_lesson_time_overrides(d1) == [("09:00", "09:40")]
        assert repo.get_lesson_time_overrides(d2) == [("08:00", "08:40")]

    def test_empty_list_deletes_override(self, repo):
        day = date(2026, 11, 2)
        repo.save_lesson_time_overrides(day, [("07:00", "07:40")])
        repo.save_lesson_time_overrides(day, [])
        assert repo.get_lesson_time_overrides(day) == []
        assert repo.has_lesson_time_override(day) is False

    def test_delete_override(self, repo):
        day = date(2026, 11, 2)
        repo.save_lesson_time_overrides(day, [("07:00", "07:40")])
        repo.delete_lesson_time_overrides(day)
        assert repo.get_lesson_time_overrides(day) == []
        assert repo.has_lesson_time_override(day) is False

    def test_weekly_schedule_is_not_touched(self, repo):
        weekly = {1: [("07:40", "08:20"), ("08:30", "09:10")]}
        repo.replace_lesson_times(weekly)
        day = date(2026, 11, 2)
        repo.save_lesson_time_overrides(day, [("10:00", "10:40")])

        assert repo.list_lesson_times() == weekly
        assert repo.get_lesson_time_overrides(day) == [("10:00", "10:40")]

        # 反向：重写周模板也不会清掉当天覆盖
        repo.replace_lesson_times({2: [("07:00", "07:40")]})
        assert repo.get_lesson_time_overrides(day) == [("10:00", "10:40")]
        assert repo.list_lesson_times() == {2: [("07:00", "07:40")]}

    def test_upgrade_from_version_four_keeps_weekly_schedule(
            self, db_path, monkeypatch):
        full = list(migrate.MIGRATIONS)

        monkeypatch.setattr(migrate, "MIGRATIONS", full[:-1])
        conn = connect(db_path)
        try:
            assert apply_pending(conn) == 4
            conn.execute(
                "INSERT INTO lesson_times"
                " (weekday, period_index, start_time, end_time)"
                " VALUES (1, 1, '07:40', '08:20')")
            conn.commit()
        finally:
            conn.close()

        monkeypatch.setattr(migrate, "MIGRATIONS", full)
        repo = SqliteRepository(db_path)
        try:
            assert repo.list_lesson_times() == {1: [("07:40", "08:20")]}
            day = date(2026, 11, 2)
            repo.save_lesson_time_overrides(day, [("09:00", "09:40")])
            assert repo.get_lesson_time_overrides(day) == [("09:00", "09:40")]
            assert repo.list_lesson_times() == {1: [("07:40", "08:20")]}
        finally:
            repo.close()



# ------------------------------------------------------------------ 值日

class TestOnduty:
    def test_entries_roundtrip_in_order(self, repo):
        entries = [
            OndutyEntry(date(2026, 11, 3), 1, "李四", "擦"),
            OndutyEntry(date(2026, 11, 2), 0, "张三", "扫"),
        ]
        repo.replace_onduty(entries)
        assert [e.student for e in repo.list_onduty()] == ["张三", "李四"]

    def test_for_date_filters(self, repo):
        repo.replace_onduty([
            OndutyEntry(date(2026, 11, 2), 0, "张三", "扫"),
            OndutyEntry(date(2026, 11, 3), 0, "李四", "扫"),
        ])
        assert [e.student for e in repo.get_onduty_for_date(date(2026, 11, 2))] == ["张三"]

    def test_prune_returns_deleted_count(self, repo):
        repo.replace_onduty([
            OndutyEntry(date(2026, 11, 1), 0, "甲", "扫"),
            OndutyEntry(date(2026, 11, 2), 0, "乙", "扫"),
            OndutyEntry(date(2026, 11, 3), 0, "丙", "扫"),
        ])
        assert repo.prune_onduty_before(date(2026, 11, 3)) == 2
        assert len(repo.list_onduty()) == 1

    def test_students_with_inner_spaces_are_stored_verbatim(self, repo):
        repo.replace_onduty([OndutyEntry(date(2026, 11, 2), 0, "曾   域", "扫")])
        assert repo.get_onduty_for_date(date(2026, 11, 2))[0].student == "曾   域"


# ------------------------------------------------------------------ 值日：动态行数

# 版本号 3 已被外部功能（messages）占用，所以 onduty 迁移是 4；
# 临时作息覆盖是 5。
LATEST_VERSION = 5


class TestOndutyDynamicSlots:
    """m0004 起每天不再限制 5 个位置；replace_onduty_for_date 只换一天。"""

    def test_fresh_db_latest_version(self, db_path):
        conn = connect(db_path)
        try:
            assert apply_pending(conn) == LATEST_VERSION
            assert current_version(conn) == LATEST_VERSION
        finally:
            conn.close()

    def test_slots_beyond_four_roundtrip(self, repo):
        day = date(2026, 11, 2)
        entries = [OndutyEntry(day, slot, f"学生{slot}", "扫") for slot in range(7)]
        repo.replace_onduty(entries)
        got = repo.get_onduty_for_date(day)
        assert [e.slot for e in got] == list(range(7))
        assert [e.student for e in got] == [f"学生{slot}" for slot in range(7)]

    @pytest.mark.parametrize("applied", [1, 2])
    def test_upgrade_from_old_version_keeps_rows(self, db_path, monkeypatch, applied):
        """v1 / v2 旧库升级到最新版后，原来的 5 行数据一条不丢。"""
        full = list(migrate.MIGRATIONS)
        day = date(2026, 11, 2)

        monkeypatch.setattr(migrate, "MIGRATIONS", full[:applied])
        conn = connect(db_path)
        try:
            assert apply_pending(conn) == applied
            rows = [(day.isoformat(), slot, f"学生{slot}", "扫") for slot in range(5)]
            conn.executemany(
                "INSERT INTO onduty (date, slot_index, student_name, job)"
                " VALUES (?, ?, ?, ?)", rows)
            conn.commit()
        finally:
            conn.close()

        monkeypatch.setattr(migrate, "MIGRATIONS", full)
        conn = connect(db_path)
        try:
            assert apply_pending(conn) == LATEST_VERSION
        finally:
            conn.close()

        repo = SqliteRepository(db_path)
        try:
            got = repo.get_onduty_for_date(day)
            assert [(e.slot, e.student, e.job) for e in got] == [
                (slot, f"学生{slot}", "扫") for slot in range(5)]
            # 升级后的表允许第 6 个位置
            repo.replace_onduty_for_date(
                day, [OndutyEntry(day, 5, "第六人", "理")])
            assert [e.slot for e in repo.get_onduty_for_date(day)] == [5]
        finally:
            repo.close()

    def test_pending_uses_names_not_max_version(self, db_path, monkeypatch):
        """MAX(version)=3 时，编号 2/4 但未应用的迁移仍必须 pending。"""
        full = list(migrate.MIGRATIONS)

        monkeypatch.setattr(migrate, "MIGRATIONS", full[:1])
        conn = connect(db_path)
        try:
            assert apply_pending(conn) == 1
            # 外部功能在中间插入了 version 3
            conn.execute(
                "INSERT INTO schema_migrations (version, name)"
                " VALUES (3, 'messages')")
            conn.commit()
            assert current_version(conn) == 3

            monkeypatch.setattr(migrate, "MIGRATIONS", full)
            assert [m[1] for m in pending(conn)] == [
                "lesson_times", "onduty_unbounded_slots",
                "lesson_time_overrides"]
        finally:
            conn.close()

    def test_external_version_three_does_not_skip_onduty_migration(
            self, db_path, monkeypatch):
        """live DB 实况：外部功能占了 version 3，不能因此跳过我们的 v4。

        pending 必须按 name 判断；只看 MAX(version) 时会认为 v3 已应用、
        把 v4 永久跳过，onduty 仍是 CHECK (slot_index BETWEEN 0 AND 4)。
        """
        full = list(migrate.MIGRATIONS)
        first_two = [m for m in full if m[0] in (1, 2)]

        monkeypatch.setattr(migrate, "MIGRATIONS", first_two)
        conn = connect(db_path)
        try:
            assert apply_pending(conn) == 2
            # 模拟外部功能 messages 占用 version 3
            conn.execute(
                "INSERT INTO schema_migrations (version, name)"
                " VALUES (3, 'messages')")
            conn.execute(
                "CREATE TABLE messages (id INTEGER PRIMARY KEY, text TEXT)")
            conn.execute("INSERT INTO messages (text) VALUES ('外部消息')")
            conn.commit()
            assert current_version(conn) == 3
        finally:
            conn.close()

        monkeypatch.setattr(migrate, "MIGRATIONS", full)
        conn = connect(db_path)
        try:
            # 关键：MAX(version)=3，但我们的迁移 name 还没应用过
            assert [m[1] for m in pending(conn)] == [
                "onduty_unbounded_slots", "lesson_time_overrides"]
            assert apply_pending(conn) == LATEST_VERSION
            assert current_version(conn) == LATEST_VERSION
            assert pending(conn) == []
            # 外部 messages 表与数据不受影响
            assert conn.execute("SELECT text FROM messages").fetchone()["text"] == "外部消息"
        finally:
            conn.close()

        repo = SqliteRepository(db_path)
        try:
            day = date(2026, 11, 2)
            repo.replace_onduty_for_date(
                day, [OndutyEntry(day, slot, f"学生{slot}", "扫")
                      for slot in (0, 5, 6)])
            assert [e.slot for e in repo.get_onduty_for_date(day)] == [0, 5, 6]
        finally:
            repo.close()

    def test_replace_for_date_only_touches_that_day(self, repo):
        d1, d2 = date(2026, 11, 2), date(2026, 11, 3)
        repo.replace_onduty([
            OndutyEntry(d1, 0, "甲", "扫"),
            OndutyEntry(d2, 0, "乙", "擦"),
            OndutyEntry(d2, 1, "丙", "排"),
        ])
        repo.replace_onduty_for_date(
            d1, [OndutyEntry(d1, slot, f"新{slot}", "理") for slot in range(6)])

        assert [(e.slot, e.student, e.job) for e in repo.get_onduty_for_date(d1)] == [
            (slot, f"新{slot}", "理") for slot in range(6)]
        assert [(e.slot, e.student, e.job) for e in repo.get_onduty_for_date(d2)] == [
            (0, "乙", "擦"), (1, "丙", "排")]

        # 清空某天同样只影响当天
        repo.replace_onduty_for_date(d2, [])
        assert repo.get_onduty_for_date(d2) == []
        assert len(repo.get_onduty_for_date(d1)) == 6


# ------------------------------------------------------------------ 应用 / kv

class TestAppsAndKv:
    def test_apps_order(self, repo):
        repo.replace_apps([AppEntry("浏览器", "C:/a.exe"), AppEntry("WPS", "C:/b.exe")])
        assert [a.name for a in repo.list_apps()] == ["浏览器", "WPS"]

    def test_kv_roundtrip_keeps_types(self, repo):
        repo.set_kv("user_settings", {"a": 1, "b": ["x"]})
        assert repo.get_kv("user_settings") == {"a": 1, "b": ["x"]}

    def test_kv_missing_returns_default(self, repo):
        assert repo.get_kv("nope", default="?") == "?"

    def test_kv_overwrite(self, repo):
        repo.set_kv("k", 1)
        repo.set_kv("k", 2)
        assert repo.get_kv("k") == 2
