import sys
from pathlib import Path
from urllib.parse import urlparse
from PySide6.QtCore import Qt
from PySide6.QtGui import QPainter, QColor
from PySide6.QtWidgets import (QWidget, QComboBox, QLineEdit, QSpinBox, QScrollArea, QStackedWidget,
                               QButtonGroup, QFileDialog, QMessageBox, QCheckBox)
from app import autostart
from app.qt_motion import TabLine, Tween, draw_switch
from app.security import key_label
from app.config import _RANGES
from app.qt_style import Choice, Number
from app.qt_common import label, button, column, row, heading, rule
from app.qt_style import colors

SOUNDS = "minuet alarm bell birdsong bloom calypso chime choo descent electronic fanfare glass gotosleep horn ladder mailsent multiwayinvitation newmail newsflash noir paymentsuccess shake sherwoodforest silence spell suspense telegraph tiptoes typewriters update".split()


class Switch(QCheckBox):
    def __init__(self, title):
        super().__init__()
        self.setFixedSize(48, 34)
        self.setAccessibleName(title)
        self.setCursor(Qt.PointingHandCursor)
        self.motion = Tween(self, 160, lambda _: self.update())
        self.toggled.connect(lambda on: self.motion.move(int(not on), int(on)))

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        if not self.isEnabled():
            p.setOpacity(.45)
        draw_switch(p, 6, 7, self.motion.currentValue() or 0)
        if self.hasFocus() or self.underMouse():
            p.setPen(QColor(colors["muted"]))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(3, 4, 42, 26, 13, 13)
        p.end()


class Settings(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.fields = {}
        self.loading = True
        self.dirty = False
        box = column(self)
        self.save_btn = button("保存更改", self.save, "add")
        self.status = label("", 14, muted=True)
        heading(box, "程序设置", self.status, self.save_btn)
        tabs = row(box, margins=(24, 0, 24, 0), gap=18)
        self.group = QButtonGroup(self)
        self.stack = QStackedWidget()
        self.panes = []
        for i, name in enumerate(["Bark 推送", "通知样式", "检测与通知", "系统与外观"]):
            b = button(name)
            b.setProperty("tab", True)
            b.setCheckable(True)
            b.setChecked(i == 0)
            b.setFixedHeight(44)
            self.group.addButton(b, i)
            tabs.addWidget(b)
            sc = QScrollArea()
            sc.setWidgetResizable(True)
            body = QWidget()
            sc.setWidget(body)
            self.panes.append(column(body))
            self.stack.addWidget(sc)
        tabs.addStretch()
        self.line = TabLine(self, self.group)
        self.group.idClicked.connect(self.select)
        rule(box)
        box.addWidget(self.stack)
        self.entry(0, "bark_server", "服务器地址", "可使用 Bark 官方服务或自建服务器。")
        self.keys = Choice()
        self.keys.setMinimumWidth(255)
        self.remove = button("移除", self.remove_key)
        row(self.panes[0], label("已配置设备", 16, True), None, self.keys, self.remove, margins=(24, 20, 24, 6))
        self.new = QLineEdit()
        self.new.setPlaceholderText("粘贴 Bark 设备密钥")
        self.new.setEchoMode(QLineEdit.Password)
        self.new.returnPressed.connect(self.add_key)
        row(self.panes[0], self.new, button("添加密钥", self.add_key), button("发送测试推送", host.test_push))
        self.storage = label("", 14, muted=True)
        row(self.panes[0], self.storage, margins=(24, 0, 24, 20))
        rule(self.panes[0])
        for k, t, desc in [("bark_icon","附带主播头像","在通知中显示主播头像。"),
                           ("bark_is_archive","保存到 Bark 历史","在设备上保留已收到的通知。")]:
            self.toggle(0, k, t, desc)
        sound = Choice()
        sound.setEditable(True)
        sound.addItems([""]+SOUNDS)
        sound.lineEdit().setPlaceholderText("默认铃声")
        self.field(1, "bark_sound", "通知铃声", "选择常用铃声或直接输入名称，留空使用默认值。", sound)
        self.combo(1, "bark_level", "通知级别", {"active":"立即提醒", "passive":"静默", "timeSensitive":"时效性通知", "critical":"重要提醒"})
        self.combo(1, "bark_group_mode", "分组方式", {"app":"按监控项目", "anchor":"按主播"})
        self.entry(1, "bark_group", "分组名称", "用于设备上的通知分组。")
        for key, text, suffix in [
            ("interval_sec","检测间隔"," 秒"),("offline_confirm_count","下播确认次数"," 次"),
            ("min_renotify_minutes","最短重复提醒间隔"," 分钟"),("catchup_window_minutes","停机补发窗口"," 分钟"),
            ("fault_remind_interval_min","故障提醒间隔"," 分钟")]:
            self.numeric(2, key, text, suffix)
        for key, text in [("notify_offline","下播通知"),("notify_title_change","直播标题变更通知"),
                          ("notify_on_first_add","首次添加时已开播也通知"),("catchup_after_downtime","补发停机期间新开播的通知"),
                          ("notify_fault","持续故障提醒"),("notify_recovery","故障恢复提醒")]:
            self.toggle(2, key, text, "")
        self.auto = Switch("登录时启动")
        self.auto.setEnabled(False)
        self.auto.clicked.connect(self.autostart)
        self.field(3, None, "登录时启动", "登录 Windows 后在托盘运行，立即生效。", self.auto)
        self.theme = self.combo(3, None, "外观", {"System":"跟随系统","Light":"浅色","Dark":"深色"})
        self.theme.activated.connect(lambda: host.theme(self.theme.currentData()))
        self.numeric(3, "log_retention_days", "日志保留时间", " 天")
        row(self.panes[3], button("导入配置", self.read), button("导出配置", self.write),
            button("完整备份（含密钥）", lambda: self.write(True)), None, margins=(24, 22, 24, 12))
        for pane in self.panes:
            pane.addStretch()
        self.load()

    def select(self, idx):
        self.stack.setCurrentIndex(idx)
        if idx == 3 and not self.host.demo:
            self.host.async_call(autostart.status, self.auto_state)

    def auto_state(self, result):
        self.auto.setChecked(bool(result["enabled"]))
        self.auto.setEnabled(True)

    def autostart(self, checked):
        self.auto.setEnabled(False)
        def done(res):
            self.auto.setChecked(checked if res[0] else not checked)
            self.auto.setEnabled(True)
            self.host.info(str(res[1]))
        self.host.async_call(lambda: autostart.set_enabled(checked, self.host.paths,
                             str(Path(sys.executable).with_name("pythonw.exe"))), done)

    def field(self, i, key, title, subtitle, ctrl):
        pane = self.panes[i]
        line = row(pane, margins=(24, 17, 24, 17))
        left = QWidget()
        texts = column(left)
        texts.addWidget(label(title, 16, True))
        if subtitle:
            sub = label(subtitle, 14, muted=True)
            sub.setWordWrap(True)
            texts.addSpacing(5)
            texts.addWidget(sub)
        line.addWidget(left, 1)
        ctrl.setAccessibleName(title)
        if isinstance(ctrl, (QLineEdit, QComboBox)):
            ctrl.setFixedWidth(248)
        line.addWidget(ctrl)
        rule(pane)
        if key:
            self.fields[key] = ctrl
            if isinstance(ctrl, Switch):
                ctrl.toggled.connect(self.changed)
            elif isinstance(ctrl, QComboBox):
                ctrl.currentTextChanged.connect(self.changed)
            elif isinstance(ctrl, QSpinBox):
                ctrl.valueChanged.connect(self.changed)
            else:
                ctrl.textChanged.connect(self.changed)
        return ctrl

    def entry(self, i, key, title, desc):
        self.field(i, key, title, desc, QLineEdit())

    def numeric(self, i, key, title, suffix):
        spin = Number()
        spin.setRange(*_RANGES[key])
        spin.setSuffix(suffix)
        spin.setFixedWidth(145)
        self.field(i, key, title, "", spin)

    def combo(self, i, key, title, choices):
        c = Choice()
        for value, text in choices.items():
            c.addItem(text, value)
        return self.field(i, key, title, "", c)

    def toggle(self, i, key, title, desc):
        self.field(i, key, title, desc, Switch(title))

    def changed(self, *_):
        if not self.loading:
            self.save_btn.setEnabled(True)
            self.dirty = True
            self.status.setText("有未保存的更改")

    def load(self):
        self.loading = True
        for k, field in self.fields.items():
            v = self.host.cfg.get(k)
            if isinstance(field, Switch):
                field.setChecked(v)
            elif isinstance(field, QSpinBox):
                field.setValue(v)
            elif isinstance(field, QComboBox):
                if field.isEditable():
                    field.setCurrentText(v)
                else:
                    field.setCurrentIndex(field.findData(v))
            else:
                field.setText(v)
        self.theme.setCurrentIndex(self.theme.findData(self.host.cfg.get("theme")))
        self.refresh_keys()
        self.loading = self.dirty = False
        self.save_btn.setEnabled(False)
        self.status.clear()

    def server(self):
        server = self.fields["bark_server"].text().strip().rstrip("/") or "https://api.day.app"
        url = urlparse(server)
        if not url.hostname or url.scheme not in ("http","https"):
            raise ValueError("请输入有效的 Bark 服务器地址。")
        return server

    def save(self):
        d = {}
        for k, f in self.fields.items():
            if isinstance(f, Switch):
                d[k] = f.isChecked()
            elif isinstance(f, QSpinBox):
                d[k] = f.value()
            elif isinstance(f, QComboBox):
                d[k] = f.currentText().strip() if f.isEditable() else f.currentData()
            else:
                d[k] = f.text().strip()
        try:
            d["bark_server"] = self.server()
            d["bark_group"] = d["bark_group"] or "B站直播"
            self.host.cfg.save(d)
        except (ValueError, OSError) as exc:
            return self.host.info(str(exc))
        self.host.engine.request_check_now()
        self.load()
        self.status.setText("已保存")

    def refresh_keys(self):
        self.keys.clear()
        store = self.host.secrets
        for i, k in enumerate(store.get_keys()):
            self.keys.addItem(f"设备 {i+1}   {key_label(k)}")
        self.remove.setEnabled(self.keys.count() > 0)
        if not self.keys.count():
            self.keys.addItem("尚未配置")
        mode = "临时示例" if self.host.demo else ("Windows 凭据管理器" if store.backend == "credential_manager" else "本机加密存储")
        self.storage.setText(f"{mode}   ·   添加和移除密钥立即生效")
        self.host.engine._bark_cfg_cache = (0, False)

    def add_key(self):
        key = self.new.text().strip()
        if len(key) < 8:
            return self.host.info("请检查设备密钥是否完整。")
        if self.host.secrets.add_key(key):
            self.new.clear()
            self.refresh_keys()
            self.host.notice("密钥已保存")

    def remove_key(self):
        if QMessageBox.question(self, "移除设备", "确定移除当前设备的通知密钥？", QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            self.host.secrets.remove_key(self.keys.currentIndex())
            self.refresh_keys()

    def read(self):
        path, _ = QFileDialog.getOpenFileName(self, "导入配置", "", "JSON (*.json)")
        if path and QMessageBox.question(self, "导入配置", "替换现有配置和草稿？备份中的设备密钥也会一并导入。") == QMessageBox.Yes:
            ok, msg = self.host.cfg.import_from(path, self.host.secrets)
            if ok:
                self.host.engine.paused = self.host.cfg.get("paused")
                self.load()
                self.host.theme(self.host.cfg.get("theme"))
                self.host.engine.request_check_now()
            self.host.info(msg)

    def write(self, secret=False):
        if secret and QMessageBox.question(self, "完整备份", "备份包含明文设备密钥，请妥善保管。继续导出？",
                                           QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        path, _ = QFileDialog.getSaveFileName(self, "导出配置", str(Path(self.host.paths["export_dir"])/("完整备份.json" if secret else "配置.json")), "JSON (*.json)")
        if path:
            self.host.cfg.export_to(path, self.host.secrets, include_secrets=secret)
            self.host.notice("已导出配置")
