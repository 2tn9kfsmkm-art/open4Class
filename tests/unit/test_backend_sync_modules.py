"""后端同步独立模块测试（不启动 Qt 窗口、不接真实网络）。"""

from __future__ import annotations

import json
import threading
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from core.models import OndutyEntry
from data.sqlite_repo import SqliteRepository
from services import backend_sync
from services.backend_sync import (
    DisplaySnapshot,
    SyncError,
    SyncFormatError,
    SyncHttpError,
    normalize_server_url,
)
from services.sync_apply import (
    apply_display_snapshot,
    merge_cloud_settings,
    snapshot_to_changes,
)
from services.sync_import import build_import_payload
from services.sync_policy import (
    CAPABILITIES,
    CAP_EDIT_TODAY_ONDUTY,
    can_edit,
    normalize_policy,
)


def _snapshot(**overrides) -> DisplaySnapshot:
    values = dict(
        revision=7,
        date="2026-12-24",
        weekday=4,
        class_info={"id": "c1", "name": "测试班", "short_name": "测班", "school": "测试中学", "grade": "高二"},
        classlist=((1, "语文"), (2, "")),
        lesson_times=(("07:40", "08:20"), ("08:30", "09:10")),
        onduty=(
            {"slot_index": 1, "student_name": "张三", "job": "扫"},
            {"slot_index": 2, "student_name": "李四", "job": "擦"},
        ),
        messages=(
            {"id": "m2", "title": "新消息", "body": "正文 2", "author": "老师",
             "created_at": "2026-12-24 02:00:00.000Z", "updated_at": "2026-12-24 02:00:00.000Z"},
            {"id": "m1", "title": "旧消息", "body": "正文 1", "author": "",
             "created_at": "2026-12-23 02:00:00.000Z", "updated_at": "2026-12-23 02:00:00.000Z"},
        ),
        settings={
            "onduty_jobs": ["扫", "擦"], "onduty_daily_template": ["扫", "擦"],
            "countdowns": [{"label": "期末", "date": "2027-01-10"}],
            "theme_color": "#123456", "reminders": [], "reminder_sound": True,
            "reminders_paused": False,
        },
        policy={"edit_today_onduty": True},
        raw={},
    )
    values.update(overrides)
    return DisplaySnapshot(**values)


def test_policy_defaults_to_deny_and_reads_true():
    policy = normalize_policy(None)
    assert set(policy) == set(CAPABILITIES)
    assert all(v is False for v in policy.values())
    assert can_edit({"edit_today_onduty": True}, CAP_EDIT_TODAY_ONDUTY) is True
    assert can_edit({}, CAP_EDIT_TODAY_ONDUTY) is False
    assert can_edit({"edit_today_onduty": "yes"}, CAP_EDIT_TODAY_ONDUTY) is True
    assert can_edit({"edit_today_onduty": True}, "unknown") is False
    assert can_edit(None, CAP_EDIT_TODAY_ONDUTY) is False


def test_normalize_server_url_requires_https_for_lan():
    assert normalize_server_url("http://127.0.0.1:8090/") == "http://127.0.0.1:8090"
    assert normalize_server_url("https://school.local:443/path/") == "https://school.local/path"
    assert normalize_server_url("school.local:8090") == "https://school.local:8090"
    with pytest.raises(SyncError):
        normalize_server_url("http://192.168.1.10:8090")
    with pytest.raises(SyncError):
        normalize_server_url("http://user:pass@127.0.0.1:8090")
    with pytest.raises(SyncError):
        normalize_server_url("")


def test_snapshot_to_changes_maps_slot_index_and_messages():
    changes = snapshot_to_changes(_snapshot())
    assert changes.day == date(2026, 12, 24)
    assert changes.weekday == 4
    assert changes.classlist == ((1, "语文"), (2, ""))
    assert changes.lesson_times == (("07:40", "08:20"), ("08:30", "09:10"))
    # 服务端 1 基 -> 本地 0 基
    assert changes.onduty[0] == OndutyEntry(date(2026, 12, 24), 0, "张三", "扫")
    assert changes.onduty[1].slot == 1
    assert [m.title for m in changes.messages] == ["新消息", "旧消息"]
    assert changes.messages[0].author == "老师"
    assert changes.messages[0].body == "正文 2"
    assert isinstance(changes.messages[0].created_at, datetime)


def test_merge_cloud_settings_preserves_device_local_keys():
    local = {
        "class_short_name": "旧短名", "class_full_name": "旧全名", "school_name": "旧学校",
        "apps": [{"name": "WPS", "path": "C:/wps.exe"}],
        "auto_check_update": True, "cloud_server": "https://old", "today_weekday": {"date": "x", "weekday": 1},
        "theme_color": "#000000", "reminders": [{"id": "local"}],
    }
    merged = merge_cloud_settings(local, _snapshot())
    # 云端字段被覆盖
    assert merged["class_short_name"] == "测班"
    assert merged["class_full_name"] == "测试班"
    assert merged["school_name"] == "测试中学"
    assert merged["theme_color"] == "#123456"
    assert merged["reminders"] == []
    assert merged["reminder_sound"] is True
    assert merged["countdowns"] == [{"label": "期末", "date": "2027-01-10"}]
    # 设备本地字段原样保留
    assert merged["apps"] == local["apps"]
    assert merged["auto_check_update"] is True
    assert merged["cloud_server"] == "https://old"
    assert merged["today_weekday"] == local["today_weekday"]
    # 输入不被修改
    assert local["class_short_name"] == "旧短名"
    assert local["theme_color"] == "#000000"


def test_apply_display_snapshot_writes_local_sqlite(tmp_dir):
    repo = SqliteRepository(str(tmp_dir / "classmanager.db"))
    try:
        repo.replace_students(["旧甲"])
        repo.replace_courses(["旧课"])
        repo.save_classlist_template([(4, 1, "旧课")])
        repo.replace_lesson_times({4: [("06:00", "06:40")]})
        repo.replace_onduty([OndutyEntry(date(2026, 1, 1), 0, "旧甲", "扫")])
        repo.add_message("旧消息", "旧正文", "", datetime(2026, 1, 1, 8, 0, 0))

        changes = apply_display_snapshot(repo, _snapshot())
        assert changes.day == date(2026, 12, 24)

        # 今天课表（override）：包含空节占位
        assert repo.get_classlist_for_date(date(2026, 12, 24)) == ["语文", ""]
        # 该星期作息：周五（weekday=4）被快照的生效作息覆盖
        assert repo.list_lesson_times()[4] == [("07:40", "08:20"), ("08:30", "09:10")]
        # 值日：本地只保留快照当天，且 slot_index 转成 0 基
        assert repo.list_onduty() == [
            OndutyEntry(date(2026, 12, 24), 0, "张三", "扫"),
            OndutyEntry(date(2026, 12, 24), 1, "李四", "擦"),
        ]
        # 消息：整体替换为服务端纯文本消息
        titles = [m.title for m in repo.list_messages()]
        assert titles == ["新消息", "旧消息"]
        assert repo.list_messages()[0].body == "正文 2"

        # 名单/课程保留给后续接入层决定（模块不偷偷删本地旧名单）
        assert repo.list_students() == ["旧甲"]

        # 重复应用同一快照是幂等的
        apply_display_snapshot(repo, _snapshot())
        assert repo.get_classlist_for_date(date(2026, 12, 24)) == ["语文", ""]
        assert len(repo.list_onduty()) == 2
        assert len(repo.list_messages()) == 2
    finally:
        repo.close()


def test_apply_empty_schedule_marks_today_override_empty(tmp_dir):
    repo = SqliteRepository(str(tmp_dir / "classmanager.db"))
    try:
        repo.save_classlist_template([(4, 1, "旧课")])
        apply_display_snapshot(repo, _snapshot(classlist=(), onduty=(), lesson_times=(), messages=()))
        assert repo.get_classlist_for_date(date(2026, 12, 24)) == [""]
        assert repo.list_onduty() == []
        assert repo.list_lesson_times().get(4, []) == []
        assert repo.list_messages() == []
    finally:
        repo.close()


def test_build_import_payload_maps_local_data(tmp_dir):
    repo = SqliteRepository(str(tmp_dir / "classmanager.db"))
    try:
        repo.replace_students(["张三", "李四"])
        repo.replace_courses(["语文", "数学"])
        repo.save_classlist_template([(1, 1, "语文"), (1, 2, "")])
        repo.save_classlist_override(date(2026, 12, 24), ["数学", ""])
        repo.replace_lesson_times({1: [("07:40", "08:20"), ("08:30", "09:10")]})
        repo.save_lesson_time_overrides(date(2026, 12, 24), [("08:00", "08:40")])
        repo.replace_onduty([
            OndutyEntry(date(2026, 12, 24), 0, "张三", "扫"),
            OndutyEntry(date(2026, 12, 24), 1, "李四", "擦"),
        ])
        repo.add_message("通知", "明天正常上课", "班主任", datetime(2026, 12, 24, 8, 0, 0))
        settings = {
            "class_full_name": "测试班", "class_short_name": "测班", "school_name": "测试中学",
            "onduty_jobs": ["扫", "擦"], "onduty_daily_template": ["扫", "擦"],
            "countdowns": [{"label": "期末", "date": "2027-01-10"}], "theme_color": "#123456",
            "reminders": [], "reminder_sound": False, "reminders_paused": False,
            "apps": [{"name": "WPS", "path": "C:/wps.exe"}],
            "auto_check_update": True, "cloud_server": "http://old", "today_weekday": None,
        }
        payload = build_import_payload(repo, settings)
        assert payload["class_info"]["name"] == "测试班"
        assert payload["class_info"]["short_name"] == "测班"
        assert payload["class_info"]["school"] == "测试中学"
        assert payload["students"] == ["张三", "李四"]
        assert set(payload["courses"]) == {"语文", "数学"}
        assert {"weekday": 1, "lesson_index": 2, "course_name": ""} in payload["classlist_template"]
        assert {"date": "2026-12-24", "lesson_index": 1, "course_name": "数学"} in payload["classlist_overrides"]
        assert payload["lesson_times"][0] == {
            "weekday": 1, "period_index": 1, "start_time": "07:40", "end_time": "08:20",
        }
        assert payload["lesson_time_overrides"] == [{
            "date": "2026-12-24", "period_index": 1, "start_time": "08:00", "end_time": "08:40",
        }]
        # 本地 0 基 -> 服务端 1 基
        assert [r["slot_index"] for r in payload["onduty"]] == [1, 2]
        assert payload["messages"][0]["title"] == "通知"
        assert payload["messages"][0]["created_at"] == "2026-12-24 08:00:00"
        # 设备本地设置不能上传
        for forbidden in ("apps", "auto_check_update", "cloud_server", "today_weekday"):
            assert forbidden not in payload["settings"]
        assert payload["settings"]["theme_color"] == "#123456"
        # reminders=None（未初始化）不上传成非法值
        payload_with_none = build_import_payload(repo, {**settings, "reminders": None})
        assert "reminders" not in payload_with_none["settings"]
    finally:
        repo.close()


class _MockHandler(BaseHTTPRequestHandler):
    records: list = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        type(self).records.append(("GET", self.path, dict(self.headers), None))
        if self.path.startswith("/api/open4class/display/snapshot"):
            body = {
                "revision": 3, "date": "2026-12-24", "weekday": 4,
                "class": {"id": "c1", "name": "测试班"}, "classlist": [],
                "lesson_times": [], "onduty": [], "messages": [], "settings": {}, "policy": {},
            }
            self._send(200, body)
        else:
            self._send(404, {"message": "not found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        body = json.loads(raw.decode("utf-8")) if raw else None
        type(self).records.append(("POST", self.path, dict(self.headers), body))
        if self.path == "/api/open4class/devices/pair":
            self._send(200, {"deviceId": "d1", "deviceToken": "o4d_abc", "classId": "c1", "className": "测试班"})
        elif self.path == "/api/open4class/display/random-pick":
            self._send(200, {"name": "张三"})
        elif self.path.startswith("/api/open4class/display/"):
            self._send(200, {"ok": True, "revision": 4})
        else:
            self._send(404, {"message": "not found"})

    def _send(self, status, payload):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def test_http_client_uses_device_header_and_pairing():
    _MockHandler.records = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _MockHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        pairing = backend_sync.pair_device(base, "ab-cd-ef", "教室一体机")
        assert pairing.device_token == "o4d_abc"
        assert pairing.class_id == "c1"
        assert pairing.class_name == "测试班"
        assert _MockHandler.records[-1][3] == {"code": "ABCDEF", "name": "教室一体机"}

        snap = backend_sync.fetch_display_snapshot(base, pairing.device_token)
        assert snap.revision == 3
        assert snap.date == "2026-12-24"
        method, path, headers, _ = _MockHandler.records[-1]
        lower_headers = {k.lower(): v for k, v in headers.items()}
        assert lower_headers.get("x-open4class-device") == "o4d_abc"
        assert "authorization" not in lower_headers

        assert backend_sync.random_pick(base, pairing.device_token) == "张三"
        res = backend_sync.save_today_onduty(base, pairing.device_token, [], date="2026-12-24")
        assert res["revision"] == 4
        method, path, headers, body = _MockHandler.records[-1]
        assert path == "/api/open4class/display/today/onduty"
        assert body["date"] == "2026-12-24"

        # 错误 token 前缀本地就拒绝，不发送请求
        count = len(_MockHandler.records)
        with pytest.raises(SyncError):
            backend_sync.fetch_display_snapshot(base, "bad-token")
        assert len(_MockHandler.records) == count
    finally:
        server.shutdown()
        server.server_close()
