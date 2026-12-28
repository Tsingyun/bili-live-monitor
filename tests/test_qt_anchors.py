import tempfile
import unittest
from unittest.mock import patch
from PySide6.QtTest import QTest
from PySide6.QtCore import Qt, QPoint
from PySide6.QtWidgets import QMessageBox
from app.qt_anchors import Window, setup, seed, ensure_dirs, Database


class AnchorWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = setup()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        paths = ensure_dirs(temp.name)
        self.db = Database(paths["db_path"])
        self.addCleanup(self.db.close)
        self.win = Window(self.db, paths, True)
        self.addCleanup(self.win.close)
        self.win.setAttribute(Qt.WA_ShowWithoutActivating)
        self.win.show()
        self.app.processEvents()

    def test_filter_and_click(self):
        w = self.win
        self.assertTrue(w.empty.isVisible())
        seed(self.db, 100)
        w.reload()
        w.group.button(1).click()
        self.assertEqual(w.model.rowCount(), 43)
        w.search.setText("810002")
        self.assertEqual(w.model.rowCount(), 1)
        self.app.processEvents()
        point = w.table.visualRect(w.model.index(0, 3)).center()
        for offset, expected in [(29, 1), (0, 0)]:
            QTest.mouseClick(w.table.viewport(), Qt.LeftButton, pos=point+QPoint(offset, 0))
            self.assertEqual(self.db.get_anchor(810002)["enabled"], expected)
        self.assertTrue(w.empty.isVisible())

    def test_resize_and_actions(self):
        seed(self.db, 10)
        w = self.win
        w.reload()
        w.table.setCurrentIndex(w.model.index(0, 0))
        w.action("down")
        self.assertEqual(self.db.list_anchors()[1]["uid"], 810000)
        with patch("app.qt_anchors.QInputDialog.getText", return_value=("备注", True)):
            w.action("edit")
        self.assertEqual(self.db.get_anchor(810000)["custom_name"], "备注")
        for width in (650, 810, 1330, 780):
            w.resize(width, 600)
            self.app.processEvents()
            self.assertEqual(w.table.horizontalScrollBar().maximum(), 0)
            self.assertEqual(w.table.isColumnHidden(2), width < 805)
        with patch("app.qt_anchors.QMessageBox.question", return_value=QMessageBox.Yes):
            w.action("delete")
        self.assertIsNone(self.db.get_anchor(810000))
