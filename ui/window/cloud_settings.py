"""班级绑定、同步状态与教师授权的班务操作。"""
from hashlib import sha256
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
    QVBoxLayout, QWidget,
)

from services.class_cloud import import_payload, school_certificate, valid_server
from services.sync_policy import capability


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


def today_dialog(cloud, key, lesson=None):
    from core.onduty_cell import split_cell
    from pandas import DataFrame
    from services.cloud_store import CloudStore, period_rows, slots
    from ui.component.temp_schedule_editor import TempScheduleEditor
    from ui.window.table_editor import TableEditor
    from ui.window.today_onduty_editor import TodayOndutyEditor

    store = CloudStore(cloud)
    day = store.day
    if key == 'onduty':
        names = store.names('students')
        jobs = store.snapshot['settings'].get('onduty_jobs', [])
        values = cloud.data['model_onduty_today']._df.iloc[:, 0].tolist()

        def save(frame):
            rows = []
            for text in frame.iloc[:, 0].fillna(''):
                if str(text).strip():
                    name, job = split_cell(str(text), names=names, jobs=jobs)
                    rows.append(dict(slot_index=len(rows)+1, student_name=name, job=job))
            store.request('today/onduty', dict(date=day, rows=rows))

        dialog = TodayOndutyEditor(DataFrame({day: values}), day, names, jobs, save)
    else:
        courses = list(cloud.courses)
        times = list(cloud.times)
        can_courses = cloud.can('edit_today_classlist')
        can_times = cloud.can('edit_today_lesson_times')
        original = slots(store.read('today')) if can_times else times
        count = max(1, len(courses), len(times), len(original))
        side = TempScheduleEditor(rows=count, sparse=True)
        side.set_original(original)
        side.set_times(times)
        initial_times = period_rows(times)
        weekly_times = period_rows(original)
        side.setEnabled(can_times)

        def occupied(values):
            return {i: v for i, v in enumerate(values, 1) if v}

        def save(frame):
            # 只改作息时不能写入临时课表，否则之后的周课表更新会被遮住。
            values = [str(v).strip() for v in frame.iloc[:, 0].fillna('')]
            changed = can_courses and occupied(values) != occupied(courses)
            time_data = None
            if can_times:
                rows = period_rows(side.collect())
                reset = rows == weekly_times
                if rows != initial_times or (reset and side.reset_requested and
                                              store.snapshot.get('time_source') == 'override'):
                    if not rows and not reset:
                        raise ValueError('临时作息不能为空，如需恢复请点击「恢复原作息」。')
                    time_data = dict(rows=rows, reset=reset)
            if changed:
                payload = dict(date=day, rows=[dict(lesson_index=i, course_name=v)
                                                for i, v in enumerate(values, 1)])
                if time_data is not None:
                    payload['times'] = time_data
                store.request('today/classlist', payload)
            elif time_data is not None:
                store.request('today/lesson-times', dict(time_data, date=day))

        selected = [(lesson.row(), 0)] if lesson is not None and lesson.isValid() else []
        frame = DataFrame({'今天': courses + [''] * (count-len(courses))})
        dialog = TableEditor(frame, selected_index=selected, filter=store.names('courses'),
                             title='调整课表', on_save=save, savepath='', default_simple=True,
                             show_size=f'{count+1}x5', row_ops=True, side_widget=side)
        if not can_courses:
            dialog.Onduty_tableView.setEnabled(False)

    def check():
        if (not cloud.snapshot or cloud.snapshot['date'] != day or
                cloud.generation != store.generation or not cloud.can(capability(key))):
            dialog.reject()
    cloud.changed.connect(check)
    dialog.finished.connect(lambda _: cloud.changed.disconnect(check))
    return dialog


def open_cloud_action(main, key, mid=None, lesson=None):
    from ui.component.dialogs import wn_random
    from ui.window.message_manager import MessageManager
    from services.cloud_store import CloudStore

    cloud = main.cloud
    if key == 'random':
        if main.reuse_dialog('wn_random'):
            main.wn_random.retry()
            return
        dialog = main.track_dialog('wn_random', wn_random(pick=cloud.pick_student))
        dialog.show()
        dialog.raise_()
        return
    if not cloud.snapshot:
        return
    if key == 'onduty' and cloud.snapshot.get('invalidDuty'):
        QMessageBox.warning(main, '值日名单待修正', '请班主任先在教师网页的「值日安排」中修正名单外的学生。')
        return
    if key == 'classlist' and not cloud.can(capability(key)):
        key = 'lesson-times'
    if not mid and not cloud.can(capability(key)):
        QMessageBox.information(main, '班级同步', '当前只读，请检查网络和教师端授权。')
        return
    if key == 'messages':
        dialog = MessageManager(main, mid, store=CloudStore(cloud))
        dialog.exec()
        dialog.deleteLater()
        return
    attr = 'wn_Onduty' if key == 'onduty' else 'wn_classlist'
    if main.reuse_dialog(attr):
        return
    try:
        dialog = today_dialog(cloud, key, lesson)
    except ValueError as error:
        QMessageBox.warning(main, '读取失败', str(error))
        return
    main.track_dialog(attr, dialog)
    dialog.show()
    dialog.raise_()
