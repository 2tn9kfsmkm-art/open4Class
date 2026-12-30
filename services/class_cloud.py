"""V2 班级同步。设备状态及快照在同一个 SQLite 事务提交，离线班级表保持独立。"""
import base64
import json
import sqlite3
from datetime import date, datetime
from types import SimpleNamespace

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkRequest, QNetworkReply, QSslCertificate

KEY = 'open4class.cloud.v1'


def repository():
    from data.store import shared_store
    return shared_store()._repo


def cloud_enabled():
    return bool(repository().get_kv(KEY, {}).get('binding'))


def valid_server(url):
    u = QUrl(url, QUrl.StrictMode)
    return (u.isValid() and u.host() and not u.userInfo() and not u.hasQuery()
            and not u.hasFragment() and not u.path().strip('/')
            and (u.scheme() == 'https' or (u.scheme() == 'http' and
                 u.host() in ('127.0.0.1', 'localhost', '::1'))))


def school_certificate(pem):
    """只接收控制面板导出的单份公开证书。"""
    if (len(pem) > 32768 or not pem.strip().startswith(b'-----BEGIN CERTIFICATE-----')
            or not pem.strip().endswith(b'-----END CERTIFICATE-----')
            or pem.count(b'-----BEGIN') != 1):
        raise ValueError('请选择控制面板导出的学校公开证书')
    cert = QSslCertificate(pem)
    if cert.isNull() or not cert.isSelfSigned() or cert.isBlacklisted():
        raise ValueError('学校证书无效')
    return cert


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

    def periods(rows, key, value, empty):
        indexed = {row[key]: value(row) for row in rows}
        if any(not 1 <= i <= 50 for i in indexed):
            raise ValueError('节次超出范围')
        return [indexed.get(i, empty) for i in range(1, max(indexed, default=0)+1)]

    courses = periods(snapshot['classlist'], 'lesson_index', lambda r: r['course_name'], '')
    times = periods(snapshot['lesson_times'], 'period_index',
                    lambda r: (r['start_time'], r['end_time']), ('00:00', '00:00'))
    duty = [(r['student_name'] + ' ' + r['job']).strip() for r in snapshot['onduty']]
    messages = [SimpleNamespace(
        id=m['id'], title=m['title'], body=m['body'], author=m['author'],
        created_at=datetime.fromisoformat(m['created_at'].replace('Z', '+00:00')).astimezone()
    ) for m in snapshot['messages']]
    data = {
        'model_classlist_today': PandasQItemModel(data=DataFrame({'课程': courses})),
        'model_onduty_today': PandasQItemModel(data=DataFrame({'值日': duty})),
        'messages': messages,
    }
    info = snapshot['class']
    settings = dict(school_name=info['school'], class_full_name=info['name'],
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
        if not valid_server(server):
            done(0, {})
            return
        req = QNetworkRequest(QUrl(server + '/api/' + route))
        binding = self.state.get('binding', {})
        if ca is None and binding.get('server') == server:
            ca = binding.get('ca')
        if ca:
            try:
                if req.url().scheme() != 'https':
                    raise ValueError()
                config = req.sslConfiguration()
                config.setCaCertificates([school_certificate(ca.encode('ascii'))])
                req.setSslConfiguration(config)
            except (ValueError, AttributeError):
                done(0, {'message': '请检查学校证书和 HTTPS 地址。'})
                return
        req.setTransferTimeout(10000)
        req.setAttribute(QNetworkRequest.RedirectPolicyAttribute, QNetworkRequest.ManualRedirectPolicy)
        if token:
            req.setRawHeader(b'Authorization' if user else b'X-Open4Class-Device', token.encode())
        if body is None:
            reply = self.net.get(req)
        else:
            req.setRawHeader(b'Content-Type', b'application/json')
            reply = self.net.post(req, json.dumps(body, ensure_ascii=False).encode())
        generation = self.generation

        def finish():
            reply.deleteLater()
            if generation != self.generation:
                return
            status = reply.attribute(QNetworkRequest.HttpStatusCodeAttribute)
            try:
                obj = json.loads(bytes(reply.readAll()))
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
                self.settings.update(class_full_name=obj['class']['name'], school_name=obj['class']['school'])
            brand = obj.get('brand') or {}
            self.settings['theme_color'] = readable_accent(brand.get('color', '#215795'))
            if brand.get('logo'):
                self.logo.loadFromData(base64.b64decode(brand['logo'].split(',', 1)[-1]), 'PNG')
        if not self.snapshot:
            self.data = display_data(empty)[0]
        self.changed.emit()

    def poll(self):
        if not self.active or self.pending or not self.state['binding'].get('deviceToken'):
            return
        brand = (self.state.get('snapshot') or {}).get('brand') or {}
        self.pending = self.device('snapshot?brand=' + brand.get('version', ''), None, self.receive)

    def receive(self, status, obj):
        self.pending = None
        previous = self.state.get('snapshot') or {}
        try:
            if (status != 200 or obj['class']['id'] != self.state['binding']['classId']
                    or obj['date'] != date.today().isoformat()):
                raise ValueError()
            brand = obj.get('brand') or {}
            old = previous.get('brand') or {}
            if brand.get('version') == old.get('version') and 'logo' not in brand:
                brand['logo'] = old.get('logo', '')
            version = (obj['date'], obj['revision'], brand.get('version'))
            updated = (not self.snapshot or version !=
                       (previous.get('date'), previous.get('revision'), old.get('version'))
                       or obj.get('policy') != previous.get('policy')
                       or obj['onduty'] != previous.get('onduty')
                       or obj.get('invalidDuty') != previous.get('invalidDuty'))
            stamp = datetime.now().isoformat(timespec='seconds')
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
                rows = [dict(id=m['id'], updated=m['updated_at']) for m in obj['messages'][:12]]
                def received(code, result):
                    if code == 200:
                        self.ack = version
                self.device('received', dict(revision=obj['revision'], messages=rows), received)
        except (KeyError, ValueError, TypeError, IndexError, AttributeError, sqlite3.Error):
            self.online = False
            self.report('离线 · 显示今日缓存' if self.snapshot else '离线 · 等待今日数据')

    def can(self, key):
        return bool(self.online and self.snapshot and self.snapshot.get('policy', {}).get(key))

    def load_lesson_times(self):
        return {}

    def load_lesson_time_overrides(self, day):
        return self.times if self.snapshot and self.snapshot['date'] == day.isoformat() else []

    def load_classlist_for_date(self, day):
        return self.courses if self.snapshot and self.snapshot['date'] == day.isoformat() else []


def import_payload(repo, cfg):
    """只导出班务信息，保留教师端班级名称及管理员配置。"""
    from config import visible_countdowns
    return dict(
        students=repo.list_students(), courses=repo.list_courses(),
        settings=dict(countdowns=[dict(label=c['label'], date=c['date'])
                                  for c in visible_countdowns(cfg)]),
        classlist_template=[dict(weekday=w, lesson_index=i, course_name=name)
                            for (w, i), name in repo.get_classlist_template().items()],
        classlist_overrides=repo.list_classlist_overrides(),
        lesson_times=[dict(weekday=w, period_index=i, start_time=start, end_time=end)
                      for w, slots in repo.list_lesson_times().items()
                      for i, (start, end) in enumerate(slots, 1)],
        lesson_time_overrides=repo.list_time_overrides(),
        onduty=[dict(date=e.date.isoformat(), slot_index=e.slot+1, student_name=e.student, job=e.job)
                for e in repo.list_onduty()],
        messages=[dict(title=m.title, body=m.body, author=m.author)
                  for m in reversed(repo.list_messages())])
