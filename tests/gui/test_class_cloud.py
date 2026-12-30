"""V2 同一窗口的云端模式回归，使用临时 SQLite，不连接真实学校。"""
from datetime import date, timedelta

import pytest

from core.models import OndutyEntry
from data.sqlite_repo import SqliteRepository
from services.class_cloud import Cloud, KEY, import_payload, school_certificate, valid_server
from ui.window.cloud_settings import CloudLists, CloudEditor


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
    editor = CloudEditor(cloud, 'onduty', None, None)
    qtbot.addWidget(editor)
    editor.show()
    cloud.receive(200, snapshot(edit_today_onduty=False))
    assert not editor.isVisible()


def test_sparse_times_survive_both_editors(qtbot, cloud):
    data = snapshot(edit_today_lesson_times=True, edit_weekly_lesson_times=True)
    cloud.receive(200, data)
    editor = CloudEditor(cloud, 'lesson-times', None, None)
    qtbot.addWidget(editor)
    calls = []
    editor.send = calls.append
    editor.save()
    assert calls[-1]['rows'] == data['lesson_times']
    weekly = [dict(data['lesson_times'][0], weekday=3)]

    def request(route, body, callback):
        if body is None:
            callback(200, dict(revision=1, rows=weekly))
        else:
            calls.append(body)

    cloud.device = request
    dialog = CloudLists(cloud, 'weekly_lesson_times', None)
    qtbot.addWidget(dialog)
    dialog.save()
    assert calls[-1]['rows'] == weekly


def test_roster_requested_only_when_editing(qtbot, cloud):
    cloud.receive(200, snapshot(edit_students=True))
    calls = []

    def request(route, body, callback):
        calls.append((route, body))
        if body is None:
            callback(200, dict(revision=1, rows=[dict(id='one', name='云端学生')]))

    cloud.device = request
    dialog = CloudLists(cloud, 'students', None)
    qtbot.addWidget(dialog)
    assert calls == [('edit/students', None)]
    dialog.save()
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
