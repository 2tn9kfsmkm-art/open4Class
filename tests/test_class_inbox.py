from datetime import datetime

from data.sqlite_store import SqliteStore


def test_received_notice_replay_after_restart(tmp_path):
    path = str(tmp_path / 'class.db')
    notice = ('notice-1', '通知', '第一节数学', '班主任', datetime(2026, 12, 29, 8))
    store = SqliteStore(path=path)
    try:
        store.receive_notice(*notice)
    finally:
        store.close()

    reopened = SqliteStore(path=path)
    try:
        reopened.receive_notice(*notice)
        assert len(reopened.load_messages()) == 1
        reopened.receive_notice('notice-2', *notice[1:])
        assert len(reopened.load_messages()) == 2
    finally:
        reopened.close()
