from PySide6.QtCore import QPoint, Qt

from ui.component.switch import ChoiceBox, Switch

from config import visible_countdowns
from ui.window import settings_window


def test_countdown_switches_preserve_order_and_data(qtbot, monkeypatch):
    old = [{'label': name, 'date': '2027-06-07'} for name in ('高考', '春考')]
    cfg = {'countdowns': old}
    monkeypatch.setattr(settings_window, 'load_user_settings', lambda: dict(cfg))
    monkeypatch.setattr(settings_window, 'save_user_settings', cfg.update)
    page = settings_window.CountdownWidget()
    qtbot.addWidget(page)
    page.show()
    assert visible_countdowns(cfg) == old
    table = page.table
    qtbot.mouseClick(table.viewport(), Qt.LeftButton,
                     pos=table.visualItemRect(table.item(0, 2)).center())
    assert table.item(0, 2).checkState() == Qt.Unchecked
    table.selectRow(0)
    page._move(1)
    page.save()
    assert [x['label'] for x in visible_countdowns(cfg)] == ['春考']
    assert cfg['countdowns'][1]['label'] == '高考'
    qtbot.keyClick(page.enabled_cb, Qt.Key_Space)
    page.save()
    assert visible_countdowns(cfg) == []
    page.reset()
    assert not page.enabled_cb.isChecked()
    assert table.item(1, 2).checkState() == Qt.Unchecked
    page.enabled_cb.click()
    page.save()
    assert len(cfg['countdowns']) == 2
    assert len(visible_countdowns(cfg)) == 1


def test_click_only_visible_control(qtbot):
    for cls in (Switch, ChoiceBox):
        field = cls('显示倒计时')
        qtbot.addWidget(field)
        field.resize(900, field.sizeHint().height())
        field.show()
        y = field.height() // 2
        for x in (field.sizeHint().width() - 20, 600):
            qtbot.mouseClick(field, Qt.LeftButton, pos=QPoint(x, y))
            assert not field.isChecked()
        qtbot.mouseClick(field, Qt.LeftButton, pos=QPoint(18, y))
        assert field.isChecked()


def test_countdown_cell_padding_does_not_toggle(qtbot, monkeypatch):
    monkeypatch.setattr(settings_window, 'load_user_settings',
                        lambda: {'countdowns': [{'label': '高考', 'date': '2027-06-07'}]})
    page = settings_window.CountdownWidget()
    qtbot.addWidget(page)
    page.show()
    table = page.table
    item = table.item(0, 2)
    rect = table.visualItemRect(item)
    padding = QPoint(rect.left() + 3, rect.center().y())
    qtbot.mouseClick(table.viewport(), Qt.LeftButton, pos=padding)
    assert item.checkState() == Qt.Checked
    qtbot.mousePress(table.viewport(), Qt.LeftButton, pos=padding)
    qtbot.mouseRelease(table.viewport(), Qt.LeftButton, pos=rect.center())
    assert item.checkState() == Qt.Checked


def test_countdown_highlight_tracks_date_selection_and_move(qtbot, monkeypatch):
    from ui.component.date_picker import DatePicker

    cfg = {'countdowns': [{'label': n, 'date': '2027-06-07'} for n in ('高考', '春考')]}
    monkeypatch.setattr(settings_window, 'load_user_settings', lambda: dict(cfg))
    monkeypatch.setattr(DatePicker, 'choose', lambda *args: None)
    page = settings_window.CountdownWidget()
    qtbot.addWidget(page)
    page.show()
    table = page.table
    qtbot.mouseClick(table.viewport(), Qt.LeftButton,
                     pos=table.visualItemRect(table.item(0, 0)).center())
    assert table.selectionModel().isRowSelected(0)
    assert table.cellWidget(0, 1).property('rowSelected')
    table.cellWidget(1, 1).click()
    page.up_btn.setFocus()
    assert table.selectionModel().isRowSelected(1)
    assert not table.cellWidget(0, 1).property('rowSelected')
    assert table.cellWidget(1, 1).property('rowSelected')
    page.up_btn.click()
    assert table.item(0, 0).text() == '春考'
    assert table.cellWidget(0, 1).property('rowSelected')
    table.clearSelection()
    assert not table.cellWidget(0, 1).property('rowSelected')
    assert table.item(0, 2).checkState() == Qt.Checked
