"""消息存储：多条消息、字段完整、增删改顺序。"""

from datetime import datetime

from data.sqlite_store import SqliteStore
from core.models import MessageEntry


def test_messages_round_trip(tmp_dir):
    store = SqliteStore(str(tmp_dir / "classmanager.db"))
    first = store.save_message(
        None, "第一条", "内容一", "张三", datetime(2026, 12, 9, 8, 0))
    second = store.save_message(
        None, "第二条", "内容二", "李四", datetime(2026, 12, 9, 9, 0))

    messages = store.load_messages()
    assert [m.id for m in messages] == [second, first]      # 时间倒序
    assert messages[0] == MessageEntry(
        second, "第二条", "内容二", "李四", datetime(2026, 12, 9, 9, 0))

    store.save_message(first, "第一条改", "内容一改", "王五",
                       datetime(2026, 12, 9, 7, 0))
    messages = store.load_messages()
    assert messages[-1].title == "第一条改"
    assert messages[-1].author == "王五"

    store.delete_message(second)
    assert [m.title for m in store.load_messages()] == ["第一条改"]


def test_message_manager_adds_multiple(qapp, tmp_dir, monkeypatch):
    from ui.window import message_manager

    store = SqliteStore(str(tmp_dir / "classmanager.db"))
    monkeypatch.setattr(message_manager, "shared_store", lambda: store)
    dlg = message_manager.MessageManager()

    def save(title, body, author):
        dlg.title_edit.setText(title)
        dlg.body_edit.setPlainText(body)
        dlg.author_edit.setText(author)
        dlg.save_message()

    save("通知一", "明天考试", "班主任")
    dlg.new_message()
    save("通知二", "带齐文具", "学习委员")

    messages = store.load_messages()
    assert len(messages) == 2
    assert {m.title for m in messages} == {"通知一", "通知二"}
    dlg.close()
