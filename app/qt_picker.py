"""Searchable live history filter. Keep the committed UID separate from keyboard focus."""
from PySide6.QtCore import Qt, QEvent, QSize, QPoint, QSortFilterProxyModel
from PySide6.QtGui import QColor, QFontMetrics, QPen, QPainter
from PySide6.QtWidgets import (QFrame, QLabel, QLineEdit, QListView, QStyledItemDelegate,
                               QStyle, QVBoxLayout, QStyleOptionComboBox, QStylePainter)
from app.qt_motion import ClearButton
from app.qt_style import Choice, chevron, colors


class AnchorRow(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(260, 38)

    def paint(self, painter, option, index):
        painter.save()
        r = option.rect
        uid = index.data(Qt.UserRole)
        checked = index.model().mapToSource(index).row() == self.parent().currentIndex()
        if option.state & (QStyle.State_Selected | QStyle.State_MouseOver):
            key = "active" if option.state & QStyle.State_Selected else "hover"
            painter.fillRect(r, QColor(colors[key]))
        if checked:
            painter.setRenderHint(painter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor(colors["ink"]), 1.8, Qt.SolidLine, Qt.RoundCap))
            c = r.left()+16
            y = r.center().y()
            painter.drawLine(c-5, y, c-1, y+4)
            painter.drawLine(c-1, y+4, c+6, y-4)
        rect = r.adjusted(34, 0, -12, 0)
        font = option.font
        if uid is not None:
            font.setPixelSize(14)
            painter.setFont(font)
            painter.setPen(QColor(colors["muted"]))
            painter.drawText(rect, Qt.AlignRight | Qt.AlignVCenter, str(uid))
            rect.adjust(0, 0, -QFontMetrics(font).horizontalAdvance(str(uid))-18, 0)
        else:
            painter.setPen(QColor(colors["line"]))
            painter.drawLine(rect.bottomLeft(), rect.bottomRight())
        font.setPixelSize(15)
        font.setBold(checked)
        painter.setFont(font)
        painter.setPen(QColor(colors["ink"]))
        title = QFontMetrics(font).elidedText(index.data(), Qt.ElideRight, rect.width())
        painter.drawText(rect, Qt.AlignLeft | Qt.AlignVCenter, title)
        painter.restore()


class PickerPopup(QFrame):
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(colors["base"]))
        painter.setPen(QColor(colors["edge"]))
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))
        painter.end()


class AnchorPicker(Choice):
    def __init__(self):
        super().__init__()
        self.setFixedWidth(185)
        self.setAccessibleName("按主播筛选直播历史")
        self.popup = PickerPopup(self, Qt.Popup)
        self.popup.setObjectName("anchorPopup")
        layout = QVBoxLayout(self.popup)
        layout.setContentsMargins(5, 5, 5, 5)
        layout.setSpacing(4)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索昵称、备注或 UID")
        self.clear_search = ClearButton(self.search)
        self.search.installEventFilter(self)
        self.results = QListView()
        self.results.setMinimumHeight(38)
        self.results.setFocusPolicy(Qt.NoFocus)
        self.results.setMouseTracking(True)
        self.results.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.results.setUniformItemSizes(True)
        self.proxy = QSortFilterProxyModel(self)
        self.proxy.setSourceModel(self.model())
        self.proxy.setFilterRole(Qt.ToolTipRole)
        self.proxy.setFilterCaseSensitivity(Qt.CaseInsensitive)
        self.results.setModel(self.proxy)
        self.results.setItemDelegate(AnchorRow(self))
        self.empty = QLabel("没有匹配的主播", self.results.viewport())
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setObjectName("muted")
        layout.addWidget(self.search)
        layout.addWidget(self.results, 1)
        self.search.textChanged.connect(self.narrow)
        self.search.returnPressed.connect(lambda: self.choose(self.results.currentIndex()))
        self.results.clicked.connect(self.choose)
        self.currentIndexChanged.connect(self.sync_tip)

    def paintEvent(self, event):
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        option.currentText = self.fontMetrics().elidedText(
            option.currentText, Qt.ElideRight, self.width()-52)
        painter = QStylePainter(self)
        painter.drawComplexControl(QStyle.CC_ComboBox, option)
        painter.drawControl(QStyle.CE_ComboBoxLabel, option)
        painter.end()
        chevron(self, self.height()//2, 1)

    def sync_tip(self):
        self.setToolTip(self.currentData(Qt.ToolTipRole) or "")

    def narrow(self, text):
        self.proxy.setFilterFixedString(text.strip())
        row = 0 if text.strip() else self.currentIndex()
        self.results.setCurrentIndex(self.proxy.index(row, 0))
        self.place_popup()
        self.empty.setGeometry(0, 0, self.results.viewport().width(), 38)
        self.empty.setVisible(not self.proxy.rowCount())

    def choose(self, index):
        if index.isValid():
            row = self.proxy.mapToSource(index).row()
            self.hidePopup()
            self.setCurrentIndex(row)

    def eventFilter(self, obj, event):
        if obj is self.search and event.type() == QEvent.KeyPress:
            if event.key() == Qt.Key_Escape:
                self.hidePopup()
                return True
            if event.key() in (Qt.Key_Up, Qt.Key_Down):
                step = 1 if event.key() == Qt.Key_Down else -1
                row = self.results.currentIndex().row() + step
                if 0 <= row < self.proxy.rowCount():
                    self.results.setCurrentIndex(self.proxy.index(row, 0))
                return True
        return super().eventFilter(obj, event)

    def place_popup(self):
        area = self.screen().availableGeometry()
        origin = self.mapToGlobal(QPoint())
        top = origin.y()+self.height()+4
        width = min(390, area.width())
        height = 52 + 38*max(1, min(10, self.proxy.rowCount()))
        if self.open_above:
            height = min(height, origin.y()-area.top()-4)
            top = origin.y()-height-4
        else:
            height = min(height, area.bottom()+1-top)
        left = max(area.left(), min(origin.x(), area.right()+1-width))
        self.popup.setGeometry(left, top, width, height)

    def showPopup(self):
        area = self.screen().availableGeometry()
        y = self.mapToGlobal(QPoint()).y()
        below = area.bottom()+1-y-self.height()-4
        self.open_above = below < 52+38*min(10, self.count()) and y-area.top()-4 > below
        self.search.clear()
        self.narrow("")
        self.popup.show()
        self.results.scrollTo(self.results.currentIndex())
        self.search.setFocus()

    def hidePopup(self):
        self.popup.hide()
        super().hidePopup()
