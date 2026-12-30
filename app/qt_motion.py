"""Short, interruptible transitions driven by Qt's animation clock."""
import ctypes
import sys
from PySide6.QtCore import (Qt, QRect, QRectF, QEvent, QVariantAnimation,
                             QEasingCurve, QPersistentModelIndex)
from PySide6.QtGui import QPainter, QColor, QPen
from PySide6.QtWidgets import QWidget, QToolButton
from app.qt_style import colors


def animations_enabled():
    if sys.platform != "win32":
        return True
    enabled = ctypes.c_int()
    ok = ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0)
    return not ok or bool(enabled.value)


class Tween(QVariantAnimation):
    def __init__(self, parent, ms, repaint):
        super().__init__(parent)
        self.setDuration(ms)
        self.setEasingCurve(QEasingCurve.OutCubic)
        self.valueChanged.connect(repaint)

    def move(self, start, end):
        self.stop()
        if self.currentValue() is not None:
            start = self.currentValue()
        self.setStartValue(float(start))
        self.setEndValue(float(end))
        self.start()
        if not self.parent().isVisible() or not animations_enabled():
            self.setCurrentTime(self.duration())


def draw_switch(p, x, y, value):
    off, on = QColor(colors["edge"]), QColor(colors["ink"])
    shade = round(off.red() + (on.red()-off.red())*value)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(shade, shade, shade))
    p.drawRoundedRect(x, y, 36, 20, 10, 10)
    p.setBrush(QColor(colors["inverse"]))
    stretch = 3 * value * (1-value)
    p.drawRoundedRect(QRectF(x+2+16*value-stretch, y+2, 16+2*stretch, 16), 8, 8)


def flip_cell(table, index, key, target):
    view = table.viewport()
    pos = QPersistentModelIndex(index)
    old = table.motions.pop(key, None)
    start = old.currentValue() if old else 1-target
    if old:
        old.stop()
        old.deleteLater()

    def repaint(_):
        if pos.isValid():
            view.update(table.visualRect(pos))

    def done():
        table.motions.pop(key, None)
        anim.deleteLater()

    anim = Tween(view, 160, repaint)
    table.motions[key] = anim
    anim.finished.connect(done)
    anim.move(start, target)


class TabLine(QWidget):
    def __init__(self, parent, group):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.group = group
        self.slide = QVariantAnimation(self)
        self.slide.setDuration(190)
        self.slide.setEasingCurve(QEasingCurve.OutCubic)
        self.slide.valueChanged.connect(self.setGeometry)
        for button in group.buttons():
            button.installEventFilter(self)
        group.idToggled.connect(self.changed)

    def target(self):
        b = self.group.checkedButton()
        return QRect(b.x(), b.y()+b.height()-2, b.width(), 2)

    def changed(self, _, checked):
        if not checked:
            return
        self.slide.stop()
        if not self.isVisible() or not animations_enabled():
            self.setGeometry(self.target())
            return
        self.slide.setStartValue(self.geometry())
        self.slide.setEndValue(self.target())
        self.slide.start()

    def eventFilter(self, obj, e):
        if e.type() in (QEvent.Show, QEvent.Move, QEvent.Resize) and obj.isChecked():
            self.raise_()
            if self.slide.state() == QVariantAnimation.Running and e.type() != QEvent.Show:
                self.slide.setEndValue(self.target())
            else:
                self.slide.stop()
                self.setGeometry(self.target())
        return False

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(colors["ink"]))
        p.end()


class ClearButton(QToolButton):
    def __init__(self, edit):
        super().__init__(edit)
        self.setAccessibleName("清除搜索")
        self.setToolTip("清除搜索")
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)
        self.setFixedSize(30, 30)
        self.hide()
        self.scale = Tween(self, 130, lambda _: self.update())
        self.scale.finished.connect(lambda: self.setVisible(bool(edit.text())))
        self.clicked.connect(edit.clear)
        edit.setTextMargins(0, 0, 22, 0)
        edit.installEventFilter(self)
        edit.textChanged.connect(self.sync)

    def eventFilter(self, edit, event):
        if event.type() == QEvent.Resize:
            self.move(edit.width()-34, (edit.height()-30)//2)
        return False

    def sync(self, text):
        on = bool(text)
        if on == self.isEnabled() and on == (not self.isHidden()):
            return
        self.setEnabled(on)
        if on:
            self.show()
        self.scale.move(1-int(on), int(on))

    def paintEvent(self, event):
        v = self.scale.currentValue() or 0
        if not v:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.translate(15, 15)
        p.setOpacity(v)
        p.scale(v, v)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(colors["ink" if self.underMouse() else "muted"]))
        p.drawEllipse(-8, -8, 16, 16)
        p.setPen(QPen(QColor(colors["base"]), 1.5))
        p.drawLine(-3, -3, 3, 3)
        p.drawLine(3, -3, -3, 3)
        p.end()
