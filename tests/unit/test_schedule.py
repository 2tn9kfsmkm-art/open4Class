"""作息时间与节次判断：悬浮窗的"当前课/下一节"全靠它。"""

from datetime import date, datetime

import pytest

from core.schedule import (
    DEFAULT_LESSON_TIMES, describe, lesson_state, lesson_times_for_date,
    parse_times, times_for_date, times_for_weekday,
)


def at(hhmm: str) -> datetime:
    return datetime.strptime(f'2026-11-02 {hhmm}', '%Y-%m-%d %H:%M')


class TestLessonState:
    def test_during_first_lesson(self):
        state = lesson_state(at('07:45'), DEFAULT_LESSON_TIMES)
        assert state['status'] == 'lesson'
        assert state['current'] == 0
        assert state['next'] == 1

    def test_during_fifth_lesson(self):
        state = lesson_state(at('11:10'), DEFAULT_LESSON_TIMES)
        assert state['current'] == 4

    def test_break_between_lessons(self):
        state = lesson_state(at('08:25'), DEFAULT_LESSON_TIMES)   # 08:20~08:30
        assert state['status'] == 'break'
        assert state['current'] is None
        assert state['next'] == 1

    def test_lunch_break(self):
        state = lesson_state(at('12:00'), DEFAULT_LESSON_TIMES)
        assert state['status'] == 'break'
        assert state['next'] == 5

    def test_before_school(self):
        state = lesson_state(at('07:00'), DEFAULT_LESSON_TIMES)
        assert state['status'] == 'before'
        assert state['next'] == 0

    def test_after_school(self):
        state = lesson_state(at('18:30'), DEFAULT_LESSON_TIMES)
        assert state['status'] == 'after'
        assert state['next'] is None

    def test_last_lesson_boundary(self):
        state = lesson_state(at('17:00'), DEFAULT_LESSON_TIMES)
        assert state['status'] == 'lesson'
        assert state['current'] == 9
        assert state['next'] is None


class TestDescribe:
    def test_lesson_shows_slot_and_subject(self):
        courses = ['语文', '数学', '英语']
        title, subject = describe(lesson_state(at('07:45'), DEFAULT_LESSON_TIMES), courses)
        assert title == '第 1 节'
        assert subject == '语文'

    def test_lesson_without_course_falls_back(self):
        title, subject = describe(lesson_state(at('07:45'), DEFAULT_LESSON_TIMES), [])
        assert title == '第 1 节'
        assert subject == '上课中'

    def test_break_shows_next(self):
        title, subject = describe(lesson_state(at('08:25'), DEFAULT_LESSON_TIMES), ['语文', '数学'])
        assert title == '课间'
        assert subject == '下一节 数学'

    def test_after_school(self):
        title, subject = describe(lesson_state(at('18:30'), DEFAULT_LESSON_TIMES), ['语文'])
        assert title == '放学'
        assert subject == '今天没有课了'


class TestParseTimes:
    def test_accepts_settings_format(self):
        slots = parse_times([['07:40', '08:20']])
        assert slots[0][0].strftime('%H:%M') == '07:40'

    def test_bad_format_falls_back_to_default(self):
        slots = parse_times([['乱写', '08:20']])
        assert len(slots) == len(DEFAULT_LESSON_TIMES)

    def test_empty_uses_default(self):
        assert len(parse_times(None)) == len(DEFAULT_LESSON_TIMES)

    def test_time_objects_accepted(self):
        from datetime import time
        slots = parse_times([[time(7, 40), time(8, 20)]])
        assert slots[0][0].hour == 7


WEEKLY = {1: [('07:40', '08:20')], 2: [('08:00', '08:40')]}


class TestTimesForDate:
    """某天生效的作息：当天临时覆盖优先，否则回退周模板。"""

    def test_override_wins(self):
        override = [('09:00', '09:40'), ('09:50', '10:30')]
        assert times_for_date(WEEKLY, 2, override) == override

    def test_falls_back_to_weekday_template(self):
        assert times_for_date(WEEKLY, 2) == [('08:00', '08:40')]

    def test_empty_override_falls_back(self):
        assert times_for_date(WEEKLY, 1, []) == [('07:40', '08:20')]

    def test_none_override_falls_back(self):
        assert times_for_date(WEEKLY, 1, None) == [('07:40', '08:20')]

    def test_weekend_keeps_old_fallback(self):
        # 周末没有配置时与 times_for_weekday 一致（回退周一那份）
        assert times_for_date(WEEKLY, 6) == times_for_weekday(WEEKLY, 6)

    def test_old_list_form_still_works(self):
        raw = [('07:00', '07:40')]
        assert times_for_date(raw, 3) == raw

    def test_override_is_used_even_without_weekly(self):
        override = [('10:00', '10:40')]
        assert times_for_date({}, 4, override) == override


class TestLessonTimesForDate:
    """提醒引擎拿到的 ``{weekday: slots}``：当天有覆盖就只给覆盖。"""

    MONDAY = date(2026, 11, 2)          # 周一

    def test_override_mapped_to_day_weekday(self):
        override = [('09:00', '09:40')]
        assert lesson_times_for_date(WEEKLY, self.MONDAY, override) == {
            1: override}

    def test_no_override_returns_weekly(self):
        assert lesson_times_for_date(WEEKLY, self.MONDAY) == WEEKLY

    def test_empty_input_is_safe(self):
        assert lesson_times_for_date(None, self.MONDAY) == {}
