"""Qt main window. All QWidget access is confined to the GUI thread."""
import os
import sys
import time
import logging
from concurrent.futures import ThreadPoolExecutor
from PySide6.QtCore import Qt, QTimer, Signal, Slot, QUrl
from PySide6.QtGui import QIcon, QDesktopServices, QShortcut, QKeySequence
from PySide6.QtWidgets import (QWidget, QHBoxLayout, QStackedWidget, QMessageBox, QFrame,
                               QSizePolicy, QApplication)
from app.qt_anchors import Window, setup, name, state, duration
from app.qt_common import column, row, heading, button, label, rule, Grid
from app.qt_style import apply, icon
from app.qt_records import Records
from app.qt_settings import Settings
from app.db import fmt_ts, fmt_dur

PAGES = ("监控概览", "主播管理", "直播历史", "推送记录", "程序设置")
LOG = logging.getLogger(__name__)


class Overview(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        box = column(self)
        heading(box, "监控概览", button("打开日志", host.actions["open_logs"]), button("立即检测", host.check, "add"))
        self.health = label("", 18, True)
        self.last = label("", 14, muted=True)
        row(box, self.health, None, self.last, margins=(24, 8, 24, 18))
        self.warn = label("", 14)
        self.warn.setWordWrap(True)
        self.warn.setContentsMargins(24, 0, 24, 14)
        box.addWidget(self.warn)
        rule(box)
        self.live = label("", 17, True)
        row(box, self.live, None, button("管理主播  →", lambda: host.go(1), "quiet"),
            margins=(24, 12, 17, 10))
        self.grid = Grid(["主播", "直播标题", "已播时长", "开播通知"], [168, 0, 108, 104], 54)
        self.grid.cellDoubleClicked.connect(lambda *_: self.open())
        QShortcut(QKeySequence("Return"), self.grid, activated=self.open).setContext(Qt.WidgetShortcut)
        box.addWidget(self.grid, 1)
        rule(box)
        row(box, label("运行明细", 17, True), None, button("测试推送", host.test_push),
            button("推送记录  →", lambda: host.go(3), "quiet"), margins=(24, 14, 17, 6))
        self.fields = []
        for title in ("检测计划", "B 站接口", "最近推送", "运行时间"):
            value = label("", 15)
            value.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            line = row(box, label(title, 14, muted=True), margins=(24, 6, 24, 6))
            line.addWidget(value, 1)
            self.fields.append(value)
        box.addSpacing(18)

    def open(self):
        a = self.host.db.get_anchor(self.grid.selected_key()) if self.grid.selected_key() else None
        if a:
            self.host.room(a)

    def refresh(self, ov):
        stale = ov["paused"] or ov["health"] != "ok"
        self.health.setText(ov["health_label"])
        self.last.setText("上次成功检测   " + fmt_ts(ov["last_success_check"]))
        self.last.setToolTip(ov["last_api_error"])
        warnings = [ov["config_warning"], "" if ov["bark_configured"] else "尚未配置 Bark 密钥，请到程序设置添加设备。",
                    f"{ov['failed_push_count']} 条通知未完全送达，可在推送记录中重发。" if ov["failed_push_count"] else ""]
        self.warn.setText("   ".join(filter(None, warnings)))
        self.warn.setVisible(any(warnings))
        rows = [a for a in self.host.db.list_anchors() if state(a) == 1]
        self.live.setText(("上次检测在播" if stale else "正在直播") + f"   {len(rows)} / {ov['anchor_count']}")
        data = []
        for a in rows:
            if stale:
                a["_until"] = a["last_checked_ts"]
            data.append([name(a), a["title"] or "未设置标题", duration(a), "开启" if a["notify_start"] else "关闭"])
        self.grid.fill([a["uid"] for a in rows], data, "暂无在播主播" if ov["anchor_count"] else "请先在主播管理中添加或启用主播")
        bark = ov["last_bark"] or {}
        next_in = max(0, int(ov["next_check_ts"] - time.time()))
        values = ["恢复监控后继续" if ov["paused"] else f"每 {ov['interval_sec']} 秒   ·   {next_in} 秒后检测",
                  f"{ov['api_health']}   ·   {ov['api_latency_ms'] or '—'} ms",
                  (fmt_ts(bark.get("ts"))[11:]+"   "+str(bark.get("text"))) if bark else "暂无推送记录",
                  fmt_dur(ov["uptime_sec"])]
        for field, val in zip(self.fields, values):
            field.setToolTip(val)
            field.setText(field.fontMetrics().elidedText(val, Qt.ElideRight, max(350, self.width()-165)))


class MonitorGUI(QWidget):
    dispatch = Signal(object)

    def __init__(self, engine, db, cfg, secret_store, paths, actions, start_visible=True, demo=False):
        app = setup()
        super().__init__()
        self.app = app
        app.setQuitOnLastWindowClosed(demo)
        self.demo, self.actions, self.paths = demo, actions, paths
        self.engine, self.db, self.cfg, self.secrets = engine, db, cfg, secret_store
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="QtWork")
        self.dispatch.connect(self.execute, Qt.QueuedConnection)
        self._current_page = PAGES[0]
        self._visible = self.closed_ui = self.collapsed = False
        self._refresh_job = None
        self.ms = self.ticks = self.peak = self.pending = 0
        self.engine.gui_perf_provider = self.stats
        self.setWindowTitle("B站直播监控助手" + ("   ·   示例数据" if demo else ""))
        self.setWindowIcon(QIcon(paths["icon_path"]))
        self.setMinimumSize(780, 570)
        self.resize(1130, 744)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.rail = QFrame()
        self.rail.setObjectName("rail")
        side = column(self.rail)
        self.brand = label("直播监控", 18, True)
        self.fold = button("", self.toggle, "quiet", "收起或展开侧栏  Ctrl+B")
        self.fold.setFixedWidth(40)
        self.brand_line = row(side, self.brand, None, self.fold, margins=(22, 18, 10, 21))
        self.nav = []
        for i, page in enumerate(PAGES):
            b = button(page, lambda j=i: self.go(j), "nav", f"{page}   Ctrl+{i+1}")
            b.setCheckable(True)
            row(side, b, margins=(10, 2, 10, 2))
            self.nav.append(b)
            QShortcut(QKeySequence(f"Ctrl+{i+1}"), self, activated=lambda j=i: self.go(j))
        side.addStretch()
        self.signal = label("", 14, True)
        self.summary = label("", 14, muted=True)
        for obj in (self.signal, self.summary):
            obj.setContentsMargins(21, 4, 10, 4)
            side.addWidget(obj)
        self.pause = button("暂停监控", self.pause_toggle)
        row(side, self.pause, margins=(14, 10, 14, 15))
        self.folder = button("", lambda: os.startfile(paths["data_dir"]), "quiet", "打开数据目录")
        self.mode = button("", self.flip, "quiet", "切换浅色与深色")
        self.bottom = row(side, self.folder, None, self.mode, margins=(10, 0, 10, 12))
        layout.addWidget(self.rail)
        work = self.work = QWidget()
        right = column(work)
        self.stack = QStackedWidget()
        right.addWidget(self.stack, 1)
        self.message = label("", 14, True)
        self.message.setContentsMargins(24, 8, 24, 12)
        self.message.setWordWrap(True)
        self.message.hide()
        right.addWidget(self.message)
        layout.addWidget(work, 1)
        self.ttl = QTimer(self)
        self.ttl.setSingleShot(True)
        self.ttl.timeout.connect(self.message.hide)
        self.overview = Overview(self)
        self.anchors = Window(db, paths, demo, engine)
        self.history = Records(self)
        self.push = Records(self, True)
        self.settings = Settings(self)
        for page in (self.overview, self.anchors, self.history, self.push, self.settings):
            self.stack.addWidget(page)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.theme(cfg.get("theme"), False)
        self.app.styleHints().colorSchemeChanged.connect(self.system_change)
        QShortcut(QKeySequence("Ctrl+B"), self, activated=self.toggle)
        QShortcut(QKeySequence("F5"), self, activated=self.check)
        self.reflow()
        self.go(0)
        if start_visible:
            self.show_impl()

    def stats(self):
        return dict(toolkit="PySide6", tick_avg_ms=round(self.ms/max(1,self.ticks),2), tick_max_ms=round(self.peak,2),
                    queue_backlog_now=self.pending, tick_count=self.ticks, visible=self._visible)

    def theme(self, mode, persist=True):
        if persist:
            self.cfg.save({"theme": mode})
        self.dark = mode == "Dark" or (mode == "System" and self.app.styleHints().colorScheme() == Qt.ColorScheme.Dark)
        apply(self.dark)
        if sys.platform == "win32":
            import ctypes
            flag = ctypes.c_int(int(self.dark))
            ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(int(self.winId())), 20,
                                                       ctypes.byref(flag), ctypes.sizeof(flag))
        self.settings.theme.setCurrentIndex(self.settings.theme.findData(mode))
        for b, key in zip(self.nav+[self.fold, self.folder, self.mode],
                          ["overview","anchors","history","pushes","settings","panel","folder","sun" if self.dark else "contrast"]):
            b.setIcon(icon(key))
        self.anchors.table.viewport().update()

    def system_change(self, *_):
        if self.cfg.get("theme") == "System":
            self.theme("System", False)

    def flip(self):
        self.theme("Light" if self.dark else "Dark")

    def toggle(self):
        self.collapsed = not self.collapsed
        self.reflow()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if hasattr(self, "bottom"):
            self.reflow()

    def reflow(self):
        small = self.collapsed or self.width() < 970
        if getattr(self, "compact", None) == small:
            return
        self.compact = small
        self.rail.setFixedWidth(78 if small else 195)
        self.brand_line.setContentsMargins(8 if small else 22, 18, 19 if small else 10, 21)
        for obj in (self.brand, self.signal, self.summary):
            obj.setVisible(not small)
        for i, b in enumerate(self.nav):
            b.setText("" if small else "  "+PAGES[i])
            b.setStyleSheet("text-align:center;padding:0px" if small else "")
        self.pause.setStyleSheet("padding:0px" if small else "")
        self.folder.setText("" if small else " 数据目录")
        self.bottom.setContentsMargins(1 if small else 10, 0, 1 if small else 10, 12)
        self.bottom.setSpacing(0)
        for b in (self.folder, self.mode):
            b.setStyleSheet("padding:0px" if small else "")
            b.setFixedWidth(37 if small else (114 if b == self.folder else 40))
        self.update_pause()
        # 在本次缩放内完成侧栏断点切换，避免内容区延后一帧才填满。
        self.layout().activate()
        self.work.layout().activate()

    def update_pause(self):
        self.pause.setText(("恢复" if self.engine.paused else "暂停")+("" if self.compact else "监控"))

    def pause_toggle(self):
        self.engine.toggle_paused()
        self.refresh()

    def check(self):
        if self.engine.paused:
            return self.notice("监控已暂停，请先恢复监控。")
        self.engine.request_check_now()
        self.notice("已请求立即检测" if not self.demo else "示例名单已刷新")
        self.refresh()

    def go(self, i):
        self._current_page = PAGES[i]
        self.stack.setCurrentIndex(i)
        for j, b in enumerate(self.nav):
            b.setChecked(j == i)
        self.refresh()

    def _show_page(self, page):
        self.go(PAGES.index(page))

    def refresh(self):
        if self.closed_ui:
            return
        start = time.perf_counter()
        ov = self.engine.get_overview()
        self.update_pause()
        self.signal.setText("●   " + ("示例数据" if self.demo and not ov["paused"] else ov["health_label"].split("，")[0][:8]))
        self.signal.setToolTip(ov["health_label"])
        self.summary.setText(f"监控 {ov['anchor_count']} 位   ·   在播 {ov['live_count']} 位")
        page = self.stack.currentWidget()
        if page == self.overview:
            page.refresh(ov)
        elif page == self.anchors:
            page.reload()
        elif page in (self.history, self.push):
            page.refresh()
        elapsed = (time.perf_counter()-start)*1000
        self.ms += elapsed
        self.peak = max(self.peak, elapsed)
        self.ticks += 1

    def test_push(self):
        if not self.secrets.get_keys():
            return self.info("请先在程序设置中添加 Bark 设备密钥。")
        if self.demo:
            return self.notice("示例模式不发送真实通知。")
        if self.stack.currentWidget() == self.settings:
            try:
                self.cfg.save({"bark_server": self.settings.server()})
            except ValueError as exc:
                return self.info(str(exc))
        nid = self.engine.send_test_bark()
        self.notice("测试通知已加入队列")
        def poll(left=25):
            if self.closed_ui:
                return
            item = self.db.get_notification(nid)
            if item and item["status"] in ("success", "partial", "failed"):
                self.notice(item["last_error"] or item["detail"] or "测试已完成")
            elif left:
                QTimer.singleShot(1200, self, lambda: poll(left-1))
        poll()

    def room(self, a):
        QDesktopServices.openUrl(QUrl(f"https://live.bilibili.com/{a['room_id'] or a['uid']}"))

    def notice(self, text):
        self.message.setText(text)
        self.message.show()
        self.ttl.start(4500)

    def info(self, text):
        QMessageBox.information(self, "直播监控", str(text))

    def async_call(self, work, callback):
        def finish(f):
            try:
                callback(f.result())
            except Exception as exc:
                self.info(str(exc))
        self.pool.submit(work).add_done_callback(lambda f: self.post_ui(lambda: finish(f)))

    @Slot(object)
    def execute(self, callback):
        self.pending -= 1
        if not self.closed_ui:
            callback()

    def post_ui(self, fn):
        if not self.closed_ui:
            self.pending += 1
            self.dispatch.emit(fn)

    def is_visible(self):
        return self._visible

    def show_window(self):
        self.post_ui(self.show_impl)

    def show_impl(self):
        self._visible = True
        self.refresh()
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.raise_()
        self.activateWindow()
        self.timer.start(1000)
        self._refresh_job = self.timer

    def hide_window(self):
        self.post_ui(self.hide_impl)

    def hide_impl(self):
        self._visible = False
        self.timer.stop()
        self._refresh_job = None
        self.hide()

    def closeEvent(self, event):
        if self.demo:
            if self.anchors.job:
                event.ignore()
                return
            self.destroy()
            event.accept()
        else:
            self.hide_impl()
            event.ignore()

    def destroy(self):
        if self.closed_ui:
            return
        self.closed_ui = True
        self.hide_impl()
        self.pool.shutdown(wait=True, cancel_futures=True)
        if self.anchors.job:
            self.anchors.job.wait()
        self.app.quit()

    def mainloop(self):
        return self.app.exec()
