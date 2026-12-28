from PySide6.QtCore import Qt, QSize, QRect
from PySide6.QtGui import QColor, QPen
from app.qt_style import colors
from PySide6.QtWidgets import QStyledItemDelegate, QStyle
from PySide6.QtWidgets import (QLabel, QPushButton, QHBoxLayout, QVBoxLayout, QWidget,
                               QAbstractItemView, QTableWidget, QTableWidgetItem, QHeaderView)
from app.qt_anchors import font


def label(text="", size=15, bold=False, muted=False):
    obj = QLabel(text)
    obj.setTextFormat(Qt.PlainText)
    obj.setFont(font(size, bold))
    if muted:
        obj.setObjectName("muted")
    return obj


def button(text, fn=None, kind="", hint=""):
    btn = QPushButton(text)
    btn.setObjectName(kind)
    btn.setCursor(Qt.PointingHandCursor)
    btn.setIconSize(QSize(19, 19))
    if hint:
        btn.setToolTip(hint)
        btn.setAccessibleName(hint)
    if fn:
        btn.clicked.connect(lambda: fn())
    return btn


def column(parent):
    box = QVBoxLayout(parent)
    box.setContentsMargins(0, 0, 0, 0)
    box.setSpacing(0)
    return box


def row(box, *items, margins=(24, 8, 24, 8), gap=10):
    line = QHBoxLayout()
    line.setContentsMargins(*margins)
    line.setSpacing(gap)
    for item in items:
        if item is None:
            line.addStretch()
        else:
            line.addWidget(item)
    box.addLayout(line)
    return line


def rule(box):
    obj = QWidget()
    obj.setObjectName("rule")
    obj.setFixedHeight(1)
    box.addWidget(obj)


def heading(box, title, *items):
    row(box, label(title, 24, True), None, *items, margins=(24, 22, 24, 14))


class TextRows(QStyledItemDelegate):
    """Single-line summaries and two-line records share a readable baseline."""
    def paint(self, p, opt, idx):
        p.save()
        r = opt.rect
        selected = opt.state & QStyle.State_Selected
        hover = opt.state & QStyle.State_MouseOver
        bg = "active" if selected else "hover" if hover else "base"
        p.fillRect(r, QColor(colors[bg]))
        p.fillRect(r.x(), r.bottom(), r.width(), 1, QColor(colors["line"]))
        if selected and idx.column() == 0:
            p.fillRect(r.x(), r.y(), 3, r.height(), QColor(colors["ink"]))
        lines = (idx.data() or "").split("\n", 1)
        pad = 24 if idx.column() == 0 else 8
        width = r.width()-pad-5
        for i, text in enumerate(lines):
            strong = not i and (idx.column() == self.parent().key_column or text in ("失败", "部分成功", "直播中"))
            p.setFont(font(14 if i else 16 if strong else 15, strong))
            p.setPen(QColor(colors["muted" if i or text in ("已下播","未推送") else "ink"]))
            y = r.center().y() - 11 + (11*(2*i-1) if len(lines) == 2 else 0)
            tx = p.fontMetrics().elidedText(text.replace("\n"," "), Qt.ElideRight, width)
            p.drawText(QRect(r.x()+pad, y, width, 23), Qt.AlignLeft | Qt.AlignVCenter, tx)
        if opt.state & QStyle.State_HasFocus:
            p.setPen(QPen(QColor(colors["muted"])))
            p.drawRect(r.adjusted(1,1,-2,-2))
        p.restore()


class Grid(QTableWidget):
    def __init__(self, headers, widths, height=62):
        super().__init__(0, len(headers))
        self.key_column = 2 if headers[0] == "发送时间" else 0
        self.setItemDelegate(TextRows(self))
        self.setHorizontalHeaderLabels(headers)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(height)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.setMouseTracking(True)
        header = self.horizontalHeader()
        header.setStyleSheet("QHeaderView::section:first {padding-left:24px;}")
        header.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        header.setFont(font(14))
        header.setFixedHeight(36)
        header.setMinimumSectionSize(65)
        for i, width in enumerate(widths):
            if width:
                self.setColumnWidth(i, width)
            else:
                header.setSectionResizeMode(i, QHeaderView.Stretch)
        self.empty = label("暂无记录", 15, muted=True)
        self.empty.setParent(self.viewport())
        self.empty.setAlignment(Qt.AlignCenter)
        self.keys = []

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if hasattr(self, "empty"):
            self.empty.setGeometry(0, 0, self.viewport().width(), min(130, self.viewport().height()))

    def fill(self, keys, data, empty="暂无记录"):
        self.empty.setText(empty)
        self.empty.setVisible(not keys)
        change = keys != self.keys
        selected = self.selected_key()
        pos = self.verticalScrollBar().value()
        if change:
            self.clearSelection()
            self.setCurrentCell(-1, -1)
            self.setRowCount(len(keys))
            self.keys = keys
        for i, values in enumerate(data):
            for j, value in enumerate(values):
                item = self.item(i, j)
                if item is None:
                    item = QTableWidgetItem()
                    self.setItem(i, j, item)
                if item.text() != value:
                    item.setText(value)
                    item.setToolTip(value)
        if change:
            if selected in keys:
                self.setCurrentCell(keys.index(selected), 0)
            self.verticalScrollBar().setValue(pos if selected in keys else 0)

    def selected_key(self):
        idx = self.currentRow()
        return self.keys[idx] if 0 <= idx < len(self.keys) else None
