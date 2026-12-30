"""Neutral desktop palette shared by the shell, item delegates and dialogs."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette, QIcon, QPixmap
from PySide6.QtWidgets import QApplication, QComboBox, QSpinBox
from PySide6.QtGui import QPainter, QPen
from PIL.ImageQt import ImageQt
from app.ui_icons import icon_image


def icon(key, color=None):
    pix = QPixmap.fromImage(ImageQt(icon_image(key, color or colors["ink"], 40)))
    pix.setDevicePixelRatio(2)
    return QIcon(pix)


def palette(dark):
    shades = ("191919","212121","292929","343434","393939","565656","adadad","f1f1f1","101010") if dark else (
        "ffffff","f6f6f6","f1f1f1","e7e7e7","e9e9e9","cccccc","646464","191919","ffffff")
    return dict(zip("base side hover active line edge muted ink inverse".split(), ["#"+v for v in shades]))


colors = palette(False)


def apply(dark):
    colors.update(palette(dark))
    app = QApplication.instance()
    p = QPalette()
    for role, key in dict(Window="base", Base="base", Button="side", WindowText="ink", Text="ink",
                          ButtonText="ink", Highlight="ink", HighlightedText="inverse", Link="ink",
                          ToolTipBase="side", ToolTipText="ink", PlaceholderText="muted", Accent="ink").items():
        p.setColor(getattr(QPalette.ColorRole, role), QColor(colors[key]))
    app.setPalette(p)
    app.setStyleSheet(STYLE % colors)


STYLE = """
QWidget {color:%(ink)s; background:%(base)s;selection-background-color:%(ink)s;selection-color:%(inverse)s;}
QLabel {background:transparent;}
QLabel#muted, QLabel:disabled {color:%(muted)s;}
QFrame#rail {background:%(side)s;border-right:1px solid %(line)s;}
QWidget#rule {background:%(line)s;}
QPushButton {background:transparent; border:1px solid %(edge)s; border-radius:6px; padding:0 13px; min-height:32px;}
QPushButton#quiet,QPushButton#nav {border:1px solid transparent;}
QPushButton#nav {text-align:left;padding:0 12px;min-height:39px;}
QPushButton#nav:checked {background:%(active)s;font-weight:600;}
QPushButton:hover {background:%(hover)s;}
QPushButton:pressed {background:%(active)s;}
QPushButton:focus {border:1px solid %(muted)s;}
QPushButton#add {background:%(ink)s;color:%(inverse)s;border-color:%(ink)s;font-weight:600;}
QPushButton#add:hover {background:%(muted)s;border-color:%(muted)s;}
QPushButton:disabled,QPushButton#add:disabled {background:%(side)s;color:%(muted)s;border-color:%(line)s;}
QPushButton[tab="true"] {border:none;border-radius:0;border-bottom:2px solid transparent;padding:0 5px;color:%(muted)s;}
QPushButton[tab="true"]:checked {color:%(ink)s;font-weight:600;}
QPushButton[tab="true"]:focus {background:%(hover)s;}
QLineEdit,QSpinBox,QComboBox,QPlainTextEdit {border:1px solid %(edge)s;border-radius:6px;padding:0 10px;min-height:34px;}
QLineEdit:focus,QSpinBox:focus,QComboBox:focus {border-color:%(ink)s;}
QComboBox::drop-down {border:none;width:26px;}
QSpinBox::up-button,QSpinBox::down-button {width:24px;border:none;}
QSpinBox::up-button:hover,QSpinBox::down-button:hover {background:%(hover)s;}
QComboBox QAbstractItemView, QMenu {background:%(base)s;border:1px solid %(edge)s;padding:4px;}
QFrame#anchorPopup QListView {border:none;padding:0;outline:none;}
QFrame#anchorPopup QLineEdit {border:none;border-radius:0;border-bottom:1px solid %(line)s;}
QComboBox QAbstractItemView::item {min-height:30px;}
QMenu::item {padding:7px 22px;}
QMenu::item:selected {background:%(active)s;}
QMenu::separator {height:1px;background:%(line)s;margin:5px;}
QMenu::item:disabled {color:%(muted)s;}
QTableView,QScrollArea {border:none;outline:none;gridline-color:%(line)s;}
QTableView::item {border:0;border-bottom:1px solid %(line)s;padding:0 7px;}
QTableView::item:hover {background:%(hover)s;}
QTableView::item:selected {background:%(active)s;color:%(ink)s;}
QHeaderView::section {color:%(muted)s;background:%(side)s;border:0;border-top:1px solid %(line)s;border-bottom:1px solid %(line)s;padding:0 7px;}
QScrollBar:vertical {background:transparent;width:10px;}
QScrollBar::handle:vertical {background:%(edge)s;min-height:36px;border-radius:4px;margin:1px;}
QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {height:0;}
QToolTip {color:%(ink)s;background:%(side)s;border:1px solid %(edge)s;padding:4px;}
"""


def chevron(widget, y, direction):
    p = QPainter(widget)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor(colors["ink" if widget.isEnabled() else "muted"]), 1.5))
    x = widget.width()-14
    p.drawLine(x-4, y-2*direction, x, y+2*direction)
    p.drawLine(x, y+2*direction, x+4, y-2*direction)
    p.end()


class Choice(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        chevron(self, self.height()//2, 1)

    def wheelEvent(self, event):
        if self.view().isVisible():
            super().wheelEvent(event)
        else:
            event.ignore()


class Number(QSpinBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        chevron(self, self.height()//2-6, -1)
        chevron(self, self.height()//2+6, 1)

    def wheelEvent(self, event):
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()
