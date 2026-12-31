"""V2 同一窗口的云端模式回归，使用临时 SQLite，不连接真实学校。"""
from datetime import date, timedelta

import pytest

from core.models import OndutyEntry
from data.sqlite_repo import SqliteRepository
from services.class_cloud import Cloud, KEY, import_payload, school_certificate, valid_server
from ui.window.cloud_settings import today_dialog
from services.cloud_store import CloudStore


@pytest.fixture
def cloud(qapp, tmp_path, monkeypatch):
    repo = SqliteRepository(str(tmp_path / 'room.db'))
    repo.replace_students(['本地学生'])
    repo.set_kv(KEY, {'binding': dict(server='http://127.0.0.1:8091',
                                      classId='test', deviceToken='test')})
    monkeypatch.setattr(Cloud, 'start', lambda self: None)
    client = Cloud(repo=repo)
    yield client
    client.deleteLater()
    repo.close()


def snapshot(**policy):
    return {
        'date': date.today().isoformat(), 'revision': 1, 'policy': policy,
        'class': {'id': 'test', 'school': '学校', 'name': '云端班级'},
        'settings': {}, 'classlist': [{'lesson_index': 2, 'course_name': '数学'}],
        'lesson_times': [{'period_index': 2, 'start_time': '09:00', 'end_time': '09:40'}],
        'onduty': [dict(student_name='值日生', job='扫')], 'messages': [],
    }


def test_cache_isolation_and_day_change(cloud):
    cloud.receive(200, snapshot(edit_today_onduty=True))
    assert cloud.can('edit_today_onduty')
    assert not cloud.can('edit_messages')
    cloud.receive(0, {})
    assert not cloud.can('edit_today_onduty')
    assert cloud.courses == ['', '数学']
    again = Cloud(repo=cloud.repo)
    assert again.courses == cloud.courses
    assert again.load_lesson_time_overrides(date.today())[1] == ('09:00', '09:40')
    again.snapshot['date'] = (date.today()-timedelta(days=1)).isoformat()
    again.poll = lambda: None
    again.check_day()
    assert not again.courses and not again.times and not again.snapshot
    again.local()
    assert not again.active and again.repo.list_students() == ['本地学生']


def test_other_class_and_revocation(cloud):
    obj = snapshot()
    obj['class']['id'] = 'other'
    cloud.receive(200, obj)
    assert not cloud.online and not cloud.courses
    cloud.receive(200, snapshot())
    cloud.revoke()
    assert not cloud.courses and not cloud.snapshot
    state = cloud.repo.get_kv(KEY)
    assert 'deviceToken' not in state['binding'] and 'snapshot' not in state
    assert cloud.active  # 不自动切回旧班级


def test_permission_revocation_closes_editor(qtbot, cloud):
    cloud.receive(200, snapshot(edit_today_onduty=True))
    editor = today_dialog(cloud, 'onduty')
    qtbot.addWidget(editor)
    editor.show()
    cloud.receive(200, snapshot(edit_today_onduty=False))
    assert not editor.isVisible()


def test_sparse_times_survive_both_editors(qtbot, cloud):
    data = snapshot(edit_today_lesson_times=True, edit_weekly_lesson_times=True)
    cloud.receive(200, data)
    from ui.window.table_editor import TableEditor
    calls = []
    weekly = [dict(data['lesson_times'][0], weekday=3)]

    def request(route, body, callback):
        if body is None:
            callback(200, dict(revision=1, rows=weekly))
        else:
            calls.append(body)
            callback(200, dict(revision=2))

    cloud.device = request
    cloud.poll = lambda: None
    editor = today_dialog(cloud, 'lesson-times')
    qtbot.addWidget(editor)
    assert isinstance(editor, TableEditor)
    from PySide6.QtCore import QTime
    editor.side_widget.time_edits(1)[1].setTime(QTime(9, 45))
    editor.save()
    assert calls[-1]['rows'] == [dict(data['lesson_times'][0], end_time='09:45')]
    store = CloudStore(cloud)
    store.save_times(store.load_lesson_times())
    assert calls[-1]['rows'] == weekly


def test_roster_requested_only_when_editing(qtbot, cloud):
    cloud.receive(200, snapshot(edit_students=True))
    calls = []

    def request(route, body, callback):
        calls.append((route, body))
        if body is None:
            callback(200, dict(revision=1, rows=[dict(id='one', name='云端学生')]))

        else:
            callback(200, dict(revision=2))

    cloud.poll = lambda: None
    cloud.device = request
    store = CloudStore(cloud)
    assert store.names("students") == ["云端学生"]
    assert calls == [('edit/students', None)]
    store.save_students(["云端学生"])
    assert calls[-1][1]['expectedRevision'] == 1
    assert '云端学生' not in str(cloud.repo.get_kv(KEY))


def test_migration_does_not_upload_credentials_or_local_preferences(cloud):
    cloud.repo.replace_onduty([OndutyEntry(date.today(), 0, '甲', '扫')])
    data = import_payload(cloud.repo, dict(theme_color='#123456', countdowns=[]))
    assert data['onduty'][0]['slot_index'] == 1
    assert data['students'] == ['本地学生']
    assert 'binding' not in data and 'theme_color' not in data['settings']


@pytest.mark.parametrize('url', ['http://school.example', 'https://name:pass@example.com',
                                 'https://example.com/?token=test', 'https://example.com/path'])
def test_reject_invalid_servers(url):
    assert not valid_server(url)


def test_school_lan_address_and_certificate_scope(cloud):
    assert valid_server('https://192.168.1.100:8443')
    assert not valid_server('http://192.168.1.100:8443')
    for invalid in (b'not a certificate', b'-----BEGIN PRIVATE KEY-----',
                    b'-----BEGIN CERTIFICATE-----\ninvalid\n-----END CERTIFICATE-----'):
        with pytest.raises(ValueError):
            school_certificate(invalid)
    called = []
    cloud.request('http://127.0.0.1:8091', 'open4class/devices/pair', {},
                  lambda status, obj: called.append(status), ca='invalid')
    assert called == [0]
    failures = []
    cloud.pair('https://192.168.1.100:8443', '123456',
               lambda ok, reason: failures.append((ok, reason)), ca='invalid')
    assert not failures[0][0] and '证书' in failures[0][1]


@pytest.mark.parametrize("revision", [1, 2])
def test_invalid_snapshot_does_not_replace_offline_data(cloud, revision):
    cloud.receive(200, snapshot(edit_messages=True))
    previous = cloud.repo.get_kv(KEY)
    broken = snapshot(edit_messages=True)
    broken.update(revision=revision, messages=[dict(id="missing-fields", updated_at="test")])
    cloud.receive(200, broken)
    assert cloud.repo.get_kv(KEY) == previous
    assert not cloud.can("edit_messages")
    assert cloud.courses == ["", "数学"]


def test_qt_sync_transport(qtbot, cloud):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    from services.backend_sync import MAX_RESPONSE_BYTES

    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            calls.append((self.path, self.headers.get("Authorization"),
                          self.headers.get("X-Open4Class-Device")))
            redirect = self.path.endswith("/redirect")
            self.send_response(302 if redirect else 200)
            if redirect:
                self.send_header("Location", "/unexpected")
            self.end_headers()
            try:
                if self.path.endswith("/big"):
                    self.wfile.write(b" " * MAX_RESPONSE_BYTES)
                self.wfile.write(b'{"ok":true}')
            except ConnectionError:
                pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.do_GET()

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/"
            def send(route, user=False):
                results = []
                cloud.request(url, route, {} if user else None,
                              lambda code, data: results.append((code, data)),
                              user=user, token="teacher" if user else "device")
                qtbot.waitUntil(lambda: bool(results), timeout=5000)
                return results[0]

            assert send("snapshot") == (200, {"ok": True})
            assert send("import", True) == (200, {"ok": True})
            assert send("redirect")[0] == 0
            assert send("big")[0] == 0
            assert calls == [("/api/snapshot", None, "device"),
                             ("/api/import", "teacher", None),
                             ("/api/redirect", None, "device"),
                             ("/api/big", None, "device")]
        finally:
            server.shutdown()
            thread.join()


def test_bad_cached_snapshot_keeps_pairing(cloud):
    cloud.repo.set_kv(KEY, dict(cloud.state, snapshot={"class": None}))
    again = Cloud(repo=cloud.repo)
    assert again.active and not again.snapshot
    again.receive(200, snapshot())
    assert again.online and again.courses == ["", "数学"]
    again.deleteLater()


def test_weekly_grant_restores_original_tab(qtbot, cloud):
    from PySide6.QtWidgets import QWidget
    from ui.window.settings_window import SettingsDialog
    cloud.receive(200, snapshot())
    parent = QWidget()
    parent.cloud = cloud
    qtbot.addWidget(parent)
    settings = SettingsDialog(parent)
    assert settings.general_widget.full_le.text() == '云端班级'
    assert not settings.general_widget.full_le.isEnabled()
    assert settings._nav_items['课程'].isHidden()
    cloud.receive(200, snapshot(edit_weekly_classlist=True, edit_weekly_lesson_times=True))
    assert not settings._nav_items['课程'].isHidden()
    assert not settings._nav_items['作息'].isHidden()
    assert not settings.course_widget.course_list.isEnabled()
    assert settings.course_widget.table_view.isEnabled()
    cloud.device = lambda route, body, done: done(200, dict(revision=1, rows=[]))
    settings.navigation.setCurrentItem(settings._nav_items['课程'])
    assert settings.course_widget.cloud_store
    cloud.receive(200, snapshot())
    assert settings._nav_items['课程'].isHidden()
    assert settings._current_name == '班级同步'


def settings_for(qtbot, cloud):
    from PySide6.QtWidgets import QWidget
    from ui.window.settings_window import SettingsDialog
    parent = QWidget()
    parent.cloud = cloud
    qtbot.addWidget(parent)
    return parent, SettingsDialog(parent)


def test_settings_local_then_bound_then_unbound(qtbot, cloud):
    cloud.local()
    parent, settings = settings_for(qtbot, cloud)
    local_name = settings.general_widget.full_le.text()
    assert settings.general_widget.full_le.isEnabled()
    cloud.state = {'binding': dict(server='http://127.0.0.1:8091', classId='test', deviceToken='test')}
    data = snapshot(edit_weekly_lesson_times=True)
    data['class']['short_name'] = '七四'
    cloud.receive(200, data)
    assert settings.general_widget.full_le.text() == '云端班级'
    assert not hasattr(settings.general_widget, 'short_le')
    assert settings._nav_items['课程'].isHidden()
    assert not settings._nav_items['作息'].isHidden()
    cloud.local()
    assert settings.general_widget.full_le.isEnabled()
    assert settings.general_widget.full_le.text() == local_name
    assert not settings._nav_items['课程'].isHidden()


def test_cloud_pages_save_sequentially_without_rebasing_external_edits(qtbot, cloud):
    data = snapshot(edit_countdowns=True, edit_weekly_lesson_times=True)
    cloud.receive(200, data)
    cloud.poll = lambda: None
    writes = []

    def request(route, body, callback):
        if body is None:
            callback(200, dict(revision=1, rows=[]))
        else:
            writes.append((route, body['expectedRevision']))
            callback(200, dict(revision=1+len(writes)))

    cloud.device = request
    parent, settings = settings_for(qtbot, cloud)
    for name in ('作息', '倒计时'):
        settings.navigation.setCurrentItem(settings._nav_items[name])
    settings.countdown_widget.enabled_cb.setChecked(False)
    assert settings._save_page('作息', settings.schedule_widget)
    assert settings._save_page('倒计时', settings.countdown_widget)
    assert writes == [('weekly/lesson-times', 1), ('edit/countdowns', 2)]
    settings.countdown_widget.enabled_cb.setChecked(True)
    cloud.receive(200, dict(data, revision=7))
    settings._load_cloud_page('倒计时')
    assert settings.countdown_widget.cloud_store.revision == 3
    assert settings.countdown_widget.enabled_cb.isChecked()
    settings._load_cloud_page('倒计时', force=True)
    assert settings.countdown_widget.cloud_store.revision == 7
    assert not settings.dirty_tabs()


def test_today_only_time_change_does_not_freeze_courses(qtbot, cloud):
    from PySide6.QtCore import QTime
    data = snapshot(edit_today_classlist=True, edit_today_lesson_times=True)
    data['classlist'].append(dict(lesson_index=4, course_name='英语'))
    cloud.receive(200, data)
    writes = []

    def request(route, body, callback):
        if body is None:
            rows = data['lesson_times'] if route == 'edit/today' else [dict(name='数学'), dict(name='英语')]
            callback(200, dict(revision=1, rows=rows))
        else:
            writes.append((route, body))
            callback(200, dict(revision=2))

    cloud.device = request
    cloud.poll = lambda: None
    dialog = today_dialog(cloud, 'classlist')
    qtbot.addWidget(dialog)
    dialog.save()
    assert not writes
    assert dialog.side_widget.collect()[3] == ('00:00', '00:00')
    dialog.side_widget.time_edits(1)[1].setTime(QTime(9, 50))
    dialog.save()
    assert len(writes) == 1
    assert writes[0][0] == 'today/lesson-times'
    assert writes[0][1]['rows'] == [dict(data['lesson_times'][0], end_time='09:50')]


def test_explicit_reset_can_remove_identical_override(qtbot, cloud):
    data = snapshot(edit_today_lesson_times=True)
    data['time_source'] = 'override'
    cloud.receive(200, data)
    writes = []

    def request(route, body, callback):
        if body is not None:
            writes.append(body)
        callback(200, dict(revision=1, rows=data['lesson_times']))

    cloud.device = request
    cloud.poll = lambda: None
    dialog = today_dialog(cloud, 'lesson-times')
    qtbot.addWidget(dialog)
    dialog.side_widget.reset_btn.click()
    dialog.save()
    assert writes[0]['reset'] is True


def test_rollcall_offline_and_unbind(cloud):
    cloud.receive(200, dict(snapshot(), rollcall=['李四']))
    cloud.device = lambda *a: pytest.fail('点名不应请求服务器')
    cloud.receive(0, {})
    assert cloud.pick_student() == '李四'
    assert Cloud(repo=cloud.repo).pick_student() == '李四'
    assert not cloud.can('edit_students')
    cloud.receive(200, dict(snapshot(), rollcall=['王五']))
    assert cloud.pick_student() == '王五'
    cloud.receive(200, dict(snapshot(), rollcall=[]))
    assert cloud.pick_student() == '无学生'
    cloud.local()
    assert cloud.rollcall_names() is None
    assert cloud.repo.list_students() == ['本地学生']


def test_weekends_and_duty_names(cloud):
    cloud.receive(200, dict(snapshot(edit_today_onduty=True, edit_weekly_classlist=True),
                            rollcall=['张三', '李四']))
    store = CloudStore(cloud)
    assert store.names('students') == ['张三', '李四']
    store.lists['weekly_classlist'] = [dict(weekday=7, lesson_index=2, course_name='语文')]
    assert store.load_classlist().iloc[1, 6] == '语文'


def test_disabled_countdowns_migrate(cloud):
    cfg = dict(countdowns_enabled=False, countdowns=[dict(label='考试', date='2028-01-01', enabled=False)],
               onduty_jobs=['扫'], reminders_paused=True)
    assert import_payload(cloud.repo, cfg)['settings'] == cfg
