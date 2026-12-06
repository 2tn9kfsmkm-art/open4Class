"""值日单元格的「姓名 + 职务」编解码（纯函数，不依赖 Qt / config / 文件）。

历史包袱：一个单元格被塞成 ``"姓名 职务"`` 的字符串，靠空格分隔。可姓名
本身可能含空格（``曾   域``），职务也可能含空格（``擦 黑板``），所以
"按最后一个空格切"这种规则一定会出错 —— 而且不同模块各自实现，结果还不一致。

这里给出**唯一**的解析入口。判定顺序：

1. 整串命中名单 → 说明没有职务（``曾 域``）
2. 整串命中职务词表 → 说明姓名空缺（``扫``）
3. 末尾最长匹配职务词表 → 切开，并用名单校验姓名
4. 退回最后一个空白（兼容老数据、词表里没有的现写职务）
5. 退回整串当姓名

调用方（store / 统计 / 单元格编辑器 / CSV 迁移）都必须走这里，
否则又会出现"同一格两处结果不同"。
"""


def _text(value) -> str:
    return '' if value is None else str(value).strip()


def _vocab(values):
    """去空、去重、保序。"""
    out = []
    for value in values or []:
        item = _text(value)
        if item and item not in out:
            out.append(item)
    return out


def format_cell(name, job) -> str:
    """把姓名、职务拼成单元格文本；任一为空时只保留另一个。"""
    name, job = _text(name), _text(job)
    if name and job:
        return f'{name} {job}'
    return name or job


def split_cell(text, *, jobs=None, names=None):
    """把单元格文本拆成 ``(姓名, 职务)``。

    Args:
        text: 单元格原文，例如 ``"张三 扫"``。
        jobs: 职务词表（职务枚举 + 职务模板的并集）；给出后末尾匹配优先。
        names: 学生名单；给出后用来校验切出来的姓名，减少误切。
    Returns:
        ``(name, job)``，两者都做了首尾去空白；空单元格返回 ``('', '')``。
    """
    raw = _text(text)
    if not raw:
        return ('', '')

    job_list = sorted(_vocab(jobs), key=len, reverse=True)
    name_set = set(_vocab(names))

    # 1) 整串就是名单里的姓名 → 没有职务
    if raw in name_set:
        return (raw, '')
    # 2) 整串就是一个职务 → 姓名空缺
    if raw in job_list:
        return ('', raw)

    # 3) 末尾最长匹配职务词表（要求职务前是空白，姓名本身保留原样）
    for job in job_list:
        if raw == job or not raw.endswith(job):
            continue
        head = raw[: len(raw) - len(job)]
        if not head or not head[-1].isspace():
            continue                       # "张三扫" 里没有分隔符，不算切分点
        name = head.strip()
        if not name:
            continue
        if name_set and name not in name_set:
            continue                       # 名单里没有这个姓名 → 换更短的职务再试
        return (name, job)

    # 4) 退回最后一个空白（老数据、词表里没有的现写职务都走这里）
    parts = raw.rsplit(None, 1)
    if len(parts) == 2:
        name, job = parts[0].strip(), parts[1].strip()
        if name and job:
            return (name, job)

    # 5) 只有一个词 → 当姓名
    return (raw, '')


def validate_cell(text, *, jobs=None, names=None):
    """返回单元格的问题列表（给界面提示用，不影响解析结果）。

    Returns:
        ``[(kind, name, job), ...]``，kind 为 ``'name'`` / ``'job'``。
    """
    name, job = split_cell(text, jobs=jobs, names=names)
    if not name and not job:
        return []
    problems = []
    name_set = set(_vocab(names))
    job_set = set(_vocab(jobs))
    if name and name_set and name not in name_set:
        problems.append(('name', name, job))
    if job and job_set and job not in job_set:
        problems.append(('job', name, job))
    return problems


def describe_problems(text, *, jobs=None, names=None) -> str:
    """把 ``validate_cell`` 的结果写成一句人话（空字符串表示没问题）。"""
    name, job = split_cell(text, jobs=jobs, names=names)
    problems = validate_cell(text, jobs=jobs, names=names)
    if not problems:
        return ''
    kinds = {kind for kind, _n, _j in problems}
    bits = []
    if 'name' in kinds:
        bits.append(f'姓名「{name}」不在名单里')
    if 'job' in kinds:
        bits.append(f'职务「{job}」不在职务枚举/模板里')
    return '，'.join(bits)
