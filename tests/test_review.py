import tempfile
import unittest
from pathlib import Path

from tests.test_perf_stability import ConfigManager, Database, MonitorEngine, MemorySecretStore, info_for


class ReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Database(str(Path(temp.name) / "test.db"))
        self.addCleanup(self.db.close)
        self.engine = MonitorEngine(self.db, ConfigManager(str(Path(temp.name)/"config.json")), MemorySecretStore([]))
        self.db.add_anchor(info_for(1))
        self.now = 1799999999

    def poll(self, ts, live=1):
        self.engine._process_anchor(self.db.get_anchor(1), info_for(1, live, start_ts=ts),
                                    self.now, False, 0, dict(state_changes=[], notified_enqueued=0))
        self.now += 30

    def test_missing_then_recovered(self):
        for ts in (0, 0, 1799999900, 0, 1799999900):
            self.poll(ts)
        session, = self.db.list_sessions()
        self.assertIsNone(session["end_detected_ts"])
        self.assertEqual(session["api_start_ts"], 1799999900)
        self.assertEqual(len(self.db.list_notifications()), 1)
        self.poll(self.now - 1)
        self.db.mark_session_notified(session["session_key"])
        self.assertFalse(self.db.get_anchor(1)["session_notified"])
        self.assertTrue(self.db.list_sessions()[1]["notified"])

    def test_real_restart_without_timestamp(self):
        self.poll(1799999900)
        self.poll(0, 0)
        self.poll(0, 0)
        self.poll(0)
        self.assertEqual(len(self.db.list_sessions()), 2)
        self.assertFalse(self.db.list_sessions()[0]["api_start_ts"])

    def test_invalid_date(self):
        with self.assertRaises(ValueError):
            self.db.list_sessions(date_str="2026-02-30")

    def test_retry_all(self):
        with self.db.transaction():
            for i in range(502):
                self.db.enqueue_notification(dict(dedupe_key=str(i), status="partial" if i else "success"))
        self.assertEqual(self.db.retry_failed(600, 4), 501)
        self.assertEqual(self.db.retry_failed(600, 4), 0)


    def test_history_pages_and_export(self):
        with self.db.transaction():
            for i in range(2010):
                self.db.open_session(str(i), 1, 1, "测试", "标题", 0, self.now+i)
        rows = self.db.session_pages()
        self.assertEqual(len(rows), 2010)
        self.assertEqual(rows[2009]["session_key"], "0")
        self.assertEqual(rows[64]["session_key"], "1945")
        dest = Path(self.db.path).with_suffix(".csv")
        self.assertEqual(self.db.export_sessions_csv(dest), 2010)
        self.assertEqual(len(dest.read_text("utf-8-sig").splitlines()), 2011)
