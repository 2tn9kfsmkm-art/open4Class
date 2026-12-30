# ClassManager 项目交接文档

> **先读这一节。** 本文件是 `main`（稳定版 v1.2.6）的当前交接，已替换 2026-10 的 v1.0 重构初稿。旧稿中的“CSV→SQLite 待迁移”“PyQt5”“3 天路线图”等均已过期；以代码、测试和本文件为准。需要旧架构背景时再从 Git 历史里看旧版 HANDOFF。

## 0. 当前状态速览

| 项 | 值 |
|---|---|
| 本工作区 | `C:\Users\elgin\Desktop\widegt-fix` |
| 当前分支 / HEAD | `main` @ `a61b183` |
| 当前版本 / tag | `v1.2.6`（已推送；`origin/main` 与本地一致） |
| 工作区状态 | 只有本文档被修改；另有一个未跟踪目录 `论文写作/`（与项目无关，不要提交/删除） |
| 另一条开发线 | `C:\Users\elgin\Desktop\widegt 3.2` 工作区检出 `dev`，v2 UI + 多消息，已到 `v2.0.0-dev.1`；该分支有自己的 `HANDOFF.md`，不要用本文件覆盖它 |
| 技术栈 | Python 3.13.17、PySide6 6.12、pandas 3.1、SQLite、pytest/pytest-qt、Nuitka、Inno Setup 7 |
| 最近一次全量测试 | **752 passed**（2026-12-24，在 main 上运行 `python -m pytest -q -p no:cacheprovider`） |
| 可写数据 | `%APPDATA%\ClassManager\data\classmanager.db`、`settings.json` 等 |
| 安装目录（默认） | `%LOCALAPPDATA%\ClassManager` |

### 先判断你接的是哪条线

- **稳定版维护 / 自动更新 / 打包**：留在 `main` 工作区（本文件所在），读本文件。
- **v2 UI、顶部通栏、左侧红栏、多消息管理**：去 `dev` 工作区（另一个 worktree），先读那里的 `HANDOFF.md` 和 `docs/WORKFLOW.md`。`dev` 比 `main` 多约 38 个提交，包含 `ui/window/main_v2.py`、`stylesheet/v2_main.qss`、`message_manager.py`、`m0003_messages.sql`。不要在 main 上凭印象修改 v2 文件，也不要无脑把 dev 合进 main。

---

## 1. 与用户协作的规则（重要）

1. **用户主要用中文**，沟通用中文；用户会直接拿真机截图反馈，UI 改完应实际渲染截图核对，不能只跑 headless 测试。
2. **未经用户明确说“push”，绝对不要 push 到 GitHub**。
3. **不要自作主张创建、移动或删除 tag**。用户会明确说“commit / 打 tag / push”；打包通常由用户自己完成。
4. **用户通常自己编译和打包**（`build.bat` + Inno）。除非用户要求，不要启动完整 Nuitka/Inno 正式打包。可以在工作区临时目录做验证编译，但要清理临时产物，且不能覆盖用户已有安装包。
5. **发布说明/Release note 一般在对话中交付，不写进仓库**；用户有时会要求 `.md` 格式，直接给可复制的 Markdown 代码块。
6. **不要修改 `README.md`**（用户自己维护）；`HANDOFF.md` 可以更新。
7. 协作结构：用户偏好由父 Agent 负责拆解/方案/集成验收，代码执行主要交给 **DeepSeek-V4.1-Flash**（`deepseek-account/deepseek-flash`）；**UI 相关任务默认交给 Kimi-K3.1-Pro**（`kimi/kimi-k3.1-pro`），但用户会明确说某些 UI 也由 DS 写。按用户当轮指令为准。
8. **验证要覆盖真实场景，不只干净库/mock**：本项目踩过两次典型坑——迁移版本号与真实库冲突、Updater 用 `/T` 把自己杀死——都被“干净测试全绿”漏掉。涉及迁移/进程/安装器时，用真实数据库副本、真实子进程或至少针对性回归验证。
9. 提交前必须 `git diff --check` + 相关测试 + 全量 pytest；报告时写清 commit、测试结果、是否已推送、是否已打包。

---

## 2. 项目结构与入口

```
widegt-fix/
├── main.py                     # 启动入口：单实例、DPI、首次向导判断、启动主窗口
├── config.py                   # 路径、默认设置、settings 读写
├── bootstrap.py                # 首次初始化/重置/导入数据
├── updater_app.py              # 独立更新程序 ClassManagerUpdater.exe 的源码
├── build.ps1 / build.bat       # Nuitka 构建主程序 + 独立 Updater，写 version.txt
├── installer.iss               # Inno 安装包（GPL 页、安装标记、注册表、卸载）
├── resources/ stylesheet/      # 图标、数据资源、QSS
├── core/                       # 纯逻辑（不依赖 Qt）：schedule、reminder、onduty、release...
├── data/                       # Store / Repository / SQLite / migrations
├── services/                   # loading、reminder_engine、updater、imports、cloud...
├── ui/
│   ├── window/                 # main_window、settings、setup_wizard、各类编辑器
│   └── component/              # 通用组件：schedule_editor、temp_schedule_editor、tray...
├── tools/                      # PandasQModel、LoadChain、qss2qt、CSV 迁移脚本等
├── tests/                      # unit + gui
├── docs/                       # 设计稿与说明（部分历史文档已过时，见下）
└── windows/ dialogs/           # pyuic 生成/旧式 UI 文件
```

### 关键模块

| 模块 | 职责 |
|---|---|
| `main.py` | 启动、单实例、DPI、首次向导、调用 `Main` |
| `ui/window/main_window.py` | 主窗口、数据链编排、课表/值日/设置/提醒/更新入口、日期/课间/悬浮窗接线 |
| `ui/window/table_editor.py` | 通用表格编辑器；课表/值日/未来值日等共用。支持 `row_ops`（添加行/删除末行）与可选 `side_widget`（课表左侧临时作息） |
| `ui/window/today_onduty_editor.py` | 主页值日表双击打开的“今日值日”编辑器，只写当天 |
| `ui/component/temp_schedule_editor.py` | 调整课表左侧“临时作息（仅今天）”，字体/高 DPI 动态宽度 |
| `ui/window/settings_window.py` | 设置页签、未保存变化快照、提醒页、值日生成、未来值日编辑 |
| `ui/window/update_dialog.py` | 自动/手动更新窗口；后台检查、下载、确认、拉起独立 Updater |
| `services/updater.py` | 版本/安装判定、镜像下载、哈希校验、更新日志、启动 Updater / 兜底脚本 |
| `core/release.py` | 纯函数：版本比较、Release JSON 压平、挑安装包、哈希比较 |
| `services/loading.py` | `onduty_chain` / `classlist_chain` 等数据加载与播放 |
| `services/reminder_engine.py` | 5 秒 tick 的提醒候选/触发引擎，读取当天课表和覆盖作息 |
| `core/reminder.py` | 提醒规范化、触发时间展开、描述文案（纯逻辑） |
| `core/schedule.py` | 课次/课间判断、按星期/日期取作息 |
| `data/store.py` / `data/sqlite_store.py` | 界面用 DataFrame 存储接口及 SQLite 实现 |
| `data/repository.py` / `data/sqlite_repo.py` | Repository 抽象与 SQLite 实现 |
| `data/migrations/migrate.py` | 版本化 schema 迁移；**按 migration name 判断已应用** |
| `core/onduty_cell.py` | 值日“姓名 + 职务”解析唯一入口（方案 A，见 `docs/DEV-ONDUTY-STRUCTURED.md` 的后续结构化设想，尚未全量实现） |

---

## 3. 数据层与迁移（高风险区）

### 3.1 数据位置

- 数据库：`%APPDATA%\ClassManager\data\classmanager.db`
- 设置：`%APPDATA%\ClassManager\data\settings.json`
- 更新日志：`%APPDATA%\ClassManager\data\update.log`
- 动态数据目录 `FILE_DIR` 等定义在 `config.py`；测试会把 `APPDATA` 重定向到 `.pytest-appdata`。

### 3.2 当前 main 的迁移

| version | name | 文件 | 说明 |
|---|---|---|---|
| 1 | `initial_schema` | `m0001_initial.sql` | 主表、onduty 最初 `CHECK slot_index BETWEEN 0 AND 4` |
| 2 | `lesson_times` | `m0002_lesson_times.sql` | 按星期作息 |
| 3 | `messages` | **只存在于 dev / 真实部分库** | main 的 `MIGRATIONS` 列表没有它；用户真实库和 dev 已有 version 3 messages |
| 4 | `onduty_unbounded_slots` | `m0004_onduty_unbounded_slots.sql` | 重建 onduty，`CHECK slot_index >= 0`，支持任意人数 |
| 5 | `lesson_time_overrides` | `m0005_lesson_time_overrides.sql` | 按日期的临时作息覆盖 |

**硬性规则：**

- `migrate.py` 的 `pending()` 现在按 **name** 对比已应用迁移，不再只看 `MAX(version)`；`current_version()` 返回最大版本，只用于展示/记录。
- **不要复用版本号 3**（messages 被别的线占用）；**不要修改已发布迁移文件**；下一迁移用唯一的新版本号。
- 真实用户库经过 main 打开后，可能是 `1,2,3(messages),4,5`；不要因为 main 没有 messages 迁移就删除 messages 表或重置 schema。
- `SELECT` 必须走 `SqliteRepository`/`SqliteStore`，业务 UI 不直接读 CSV/SQLite。

### 3.3 值日（onduty）

- 生成：`core/onduty.py`（`build_onduty_df` / `build_onduty_df_from_groups`），每天人数由 `daily` / 分组大小决定，不再固定 5。
- DB：`onduty(date, slot_index, student_name, job)`，slots 可为任意 `>=0`。
- 读写：`load_onduty` 行数 = 所有日期最大 slot + 1；`save_onduty` 不截断；`save_onduty_for_date` 只替换当天。
- 主页“今日值日”窗口：双击主界面值日表 → `TodayOndutyEditor`；一行只写当天，支持“添加行/删除末行”，保存异常会弹“保存失败”并保留窗口。
- 未来值日整表编辑：设置 → 值日生生成 → 直接编辑未来值日；高度按实际行数。
- 旧数据提醒：历史上被固定 5 行截掉的第 6 人从未入库，迁移不会恢复；要 6 人/天必须重新生成值日。
- 占位“暂无值日信息”不写入 DB（Store 过滤，UI 过滤）。
- 单元格解析统一走 `core/onduty_cell.split_cell`，不要在其他文件手写 `rsplit`。
- 值日单元格日期/职务词表来自 settings 的 `onduty_jobs` / `onduty_daily_template`，名单来自 DB。

### 3.4 作息（lesson times）

- 周模板：`lesson_times` 表，key 为 `{1..5: [(start,end),...]}`；settings 的 `lesson_times` 是旧回退。
- 临时覆盖：`lesson_time_overrides(date, period_index, start_time, end_time)`，只在当天生效。
- 生效优先级：**当天覆盖 > DB 周模板 > settings 旧配置**。`lesson_times_for_today()`（main_window）、`weekly_times_for_today()`（原始周模板，用于保存判断）与 `ReminderEngine._rebuild` 都要保持这个优先级。
- 临时作息面板：课表编辑窗口左侧；`TempScheduleEditor` 随课表行数同步；有“恢复原作息”；`collect()` 校验 `end > start`。保存时若面板 == 周模板 → 删除覆盖，否则写覆盖。
- **不要把 `TableEditor(side_widget=...)` 的临时作息重新写死成 320/380px 或 QTimeEdit 100px**：高 DPI/大字体下已经实际被裁成只显示“08”。当前宽度按字体/样式动态计算；窗口拉大时多余宽度由表格列吸收。
- 临时覆盖不自动清理历史日期（只用当天）；如要清理需新增逻辑，不能改周模板。

### 3.5 提醒（reminders）

- 设计定稿见 `docs/REMINDERS.md`（v1.2.0 起实现）：右下角清单卡片、自动/必须勾、未勾策略、暂停、PWA 等。
- 数据存 `settings.json` 的 `reminders` / `reminder_state`；定时算法在 `core/reminder.py`，引擎在 `services/reminder_engine.py`。
- 跟随作息的提醒必须使用当天临时作息；只读 `store.load_lesson_times()` 会导致时间不对。
- 提醒卡片布局/位置修复（`choose_card_position`、动态高度、逐障碍避让）在 v1.2.1：不要把 `mini.bar` 与 `mini.chip` 再 union 成一个大矩形。

### 3.6 设置页未保存检测

- `SettingsDialog.dirty_tabs()` 用界面签名比对快照；普通页签走控件树。
- 作息页较特殊：控件树会包含切换星期时重建的旧控件，因此在 `settings_window.py` 的 `_schedule_signature()` 用 `ScheduleEditor.collect()` 的五天数据做指纹，并对尚未展开的默认占位做归一。不要在作息页回到通用控件快照，否则“只看星期也变脏”。
- 保存关闭/取消/放弃/失败保持窗口已实现，别把 `_schedule_signature` 的默认占位逻辑删掉。

---

## 4. 自动更新、构建与发布（当前实现）

### 4.1 当前版本与相关文件

- 当前稳定版：`v1.2.6`，HEAD `a61b183`，已推送到 `origin/main`。
- `main` 相关文件：`services/updater.py`、`updater_app.py`、`ui/window/update_dialog.py`、`ui/window/main_window.py`、`installer.iss`、`build.ps1`。
- 最近相关提交：
  - `64b8497` 更新日志增强：run id、boot 环境、HTTP 详情、安装结果/版本校验
  - `0b0b1e7` 课表页临时作息
  - `ff9c154` 独立 Updater + GitHub 镜像
  - `c67114e` **修复 Updater 强关主程序时 `/T` 杀死自己**
  - `91f10f9` 安装包 GPL 许可证页
  - `a61b183` build 1.2.6

### 4.2 安装包与构建

- 用户编译命令：

```powershell
cd "C:\Users\elgin\Desktop\widegt-fix"
.\build.ps1
& "$env:LOCALAPPDATA\Programs\Inno Setup 7\ISCC.exe" installer.iss
```

（`build.bat` 包装调用 PowerShell `build.ps1`；当前 main 的 `build.ps1` 从最近的 git tag 取版本并写 `version.txt`。不要手改 `version.txt`，它是 gitignore 的构建产物。）

- 产物：
  - `build\main.dist\ClassManager.exe`（主程序，Nuitka `--standalone`）
  - `build\main.dist\ClassManagerUpdater.exe`（独立更新程序，Nuitka `--onefile --onefile-no-compression`）
  - `installer\ClassManager-Setup-<版本>.exe`（Inno）
- **不要给主程序改成 onefile**：主程序 standalone 是既定方案，启动快、误报少。
- **Updater 必须用 `--onefile-no-compression`**：Nuitka 4.3.5 的 onefile 默认 zstd 在本机曾报 `Allocation error: not enough memory`，用户系统总内存只约 50% 也复现；去掉压缩后约 22.9MB，可稳定产出。若未来升级 Nuitka 并确认修复，可再评估。
- Inno 配置：
  - `LicenseFile=LICENSE`：GPL v3 同意页，必须接受才能继续。
  - `[INI]` 安装时写 `{app}\install-info.ini`（`root={app}`、`app_id`、`marker=1`）；**不能预置进 `build/main.dist`**，便携版本来不应该有。
  - `[Registry]` 写 `HKCU\Software\ClassManager` 的 `InstallPath`、`AppId`，卸载删除键。
  - `[Files]` 收集 `build\main.dist\*`，所以 Updater 和主程序一起进包。
  - 卸载时默认保留 `%APPDATA%\ClassManager`，用户选择才删。

### 4.3 更新流程（v1.2.6）

```
启动 5s 后 / 手动检查
  → auto_check_allowed()（打包版即可；源码 python.exe 不做自动检查）
  → GET GitHub /releases/latest
  → 若 remote > current：UpdateDialog
  → 用户点“下载并自动安装”
  → prepare_installer：依次尝试镜像 + 官方，下载后 SHA-256 校验
  → UpdateDialog 确认 → launch_updater
  → ClassManagerUpdater.exe --installer <path> --pid <当前pid> --expected <version>
  → 主程序 accept + quit_app
  → Updater 等主程序退出（默认 15s）；超时 taskkill /PID <pid> /F（**禁止 /T**）
  → Updater 用 subprocess.Popen([installer]) 正常打开安装向导（绝不 /SILENT）
  → 安装器 [Run] 启动新版本
```

- **判定安装版**：`is_installed_build()` 依次看 `install-info.ini` → `HKCU\Software\ClassManager\InstallPath` → 默认安装目录；不再只看 exe 文件名或环境变量路径。`installation_status()` 返回诊断原因。
- **旧安装版**：没有 marker/registry 的旧版本可能仍被判便携；`auto_check_allowed()` 不再用安装判定作门槛，更新窗口两种模式都提供自动安装；但旧版本代码本身没有新 Updater，需手动安装一次新版本。
- **镜像**：`GITHUB_ASSET_MIRRORS = (gh-proxy.com, ghfast.top, ghproxy.net)`，`asset_download_urls()` = 三镜像 + 官方；每候选都校验 GitHub asset digest；hash 不匹配删除并换下一个。
- **重启目标**：`restart_exe_after_update()`：安装版重启当前 exe（支持自定义安装目录）；便携版重启 `%LOCALAPPDATA%\ClassManager\ClassManager.exe`。
- **关键 bug 已修**：Updater 是主程序子进程；`taskkill /T` 会把 Updater 自己也杀掉，日志会停在“强制结束：pid=...”后。现在只用 `taskkill /PID <pid> /F`。用户真实日志 `2026-12-11 22:55` 重现，修复后应出现“主程序已被强制结束”和“已正常打开安装包（非静默）”。

### 4.4 更新日志（诊断）

- 路径：`%APPDATA%\ClassManager\data\update.log`（模块 `services.updater`）。
- 每行格式：`YYYY-MM-DD HH:MM:SS.mmm [run=xxxxxxxx] [stage] message`。
- `[boot]`：版本、exe、安装判定、系统/架构、PID、APPDATA/LOCALAPPDATA/TEMP；每进程一次。
- `[check]` / `[fetch]`：API、HTTP 状态、最终网址、耗时、版本。
- `[installer]` / `[download]`：候选镜像、HTTP 状态、内容长度、字节数、耗时、速度、磁盘剩余、哈希结果。
- `[install]`：批处理/Updater 启动、重启目标。
- 兜底批处理路径：`pending-update.json` + `install-result.txt`；下次启动 `consume_install_result()` 写 `[install-result]`、`[update-success]` / `[update-failed]`。
- **脱敏**：`safe_url()` 只保留 scheme/host/path，去掉 query/fragment/userinfo；日志测试有 token 不落盘断言。不要把带签名 URL 或账号密码直接写入日志。
- **当前已知缺口**：独立 Updater 主路径目前只写 `[updater]` 日志，不写 `pending-update.json`/`install-result.txt`；因此 `[update-success]/[update-failed]` 只会出现在兜底批处理路径。若要加强，可在 Updater 或主程序退出前写 pending/result，并保证 race 安全；**不要**在没写 pending 的情况下让 `consume_install_result` 误报。

### 4.5 发布要求与 GitHub 规则

- GitHub Actions 已停用；本地 build + 手动创建 Release、上传 `ClassManager-Setup-<version>.exe`，标记 **latest**、不要选 pre-release。
- Release tag/版本要与安装器版本一致；`build.ps1` 在 main 从最近 tag 取版本。发布前先打 tag 再 build。
- **tag 创建规则异常**：`v1.2.5` 推送时返回 GitHub `GH013 ... Cannot create ref due to creations being restricted`；删除该 tag/Release 后 `v1.2.5.1`、`v1.2.6` 均能创建。当前远端没有 `v1.2.5`；本地可能残留旧 `v1.2.5`、`v1.2.4.1`、`v1.2.4.2` 等测试 tag，不要误推送。`v1.2.6` 是当前已推送 tag。
- 旧版本必须手动安装一次 1.2.6 才能进入新 Updater 流程；1.2.4.2 测试版可以测试自动升级。
- 待发布新版本时可先问用户要版本号/tag；没有明确要求不要移动或强推 tag。

### 4.6 常见更新错误对照

| 现象 | 先查 |
|---|---|
| 没有弹更新 | 版本是否已 latest、`last_update_check` 24h 节流、`auto_check_allowed`（python.exe 不查）、Release 是否 latest |
| 获取版本失败 | `update.log` 的 `[fetch-failed]`；GitHub API/代理；`safe_url` 只显示脱敏地址 |
| 下载失败 | `[installer]/[download-failed]`；三个镜像依次失败；网络/磁盘；hash 校验 |
| 下载完成但不打开安装包 | `[updater]` 日志；确认 `ClassManagerUpdater.exe` 存在、pid 正确；**不要加回 `/T`** |
| 打开安装包但版本没变 | 安装器是否被取消/UAC/SmartScreen；Updater 未写 pending 时无自动成功日志 |
| 安装版显示便携 | 是否用的是没有新 Updater/新安装器的旧安装；检查 marker/registry；`installation_status` |

---

## 5. 测试、截图与常见坑

### 5.1 测试

```powershell
cd "C:\Users\elgin\Desktop\widegt-fix"
$env:QT_QPA_PLATFORM = 'offscreen'
python -m pytest -q -p no:cacheprovider
```

- `tests/conftest.py`：把 `APPDATA` 指向 `.pytest-appdata`，`tmp_dir` 用 `.test-tmp`；不要改用系统 `tmp_path`（受限环境可能 PermissionError）。
- GUI 测试用 pytest-qt；真实字体/高 DPI 布局不要只看无字体 offscreen（会 tofu/度量失真）；用 `QT_QPA_FONTDIR=C:\Windows\Fonts` 或 `QT_QPA_PLATFORM=windows`，并把 APPDATA 指到工作区临时目录。
- 临时数据库副本验证：用 `sqlite3` 只读源库 + `.backup()` 到 `.test-tmp`，不要在用户真实库上做破坏性探针。
- 当前 main 基线：752 passed（2026-12-24）。
- 相关回归文件：
  - 更新：`tests/unit/test_release.py`、`tests/unit/test_build_scripts.py`、`tests/gui/test_update_dialog.py`
  - 临时作息/布局：`tests/gui/test_temp_schedule_editor.py`、`tests/unit/test_schedule.py`、`tests/unit/test_store.py`、`tests/unit/test_sqlite_repo.py`
  - 值日：`tests/gui/test_today_onduty_editor.py`
  - 提醒：`tests/unit/test_reminder.py`、`test_reminder_engine.py`、`test_reminder_placement.py`、`tests/gui/test_reminder_card.py`
  - 设置未保存：`tests/gui/test_settings_unsaved.py`、`test_settings_close.py`

### 5.2 常见坑

1. **PowerShell 的 `python -c` 字符串双引号**容易被外层吞掉；写探针避免在 `-c` 脚本里混用双引号，或用文件/参数化 SQL。
2. DSH 普通 sandbox 命令在本机曾因临时目录丢失失败；需要时用完全权限运行测试/只读 Git，但不要绕过权限做不该做的写入。
3. 真实数据库可能有 main 没有的 `messages` 迁移（version 3）；先看 `schema_migrations` 和列定义，不要假设干净库。
4. `TableEditor` 的 `side_widget` 仅课表使用；无 side_widget 时值日/未来编辑器布局仍应保持固定尺寸；临时作息宽度必须动态、随字体重算，用户已多次反馈高 DPI 裁切。
5. `TableEditor.on_finish()` 靠 `on_save` 抛异常来显示“保存失败”并保持窗口；不要像旧 `_save_today_onduty` 那样吞异常。
6. `ReminderEngine.reload()` 只在课表/临时作息保存成功后调用（取消不改数据，不重算）。
7. 值日未来编辑器保存 CSV `未来值日.csv` 是旧行为；SQLite 是唯一实际数据源，CSV 只是导出/备份。
8. 本项目未做代码签名；Windows SmartScreen/杀软可能拦截，发布说明需要提醒用户“更多信息→仍要运行”及 SHA-256 校验。
9. 旧文档：`README.md` 和 `docs/PACKAGING.md` 仍含有早期“静默更新/旧版本/无镜像”的描述；`docs/DEV-ONDUTY-STRUCTURED.md` 是未来结构化设想，不是当前实现。**以本文件、代码和测试为准**；不要修改 README。

---

## 6. 下一步常见工作与待办

### 6.1 发布新版本检查清单

1. 用户确认版本号。
2. 在 `installer.iss` 更新默认 `APPVERSION`（main 的 build 取 tag），提交 `build: 版本号 x.y.z`。
3. 创建附注 tag（`git tag -a vX.Y.Z -m "X.Y.Z"`）；用户要求时再 push。
4. 用户执行 `.\build.ps1` / `ISCC.exe installer.iss`；确认 `build\main.dist\ClassManagerUpdater.exe` 和 `installer\ClassManager-Setup-X.Y.Z.exe`。
5. 用户创建 GitHub Release（latest），上传安装包；确认 digest、tag、asset 名称。
6. 给出 Release note（对话中 Markdown），提醒旧版本手动安装一次、日志路径。

### 6.2 尚未实现 / 风险

- 独立 Updater 主路径未接入 `pending-update.json`/`install-result.txt` 的“安装后版本验证”日志（仅兜底批处理有）；可后续补。
- Updater 等待主程序 15 秒仍超时（用户真实日志可见）会强制结束；修复 `/T` 后已验证能继续打开安装包。主程序为何没有在 15s 内自行退出尚未深入定位，若做体验优化可查 `quit_app`/模态窗口/刷新任务。
- 更新日志轮转当前超过 256KB 直接删除重来，可能丢历史；可改成保留一份 `.1`。
- 主开关自动检查：已安装 1.2.6 后，每天最多一次；手动检查入口在设置页。
- 当前 main 不支持 dev 的 v2 UI/多消息管理；若要继续 UI 开发，去 dev 工作区并读那里的 HANDOFF。
- `v2` 的待做（全屏/顶栏 AppBar 等）只存在于 dev 线的讨论，main 不要自行实现。

### 6.3 本文件更新约定

- 只把**已确认的现状**写进来；未实现需求标“未实现/待确认”。
- 涉及版本/更新/打包/迁移的变更，同步更新本文对应章节与测试数量。
- 不把临时截图、构建产物、用户私有文件写进仓库。
