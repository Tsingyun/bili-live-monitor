"""性能与稳定性专项自动化测试（仅标准库 unittest，零新增依赖，静默运行不操作物理鼠标）。

用法：
  .venv/Scripts/python.exe -X utf8 -m unittest tests.test_perf_stability -v
  或指定单个测试类/方法：
  .venv/Scripts/python.exe -X utf8 -m unittest tests.test_perf_stability.DBTests -v
"""
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
if TESTS_DIR not in sys.path:
    sys.path.insert(0, TESTS_DIR)

from app.config import ConfigManager
from app.db import Database
from app.monitor import MonitorEngine, PushWorker
from app.bark import BarkClient
from app.bili import BiliClient, BiliApiError

from helpers import MockBarkServer, MemorySecretStore


def make_env(tag: str):
    tmp = tempfile.mkdtemp(prefix=f"blm_perf_{tag}_")
    paths = {
        "home": tmp,
        "data_dir": os.path.join(tmp, "data"),
        "log_dir": os.path.join(tmp, "logs"),
        "avatar_dir": os.path.join(tmp, "avatars"),
        "config_path": os.path.join(tmp, "config.json"),
        "db_path": os.path.join(tmp, "data", "t.db"),
        "export_dir": os.path.join(tmp, "exports"),
        "icon_path": os.path.join(ROOT, "app.ico"),
    }
    for k in ("data_dir", "log_dir", "avatar_dir", "export_dir"):
        os.makedirs(paths[k], exist_ok=True)
    return paths


def info_for(uid, st=0, title="测试标题", start_ts=0.0):
    return {
        "uid": int(uid), "room_id": int(uid) + 100, "short_id": 0,
        "uname": f"测试主播{uid}", "name": f"测试主播{uid}", "face": "",
        "title": title, "live_status": st, "start_ts": start_ts,
    }


class DBTests(unittest.TestCase):
    def setUp(self):
        self.paths = make_env("db")
        self.db = Database(self.paths["db_path"])
        for uid in range(1, 21):
            self.db.add_anchor({"uid": uid, "room_id": 1000 + uid, "name": f"主播{uid}", "face": "", "title": "旧标题"})

    def tearDown(self):
        self.db.close()

    def test_01_transaction_single_commit_and_visibility(self):
        c0 = self.db.get_db_stats()["commit_count"]
        with self.db.transaction():
            for uid in range(1, 21):
                self.db.update_anchor(uid, {"title": "批量新标题"})
            self.db.set_metas({"k1": 123, "k2": "abc", "k3": [1, 2]})
            self.db.open_session("s_1", 1, 101, "主播1", "标题", time.time() - 50, time.time())
            self.db.enqueue_notification({"type": "start", "dedupe_key": "start:s_1", "uid": 1, "title": "t", "body": "b"})
            # 外层事务未提交前，其他连接不应看到未提交数据（原子隔离）
            other = sqlite3.connect(self.db.path)
            cnt_before = other.execute("SELECT COUNT(*) FROM anchors WHERE title='批量新标题'").fetchone()[0]
            other.close()
            self.assertEqual(cnt_before, 0, "事务提交前外部连接已读到未提交数据")
        st = self.db.get_db_stats()
        self.assertEqual(st["commit_count"] - c0, 1, "事务内多次写操作未合并为单次 commit")
        self.assertEqual(self.db.get_metas(["k1", "k2", "k3"]), {"k1": 123, "k2": "abc", "k3": [1, 2]})

        # 嵌套事务也合并为一次提交，回滚干净
        c1 = st["commit_count"]
        rb0 = st["rollback_count"]
        with self.assertRaises(RuntimeError):
            with self.db.transaction():
                self.db.update_anchor(1, {"title": "不应落库"})
                with self.db.transaction():
                    self.db.set_meta("k_nested", "x")
                    self.db.update_anchor(2, {"title": "也不应落库"})
                raise RuntimeError("注入事务异常")
        st2 = self.db.get_db_stats()
        self.assertEqual(st2["commit_count"], c1, "回滚事务产生了 commit")
        self.assertEqual(st2["rollback_count"], rb0 + 1)
        self.assertEqual(self.db.get_anchor(1)["title"], "批量新标题")
        self.assertNotEqual(self.db.get_anchor(2)["title"], "也不应落库")
        self.assertIsNone(self.db.get_meta("k_nested", None))

    def test_02_batch_update_and_status_counts_and_index_plan(self):
        n = self.db.update_anchors_batch({uid: {"title": f"批量{uid}", "offline_streak": 0} for uid in range(1, 11)})
        self.assertEqual(n, 10)
        for uid in range(1, 11):
            self.assertEqual(self.db.get_anchor(uid)["title"], f"批量{uid}")

        self.db.enqueue_notification({"type": "start", "dedupe_key": "n1", "title": "a", "body": "b", "status": "failed"})
        self.db.enqueue_notification({"type": "start", "dedupe_key": "n2", "title": "b", "body": "b"})
        self.db.update_notification(2, {"status": "retrying", "next_retry_at": time.time() + 999})
        cnt = self.db.count_notification_status()
        self.assertEqual(cnt["failed"], 1)
        self.assertEqual(cnt["retrying"], 1)

        # 查询计划走索引而非全表扫描
        rows = self.db._conn.execute(
            "EXPLAIN QUERY PLAN SELECT created_at FROM notifications WHERE uid=? AND type='start' "
            "AND status IN ('success','partial') ORDER BY id DESC LIMIT 1", (1,)).fetchall()
        plan = " ".join(r[3] for r in rows)
        self.assertIn("USING", plan, f"last_start_success_ts 未走索引: {plan}")
        rows2 = self.db._conn.execute(
            "EXPLAIN QUERY PLAN SELECT status, COUNT(*) FROM notifications "
            "WHERE status IN ('pending','retrying','failed','partial') GROUP BY status").fetchall()
        plan2 = " ".join(r[3] for r in rows2)
        self.assertIn("INDEX", plan2.upper(), f"状态聚合未走索引: {plan2}")
        self.assertEqual(str(self.db.get_meta("x", "d")), "d")
        self.assertIsInstance(self.db.wal_checkpoint_passive(), tuple)

    def test_03_multithread_read_write_integrity(self):
        errors = []
        stop = threading.Event()

        def writer(tid):
            try:
                for i in range(40):
                    uid = 1 + ((tid * 40 + i) % 20)
                    with self.db.transaction():
                        self.db.update_anchor(uid, {"last_checked_ts": time.time(), "last_error": ""})
                        self.db.set_meta(f"w_{tid}_last", i)
                    self.db.enqueue_notification({
                        "type": "test", "dedupe_key": f"dedup_{tid}_{i}", "title": "并发", "body": "x",
                        "next_retry_at": time.time() + 3600,
                    })
            except Exception as e:
                errors.append(e)

        def reader():
            try:
                while not stop.is_set():
                    self.db.list_anchors()
                    self.db.get_metas(["w_0_last", "w_1_last"])
                    self.db.list_notifications(limit=50)
                    self.db.count_notification_status()
                    time.sleep(0.002)
            except Exception as e:
                errors.append(e)

        rs = [threading.Thread(target=reader, daemon=True) for _ in range(3)]
        ws = [threading.Thread(target=writer, args=(t,), daemon=True) for t in range(4)]
        for t in rs: t.start()
        for t in ws: t.start()
        for t in ws: t.join(timeout=20)
        stop.set()
        for t in rs: t.join(timeout=5)
        self.assertEqual(errors, [], f"多线程读写出现异常: {errors[:3]}")
        integ = self.db._conn.execute("PRAGMA integrity_check").fetchone()[0]
        self.assertEqual(integ, "ok")
        cnt = self.db._conn.execute("SELECT COUNT(*) FROM notifications WHERE dedupe_key LIKE 'dedup_%'").fetchone()[0]
        self.assertEqual(cnt, 160, "并发事务丢失或重复写入通知")




class MonitorWatchdogTests(unittest.TestCase):
    def _mk_engine(self, tmp, bili=None, **cfg_over):
        from app.db import Database
        from app.config import ConfigManager
        from app.monitor import MonitorEngine
        cfg = ConfigManager(os.path.join(tmp, "c.json"))
        cfg.save({"interval_sec": 30, "request_timeout_sec": 10, "notify_fault": True, "notify_recovery": True, **cfg_over})
        db = Database(os.path.join(tmp, "t.db"))
        store = MemorySecretStore(["k" * 22])
        eng = MonitorEngine(db, cfg, store, bili=bili, avatar_dir=os.path.join(tmp, "avatars"))
        return eng, db

    def test_07_stuck_detected_and_no_overlap_no_kill(self):
        import tempfile, time
        with tempfile.TemporaryDirectory() as tmp:
            eng, db = self._mk_engine(tmp, stuck_timeout_sec=1)
            try:
                class SlowBili:
                    last_latency_ms = 0
                    def get_status_by_uids(self, uids, cached_profiles=None):
                        time.sleep(1.5)
                        return ({u: {"uid": u, "uname": "a", "title": "t", "live_status": 0} for u in uids}, {})
                eng.bili = SlowBili()
                for u in range(3):
                    db.add_anchor({"uid": u + 1, "room_id": 100 + u, "name": "a", "face": ""})
                out = []
                t1 = threading.Thread(target=lambda: out.append(eng.tick()))
                t1.start()
                try:
                    time.sleep(0.2)
                    self.assertTrue(eng.get_lifecycle()["tick_in_progress"])
                    self.assertFalse(eng.is_stuck(), "阈值 1s，耗时 0.2s 时不应判卡死")
                    r2 = eng.tick()
                    self.assertTrue(r2.get("skipped"), "旧任务未结束时新 tick 必须跳过，不能并发重查")
                    time.sleep(0.95)  # 累计 ~1.15s > 1s
                    self.assertTrue(eng.is_stuck(), "超过阈值仍未完成必须识别为卡死")
                    wd = eng.run_watchdog_once()
                    self.assertEqual(wd["action"], "observing_no_overlap")
                    self.assertIn(wd["category"], ("api_slow_or_timeout", "tick_timeout"))
                    self.assertTrue(eng._tick_in_progress, "看门狗不得在旧任务未结束时强杀或清锁")
                    self.assertEqual(len(threading.enumerate()), threading.active_count())
                finally:
                    t1.join(timeout=5)
                self.assertFalse(eng.is_stuck(), "旧任务结束后应解除卡死")
                life = eng.get_lifecycle()
                self.assertFalse(life["tick_in_progress"])
                self.assertGreaterEqual(life["tick_skipped_overlap_count"], 1)
            finally:
                eng.stop(timeout=2)
                db.close()

    def test_08_normal_network_latency_not_misjudged(self):
        import tempfile, time
        with tempfile.TemporaryDirectory() as tmp:
            class LatencyBili:
                last_latency_ms = 0
                def get_status_by_uids(self, uids, cached_profiles=None):
                    time.sleep(0.25)
                    return ({u: {"uid": u, "uname": "a", "title": "t", "live_status": 0} for u in uids}, {})
            eng, db = self._mk_engine(tmp, bili=LatencyBili())
            try:
                db.add_anchor({"uid": 1, "room_id": 11, "name": "a", "face": ""})
                th = threading.Thread(target=lambda: eng.tick())
                th.start()
                time.sleep(0.12)
                self.assertTrue(eng.get_lifecycle()["tick_in_progress"])
                self.assertFalse(eng.is_stuck(), "正常接口延迟被误判为卡死")
                th.join(timeout=2)
                wd = eng.run_watchdog_once()
                self.assertIn(wd["category"], ("ok", "api_degraded"))
                life = eng.get_lifecycle()
                self.assertEqual(life["tick_status"], "ok")
                self.assertGreater(life["last_tick_duration_ms"], 200)
            finally:
                eng.stop(timeout=2)
                db.close()

    def test_09_pause_never_triggers_fault_recovery(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            eng, db = self._mk_engine(tmp, notify_fault=True)
            try:
                db.add_anchor({"uid": 1, "room_id": 11, "name": "a", "face": ""})
                eng.set_paused(True)
                dead_t = threading.Thread(target=lambda: None); dead_t.start(); dead_t.join()
                eng._background_started = True
                eng._loop_thread = dead_t
                eng._tick_in_progress = True
                eng._tick_started_mono = time.monotonic() - 999
                wd = eng.run_watchdog_once()
                self.assertEqual(wd["category"], "paused")
                self.assertEqual(wd["action"], "none")
                self.assertFalse(db.list_notifications(), "暂停期间不得产生故障告警通知")
                self.assertFalse(db.get_meta("engine_fatal"))
                # 恢复监控后应立即安排检测且能正常完成一轮非暂停检测
                eng.set_paused(False)
                self.assertFalse(eng.paused)
                self.assertLessEqual(eng.next_check_ts, time.time() + 0.5)
                r = eng.tick(simulated_results=({1: {"uid": 1, "room_id": 11, "uname": "a", "title": "t", "live_status": 0, "start_ts": 0}}, {}))
                self.assertFalse(r.get("paused") or r.get("skipped"), r)
                self.assertEqual(eng.get_lifecycle()["tick_status"], "ok")
            finally:
                eng._tick_in_progress = False
                eng._loop_thread = None
                eng.stop(timeout=1)
                db.close()

    def test_10_thread_exit_restart_limit_and_recovery(self):
        import tempfile, time
        with tempfile.TemporaryDirectory() as tmp:
            eng, db = self._mk_engine(tmp, notify_fault=False)
            try:
                eng._background_started = True
                eng._loop_main = lambda: None
                dead_t = threading.Thread(target=lambda: None); dead_t.start(); dead_t.join()
                eng._loop_thread = dead_t
                wd = eng.run_watchdog_once()
                self.assertEqual(wd["action"], "restarted_loop")
                self.assertEqual(wd["restarts_1h"], 1)
                time.sleep(0.05)
                eng._loop_thread = dead_t
                eng._restart_times = [time.time() - i * 10 for i in range(12)]
                wd2 = eng.run_watchdog_once()
                self.assertEqual(wd2["action"], "stopped_restarting")
                self.assertTrue(db.get_meta("engine_fatal"))
                eng.cfg.save({"notify_recovery": True})
                eng._wd_stuck_alert_active = True
                eng._restart_times = []
                live_t = threading.Thread(target=lambda: time.sleep(0.4)); live_t.start()
                eng._loop_thread = live_t
                wd3 = eng.run_watchdog_once()
                live_t.join()
                self.assertEqual(wd3["action"], "reported_recovery")
                self.assertFalse(eng._wd_stuck_alert_active)
            finally:
                eng._loop_thread = None
                eng.stop(timeout=1)
                db.close()

    def test_avatar_pool_bounded_and_dedup(self):
        import tempfile, time
        with tempfile.TemporaryDirectory() as tmp:
            lock = threading.Lock()
            state = {"active": 0, "max_active": 0, "calls": 0}
            class AvBili:
                last_latency_ms = 0
                def cache_avatar(self, url, d, uid, size=96):
                    with lock:
                        state["active"] += 1
                        state["calls"] += 1
                        state["max_active"] = max(state["max_active"], state["active"])
                    time.sleep(0.06)
                    with lock:
                        state["active"] -= 1
                    return os.path.join(d, f"{uid}.jpg")
            eng, db = self._mk_engine(tmp, bili=AvBili())
            try:
                for _ in range(15):
                    eng._schedule_avatar_cache("http://example.com/face.jpg", 12345)
                for u in range(10):
                    eng._schedule_avatar_cache(f"http://example.com/{u}.jpg", u)
                deadline = time.time() + 5
                while time.time() < deadline:
                    with eng._avatar_pool_lock:
                        if not eng._avatar_inflight:
                            break
                    time.sleep(0.05)
                st = eng._avatar_stats
                self.assertLessEqual(state["max_active"], 2, f"头像下载并发峰值超限: {state['max_active']}")
                self.assertGreaterEqual(st["dedup_skipped"], 14, st)
                self.assertEqual(state["calls"], st["submitted"])
                self.assertEqual(st["failed"], 0)
                self.assertLessEqual(len([t for t in threading.enumerate() if t.name.startswith("AvatarCache")]), 2)
            finally:
                eng.stop(timeout=2)
                db.close()


class HttpConcurrencyTests(unittest.TestCase):
    def test_04_thread_local_sessions_and_stats(self):
        import requests
        from app.bili import BiliClient
        orig_cls_req = requests.Session.request
        pairs = []
        lock = threading.Lock()
        def fake_req(self, method, url, **kw):
            with lock:
                pairs.append((threading.get_ident(), id(self)))
            time.sleep(0.012)
            class R:
                status_code = 200
                content = b"{}"
                def json(self):
                    uids = kw.get("json", {}).get("uids", [1])
                    return {"code": 0, "data": {str(u): {"uid": u, "uname": "x", "live_status": 0} for u in uids}}
            return R()
        requests.Session.request = fake_req
        try:
            bc = BiliClient(timeout=5, batch_size=30)
            errs = []
            def worker(k):
                try:
                    for _ in range(4):
                        r = bc._fetch_chunk([1000 + k * 10 + i for i in range(5)])
                        assert len(r) == 5
                except Exception as e:
                    errs.append(e)
            ts = [threading.Thread(target=worker, args=(k,)) for k in range(6)]
            for t in ts: t.start()
            for t in ts: t.join()
            self.assertFalse(errs)
            by_tid = {}
            for tid, sid in pairs:
                by_tid.setdefault(tid, set()).add(sid)
            self.assertTrue(all(len(v) == 1 for v in by_tid.values()), "同一线程内 Session 未复用")
            self.assertEqual(len({sid for _, sid in pairs}), 6, "不同工作线程应使用不同 Session")
            bc.get_status_by_uids([111, 222])
            self.assertIs(bc._get_session(), bc.session)
            perf = bc.get_perf_stats()
            self.assertEqual(perf["request_count"], 25)
            self.assertEqual(perf["batch_req_count"], 25)
            self.assertGreaterEqual(perf["max_latency_ms"], perf["avg_latency_ms"])
            self.assertGreater(perf["last_round_ms"], 0)
            bc.close()
        finally:
            requests.Session.request = orig_cls_req

    def test_14_push_stats_and_no_session_leak_on_exit(self):
        import tempfile
        from app.monitor import PushWorker
        from app.bark import BarkClient
        from helpers import MockBarkServer
        with tempfile.TemporaryDirectory() as tmp:
            mock = MockBarkServer()
            db = None
            try:
                cfg_dir = os.path.join(tmp, "c.json")
                from app.config import ConfigManager
                from app.db import Database
                cfg = ConfigManager(cfg_dir)
                cfg.save({"bark_server": mock.url})
                db = Database(os.path.join(tmp, "t.db"))
                for i in range(3):
                    db.enqueue_notification({
                        "type": "test", "dedupe_key": f"t:{i}", "title": "t", "body": "b",
                        "expires_at": time.time() + 300, "max_attempts": 3,
                    })
                store = MemorySecretStore(["k" * 22])
                pw = PushWorker(db, cfg, store, BarkClient(timeout=3), tick_sec=0.5)
                n = pw.process_once()
                self.assertEqual(n, 3)
                st = pw.get_stats()
                self.assertEqual(st["processed_total"], 3)
                self.assertEqual(st["success_total"], 3)
                self.assertEqual(st["success_rate"], 1.0)
                base_threads = threading.active_count()
                pw.start()
                time.sleep(1.1)
                pw.stop(timeout=3)
                self.assertFalse(pw._thread.is_alive())
                time.sleep(0.2)
                self.assertLessEqual(threading.active_count(), base_threads + 1)
            finally:
                if db is not None:
                    db.close()
                mock.stop()


class GuiReuseTests(unittest.TestCase):
    """全部在 withdraw 隐藏窗口内运行：不弹窗、不抢焦点、不动鼠标。"""

    @classmethod
    def setUpClass(cls):
        import app.gui as guimod
        from app.gui import MonitorGUI
        cls.gui_mod = guimod
        cls._cls_tmp = tempfile.mkdtemp(prefix="blm_gui_ut_")

    @classmethod
    def tearDownClass(cls):
        # Tk 对象必须在创建它的主线程回收，避免后续 HTTP 工作线程触发析构。
        import gc
        gc.collect()

    def _new_gui(self, n_anchors=60, live_count=30, fake_bili=None):
        from app.config import ConfigManager
        from app.db import Database
        from app.bark import BarkClient
        from app.monitor import MonitorEngine
        from app.gui import MonitorGUI
        tmp = tempfile.mkdtemp(prefix="blm_gui_case_", dir=self._cls_tmp)
        paths = {
            "home": tmp, "data_dir": os.path.join(tmp, "data"), "log_dir": os.path.join(tmp, "logs"),
            "avatar_dir": os.path.join(tmp, "avatars"), "config_path": os.path.join(tmp, "config.json"),
            "db_path": os.path.join(tmp, "data", "t.db"), "export_dir": os.path.join(tmp, "exports"),
            "icon_path": os.path.join(ROOT, "app.ico"),
        }
        for d in (paths["data_dir"], paths["log_dir"], paths["avatar_dir"], paths["export_dir"]):
            os.makedirs(d, exist_ok=True)
        cfg = ConfigManager(paths["config_path"])
        cfg.save({"bark_server": "http://127.0.0.1:9", "interval_sec": 30, "theme": "Light"})
        db = Database(paths["db_path"])
        store = MemorySecretStore(["k" * 22])
        if fake_bili is None:
            class FakeBili:
                last_latency_ms = 12
                def get_status_by_uids(self, uids, cached_profiles=None):
                    return ({u: {"uid": u, "room_id": u, "uname": "a", "title": "t", "live_status": 0} for u in uids}, {})
            fake_bili = FakeBili()
        engine = MonitorEngine(db, cfg, store, bili=fake_bili, bark=BarkClient(timeout=1), avatar_dir=paths["avatar_dir"])
        now = time.time()
        for i in range(n_anchors):
            uid = 700000 + i
            ls = 1 if i < live_count else 0
            db.add_anchor({"uid": uid, "room_id": 80000 + i, "name": f"主播{i:03d}", "face": ""})
            db.update_anchor(uid, {"live_status": ls, "title": f"固定标题{i}", "last_start_ts": now - 7200 if ls == 1 else 0})
        gui = MonitorGUI(engine, db, cfg, store, paths, {}, start_visible=False)
        gui.root.withdraw()
        self.addCleanup(self._safe_destroy, gui, db)
        return gui, db, engine

    def _safe_destroy(self, gui, db):
        try:
            gui.root.update_idletasks()
        except Exception:
            pass
        try:
            gui.destroy()
        except Exception:
            pass
        try:
            db.close()
        except Exception:
            pass

    def test_01_anchor_list_uid_reuse_and_minute_tick(self):
        gui, db, engine = self._new_gui(n_anchors=80, live_count=30)
        gui._show_page("主播管理")
        rows_before = dict(gui._anchor_rows)
        self.assertEqual(len(rows_before), 80)
        widgets_before = {u: (r._name_lbl, r._st_lbl, r._lbl_sub, r._sw1, r._sw2, r.av_lbl) for u, r in rows_before.items()}
        sub_text_before = {u: r._lbl_sub.cget("text") for u, r in rows_before.items()}
        label_count_before = len(gui.anchor_scroll.inner.winfo_children())

        # 模拟时长跨一分钟：now_dur 输出变化，force=True 也不应重建任何行/Label/Switch
        orig_dur = self.gui_mod.now_dur
        self.gui_mod.now_dur = lambda st: "9小时59分"
        try:
            gui._refresh_anchors(True)
        finally:
            self.gui_mod.now_dur = orig_dur

        self.assertEqual(set(gui._anchor_rows.keys()), set(rows_before.keys()))
        for u, r in gui._anchor_rows.items():
            self.assertIs(r, rows_before[u])
            self.assertEqual((r._name_lbl, r._st_lbl, r._lbl_sub, r._sw1, r._sw2, r.av_lbl), widgets_before[u])
            self.assertTrue(r.winfo_exists())
        live_changed = sum(1 for u in range(700000, 700030) if gui._anchor_rows[u]._lbl_sub.cget("text") != sub_text_before[u])
        offline_unchanged = sum(1 for u in range(700030, 700080) if gui._anchor_rows[u]._lbl_sub.cget("text") == sub_text_before[u])
        self.assertEqual(live_changed, 30, f"在播行时长文本未更新: {live_changed}")
        self.assertEqual(offline_unchanged, 50)

        # 单行标题变化：原位更新该行，其他行控件与文本不受影响
        db.update_anchor(700040, {"title": "单独改的新标题XYZ"})
        gui._refresh_anchors(False)
        self.assertIn("单独改的新标题XYZ", gui._anchor_rows[700040]._lbl_sub._full_sub)
        self.assertIs(gui._anchor_rows[700040], rows_before[700040])

        # 搜索过滤：被过滤行只隐藏不销毁，清空搜索后还是同一批实例
        gui.anchor_search.set("主播001")
        gui._refresh_anchors(True)
        self.assertEqual(len(gui._anchor_rows), 80, "搜索过滤不应销毁池内行控件")
        packed = [w for w in gui.anchor_scroll.inner.pack_slaves() if hasattr(w, "_uid")]
        self.assertEqual([w._uid for w in packed], [700001])
        gui.anchor_search.set("")
        gui._refresh_anchors(True)
        packed2 = [w._uid for w in gui.anchor_scroll.inner.pack_slaves() if hasattr(w, "_uid")]
        self.assertEqual(len(packed2), 80)
        self.assertIs(gui._anchor_rows[700001], rows_before[700001])

        # 新增 1 位、删除 1 位：只增删对应行
        db.add_anchor({"uid": 799999, "room_id": 99999, "name": "新主播", "face": ""})
        db.delete_anchor(700079)
        gui._refresh_anchors(True)
        self.assertEqual(len(gui._anchor_rows), 80)
        self.assertNotIn(700079, gui._anchor_rows)
        self.assertIn(799999, gui._anchor_rows)
        for u in range(700000, 700079):
            self.assertIs(gui._anchor_rows[u], rows_before[u])

    def test_02_anchor_switch_and_order_sync(self):
        gui, db, engine = self._new_gui(n_anchors=12, live_count=2)
        gui._show_page("主播管理")
        rows_before = dict(gui._anchor_rows)
        db.update_anchor(700005, {"enabled": 0, "notify_start": 0})
        gui._refresh_anchors(False)
        r5 = gui._anchor_rows[700005]
        self.assertIs(r5, rows_before[700005])
        self.assertFalse(r5._sw1.get())
        self.assertFalse(r5._sw2.get())
        self.assertIn("已暂停监控", r5._st_lbl.cget("text"))
        # 排序移动：UID 顺序改变但所有行实例不变
        db.move_anchor(700005, -1)
        gui._refresh_anchors(True)
        self.assertIs(gui._anchor_rows[700005], r5)
        uids_in_pack = [w._uid for w in gui.anchor_scroll.inner.pack_slaves() if hasattr(w, "_uid")]
        self.assertEqual(uids_in_pack[4], 700005)
        self.assertEqual(uids_in_pack[5], 700004)
        self.assertEqual(len(uids_in_pack), 12)

    def test_03_history_duration_diff_and_selection_page_kept(self):
        gui, db, engine = self._new_gui(n_anchors=3, live_count=1)
        gui._show_page("直播历史")
        now = time.time()
        for i in range(40):
            skey = f"sess_{i}"
            db.open_session(skey, 700000, 80000, f"主播{i}", f"标题{i}", now - 3600 * (i + 1), now - 3500)
            if i % 3 != 0:
                db.close_session(skey, now - 100)
        gui._refresh_history(True)
        ht = gui.hist_table
        ht.page = min(2, ht.total_pages - 1 if hasattr(ht, "total_pages") else 2)
        ht.page = max(0, min(ht.page, max(0, (len(ht.rows) - 1) // max(1, ht.page_size))))
        ht.selected_key = ht._key_fn(ht.rows[ht.page * ht.page_size], ht.page * ht.page_size)
        gui._refresh_history(True)
        page_before, sel_before = ht.page, ht.selected_key
        frames_before = list(ht._row_frames)
        set_rows_calls = [0]
        orig_sr = ht.set_rows
        def spy_sr(*a, **kw):
            set_rows_calls[0] += 1
            return orig_sr(*a, **kw)
        ht.set_rows = spy_sr
        try:
            # 模拟持续在播的会话心跳与时长推进（无新场次、无标题/下播状态变化）
            db._conn.execute("UPDATE sessions SET last_seen_live_ts=? WHERE end_detected_ts IS NULL", (now,))
            db._commit()
            gui._refresh_history(False)
            gui._refresh_history(False)
            self.assertEqual(set_rows_calls[0], 0, f"仅心跳/时长变化不应调用 set_rows，实际 {set_rows_calls[0]} 次")
            self.assertEqual(ht.page, page_before)
            self.assertEqual(ht.selected_key, sel_before)
            for a, b in zip(frames_before, ht._row_frames):
                self.assertIs(a, b)
            # 真实结构变化（新场次）时应触发一次 set_rows 并保持页码
            db.open_session("sess_brand_new", 700001, 80001, "新主播", "新场次标题", now, now)
            gui._refresh_history(False)
            self.assertEqual(set_rows_calls[0], 1)
            self.assertEqual(ht.page, page_before)
        finally:
            ht.set_rows = orig_sr

    def test_04_overview_single_overview_and_anchor_query(self):
        gui, db, engine = self._new_gui(n_anchors=10, live_count=2)
        gui._show_page("监控概览")
        ov_calls = [0]
        la_calls = [0]
        orig_ov = engine.get_overview
        orig_la = db.list_anchors
        def ov_wrap():
            ov_calls[0] += 1
            return orig_ov()
        def la_wrap(*a, **kw):
            la_calls[0] += 1
            return orig_la(*a, **kw)
        engine.get_overview = ov_wrap
        db.list_anchors = la_wrap
        try:
            gui.refresh_current_page(force=True)
            gui.refresh_current_page(force=False)
        finally:
            engine.get_overview = orig_ov
            db.list_anchors = orig_la
        self.assertEqual(ov_calls[0], 2, f"2 次概览刷新调用了 {ov_calls[0]} 次 get_overview")
        self.assertEqual(la_calls[0], 2, f"2 次概览刷新查询了 {la_calls[0]} 次主播列表（含重复读取）")

    def test_13_ui_queue_budget_coalesce_and_page_guard(self):
        gui, db, engine = self._new_gui(n_anchors=2, live_count=0)
        if gui._ui_queue_job is not None:
            gui.root.after_cancel(gui._ui_queue_job)
            gui._ui_queue_job = None
        counter = {"plain": 0, "tagged": 0, "stale_page": 0}
        for _ in range(50):
            gui.post_ui(lambda: counter.__setitem__("tagged", counter["tagged"] + 1), tag="same_tag")
        qsize_after_tag = gui._ui_queue.qsize()
        self.assertEqual(qsize_after_tag, 1, "同 tag 的重复任务应在入队时合并")
        gui.post_ui(lambda: counter.__setitem__("stale_page", 1), page="不存在的旧页面")
        for _ in range(150):
            gui.post_ui(lambda: counter.__setitem__("plain", counter["plain"] + 1))

        # 塞入慢回调测试 35ms 时间预算
        for _ in range(20):
            gui.post_ui(lambda: time.sleep(0.004))
        t0 = time.monotonic()
        gui._process_ui_queue()
        first_ms = (time.monotonic() - t0) * 1000.0
        self.assertLess(first_ms, 120.0, f"单次 UI 队列处理耗时过长导致主线程卡顿: {first_ms:.1f}ms")
        # 继续消费直到全部非合并任务完成
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if gui._ui_queue.qsize() == 0 and counter["plain"] == 150:
                break
            gui.root.update()
            time.sleep(0.02)
        self.assertEqual(counter["plain"], 150, "分片消费后不得丢失普通任务")
        self.assertEqual(counter["tagged"], 1)
        self.assertEqual(counter["stale_page"], 0, "已离开页面的过期更新不应执行")

    def test_14_exit_no_background_thread_leak(self):
        import threading as _th
        state = {"active": 0, "max_active": 0}
        lock = _th.Lock()
        class SlowAvBili:
            last_latency_ms = 0
            def cache_avatar(self, url, d, uid, size=96):
                with lock:
                    state["active"] += 1
                    state["max_active"] = max(state["max_active"], state["active"])
                time.sleep(0.25)
                with lock:
                    state["active"] -= 1
                return ""
        gui, db, engine = self._new_gui(n_anchors=8, live_count=0, fake_bili=SlowAvBili())
        gui._show_page("主播管理")
        for i in range(8):
            gui._submit_gui_avatar_job(700000 + i, f"http://example.com/{i}.jpg")
        time.sleep(0.05)
        self.assertLessEqual(state["max_active"], 2)
        gui.destroy()
        self.assertTrue(gui._destroyed)
        # destroy 后继续 post_ui 应直接丢弃
        gui.post_ui(lambda: (_ for _ in ()).throw(RuntimeError("should not run")))
        time.sleep(0.4)
        alive_av = [t for t in threading.enumerate() if t.name.startswith("GuiAvatar") and t.is_alive()]
        self.assertEqual(alive_av, [])
        self.assertIsNone(gui._avatar_pool)

if __name__ == "__main__":
    unittest.main()
