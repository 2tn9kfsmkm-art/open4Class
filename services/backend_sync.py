"""open4Class 教室展示端的同步客户端模块（独立模块，尚未接入主流程）。

职责：
- 用老师给的「服务器地址 + 6 位配对码」为这台教室端换取独立的只读设备 token；
- 拉取「当天显示所需的最小快照」（不含完整名单/历史/课程单/老师目录）；
- 在老师允许的前提下调用受权限限制的设备修改接口。

安全约定：
- 设备 token 通过 ``X-Open4Class-Device`` 请求头发送，不使用教师账号，
  也不放进 URL / 日志 / 异常消息；
- 非本机地址强制要求 https://（本地调试允许 http://127.0.0.1）；
- 不跟随 HTTP 重定向，避免 token 被转发；
- 本模块不落盘、不打印任何姓名、消息正文或 token。
"""

from __future__ import annotations

import json
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

USER_AGENT = "open4Class-SyncModule/0.1"
DEVICE_HEADER = "X-Open4Class-Device"
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}

__all__ = [
    "SyncError", "SyncNetworkError", "SyncHttpError", "SyncFormatError",
    "DevicePairing", "DisplaySnapshot", "normalize_server_url",
    "pair_device", "fetch_display_snapshot", "random_pick",
    "save_today_onduty", "save_today_classlist", "save_today_lesson_times",
    "save_weekly_classlist", "save_weekly_lesson_times", "edit_message",
]


class SyncError(Exception):
    """所有同步错误的基类；message 可直接展示给用户（不含敏感数据）。"""

    def __init__(self, message: str, *, status: int | None = None, code: str = ""):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


class SyncNetworkError(SyncError):
    """DNS / 连接 / 超时 / TLS 失败。"""


class SyncHttpError(SyncError):
    """服务器返回 4xx/5xx。"""


class SyncFormatError(SyncError):
    """服务器返回的 JSON 不符合同步协议。"""


@dataclass(frozen=True)
class DevicePairing:
    device_id: str
    device_token: str
    class_id: str
    class_name: str
    class_short_name: str = ""


@dataclass(frozen=True)
class DisplaySnapshot:
    revision: int
    date: str
    weekday: int
    class_info: dict
    classlist: tuple[tuple[int, str], ...]       # (lesson_index, course_name)
    lesson_times: tuple[tuple[str, str], ...]   # (start_time, end_time)
    onduty: tuple[dict, ...]                    # {slot_index(1基), student_name, job}
    messages: tuple[dict, ...]
    settings: dict
    policy: dict
    raw: dict
    schedule_source: str = "template"
    time_source: str = "weekly"


def _is_local_host(host: str) -> bool:
    return host.lower() in _LOCAL_HOSTS


def normalize_server_url(value: Any) -> str:
    """规范化服务器地址；非本机地址强制 https。"""
    text = str(value or "").strip()
    if not text:
        raise SyncError("请填写服务器地址")
    if "://" not in text:
        lower = text.lower()
        text = ("http://" if lower.startswith(("127.0.0.1", "localhost", "[::1]")) else "https://") + text
    parsed = urllib.parse.urlsplit(text)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.netloc:
        raise SyncError("服务器地址必须是 http:// 或 https:// 开头的完整地址")
    if parsed.username is not None or parsed.password is not None:
        raise SyncError("服务器地址不能包含用户名或密码")
    host = (parsed.hostname or "").lower()
    if not host:
        raise SyncError("服务器地址缺少主机名")
    if scheme == "http" and not _is_local_host(host):
        raise SyncError("非本机服务器必须使用 https:// 地址")
    try:
        port = parsed.port
    except ValueError as exc:
        raise SyncError("服务器地址的端口无效") from exc
    if ":" in host:
        host = f"[{host}]"
    default_port = 80 if scheme == "http" else 443
    netloc = host if port in (None, default_port) else f"{host}:{port}"
    path = "/".join(part for part in parsed.path.split("/") if part)
    if path:
        path = "/" + path
    return f"{scheme}://{netloc}{path}"


def _ssl_context(ca_file: str | None) -> ssl.SSLContext:
    # 永远校验证书；只允许用 ca_file 信任学校内部 CA，不提供跳过校验的开关。
    return ssl.create_default_context(cafile=ca_file or None)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _request_json(
    method: str,
    url: str,
    *,
    token: str = "",
    body: dict | None = None,
    timeout: float = 15.0,
    ca_file: str | None = None,
) -> dict:
    headers = {
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
        "Cache-Control": "no-store",
    }
    if token:
        headers[DEVICE_HEADER] = token
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    opener = urllib.request.build_opener(
        _NoRedirect(),
        urllib.request.HTTPSHandler(context=_ssl_context(ca_file)),
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            status = int(response.status)
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        try:
            raw = exc.read(MAX_RESPONSE_BYTES + 1)
        except Exception:  # noqa: BLE001
            raw = b""
    except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, ssl.SSLError) or "CERTIFICATE_VERIFY_FAILED" in str(reason).upper():
            raise SyncNetworkError("TLS 证书校验失败，请确认服务器证书或内部 CA 已正确配置") from exc
        raise SyncNetworkError("无法连接服务器，请检查地址和网络") from exc

    if len(raw) > MAX_RESPONSE_BYTES:
        raise SyncFormatError("服务器响应超过大小上限")
    parse_error = None
    try:
        payload = json.loads(raw.decode("utf-8")) if raw else {}
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        payload = None
        parse_error = exc
    if not isinstance(payload, dict):
        raise SyncFormatError(
            "服务器返回的不是同步接口 JSON（HTTP %s）" % status,
            status=status,
        ) from parse_error
    if not 200 <= status < 300:
        message = str(payload.get("message") or "").strip() or ("请求失败（HTTP %s）" % status)
        raise SyncHttpError(message, status=status, code=str(payload.get("data") or ""))
    return payload


def _base(server_url: str) -> str:
    return normalize_server_url(server_url)


def pair_device(
    server_url: str,
    code: str,
    name: str = "教室展示端",
    *,
    timeout: float = 15.0,
    ca_file: str | None = None,
) -> DevicePairing:
    """用 6 位配对码换取这台设备专属的只读 token（仅应保存一次）。"""
    clean = str(code or "").upper()
    clean = "".join(ch for ch in clean if ch.isascii() and ch.isalnum())
    if len(clean) != 6:
        raise SyncError("配对码应为 6 位字母数字")
    payload = _request_json(
        "POST",
        f"{_base(server_url)}/api/open4class/devices/pair",
        body={"code": clean, "name": str(name or "教室展示端").strip()[:60]},
        timeout=timeout,
        ca_file=ca_file,
    )
    token = str(payload.get("deviceToken") or "")
    if not token.startswith("o4d_"):
        raise SyncFormatError("服务器没有返回有效的设备凭证")
    return DevicePairing(
        device_id=str(payload.get("deviceId") or ""),
        device_token=token,
        class_id=str(payload.get("classId") or ""),
        class_name=str(payload.get("className") or ""),
        class_short_name=str(payload.get("classShortName") or ""),
    )


def fetch_display_snapshot(
    server_url: str,
    device_token: str,
    *,
    date: str | None = None,
    weekday: int | None = None,
    timeout: float = 15.0,
    ca_file: str | None = None,
) -> DisplaySnapshot:
    """拉取当天最小展示快照；返回结构化对象（不含完整名单）。"""
    if not str(device_token or "").startswith("o4d_"):
        raise SyncError("缺少有效的设备凭证")
    query = []
    if date:
        query.append("date=" + urllib.parse.quote(str(date)))
    if weekday is not None:
        query.append("weekday=" + str(int(weekday)))
    url = f"{_base(server_url)}/api/open4class/display/snapshot"
    if query:
        url += "?" + "&".join(query)
    payload = _request_json("GET", url, token=device_token, timeout=timeout, ca_file=ca_file)
    try:
        revision = int(payload.get("revision"))
        date_text = str(payload.get("date") or "")
        weekday_value = int(payload.get("weekday"))
        class_info = payload.get("class") or {}
        classlist_raw = payload.get("classlist") or []
        times_raw = payload.get("lesson_times") or []
        onduty_raw = payload.get("onduty") or []
        messages_raw = payload.get("messages") or []
        settings = payload.get("settings") or {}
        policy = payload.get("policy") or {}
        if not isinstance(class_info, dict) or not isinstance(settings, dict) or not isinstance(policy, dict):
            raise ValueError("字段类型不正确")
        classlist = tuple((int(item["lesson_index"]), str(item.get("course_name") or "")) for item in classlist_raw)
        lesson_times = tuple((str(item["start_time"]), str(item["end_time"])) for item in times_raw)
        onduty = tuple(
            {
                "slot_index": int(item["slot_index"]),
                "student_name": str(item.get("student_name") or ""),
                "job": str(item.get("job") or ""),
            }
            for item in onduty_raw
        )
        messages = tuple(
            {
                "id": str(item.get("id") or ""),
                "title": str(item.get("title") or ""),
                "body": str(item.get("body") or ""),
                "author": str(item.get("author") or ""),
                "created_at": str(item.get("created_at") or ""),
                "updated_at": str(item.get("updated_at") or ""),
            }
            for item in messages_raw
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise SyncFormatError("服务器快照格式不正确") from exc
    return DisplaySnapshot(
        revision=revision,
        date=date_text,
        weekday=weekday_value,
        class_info=class_info,
        classlist=classlist,
        lesson_times=lesson_times,
        onduty=onduty,
        messages=messages,
        settings=settings,
        policy=policy,
        raw=payload,
        schedule_source=str(payload.get("schedule_source") or "template"),
        time_source=str(payload.get("time_source") or "weekly"),
    )


def random_pick(
    server_url: str,
    device_token: str,
    *,
    timeout: float = 15.0,
    ca_file: str | None = None,
) -> str:
    """让服务器随机抽一个本班学生姓名；展示端本地不保存完整名单。"""
    payload = _request_json(
        "POST",
        f"{_base(server_url)}/api/open4class/display/random-pick",
        token=device_token,
        body={},
        timeout=timeout,
        ca_file=ca_file,
    )
    name = str(payload.get("name") or "")
    if not name:
        raise SyncFormatError("服务器没有返回抽中的姓名")
    return name


def _device_post(server_url: str, device_token: str, path: str, body: dict, *, timeout: float = 15.0, ca_file: str | None = None) -> dict:
    if not str(device_token or "").startswith("o4d_"):
        raise SyncError("缺少有效的设备凭证")
    payload = _request_json(
        "POST",
        f"{_base(server_url)}/api/open4class{path}",
        token=device_token,
        body=body,
        timeout=timeout,
        ca_file=ca_file,
    )
    if not payload.get("ok"):
        raise SyncFormatError("服务器没有确认修改成功")
    return payload


def _today_or(date: str | None) -> str:
    if date:
        return str(date)
    from datetime import date as _date
    return _date.today().isoformat()


def save_today_onduty(server_url: str, device_token: str, rows: list[dict], *, date: str | None = None, timeout: float = 15.0, ca_file: str | None = None) -> dict:
    """保存今天的值日（需要老师开启 edit_today_onduty）。rows 用 1 基 slot_index。"""
    return _device_post(server_url, device_token, "/display/today/onduty", {"date": _today_or(date), "rows": rows}, timeout=timeout, ca_file=ca_file)


def save_today_classlist(server_url: str, device_token: str, rows: list[dict], *, date: str | None = None, reset: bool = False, timeout: float = 15.0, ca_file: str | None = None) -> dict:
    """保存今天的临时课表（rows: {lesson_index, course_name}）或 reset 回模板。"""
    return _device_post(server_url, device_token, "/display/today/classlist", {"date": _today_or(date), "rows": rows, "reset": bool(reset)}, timeout=timeout, ca_file=ca_file)


def save_today_lesson_times(server_url: str, device_token: str, rows: list[dict], *, date: str | None = None, reset: bool = False, timeout: float = 15.0, ca_file: str | None = None) -> dict:
    """保存今天的临时作息（rows: {period_index, start_time, end_time}）或 reset。"""
    return _device_post(server_url, device_token, "/display/today/lesson-times", {"date": _today_or(date), "rows": rows, "reset": bool(reset)}, timeout=timeout, ca_file=ca_file)


def save_weekly_classlist(server_url: str, device_token: str, rows: list[dict], *, timeout: float = 15.0, ca_file: str | None = None) -> dict:
    """整张替换周课表模板（需要老师开启 edit_weekly_classlist）。"""
    return _device_post(server_url, device_token, "/display/weekly/classlist", {"rows": rows}, timeout=timeout, ca_file=ca_file)


def save_weekly_lesson_times(server_url: str, device_token: str, rows: list[dict], *, timeout: float = 15.0, ca_file: str | None = None) -> dict:
    """整张替换周作息（需要老师开启 edit_weekly_lesson_times）。"""
    return _device_post(server_url, device_token, "/display/weekly/lesson-times", {"rows": rows}, timeout=timeout, ca_file=ca_file)


def edit_message(server_url: str, device_token: str, action: str, *, message_id: str | None = None, title: str | None = None, text: str | None = None, author: str | None = None, timeout: float = 15.0, ca_file: str | None = None) -> dict:
    """新增/编辑/删除纯文本消息（需要老师开启 edit_messages）。"""
    body: dict[str, Any] = {"action": action}
    if message_id:
        body["id"] = message_id
    if title is not None:
        body["title"] = title
    if text is not None:
        body["text"] = text
    if author is not None:
        body["author"] = author
    return _device_post(server_url, device_token, "/display/messages", body, timeout=timeout, ca_file=ca_file)
