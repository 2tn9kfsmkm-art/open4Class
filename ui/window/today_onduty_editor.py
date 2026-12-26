"""主页「调整今日值日」窗口：只改当天，行数随数据动态变化。

与设置页「直接编辑未来值日」的区别：

- 这里只加载**当天一列**，保存时只替换当天记录（``save_onduty_for_date``），
  不会覆盖未来任何一天；
- 行数不固定：当天的库里有几行就显示几行，底部按钮可「添加行 / 删除末行」
  （复用 ``TableEditor`` 的 ``row_ops``，窗口高度随行数重算）；
- 主页的「暂无值日信息」只是占位，不是数据：加载时过滤掉，不会写回库里。
"""

from pandas import DataFrame

from config import get_onduty_jobs, str_date
from data.store import ONDUTY_PLACEHOLDER
from tools.PandasQModel import PandasQItemModel
from ui.component.dropable_table import OndutyContentDelegate
from ui.window.table_editor import TableEditor

TODAY_ONDUTY_TITLE = '调整今日值日'


def _as_dataframe(data) -> DataFrame:
    """接受 DataFrame / PandasQItemModel / 可转表的数据。"""
    if isinstance(data, PandasQItemModel):
        return data._df.copy()
    if isinstance(data, DataFrame):
        return data.copy()
    return DataFrame(data)


def today_values(data, day) -> list[str]:
    """取某一天的一列，去掉占位行与末尾空白行，至少保留一行可编辑。"""
    df = _as_dataframe(data)
    values = []
    if df.shape[1] > 0:
        target = str(day)
        column = target if target in df.columns else df.columns[0]
        for value in df[column].tolist():
            text = '' if value is None or str(value) == 'nan' else str(value)
            if text.strip() == ONDUTY_PLACEHOLDER:
                continue
            values.append(text)
    while len(values) > 1 and not values[-1].strip():
        values.pop()
    if not values:
        values = ['']
    return values


class TodayOndutyEditor(TableEditor):
    """只编辑当天值日的表格窗口。

    Args:
        data: 只含一天一列的数据（DataFrame 或 PandasQItemModel）。
        day: 当天日期字符串 ``YYYY-MM-DD``，默认取 config 里的今天。
        names: 学生名单（单元格编辑器的姓名下拉）。
        jobs: 职务词表（单元格编辑器的职务下拉）。
        on_save: 保存回调，收到只含当天一列的 DataFrame。
    """

    def __init__(self, data, day=None, names=None, jobs=None, on_save=None):
        day = str_date if day is None else str(day)
        jobs_list = list(jobs) if jobs is not None else list(get_onduty_jobs())
        values = today_values(data, day)
        names_list = list(names) if names is not None else []

        def _content_filter(items):
            return OndutyContentDelegate(items, jobs_list)

        super().__init__(
            DataFrame({day: values}),
            extraHeader=False,
            title=TODAY_ONDUTY_TITLE,
            day_label=day,
            filter=names_list,
            content_filter=_content_filter,
            default_simple=False,
            show_size=f'{len(values)}x1',
            row_ops=True,
            on_save=on_save,
        )
        self.day = day
        self._names = names_list
        self._jobs = jobs_list
