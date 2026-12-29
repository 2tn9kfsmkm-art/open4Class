# 同步后端独立模块（待与教室端主流程协调接入）

> 状态：**仅实现模块与单元测试，尚未接入 `main_v2` / 主窗口 / 首次向导 / 更新流程。**
> 本文只说明模块边界、独立用法与测试；教室端集成方案由团队后续确认。

## 目标

open4Class v2.0 教室展示端从班级的 open4Class 同步后端（`server/v2`，PocketBase）拉取「当天最小展示快照」，老师通过浏览器 `/manage/` 修改本班数据。教室端不是教师账号：使用独立的只读设备 token，默认不能改任何数据；老师可逐项打开能力（如允许修改今日值日 / 今日临时课表 / 周课表模板 / 消息等）。

安全底线：展示端只拿当天屏幕所需数据，不拿完整学生名单、课程单、历史值日、教师目录；token 不放 URL/日志；非本机地址强制 HTTPS；不跟随重定向（防 token 转发）。

## 新增文件

| 文件 | 作用 |
|---|---|
| `services/backend_sync.py` | 同步 HTTP 客户端：`normalize_server_url`、`pair_device`、`fetch_display_snapshot`、`random_pick`、`save_today_onduty`、`save_today_classlist`、`save_today_lesson_times`、`save_weekly_classlist`、`save_weekly_lesson_times`、`edit_message` |
| `services/sync_policy.py` | 六个能力常量、`normalize_policy`、`can_edit`；仅用于未来 UI 预判，服务端仍强制 |
| `services/sync_apply.py` | `snapshot_to_changes`、`apply_display_snapshot`、`merge_cloud_settings`、`parse_pb_datetime` |
| `services/sync_import.py` | `build_import_payload(repo, settings)`、`upload_import(server_url, teacher_token, class_id, payload)`：把现有 v2.0 本机数据整理并上传到空班级（服务端 `manage/import`，仅班主任） |
| `data/sqlite_repo.py` | 新增 `apply_display_snapshot`、`list_all_classlist_overrides`、`list_all_lesson_time_overrides`（不改既有接口/行为） |
| `tests/unit/test_backend_sync_modules.py` | 8 个单元测试：策略默认拒绝、URL/HTTPS 限制、快照映射（值日 1基→0基）、设置合并保留本地键、SQLite 原子写入/幂等、空课表占位、导入 payload、mock HTTP 头与配对 |

`services/class_api.py`（class-setup 传输账号协议）未改，两条云端路径互不影响。

## 协议要点

- 展示端 token 通过请求头 `X-Open4Class-Device: o4d_...` 发送（不能用 `Authorization`：PocketBase 全局会话中间件会把未知 token 判成无效会话）。
- 配对：`POST /api/open4class/devices/pair` `{code, name}` → `{deviceId, deviceToken, classId, className, classShortName}`。token **只返回一次**；调用方负责用 Windows Credential Manager / DPAPI 保存，本模块不落盘。
- 快照：`GET /api/open4class/display/snapshot?date=&weekday=` → `DisplaySnapshot`（revision、date、weekday、class_info、classlist：`(lesson_index, course_name)`、lesson_times：`(start,end)`、onduty：1基 slot_index、messages、settings、policy、raw）。`weekday` 可选，供补课日映射。
- 写接口在服务端 `device_policy` 能力未开启时返回 403；今日接口只能 date=服务器今天；每次成功修改 revision 自增。
- 随机点名：`POST /api/open4class/display/random-pick` 只返回 `{name}`，展示端无需保存名单。

## 本地应用语义

- `apply_display_snapshot(repo, snapshot)`：
  - 今日课表 → 本地 `classlist_override`（空课表写空占位行，防回退到旧模板）；
  - 当日生效作息 → 覆盖本地该星期 `lesson_times`，清当日 `lesson_time_overrides`；
  - 值日 → 本地只保留快照当天，`slot_index` 服务端 1 基 → 本地 0 基；
  - 消息 → 整体替换本地纯文本消息（id 本地重建，created_at UTC→本地时间）。
  - **不删除本地 students/courses**；切换到同步模式的集成流程应自行清理旧本地完整名单（最小化隐私），这一决策留给团队。
- `merge_cloud_settings(local, snapshot)`：只覆盖云端班级设置（`onduty_jobs`、`onduty_daily_template`、`countdowns`、`theme_color`、`reminders`、`reminder_sound`、`reminders_paused`）和班级名称/学校；保留 `apps`、`auto_check_update`、`last_update_check`、`skipped_version`、`cloud_server`、`today_weekday` 等本机设置。不修改入参，调用方自行落盘。
- 导入：`build_import_payload` 会把本地 `onduty.slot_index`（0基）+1 成服务端 1基；只带云端设置、跳过 `reminders=None`；`upload_import` 使用教师 auth token（`Authorization`），服务端只允许空班级+班主任，避免覆盖云端已有数据。

## 测试

在 `open4Class/` 目录：

```powershell
python -m pytest tests/unit/test_backend_sync_modules.py -q
```

模块测试不依赖 Qt 窗口或真实网络（HTTP 用本地 mock server，SQLite 用 `tmp_dir`）；`conftest.py` 仍会为整个测试会话初始化 PySide6 环境。既有本地模式与旧云端导入测试应保持原样通过。

## 接入时待办（尚未做）

1. 同步模式 UI：连接服务器/输入配对码、状态/上次同步时间、断开；设备 token 用 DPAPI/Credential Manager 保存。
2. 定时/切回前台拉快照，revision 变化时 `apply_display_snapshot`；离线使用缓存；报错提示。
3. 权限 UI：根据 `policy` 显示/隐藏本地修改入口；允许的修改调用对应 `backend_sync` 写接口。
4. 切换同步模式时清理旧本地完整名单/历史值日缓存（或确认最小化策略），防止旧数据残留。
5. 接入前跑全量 pytest 与真机/真希沃冒烟。
