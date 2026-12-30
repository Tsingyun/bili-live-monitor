"""独立的 Qt 名单窗口。后台监控和推送仍由主程序持有。"""
import sys
import hashlib
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import Qt, QAbstractTableModel, QModelIndex, QTimer, QRect, QThread, Signal, QUrl
from PySide6.QtGui import (QColor, QFont, QFontDatabase, QIcon, QPixmap, QPainter,
                           QPainterPath, QDesktopServices, QShortcut, QKeySequence, QPen)
from PySide6.QtWidgets import (QApplication, QWidget, QTableView, QHeaderView, QStyledItemDelegate,
    QStyle, QHBoxLayout, QVBoxLayout, QLabel, QPushButton, QLineEdit, QButtonGroup,
    QMenu, QMessageBox, QInputDialog, QAbstractItemView)
from app.qt_motion import TabLine, ClearButton, draw_switch, flip_cell
from app.paths import ensure_dirs, INSTALL_DIR
from app.db import Database
from app.config import ConfigManager
from app.monitor import MonitorEngine
from app.ipc import ipc_call

from app.qt_style import apply, colors

STATES = {-2: "已暂停", -1: "待检测", 0: "未开播", 1: "直播中", 2: "轮播"}
def font(size, bold=False):
    f = QFont(QApplication.font())
    f.setPixelSize(size)
    f.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
    return f


def state(a):
    return a["live_status"] if a["enabled"] else -2


def name(a):
    return a["custom_name"] or a["name"] or str(a["uid"])


def duration(a):
    start = a["last_start_ts"] or a["session_first_seen"]
    end = a.get("_until", time.time())
    if not start or not end or state(a) != 1:
        return "—"
    h, rem = divmod(max(0, int(end - start)), 3600)
    return f"{h:02}:{rem//60:02}:{rem%60:02}"


class Anchors(QAbstractTableModel):
    headers = ["主播", "状态", "已播时长", "监控", "通知", "操作"]

    def __init__(self):
        super().__init__()
        self.rows = []

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else 6

    def headerData(self, col, orientation, role):
        if orientation == Qt.Horizontal and col == 0 and role == Qt.TextAlignmentRole:
            return Qt.AlignLeft | Qt.AlignVCenter
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.headers[col]

    def data(self, index, role):
        if not index.isValid() or role not in (Qt.DisplayRole, Qt.ToolTipRole, Qt.AccessibleTextRole):
            return None
        a = self.rows[index.row()]
        col = index.column()
        if col == 0 and role == Qt.ToolTipRole:
            return f"{name(a)}  ·  UID {a['uid']}  ·  房间 {a['room_id']}\n{a['title']}"
        return (name(a), STATES.get(state(a), "待检测"), duration(a),
                "监控已开启" if a["enabled"] else "监控已关闭",
                "通知已开启" if a["notify_start"] else "通知已关闭", "更多操作")[col]


class RowPainter(QStyledItemDelegate):
    def __init__(self, table, avatar_dir):
        super().__init__(table)
        self.table = table
        self.folder = Path(avatar_dir)
        self.cache = {}
        self.retry = {}

    def avatar(self, a):
        key = (a["uid"], a["face"])
        if time.monotonic() >= self.retry.get(key, 0):
            digest = hashlib.md5(a["face"].encode()).hexdigest()[:10]
            path = self.folder / f"{key[0]}_{digest}.jpg"
            if not a["face"]:
                path = next(self.folder.glob(f"{key[0]}_*.jpg"), None)
            pix = QPixmap(str(path)) if path and path.is_file() else QPixmap()
            self.cache[key] = pix
            self.retry[key] = time.monotonic() + (2 if pix.isNull() and a["face"] else 90)
            if pix.isNull() and a["face"] and self.loader:
                self.loader(a["face"], a["uid"])
        return self.cache[key]

    def paint(self, p, opt, index):
        INK, MUTED = colors["ink"], colors["muted"]
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        r = opt.rect
        c = r.center()
        col = index.column()
        a = index.model().rows[index.row()]
        s = state(a)
        selected = opt.state & QStyle.State_Selected
        hover = self.table.rowAt(self.table.viewport().mapFromGlobal(self.table.cursor().pos()).y())
        p.fillRect(r, QColor(colors["active"] if selected else colors["hover"] if hover == index.row() and self.table.underMouse() else colors["base"]))
        p.fillRect(r.left(), r.bottom(), r.width(), 1, QColor(colors["line"]))
        p.setFont(font(15))
        p.setPen(QColor(MUTED))
        if col == 0:
            x = r.x() + 24
            face = QRect(x, c.y()-21, 42, 42)
            pix = self.avatar(a)
            if pix.isNull():
                bg, fg = colors["active"], INK
                p.setBrush(QColor(bg))
                p.setPen(Qt.NoPen)
                p.drawEllipse(face)
                p.setPen(QColor(fg))
                p.setFont(font(18, True))
                p.drawText(face, Qt.AlignCenter, name(a)[0].upper())
            else:
                p.save()
                path = QPainterPath()
                path.addEllipse(face)
                p.setClipPath(path)
                p.drawPixmap(face, pix)
                p.restore()
            for y, value, size, color in [
                (-24, name(a), 17, INK),
                (1, a["title"] or f"UID {a['uid']}  ·  房间 {a['room_id']}", 14, MUTED)]:
                p.setFont(font(size, size == 17))
                p.setPen(QColor(color))
                box = QRect(x+56, c.y()+y, r.width()-92, 23)
                p.drawText(box, Qt.AlignVCenter | Qt.AlignLeft,
                           p.fontMetrics().elidedText(value, Qt.ElideRight, box.width()))
        elif col == 1:
            narrow = self.table.isColumnHidden(2) and s == 1
            color = QColor(INK if s == 1 else MUTED)
            y = c.y() - (10 if narrow else 0)
            p.setPen(Qt.NoPen)
            p.setBrush(color if s in (1, 2) else QColor(colors["muted"]))
            p.drawEllipse(c.x()-31, y-3, 7, 7)
            p.setPen(color)
            p.setFont(font(15, s == 1))
            p.drawText(QRect(c.x()-16, y-13, 60, 26), Qt.AlignVCenter | Qt.AlignLeft, index.data())
            if narrow:
                p.setPen(QColor(MUTED))
                p.setFont(font(13))
                p.drawText(r.translated(0, 12), Qt.AlignCenter, duration(a))
        elif col == 2:
            p.setPen(QColor(INK if s == 1 else colors["muted"]))
            p.drawText(r, Qt.AlignCenter, duration(a))
        elif col in (3, 4):
            on = a["enabled" if col == 3 else "notify_start"]
            anim = self.table.motions.get((a["uid"], col))
            draw_switch(p, c.x()-18, c.y()-10, anim.currentValue() if anim else float(on))
        else:
            p.setBrush(QColor(MUTED))
            p.setPen(Qt.NoPen)
            for dx in (-7, 0, 7):
                p.drawEllipse(c.x()+dx-2, c.y()-2, 4, 4)
        if opt.state & QStyle.State_HasFocus and self.table.hasFocus():
            p.setPen(QPen(QColor(INK), 1))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r.adjusted(2, 2, -3, -3), 4, 4)
        p.restore()

class Task(QThread):
    def __init__(self, work):
        super().__init__()
        self.work = work

    def run(self):
        try:
            self.result = self.work()
        except Exception as exc:
            self.result = False, str(exc)


class Table(QTableView):
    def mouseReleaseEvent(self, event):
        self.release_pos = event.position().toPoint() if event.button() == Qt.LeftButton else None
        super().mouseReleaseEvent(event)

    def mouseMoveEvent(self, event):
        super().mouseMoveEvent(event)
        row = self.rowAt(event.position().toPoint().y())
        if row != getattr(self, "hover_row", None):
            self.hover_row = row
            self.viewport().update()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.viewport().update()


class Window(QWidget):
    def __init__(self, db, paths, demo=False, engine=None):
        super().__init__()
        self.db, self.paths, self.demo = db, paths, demo
        self.job = None
        self.setWindowTitle("B站直播监控助手" + ("  ·  示例数据" if demo else ""))
        self.setWindowIcon(QIcon(paths["icon_path"]))
        self.setMinimumSize(650, 420)
        self.resize(960, 710)
        self.engine = engine
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        def line(top, bottom):
            row = QHBoxLayout()
            row.setContentsMargins(24, top, 24, bottom)
            row.setSpacing(12)
            layout.addLayout(row)
            return row

        top = line(22, 12)
        title = QLabel("主播管理")
        title.setFont(font(23, True))
        top.addWidget(title)
        self.total = QLabel()
        self.total.setObjectName("muted")
        top.addWidget(self.total)
        top.addStretch()
        self.search = QLineEdit()
        self.search.setAccessibleName("搜索主播")
        self.search.setPlaceholderText("搜索昵称、标题或 UID")
        self.clear_search = ClearButton(self.search)
        self.search.setFixedHeight(37)
        top.addWidget(self.search)
        self.add = QPushButton("＋  添加主播")
        self.add.setObjectName("add")
        self.add.setFixedSize(118, 37)
        self.add.clicked.connect(self.add_anchor)
        top.addWidget(self.add)
        tabs = line(0, 0)
        self.group = QButtonGroup(self)
        self.filters = [None, 1, 0, 2, -2]
        for i, text in enumerate(["全部", "直播中", "未开播", "轮播", "已暂停"]):
            btn = QPushButton(text)
            btn.setProperty("tab", True)
            btn.setCheckable(True)
            btn.setChecked(i == 0)
            btn.setFixedHeight(44)
            self.group.addButton(btn, i)
            tabs.addWidget(btn)
        tabs.addStretch()
        self.check = QPushButton("立即检测")
        self.check.clicked.connect(self.check_now)
        self.check.setFixedHeight(32)
        tabs.addWidget(self.check)
        self.model = Anchors()
        t = self.table = Table()
        t.motions = {}
        t.setModel(self.model)
        self.painter = RowPainter(t, paths["avatar_dir"])
        self.painter.loader = engine._schedule_avatar_cache if engine and not demo else None
        t.setItemDelegate(self.painter)
        t.setSelectionBehavior(QAbstractItemView.SelectRows)
        t.setSelectionMode(QAbstractItemView.SingleSelection)
        t.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        t.setMouseTracking(True)
        t.setShowGrid(False)
        t.verticalHeader().hide()
        t.verticalHeader().setDefaultSectionSize(72)
        h = t.horizontalHeader()
        h.setFixedHeight(36)
        h.setFont(font(14))
        h.setSectionResizeMode(QHeaderView.Fixed)
        h.setSectionResizeMode(0, QHeaderView.Stretch)
        for i, width in enumerate([108, 112, 76, 76, 72], 1):
            t.setColumnWidth(i, width)
        h.setDefaultAlignment(Qt.AlignCenter)
        self.model.headers[0] = "主播 / 直播标题"
        h.setStyleSheet("QHeaderView::section:first {padding-left:24px;}")
        t.clicked.connect(self.click)
        t.doubleClicked.connect(lambda idx: self.action("open") if idx.column() < 3 else None)
        t.setContextMenuPolicy(Qt.CustomContextMenu)
        t.customContextMenuRequested.connect(self.menu)
        layout.addWidget(t, 1)
        self.empty = QLabel(t.viewport())
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setObjectName("muted")
        rule = QWidget()
        rule.setFixedHeight(1)
        rule.setObjectName("rule")
        layout.addWidget(rule)
        foot = line(11, 11)
        self.count = QLabel()
        self.feedback = QLabel()
        for label in (self.count, self.feedback):
            label.setObjectName("muted")
            label.setFont(font(14))
            foot.addWidget(label)
            if label is self.count:
                foot.addStretch()
        self.line = TabLine(self, self.group)
        self.group.idClicked.connect(self.reload)
        self.search.textChanged.connect(self.reload)
        for key, command in [("Ctrl+F", self.search.setFocus), ("Ctrl+N", self.add_anchor),
                             ("Esc", self.search.clear), ("F5", self.check_now)]:
            shortcut = QShortcut(QKeySequence(key), self, activated=command)
            shortcut.setContext(Qt.WidgetWithChildrenShortcut)
            if engine and key == "F5":
                shortcut.setEnabled(False)
        for key, op in [("Return","open"), ("F2","edit"), ("Delete","delete"),
                        ("Alt+Up","up"), ("Alt+Down","down"), ("Shift+F10","menu"),
                        ("Space","toggle")]:
            shortcut = QShortcut(QKeySequence(key), t, activated=lambda op=op: self.action(op))
            shortcut.setContext(Qt.WidgetShortcut)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.reload)
        self.status_job = None
        self.backend = None
        self.next_status = 0
        if not engine:
            self.timer.start(1000)
        else:
            self.check.setObjectName("quiet")
        self.reload()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.search.setFixedWidth(min(330, max(195, self.width()//3)))
        self.table.setColumnHidden(2, self.width() < 805)
        self.empty.setGeometry(0, 35, self.table.width(), 85)

    def current(self):
        idx = self.table.currentIndex()
        return self.model.rows[idx.row()] if idx.isValid() else None

    def reload(self, *_):
        if self.engine:
            self.backend = self.engine.get_overview()
        if not self.engine and not self.demo and not self.status_job and time.monotonic() >= self.next_status:
            self.status_job = Task(lambda: ipc_call(self.paths["home"], "/status", timeout=1))
            self.status_job.finished.connect(self.status_ready)
            self.status_job.start()
            self.next_status = time.monotonic() + 4
        all_rows = self.db.list_anchors()
        stale = ""
        if self.engine or not self.demo:
            if not self.backend:
                stale = "后台未连接"
            elif self.backend.get("paused"):
                stale = "监控已暂停"
            elif self.backend.get("api_health") != "正常":
                stale = "检测异常"
            for a in all_rows:
                if stale or a.get("last_error"):
                    a["_until"] = a["last_checked_ts"]
        self.total.setText(f"{len(all_rows)} 位")
        live = sum(state(a) == 1 for a in all_rows)
        self.group.button(1).setText(f"直播中  {live}")
        query = self.search.text().strip().casefold()
        status = self.filters[self.group.checkedId()]
        rows = [a for a in all_rows if (status is None or state(a) == status)
                and query in f"{name(a)} {a['name']} {a['uid']} {a['title']} {a['room_id']}".casefold()]
        old = self.model.rows
        t = self.table
        if [r["uid"] for r in old] != [r["uid"] for r in rows]:
            uid = (self.current() or {}).get("uid")
            pos = t.verticalScrollBar().value()
            # A reset invalidates the animated cells. Paint the saved values immediately.
            for motion in t.motions.values():
                motion.stop()
                motion.deleteLater()
            t.motions.clear()
            self.model.beginResetModel()
            self.model.rows = rows
            self.model.endResetModel()
            for i, a in enumerate(rows):
                if a["uid"] == uid:
                    t.setCurrentIndex(self.model.index(i, 0))
            t.verticalScrollBar().setValue(pos)
        else:
            self.model.rows = rows
            for i, a in enumerate(rows):
                if a["face"] and time.monotonic() >= self.painter.retry.get((a["uid"], a["face"]), float("inf")):
                    self.model.dataChanged.emit(self.model.index(i, 0), self.model.index(i, 0))
                if old[i] != a or state(a) == 1:
                    first, last = (0, 5) if old[i] != a else (1, 2)
                    self.model.dataChanged.emit(self.model.index(i, first), self.model.index(i, last))
        self.empty.setText("没有匹配的主播" if all_rows else "名单为空，点击右上角添加主播")
        self.empty.setVisible(not rows)
        self.count.setText(f"显示 {len(rows)} 位   ·   已启用监控 {sum(a['enabled'] for a in all_rows)} 位")
        if not self.job and not getattr(self, "message_until", 0) > time.time():
            last = max((a["last_checked_ts"] for a in all_rows), default=0)
            stamp = time.strftime("%H:%M:%S", time.localtime(last)) if last else "暂无记录"
            self.feedback.setToolTip("")
            self.feedback.setText("示例数据" if self.demo else
                                  (stale + "  ·  上次结果 " if stale else "上次检测  ") + stamp)

    def status_ready(self):
        result = self.status_job.result
        self.backend = result if isinstance(result, dict) else None
        self.status_job.deleteLater()
        self.status_job = None
        self.reload()

    def click(self, index):
        pos = self.table.release_pos
        if pos is None:
            return
        delta = pos - self.table.visualRect(index).center()
        if index.column() in (3, 4) and abs(delta.x()) <= 24 and abs(delta.y()) <= 17:
            self.action("toggle")
        elif index.column() == 5:
            self.action("menu")

    def action(self, op):
        a = self.current()
        if not a:
            return
        uid = a["uid"]
        if op == "open":
            QDesktopServices.openUrl(QUrl(f"https://live.bilibili.com/{a['room_id'] or uid}"))
        elif op == "toggle":
            col = self.table.currentIndex().column()
            if col in (3, 4):
                field = "enabled" if col == 3 else "notify_start"
                self.db.update_anchor(uid, {field: 1 - a[field]})
                flip_cell(self.table, self.table.currentIndex(), (uid, col), 1-a[field])
        elif op in ("up", "down"):
            self.db.move_anchor(uid, -1 if op == "up" else 1)
        elif op == "edit":
            text, ok = QInputDialog.getText(self, "编辑备注", f"{a['name']}   ·   UID {uid}\n备注昵称（留空恢复原名）",
                                             text=a["custom_name"])
            if ok:
                self.db.update_anchor(uid, {"custom_name": text.strip()})
        elif op == "delete":
            if QMessageBox.question(self, "移除主播", f"从监控名单移除「{name(a)}」？\n已记录的直播历史会保留。",
                                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
                self.db.delete_anchor(uid)
        elif op == "menu":
            self.menu(self.table.visualRect(self.table.currentIndex()).center())
        self.reload()

    def menu(self, pos):
        idx = self.table.indexAt(pos)
        if not idx.isValid():
            return
        self.table.setCurrentIndex(idx)
        a = self.current()
        menu = QMenu(self)
        items = {}
        for op, title in [("open","打开直播间\tEnter"), ("edit","编辑备注\tF2"),
                          ("up","上移\tAlt+↑"), ("down","下移\tAlt+↓"), ("delete","移除主播…")]:
            if op in ("up", "delete"):
                menu.addSeparator()
            items[menu.addAction(title)] = op
        choice = menu.exec(self.table.viewport().mapToGlobal(pos))
        if choice and self.current() and self.current()["uid"] == a["uid"]:
            self.action(items[choice])
        menu.deleteLater()

    def run_task(self, work, label):
        if self.job:
            return
        self.add.setEnabled(False)
        self.check.setEnabled(False)
        self.feedback.setText(label)
        self.job = Task(work)
        self.job.finished.connect(self.finish_task)
        self.job.start()

    def finish_task(self):
        ok, msg = self.job.result
        self.job.deleteLater()
        self.job = None
        self.add.setEnabled(True)
        self.check.setEnabled(True)
        self.message_until = time.time() + 5
        self.feedback.setText(msg if len(msg) < 26 else msg[:24] + "…")
        self.feedback.setToolTip(msg)
        if not ok:
            QMessageBox.warning(self, "操作未完成", msg)
        self.reload()

    def check_now(self):
        if self.engine:
            self.window().check()
            return
        def check():
            if self.demo:
                return True, "示例模式不访问直播接口"
            status = ipc_call(self.paths["home"], "/status", timeout=2)
            if not status:
                return False, "请先启动 B站直播监控助手。"
            if status.get("paused"):
                return False, "监控已暂停，请先在主窗口恢复监控。"
            reply = ipc_call(self.paths["home"], "/check", timeout=2)
            return (True, "已请求立即检测") if reply and reply.get("ok") else (False, "无法连接后台")
        self.run_task(check, "正在请求检测…")

    def add_anchor(self):
        if self.job:
            return
        value, ok = QInputDialog.getText(self, "添加主播", "输入 UID、直播间号、个人空间或直播间链接")
        if not ok or not value.strip():
            return

        def resolve():
            if self.demo:
                uid = max([a["uid"] for a in self.db.list_anchors()] + [810000]) + 1
                return self.db.add_anchor(dict(uid=uid, name=value.strip()))
            if self.engine:
                return self.engine.add_anchor_by_input(value.strip())
            cfg = ConfigManager(self.paths["config_path"])
            engine = MonitorEngine(self.db, cfg, None, avatar_dir=self.paths["avatar_dir"])
            try:
                result = engine.add_anchor_by_input(value.strip())
                if result[0]:
                    ipc_call(self.paths["home"], "/check", timeout=2)
                return result
            finally:
                engine.bili.close()
                engine.bark.session.close()
        self.run_task(resolve, "正在识别主播…")

    def closeEvent(self, event):
        if self.job:
            self.feedback.setText("请等待当前操作完成后关闭")
            event.ignore()
        else:
            self.timer.stop()
            if self.status_job:
                self.status_job.finished.disconnect(self.status_ready)
                self.status_job.wait()
            super().closeEvent(event)


def setup():
    app = QApplication.instance() or QApplication(sys.argv)
    for path in (Path(INSTALL_DIR) / "assets/fonts").glob("*.ttf"):
        QFontDatabase.addApplicationFont(str(path))
    app.setFont(QFont("HarmonyOS Sans SC" if "HarmonyOS Sans SC" in QFontDatabase.families() else "Microsoft YaHei UI"))
    app.setFont(font(15))
    app.setStyle("Fusion")
    apply(False)
    return app


def seed(db, count=7):
    examples = [
        ("北岸电台", "深夜歌回 ｜ 今天唱一些想念的歌", 1),
        ("小满的放映室", "周末电影与闲聊", 0),
        ("青柠薄荷", "陪你读书，专注自习 50 / 10", 1),
        ("一颗流浪的小行星和她的深夜音乐收藏馆", "特别企划 · 从第一支单曲听到现在，聊聊这些年最喜欢的现场和没有唱完的歌", 0),
        ("南风与海", "夏日海边的声音 · 录播精选", 2),
        ("森野弥生", "晚间钢琴练习 ｜ 可以点歌", 1),
        ("橘子汽水", "明天见！", 0)]
    for i in range(count):
        nm, title, status = examples[i % len(examples)]
        uid = 810000 + i
        db.add_anchor(dict(uid=uid, name=nm, room_id=25180000+i, title=title, live_status=status),
                      notify_start=i % 4 != 1)
        db.update_anchor(uid, dict(enabled=int(i % 7 != 6),
                                   last_start_ts=time.time()-3862-i*734 if status == 1 else 0))


def main():
    app = setup()
    demo = "--demo" in sys.argv
    tmp = TemporaryDirectory() if demo else None
    paths = ensure_dirs(tmp.name if tmp else None)
    db = Database(paths["db_path"])
    if demo:
        seed(db)
    win = Window(db, paths, demo)
    win.show()
    try:
        return app.exec()
    finally:
        db.close()
        if tmp:
            tmp.cleanup()


if __name__ == "__main__":
    sys.exit(main())
