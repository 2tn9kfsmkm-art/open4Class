"""把现有 open4Class v2.0 本机数据整理成服务端导入 payload（独立模块）。

只负责读现有 Repository / settings 并生成可上传的结构，不直接改本地数据，
也不接入首次向导/设置界面。服务端 ``POST /api/open4class/manage/import``
只接受空班级（owner 调用），避免覆盖已有云端数据。
"""

from __future__ import annotations

import json
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any

from services.backend_sync import normalize_server_url

__all__ = [
    "ImportError", "build_import_payload", "upload_import",
]

CLOUD_SETTING_KEYS = (
    "onduty_jobs", "onduty_daily_template", "countdowns", "theme_color",
    "reminders", "reminder_sound", "reminders_paused",
)


class ImportError(Exception):
    """本地数据整理/上传失败；message 可直接展示。"""


def _settings_subset(settings: dict) -> dict:
    result: dict = {}
    for key in CLOUD_SETTING_KEYS:
        if key not in settings:
            continue
        value = settings[key]
        # 客户端首次运行 reminders=None 表示“还没初始化模板”，不要上传成非法值。
        if key == "reminders" and value is None:
            continue
        result[key] = value
    return result


def build_import_payload(repo, settings: dict) -> dict:
    """从本地 Repository + settings 生成服务端导入 payload。

    约定：
    - students/courses 用名称数组；
    - 课表/作息用行对象（与服务端 /manage 保存接口同形）；
    - onduty 的 slot_index 从本地 0 基转成服务端 1 基；
    - 只包含班级云端数据，不包含 apps / auto_check_update / cloud_server 等本机字段。
    """
    settings = settings if isinstance(settings, dict) else {}
    students = list(repo.list_students())
    courses = list(repo.list_courses())
    template = [
        {"weekday": int(w), "lesson_index": int(i), "course_name": str(name or "")}
        for (w, i), name in sorted(repo.get_classlist_template().items())
    ]
    lesson_times = []
    for weekday, slots in sorted(repo.list_lesson_times().items()):
        for idx, (start, end) in enumerate(slots, start=1):
            lesson_times.append({
                "weekday": int(weekday), "period_index": idx,
                "start_time": str(start), "end_time": str(end),
            })
    onduty = []
    for entry in repo.list_onduty():
        onduty.append({
            "date": entry.date.isoformat(),
            "slot_index": int(entry.slot) + 1,
            "student_name": entry.student or "",
            "job": entry.job or "",
        })
    messages = []
    for msg in repo.list_messages():
        created = msg.created_at
        if isinstance(created, datetime):
            created_text = created.strftime("%Y-%m-%d %H:%M:%S")
        else:
            created_text = str(created or "")
        messages.append({
            "title": msg.title or "", "body": msg.body or "",
            "author": msg.author or "", "created_at": created_text,
        })
    class_info = {
        "name": str(settings.get("class_full_name") or ""),
        "short_name": str(settings.get("class_short_name") or ""),
        "school": str(settings.get("school_name") or ""),
    }
    return {
        "class_info": class_info,
        "settings": _settings_subset(settings),
        "students": students,
        "courses": courses,
        "classlist_template": template,
        "classlist_overrides": list(repo.list_all_classlist_overrides()),
        "lesson_times": lesson_times,
        "lesson_time_overrides": list(repo.list_all_lesson_time_overrides()),
        "onduty": onduty,
        "messages": messages,
    }


def upload_import(
    server_url: str,
    teacher_token: str,
    class_id: str,
    payload: dict,
    *,
    timeout: float = 30.0,
    ca_file: str | None = None,
) -> dict:
    """用教师登录 token 调用 ``/api/open4class/manage/import``。"""
    token = str(teacher_token or "").strip()
    if not token:
        raise ImportError("缺少教师登录凭证")
    base = normalize_server_url(server_url)
    url = f"{base}/api/open4class/manage/import"
    body = {"classId": str(class_id or ""), "data": payload}
    data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    headers = {
        "Authorization": token,
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "open4Class-SyncModule/0.1",
    }
    try:
        context = ssl.create_default_context(cafile=ca_file or None)
    except ssl.SSLError as exc:
        raise ImportError("无法加载内部 CA 证书") from exc
    opener = urllib.request.build_opener(
        _NoRedirect(), urllib.request.HTTPSHandler(context=context)
    )
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = response.read(4 * 1024 * 1024)
            status = int(response.status)
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        raw = exc.read(512 * 1024)
    except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, ssl.SSLError) or "CERTIFICATE_VERIFY_FAILED" in str(reason).upper():
            raise ImportError("TLS 证书校验失败，请确认服务器证书或内部 CA 已配置") from exc
        raise ImportError("无法连接服务器，请检查地址和网络") from exc
    try:
        parsed = json.loads(raw.decode("utf-8")) if raw else {}
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ImportError("服务器返回的不是 JSON（HTTP %s）" % status) from exc
    if not isinstance(parsed, dict):
        raise ImportError("服务器返回格式不正确")
    if not 200 <= status < 300:
        raise ImportError(str(parsed.get("message") or ("导入失败（HTTP %s）" % status)))
    return parsed


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None
