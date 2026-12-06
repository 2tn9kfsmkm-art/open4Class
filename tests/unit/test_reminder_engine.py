"""提醒引擎：用假时钟验证「区间扫描 + 去重 + 跨天 + 一次性」的行为。"""

import copy
from datetime import date, datetime, timedelta

import pytest
from PySide6.QtWidgets import QApplication  # noqa: F401  （引擎要 QObject，需要 app）

from core import reminder as R
from services.reminder_engine import ReminderEngine

MONDAY = date(2026, 12, 7)
LESSONS = {1: [('07:40', '08:20'), ('08:30', '09:10')]}


class Clock:
    def __init__(self, moment):
        self.moment = moment

    def __call__(self):
        return self.moment

    def advance(self, **kwargs):
        self.moment += timedelta(**kwargs)


class FakeStore:
    def __init__(self, lesson_times=None, classlist=None):
        self._lessons = lesson_times if lesson_times is not None else LESSONS
        self._classlist = classlist if classlist is not None else ['语文', '数学']

    def load_lesson_times(self):
        return self._lessons

    def load_classlist_for_date(self, _day):
        return self._classlist


def after_reminder(**kwargs):
    payload = {'id': 'r-a', 'title': '擦黑板', 'enabled': True,
               'trigger': {'kind': R.KIND_AFTER, 'offset_minutes': 0,
                           'periods': 'all'},
               'dismiss': {'mode': R.MODE_AUTO, 'seconds': 8}}
    payload.update(kwargs)
    return R.normalize_reminder(payload)


@pytest.fixture
def env():
    cfg = {
        'reminders': [after_reminder()],
        'reminder_sound': False,
        'reminders_paused': False,
    }
    clock = Clock(datetime(2026, 12, 7, 8, 0))

    def getter():
        return copy.deepcopy(cfg)

    def saver(new_cfg):
        cfg.clear()
        cfg.update(new_cfg)

    engine = ReminderEngine(
        settings_getter=getter, save_settings=saver,
        store=FakeStore(), now=clock)
    engine.reload()
    got = []
    engine.due.connect(lambda items: got.extend(items))
    return {'engine': engine, 'clock': clock, 'cfg': cfg, 'got': got}


class TestBasicFiring:
    def test_fires_once_at_boundary(self, env):
        env['clock'].moment = datetime(2026, 12, 7, 8, 21)
        hits = env['engine'].tick()
        assert [h['reminder']['title'] for h in hits] == ['擦黑板']
        assert len(env['got']) == 1

    def test_does_not_repeat(self, env):
        env['clock'].moment = datetime(2026, 12, 7, 8, 21)
        env['engine'].tick()
        env['clock'].moment = datetime(2026, 12, 7, 8, 26)
        assert env['engine'].tick() == []

    def test_catchup_after_sleep(self, env):
        """休眠 1 小时后只 tick 一次，两节课的提醒都要补上。"""
        env['clock'].moment = datetime(2026, 12, 7, 9, 30)
        hits = env['engine'].tick()
        assert len(hits) == 2
        assert {h['at'].strftime('%H:%M') for h in hits} == {'08:20', '09:10'}

    def test_before_window_nothing(self, env):
        env['clock'].moment = datetime(2026, 12, 7, 8, 10)
        assert env['engine'].tick() == []

    def test_clock_jump_backwards_is_safe(self, env):
        env['clock'].moment = datetime(2026, 12, 7, 8, 0)
        env['engine'].tick()
        env['clock'].moment = datetime(2026, 12, 7, 7, 0)   # 时间被往回调
        assert env['engine'].tick() == []


class TestState:
    def test_persists_fired_keys(self, env):
        env['clock'].moment = datetime(2026, 12, 7, 8, 21)
        env['engine'].tick()
        state = env['cfg']['reminder_state']
        assert state['date'] == '2026-12-07'
        assert any(key.startswith('r-a|2026-12-07|p1|a') for key in state['keys'])

    def test_restart_same_day_does_not_repeat(self, env):
        env['clock'].moment = datetime(2026, 12, 7, 8, 21)
        env['engine'].tick()
        # 模拟重启：同一份 settings，新引擎
        engine2 = ReminderEngine(
            settings_getter=lambda: copy.deepcopy(env['cfg']),
            save_settings=lambda c: env['cfg'].update(c),
            store=FakeStore(), now=env['clock'])
        engine2.reload()
        env['clock'].moment = datetime(2026, 12, 7, 8, 25)
        assert engine2.tick() == []

    def test_new_day_clears_keys(self, env):
        env['clock'].moment = datetime(2026, 12, 7, 9, 30)
        env['engine'].tick()
        env['clock'].moment = datetime(2026, 12, 8, 9, 30)
        hits = env['engine'].tick()
        assert len(hits) == 2                     # 次日照样提醒

    def test_paused_means_no_fire(self, env):
        env['cfg']['reminders_paused'] = True
        env['engine'].reload()
        env['clock'].moment = datetime(2026, 12, 7, 9, 30)
        assert env['engine'].tick() == []

    def test_no_school_day_means_silent(self, env):
        env['engine'] = ReminderEngine(
            settings_getter=lambda: copy.deepcopy(env['cfg']),
            save_settings=lambda c: env['cfg'].update(c),
            store=FakeStore(classlist=[]), now=env['clock'])
        env['engine'].reload()
        env['clock'].moment = datetime(2026, 12, 7, 9, 30)
        assert env['engine'].tick() == []


class TestOnceReminder:
    def _engine(self, env):
        env['cfg']['reminders'] = [after_reminder(
            id='r-once',
            trigger={'kind': R.KIND_CLOCK, 'times': ['12:00'],
                     'repeat': {'type': R.REPEAT_ONCE,
                                'date': '2026-12-07'}})]
        engine = ReminderEngine(
            settings_getter=lambda: copy.deepcopy(env['cfg']),
            save_settings=lambda c: env['cfg'].update(c),
            store=FakeStore(), now=env['clock'])
        engine.reload()
        got = []
        engine.due.connect(lambda items: got.extend(items))
        env['got'] = got
        return engine

    def test_fires_then_disables_itself(self, env):
        engine = self._engine(env)
        env['clock'].moment = datetime(2026, 12, 7, 12, 1)
        hits = engine.tick()
        assert len(hits) == 1
        assert env['cfg']['reminders'][0]['enabled'] is False
        assert 'r-once' in env['cfg']['reminder_state']['once_fired']

    def test_does_not_fire_again_after_restart(self, env):
        engine = self._engine(env)
        env['clock'].moment = datetime(2026, 12, 7, 12, 1)
        engine.tick()
        env['clock'].moment = datetime(2026, 12, 7, 12, 10)
        assert engine.tick() == []


class TestReload:
    def test_reload_picks_up_new_reminders(self, env):
        env['cfg']['reminders'].append(after_reminder(
            id='r-b', title='关窗',
            trigger={'kind': R.KIND_CLOCK, 'times': ['08:10'],
                     'repeat': {'type': R.REPEAT_DAILY}}))
        env['engine'].reload()
        env['clock'].moment = datetime(2026, 12, 7, 8, 15)
        hits = env['engine'].tick()
        assert [h['reminder']['title'] for h in hits] == ['关窗']


class TestRemoveReminder:
    def test_removes_from_settings(self, env):
        assert env['engine'].remove_reminder('r-a') is True
        assert env['cfg']['reminders'] == []
        assert env['engine'].tick() == []

    def test_unknown_id_returns_false(self, env):
        assert env['engine'].remove_reminder('nope') is False
        assert len(env['cfg']['reminders']) == 1

    def test_clears_once_fired_marker(self, env):
        env['cfg']['reminder_state'] = {
            'date': '2026-12-07', 'keys': [], 'once_fired': ['r-a']}
        env['engine'].remove_reminder('r-a')
        assert 'r-a' not in env['cfg']['reminder_state']['once_fired']
