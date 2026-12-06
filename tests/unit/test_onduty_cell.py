"""值日单元格的「姓名 + 职务」编解码（方案 A）。

背景：单元格被塞成 "姓名 职务" 的字符串，靠空格分隔，可姓名和职务本身
都可能含空格。这里把规则收敛到 `core.onduty_cell`，用职务词表 + 名单
做锚点，而不是"按最后一个空格切"。
"""

import pytest
from pandas import DataFrame

from core.onduty import collect_cell_problems, compute_stats
from core.onduty_cell import (
    describe_problems,
    format_cell,
    split_cell,
    validate_cell,
)

JOBS = ['扫', '擦', '排', '理', '擦 黑板']
NAMES = ['张三', '李四', '曾   域', '曾 域', '王五']


class TestFormatCell:
    def test_both(self):
        assert format_cell('张三', '扫') == '张三 扫'

    def test_name_only(self):
        assert format_cell('张三', '') == '张三'

    def test_job_only(self):
        assert format_cell('', '扫') == '扫'

    def test_both_empty(self):
        assert format_cell('', '') == ''

    def test_none_is_empty(self):
        assert format_cell(None, None) == ''

    def test_keeps_inner_spaces(self):
        assert format_cell('曾   域', '扫') == '曾   域 扫'

    def test_trims_outer_spaces(self):
        assert format_cell(' 张三 ', ' 扫 ') == '张三 扫'


class TestSplitCell:
    @pytest.mark.parametrize('text, expected', [
        ('', ('', '')),
        ('   ', ('', '')),
        ('张三 扫', ('张三', '扫')),
        ('张三  扫', ('张三', '扫')),                     # 连续空格
        ('张三\u3000扫', ('张三', '扫')),                  # 全角空格
        ('张三\t扫', ('张三', '扫')),                      # 制表符
        ('曾   域 扫', ('曾   域', '扫')),                 # 姓名含空格
        ('曾 域', ('曾 域', '')),                          # 姓名含空格、无职务
        ('曾   域', ('曾   域', '')),                      # 同上，多个空格
        ('王五 擦 黑板', ('王五', '擦 黑板')),               # 职务含空格（词表命中）
        ('扫', ('', '扫')),                                # 只有职务
        ('张三扫', ('张三扫', '')),                        # 没有分隔符，不当切分点
        ('赵六 扫', ('赵六', '扫')),                       # 姓名不在名单 → 退回空白切
        ('王五 扫地', ('王五', '扫地')),                    # 职务不在词表 → 退回空白切
    ])
    def test_cases(self, text, expected):
        assert split_cell(text, jobs=JOBS, names=NAMES) == expected

    def test_without_vocabulary_falls_back_to_whitespace(self):
        """没给词表/名单时保持老行为（这也是旧数据的兼容路径）。"""
        assert split_cell('张三 扫') == ('张三', '扫')
        assert split_cell('曾   域') == ('曾', '域')
        assert split_cell('张三 擦 黑板') == ('张三 擦', '黑板')

    def test_names_only_keeps_spaced_name(self):
        assert split_cell('曾 域', names=NAMES) == ('曾 域', '')

    def test_job_list_is_matched_longest_first(self):
        """'擦 黑板' 比 '擦' 长，应当整体作为职务。"""
        assert split_cell('张三 擦 黑板', jobs=['擦', '擦 黑板'],
                          names=['张三']) == ('张三', '擦 黑板')


class TestRoundTrip:
    @pytest.mark.parametrize('name, job', [
        ('张三', '扫'),
        ('曾   域', '扫'),
        ('张三', '擦 黑板'),
        ('', '扫'),
        ('张三', ''),
        ('', ''),
    ])
    def test_format_then_split(self, name, job):
        text = format_cell(name, job)
        assert split_cell(text, jobs=JOBS, names=NAMES + [name]) == (
            name.strip(), job.strip())


class TestValidateCell:
    def test_clean_cell(self):
        assert validate_cell('张三 扫', jobs=JOBS, names=NAMES) == []

    def test_unknown_name(self):
        problems = validate_cell('赵六 扫', jobs=JOBS, names=NAMES)
        assert problems == [('name', '赵六', '扫')]

    def test_unknown_job(self):
        problems = validate_cell('张三 扫地', jobs=JOBS, names=NAMES)
        assert problems == [('job', '张三', '扫地')]

    def test_empty_cell(self):
        assert validate_cell('', jobs=JOBS, names=NAMES) == []

    def test_describe_problems_is_readable(self):
        message = describe_problems('赵六 扫地', jobs=JOBS, names=NAMES)
        assert '赵六' in message and '扫地' in message

    def test_describe_clean_is_empty_string(self):
        assert describe_problems('张三 扫', jobs=JOBS, names=NAMES) == ''


class TestComputeStatsUsesSameRules:
    def test_counts_spaced_name_and_spaced_job(self):
        df = DataFrame({'2026-11-02': ['曾   域 扫', '张三 擦 黑板']})
        counter, _ = compute_stats(df, jobs=JOBS, names=NAMES)
        assert counter['曾   域'] == 1
        assert counter['张三'] == 1

    def test_without_vocabulary_matches_old_behaviour(self):
        df = DataFrame({'2026-11-02': ['张三 扫']})
        counter, _ = compute_stats(df)
        assert counter['张三'] == 1

    def test_job_only_cell_is_still_visible_in_stats(self):
        """只有职务时姓名解析为空，但统计里不能把它丢掉。"""
        df = DataFrame({'2026-11-02': ['扫']})
        counter, _ = compute_stats(df, jobs=JOBS, names=NAMES)
        assert counter['扫'] == 1


class TestCollectCellProblems:
    def test_lists_suspicious_cells(self):
        df = DataFrame({
            '2026-11-02': ['张三 扫', '赵六 扫'],
            '2026-11-03': ['王五 扫地', ''],
        })
        problems = collect_cell_problems(df, jobs=JOBS, names=NAMES)
        texts = {item[2] for item in problems}
        assert texts == {'赵六 扫', '王五 扫地'}

    def test_clean_table_has_no_problems(self):
        df = DataFrame({'2026-11-02': ['张三 扫', '王五 擦 黑板']})
        assert collect_cell_problems(df, jobs=JOBS, names=NAMES) == []
