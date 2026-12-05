"""ondutySpawn.py 的值日表生成测试。

覆盖 HANDOFF.md §8.3 中列出的关键用例：空名单/空职务/负数参数、
offset/stride 边界、shuffle + seed 可复现、skip_names 过滤、
分组模式空组过滤、compute_stats 对空单元格与含空格姓名的处理。
"""

from datetime import datetime

import pytest
from pandas import DataFrame

from ondutySpawn import (
    build_onduty_df,
    build_onduty_df_from_groups,
    compute_stats,
    next_workday,
    planned_dates,
    read_groups_from_df,
    split_groups,
    week_chunks,
    weekday_label,
)

MONDAY = datetime(2026, 10, 26)          # 周一
WEDNESDAY = datetime(2026, 10, 28)       # 周三
SATURDAY = datetime(2026, 10, 31)        # 周六
NAMES = ["甲", "乙", "丙", "丁", "戊"]
JOBS = ["扫", "擦"]


def all_cells(df):
    return [c for col in df.columns for c in df[col] if c]


class TestValidation:
    def test_empty_names_raises(self):
        with pytest.raises(ValueError):
            build_onduty_df(MONDAY, weeks=1, daily=2, names=[], jobs=JOBS)

    def test_empty_jobs_raises(self):
        with pytest.raises(ValueError):
            build_onduty_df(MONDAY, weeks=1, daily=2, names=NAMES, jobs=[])

    def test_non_positive_daily_raises(self):
        with pytest.raises(ValueError):
            build_onduty_df(MONDAY, weeks=1, daily=0, names=NAMES, jobs=JOBS)

    def test_non_positive_weeks_raises(self):
        with pytest.raises(ValueError):
            build_onduty_df(MONDAY, weeks=0, daily=2, names=NAMES, jobs=JOBS)

    def test_skipping_everyone_raises(self):
        with pytest.raises(ValueError):
            build_onduty_df(
                MONDAY, weeks=1, daily=2, names=NAMES, jobs=JOBS,
                skip_names=NAMES,
            )


class TestShapeAndFormat:
    def test_weekdays_only(self):
        df = build_onduty_df(MONDAY, weeks=2, daily=2, names=NAMES, jobs=JOBS)
        assert df.shape[1] == 10
        assert all(datetime.strptime(c, "%Y-%m-%d").weekday() < 5 for c in df.columns)

    def test_including_weekend(self):
        df = build_onduty_df(
            MONDAY, weeks=1, daily=2, names=NAMES, jobs=JOBS, skip_weekend=False,
        )
        assert df.shape[1] == 7

    def test_first_column_is_start_date(self):
        df = build_onduty_df(MONDAY, weeks=1, daily=2, names=NAMES, jobs=JOBS)
        assert df.columns[0] == "2026-10-26"

    def test_cell_format_is_name_space_job(self):
        df = build_onduty_df(MONDAY, weeks=1, daily=2, names=NAMES, jobs=JOBS)
        name, job = df.iloc[0, 0].rsplit(None, 1)
        assert name in NAMES
        assert job in JOBS

    def test_daily_decides_row_count(self):
        df = build_onduty_df(MONDAY, weeks=1, daily=3, names=NAMES, jobs=JOBS)
        assert df.shape[0] == 3

    def test_jobs_cycle_when_daily_exceeds_jobs(self):
        df = build_onduty_df(MONDAY, weeks=1, daily=3, names=NAMES, jobs=JOBS)
        jobs = [df.iloc[i, 0].rsplit(None, 1)[1] for i in range(3)]
        assert jobs == ["扫", "擦", "扫"]


class TestRotation:
    def test_offset_starts_from_given_index(self):
        df = build_onduty_df(
            MONDAY, weeks=1, daily=1, names=NAMES, jobs=JOBS, offset=2,
        )
        assert df.iloc[0, 0].startswith("丙 ")

    def test_stride_skips_people(self):
        df = build_onduty_df(
            MONDAY, weeks=1, daily=1, names=NAMES, jobs=JOBS, stride=2,
        )
        picked = [df.iloc[0, i].rsplit(None, 1)[0] for i in range(df.shape[1])]
        assert picked[:3] == ["甲", "丙", "戊"]

    def test_skip_names_are_excluded(self):
        df = build_onduty_df(
            MONDAY, weeks=2, daily=2, names=NAMES, jobs=JOBS, skip_names=["乙"],
        )
        assert all(not c.startswith("乙 ") for c in all_cells(df))

    def test_everyone_appears_over_enough_days(self):
        df = build_onduty_df(MONDAY, weeks=2, daily=2, names=NAMES, jobs=JOBS)
        seen = {c.rsplit(None, 1)[0] for c in all_cells(df)}
        assert seen == set(NAMES)

    def test_shuffle_with_same_seed_is_reproducible(self):
        a = build_onduty_df(
            MONDAY, weeks=2, daily=2, names=NAMES, jobs=JOBS,
            shuffle=True, seed=42,
        )
        b = build_onduty_df(
            MONDAY, weeks=2, daily=2, names=NAMES, jobs=JOBS,
            shuffle=True, seed=42,
        )
        assert a.equals(b)


class TestGroups:
    GROUPS = {"一组": ["甲", "乙"], "二组": ["丙", "丁"]}

    def test_empty_groups_raises(self):
        with pytest.raises(ValueError):
            build_onduty_df_from_groups(MONDAY, weeks=1, groups={}, jobs=JOBS)

    def test_empty_jobs_raises(self):
        with pytest.raises(ValueError):
            build_onduty_df_from_groups(MONDAY, weeks=1, groups=self.GROUPS, jobs=[])

    def test_non_positive_weeks_raises(self):
        with pytest.raises(ValueError):
            build_onduty_df_from_groups(MONDAY, weeks=0, groups=self.GROUPS, jobs=JOBS)

    def test_groups_rotate_by_day(self):
        df = build_onduty_df_from_groups(
            MONDAY, weeks=1, groups=self.GROUPS, jobs=JOBS,
        )
        first_of_day = [df.iloc[0, i].rsplit(None, 1)[0] for i in range(df.shape[1])]
        assert first_of_day == ["甲", "丙", "甲", "丙", "甲"]

    def test_offset_rotates_starting_group(self):
        df = build_onduty_df_from_groups(
            MONDAY, weeks=1, groups=self.GROUPS, jobs=JOBS, offset=1,
        )
        assert df.iloc[0, 0].startswith("丙 ")

    def test_uneven_groups_are_padded_with_empty_cells(self):
        groups = {"大组": ["甲", "乙", "丙"], "小组": ["丁"]}
        df = build_onduty_df_from_groups(MONDAY, weeks=1, groups=groups, jobs=JOBS)
        assert df.shape[0] == 3
        assert df.iloc[1, 1] == ""      # 第二天的组只有一个人

    def test_group_emptied_by_skip_is_dropped(self):
        df = build_onduty_df_from_groups(
            MONDAY, weeks=1, groups=self.GROUPS, jobs=JOBS, skip_names=["丙", "丁"],
        )
        assert all(c.startswith("甲 ") or c.startswith("乙 ") for c in all_cells(df))


class TestComputeStats:
    def test_counts_and_day_number(self):
        df = DataFrame({
            "2026-10-26": ["甲 扫", "乙 擦"],
            "2026-10-27": ["甲 擦", "丙 扫"],
        })
        counter, n_days = compute_stats(df)
        assert n_days == 2
        assert counter["甲"] == 2
        assert counter["乙"] == 1

    def test_empty_cells_are_skipped(self):
        df = DataFrame({"d": ["甲 扫", "", None]})
        counter, _ = compute_stats(df)
        assert dict(counter) == {"甲": 1}

    def test_name_with_inner_spaces_is_kept(self):
        df = DataFrame({"d": ["曾   域 扫"]})
        counter, _ = compute_stats(df)
        assert dict(counter) == {"曾   域": 1}

    def test_cell_without_job_counts_whole_string(self):
        df = DataFrame({"d": ["甲"]})
        counter, _ = compute_stats(df)
        assert dict(counter) == {"甲": 1}


class TestSplitGroups:
    def test_even_distribution(self):
        groups = split_groups(["A", "B", "C", "D"], 2)
        assert groups == {"第1组": ["A", "C"], "第2组": ["B", "D"]}

    def test_remainder_goes_to_earlier_groups(self):
        groups = split_groups(["A", "B", "C", "D", "E"], 2)
        assert groups["第1组"] == ["A", "C", "E"]
        assert groups["第2组"] == ["B", "D"]

    def test_empty_names_returns_empty(self):
        assert split_groups([], 3) == {}

    def test_count_below_one_is_treated_as_one(self):
        assert list(split_groups(["A"], 0)) == ["第1组"]

    def test_blank_and_padded_names_are_cleaned(self):
        assert split_groups(["  A ", "", "B"], 1)["第1组"] == ["A", "B"]


class TestReadGroupsFromDf:
    def test_columns_become_groups(self):
        df = DataFrame({"第一组": ["甲", "乙"], "第二组": ["丙", "丁"]})
        assert read_groups_from_df(df) == {
            "第一组": ["甲", "乙"], "第二组": ["丙", "丁"]}

    def test_empty_cells_are_skipped(self):
        df = DataFrame({"组1": ["甲", None], "组2": ["丙", ""]})
        groups = read_groups_from_df(df)
        assert groups["组1"] == ["甲"]
        assert groups["组2"] == ["丙"]

    def test_unnamed_column_gets_default_name(self):
        df = DataFrame({"Unnamed: 0": ["甲"], "第二组": ["乙"]})
        groups = read_groups_from_df(df)
        assert "第1组" in groups
        assert "第二组" in groups

    def test_all_empty_raises(self):
        with pytest.raises(ValueError):
            read_groups_from_df(DataFrame({"a": [None, None]}))

    def test_no_columns_raises(self):
        with pytest.raises(ValueError):
            read_groups_from_df(DataFrame())


class TestNonMondayStart:
    """起始日期可以是任意工作日，不限于周一（只跳过周末）。"""

    def test_starts_on_given_weekday(self):
        df = build_onduty_df(WEDNESDAY, weeks=1, daily=2, names=NAMES, jobs=JOBS)
        assert df.columns[0] == "2026-10-28"          # 周三，没有被挪到周一
        assert [datetime.strptime(c, "%Y-%m-%d").weekday() for c in df.columns] == [
            2, 3, 4, 0, 1]                            # 周三起连续 5 个工作日

    def test_two_weeks_from_wednesday_span_ten_workdays(self):
        df = build_onduty_df(WEDNESDAY, weeks=2, daily=2, names=NAMES, jobs=JOBS)
        assert df.shape[1] == 10
        assert df.columns[0] == "2026-10-28"
        assert df.columns[-1] == "2026-11-10"         # 周二
        # 中间没有周末
        assert all(datetime.strptime(c, "%Y-%m-%d").weekday() < 5 for c in df.columns)

    def test_weekend_start_rolls_to_monday(self):
        df = build_onduty_df(SATURDAY, weeks=1, daily=2, names=NAMES, jobs=JOBS)
        assert df.columns[0] == "2026-11-02"          # 周六 → 下周一

    def test_weekend_kept_when_not_skipping(self):
        df = build_onduty_df(
            SATURDAY, weeks=1, daily=2, names=NAMES, jobs=JOBS, skip_weekend=False)
        assert df.columns[0] == "2026-10-31"          # 不跳过就照原样排

    def test_group_mode_also_accepts_midweek(self):
        groups = {"第一组": ["甲", "乙"], "第二组": ["丙", "丁"]}
        df = build_onduty_df_from_groups(
            WEDNESDAY, weeks=1, groups=groups, jobs=JOBS)
        assert df.columns[0] == "2026-10-28"
        assert df.shape[1] == 5

    def test_planned_dates_matches_generated_columns(self):
        df = build_onduty_df(WEDNESDAY, weeks=3, daily=1, names=NAMES, jobs=JOBS)
        dates = planned_dates(WEDNESDAY, 3, True)
        assert [d.strftime("%Y-%m-%d") for d in dates] == list(df.columns)


class TestNextWorkday:
    def test_weekday_is_unchanged(self):
        assert next_workday(WEDNESDAY) == WEDNESDAY

    def test_saturday_rolls_to_monday(self):
        assert next_workday(SATURDAY).strftime("%Y-%m-%d") == "2026-11-02"

    def test_sunday_rolls_to_monday(self):
        sunday = datetime(2026, 11, 1)
        assert next_workday(sunday).strftime("%Y-%m-%d") == "2026-11-02"

    def test_friday_stays(self):
        friday = datetime(2026, 10, 30)
        assert next_workday(friday) == friday


class TestWeekChunks:
    def test_monday_start_gives_full_weeks(self):
        dates = planned_dates(MONDAY, 2, True)
        chunks = week_chunks(dates)
        assert len(chunks) == 2
        assert [len(c) for _, c in chunks] == [5, 5]

    def test_wednesday_start_gives_partial_first_week(self):
        dates = planned_dates(WEDNESDAY, 2, True)
        chunks = week_chunks(dates)
        assert [len(c) for _, c in chunks] == [3, 5, 2]
        # 第一块的周一应是 10-26，但只含 28/29/30
        assert chunks[0][0].strftime("%Y-%m-%d") == "2026-10-26"
        assert [d.strftime("%m-%d") for d in chunks[0][1]] == ["10-28", "10-29", "10-30"]

    def test_weekend_included_still_groups_by_week(self):
        dates = planned_dates(SATURDAY, 2, False)
        chunks = week_chunks(dates)
        assert [len(c) for _, c in chunks] == [2, 7, 5]

    def test_empty_input(self):
        assert week_chunks([]) == []


class TestWeekdayLabel:
    def test_labels(self):
        assert weekday_label(MONDAY) == "周一"
        assert weekday_label(WEDNESDAY) == "周三"
        assert weekday_label(SATURDAY) == "周六"
