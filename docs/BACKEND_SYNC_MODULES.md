# V2 教室端同步

`dev-cloud` 选择性采用了 pensive-one 在 [c3f9c6e](https://github.com/2tn9kfsmkm-art/open4Class/commit/c3f9c6e) 中的模块划分、权限解析、响应大小限制和测试思路。桌面端保留 Qt 异步网络和独立快照缓存。

## 接入位置

| 模块 | 责任 |
| --- | --- |
| `services/class_cloud.py` | 配对、定时同步、跨天处理、缓存提交、回执和撤销 |
| `services/backend_sync.py` | 校验地址和学校证书，构造 Qt 请求，隔离教师与设备请求头 |
| `services/sync_policy.py` | 将 9 个编辑入口映射到服务端授权项，仅接受布尔真值 |
| `services/sync_apply.py` | 按节次展开课程与作息，转换值日和消息，不依赖界面或数据库 |
| `services/sync_import.py` | 为班主任向空班级迁移构造数据，值日位置由本地 0 基转为服务端 1 基 |

## 同步流程

1. 设备通过 `/api/open4class/devices/pair` 配对。教师迁移使用 `Authorization`，设备使用 `X-Open4Class-Device`。仅回环地址可用 HTTP。请求不跟随跳转，响应超过 2 MiB 时中止读取。
2. `Cloud.receive` 检查班级和日期，在替换缓存前转换展示数据并检查消息回执字段。节次从 1 开始，中间的空节保留原位。消息时间按本机时区展示。
3. 绑定和快照写入 SQLite 的 `open4class.cloud.v1` 键。本地课表、作息、名单、值日和消息表保持独立。应用、提醒和显示偏好继续由本机管理。
4. 离线仅展示当天有效缓存。缓存损坏时保留绑定，等待重新同步。修改入口同时检查在线状态和授权，服务器独立校验权限与版本。

## 回归测试

```powershell
python -m pytest tests/unit/test_backend_sync_modules.py tests/gui/test_class_cloud.py
```

网络测试使用临时回环服务，验证两类请求头、拒绝跳转以及超大响应处理。测试不需要正式学校的账号或设备凭证。
