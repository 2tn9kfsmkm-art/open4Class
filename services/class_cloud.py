"""V2 班级同步。设备状态及快照在同一个 SQLite 事务提交，离线班级表保持独立。"""
import base64
import json
import sqlite3
from datetime import date, datetime

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from services.backend_sync import MAX_RESPONSE_BYTES, school_certificate, send_request, valid_server
from services.sync_apply import snapshot_to_changes
from services.sync_import import build_import_payload as import_payload
from services.sync_policy import can_edit

KEY = 'open4class.cloud.v1'


def repository():
    from data.store import shared_store
    return shared_store()._repo


def cloud_enabled():
    return bool(repository().get_kv(KEY, {}).get('binding'))


def readable_accent(color):
    """Keep white text legible using the same rule as the teacher website."""
    rgb = [int(color[i:i+2], 16) for i in (1, 3, 5)]

    def linear(value):
        v = value / 255
        return v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4

    while sum(w * linear(v) for w, v in zip((.2126, .7152, .0722), rgb)) > .18:
        rgb = [int(v * .94) for v in rgb]
    return '#%02X%02X%02X' % tuple(rgb)


def display_data(snapshot):
    from pandas import DataFrame
    from tools.PandasQModel import PandasQItemModel

    changes = snapshot_to_changes(snapshot)
    courses, times = list(changes.classlist), list(changes.lesson_times)
    duty = [(name + ' ' + job).strip() for name, job in changes.onduty]
    data = {
        'model_classlist_today': PandasQItemModel(data=DataFrame({'课程': courses})),
        'model_onduty_today': PandasQItemModel(data=DataFrame({'值日': duty})),
        'messages': list(changes.messages),
    }
    info = snapshot['class']
    settings = dict(school_name=info['school'], class_full_name=info['name'] or info.get('short_name', ''),
                    countdowns_enabled=snapshot['settings'].get('countdowns_enabled', True),
                    countdowns=snapshot['settings'].get('countdowns', []))
    return data, courses, times, settings


class Cloud(QObject):
    changed = Signal()
    status_changed = Signal()

    def __init__(self, parent=None, repo=None):
        super().__init__(parent)
        self.repo = repo or repository()
        self.state = self.repo.get_kv(KEY, {})
        self.net = QNetworkAccessManager(self)
        self.timer = QTimer(self, interval=5000)
        self.timer.timeout.connect(self.poll)
        self.clock = QTimer(self, interval=1000)
        self.clock.timeout.connect(self.check_day)
        self.pending = None
        self.generation = 0
        self.online = False
        self.ack = None
        self.status = '本地模式'
        self.snapshot = None
        self.logo = QPixmap()
        self.data = None
        self.courses, self.times = [], []
        self.settings = None
        if self.active:
            self.status = '正在连接' if self.state['binding'].get('deviceToken') else '设备已撤销，请重新配对'
            try:
                self.apply_cached()
            except (KeyError, ValueError, TypeError, IndexError, AttributeError, OverflowError):
                # 缓存不兼容时保留配对，等待下次拉取。
                self.state.pop('snapshot', None)
                self.apply_cached()
            if self.state['binding'].get('deviceToken'):
                self.start()

    @property
    def active(self):
        return bool(self.state.get('binding'))

    def start(self):
        self.timer.start()
        self.clock.start()
        QTimer.singleShot(0, self, self.poll)

    def report(self, text):
        self.status = text
        self.status_changed.emit()

    def cancel(self):
        self.generation += 1
        for reply in self.net.findChildren(QNetworkReply):
            if reply.isRunning():
                reply.abort()
        self.pending = None

    def local(self):
        self.repo.set_kv(KEY, {})
        self.cancel()
        self.timer.stop()
        self.clock.stop()
        self.state = {}
        self.online = False
        self.ack = self.snapshot = self.settings = self.data = None
        self.logo = QPixmap()
        self.courses, self.times = [], []
        self.report('本地模式')
        self.changed.emit()

    def request(self, server, route, body, done, *, token=None, user=False, ca=None):
        binding = self.state.get('binding', {})
        if ca is None and binding.get('server') == server:
            ca = binding.get('ca')
        try:
            reply = send_request(self.net, server, route, body, token=token, user=user, ca=ca)
        except ValueError as exc:
            done(0, {'message': str(exc)})
            return
        # 限制实际解压后的字节数，分块传输也生效。
        payload = bytearray()
        reply.setReadBufferSize(65536)

        def collect():
            if len(payload) <= MAX_RESPONSE_BYTES:
                payload.extend(bytes(reply.read(MAX_RESPONSE_BYTES + 1 - len(payload))))
            if len(payload) > MAX_RESPONSE_BYTES and reply.isRunning():
                reply.abort()

        reply.readyRead.connect(collect)
        generation = self.generation

        def finish():
            reply.deleteLater()
            if generation != self.generation:
                return
            status = reply.attribute(QNetworkRequest.HttpStatusCodeAttribute)
            if reply.isOpen():
                collect()
            if len(payload) > MAX_RESPONSE_BYTES:
                done(0, {'message': '服务器响应过大，请检查班级数据。'})
                return
            if status and 300 <= status < 400:
                done(0, {'message': '服务器要求跳转，请直接填写最终服务器地址。'})
                return
            try:
                obj = json.loads(payload)
                if not isinstance(obj, dict):
                    raise ValueError()
            except (TypeError, ValueError):
                obj = {}
                if status == 200:
                    status = 0
            if reply.error() == QNetworkReply.SslHandshakeFailedError:
                obj = {'message': 'HTTPS 验证失败，请核对学校证书、服务器地址和电脑时间。'}
            done(status, obj)

        reply.finished.connect(finish)
        return reply

    def pair(self, server, code, done, *, ca=''):
        def paired(status, result):
            if status != 200 or not result.get('deviceToken') or not result.get('classId'):
                error = '请求过于频繁，请稍后重试' if status == 429 else '请核对服务器地址和配对码'
                done(False, result.get('message', error) if not status else error)
                return
            binding = dict(server=server, classId=result['classId'], deviceToken=result['deviceToken'])
            if ca:
                binding['ca'] = ca
            try:
                self.repo.set_kv(KEY, {'binding': binding})
            except sqlite3.Error:
                done(False, '保存配对失败，请在教师端撤销该设备')
                return
            self.cancel()
            self.state = {'binding': binding}
            self.ack = None
            self.online = False
            self.report('正在同步')
            self.apply_cached()
            self.start()
            done(True, '')
        return self.request(server, 'open4class/devices/pair',
                            {'code': code, 'name': 'V2 教室端'}, paired, ca=ca)

    def device(self, route, body, done):
        binding = self.state['binding']
        def handle(status, obj):
            if status == 401 or (status == 403 and route.startswith('snapshot')):
                self.revoke()
                return
            done(status, obj)
        return self.request(binding['server'], 'open4class/display/' + route,
                            body, handle, token=binding['deviceToken'])

    def revoke(self):
        self.cancel()
        self.timer.stop()
        self.state = {'binding': {'server': self.state['binding']['server']}}
        self.online = False
        self.ack = None
        self.apply_cached()
        self.report('设备已撤销，请在设置中重新配对')
        try:
            self.repo.set_kv(KEY, self.state)
        except sqlite3.Error:
            self.report('设备已撤销，本机缓存清理失败')

    def check_day(self):
        if self.snapshot and self.snapshot['date'] != date.today().isoformat():
            self.online = False
            self.report('等待今日数据')
            self.apply_cached()
            self.poll()

    def apply_cached(self, prepared=None):
        obj = self.state.get('snapshot') or {}
        self.snapshot = None
        empty = {'class': {'name': '', 'school': ''}, 'settings': {},
                 'classlist': [], 'lesson_times': [], 'onduty': [], 'messages': []}
        self.courses, self.times = [], []
        self.settings = dict(class_full_name='云端班级', school_name='', countdowns=[])
        self.logo = QPixmap()
        if obj and obj['class']['id'] == self.state['binding'].get('classId'):
            if obj['date'] == date.today().isoformat():
                self.data, self.courses, self.times, self.settings = prepared or display_data(obj)
                self.snapshot = obj
            else:
                self.settings.update(class_full_name=obj['class']['name'] or obj['class'].get('short_name', ''), school_name=obj['class']['school'])
            brand = obj.get('brand') or {}
            self.settings['theme_color'] = readable_accent(brand.get('color', '#215795'))
            if brand.get('logo'):
                self.logo.loadFromData(base64.b64decode(brand['logo'].split(',', 1)[-1]), 'PNG')
        if not self.snapshot:
            self.data = display_data(empty)[0]
        self.changed.emit()

    def rollcall_names(self):
        # 与课表的日期无关，跨天仍可点名。换班、解绑、撤销都会替换整个绑定。
        obj = self.state.get('snapshot') or {}
        binding = self.state.get('binding') or {}
        if (not binding.get('deviceToken') or
                obj.get('class', {}).get('id') != binding.get('classId')):
            return None
        return obj.get('rollcall')

    def pick_student(self):
        from random import choice
        names = self.rollcall_names()
        if names is None:
            if self.online and self.snapshot:  # 兼容未升级的服务器
                from services.cloud_store import CloudStore
                return CloudStore(self).request('random-pick', {}).get('name')
            return '请先联网同步名单'
        return choice(names) if names else '无学生'

    def poll(self):
        if not self.active or self.pending or not self.state['binding'].get('deviceToken'):
            return
        brand = (self.state.get('snapshot') or {}).get('brand') or {}
        self.pending = self.device('snapshot?rollcall=1&brand=' + brand.get('version', ''), None, self.receive)

    def receive(self, status, obj):
        self.pending = None
        previous = self.state.get('snapshot') or {}
        try:
            if (status != 200 or obj['class']['id'] != self.state['binding']['classId']
                    or obj['date'] != date.today().isoformat()):
                raise ValueError()
            if 'rollcall' in obj:
                names = obj['rollcall']
                if not isinstance(names, list) or any(not isinstance(n, str) or not n.strip() for n in names):
                    raise ValueError('无效点名名单')
            brand = dict(obj.get('brand') or {})
            old = previous.get('brand') or {}
            if brand.get('version') == old.get('version') and 'logo' not in brand:
                brand['logo'] = old.get('logo', '')
            obj = dict(obj, brand=brand)
            version = (obj['date'], obj['revision'], brand.get('version'))
            # 生成时间每次轮询都会变，只比较影响展示与授权的内容。
            fields = ('date', 'revision', 'brand', 'class', 'classlist', 'lesson_times',
                      'onduty', 'invalidDuty', 'messages', 'settings', 'policy',
                      'schedule_source', 'time_source', 'rollcall')
            updated = not self.snapshot or any(obj.get(k) != previous.get(k) for k in fields)
            stamp = datetime.now().isoformat(timespec='seconds')
            # 缓存提交前校验回执字段，避免坏通知替换上一份可用快照。
            rows = [dict(id=m['id'], updated=m['updated_at']) for m in obj['messages'][:200 if 'rollcall' in obj else 12]]
            if updated:
                prepared = display_data(obj)
                if brand.get('logo'):
                    base64.b64decode(brand['logo'].split(',', 1)[-1], validate=True)
                readable_accent(brand.get('color', '#215795'))
            if updated or stamp[:16] != self.state.get('synced', '')[:16]:
                self.repo.set_kv(KEY, dict(self.state, snapshot=obj, synced=stamp))
            self.state.update(snapshot=obj, synced=stamp)
            self.online = True
            if updated:
                self.apply_cached(prepared)
            self.report('在线')
            if obj['messages'] and version != self.ack:
                def received(code, result):
                    if code == 200:
                        self.ack = version
                self.device('received', dict(revision=obj['revision'], messages=rows), received)
        except (KeyError, ValueError, TypeError, IndexError, AttributeError, OverflowError, sqlite3.Error):
            self.online = False
            self.report('离线 · 显示今日缓存' if self.snapshot else '离线 · 等待今日数据')

    def can(self, key):
        return bool(self.online and self.snapshot and can_edit(self.snapshot.get('policy'), key))

    def load_lesson_times(self):
        return {}

    def load_lesson_time_overrides(self, day):
        return self.times if self.snapshot and self.snapshot['date'] == day.isoformat() else []

    def load_classlist_for_date(self, day):
        return self.courses if self.snapshot and self.snapshot['date'] == day.isoformat() else []
