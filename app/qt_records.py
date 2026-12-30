import time
from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtGui import QShortcut, QKeySequence
from PySide6.QtWidgets import (QWidget, QLineEdit, QFileDialog, QDialog,
                               QPlainTextEdit, QMessageBox)
from app.db import fmt_ts, fmt_dur
from app.qt_style import Choice
from app.qt_picker import AnchorPicker
from app.qt_common import label, button, column, row, heading, rule, Grid

RESULTS = dict(success="已送达", failed="失败", partial="部分成功", pending="待发送", retrying="重试中")
TYPES = dict(start="开播", offline="下播", title="标题变更", title_change="标题变更",
             test="测试", fault="故障", recovery="恢复")


class Records(QWidget):
    def __init__(self, shell, pushes=False):
        super().__init__()
        self.host, self.db, self.pushes = shell, shell.db, pushes
        self.page = 0
        self.size = 40
        self.items = {}
        box = column(self)
        if pushes:
            self.retry = button("重发选中", self.resend)
            self.all = button("重发全部失败", self.resend_all)
            self.detail = button("查看详情", self.open)
            self.filter = Choice()
            self.filter.setMinimumWidth(162)
            self.filter.addItems(["全部推送", "失败与重试中"])
            heading(box, "推送记录", self.all)
            row(box, self.filter, None, self.detail, self.retry, button("刷新", self.refresh))
            self.grid = Grid(["发送时间", "类型", "通知 / 主播", "结果", "说明 / 尝试次数"], [165, 84, 0, 94, 163])
            self.grid.itemSelectionChanged.connect(self.selection)
        else:
            self.export = button("导出 CSV", self.export_csv)
            heading(box, "直播历史", self.export)
            self.filter = AnchorPicker()
            self.date = QLineEdit()
            self.date.setPlaceholderText("日期 YYYY-MM-DD")
            self.date.setFixedWidth(164)
            self.date.setClearButtonEnabled(True)
            self.date.textChanged.connect(self.reset)
            row(box, self.filter, self.date, button("今天", lambda: self.date.setText(fmt_ts(time.time())[:10])),
                button("清除", self.date.clear, "quiet"), None)
            self.grid = Grid(["主播 / 直播标题", "状态", "开播 / 首次检测", "下播 / 心跳", "时长 / 依据", "推送"],
                             [0, 76, 140, 136, 98, 76])
        self.filter.currentIndexChanged.connect(self.reset)
        box.addSpacing(8)
        box.addWidget(self.grid, 1)
        self.grid.cellDoubleClicked.connect(lambda *_: self.open())
        QShortcut(QKeySequence("Return"), self.grid, activated=self.open).setContext(Qt.WidgetShortcut)
        self.prev = button("上一页", lambda: self.turn(-1))
        self.next = button("下一页", lambda: self.turn(1))
        self.num, self.desc = label("", 14), label("", 14, muted=True)
        rule(box)
        row(box, self.desc, None, self.prev, self.num, self.next, margins=(24, 11, 24, 11))

    def turn(self, delta):
        self.page += delta
        self.refresh()
        self.grid.scrollToTop()

    def reset(self, *_):
        self.page = 0
        self.refresh()

    def selection(self):
        for b in (self.detail, self.retry):
            b.setEnabled(self.grid.selected_key() is not None)

    def refresh(self):
        if self.pushes:
            only_failed = bool(self.filter.currentIndex())
            rows = range(self.db.notification_count(only_failed))
            counts = self.db.count_notification_status()
            self.all.setEnabled(bool(counts["failed"] + counts["partial"]))
        else:
            choices = [("全部主播", None, "")] + [(a["custom_name"] or a["name"] or str(a["uid"]), a["uid"], a["name"])
                                             for a in self.db.list_anchors()]
            if choices != getattr(self, "choices", None):
                self.choices = choices
                old = self.filter.currentData()
                self.filter.hidePopup()
                self.filter.blockSignals(True)
                self.filter.clear()
                for i, (title, uid, original) in enumerate(choices):
                    self.filter.addItem(title, uid)
                    if uid is not None:
                        alias = f" · {original}" if original and original != title else ""
                        self.filter.setItemData(i, f"{title}{alias} · UID {uid}", Qt.ToolTipRole)
                self.filter.setCurrentIndex(max(0, self.filter.findData(old)))
                self.filter.blockSignals(False)
                self.filter.sync_tip()
            try:
                rows = self.db.session_pages(self.filter.currentData(), self.date.text().strip())
                self.export.setEnabled(bool(rows))
            except ValueError:
                rows = []
                self.export.setEnabled(False)
        pages = max(1, (len(rows)+self.size-1)//self.size)
        self.page = min(max(0, self.page), pages-1)
        start = self.page*self.size
        if self.pushes:
            subset = self.db.list_notifications(only_failed, self.size, start)
        else:
            subset = [rows[i] for i in range(start, min(start+self.size, len(rows)))]
        self.items = {r["id"]: r for r in subset}
        data = []
        for r in subset:
            if self.pushes:
                reason = r["last_error"] or r["detail"] or "—"
                if r["response_code"]:
                    reason += f" · HTTP {r['response_code']}"
                data.append([fmt_ts(r["created_at"])[5:], TYPES.get(r["type"], r["type"]),
                             ("模拟 · " if r["is_simulated"] and r["type"] != "test" else "") + r["title"]+"\n"+(r["name"] or "系统")+"   "+r["group_name"], RESULTS.get(r["status"], r["status"]),
                             reason + f"\n尝试 {r['attempts']} / {r['max_attempts']}"])
            else:
                live = r["end_detected_ts"] is None
                end = r["last_seen_live_ts"] if self.host.engine.paused else time.time()
                dur = max(0, end-(r["api_start_ts"] or r["first_detected_ts"])) if live else r["duration_sec"]
                data.append([r["name"]+"\n"+r["title"], "直播中" if live else "已下播",
                             (fmt_ts(r["api_start_ts"])[5:] or "—")+"\n"+fmt_ts(r["first_detected_ts"])[5:],
                             ("进行中" if live else fmt_ts(r["end_detected_ts"])[5:])+"\n"+fmt_ts(r["last_seen_live_ts"])[11:],
                             fmt_dur(dur)+"\n"+("接口时间" if r["api_start_ts"] else "检测时间"),
                             "已推送" if r["notified"] else "未推送"])
        empty = "暂无推送记录" if self.pushes else "未找到对应场次"
        if not self.pushes and self.date.text() and not rows:
            try:
                time.strptime(self.date.text().strip(), "%Y-%m-%d")
            except ValueError:
                empty = "请输入有效日期，例如 2026-12-28"
        self.grid.fill(list(self.items), data, empty)
        self.desc.setText(f"共 {len(rows)} 条   ·   双击" + ("查看详情" if self.pushes else "打开直播间"))
        self.num.setText(f"{self.page+1} / {pages}")
        self.prev.setEnabled(self.page > 0)
        self.next.setEnabled(self.page+1 < pages)
        if self.pushes:
            self.selection()

    def export_csv(self):
        dest, _ = QFileDialog.getSaveFileName(self, "导出直播历史", str(Path(self.host.paths["export_dir"])/"直播历史.csv"), "CSV (*.csv)")
        if dest:
            uid, day = self.filter.currentData(), self.date.text().strip()
            self.host.async_call(lambda: self.db.export_sessions_csv(dest, uid, day),
                                 lambda n: self.host.info(f"已导出 {n} 条记录至 {dest}"))

    def open(self):
        r = self.items.get(self.grid.selected_key())
        if not r:
            return
        if not self.pushes:
            self.host.room(r)
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(f"推送详情  #{r['id']}")
        dlg.resize(570, 445)
        box = column(dlg)
        heading(box, RESULTS.get(r["status"], r["status"]), label(fmt_ts(r["created_at"]), 14, muted=True))
        text = QPlainTextEdit()
        text.setReadOnly(True)
        text.setPlainText(f"{r['title']}\n\n{r['body']}\n{r['url']}\n\n类型  {r['type']}     分组  {r['group_name']}\n"
                          f"级别  {r['level']}     铃声  {r['sound'] or '默认'}\n尝试  {r['attempts']} / {r['max_attempts']}     HTTP  {r['response_code'] or '—'}\n"
                          f"结果  {r['detail'] or '—'}\n错误  {r['last_error'] or '无'}")
        row(box, text)
        row(box, None, button("关闭", dlg.reject), button("重新发送", dlg.accept, "add"))
        if dlg.exec():
            self.resend(r["id"])

    def retry_args(self):
        return self.host.cfg.get("push_ttl_minutes")*60, self.host.cfg.get("push_max_attempts")

    def resend(self, nid=None):
        key = nid or self.grid.selected_key()
        if key:
            self.db.retry_notification(key, *self.retry_args())
            self.refresh()
            self.host.notice("已加入重发队列")

    def resend_all(self):
        if QMessageBox.question(self, "重发通知", "重发所有失败和部分成功的通知？已收到通知的设备也可能再次收到。",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            count = self.db.retry_failed(*self.retry_args())
            self.refresh()
            self.host.notice(f"已将 {count} 条通知加入重发队列")
