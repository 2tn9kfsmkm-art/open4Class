"""Store 接口：SQLite 实现的行为与形状。

（CSV 实现已随"去掉 CSV 依赖"删除，这里只验 SQLite。）
"""

from datetime import date, timedelta

import pytest
from pandas import DataFrame

from data.sqlite_store import SqliteStore
from data.store import APPS_COLUMNS, ONDUTY_PLACEHOLDER

WEEKDAYS = ["周一", "周二", "周三", "周四", "周五"]


@pytest.fixture
def store(tmp_dir):
    s = SqliteStore(str(tmp_dir / "classmanager.db"))
    yield s
    s.close()


class TestNames:
    def test_roundtrip(self, store):
        store.save_names(DataFrame({"name": ["张三", "李四"]}))
        assert store.load_names()["name"].tolist() == ["张三", "李四"]

    def test_empty_state_is_readable(self, store):
        assert len(store.load_names()) == 0


class TestCourses:
    def test_roundtrip(self, store):
        store.save_courses(DataFrame({"课程": ["语文", "数学"]}))
        assert store.load_courses()["课程"].tolist() == ["语文", "数学"]


class TestClasslist:
    def test_roundtrip(self, store):
        df = DataFrame([["语文", "数学", "", "", ""],
                        ["英语", "", "", "", ""]], columns=WEEKDAYS)
        store.save_classlist(df)
        loaded = store.load_classlist()
        assert list(loaded.columns) == WEEKDAYS
        assert loaded.iloc[0, 0] == "语文"
        assert loaded.iloc[1, 0] == "英语"

    def test_for_date_uses_template(self, store):
        store.save_classlist(DataFrame([["语文", "", "", "", ""]], columns=WEEKDAYS))
        assert store.load_classlist_for_date(date(2026, 11, 2)) == ["语文"]  # 周一

    def test_override_wins(self, store):
        store.save_classlist(DataFrame([["语文", "", "", "", ""]], columns=WEEKDAYS))
        store.save_classlist_override(date(2026, 11, 2), ["体育", "自习"])
        assert store.load_classlist_for_date(date(2026, 11, 2)) == ["体育", "自习"]

    def test_has_override(self, store):
        day = date(2026, 11, 2)
        assert store.has_classlist_override(day) is False
        store.save_classlist_override(day, ["体育"])
        assert store.has_classlist_override(day) is True
        store.delete_classlist_override(day)
        assert store.has_classlist_override(day) is False


class TestLessonTimeOverrides:
    """按日期的临时作息：只影响当天，周模板 lesson_times 不被改写。"""

    DAY = date(2026, 11, 2)

    def test_roundtrip(self, store):
        slots = [("08:00", "08:40"), ("08:50", "09:30")]
        store.save_lesson_time_overrides(self.DAY, slots)
        assert store.load_lesson_time_overrides(self.DAY) == slots
        assert store.has_lesson_time_override(self.DAY) is True

    def test_empty_save_deletes_override(self, store):
        store.save_lesson_time_overrides(self.DAY, [("07:00", "07:40")])
        store.save_lesson_time_overrides(self.DAY, [])
        assert store.load_lesson_time_overrides(self.DAY) == []
        assert store.has_lesson_time_override(self.DAY) is False

    def test_delete_override(self, store):
        store.save_lesson_time_overrides(self.DAY, [("07:00", "07:40")])
        store.delete_lesson_time_overrides(self.DAY)
        assert store.load_lesson_time_overrides(self.DAY) == []

    def test_only_that_date_changes(self, store):
        other = date(2026, 11, 3)
        store.save_lesson_time_overrides(self.DAY, [("07:00", "07:40")])
        store.save_lesson_time_overrides(other, [("08:00", "08:40")])
        store.save_lesson_time_overrides(self.DAY, [("09:00", "09:40")])
        assert store.load_lesson_time_overrides(self.DAY) == [("09:00", "09:40")]
        assert store.load_lesson_time_overrides(other) == [("08:00", "08:40")]

    def test_weekly_template_untouched(self, store):
        weekly = {1: [("07:40", "08:20")], 3: [("13:00", "13:40")]}
        store.save_lesson_times(weekly)
        store.save_lesson_time_overrides(self.DAY, [("09:00", "09:40")])

        assert store.load_lesson_times() == weekly
        assert store.load_lesson_time_overrides(self.DAY) == [("09:00", "09:40")]



class TestOnduty:
    def test_roundtrip(self, store):
        df = DataFrame({
            "2026-11-02": ["张三 扫", "李四 擦"],
            "2026-11-03": ["王五 扫", ""],
        })
        store.save_onduty(df)
        loaded = store.load_onduty()
        assert list(loaded.columns) == ["2026-11-02", "2026-11-03"]
        assert loaded.iloc[0, 0] == "张三 扫"

    def test_name_with_inner_spaces(self, store):
        store.save_onduty(DataFrame({"2026-11-02": ["曾   域 扫"]}))
        assert store.load_onduty().iloc[0, 0] == "曾   域 扫"

    def test_job_with_space_splits_by_vocabulary(self, store):
        """职务里带空格时，靠职务词表切分，不能按最后一个空格切。"""
        store.save_onduty(
            DataFrame({"2026-11-02": ["张三 擦 黑板"]}),
            jobs=["扫", "擦 黑板"], names=["张三", "李四"])
        entry = store._repo.list_onduty()[0]      # noqa: SLF001 - 断言结构化字段
        assert (entry.student, entry.job) == ("张三", "擦 黑板")

    def test_missing_job_keeps_full_name(self, store):
        """只有姓名（没有职务）时，姓名里的空格不能被当成分隔符。"""
        store.save_onduty(
            DataFrame({"2026-11-02": ["曾 域"]}),
            jobs=["扫"], names=["曾 域", "张三"])
        entry = store._repo.list_onduty()[0]      # noqa: SLF001
        assert (entry.student, entry.job) == ("曾 域", "")

    def test_empty(self, store):
        assert len(store.load_onduty()) == 0


class TestOndutyDynamicRows:
    """6 人/天时不能再被截断成 5 行；行数由库里最大位置数决定。"""

    def test_six_row_roundtrip(self, store):
        df = DataFrame({
            "2026-11-02": [f"学生{i} 扫" for i in range(6)],
            "2026-11-03": [f"甲{i} 擦" for i in range(6)],
        })
        store.save_onduty(df)
        loaded = store.load_onduty()
        assert loaded.shape == (6, 2)
        assert loaded["2026-11-02"].tolist() == df["2026-11-02"].tolist()
        assert loaded["2026-11-03"].tolist() == df["2026-11-03"].tolist()
        assert sorted({e.slot for e in store._repo.list_onduty()}) == list(range(6))

    def test_mixed_row_counts_pad_short_columns(self, store):
        six = [f"学生{i} 扫" for i in range(6)]
        store.save_onduty(DataFrame({
            "2026-11-02": six,
            "2026-11-03": ["甲 扫", "乙 擦", "", "", "", ""],
        }))
        loaded = store.load_onduty()
        assert loaded.shape == (6, 2)
        assert loaded["2026-11-02"].tolist() == six
        assert loaded["2026-11-03"].tolist() == ["甲 扫", "乙 擦", "", "", "", ""]

    def test_save_for_date_only_replaces_that_day(self, store):
        d1, d2 = "2026-11-02", "2026-11-03"
        store.save_onduty(DataFrame({
            d1: ["甲 扫", "乙 擦", "丙 排"],
            d2: ["丁 扫", "戊 擦", ""],
        }))
        before = store.load_onduty()
        assert list(before.columns) == [d1, d2]

        store.save_onduty_for_date(date(2026, 11, 2), DataFrame({
            d1: ["A 扫", "B 擦", "C 排", "D 理", "E 扫", "F 擦"],
        }))
        after = store.load_onduty()

        # 当天变成了 6 行；其他日期逐格保持原值，短列末尾补空
        assert list(after.columns) == [d1, d2]
        assert after[d1].tolist() == ["A 扫", "B 擦", "C 排", "D 理", "E 扫", "F 擦"]
        assert after[d2].tolist() == ["丁 扫", "戊 擦", "", "", "", ""]
        for row in range(before.shape[0]):
            assert after[d2].iloc[row] == before[d2].iloc[row]

    def test_save_for_date_clears_day_and_ignores_placeholder(self, store):
        store.save_onduty(DataFrame({"2026-11-02": ["甲 扫"]}))
        store.save_onduty_for_date(date(2026, 11, 2), DataFrame({
            "2026-11-02": [ONDUTY_PLACEHOLDER, "", ""],
        }))
        # 占位不是数据：当天被清空，也没有把 "暂无值日信息" 写进库
        assert store.load_onduty().empty
        assert store._repo.list_onduty() == []

    def test_save_onduty_ignores_placeholder(self, store):
        store.save_onduty(DataFrame({
            "2026-11-02": [ONDUTY_PLACEHOLDER, "甲 扫"],
        }))
        entries = store._repo.list_onduty()
        assert [(e.slot, e.student) for e in entries] == [(1, "甲")]


class TestLoadingPlaceholder:
    """主页加载：缺今天列时只插占位显示，不丢未来数据、不写占位进库。"""

    @staticmethod
    def _make_chain(store, monkeypatch):
        import services.loading as loading

        monkeypatch.setattr(loading, "shared_store", lambda: store)
        chain = loading.onduty_chain()
        chain.load()
        return chain

    def test_missing_today_keeps_existing_row_count(self, store, monkeypatch):
        from config import str_date, today

        future = (today + timedelta(days=2)).strftime("%Y-%m-%d")
        store.save_onduty(DataFrame({future: ["甲 扫", "乙 擦", "丙 排"]}))

        chain = self._make_chain(store, monkeypatch)
        assert chain.onduty_model._df.shape == (3, 1)
        chain.process()

        df = chain.onduty_model._df
        assert df.shape[0] == 3
        assert df[str_date].tolist() == [ONDUTY_PLACEHOLDER, "", ""]
        assert df[future].tolist() == ["甲 扫", "乙 擦", "丙 排"]

        # 占位没有落库：库里仍然只有未来那天，数据逐格不变
        loaded = store.load_onduty()
        assert list(loaded.columns) == [future]
        assert loaded[future].tolist() == ["甲 扫", "乙 擦", "丙 排"]
        assert not any(e.student == ONDUTY_PLACEHOLDER
                       for e in store._repo.list_onduty())

    def test_empty_table_uses_five_placeholder_rows(self, store, monkeypatch):
        from config import str_date

        chain = self._make_chain(store, monkeypatch)
        chain.process()

        df = chain.onduty_model._df
        assert df.shape == (5, 1)
        assert df[str_date].tolist() == [ONDUTY_PLACEHOLDER, "", "", "", ""]
        assert store.load_onduty().empty


class TestApps:
    def test_roundtrip(self, store):
        store.save_apps(DataFrame([("浏览器", "C:/x.exe")], columns=APPS_COLUMNS))
        loaded = store.load_apps()
        assert loaded.iloc[0, 0] == "浏览器"
        assert loaded.iloc[0, 1] == "C:/x.exe"
