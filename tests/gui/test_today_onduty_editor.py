"""主页「调整今日值日」窗口（TodayOndutyEditor）回归测试。

覆盖：
- 只加载当天一列；
- 6 行全部显示且可编辑（不再固定 5 行）；
- 「添加行 / 删除末行」生效，且至少保留一行；
- 「暂无值日信息」占位不进入编辑器数据，也不进入保存回调；
- 保存回调拿到的是当天一列的数据；
- 保存失败时（回调抛异常）窗口保持打开并提示，不能假装保存成功。
"""

import pytest
from pandas import DataFrame
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog

from data.store import ONDUTY_PLACEHOLDER
from ui.component.dropable_table import OndutyContentDelegate
from ui.window.table_editor import TableEditor
from ui.window.today_onduty_editor import TodayOndutyEditor

DAY = "2026-11-02"
NAMES = ["张三", "李四", "王五", "赵六", "钱七", "孙八"]
JOBS = ["扫", "擦", "排", "理"]


@pytest.fixture
def make_editor():
    dialogs = []

    def _make(values, day=DAY, on_save=None, names=None):
        df = DataFrame({day: list(values)})
        dlg = TodayOndutyEditor(
            df, day=day,
            names=NAMES if names is None else names,
            jobs=JOBS, on_save=on_save)
        dialogs.append(dlg)
        return dlg

    yield _make
    for dlg in dialogs:
        dlg.close()


class TestTodayOndutyEditor:
    def test_only_loads_one_day_column(self, make_editor):
        editor = make_editor(["张三 扫", "李四 擦"])
        assert list(editor.data._df.columns) == [DAY]
        assert list(editor.model_Table._df.columns) == [DAY]
        assert editor.model_Table.columnCount() == 1

    def test_six_rows_all_displayed_and_editable(self, make_editor):
        values = [f"{name} 扫" for name in NAMES]
        editor = make_editor(values)

        assert editor.model_Table.rowCount() == 6
        assert editor.Onduty_tableView.model().rowCount() == 6
        assert [editor.model_Table.data(editor.model_Table.index(r, 0))
                for r in range(6)] == values
        for row in range(6):
            flags = editor.model_Table.flags(editor.model_Table.index(row, 0))
            assert flags & Qt.ItemFlag.ItemIsEditable

        # 修改最后一行也能生效（第 6 行不是显示残留）
        editor.model_Table.setData(editor.model_Table.index(5, 0), "孙八 理")
        assert editor.model_Table.data(editor.model_Table.index(5, 0)) == "孙八 理"

    def test_add_row_and_delete_last_row(self, make_editor):
        editor = make_editor(["张三 扫"])
        assert editor.model_Table.rowCount() == 1

        editor._add_row()
        assert editor.model_Table.rowCount() == 2
        editor._add_row()
        assert editor.model_Table.rowCount() == 3

        editor._delete_last_row()
        assert editor.model_Table.rowCount() == 2
        editor._delete_last_row()
        assert editor.model_Table.rowCount() == 1
        editor._delete_last_row()
        assert editor.model_Table.rowCount() == 1     # 至少保留一行

    def test_height_grows_with_rows(self, make_editor):
        editor = make_editor(["张三 扫"])
        height = editor.Onduty_tableView.height()
        editor._add_row()
        editor._add_row()
        assert editor.Onduty_tableView.height() > height

    def test_placeholder_is_filtered_on_load(self, make_editor):
        editor = make_editor([ONDUTY_PLACEHOLDER, "", "", ""])
        # 占位被丢弃，末尾空白行也收掉，只留一行给用户填
        assert editor.model_Table.rowCount() == 1
        assert ONDUTY_PLACEHOLDER not in editor.model_Table._df.iloc[:, 0].tolist()

    def test_placeholder_never_reaches_save_callback(self, make_editor):
        saved = []
        editor = make_editor([ONDUTY_PLACEHOLDER, "张三 扫"], on_save=saved.append)
        editor.save()

        assert len(saved) == 1
        df = saved[0]
        assert list(df.columns) == [DAY]
        values = [str(v) for v in df[DAY].tolist()]
        assert ONDUTY_PLACEHOLDER not in values
        assert "张三 扫" in values

    def test_save_callback_gets_only_today_data(self, make_editor):
        saved = []
        editor = make_editor(["张三 扫", "李四 擦"], on_save=saved.append)
        editor.model_Table.setData(editor.model_Table.index(1, 0), "王五 排")
        editor.save()

        assert len(saved) == 1
        df = saved[0]
        assert list(df.columns) == [DAY]
        assert df[DAY].tolist() == ["张三 扫", "王五 排"]

    def test_uses_onduty_content_delegate(self, make_editor):
        editor = make_editor(["张三 扫"])
        assert isinstance(editor.Onduty_tableView.itemDelegate(),
                          OndutyContentDelegate)
        assert isinstance(editor, TableEditor)


class TestSaveFailure:
    """保存失败必须留在窗口里提示，不能"点完成就关窗"却丢数据。"""

    def test_save_failure_keeps_window_open(self, make_editor, monkeypatch):
        def boom(df):
            raise RuntimeError("database is locked")

        editor = make_editor(["张三 扫"], on_save=boom)
        warnings = []

        import ui.window.table_editor as table_editor
        monkeypatch.setattr(
            table_editor.QMessageBox, "warning",
            lambda parent, title, text: warnings.append((title, text)))

        finished = []
        editor.finished.connect(finished.append)
        editor.show()
        editor.on_finish()

        assert warnings, "保存失败必须弹出提示"
        assert warnings[0][0] == "保存失败"
        assert "database is locked" in warnings[0][1]
        assert finished == []                      # 没有 accept，窗口不关
        assert editor.isVisible() is True
        assert editor.result() != QDialog.Accepted

    def test_successful_save_still_accepts(self, make_editor, monkeypatch):
        saved = []
        editor = make_editor(["张三 扫"], on_save=saved.append)
        warnings = []

        import ui.window.table_editor as table_editor
        monkeypatch.setattr(
            table_editor.QMessageBox, "warning",
            lambda parent, title, text: warnings.append((title, text)))

        finished = []
        editor.finished.connect(finished.append)
        editor.show()
        editor.on_finish()

        assert saved and saved[0][DAY].tolist() == ["张三 扫"]
        assert warnings == []
        assert finished == [QDialog.Accepted]

