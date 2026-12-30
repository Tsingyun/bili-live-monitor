import tempfile
import unittest
from unittest.mock import patch
from PySide6.QtTest import QTest
from PySide6.QtCore import Qt
from app.qt_demo import preview
from app.qt_gui import PAGES


class MainWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.w = preview(cls.temp.name)

    @classmethod
    def tearDownClass(cls):
        cls.w.destroy()
        cls.w.db.close()
        cls.temp.cleanup()

    @patch("app.qt_motion.animations_enabled", return_value=True)
    def test_motion_during_filter(self, _):
        self.w.go(1)
        a = self.w.anchors
        a.group.button(0).click()
        a.search.clear()
        QTest.qWait(30)
        index = a.model.index(0, 4)
        a.table.setCurrentIndex(index)
        before = a.current()["notify_start"]
        a.action("toggle")
        self.assertTrue(a.table.motions)
        QTest.qWait(30)
        a.search.setText(str(a.current()["uid"]))
        self.assertFalse(a.table.motions)
        self.assertEqual(a.current()["notify_start"], 1 - before)
        a.clear_search.click()
        a.group.button(1).click()
        a.group.button(0).click()
        QTest.qWait(260)
        self.assertTrue(a.clear_search.isHidden())
        self.assertEqual(a.line.geometry(), a.line.target())

    def test_settings_and_theme(self):
        w = self.w
        w.go(4)
        prefs = w.settings
        prefs.group.button(2).click()
        prefs.fields["interval_sec"].setValue(45)
        w.flip()
        prefs.group.button(1).click()
        self.assertEqual(prefs.fields["interval_sec"].value(), 45)
        self.assertTrue(prefs.dirty)
        prefs.save_btn.click()
        self.assertEqual(w.cfg.get("interval_sec"), 45)
        self.assertFalse(prefs.dirty)
        prefs.new.setText("test-device-01234")
        prefs.add_key()
        self.assertEqual(len(w.secrets.get_keys()), 2)

    def test_history_picker(self):
        self.w.go(2)
        picker = self.w.history.filter
        picker.setCurrentIndex(0)
        uid = picker.itemData(2)
        QTest.mouseClick(picker, Qt.LeftButton)
        self.assertTrue(picker.popup.isVisible())
        picker.search.setText("no-results-999999")
        self.assertEqual(picker.proxy.rowCount(), 0)
        QTest.keyClick(picker.search, Qt.Key_Escape)
        self.assertFalse(picker.popup.isVisible())
        self.assertIsNone(picker.currentData())
        picker.showPopup()
        picker.search.setText(str(uid))
        QTest.keyClick(picker.search, Qt.Key_Return)
        self.assertEqual(picker.currentData(), uid)
        self.assertEqual(self.w.history.grid.rowCount(), 1)
        picker.showPopup()
        QTest.keyClick(picker.search, Qt.Key_Up)
        QTest.keyClick(picker.search, Qt.Key_Return)
        self.assertEqual(picker.currentIndex(), 1)
        picker.setCurrentIndex(0)

    def test_history_filter_pause(self):
        w = self.w
        w.go(2)
        page = w.history
        page.date.setText("2026-02-30")
        self.assertFalse(page.export.isEnabled())
        self.assertEqual(page.grid.rowCount(), 0)
        page.date.clear()
        page.filter.setCurrentIndex(1)
        self.assertEqual(page.grid.rowCount(), 1)
        w.pause_toggle()
        first = page.grid.item(0, 4).text()
        with patch("app.qt_records.time.time", return_value=2000000000):
            page.refresh()
        self.assertEqual(page.grid.item(0, 4).text(), first)
        w.pause_toggle()
        page.filter.setCurrentIndex(0)

    def test_push_page_retry_and_selection(self):
        w = self.w
        w.go(3)
        p = w.push
        p.filter.setCurrentIndex(1)
        p.grid.setCurrentCell(0, 0)
        key = p.grid.selected_key()
        p.refresh()
        self.assertEqual(key, p.grid.selected_key())
        p.retry.click()
        self.assertEqual(w.db.get_notification(key)["status"], "pending")
        self.assertFalse(p.all.isEnabled())
        p.filter.setCurrentIndex(0)
        with w.db.transaction():
            for i in range(105):
                w.db.enqueue_notification(dict(dedupe_key=f"test-{i}"))
        p.refresh()
        p.next.click()
        self.assertEqual(p.page, 1)
        self.assertEqual(len(p.items), 40)

    def test_window_sizes_and_lifecycle(self):
        w = self.w
        for width in (780, 970, 1200, 905):
            w.resize(width, 585)
            for i, name in enumerate(PAGES):
                w.nav[i].click()
                w.app.processEvents()
                self.assertEqual(w._current_page, name)
                self.assertEqual(w.width(), width)
                self.assertEqual(w.stack.width()+w.rail.width(), width)
                for grid in (w.push.grid, w.history.grid, w.anchors.table, w.overview.grid):
                    if grid.isVisible():
                        self.assertEqual(grid.horizontalScrollBar().maximum(), 0)
        w.hide_window()
        QTest.qWait(40)
        self.assertFalse(w.timer.isActive())
        w.show_window()
        QTest.qWait(50)
        self.assertTrue(w.isVisible() and w.timer.isActive())
