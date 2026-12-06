"""待办提醒的纯逻辑：规范化、触发时间展开、列表文案。

不依赖 Qt / config / 数据库 —— 时间与数据结构都从参数传进来，方便单测
（`tests/unit/test_reminder.py`）。真正的定时与弹窗在
`services/reminder_engine.py` 和 `ui/window/reminder_card.py`。

一条提醒 = 触发定义 + 表现方式，二者正交：

    触发：上课前 N 分钟 / 下课后 N 分钟（跟随作息）｜自定义时刻（闹钟式重复）
    表现：N 秒自动消失 / 必须勾掉；没勾掉时 留着 / 隔 N 分钟再弹 / 直接消失
"""

import uuid
from datetime import date, datetime, time, timedelta

from core.schedule import DEFAULT_LESSON_TIMES

# ---- 常量（UI 与引擎共用，避免各写一份字符串）---------------------------------
KIND_BEFORE = 'before_period'
KIND_AFTER = 'after_period'
KIND_CLOCK = 'clock'
KINDS = (KIND_BEFORE, KIND_AFTER, KIND_CLOCK)

MODE_AUTO = 'auto'
MODE_CONFIRM = 'confirm'
MODES = (MODE_AUTO, MODE_CONFIRM)

UNCONFIRMED_KEEP = 'keep'
UNCONFIRMED_REPEAT = 'repeat'
UNCONFIRMED_DROP = 'drop'
UNCONFIRMED_CHOICES = (UNCONFIRMED_KEEP, UNCONFIRMED_REPEAT, UNCONFIRMED_DROP)

REPEAT_DAILY = 'daily'
REPEAT_WEEKDAYS = 'weekdays'
REPEAT_WEEKLY = 'weekly'
REPEAT_ONCE = 'once'
REPEAT_CHOICES = (REPEAT_DAILY, REPEAT_WEEKDAYS, REPEAT_WEEKLY, REPEAT_ONCE)

MAX_REMINDERS = 10                # 软上限：再多清单一屏放不下
MAX_OFFSET_MINUTES = 30
DEFAULT_AUTO_SECONDS = 8
DEFAULT_RETRY_MINUTES = 2

TIME_FORMAT = '%H:%M'
DATE_FORMAT = '%Y-%m-%d'

_WEEKDAY_CN = '一二三四五六日'


# ---- 基础工具 -----------------------------------------------------------------
def new_id() -> str:
    return 'r-' + uuid.uuid4().hex[:6]


def _text(value) -> str:
    return '' if value is None else str(value).strip()


def _clamp_int(value, low, high, default):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def parse_hhmm(value):
    """`"07:30"` → ``datetime.time``；不合法返回 None。"""
    text = _text(value)
    if not text or ':' not in text:
        return None
    hour, _, minute = text.partition(':')
    try:
        h, m = int(hour), int(minute)
    except ValueError:
        return None
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return None
    return time(h, m)


def parse_date(value):
    """`"2026-12-20"` → ``datetime.date``；不合法返回 None。"""
    try:
        return datetime.strptime(_text(value), DATE_FORMAT).date()
    except ValueError:
        return None


def weekday_label(index: int) -> str:
    """1 → 周一（``date.isoweekday()`` 的编号）。"""
    return f'周{_WEEKDAY_CN[(int(index) - 1) % 7]}'


# ---- 规范化（settings.json 是用户能手改的，坏数据只丢弃、不报错）----------------
def normalize_trigger(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    kind = _text(raw.get('kind'))
    if kind not in KINDS:
        kind = KIND_AFTER

    periods = raw.get('periods', 'all')
    if periods != 'all':
        periods = sorted({_clamp_int(p, 1, 20, 0) for p in periods or []})
        periods = [p for p in periods if p]
        if not periods:
            periods = 'all'

    times = []
    for item in raw.get('times') or []:
        moment = parse_hhmm(item)
        if moment is not None:
            text = moment.strftime(TIME_FORMAT)
            if text not in times:
                times.append(text)
    if kind == KIND_CLOCK and not times:
        times = ['07:30']

    repeat_raw = raw.get('repeat') if isinstance(raw.get('repeat'), dict) else {}
    repeat_type = _text(repeat_raw.get('type'))
    if repeat_type not in REPEAT_CHOICES:
        repeat_type = REPEAT_DAILY

    weekdays = sorted({_clamp_int(d, 1, 7, 1) for d in repeat_raw.get('weekdays') or []})
    if not weekdays:
        weekdays = [1, 2, 3, 4, 5]

    repeat = {
        'type': repeat_type,
        'weekdays': weekdays,
        'date': _text(repeat_raw.get('date')) or date.today().isoformat(),
    }
    if parse_date(repeat['date']) is None:
        repeat['date'] = date.today().isoformat()

    return {
        'kind': kind,
        'offset_minutes': _clamp_int(raw.get('offset_minutes'), 0,
                                     MAX_OFFSET_MINUTES, 0),
        'periods': periods,
        'times': times,
        'repeat': repeat,
    }


def normalize_dismiss(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    mode = _text(raw.get('mode'))
    if mode not in MODES:
        mode = MODE_AUTO
    unconfirmed = _text(raw.get('unconfirmed'))
    if unconfirmed not in UNCONFIRMED_CHOICES:
        unconfirmed = UNCONFIRMED_KEEP
    return {
        'mode': mode,
        'seconds': _clamp_int(raw.get('seconds'), 3, 120, DEFAULT_AUTO_SECONDS),
        'unconfirmed': unconfirmed,
        'retry_minutes': _clamp_int(raw.get('retry_minutes'), 1, 60,
                                    DEFAULT_RETRY_MINUTES),
    }


def normalize_reminder(raw):
    """一条提醒 → 干净的 dict；字段坏到无法修复时返回 None（调用方丢弃）。"""
    if not isinstance(raw, dict):
        return None
    title = _text(raw.get('title'))[:60]
    if not title:
        return None
    sound = raw.get('sound')
    return {
        'id': _text(raw.get('id')) or new_id(),
        'title': title,
        'note': _text(raw.get('note'))[:120],
        'enabled': bool(raw.get('enabled', True)),
        'trigger': normalize_trigger(raw.get('trigger')),
        'dismiss': normalize_dismiss(raw.get('dismiss')),
        'sound': None if sound is None else bool(sound),
    }


def normalize_all(items) -> list:
    """整列表规范化：丢弃坏条目、去掉重复 id、最多 ``MAX_REMINDERS`` 条。"""
    out, seen = [], set()
    for item in items or []:
        reminder = normalize_reminder(item)
        if reminder is None or reminder['id'] in seen:
            continue
        seen.add(reminder['id'])
        out.append(reminder)
        if len(out) >= MAX_REMINDERS:
            break
    return out


def new_reminder(**overrides) -> dict:
    """新建一条（给设置页的「新增」按钮用）。"""
    reminder = normalize_reminder({
        'title': '新的提醒',
        'trigger': {'kind': KIND_AFTER, 'offset_minutes': 0, 'periods': 'all'},
        'dismiss': {'mode': MODE_AUTO, 'seconds': DEFAULT_AUTO_SECONDS},
    })
    reminder.update(overrides)
    return reminder


def default_reminders() -> list:
    """首次打开时的三条模板，默认全部停用（让人知道能这么用，但不打扰）。"""
    return normalize_all([
        {
            'id': 'r-template-board', 'title': '擦黑板', 'enabled': False,
            'note': '每节课下课把黑板擦干净',
            'trigger': {'kind': KIND_AFTER, 'offset_minutes': 0, 'periods': 'all'},
            'dismiss': {'mode': MODE_CONFIRM, 'unconfirmed': UNCONFIRMED_KEEP},
        },
        {
            'id': 'r-template-homework', 'title': '交作业', 'enabled': False,
            'trigger': {'kind': KIND_CLOCK, 'times': ['07:30'],
                        'repeat': {'type': REPEAT_WEEKDAYS}},
            'dismiss': {'mode': MODE_AUTO, 'seconds': DEFAULT_AUTO_SECONDS},
        },
        {
            'id': 'r-template-window', 'title': '关窗关灯', 'enabled': False,
            'trigger': {'kind': KIND_AFTER, 'offset_minutes': 0, 'periods': [10]},
            'dismiss': {'mode': MODE_AUTO, 'seconds': 10},
        },
    ])


# ---- 触发时间展开 -------------------------------------------------------------
def lesson_slots(day: date, lesson_times=None):
    """某天的 ``[(节次, 开始 datetime, 结束 datetime), ...]``。

    Args:
        day: 目标日期。
        lesson_times: ``{1..5: [("07:40","08:20"), ...]}``（1 = 周一）。
            缺省或当天没有配置时回落到 ``core.schedule.DEFAULT_LESSON_TIMES``。
    """
    weekday = day.isoweekday()
    entries = (lesson_times or {}).get(weekday)
    if not entries:
        entries = DEFAULT_LESSON_TIMES if weekday <= 5 else []
    slots = []
    for index, pair in enumerate(entries or [], 1):
        try:
            start_text, end_text = pair
        except (TypeError, ValueError):
            continue
        start, end = parse_hhmm(start_text), parse_hhmm(end_text)
        if start is None or end is None:
            continue
        slots.append((index,
                      datetime.combine(day, start),
                      datetime.combine(day, end)))
    return slots


def is_school_day(classlist) -> bool:
    """当天是否有课表（有临时课表或周模板都算）。"""
    try:
        return any(str(item).strip() for item in (classlist or []))
    except TypeError:
        return False


def occurrence_key(reminder, day: date, period: int, kind: str) -> str:
    mark = 'b' if kind == KIND_BEFORE else 'a'
    return f"{reminder['id']}|{day.isoformat()}|p{period}|{mark}"


def clock_key(reminder, day: date, hhmm: str) -> str:
    return f"{reminder['id']}|{day.isoformat()}|c|{hhmm}"


def _clock_matches(repeat: dict, day: date) -> bool:
    kind = repeat.get('type')
    if kind == REPEAT_DAILY:
        return True
    if kind == REPEAT_WEEKDAYS:
        return day.isoweekday() <= 5
    if kind == REPEAT_WEEKLY:
        return day.isoweekday() in (repeat.get('weekdays') or [])
    if kind == REPEAT_ONCE:
        return parse_date(repeat.get('date')) == day
    return False


def candidates_for_day(reminder, day, lesson_times=None, school_day=True,
                       once_fired=()):
    """把一条提醒展开成当天的候选触发点 ``[(key, datetime), ...]``。

    - 跟随作息的提醒：``school_day`` 为假时直接返回空
    - 一次性提醒：``id`` 在 ``once_fired`` 里时返回空
    """
    trigger = reminder.get('trigger') or {}
    kind = trigger.get('kind')
    out = []

    if kind in (KIND_BEFORE, KIND_AFTER):
        if not school_day:
            return out
        offset = int(trigger.get('offset_minutes') or 0)
        periods = trigger.get('periods') or 'all'
        for period, start_at, end_at in lesson_slots(day, lesson_times):
            if periods != 'all' and period not in periods:
                continue
            if kind == KIND_BEFORE:
                moment = start_at - timedelta(minutes=offset)
            else:
                moment = end_at + timedelta(minutes=offset)
            out.append((occurrence_key(reminder, day, period, kind), moment))
        return out

    if kind == KIND_CLOCK:
        repeat = trigger.get('repeat') or {}
        if not _clock_matches(repeat, day):
            return out
        if repeat.get('type') == REPEAT_ONCE and reminder['id'] in set(once_fired or ()):
            return out
        for hhmm in trigger.get('times') or []:
            moment = parse_hhmm(hhmm)
            if moment is None:
                continue
            out.append((clock_key(reminder, day, hhmm),
                        datetime.combine(day, moment)))
    return out


def due_between(reminder, start: datetime, end: datetime, day: date,
                lesson_times=None, school_day=True, once_fired=()):
    """``(start, end]`` 区间内这条提醒的触发点（按时间升序）。"""
    hits = [item for item in candidates_for_day(
        reminder, day, lesson_times, school_day, once_fired)
        if start < item[1] <= end]
    hits.sort(key=lambda item: item[1])
    return hits


# ---- 文案 ---------------------------------------------------------------------
def _periods_text(periods) -> str:
    if periods == 'all':
        return '每节课'
    return '第' + '、'.join(str(p) for p in periods) + '节'


def describe_trigger(reminder) -> str:
    """设置页列表里的「触发」列。"""
    trigger = reminder.get('trigger') or {}
    kind = trigger.get('kind')
    offset = int(trigger.get('offset_minutes') or 0)

    if kind in (KIND_BEFORE, KIND_AFTER):
        which = '上课前' if kind == KIND_BEFORE else '下课后'
        suffix = f' {offset} 分钟' if offset else ''
        return f'{_periods_text(trigger.get("periods"))}{which}{suffix}'

    if kind == KIND_CLOCK:
        times = '、'.join(trigger.get('times') or [])
        repeat = trigger.get('repeat') or {}
        kind_text = repeat.get('type')
        if kind_text == REPEAT_DAILY:
            prefix = '每天'
        elif kind_text == REPEAT_WEEKDAYS:
            prefix = '工作日'
        elif kind_text == REPEAT_WEEKLY:
            days = '、'.join(weekday_label(d) for d in repeat.get('weekdays') or [])
            prefix = f'每{days}' if days else '每周'
        elif kind_text == REPEAT_ONCE:
            moment = parse_date(repeat.get('date'))
            prefix = moment.strftime('%m月%d日') if moment else '一次性'
        else:
            prefix = ''
        return f'{prefix} {times}'.strip()

    return '未设置'


def describe_dismiss(dismiss) -> str:
    """设置页列表里的「消失」列。"""
    dismiss = dismiss or {}
    if dismiss.get('mode') == MODE_CONFIRM:
        unconfirmed = dismiss.get('unconfirmed')
        if unconfirmed == UNCONFIRMED_REPEAT:
            return f'必须勾掉（{dismiss.get("retry_minutes")} 分钟后再说）'
        if unconfirmed == UNCONFIRMED_DROP:
            return '必须勾掉（不勾也会收起）'
        return '必须勾掉'
    return f'{dismiss.get("seconds")} 秒后消失'
