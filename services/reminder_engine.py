"""提醒的定时引擎：每 5 秒扫一次「距上次到现在」的区间，把该响的提醒发出去。

设计要点（见 docs/REMINDERS.md §4）：

- **区间扫描**而不是"到点比对"：程序卡顿、休眠唤醒、改系统时间都不会漏
- 候选点**每天展开一次**（10 节课 × 若干条提醒 ≈ 几十个），tick 只做筛选
- 用稳定的 key 去重，已触发过的写进 settings.json 的 ``reminder_state``
- 一次性提醒触发后自动停用（写成 enabled=False，设置里一眼能看到）

引擎本身不碰界面：算出 ``due`` 信号后，由 MainWindow 决定弹卡片 / 托盘 / 声音。
"""

from datetime import datetime, timedelta

from PySide6.QtCore import QObject, QTimer, Signal

from core.schedule import lesson_times_for_date
from core.reminder import (
    KIND_CLOCK,
    REPEAT_ONCE,
    candidates_for_day,
    is_school_day,
    normalize_all,
    default_reminders,
)

STATE_KEY = 'reminder_state'


class ReminderEngine(QObject):
    """定时器 + 候选点缓存 + 去重状态。"""

    due = Signal(list)          # [{'reminder': dict, 'key': str, 'at': datetime}, ...]

    def __init__(self, *, settings_getter, save_settings=None, store=None,
                 now=None, tick_ms=5000, parent=None):
        super().__init__(parent)
        self._get_settings = settings_getter
        self._save_settings = save_settings
        self._store = store
        self._now = now or datetime.now
        self._interval = timedelta(milliseconds=tick_ms)

        self._reminders = []
        self._paused = False
        self._candidates = []       # [(aware? no) (at, key, reminder)]
        self._fired = set()         # 当天已触发的 key
        self._once_fired = set()    # 一次性提醒的 id（触发过就不再响）
        self._day = None
        self._last = None
        self._once_disarm = []      # 本次 tick 需要停用的一次性提醒

        self._timer = QTimer(self)
        self._timer.setInterval(tick_ms)
        self._timer.timeout.connect(self._on_timeout)

    # ---------- 生命周期 ----------
    def start(self):
        self.reload()
        self._timer.start()

    def stop(self):
        self._timer.stop()

    def reload(self):
        """设置变化 / 程序启动时重读配置与当天课表。"""
        try:
            cfg = self._get_settings()
        except Exception as e:                      # noqa: BLE001
            print(f'[reminder] 读取设置失败: {e!r}')
            return

        reminders = cfg.get('reminders')
        if reminders is None:                       # 第一次运行：放三条模板（停用）
            reminders = default_reminders()
            self._save_cfg({'reminders': reminders})
        self._all_reminders = normalize_all(reminders)
        self._set_sources(cfg)
        self._load_state(cfg)
        self._rebuild(self._now())
        self._last = self._now()

    def _save_cfg(self, patch: dict):
        if not self._save_settings:
            return
        try:
            cfg = self._get_settings()
            cfg.update(patch)
            self._save_settings(cfg)
        except Exception as e:                      # noqa: BLE001
            print(f'[reminder] 写入设置失败: {e!r}')

    # ---------- 状态 ----------
    def _load_state(self, cfg):
        state = cfg.get(STATE_KEY) if isinstance(cfg.get(STATE_KEY), dict) else {}
        self._once_fired = set(state.get('once_fired') or [])
        if state.get('date') == self._now().date().isoformat():
            self._fired = set(state.get('keys') or [])
        else:
            self._fired = set()

    def _persist(self):
        self._save_cfg({STATE_KEY: {
            'date': (self._day or self._now().date()).isoformat(),
            'keys': sorted(self._fired),
            'once_fired': sorted(self._once_fired),
        }})

    # ---------- 候选点 ----------
    def _set_sources(self, cfg):
        self._paused = bool(cfg.get('reminders_paused'))
        self._reminders = [] if self._paused else [r for r in self._all_reminders if r.get('enabled')]
        snapshot = getattr(self._store, 'snapshot', None)
        if not snapshot:
            return
        remote = snapshot.get('settings') or {}
        if remote.get('reminders_paused'):
            return
        for item in normalize_all(remote.get('reminders') or []):
            if not item.get('enabled'):
                continue
            item = dict(item, id=f"cloud:{snapshot['class']['id']}:{item['id']}", cloud=True)
            if item.get('sound') is None:
                item['sound'] = bool(remote.get('reminder_sound'))
            self._reminders.append(item)
            self._paused = False

    def set_schedule_store(self, store):
        self._store = store
        self.reload()

    def _store_obj(self):
        if self._store is not None:
            return self._store
        from data.store import shared_store
        self._store = shared_store()
        return self._store

    def _rebuild(self, now):
        day = now.date()
        self._day = day
        try:
            store = self._store_obj()
            lesson_times = store.load_lesson_times()
            # 当天有「临时作息」覆盖时，提醒必须按覆盖里的时间算；
            # 没有覆盖就回退到按星期的周模板（原有行为）。
            override = self._lesson_time_override(store, day)
            classlist = store.load_classlist_for_date(day)
        except Exception as e:                      # noqa: BLE001
            print(f'[reminder] 读取作息/课表失败: {e!r}')
            lesson_times, override, classlist = {}, None, []
        lesson_times = lesson_times_for_date(lesson_times, day, override)
        school_day = is_school_day(classlist)

        candidates = []
        for reminder in self._reminders:
            for key, moment in candidates_for_day(
                    reminder, day, lesson_times, school_day, self._once_fired):
                candidates.append((moment, key, reminder))
        candidates.sort(key=lambda item: item[0])
        self._candidates = candidates

    @staticmethod
    def _lesson_time_override(store, day):
        """读当天的临时作息；store 没实现这套接口（旧 FakeStore）时返回 None。"""
        loader = getattr(store, 'load_lesson_time_overrides', None)
        if loader is None:
            return None
        try:
            return loader(day) or None
        except Exception as e:                      # noqa: BLE001
            print(f'[reminder] 读取当天临时作息失败: {e!r}')
            return None

    # ---------- 定时 ----------
    def _on_timeout(self):
        self.tick()

    def tick(self, now=None):
        """推进到 ``now``，返回这段时间内该响的提醒（同时发 ``due`` 信号）。

        公开出来是为了用假时钟做单测，不用真等 5 秒。
        """
        now = now or self._now()
        if self._last is None:
            self._last = now
            return []

        if now.date() != self._day:
            self._fired.clear()
            self._rebuild(now)

        if now < self._last:                        # 时钟被往回调：不补，直接对齐
            self._last = now
            return []

        hits = []
        if not self._paused:
            for moment, key, reminder in self._candidates:
                if key in self._fired:
                    continue
                if self._last < moment <= now:
                    self._fired.add(key)
                    hits.append({'reminder': reminder, 'key': key, 'at': moment})
                    if self._is_once(reminder):
                        self._once_fired.add(reminder['id'])
                        if not reminder.get('cloud'):
                            self._once_disarm.append(reminder['id'])

        self._last = now
        if hits:
            self._persist()
            if self._once_disarm:
                self._disable_once()
            self.due.emit(hits)
        return hits

    @staticmethod
    def _is_once(reminder) -> bool:
        trigger = reminder.get('trigger') or {}
        if trigger.get('kind') != KIND_CLOCK:
            return False
        return (trigger.get('repeat') or {}).get('type') == REPEAT_ONCE

    def remove_reminder(self, reminder_id) -> bool:
        """从设置里彻底删掉一条提醒（一次性提醒处理完后调用）。

        Returns:
            True 真删掉了；False 没找到 / 写设置失败。
        """
        if not reminder_id or not self._save_settings:
            return False
        try:
            cfg = self._get_settings()
            reminders = normalize_all(cfg.get('reminders'))
            kept = [item for item in reminders if item['id'] != reminder_id]
            if len(kept) == len(reminders):
                return False
            state = cfg.get(STATE_KEY) if isinstance(cfg.get(STATE_KEY), dict) else {}
            once_fired = [i for i in (state.get('once_fired') or [])
                          if i != reminder_id]
            cfg['reminders'] = kept
            cfg[STATE_KEY] = {**state, 'once_fired': once_fired}
            self._save_settings(cfg)
            # 只重建候选点，不调 reload()：reload 会把 _last 推到"现在"，
            # 可能吞掉同一时间窗口里其它该响的提醒
            self._all_reminders = normalize_all(kept)
            self._set_sources(cfg)
            self._rebuild(self._now())
            return True
        except Exception as e:                      # noqa: BLE001
            print(f'[reminder] 删除提醒失败: {e!r}')
            return False

    def _disable_once(self):
        """一次性提醒响过之后停用，避免明天又冒出来。"""
        used = set(self._once_disarm)
        self._once_disarm = []
        if not self._save_settings:
            return
        try:
            cfg = self._get_settings()
            reminders = normalize_all(cfg.get('reminders'))
            for item in reminders:
                if item['id'] in used:
                    item['enabled'] = False
            cfg['reminders'] = reminders
            self._save_settings(cfg)
        except Exception as e:                      # noqa: BLE001
            print(f'[reminder] 停用一次性提醒失败: {e!r}')
