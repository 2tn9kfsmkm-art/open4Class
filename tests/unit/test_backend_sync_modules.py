"""从 dev 的 c3f9c6e 适配到九项权限与独立快照缓存。"""
import pytest

from services.sync_apply import snapshot_to_changes
from services.sync_policy import CAPABILITIES, can_edit, capability, normalize_policy


def test_policy_defaults_to_deny_and_reads_true():
    assert len(set(CAPABILITIES)) == 9
    assert not any(normalize_policy(None).values())
    for key in CAPABILITIES:
        assert can_edit({key: True}, key)
        for invalid in (None, False, 1, "false", "yes", []):
            assert not can_edit({key: invalid}, key)
    assert not can_edit({"unknown": True}, "unknown")
    assert capability("lesson-times") == "edit_today_lesson_times"
    assert capability("courses") == "edit_courses"


def test_snapshot_to_changes_keeps_holes_and_local_time():
    data = dict(classlist=[dict(lesson_index=2, course_name="数学")],
                lesson_times=[dict(period_index=2, start_time="10:00", end_time="10:40")],
                onduty=[dict(student_name="张三", job="扫")],
                messages=[dict(id="msg", title="通知", author="老师", body="内容",
                               created_at="2026-01-01 00:00:00.000Z")])
    changes = snapshot_to_changes(data)
    assert changes.classlist == ("", "数学")
    assert changes.lesson_times[1] == ("10:00", "10:40")
    assert changes.onduty == (("张三", "扫"),)
    assert changes.messages[0].created_at.timestamp() == 1767225600
    assert changes.messages[0].id == "msg"
    data["lesson_times"] *= 2
    with pytest.raises(ValueError):
        snapshot_to_changes(data)
