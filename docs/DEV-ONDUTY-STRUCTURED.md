# 值日单元格结构化改造（方案 C · 留给 dev / v2.0）

> **状态**：设计稿，**尚未实施**。
> 1.0.x 上先用「方案 A」顶住（`core/onduty_cell.py`，见文末「当前临时约定」）。
> **目标读者**：`dev` 分支的开发者。`main` 只修 bug、做影响小的改进，这个改动面太大，留给 v2.0。

---

## 1. 为什么必须改

值日的一个单元格是 **一个字符串**：`"姓名 职务"`，靠空格分隔。

问题不在"用空格"，而在**姓名和职务本身都可能含空格**：

- 姓名：`曾   域`（名单里就是这么存的，有单测覆盖，不能规整掉）
- 职务：`擦 黑板`、`倒 垃圾`（职务模板是用户自己填的）

于是"按最后一个空格切"一定会错，而且**错得无声无息**：写库时切成
`student="张三 擦"`、`job="黑板"`，界面上看起来还是 `张三 擦 黑板`，
直到统计时才发现多了一个叫"张三 擦"的人。

更要紧的是**同一个单元格有 4 处解析、规则还不一样**（1.0.3 之前）：

| 位置 | 规则 |
|---|---|
| `data/sqlite_store.py` 写库 | `rsplit(None, 1)`（认任意空白） |
| `tools/migrate_csv_to_sqlite.py` CSV 迁移 | 同上 |
| `core/onduty.py` 统计 | `rsplit(None,1) if ' ' in s`（**只认半角空格**） |
| `ui/component/dropable_table.py` 单元格编辑 | `rsplit(None, 1)` |

实测（1.0.3 之前）同一格 `'张三　扫'`（全角空格）：统计得到 `'张三　扫'`，
写库得到 `('张三','扫')` —— 两处不一致。

## 2. 方案 A 已经做了什么（1.0.3 的临时措施）

- 新增 `core/onduty_cell.py`：
  - `format_cell(name, job)`：唯一的拼接入口
  - `split_cell(text, *, jobs=None, names=None)`：唯一的解析入口，判定顺序
    1. 整串命中名单 →（姓名，无职务）
    2. 整串命中职务词表 →（无姓名，职务）
    3. 末尾最长匹配职务词表 + 名单校验姓名
    4. 退回最后一个空白
    5. 退回整串当姓名
  - `validate_cell` / `describe_problems`：给界面做"可疑单元格"提示
- 4 个解析点、3 个拼接点全部改走它
- 统计与生成预览会列出"姓名不在名单 / 职务不在枚举"的单元格

**方案 A 的天花板**（也就是 v2.0 要解决的）：

1. **依赖词表**。用户改了职务枚举、或从外部 CSV 导入了词表里没有的职务，
   就只能退回"按空白切"，还是可能切错。
2. **词表与名单都救不了的情况**：姓名和职务里都有空格、且都不在词表/名单里
   （例如从别的班拷来的旧表）。
3. **只能提示，不能阻止**。`validate_cell` 的结果是给人看的，数据本身仍是
   一个含义暧昧的字符串。
4. **store 与 settings 耦合**：`save_onduty` 为了拿到词表要惰性读
   `config.load_user_settings()`，`data/` 层被拖进了配置依赖。

## 3. 目标设计（方案 C）

核心原则：**结构化数据只在"进出字符串"的两个边界出现**（CSV 导入 / 导出），
其余全程是 `(name, job)` 两个字段。

### 3.1 数据层

表结构其实**已经是结构化的**（`data/migrations/m0001_initial.sql`）：

```sql
CREATE TABLE onduty (
  date TEXT, slot_index INTEGER, student_name TEXT, job TEXT,
  PRIMARY KEY (date, slot_index)
);
```

所以不需要改表，只需要把它暴露出来 —— 现在是 `load_onduty()` 把 4 列又拼回
一个字符串，这才是根源。

新增 Store 接口（`data/store.py`）：

```python
class Store(ABC):
    @abstractmethod
    def load_onduty_entries(self) -> list[OndutyEntry]: ...
    @abstractmethod
    def save_onduty_entries(self, entries: list[OndutyEntry]) -> None: ...
```

旧的 `load_onduty()` / `save_onduty(df)` **保留**，只作为"CSV 兼容 / 导出"
适配器，内部由 entries 生成，不再承担业务解析：

```python
def load_onduty(self) -> DataFrame:      # 仅导出与兼容
    return _entries_to_display_df(self.load_onduty_entries())
```

### 3.2 模型层

新增 `ui/component/onduty_model.py`（`QAbstractTableModel`），以
`list[OndutyEntry]` 为唯一真相：

- `data(index, DisplayRole)` → `"姓名 职务"`（只用于显示，不参与解析）
- `data(index, UserRole)` → `(name, job)`
- `setData(index, (name, job), UserRole)` → 直接改结构化字段
- 提供 `entries()` / `set_entries()` 给保存用

这样**任何编辑都不再经过字符串**。

### 3.3 UI

- 值日表布局不变（职务行 × 日期列），单元格渲染成两行：姓名 / 职务（小字），
  视觉上更好读，也顺便解决"长职务被裁切"。
- 编辑弹窗保持现在的两个下拉（`OndutyEditDialog` 已经是对的），只是改
  `setData` 时传结构化值。
- 设置页「直接编辑未来值日」改成两列可编辑（姓名 / 职务），不再让人手写整串
  —— 这是从根上断掉"手打空格"来源的地方。
- 生成预览与统计直接用 entries。

### 3.4 迁移与兼容

- **数据库**：不改表，`m0003` 不需要。
- **CSV 导入**（`tools/migrate_csv_to_sqlite.py` 与未来的导入功能）：
  用 `split_cell` 解析一次，并把 `validate_cell` 的结果打印出来（哪些单元格
  没解析准），让人可以手工修。
- **CSV 导出**：建议改成四列 `date, slot, name, job`（新格式，明确无歧义），
  同时保留读旧三列/五列格式的能力。
- **云导入协议**：如果 `services/cloud_import.py` 的 delivery 里值日仍是
  `"姓名 职务"` 字符串，需要同步升级为 `{name, job}` —— 检查协议版本号。

### 3.5 验收标准

- [ ] 姓名含空格（`曾   域`）、职务含空格（`擦 黑板`）、职务为空、姓名缺失、
      职务不在枚举 —— 五类用例全部 round-trip 一致
- [ ] `git grep "rsplit(None" -- '*.py'` 只应出现在 `core/onduty_cell.py`
      的兜底分支和测试里，其它模块不得再自己切
- [ ] 属性测试：`split(format(n, j)) == (n, j)` 对随机姓名/职务组合成立
- [ ] 统计结果与库里的 `student_name` 完全一致（不再"同一格两个答案"）
- [ ] 旧的 `load_onduty()` 导出仍能被导入回来（往返一致）

### 3.6 分步落地（建议顺序，每步都能单独发版）

1. 加 `load/save_onduty_entries` + 单测（不动 UI，纯增量）
2. store 内部改成 entries 驱动，旧的 DataFrame 方法变适配器（行为不变）
3. 统计、生成预览改用 entries
4. 值日表模型 / delegate / 编辑器改用 entries
5. 删掉字符串解析路径（保留迁移脚本），同时把 CSV 导出切成新格式

### 3.7 风险

- **"每天 5 个职务"是硬编码假设**（slot 0~4，见 `range(5)` 若干处）。结构化后
  可以放宽成"任意条数"，但 CSV 导出、编辑弹窗、主界面表格都要跟着改；
  若这期不做，就在模型层继续断言 `slot < 5`。
- **主界面值日表是"固定 5 行"的视图**，两行渲染（姓名/职务）需要重新算行高，
  4K/250% 缩放下要真机看一眼。
- **历史数据可能已经被切错**（`student_name` 里带职务片段）。entries 化之后
  一次全量扫描 + 报告会更有意义：把所有 `job` 不在枚举里的行列出来让人确认。

---

## 4. 当前临时约定（1.0.x · 方案 A）

如果要写临时脚本、或给 1.0.x 打补丁，**不要自己 rsplit**，统一用：

```python
from core.onduty_cell import format_cell, split_cell, validate_cell

text = format_cell('张三', '擦 黑板')          # "张三 擦 黑板"
name, job = split_cell(text, jobs=JOBS, names=NAMES)   # ('张三', '擦 黑板')
problems = validate_cell(text, jobs=JOBS, names=NAMES) # [('job', ...)] 或 []
```

- `jobs` 传职务枚举 + 职务模板的并集（`config.load_user_settings()` 里的
  `onduty_jobs` / `onduty_daily_template`）
- `names` 传学生名单
- 两者都可以不传，退化成"按最后一个空白切"的老行为（兼容用）

相关测试：`tests/unit/test_onduty_cell.py`（覆盖姓名/职务含空格、全角空格、
制表符、只有职务、无分隔符等情况）。
