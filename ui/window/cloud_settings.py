"""班级绑定、同步状态与教师授权的班务操作。"""
from datetime import date
from hashlib import sha256
from pathlib import Path

from PySide6.QtCore import Qt, QTime, QDate
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
    QScrollArea, QTabWidget, QTextEdit, QVBoxLayout, QWidget,
)

from services.class_cloud import import_payload, school_certificate, valid_server
from ui.component.time_picker import ScheduleTimeEdit
from ui.component.date_picker import DateButton


def label(text):
    widget = QLabel()
    widget.setTextFormat(Qt.PlainText)
    widget.setWordWrap(True)
    widget.setText(text)
    return widget


def button(layout, text, slot, primary=False):
    btn = QPushButton(text)
    btn.setAutoDefault(False)
    btn.setMinimumHeight(40)
    btn.setProperty('primary', primary)
    btn.clicked.connect(slot)
    layout.addWidget(btn)
    return btn


class PairDialog(QDialog):
    def __init__(self, cloud, parent):
        super().__init__(parent)
        self.cloud = cloud
        self.reply = None
        self.setWindowTitle('绑定云端班级')
        self.setMinimumWidth(480)
        box = QVBoxLayout(self)
        box.setSpacing(14)
        box.addWidget(label('填写学校服务器地址，在教师网页「教室设备」中查看 6 位配对码。'))
        form = QFormLayout()
        self.server = QLineEdit(cloud.state.get('binding', {}).get('server', 'http://127.0.0.1:8091'))
        self.code = QLineEdit()
        self.code.setMaxLength(6)
        self.code.returnPressed.connect(self.submit)
        form.addRow('服务器', self.server)
        form.addRow('配对码', self.code)
        self.ca = ''
        self.choose_ca = QPushButton('选择学校证书（.crt）')
        self.choose_ca.setAutoDefault(False)
        self.choose_ca.clicked.connect(self.pick_cert)
        form.addRow('局域网 HTTPS', self.choose_ca)
        box.addLayout(form)
        self.note = label('填写控制面板中的 V2 地址，例如 https://192.168.1.100:8443。'
                          '使用校内自签证书时，请向管理员索取证书并核对指纹。绑定不会上传本地数据。')
        box.addWidget(self.note)
        self.bind_btn = button(box, '绑定并进入云端模式', self.submit, True)

    def pick_cert(self):
        if self.ca:
            self.ca = ''
            self.choose_ca.setText('选择学校证书（.crt）')
            return
        filename, _ = QFileDialog.getOpenFileName(self, '选择学校公开证书', '', '证书 (*.crt *.pem)')
        if not filename:
            return
        try:
            with Path(filename).open('rb') as file:
                raw = file.read(32769)
            cert = school_certificate(raw)
        except (OSError, ValueError) as exc:
            self.note.setText(str(exc))
            return
        digest = sha256(raw).hexdigest().upper()
        if QMessageBox.question(
                self, '核对学校证书',
                '请与服务器控制面板导出的 SHA-256 核对。\n\n'
                + digest[:32] + '\n' + digest[32:] + '\n\n一致并用于本次绑定？',
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        self.ca = bytes(cert.toPem()).decode('ascii')
        self.choose_ca.setText('已选择 ' + digest[:12] + '…  ·  移除')

    def submit(self):
        if self.reply:
            return
        server = self.server.text().strip().rstrip('/')
        if self.ca and not server.lower().startswith('https://'):
            self.note.setText('已选择学校证书，请填写 https:// 开头的服务器地址。')
            return
        code = self.code.text().strip().upper()
        if not valid_server(server) or not (len(code) == 6 and code.isascii() and code.isalnum()):
            self.note.setText('请检查服务器地址和 6 位字母数字配对码。')
            return
        self.bind_btn.setEnabled(False)
        self.server.setEnabled(False)
        self.choose_ca.setEnabled(False)
        self.code.setEnabled(False)
        self.note.setText('正在连接学校服务器…')
        self.reply = self.cloud.pair(server, code, self.complete, ca=self.ca)

    def complete(self, success, error):
        self.reply = None
        self.bind_btn.setEnabled(True)
        self.server.setEnabled(True)
        self.choose_ca.setEnabled(True)
        self.code.setEnabled(True)
        if success:
            self.accept()
        else:
            self.note.setText(error)

    def reject(self):
        if self.reply:
            self.reply.abort()
        super().reject()


class CloudPage(QWidget):
    def __init__(self, cloud, settings):
        super().__init__(settings)
        self.cloud = cloud
        self.settings = settings
        box = QVBoxLayout(self)
        box.setSpacing(16)
        self.heading = label('')
        self.heading.setObjectName('sectionTitle')
        self.info = label('')
        box.addWidget(self.heading)
        box.addWidget(self.info)
        row = QHBoxLayout()
        box.addLayout(row)
        self.bind_btn = button(row, '绑定云端班级', self.bind, True)
        self.sync = button(row, '立即同步', cloud.poll)
        self.local = button(row, '切回本地模式', self.unbind)
        row.addStretch()
        self.perms = label('')
        box.addWidget(self.perms)
        self.editors = {}
        for key, text in [('classlist', '调整今日课表'), ('lesson-times', '调整今日作息'),
                          ('onduty', '调整今日值日'), ('messages', '发布班级通知'),
                          ('weekly_classlist', '每周课表'), ('weekly_lesson_times', '每周作息'),
                          ('countdowns', '倒计时'), ('students', '学生名单'), ('courses', '课程管理')]:
            row = QHBoxLayout()
            box.addLayout(row)
            caption = label(text)
            row.addWidget(caption, 1)
            self.editors[key] = button(row, '修改', lambda _, k=key: open_cloud_action(settings, k))
            self.editors[key].caption = caption
        self.migrate = button(box, '将本机班级数据导入云端空班级…', self.upload)
        box.addStretch()
        cloud.status_changed.connect(self.refresh)
        cloud.changed.connect(self.refresh)
        self.refresh()

    def refresh(self):
        cloud = self.cloud
        binding = cloud.state.get('binding', {})
        info = cloud.state.get('snapshot', {}).get('class', {})
        self.heading.setText('云端模式 · ' + cloud.status if cloud.active else '本地模式')
        stamp = cloud.state.get('synced', '尚未同步').replace('T', ' ')
        self.info.setText(
            f"{info.get('school', '')}  {info.get('name', '')}\n{binding.get('server', '')}\n上次同步  {stamp}"
            if cloud.active else '班务数据保存在本机。绑定后将同步学校外观、课表、作息、值日、倒计时和通知。')
        self.bind_btn.setVisible(not binding.get('deviceToken'))
        self.local.setVisible(cloud.active)
        self.sync.setVisible(bool(binding.get('deviceToken')))
        self.migrate.setVisible(cloud.online)
        for key, btn in self.editors.items():
            btn.setVisible(cloud.active)
            btn.caption.setVisible(cloud.active)
            btn.setEnabled(cloud.can(capability(key)))
            btn.setText(('新建' if key == 'messages' else '修改') if btn.isEnabled()
                        else ('未授权' if cloud.online else '当前离线'))
        self.perms.setText('班主任可在教师网页的「教室设备」中逐项授权。应用、提醒和显示偏好仍由本机管理。'
                           if cloud.active else '绑定不会覆盖本机班级，也不会自动上传学生名单。')

    def ready(self):
        if self.settings.dirty_tabs():
            QMessageBox.information(self, '班级同步', '请先保存或重置设置中未提交的修改。')
            return False
        return True

    def bind(self):
        if self.ready():
            dialog = PairDialog(self.cloud, self)
            dialog.exec()
            dialog.deleteLater()

    def unbind(self):
        if self.ready() and QMessageBox.question(
                self, '切回本地模式', '清除本机绑定及云端缓存，恢复本地班级？云端数据将保留。'
                '如需撤销设备权限，请在教师网页中操作。', QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No) == QMessageBox.Yes:
            self.cloud.local()

    def upload(self):
        if self.ready() and self.cloud.snapshot:
            dialog = Migration(self.cloud, self)
            dialog.exec()
            dialog.deleteLater()


class Migration(QDialog):
    def __init__(self, cloud, parent):
        from config import load_user_settings
        super().__init__(parent)
        self.cloud = cloud
        self.setWindowTitle('导入已有班级')
        self.setMinimumWidth(520)
        cfg = load_user_settings()
        self.data = import_payload(cloud.repo, cfg)
        target = cloud.snapshot['class']
        self.binding = cloud.state['binding']
        box = QVBoxLayout(self)
        box.setSpacing(12)
        box.addWidget(label(f"本机  {cfg['class_full_name']}\n目标  {target['school']}  {target['name']}\n"
                            + self.binding['server']))
        box.addWidget(label('  ·  '.join(f'{name} {len(self.data[key])}' for key, name in [
            ('students', '学生'), ('courses', '课程'), ('classlist_template', '周课表'),
            ('classlist_overrides', '临时课表'), ('lesson_times', '作息'),
            ('lesson_time_overrides', '临时作息'), ('onduty', '值日'), ('messages', '通知')])))
        box.addWidget(label('将上传以上内容和启用的倒计时。仅允许班主任导入空班级。'
                            '保留本地原件，消息时间以导入时间为准。'))
        form = QFormLayout()
        self.user = QLineEdit()
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.Password)
        form.addRow('班主任用户名', self.user)
        form.addRow('密码（仅本次使用）', self.password)
        box.addLayout(form)
        self.note = label('')
        box.addWidget(self.note)
        self.submit = button(box, '确认上传到此班级', self.login, True)
        cloud.changed.connect(self.check_binding)
        self.submitting = False

    def check_binding(self):
        if self.cloud.state.get('binding') != self.binding:
            self.done(QDialog.Rejected)

    def reject(self):
        if not self.submitting:
            super().reject()

    def login(self):
        if not self.password.text() or not self.user.text().strip():
            return
        self.submitting = True
        self.submit.setEnabled(False)
        self.note.setText('正在验证班主任身份…')
        self.cloud.request(self.binding['server'], 'collections/users/auth-with-password',
                           dict(identity=self.user.text().strip().lower(), password=self.password.text()),
                           self.authorized)
        self.password.clear()

    def authorized(self, status, obj):
        if status == 429:
            self.finished_upload(0, {'message': '登录过于频繁，请稍后再试。'})
            return
        if status != 200 or not obj.get('token'):
            self.finished_upload(0, {'message': '登录失败，请核对用户名和密码或检查网络。'})
            return
        self.note.setText('正在导入…')
        self.cloud.request(self.binding['server'], 'open4class/manage/import',
                           dict(classId=self.binding['classId'], data=self.data),
                           self.finished_upload, token=obj['token'], user=True)

    def finished_upload(self, status, obj):
        self.submitting = False
        if status == 200:
            self.accept()
            self.cloud.poll()
            QMessageBox.information(self.parentWidget(), '班级同步', '导入成功，正在同步班级数据。')
        else:
            self.submit.setEnabled(True)
            self.note.setText(obj.get('message', '请检查连接，并先在教师网页确认是否已导入。'))


def capability(key):
    if key in ('classlist', 'lesson-times', 'onduty'):
        return 'edit_today_' + key.replace('-', '_')
    return 'edit_' + key


def open_cloud_action(main, key, mid=None):
    cloud = main.cloud
    if key == 'random':
        def picked(status, obj):
            QMessageBox.information(main, '随机点名', obj.get('name') or '请检查服务器连接和班级名单。')
        if cloud.online:
            cloud.device('random-pick', {}, picked)
        return
    if not cloud.snapshot:
        return
    if key == 'onduty' and cloud.snapshot.get('invalidDuty'):
        QMessageBox.warning(main, '值日名单待修正', '请班主任先在教师网页的「值日安排」中修正名单外的学生。')
        return
    if not mid and not cloud.can(capability(key)):
        QMessageBox.information(main, '班级同步', '当前只读。请检查网络和教师端授予的编辑权限。')
        return
    if key in ('students', 'courses', 'weekly_classlist', 'weekly_lesson_times', 'countdowns'):
        dialog = CloudLists(cloud, key, main)
    else:
        dialog = CloudEditor(cloud, key, mid, main)
    dialog.exec()
    dialog.deleteLater()


class CloudEditor(QDialog):
    def __init__(self, cloud, key, mid, parent):
        super().__init__(parent)
        self.cloud, self.key, self.mid = cloud, key, mid
        self.snapshot = cloud.snapshot
        self.saving = False
        self.setWindowTitle({'classlist': '今日课表', 'lesson-times': '今日作息',
                             'onduty': '今日值日', 'messages': '班级通知'}[key])
        self.resize(640, 540)
        box = QVBoxLayout(self)
        self.note = label('修改仅影响今天。' if key != 'messages' else '')
        box.addWidget(self.note)
        editable = cloud.can(capability(key))
        self.fields = []
        if key == 'messages':
            msg = next((m for m in self.snapshot['messages'] if m['id'] == mid), {})
            self.title = QLineEdit(msg.get('title', ''))
            self.title.setPlaceholderText('标题')
            self.body = QTextEdit()
            self.body.setAcceptRichText(False)
            self.body.setPlainText(msg.get('body', ''))
            self.author = QLineEdit(msg.get('author', ''))
            self.author.setPlaceholderText('署名')
            for field in (self.title, self.body, self.author):
                field.setReadOnly(not editable)
                box.addWidget(field)
        else:
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            area = QWidget()
            self.form = QFormLayout(area)
            scroll.setWidget(area)
            box.addWidget(scroll)
            values = {'classlist': [[v] for v in cloud.courses], 'lesson-times': cloud.times,
                      'onduty': [(r['student_name'], r['job']) for r in self.snapshot['onduty']]}[key]
            for value in values:
                self.add_row(value)
            row = QHBoxLayout()
            box.addLayout(row)
            button(row, '添加一行', lambda: self.add_row())
            button(row, '删除末行', self.remove_row)
            if key != 'onduty':
                button(row, '恢复周模板', lambda: self.send({'reset': True}))
        footer = QHBoxLayout()
        box.addLayout(footer)
        if editable and mid:
            button(footer, '删除通知', self.delete_message)
        footer.addStretch()
        button(footer, '关闭', self.reject)
        if editable:
            button(footer, '保存到云端', self.save, True)
        cloud.changed.connect(self.check)

    def check(self):
        if not self.cloud.snapshot or self.cloud.snapshot['date'] != self.snapshot['date']:
            self.done(QDialog.Rejected)
        elif not self.mid and not self.cloud.can(capability(self.key)):
            self.done(QDialog.Rejected)
        elif self.cloud.snapshot['revision'] != self.snapshot['revision']:
            if self.mid and not self.cloud.can('edit_messages'):
                self.done(QDialog.Rejected)
            else:
                self.note.setText('班级数据已更新，请重新打开后再修改。')

    def add_row(self, values=None):
        if len(self.fields) >= 50:
            return
        layout = QHBoxLayout()
        cells = []
        if self.key == 'lesson-times':
            for title, value in zip(('上课时间', '下课时间'), values or ('08:00', '08:40')):
                cell = ScheduleTimeEdit(title)
                cell.setTime(QTime.fromString(value, 'HH:mm'))
                cells.append(cell)
            if values and tuple(values) == ('00:00', '00:00'):
                cells[0].setProperty('emptyPeriod', True)
        else:
            hints = ('姓名', '职务') if self.key == 'onduty' else ('课程名',)
            for i, hint in enumerate(hints):
                cell = QLineEdit(values[i] if values else '')
                cell.setPlaceholderText(hint)
                cells.append(cell)
        for cell in cells:
            layout.addWidget(cell)
        self.fields.append(cells)
        self.form.addRow(str(len(self.fields)), layout)

    def remove_row(self):
        if self.fields:
            self.fields.pop()
            self.form.removeRow(len(self.fields))

    def delete_message(self):
        if QMessageBox.question(self, '删除通知', '确定删除该班级通知？',
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            self.send(dict(action='delete', id=self.mid))

    def save(self):
        if self.key == 'messages':
            data = dict(action='update' if self.mid else 'create', title=self.title.text(),
                        body=self.body.toPlainText(), author=self.author.text())
            if self.mid:
                data['id'] = self.mid
            self.send(data)
            return
        rows = []
        for i, fields in enumerate(self.fields, 1):
            if self.key == 'classlist':
                rows.append(dict(lesson_index=i, course_name=fields[0].text().strip()))
            elif self.key == 'onduty':
                if not fields[0].text().strip():
                    self.note.setText(f'第 {i} 行请填写本班在册学生姓名。')
                    fields[0].setFocus()
                    return
                rows.append(dict(slot_index=i, student_name=fields[0].text().strip(),
                                 job=fields[1].text().strip()))
            else:
                start, end = [field.time().toString('HH:mm') for field in fields]
                if fields[0].property('emptyPeriod') and start == end == '00:00':
                    continue
                if start >= end or (rows and start < rows[-1]['end_time']):
                    self.note.setText(f'请检查第 {i} 节的起止时间及与上一节的间隔。')
                    return
                rows.append(dict(period_index=i, start_time=start, end_time=end))
        self.send(dict(rows=rows))

    def send(self, body):
        cloud = self.cloud
        if (not cloud.can(capability(self.key)) or self.snapshot['date'] != date.today().isoformat()
                or cloud.snapshot['revision'] != self.snapshot['revision']):
            self.note.setText('已离线、权限或数据已变更。请重新打开核对。')
            return
        route = 'messages'
        if self.key != 'messages':
            route = 'today/' + self.key
            body['date'] = self.snapshot['date']
        body['expectedRevision'] = self.snapshot['revision']
        self.saving = True
        self.setEnabled(False)
        cloud.device(route, body, self.saved)

    def reject(self):
        if not self.saving:
            super().reject()

    def saved(self, status, obj):
        self.saving = False
        self.setEnabled(True)
        if status == 200:
            self.accept()
            self.cloud.poll()
        else:
            self.note.setText(obj.get('message', '无法确认保存结果，请检查连接并重新同步。'))


class CloudLists(QDialog):
    """按需请求授权数据，退出后销毁，不将完整名单写入本地数据库。"""
    def __init__(self, cloud, key, parent):
        super().__init__(parent)
        self.cloud = cloud
        self.key = key
        self.weekly = key.startswith('weekly_')
        self.revision = cloud.snapshot['revision']
        self.loading = None
        self.saving = False
        self.setWindowTitle({'students': '学生名单', 'courses': '课程管理', 'countdowns': '倒计时',
                             'weekly_classlist': '每周课表', 'weekly_lesson_times': '每周作息'}[key])
        self.resize(670, 600)
        box = QVBoxLayout(self)
        self.note = label('正在读取云端数据…')
        box.addWidget(self.note)
        self.tabs = QTabWidget()
        self.tabs.tabBar().setVisible(self.weekly)
        self.forms, self.rows = [], []
        for day in ('一二三四五六日' if self.weekly else '一'):
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            area = QWidget()
            self.forms.append(QFormLayout(area))
            self.rows.append([])
            scroll.setWidget(area)
            self.tabs.addTab(scroll, '周' + day)
        box.addWidget(self.tabs)
        actions = QHBoxLayout()
        box.addLayout(actions)
        self.add_btn = button(actions, '添加一行', lambda: self.add(self.tabs.currentIndex(), {}))
        actions.addStretch()
        button(actions, '取消', self.reject)
        self.submit = button(actions, '保存到云端', self.save, True)
        self.submit.setEnabled(False)
        self.add_btn.setEnabled(False)
        cloud.changed.connect(self.check)
        if key == 'countdowns':
            self.loaded(200, dict(rows=cloud.settings['countdowns'], revision=self.revision))
        else:
            self.loading = cloud.device('edit/' + key, None, self.loaded)

    def reject(self):
        if not self.saving:
            super().reject()

    def done(self, result):
        if self.loading:
            self.loading.abort()
        super().done(result)

    def check(self):
        if not self.cloud.can(capability(self.key)):
            self.done(QDialog.Rejected)
        elif self.cloud.snapshot['revision'] != self.revision:
            self.note.setText('数据有变化，请重新打开后再修改。')
            self.submit.setEnabled(False)

    def loaded(self, status, obj):
        self.loading = None
        if status != 200 or obj.get('revision') != self.revision:
            self.note.setText('无法读取，权限或数据可能已变更，请同步后重新打开。')
            return
        for item in obj['rows']:
            index = item.get('weekday', 1) - 1
            slot = item.get('lesson_index', item.get('period_index', 1))
            while len(self.rows[index]) < slot - 1:
                self.add(index, {'start_time': '00:00', 'end_time': '00:00', 'gap': True})
            self.add(index, item)
        self.note.setText('保存会同步到本班所有设备。' + ('临时调整优先于周模板。' if self.weekly else ''))
        self.add_btn.setEnabled(True)
        self.submit.setEnabled(True)

    def add(self, day, item):
        if self.weekly and len(self.rows[day]) >= 50:
            return
        line = QHBoxLayout()
        if self.key == 'weekly_lesson_times':
            fields = [ScheduleTimeEdit('上课时间'), ScheduleTimeEdit('下课时间')]
            fields[0].setTime(QTime.fromString(item.get('start_time', '08:00'), 'HH:mm'))
            fields[1].setTime(QTime.fromString(item.get('end_time', '08:40'), 'HH:mm'))
            fields[0].setProperty('emptyPeriod', bool(item.get('gap')))
        elif self.key == 'countdowns':
            fields = [QLineEdit(item.get('label', '')), DateButton(
                QDate.fromString(item['date'], Qt.ISODate) if item else QDate.currentDate())]
        else:
            fields = [QLineEdit(item.get('course_name' if self.weekly else 'name', ''))]
        for field in fields:
            line.addWidget(field)
        row = (item.get('id'), fields)
        self.rows[day].append(row)
        button(line, '移除', lambda: self.remove(day, row))
        self.forms[day].addRow(str(len(self.rows[day])), line)

    def remove(self, day, row):
        i = self.rows[day].index(row)
        self.rows[day].pop(i)
        form = self.forms[day]
        form.removeRow(i)
        for j in range(i, form.rowCount()):
            form.itemAt(j, QFormLayout.LabelRole).widget().setText(str(j+1))

    def save(self):
        if not self.cloud.can(capability(self.key)):
            self.note.setText('无法保存，请检查连接和权限。')
            return
        rows = []
        for day, items in enumerate(self.rows, 1):
            previous = ''
            for i, (rid, fields) in enumerate(items, 1):
                if self.key == 'weekly_lesson_times':
                    start, end = [v.time().toString('HH:mm') for v in fields]
                    if fields[0].property('emptyPeriod') and start == end == '00:00':
                        continue
                    if start < previous or start >= end:
                        self.tabs.setCurrentIndex(day-1)
                        self.note.setText(f'请检查第 {i} 节的起止时间。')
                        return
                    previous = end
                    rows.append(dict(weekday=day, period_index=i, start_time=start, end_time=end))
                elif self.weekly:
                    rows.append(dict(weekday=day, lesson_index=i, course_name=fields[0].text().strip()))
                elif self.key == 'countdowns':
                    rows.append(dict(label=fields[0].text().strip(), date=fields[1].date().toString(Qt.ISODate)))
                else:
                    rows.append(dict(id=rid, name=fields[0].text().strip()))
        route = {'weekly_classlist': 'weekly/classlist',
                 'weekly_lesson_times': 'weekly/lesson-times'}.get(self.key, 'edit/' + self.key)
        self.saving = True
        self.setEnabled(False)
        self.cloud.device(route, dict(rows=rows, expectedRevision=self.revision), self.saved)

    def saved(self, status, obj):
        self.saving = False
        self.setEnabled(True)
        if status == 200:
            self.accept()
            self.cloud.poll()
        else:
            self.note.setText(obj.get('message', '请检查连接并重新同步。'))
