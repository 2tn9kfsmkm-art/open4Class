"""可选的单班消息同步。由 Qt 事件循环驱动请求，不阻塞界面。"""
from datetime import datetime
import json
import logging
import os

from PySide6.QtCore import QObject, QTimer, QUrl
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from data.store import shared_store


class ClassInbox(QObject):
    def __init__(self, window, url, key):
        super().__init__(window)
        self.window = window
        self.url = url.rstrip('/')
        self.auth = ('Bearer ' + key).encode()
        self.network = QNetworkAccessManager(self)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.poll)
        self.timer.start(0)
        if os.getenv('OPEN4CLASS_SYNC_TODAY') == '1':
            self.last_today = None
            self.uploading = False
            self.today_timer = QTimer(self)
            self.today_timer.timeout.connect(self.sync_today)
            self.today_timer.start(5000)
            QTimer.singleShot(0, self, self.sync_today)

    def sync_today(self):
        if self.uploading:
            return
        try:
            def column(key):
                return [str(v).strip() for v in self.window.data[key]._df.iloc[:, 0]]

            times = self.window._today_lesson_times() or []
            lessons = []
            for i, name in enumerate(column('model_classlist_today')):
                if name:
                    hours = '–'.join(times[i]) if i < len(times) else ''
                    lessons.append(dict(period=i + 1, name=name, hours=hours))
            duty = [r for r in column('model_onduty_today') if r and r != '暂无值日信息']
            payload = dict(day=datetime.now().date().isoformat(), lessons=lessons, duty=duty)
            if payload != self.last_today:
                self.uploading = True
                self.request('today', payload)
        except Exception:
            self.uploading = False
            logging.exception('今日安排同步失败')

    def poll(self):
        self.request('pending')

    def request(self, route, ids=None):
        req = QNetworkRequest(QUrl(self.url + '/api/' + route))
        req.setRawHeader(b'Authorization', self.auth)
        req.setTransferTimeout(8000)
        req.setAttribute(QNetworkRequest.RedirectPolicyAttribute,
                         QNetworkRequest.ManualRedirectPolicy)
        if ids is None:
            reply = self.network.get(req)
        else:
            req.setRawHeader(b'Content-Type', b'application/json')
            reply = self.network.post(req, json.dumps(ids).encode())
        reply.finished.connect(lambda: self.finish(reply, route, ids))

    def finish(self, reply, route, payload=None):
        reply.deleteLater()
        if route == 'today':
            self.uploading = False
            if reply.error() == QNetworkReply.NoError and reply.attribute(
                    QNetworkRequest.HttpStatusCodeAttribute) == 200:
                self.last_today = payload
            else:
                logging.warning('今日安排上传失败 %s', reply.errorString())
            return
        self.timer.start(5000)
        if (reply.error() != QNetworkReply.NoError or
                reply.attribute(QNetworkRequest.HttpStatusCodeAttribute) != 200):
            logging.warning('班级同步暂时失败，稍后重试 %s', reply.errorString())
            return
        if route == 'received':
            return
        try:
            rows = json.loads(bytes(reply.readAll()))
            if not rows:
                return
            store = shared_store()
            for item in rows:
                stamp = datetime.fromisoformat(item['created_at']).astimezone().replace(tzinfo=None)
                store.receive_notice(item['id'], item['title'], item['body'], item['author'], stamp)
            self.window.data['messages'] = store.load_messages()
            self.window._v2.refresh()
            self.request('received', [item['id'] for item in rows])
            self.timer.stop()
        except Exception:
            logging.exception('班级消息处理失败，稍后重试')


def start_inbox(window):
    key = os.getenv('OPEN4CLASS_DEVICE_KEY')
    if key and getattr(window, '_v2', None) is not None:
        url = os.getenv('OPEN4CLASS_SERVER', 'http://127.0.0.1:8765')
        window.class_inbox = ClassInbox(window, url, key)
