from PySide6.QtCore import Qt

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
