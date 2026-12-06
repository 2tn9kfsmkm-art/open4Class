"""待办提醒的纯逻辑：规范化、触发展开、文案。"""

from datetime import date, datetime, timedelta

import pytest

from core import reminder as R

MONDAY = date(2026, 12, 7)
TUESDAY = date(2026, 12, 8)
SATURDAY = date(2026, 12, 12)
LESSONS = {1: [('07:40', '08:20'), ('08:30', '09:10')]}


def make(**overrides):
    base = {
        'id': 'r-1', 'title': '擦黑板', 'enabled': True,
        'trigger': {'kind': R.KIND_AFTER, 'offset_minutes': 0, 'periods': 'all'},
        'dismiss': {'mode': R.MODE_AUTO, 'seconds': 8},
    }
    base.update(overrides)
    return R.normalize_reminder(base)


class TestParse:
    @pytest.mark.parametrize('text, expected', [
        ('07:30', '07:30'), ('7:5', '07:05'), ('23:59', '23:59'),
        ('24:00', None), ('12:60', None), ('abc', None), ('', None), (None, None),
    ])
    def test_hhmm(self, text, expected):
        moment = R.parse_hhmm(text)
        assert (moment.strftime('%H:%M') if moment else None) == expected

    def test_date(self):
        assert R.parse_date('2026-12-20') == date(2026, 12, 20)
        assert R.parse_date('2026-13-01') is None
        assert R.parse_date('') is None

    def test_weekday_label(self):
        assert R.weekday_label(1) == '周一'
        assert R.weekday_label(7) == '周日'


class TestNormalize:
    def test_missing_title_is_dropped(self):
        assert R.normalize_reminder({'title': '  '}) is None
        assert R.normalize_reminder('not a dict') is None

    def test_defaults_filled(self):
        item = R.normalize_reminder({'title': 'x'})
        assert item['trigger']['kind'] == R.KIND_AFTER
        assert item['trigger']['periods'] == 'all'
        assert item['dismiss']['mode'] == R.MODE_AUTO
        assert item['enabled'] is True
        assert item['sound'] is None

    def test_offset_is_clamped(self):
        item = make(trigger={'kind': R.KIND_AFTER, 'offset_minutes': 999})
        assert item['trigger']['offset_minutes'] == R.MAX_OFFSET_MINUTES
        item = make(trigger={'kind': R.KIND_AFTER, 'offset_minutes': -5})
        assert item['trigger']['offset_minutes'] == 0

    def test_periods_are_sorted_and_deduped(self):
        item = make(trigger={'kind': R.KIND_AFTER, 'periods': [3, 1, 3]})
        assert item['trigger']['periods'] == [1, 3]

    def test_empty_periods_falls_back_to_all(self):
        item = make(trigger={'kind': R.KIND_AFTER, 'periods': []})
        assert item['trigger']['periods'] == 'all'

    def test_clock_times_validated(self):
        item = make(trigger={'kind': R.KIND_CLOCK, 'times': ['07:30', '25:00', '07:30']})
        assert item['trigger']['times'] == ['07:30']

    def test_clock_without_valid_times_gets_default(self):
        item = make(trigger={'kind': R.KIND_CLOCK, 'times': ['x']})
        assert item['trigger']['times'] == ['07:30']

    def test_repeat_defaults(self):
        item = make()
        assert item['trigger']['repeat']['type'] == R.REPEAT_DAILY
        assert item['trigger']['repeat']['weekdays'] == [1, 2, 3, 4, 5]

    def test_bad_repeat_date_is_replaced(self):
        item = make(trigger={'kind': R.KIND_CLOCK, 'times': ['08:00'],
                             'repeat': {'type': R.REPEAT_ONCE, 'date': '12/20'}})
        assert R.parse_date(item['trigger']['repeat']['date']) is not None

    def test_dismiss_seconds_clamped(self):
        item = make(dismiss={'mode': R.MODE_AUTO, 'seconds': 1})
        assert item['dismiss']['seconds'] == 3
        item = make(dismiss={'mode': R.MODE_AUTO, 'seconds': 999})
        assert item['dismiss']['seconds'] == 120

    def test_unknown_mode_falls_back(self):
        item = make(dismiss={'mode': 'weird'})
        assert item['dismiss']['mode'] == R.MODE_AUTO

    def test_normalize_all_dedupes_and_caps(self):
        items = [{'id': f'id{i}', 'title': f'x{i}'} for i in range(20)]
        items.insert(1, {'id': 'id0', 'title': 'dup'})
        out = R.normalize_all(items)
        assert len(out) == R.MAX_REMINDERS
        ids = [item['id'] for item in out]
        assert len(ids) == len(set(ids))

    def test_normalize_all_skips_garbage(self):
        assert R.normalize_all([None, 5, {}, {'title': 'ok'}])[0]['title'] == 'ok'

    def test_default_reminders_are_disabled(self):
        presets = R.default_reminders()
        assert len(presets) == 3
        assert all(not item['enabled'] for item in presets)
        assert {item['title'] for item in presets} == {'擦黑板', '交作业', '关窗关灯'}


class TestLessonSlots:
    def test_uses_given_mapping(self):
        slots = R.lesson_slots(MONDAY, LESSONS)
        assert [(p, s.strftime('%H:%M'), e.strftime('%H:%M')) for p, s, e in slots] == [
            (1, '07:40', '08:20'), (2, '08:30', '09:10')]

    def test_falls_back_to_defaults_when_missing(self):
        slots = R.lesson_slots(MONDAY, {})
        assert len(slots) == len(R.DEFAULT_LESSON_TIMES)

    def test_weekend_has_no_slots_from_defaults(self):
        assert R.lesson_slots(SATURDAY, {}) == []


class TestCandidates:
    def test_after_period_every_period(self):
        item = make()
        cands = R.candidates_for_day(item, MONDAY, LESSONS, True)
        assert [m.strftime('%H:%M') for _k, m in cands] == ['08:20', '09:10']

    def test_after_period_with_offset(self):
        item = make(trigger={'kind': R.KIND_AFTER, 'offset_minutes': 5})
        cands = R.candidates_for_day(item, MONDAY, LESSONS, True)
        assert [m.strftime('%H:%M') for _k, m in cands] == ['08:25', '09:15']

    def test_before_period_with_offset(self):
        item = make(trigger={'kind': R.KIND_BEFORE, 'offset_minutes': 2})
        cands = R.candidates_for_day(item, MONDAY, LESSONS, True)
        assert [m.strftime('%H:%M') for _k, m in cands] == ['07:38', '08:28']

    def test_periods_subset(self):
        item = make(trigger={'kind': R.KIND_AFTER, 'periods': [2]})
        cands = R.candidates_for_day(item, MONDAY, LESSONS, True)
        assert [m.strftime('%H:%M') for _k, m in cands] == ['09:10']

    def test_no_school_day_means_no_period_reminders(self):
        assert R.candidates_for_day(make(), MONDAY, LESSONS, False) == []

    def test_clock_daily(self):
        item = make(trigger={'kind': R.KIND_CLOCK, 'times': ['07:30', '12:10'],
                             'repeat': {'type': R.REPEAT_DAILY}})
        cands = R.candidates_for_day(item, TUESDAY, LESSONS, True)
        assert [m.strftime('%H:%M') for _k, m in cands] == ['07:30', '12:10']

    def test_clock_weekdays_skips_weekend(self):
        item = make(trigger={'kind': R.KIND_CLOCK, 'times': ['07:30'],
                             'repeat': {'type': R.REPEAT_WEEKDAYS}})
        assert R.candidates_for_day(item, SATURDAY, LESSONS, True) == []
        assert R.candidates_for_day(item, MONDAY, LESSONS, True)

    def test_clock_weekly_only_chosen_days(self):
        item = make(trigger={'kind': R.KIND_CLOCK, 'times': ['17:00'],
                             'repeat': {'type': R.REPEAT_WEEKLY, 'weekdays': [3]}})
        assert R.candidates_for_day(item, MONDAY, LESSONS, True) == []
        assert R.candidates_for_day(item, date(2026, 12, 9), LESSONS, True)

    def test_clock_once_respects_date_and_fired(self):
        item = make(trigger={'kind': R.KIND_CLOCK, 'times': ['12:00'],
                             'repeat': {'type': R.REPEAT_ONCE,
                                        'date': MONDAY.isoformat()}})
        assert R.candidates_for_day(item, TUESDAY, LESSONS, True) == []
        assert R.candidates_for_day(item, MONDAY, LESSONS, True)
        assert R.candidates_for_day(item, MONDAY, LESSONS, True,
                                    once_fired={item['id']}) == []

    def test_keys_are_stable(self):
        item = make()
        first = R.candidates_for_day(item, MONDAY, LESSONS, True)
        second = R.candidates_for_day(item, MONDAY, LESSONS, True)
        assert [k for k, _m in first] == [k for k, _m in second]
        assert first[0][0].startswith('r-1|2026-12-07|p1|a')


class TestDueBetween:
    def test_window_is_half_open(self):
        item = make()
        start = datetime(2026, 12, 7, 8, 20)
        end = datetime(2026, 12, 7, 9, 10)
        hits = R.due_between(item, start, end, MONDAY, LESSONS, True)
        # 08:20 属于 (start, end]，09:10 也属于
        assert [m.strftime('%H:%M') for _k, m in hits] == ['09:10']

    def test_sorted_and_complete_on_catchup(self):
        item = make()
        hits = R.due_between(item, datetime(2026, 12, 7, 8, 0),
                             datetime(2026, 12, 7, 10, 0),
                             MONDAY, LESSONS, True)
        assert [m.strftime('%H:%M') for _k, m in hits] == ['08:20', '09:10']

    def test_offset_window_still_matches(self):
        item = make(trigger={'kind': R.KIND_AFTER, 'offset_minutes': 5})
        hits = R.due_between(item, datetime(2026, 12, 7, 8, 24),
                             datetime(2026, 12, 7, 8, 26),
                             MONDAY, LESSONS, True)
        assert len(hits) == 1


class TestTexts:
    def test_period_trigger_text(self):
        assert R.describe_trigger(make()) == '每节课下课后'
        assert R.describe_trigger(
            make(trigger={'kind': R.KIND_AFTER, 'offset_minutes': 5})) \
            == '每节课下课后 5 分钟'
        assert R.describe_trigger(
            make(trigger={'kind': R.KIND_BEFORE, 'offset_minutes': 2,
                          'periods': [1, 3]})) == '第1、3节上课前 2 分钟'

    def test_clock_trigger_text(self):
        daily = make(trigger={'kind': R.KIND_CLOCK, 'times': ['07:30'],
                              'repeat': {'type': R.REPEAT_DAILY}})
        assert R.describe_trigger(daily) == '每天 07:30'
        weekly = make(trigger={'kind': R.KIND_CLOCK, 'times': ['17:00'],
                               'repeat': {'type': R.REPEAT_WEEKLY,
                                          'weekdays': [1, 3]}})
        assert R.describe_trigger(weekly) == '每周一、周三 17:00'
        once = make(trigger={'kind': R.KIND_CLOCK, 'times': ['08:00'],
                             'repeat': {'type': R.REPEAT_ONCE, 'date': '2026-12-20'}})
        assert R.describe_trigger(once) == '12月20日 08:00'

    def test_dismiss_text(self):
        assert R.describe_dismiss({'mode': R.MODE_AUTO, 'seconds': 8}) == '8 秒后消失'
        assert R.describe_dismiss(
            {'mode': R.MODE_CONFIRM, 'unconfirmed': R.UNCONFIRMED_KEEP}) == '必须勾掉'
        assert '2 分钟' in R.describe_dismiss(
            {'mode': R.MODE_CONFIRM, 'unconfirmed': R.UNCONFIRMED_REPEAT,
             'retry_minutes': 2})
