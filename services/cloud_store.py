"""原有编辑器的云端数据源。每个窗口保留打开时的班级、日期和版本。"""
from datetime import date

from PySide6.QtCore import QEventLoop, QTimer
from pandas import DataFrame

from services.sync_apply import snapshot_to_changes
from services.sync_policy import capability


def period_rows(slots):
    rows = []
    for i, (start, end) in enumerate(slots, 1):
        if start == end == '00:00':
            continue
        if start >= end or (rows and start < rows[-1]['end_time']):
            raise ValueError(f'请检查第 {i} 节的起止时间和上一节的间隔。')
        rows.append(dict(period_index=i, start_time=start, end_time=end))
    return rows


def slots(rows):
    return list(snapshot_to_changes(dict(classlist=[], lesson_times=rows, onduty=[], messages=[])).lesson_times)


class CloudStore:
    def __init__(self, cloud):
        self.cloud = cloud
        self.generation = cloud.generation
        self.snapshot = cloud.snapshot
        self.revision = self.snapshot['revision']
        self.day = self.snapshot['date']
        self.messages = list(cloud.data['messages'])
        self.lists = {}

    def request(self, route, body=None):
        cloud = self.cloud
        if (not cloud.online or cloud.generation != self.generation or not cloud.snapshot
                or self.day != date.today().isoformat() or cloud.snapshot['date'] != self.day):
            raise ValueError('已离线、跨天或切换班级，请重新打开。')
        if body is not None:
            body = dict(body, expectedRevision=self.revision)
        # 原编辑器的保存回调在返回时决定是否关闭。等待期间阻止重复操作。
        loop = QEventLoop()
        result = []

        def done(status, obj):
            result.append((status, obj))
            loop.quit()

        reply = cloud.device(route, body, done)
        if not result:
            timer = QTimer()
            timer.setSingleShot(True)
            timer.timeout.connect(loop.quit)
            timer.start(15000)
            if reply is not None:
                reply.finished.connect(loop.quit)
            loop.exec(QEventLoop.ExcludeUserInputEvents)
            timer.stop()
        if not result or cloud.generation != self.generation:
            if reply is not None and not result and cloud.generation == self.generation:
                reply.abort()
            raise ValueError('连接已变化，请同步后核对。')
        status, obj = result[0]
        if status != 200:
            raise ValueError(obj.get('message') or '保存或读取失败，请检查连接及权限。')
        if body is None and obj.get('revision') != self.revision:
            raise ValueError('班级数据已更新，请同步后重新打开。')
        if body is not None:
            self.revision = obj.get('revision', self.revision)
            if route != 'random-pick':
                cloud.poll()
        return obj

    def read(self, key):
        if key not in self.lists:
            self.lists[key] = self.request('edit/' + key)['rows']
        return self.lists[key]

    def names(self, key):
        if self.cloud.can(capability(key)):
            return [r['name'] for r in self.read(key) if not r.get('archived')]
        if key == 'students':
            return self.snapshot.get('rollcall', [r['student_name'] for r in self.snapshot['onduty']])
        if self.cloud.can('edit_today_classlist') or self.cloud.can('edit_weekly_classlist'):
            return [r['name'] for r in self.read('subjects')]
        return list(dict.fromkeys(x for x in self.cloud.courses if x))

    def load_courses(self):
        return DataFrame({'课程': self.names('courses')})

    def load_classlist(self):
        from config import CLASS_WEEKDAYS
        if not self.cloud.can('edit_weekly_classlist'):
            return DataFrame()
        cells = {(r['weekday'], r['lesson_index']): r['course_name']
                 for r in self.read('weekly_classlist')}
        return DataFrame([[cells.get((w, i), '') for w in range(1, 8)]
                          for i in range(1, max((i for _, i in cells), default=0)+1)],
                         columns=[*CLASS_WEEKDAYS, '周六', '周日'])

    def load_lesson_times(self):
        rows = self.read('weekly_lesson_times')
        return {d: slots([r for r in rows if r['weekday'] == d]) for d in range(1, 8)}

    def save_times(self, mapping):
        rows = [r for r in self.read('weekly_lesson_times') if r['weekday'] not in mapping]
        for day, times in mapping.items():
            rows.extend(dict(row, weekday=day) for row in period_rows(times))
        self.request('weekly/lesson-times', dict(rows=rows))
        self.lists['weekly_lesson_times'] = rows

    def records(self, key, names):
        original = self.read(key)
        ids = {row['name']: row['id'] for row in original}
        return [dict(name=n, id=ids.get(n)) for n in names]

    def save_students(self, names):
        self.request('edit/students', dict(rows=self.records('students', names)))
        self.lists.pop('students', None)

    def save_courses(self, names, frame):
        weekly = self.cloud.can('edit_weekly_classlist')
        catalog = self.cloud.can('edit_courses')
        payload = {}
        if weekly:
            rows = [r for r in self.read('weekly_classlist') if r['weekday'] > len(frame.columns)]
            for day, column in enumerate(frame.columns, 1):
                for i, value in enumerate(frame[column].fillna(''), 1):
                    if str(value).strip():
                        rows.append(dict(weekday=day, lesson_index=i, course_name=str(value).strip()))
            payload['weekly'] = rows
        if catalog:
            self.request('edit/courses', dict(payload, rows=self.records('courses', names)))
            self.lists.pop('courses', None)
        elif weekly:
            self.request('weekly/classlist', dict(rows=rows))
        else:
            raise ValueError('课程权限已变更')
        if weekly:
            self.lists['weekly_classlist'] = rows

    def load_older_messages(self):
        from services.sync_apply import DisplayMessage, parse_pb_datetime
        result = self.request('history?offset=' + str(len(self.messages)))
        older = [DisplayMessage(m['id'], m['title'], m['body'], m['author'],
                                parse_pb_datetime(m['created_at'])) for m in result['messages']]
        self.messages.extend(older)
        return result['more']

    def load_messages(self):
        return self.messages

    def save_message(self, mid, title, body, author, when):
        from services.sync_apply import DisplayMessage
        response = self.request('messages', dict(action='update' if mid else 'create',
                                                id=mid, title=title, body=body))
        saved = response['result']['id']
        self.messages = [m for m in self.messages if m.id != saved]
        self.messages.insert(0, DisplayMessage(saved, title, body, author, when))
        return saved

    def delete_message(self, mid):
        self.request('messages', dict(action='delete', id=mid))
        self.messages = [m for m in self.messages if m.id != mid]
