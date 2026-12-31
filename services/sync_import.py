"""把本机班务转换为后端空班级导入格式，不读取设备绑定。"""


def build_import_payload(repo, cfg):
    """只导出班务信息，保留教师端班级名称及管理员配置。"""
    from datetime import timezone
    keys = ('countdowns_enabled', 'countdowns', 'onduty_jobs', 'onduty_daily_template',
            'reminders', 'reminder_sound', 'reminders_paused')
    return dict(
        students=repo.list_students(), courses=repo.list_courses(),
        settings={key: cfg[key] for key in keys if key in cfg},
        classlist_template=[dict(weekday=w, lesson_index=i, course_name=name)
                            for (w, i), name in repo.get_classlist_template().items()],
        classlist_overrides=repo.list_classlist_overrides(),
        lesson_times=[dict(weekday=w, period_index=i, start_time=start, end_time=end)
                      for w, slots in repo.list_lesson_times().items()
                      for i, (start, end) in enumerate(slots, 1)],
        lesson_time_overrides=repo.list_time_overrides(),
        onduty=[dict(date=e.date.isoformat(), slot_index=e.slot+1, student_name=e.student, job=e.job)
                for e in repo.list_onduty()],
        messages=[dict(title=m.title, body=m.body, author=m.author,
                       created_at=m.created_at.astimezone(timezone.utc).isoformat(timespec='milliseconds'))
                  for m in reversed(repo.list_messages())])
