"""核心监控引擎与异步推送队列。

可靠性设计要点：
1. 状态与场次持久化在 SQLite；开播通知 dedupe_key 带 UNIQUE 约束（start:{session_key}），
   重启、抖动、并发都无法为同一场次创建第二条开播通知。
2. 推送成功才置 session_notified=1；失败进入带次数上限和有效期限的重试，不阻塞监控线程。
3. 超时等无法确认结果的场景，重试携带相同 Bark id（APNs collapse id），在 iPhone 端替换原通知。
4. 短暂断播需连续 offline_confirm_count 次非正式直播才确认下播；轮播(live_status=2)不算正式直播。
5. 请求失败/接口异常保留最后已知直播状态，绝不把请求失败当未开播。
6. 补发仅限停机/休眠期间新开且仍在播、且在补发窗口内的场次。
"""
import collections
import concurrent.futures
import os
import logging
import random
import sys
import threading
import time
import traceback
import uuid

from .db import fmt_ts
from .bili import BiliApiError

logger = logging.getLogger(__name__)

STATUS_TEXT = {-1: "未知", 0: "未开播", 1: "直播中", 2: "轮播中"}


def make_session_key(uid: int, api_start: float, now: float) -> str:
    if api_start and api_start > 946684800:
        return f"{int(uid)}_{int(round(api_start))}"
    return f"{int(uid)}_t{int(now * 1000000)}"


class MonitorEngine:
    def __init__(self, db, cfg, secret_store, bili=None, bark=None, avatar_dir: str = ""):
        self.db = db
        self.cfg = cfg
        self.secrets = secret_store
        from .bili import BiliClient
        from .bark import BarkClient
        self.bili = bili or BiliClient(timeout=cfg.get("request_timeout_sec", 10))
        self.bark = bark or BarkClient(timeout=cfg.get("request_timeout_sec", 10))
        self.avatar_dir = avatar_dir

        self.process_started_at = time.time()
        self.stop_event = threading.Event()
        self.manual_event = threading.Event()
        self._check_lock = threading.Lock()
        self._loop_thread = None
        self._supervisor_thread = None

        self.next_check_ts = time.time() + 1.0
        self.consecutive_errors = 0
        self.last_failed_uids: dict = {}
        self.last_rate_limited = False
        self.last_tick_started = 0.0
        self.heartbeat_ts = time.time()
        self._prev_tick_finished_wall = 0.0
        self._first_tick_done = False
        self._fault_alert_active = bool(db.get_meta("fault_alert_active", False))
        self._last_fault_notify_ts = float(db.get_meta("last_fault_notify_ts", 0) or 0)
        self._restart_times: list[float] = []

        # 同步暂停状态
        self.paused = bool(cfg.get("paused", False))

        # 上次正常存活时间（用于停机补发判断），在运行期间定期更新到 meta
        self._last_meta_alive_write = 0.0

        # ---- 检测生命周期与看门狗状态（全部用单调时钟度量耗时，兼容测试注入模拟时间） ----
        self._life_lock = threading.RLock()
        self._background_started = False
        self._tick_in_progress = False
        self._tick_started_mono = 0.0
        self._tick_stage = "idle"
        self._tick_current_status = "idle"
        self.last_tick_completed_ts = 0.0
        self.last_tick_duration_ms = 0.0
        self.max_tick_duration_ms = 0.0
        self._tick_durations = collections.deque(maxlen=50)
        self.tick_completed_count = 0
        self._tick_skipped_count = 0
        self.last_http_round_ms = 0.0
        self.last_tick_success_ts = 0.0
        self.last_tick_error = ""
        self.last_error_memory = ""
        self.last_tick_error_ts = 0.0
        self._last_anchor_count = 0
        self._wd_interval_sec = float(cfg.get("watchdog_interval_sec", 10) or 10)
        self._wd_last_stuck_log = 0.0
        self._wd_stuck_alert_active = bool(db.get_meta("watchdog_stuck_alert_active", False))
        self._wd_last_alert_ts = float(db.get_meta("watchdog_last_alert_ts", 0) or 0)
        self._wd_last_category = "idle"
        self._wd_last_action = "none"
        self._last_wal_ckpt = time.time()
        self._last_perf_log_ts = time.time()

        # ---- 有上限头像下载线程池 + 同 UID 在途去重 ----
        self._avatar_pool = None
        self._avatar_pool_lock = threading.Lock()
        self._avatar_inflight = set()
        self._avatar_recent_done = collections.OrderedDict()
        self._avatar_stats = {"submitted": 0, "dedup_skipped": 0, "succeeded": 0, "failed": 0, "max_pending": 0}

        # ---- Bark 配置状态短缓存（避免每次概览都读 Windows 凭据管理器） ----
        self._bark_cfg_cache = (0.0, False)
        self.push_worker = None

    # ---------------- 生命周期 ----------------
    def start_background(self):
        """启动监控循环线程与看门狗（自恢复）线程。"""
        self.stop_event.clear()
        now_ts = time.time()
        self.heartbeat_ts = now_ts
        self._background_started = True
        self.db.set_metas({"engine_heartbeat_ts": now_ts, "engine_fatal": ""})
        self._loop_thread = threading.Thread(target=self._loop_main, name="MonitorLoop", daemon=True)
        self._loop_thread.start()
        self._supervisor_thread = threading.Thread(target=self._supervisor_loop, name="MonitorWatchdog", daemon=True)
        self._supervisor_thread.start()
        logger.info("监控后台线程已启动")

    def stop(self, timeout: float = 8.0):
        self.stop_event.set()
        self.manual_event.set()
        for t in (self._loop_thread, self._supervisor_thread):
            if t and t.is_alive():
                t.join(timeout=timeout)
        self._background_started = False
        with self._avatar_pool_lock:
            pool = self._avatar_pool
            self._avatar_pool = None
        if pool is not None:
            try:
                pool.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
        now = time.time()
        self.db.set_metas({"last_alive_ts": now, "last_clean_shutdown_ts": now})
        logger.info("监控引擎已停止")

    def _loop_main(self):
        logger.info("监控循环线程运行中")
        while not self.stop_event.is_set():
            # 真实循环存活心跳（每次循环迭代刷新，间隔 <=2 秒）；看门狗绝不伪造此心跳
            self.heartbeat_ts = time.time()
            try:
                interval = self.get_effective_interval()
                now = time.time()
                if now >= self.next_check_ts:
                    self.tick()
                else:
                    self.stop_event.wait(min(2.0, max(0.05, self.next_check_ts - now)))
            except Exception as e:
                logger.exception("监控循环未捕获异常（已兜底，继续运行）: %s", e)
                self.stop_event.wait(3.0)
        logger.info("监控循环线程已退出")

    def _supervisor_loop(self):
        """监控健康守护：定期执行 run_watchdog_once，绝不直接改动监控任务锁或强杀线程。"""
        logger.info("监控看门狗已启动（周期 %.1f 秒）", self._wd_interval_sec)
        while not self.stop_event.wait(self._wd_interval_sec):
            try:
                self.run_watchdog_once()
            except Exception as e:
                logger.exception("看门狗异常: %s", e)

    # ---------------- 健康诊断与安全恢复 ----------------
    def get_stuck_timeout_sec(self) -> float:
        """判定单轮检测卡死的阈值（秒）。高于正常接口超时与降级重试上界，避免把正常网络延迟误判为卡死。"""
        custom = float(self.cfg.get("stuck_timeout_sec", 0) or 0)
        if custom >= 1:
            return custom
        timeout = float(self.cfg.get("request_timeout_sec", 10) or 10)
        chunks = max(1, (max(1, self._last_anchor_count) + 29) // 30)
        return max(60.0, min(300.0, timeout * (5.0 + 2.0 * chunks)))

    def is_stuck(self) -> bool:
        """检测任务是否超时未完成（仍在执行但已明显超出网络/数据库合理耗时）。暂停或停机时恒为 False。"""
        if self.stop_event.is_set() or self.paused:
            return False
        limit = self.get_stuck_timeout_sec()
        with self._life_lock:
            if not self._tick_in_progress or self._tick_started_mono <= 0:
                return False
            elapsed = time.monotonic() - self._tick_started_mono
        return elapsed > limit

    def get_lifecycle(self) -> dict:
        now_wall = time.time()
        now_mono = time.monotonic()
        limit = self.get_stuck_timeout_sec()
        with self._life_lock:
            running = self._tick_in_progress
            elapsed_s = (now_mono - self._tick_started_mono) if (running and self._tick_started_mono) else 0.0
            avg_ms = sum(self._tick_durations) / len(self._tick_durations) if self._tick_durations else 0.0
            d = {
                "tick_in_progress": running,
                "last_tick_started_ts": self.last_tick_started,
                "last_tick_completed_ts": self.last_tick_completed_ts,
                "last_tick_success_ts": self.last_tick_success_ts,
                "last_tick_duration_ms": round(self.last_tick_duration_ms, 2),
                "current_tick_elapsed_sec": round(max(0.0, elapsed_s), 3),
                "avg_tick_duration_ms": round(avg_ms, 2),
                "max_tick_duration_ms": round(self.max_tick_duration_ms, 2),
                "tick_stage": self._tick_stage,
                "tick_status": self._tick_current_status,
                "last_tick_error": self.last_tick_error,
                "last_tick_error_ts": self.last_tick_error_ts,
                "last_http_round_ms": self.last_http_round_ms,
                "tick_completed_count": self.tick_completed_count,
                "tick_skipped_overlap_count": self._tick_skipped_count,
                "is_stuck": bool(self._tick_in_progress and not self.paused and not self.stop_event.is_set() and elapsed_s > limit),
                "stuck_timeout_sec": round(limit, 1),
            }
        alive = bool(self._loop_thread and self._loop_thread.is_alive())
        d.update({
            "loop_thread_alive": alive,
            "loop_heartbeat_age_sec": round(max(0.0, now_wall - self.heartbeat_ts), 2),
            "paused": self.paused,
            "consecutive_errors": self.consecutive_errors,
        })
        return d

    def _dump_loop_thread_stack(self):
        try:
            if not self._loop_thread:
                return
            frames = sys._current_frames()
            f = frames.get(self._loop_thread.ident)
            if f is not None:
                lines = traceback.format_stack(f, limit=8)
                logger.warning("MonitorLoop 当前调用栈（末几帧）：\n%s", "".join(lines[-6:]))
        except Exception:
            pass

    def run_watchdog_once(self, now: float | None = None) -> dict:
        """执行一次看门狗检查并返回分级诊断结果。供后台周期调用与测试直接调用。

        分级与恢复原则：
        - paused：正常暂停，不重启、不告警、不误判卡死。
        - thread_exited：循环线程意外退出 -> 限速自动拉起新线程（每小时 <=12 次），按配置告警。
        - tick_timeout / api_slow / db_slow：线程仍存活但单轮检测超时未完成 -> 只告警与记录栈，绝不并发新建检测任务、绝不杀线程。
        - api_degraded：线程健康但接口连续报错或部分失败 -> 由监控自身指数退避恢复，看门狗只记录不干预。
        """
        now = float(now if now is not None else time.time())
        if self.stop_event.is_set():
            return {"category": "stopping", "severity": "ok", "action": "none"}
        if self.paused:
            self._wd_last_category, self._wd_last_action = "paused", "none"
            return {"category": "paused", "severity": "ok", "action": "none"}

        alive = bool(self._loop_thread and self._loop_thread.is_alive())
        # 维护停机补发时间基准与持久化心跳（只同步引擎真实心跳，绝不把死循环刷绿）
        if now - self._last_meta_alive_write >= 15:
            try:
                metas = {"last_alive_ts": now}
                if alive:
                    metas["engine_heartbeat_ts"] = self.heartbeat_ts
                self.db.set_metas(metas)
            except Exception as e:
                logger.debug("看门狗写入存活时间失败: %s", e)
            self._last_meta_alive_write = now

        # 1) 监控线程意外退出：安全拉起（不触碰正在运行的 tick，因为线程已死）
        if not alive and self._background_started:
            self._restart_times = [t for t in self._restart_times if now - t < 3600]
            if len(self._restart_times) >= 12:
                msg = "监控循环一小时内重启超过 12 次，停止自动重启"
                self.db.set_meta("engine_fatal", msg)
                self._wd_last_category, self._wd_last_action = "thread_fatal", "stopped_restarting"
                logger.error(msg)
                return {"category": "thread_fatal", "severity": "critical", "action": "stopped_restarting", "restarts_1h": len(self._restart_times)}
            logger.error("检测到监控循环线程意外退出，正在自动拉起新的监控线程（近1小时第 %d 次）", len(self._restart_times) + 1)
            self._restart_times.append(now)
            self._loop_thread = threading.Thread(target=self._loop_main, name="MonitorLoop", daemon=True)
            self._loop_thread.start()
            self.heartbeat_ts = now
            self.db.set_meta("engine_fatal", "")
            self._wd_last_category, self._wd_last_action = "thread_exited", "restarted_loop"
            self._watchdog_notify(now, kind="thread_restart", title="监控线程异常退出已自动恢复",
                                  body=f"检测到监控后台线程意外退出，看门狗已自动重新拉起并继续检测。\n时间：{fmt_ts(now)}\n近 1 小时重启次数：{len(self._restart_times)}")
            return {"category": "thread_exited", "severity": "warning", "action": "restarted_loop", "restarts_1h": len(self._restart_times)}

        # 2) 线程存活但检测任务超时未完成：只告警，不并发开新检测、不强杀线程
        if self.is_stuck():
            life = self.get_lifecycle()
            elapsed = life["current_tick_elapsed_sec"]
            stage = life["tick_stage"]
            if stage == "querying_bili":
                category = "api_slow_or_timeout"
                reason = "B站接口响应缓慢或网络请求长时间未返回（请求仍受超时限制）"
            elif stage == "db_write":
                category = "db_slow_or_locked"
                reason = "数据库写入或锁等待耗时过长"
            else:
                category = "tick_timeout"
                reason = "单轮检测任务长时间未完成"
            severity = "warning" if elapsed < life["stuck_timeout_sec"] * 2.5 else "critical"
            if now - self._wd_last_stuck_log >= 30:
                logger.warning("看门狗检测到检测超时（类别=%s，阶段=%s，已耗时 %.1fs / 阈值 %.0fs）：%s —— 保持原任务运行，不并发重开",
                               category, stage, elapsed, life["stuck_timeout_sec"], reason)
                self._dump_loop_thread_stack()
                self._wd_last_stuck_log = now
            remind_gap = float(self.cfg.get("fault_remind_interval_min", 60)) * 60
            if not self._wd_stuck_alert_active or (now - self._wd_last_alert_ts >= remind_gap):
                self._watchdog_notify(
                    now, kind="watchdog_stuck",
                    title="直播监控检测缓慢提醒",
                    body=f"{reason}。\n已持续 {int(elapsed)} 秒，当前阶段：{stage}。\n后台监控线程仍在运行，程序未重复发起检测，将继续观察并等待自动恢复。",
                    level_override="active" if severity == "warning" else None,
                )
                self._wd_stuck_alert_active = True
                self._wd_last_alert_ts = now
                self.db.set_metas({"watchdog_stuck_alert_active": True, "watchdog_last_alert_ts": now})
            self._wd_last_category, self._wd_last_action = category, "observing_no_overlap"
            return {"category": category, "severity": severity, "action": "observing_no_overlap",
                    "elapsed_sec": elapsed, "stage": stage}

        # 3) 从卡死/异常中恢复：清理告警标记并按配置发恢复通知
        recovered_action = "none"
        if self._wd_stuck_alert_active:
            self._wd_stuck_alert_active = False
            self.db.set_metas({"watchdog_stuck_alert_active": False})
            if self.cfg.get("notify_recovery", False):
                self.db.enqueue_notification({
                    "type": "recovery", "uid": 0, "name": "系统", "session_key": "",
                    "dedupe_key": f"wd_recovery:{int(now)}",
                    "title": "直播监控检测已恢复正常",
                    "body": f"此前缓慢未完成的检测任务已完成，监控检测恢复正常。\n恢复时间：{fmt_ts(now)}",
                    "url": "", "icon": "", "group_name": self.cfg.get("bark_group", "B站直播"),
                    "level": self.cfg.get("bark_level", "active"), "sound": self.cfg.get("bark_sound", ""),
                    "max_attempts": 3, "expires_at": now + 600,
                })
            recovered_action = "reported_recovery"

        # 非阻塞被动 WAL checkpoint（每 10 分钟最多一次，不影响读写）
        if now - self._last_wal_ckpt >= 600:
            self._last_wal_ckpt = now
            try:
                self.db.wal_checkpoint_passive()
            except Exception:
                pass

        if now - getattr(self, "_last_perf_log_ts", 0.0) >= 600:
            self._last_perf_log_ts = now
            try:
                d = self.get_diagnostics()
                logger.info(
                    "性能摘要: tick均/最大=%.1f/%.1fms, HTTP均/最大=%.1f/%.1fms, DB提交均/最大=%.2f/%.2fms(锁等最大%.1fms), "
                    "推送队列积压=%d(成功率%.2f), 线程数=%d, GUI回调均/最大=%.2f/%.2fms(队列积压=%d)",
                    life["avg_tick_duration_ms"], life["max_tick_duration_ms"],
                    (http_stats or {}).get("avg_latency_ms", 0), (http_stats or {}).get("max_latency_ms", 0),
                    db_stats.get("commit_avg_ms", 0), db_stats.get("commit_max_ms", 0), db_stats.get("lock_wait_max_ms", 0),
                    (push_stats or {}).get("queue_backlog", 0) if push_stats else 0,
                    (push_stats or {}).get("success_rate", 1.0) if push_stats else 1.0,
                    threading.active_count(),
                    (d.get("gui") or {}).get("tick_avg_ms", 0), (d.get("gui") or {}).get("tick_max_ms", 0),
                    (d.get("gui") or {}).get("queue_backlog_now", 0),
                )
            except Exception as e:
                logger.debug("性能摘要日志异常: %s", e)

        if self.consecutive_errors > 0 or self.last_failed_uids:
            category, severity = "api_degraded", "warning"
        else:
            category, severity = "ok", "ok"
        self._wd_last_category, self._wd_last_action = category, recovered_action
        return {"category": category, "severity": severity, "action": recovered_action}

    def _watchdog_notify(self, now: float, kind: str, title: str, body: str, level_override: str | None = None):
        """看门狗分级告警：尊重用户 notify_fault 开关与限频间隔，绝不绕过配置刷屏。"""
        if not self.cfg.get("notify_fault", False):
            return
        self.db.enqueue_notification({
            "type": "fault", "uid": 0, "name": "系统", "session_key": "",
            "dedupe_key": f"{kind}:{int(now)}",
            "title": title, "body": body, "url": "", "icon": "",
            "group_name": self.cfg.get("bark_group", "B站直播"),
            "level": level_override or ("timeSensitive" if self.cfg.get("bark_level") != "passive" else "active"),
            "sound": self.cfg.get("bark_sound", ""),
            "max_attempts": 3, "expires_at": now + 900,
        })

    def get_diagnostics(self) -> dict:
        http_stats = self.bili.get_perf_stats() if hasattr(self.bili, "get_perf_stats") else {}
        db_stats = self.db.get_db_stats() if hasattr(self.db, "get_db_stats") else {}
        push_stats = self.push_worker.get_stats() if (self.push_worker and hasattr(self.push_worker, "get_stats")) else {}
        notif_counts = self.db.count_notification_status()
        wal_bytes = 0
        try:
            wal_bytes = os.path.getsize(self.db.path + "-wal")
        except Exception:
            pass
        life = self.get_lifecycle()
        return {
            "ts": time.time(),
            "health_summary": {
                "category": self._wd_last_category,
                "action": self._wd_last_action,
                "paused": self.paused,
                "consecutive_errors": self.consecutive_errors,
            },
            "monitor": life,
            "http": http_stats,
            "database": {**db_stats, "wal_size_kb": round(wal_bytes / 1024.0, 1)},
            "push": {**push_stats, "queue_by_status": notif_counts,
                     "queue_backlog": int(notif_counts.get("pending", 0) + notif_counts.get("retrying", 0))},
            "threads": {
                "total": threading.active_count(),
                "monitor_loop_alive": life["loop_thread_alive"],
                "watchdog_alive": bool(self._supervisor_thread and self._supervisor_thread.is_alive()),
                "push_worker_alive": bool(self.push_worker and self.push_worker._thread and self.push_worker._thread.is_alive()),
                "avatar_pool_workers_max": 2,
                "avatar_inflight": len(self._avatar_inflight),
            },
            "avatars": dict(self._avatar_stats),
            "gui": (self.gui_perf_provider() if callable(getattr(self, "gui_perf_provider", None)) else {}),
        }

    # ---------------- 状态查询 ----------------
    def get_effective_interval(self) -> float:
        base = float(self.cfg.get("interval_sec", 30))
        if self.consecutive_errors <= 0:
            return base
        backoff = min(float(self.cfg.get("max_backoff_sec", 300)), base * (2 ** min(self.consecutive_errors - 1, 6)))
        # 指数退避 + 随机抖动(0~20%)，网络恢复后立即恢复 base
        return backoff * (1 + random.uniform(0, 0.2))

    def get_overview(self) -> dict:
        now = time.time()
        anchors = self.db.list_anchors()
        enabled = [a for a in anchors if a["enabled"]]
        live = [a for a in enabled if a["live_status"] == 1]
        round_play = [a for a in enabled if a["live_status"] == 2]
        metas = self.db.get_metas([
            "last_success_check_ts", "engine_heartbeat_ts", "engine_fatal",
            "last_bark_result", "last_api_error", "last_check_ts",
        ])
        last_success = float(metas.get("last_success_check_ts") or 0)
        heartbeat = float(self.heartbeat_ts or metas.get("engine_heartbeat_ts") or now)
        fatal = metas.get("engine_fatal", "") or ""

        interval = float(self.cfg.get("interval_sec", 30))
        loop_dead = bool(self._background_started and (not self._loop_thread or not self._loop_thread.is_alive()))
        stuck = bool(self._background_started and self.is_stuck())
        fault_thr = int(self.cfg.get("fault_threshold", 3))
        if self.paused:
            health, label = "paused", "已暂停监控"
        elif loop_dead or fatal or (now - heartbeat > max(120, 3 * interval)) or self.consecutive_errors >= max(fault_thr * 2, 6) or (
            last_success and now - last_success > max(900, interval * 15) and enabled
        ):
            health = "critical"
            if loop_dead or fatal:
                label = "监控线程异常停止"
            elif stuck:
                label = "检测任务长时间未完成"
            else:
                label = "监控持续异常"
        elif stuck:
            health, label = "warning", "本轮检测耗时较长，看门狗持续观察中"
        elif self.consecutive_errors > 0 or self.last_failed_uids:
            health, label = "warning", ("接口限流/风控" if self.last_rate_limited else "网络异常或部分查询失败，自动重试中")
        else:
            health, label = "ok", "监控正常"

        last_bark = metas.get("last_bark_result") or {}
        last_api_err = metas.get("last_api_error", "") or ""
        api_health = "正常" if (self.consecutive_errors == 0 and not self.last_failed_uids) else (
            f"异常：{last_api_err or '部分请求失败'}"
        )
        if self.paused:
            api_health = "已暂停检测"
        notif_counts = self.db.count_notification_status()
        failed_cnt = int(notif_counts.get("failed", 0) + notif_counts.get("partial", 0))
        pending_cnt = int(notif_counts.get("pending", 0) + notif_counts.get("retrying", 0))

        # 凭据读取缓存 10 秒，避免托盘与 UI 每次轮询都打 Windows 凭据管理器
        ts_ck, cached_ck = self._bark_cfg_cache
        if now - ts_ck >= 10.0:
            cached_ck = bool(self.secrets.get_keys())
            self._bark_cfg_cache = (now, cached_ck)

        return {
            "health": health,
            "health_label": label,
            "paused": self.paused,
            "anchor_count": len(enabled),
            "total_anchor_count": len(anchors),
            "live_count": len(live),
            "round_count": len(round_play),
            "live_names": [a["custom_name"] or a["name"] for a in live],
            "last_check_ts": float(metas.get("last_check_ts") or 0),
            "last_success_check": last_success,
            "next_check_ts": self.next_check_ts,
            "uptime_sec": max(0.0, now - self.process_started_at),
            "api_health": api_health,
            "api_latency_ms": getattr(self.bili, "last_latency_ms", 0),
            "last_bark": last_bark,
            "consecutive_errors": self.consecutive_errors,
            "last_api_error": last_api_err,
            "config_warning": self.cfg.last_error,
            "bark_configured": cached_ck,
            "failed_push_count": failed_cnt,
            "pending_push_count": pending_cnt,
            "interval_sec": self.cfg.get("interval_sec", 30),
            "heartbeat_ts": heartbeat,
            "engine_fatal": fatal,
            "is_stuck": stuck,
        }

    # ---------------- 控制动作 ----------------
    def set_paused(self, paused: bool):
        self.paused = bool(paused)
        self.cfg.save({"paused": bool(paused)})
        if not paused:
            # 恢复监控立即检测一次
            self.request_check_now()
        logger.info("监控状态切换为：%s", "已暂停" if self.paused else "已恢复")

    def toggle_paused(self) -> bool:
        self.set_paused(not self.paused)
        return self.paused

    def request_check_now(self):
        self.next_check_ts = time.time()
        self.manual_event.set()

    def add_anchor_by_input(self, text: str, notify_start: bool | None = None, resolved_info: dict | None = None) -> tuple[bool, str]:
        try:
            info = resolved_info if resolved_info is not None else self.bili.resolve_input(text)
        except BiliApiError as e:
            logger.warning("添加主播失败 input=%s: %s", text, e)
            return False, f"添加失败：{e}"
        except Exception as e:
            logger.warning("添加主播异常: %s", e)
            return False, f"添加失败：{e}"

        n_start = self.cfg.get("notify_on_first_add", False) if notify_start is None else notify_start
        ok, msg = self.db.add_anchor(info, notify_start=True)  # notify_start 先设 True，再用首场次标记控制首次推送
        if not ok:
            return ok, msg
        uid = int(info["uid"])
        now = time.time()
        ls = int(info.get("live_status") if info.get("live_status") is not None else -1)
        fields = {}
        if ls == 1:
            skey = make_session_key(uid, float(info.get("start_ts") or 0), now)
            fields.update({
                "session_key": skey,
                "session_first_seen": now,
                "last_start_ts": float(info.get("start_ts") or 0),
                "offline_streak": 0,
            })
            # 首次添加正在直播：默认不推送本场次（session_notified=1 表示本场次无需/已完成通知处理）
            if n_start:
                fields["session_notified"] = 0
            else:
                fields["session_notified"] = 1
                fields["session_notified_at"] = now
            self.db.open_session(skey, uid, int(info.get("room_id") or 0), info.get("name") or "",
                                 info.get("title") or "", float(info.get("start_ts") or 0), now)
        if fields:
            self.db.update_anchor(uid, fields)
        self.request_check_now()
        logger.info("添加主播成功 uid=%s name=%s live_status=%s 首次开播通知=%s", uid, info.get("name"), ls, bool(n_start))
        if ls == 1:
            extra = "当前正在直播中，本次开播将发送通知" if n_start else "当前正在直播中，按默认设置不为本次开播推送通知（下次开播正常提醒）"
            return True, f"已添加 {info.get('name') or uid}；{extra}"
        return True, f"已添加 {info.get('name') or uid}"

    def send_test_bark(self, note: str = "", is_simulated: bool = True) -> int:
        now = time.time()
        body = note or f"这是一条来自 B站直播监控助手的测试通知\n时间：{fmt_ts(now)}"
        title = "B站直播监控助手 · 测试通知" if not note else note[:40]
        ok, nid = self.db.enqueue_notification({
            "type": "test",
            "dedupe_key": f"test:{uuid.uuid4().hex[:12]}",
            "title": title,
            "body": body,
            "url": "https://live.bilibili.com/",
            "icon": "",
            "group_name": self._group_for(None),
            "level": self.cfg.get("bark_level", "active"),
            "sound": self.cfg.get("bark_sound", ""),
            "is_simulated": is_simulated,
            "max_attempts": self.cfg.get("push_max_attempts", 4),
            "expires_at": now + min(600, int(self.cfg.get("push_ttl_minutes", 15)) * 60),
        })
        return nid

    # ---------------- 单次检测核心 ----------------
    def tick(self, now: float | None = None, simulated_results: tuple[dict, dict] | None = None) -> dict:
        """执行一轮检测（带重叠保护与完整生命周期记录）。

        同一时刻最多只允许一轮检测执行：旧任务未结束时新调用立即跳过（skipped=True），绝不并发查询同一批主播。
        """
        if not self._check_lock.acquire(blocking=False):
            self._tick_skipped_count += 1
            logger.info("上一轮检测仍在执行，跳过重叠周期")
            return {"skipped": True}
        wall_start = time.time()
        mono_start = time.monotonic()
        with self._life_lock:
            self.last_tick_started = wall_start
            self._tick_started_mono = mono_start
            self._tick_in_progress = True
            self._tick_stage = "init"
            self._tick_current_status = "running"
        self.heartbeat_ts = wall_start
        try:
            result = self._tick_body(now=now, simulated_results=simulated_results)
            with self._life_lock:
                if isinstance(result, dict) and result.get("paused"):
                    self._tick_current_status = "paused"
                elif isinstance(result, dict) and result.get("checked", 1) == 0 and result.get("failed", 0) > 0:
                    self._tick_current_status = "all_failed"
                    last_err_msg = self.last_error_memory or "全部主播查询失败"
                    self.last_tick_error = last_err_msg
                    self.last_tick_error_ts = time.time()
                elif isinstance(result, dict) and result.get("failed", 0) > 0:
                    self._tick_current_status = "partial_failed"
                    last_err_msg = self.last_error_memory or "部分主播查询失败"
                    self.last_tick_error = last_err_msg
                    self.last_tick_error_ts = time.time()
                else:
                    self._tick_current_status = "ok"
                    self.last_tick_success_ts = time.time()
            return result
        except Exception as e:
            with self._life_lock:
                self._tick_current_status = "exception"
                self.last_tick_error = f"{type(e).__name__}: {e}"
                self.last_tick_error_ts = time.time()
            raise
        finally:
            dur_ms = (time.monotonic() - mono_start) * 1000.0
            end_wall = time.time()
            with self._life_lock:
                self._tick_in_progress = False
                self._tick_started_mono = 0.0
                self._tick_stage = "idle"
                self.last_tick_completed_ts = end_wall
                self.last_tick_duration_ms = dur_ms
                if dur_ms > self.max_tick_duration_ms:
                    self.max_tick_duration_ms = dur_ms
                self._tick_durations.append(dur_ms)
                self.tick_completed_count += 1
            self.heartbeat_ts = end_wall
            self.last_tick_started = 0.0
            self._check_lock.release()

    def _tick_body(self, now: float | None = None, simulated_results: tuple[dict, dict] | None = None) -> dict:
        """单次检测主体（由 tick() 在持有 _check_lock 与生命周期记录的前提下调用）。"""
        now = float(now if now is not None else time.time())
        self.heartbeat_ts = time.time()
        db_interval = float(self.cfg.get("interval_sec", 30))
        last_wall = self._prev_tick_finished_wall
        is_resume_from_sleep = bool(last_wall and (now - last_wall) > max(3 * db_interval, 120))
        if is_resume_from_sleep:
            logger.info("检测到休眠唤醒或长时间暂停检测（间隔 %.0f 秒），立即全量检测", now - last_wall)

        # 上次程序存活时间：优先取持久化的 last_alive_ts（重启场景）；运行内休眠用 _prev_tick_finished_wall
        prev_alive_ts = float(self.db.get_meta("last_alive_ts", 0) or 0)
        effective_last_alive = last_wall if (is_resume_from_sleep and last_wall > prev_alive_ts) else prev_alive_ts
        # 若从未写入过（刚启动前由 _loop_main 运行），使用上次轮询时间
        prev_last_check = float(self.db.get_meta("last_check_ts", 0) or 0)
        if effective_last_alive <= 0 and prev_last_check > 0:
            effective_last_alive = prev_last_check

        is_first_tick = not self._first_tick_done
        self._first_tick_done = True

        if self.paused:
            # 暂停时不推进“最近检测时间”，仅维持线程存活心跳
            self.db.set_meta("heartbeat_ts", time.time())
            self.next_check_ts = now + db_interval
            self._prev_tick_finished_wall = now
            return {"paused": True}

        anchors = self.db.list_anchors(enabled_only=True)
        self._last_anchor_count = len(anchors)
        uids = [int(a["uid"]) for a in anchors]
        results, failed = ({}, {})
        top_error = None
        _http_t0 = time.monotonic()
        self._tick_stage = "querying_bili"
        if uids:
            if simulated_results is not None:
                results, failed = simulated_results
            else:
                try:
                    cached_profiles = {int(a["uid"]): a for a in anchors}
                    results, failed = self.bili.get_status_by_uids(uids, cached_profiles=cached_profiles)
                except BiliApiError as e:
                    top_error = e
                except Exception as e:
                    top_error = BiliApiError(f"未知接口异常: {e}")

        self.last_http_round_ms = round((time.monotonic() - _http_t0) * 1000.0, 2) if (uids and simulated_results is None) else 0.0
        summary = {"checked": len(results), "failed": len(failed), "notified_enqueued": 0, "state_changes": []}

        if uids and not results and failed:
            # 全部失败：保留所有主播最后已知状态！绝不标记为下播
            self.consecutive_errors += 1
            self.last_failed_uids = failed
            self.last_rate_limited = any("限流" in str(v) or "412" in str(v) or "429" in str(v) for v in failed.values())
            err_str = next(iter(failed.values()), "网络异常")
            self.db.set_metas({"last_check_ts": now, "last_api_error": err_str})
            self.last_error_memory = err_str
            eff = self.get_effective_interval()
            self.next_check_ts = now + eff
            logger.warning("全部主播状态查询失败（连续第 %d 次），保留最后已知状态，%.0f 秒后重试：%s",
                           self.consecutive_errors, eff, err_str)
            self._maybe_fault_alerts(now)
            self._prev_tick_finished_wall = now
            summary["backoff_sec"] = eff
            return summary

        # 至少部分成功
        if self.consecutive_errors > 0 or self.last_failed_uids:
            logger.info("接口检测恢复正常（此前连续异常 %d 次）", self.consecutive_errors)
        self.consecutive_errors = 0
        self.last_failed_uids = failed or {}
        self.last_rate_limited = False
        with self.db.transaction():
            self.db.set_metas({
                "last_check_ts": now,
                "last_success_check_ts": now,
                "last_api_error": "; ".join(sorted(set(str(v) for v in failed.values()))) if failed else "",
            })
            self.last_error_memory = "; ".join(sorted(set(str(v) for v in failed.values()))) if failed else ""
            self.next_check_ts = now + db_interval

            for a in anchors:
                uid = int(a["uid"])
                if uid in failed and uid not in results:
                    # 单个主播失败不影响其他主播，也不把失败当未开播
                    self.db.update_anchor(uid, {"last_error": str(failed[uid]), "last_checked_ts": now})
                    continue
                if uid not in results:
                    continue
                try:
                    before_notified_pending = a["session_notified"]
                    self._process_anchor(a, results[uid], now, is_first_tick, effective_last_alive, summary)
                except Exception as e:
                    logger.exception("处理主播 uid=%s 状态异常（不影响其他主播）: %s", uid, e)


        self._maybe_fault_alerts(now, fully_ok=not bool(failed))
        self._prev_tick_finished_wall = now
        self.heartbeat_ts = time.time()
        return summary

    def _group_for(self, anchor: dict | None) -> str:
        base = self.cfg.get("bark_group", "B站直播") or "B站直播"
        if self.cfg.get("bark_group_mode", "app") == "anchor" and anchor:
            return f"{base}·{anchor.get('custom_name') or anchor.get('name') or anchor.get('uid')}"
        return base

    def _process_anchor(self, anchor: dict, info: dict, now: float, is_first_tick: bool,
                        effective_last_alive: float, summary: dict):
        uid = int(anchor["uid"])
        ls = int(info.get("live_status", -1))
        profile_fields = {"last_checked_ts": now, "last_error": ""}

        # 昵称与头像同步（仅在非空且变化时更新）
        uname = (info.get("uname") or info.get("name") or "").strip()
        if uname and uname != anchor["name"]:
            profile_fields["name"] = uname
            logger.info("主播昵称同步：%s -> %s (uid=%s)", anchor["name"], uname, uid)
        face = info.get("face") or ""
        if face and face != anchor["face"]:
            profile_fields["face"] = face
            self._schedule_avatar_cache(face, uid)
        if int(info.get("room_id") or 0) > 0:
            profile_fields["room_id"] = int(info["room_id"])
        if int(info.get("short_id") or 0) > 0:
            profile_fields["short_id"] = int(info["short_id"])

        disp_name = anchor.get("custom_name") or uname or anchor.get("name") or f"UID {uid}"
        eff_room = int(profile_fields.get("room_id") or anchor.get("room_id") or 0)
        old_title = anchor.get("title") or ""

        if ls == -1:
            # 未知状态：保留已有状态，不改成未开播
            self.db.update_anchor(uid, profile_fields)
            return

        if ls == 1:
            api_start = float(info.get("start_ts") or 0)
            skey = make_session_key(uid, api_start, now)
            prev_status = anchor["live_status"]
            prev_skey = anchor.get("session_key") or ""
            prev_streak = int(anchor.get("offline_streak") or 0)
            title = info.get("title") or old_title
            previous_start = float(anchor.get("last_start_ts") or 0)
            # 同一场连续在播时，接口时间缺报或首次补齐都不应更换通知键。
            continuous = prev_status == 1 and bool(prev_skey)
            if continuous and (not api_start or not previous_start or api_start == previous_start):
                skey = prev_skey
                if api_start and not previous_start:
                    self.db.fill_session_start(skey, api_start)
            eff_start = api_start or (previous_start if continuous else 0)

            same_session = bool(prev_skey and prev_skey == skey)
            if same_session and prev_status == 1:
                # 同一场次的持续直播 或 短暂断播抖动后恢复：只复位断播计数，不重新通知！
                profile_fields.update({
                    "live_status": 1, "offline_streak": 0, "title": title,
                    "last_start_ts": eff_start,
                })
                self.db.update_anchor(uid, profile_fields)
                self.db.touch_session(skey, now, title=title, name=disp_name)
                if prev_streak > 0:
                    logger.info("主播 %s 短暂非直播抖动后恢复（同一开播场次），不重复推送", disp_name)
                elif self.cfg.get("notify_title_change", False) and old_title and title != old_title:
                    self._enqueue_title_change(anchor, eff_room, title, skey, now)
                # 自愈：本场尚未成功通知但通知队列中也没有对应记录时（如极端断电中断入库），原子补齐
                if int(anchor.get("session_notified") or 0) == 0 and int(anchor.get("notify_start") or 0) == 1:
                    self._enqueue_start_row(anchor, eff_room, title, skey, eff_start, now, summary,
                                            is_simulated=bool(info.get("is_simulated", False)))
                return

            # 新场次：关闭可能残留的上一场记录
            if prev_skey:
                self.db.close_session(prev_skey, now)

            suppress_reason = ""
            is_catchup = False
            if not anchor.get("notify_start", 1):
                suppress_reason = "该主播已单独关闭开播通知"
            elif is_first_tick and effective_last_alive > 0:
                # 程序启动首轮且存在上次运行存活时间：区分“停机期间新开始且仍在播”与“早已开播的旧场次”
                win_sec = float(self.cfg.get("catchup_window_minutes", 120)) * 60
                can_catchup = (
                    self.cfg.get("catchup_after_downtime", True)
                    and effective_last_alive > 0
                    and api_start > 0
                    and api_start >= effective_last_alive - 5
                    and (now - api_start) <= win_sec
                )
                if can_catchup:
                    is_catchup = True
                    logger.info("停机/重启期间新开播且仍在播：%s（开播于 %s），按规则补发开播通知", disp_name, fmt_ts(api_start))
                else:
                    suppress_reason = "启动时已开播的非停机新场次（或超出补发窗口），不补发历史通知"
            else:
                # 常规运行或程序已知未开播后的新开播：仅做防刷屏检查
                suppress_reason = self._check_renotify_suppress(anchor, prev_status, prev_streak, now)

            new_notified = 1 if suppress_reason else 0
            profile_fields.update({
                "live_status": 1,
                "title": title,
                "last_start_ts": eff_start,
                "session_key": skey,
                "session_first_seen": now,
                "session_notified": new_notified,
                "offline_streak": 0,
            })
            self.db.update_anchor(uid, profile_fields)
            self.db.open_session(skey, uid, eff_room, disp_name, title, eff_start, now)
            summary["state_changes"].append((uid, "start"))
            logger.info("检测到正式开播：%s (房间 %s，标题：%s)", disp_name, eff_room, title)

            if not suppress_reason:
                self._enqueue_start_row(anchor, eff_room, title, skey, eff_start, now, summary,
                                        is_simulated=bool(info.get("is_simulated", False)))
            else:
                logger.info("本场次不推送开播通知（%s）：%s", suppress_reason, disp_name)
            return

        # ls in (0, 2)：未开播或轮播，都不是正式直播
        was_live = (int(anchor.get("live_status")) == 1)
        if was_live or int(anchor.get("offline_streak") or 0) > 0:
            streak = int(anchor.get("offline_streak") or 0) + 1
            need = max(1, int(self.cfg.get("offline_confirm_count", 2)))
            if streak >= need:
                old_skey = anchor.get("session_key") or ""
                self.db.close_session(old_skey, now)
                profile_fields.update({"live_status": ls, "offline_streak": 0})
                self.db.update_anchor(uid, profile_fields)
                summary["state_changes"].append((uid, "offline"))
                logger.info("确认下播：%s（状态=%s，连续 %d 次非正式直播）", disp_name, STATUS_TEXT.get(ls), streak)
                if self.cfg.get("notify_offline", False) and old_skey:
                    inserted, _ = self.db.enqueue_notification({
                        "type": "offline",
                        "uid": uid,
                        "name": disp_name,
                        "session_key": old_skey,
                        "dedupe_key": f"offline:{old_skey}",
                        "title": f"{disp_name} 下播了",
                        "body": f"{anchor.get('title') or '本场直播已结束'}\n下播时间：{fmt_ts(now)}",
                        "url": f"https://live.bilibili.com/{eff_room}" if eff_room else "",
                        "icon": (anchor.get("face") or face) if self.cfg.get("bark_icon", True) else "",
                        "group_name": self._group_for(anchor),
                        "level": self.cfg.get("bark_level", "active"),
                        "sound": self.cfg.get("bark_sound", ""),
                        "is_simulated": bool(info.get("is_simulated", False)),
                        "max_attempts": int(self.cfg.get("push_max_attempts", 4)),
                        "expires_at": now + min(300, float(self.cfg.get("push_ttl_minutes", 15)) * 60),
                    })
                    if inserted:
                        summary["notified_enqueued"] += 1
            else:
                # 防抖窗口内保留直播中状态，避免接口短暂抖动误报下播/重开
                profile_fields.update({"offline_streak": streak})
                self.db.update_anchor(uid, profile_fields)
                logger.info("主播 %s 单次检测为%s（第 %d/%d 次），保留直播状态观察中", disp_name, STATUS_TEXT.get(ls), streak, need)
        else:
            profile_fields.update({"live_status": ls, "offline_streak": 0})
            self.db.update_anchor(uid, profile_fields)

    def _check_renotify_suppress(self, anchor: dict, prev_status: int, prev_streak: int, now: float) -> str:
        """防刷屏检查：非首次运行状态切换时，距上次成功开播推送过近则抑制重复提醒。"""
        uid = int(anchor["uid"])
        min_gap = float(self.cfg.get("min_renotify_minutes", 10)) * 60
        last_suc = self.db.last_start_success_ts(uid)
        if min_gap > 0 and last_suc and 0 <= (now - last_suc) < min_gap:
            return f"距上次开播推送不足 {int(min_gap // 60)} 分钟，防抖动刷屏抑制本次重复通知"
        return ""

    def _enqueue_start_row(self, anchor: dict, eff_room: int, title: str, skey: str,
                           eff_start: float, now: float, summary: dict | None = None, is_simulated: bool = False):
        uid = int(anchor["uid"])
        disp_name = anchor.get("custom_name") or anchor.get("name") or f"UID {uid}"
        body_lines = [title or "（无直播标题）"]
        if eff_start and eff_start > 946684800:
            body_lines.append(f"开播时间：{fmt_ts(eff_start)}")
        else:
            body_lines.append(f"检测时间：{fmt_ts(now)}")
        body = "\n".join(body_lines)
        inserted, _ = self.db.enqueue_notification({
            "created_at": now,
            "type": "start",
            "uid": uid,
            "name": disp_name,
            "session_key": skey,
            "dedupe_key": f"start:{skey}",
            "title": f"{disp_name} 开播啦！",
            "body": body,
            "url": f"https://live.bilibili.com/{eff_room}" if eff_room else "https://live.bilibili.com/",
            "icon": (anchor.get("face") or "") if self.cfg.get("bark_icon", True) else "",
            "group_name": self._group_for(anchor),
            "level": self.cfg.get("bark_level", "active"),
            "sound": self.cfg.get("bark_sound", ""),
            "is_simulated": bool(is_simulated),
            "max_attempts": int(self.cfg.get("push_max_attempts", 4)),
            "next_retry_at": now,
            "expires_at": now + float(self.cfg.get("push_ttl_minutes", 15)) * 60,
        })
        if inserted:
            if summary is not None:
                summary["notified_enqueued"] = summary.get("notified_enqueued", 0) + 1
            return True
        # 已存在对应通知记录（pending/retrying 或 success 或 failed），不重复入队
        return False

    def _enqueue_title_change(self, anchor: dict, room_id: int, title: str, skey: str, now: float):
        import hashlib
        uid = int(anchor["uid"])
        th = hashlib.md5(title.encode("utf-8")).hexdigest()[:10]
        inserted, _ = self.db.enqueue_notification({
            "type": "title",
            "uid": uid,
            "name": anchor.get("custom_name") or anchor.get("name"),
            "session_key": skey,
            "dedupe_key": f"title:{skey}:{th}",
            "title": f"{anchor.get('custom_name') or anchor.get('name')} 修改了直播标题",
            "body": f"新标题：{title}\n修改时间：{fmt_ts(now)}",
            "url": f"https://live.bilibili.com/{room_id}" if room_id else "",
            "icon": anchor.get("face") if self.cfg.get("bark_icon", True) else "",
            "group_name": self._group_for(anchor),
            "level": self.cfg.get("bark_level", "active"),
            "sound": self.cfg.get("bark_sound", ""),
            "is_simulated": False,
            "max_attempts": int(self.cfg.get("push_max_attempts", 4)),
            "expires_at": now + float(self.cfg.get("push_ttl_minutes", 15)) * 60,
        })
        if inserted:
            logger.info("标题变更通知已入队：%s", title)

    def _maybe_fault_alerts(self, now: float, fully_ok: bool = True):
        threshold = max(1, int(self.cfg.get("fault_threshold", 3)))
        remind_gap = float(self.cfg.get("fault_remind_interval_min", 60)) * 60
        if self.consecutive_errors >= threshold:
            if self.cfg.get("notify_fault", False):
                if (not self._fault_alert_active) or (now - self._last_fault_notify_ts >= remind_gap):
                    err = self.db.get_meta("last_api_error", "网络异常")
                    self.db.enqueue_notification({
                        "type": "fault",
                        "uid": 0,
                        "name": "系统",
                        "session_key": "",
                        "dedupe_key": f"fault:{int(now)}",
                        "title": "B站直播监控异常提醒",
                        "body": f"已连续 {self.consecutive_errors} 次检测失败。\n最近错误：{err}\n程序正在自动重试，恢复后将自动回到正常频率。",
                        "url": "",
                        "icon": "",
                        "group_name": self.cfg.get("bark_group", "B站直播"),
                        "level": "timeSensitive" if self.cfg.get("bark_level") != "passive" else "active",
                        "sound": self.cfg.get("bark_sound", ""),
                        "max_attempts": 3,
                        "expires_at": now + 600,
                    })
                    self._fault_alert_active = True
                    self._last_fault_notify_ts = now
                    self.db.set_meta("fault_alert_active", True)
                    self.db.set_meta("last_fault_notify_ts", now)
                    logger.warning("已发送故障提醒通知")
        elif fully_ok and self.consecutive_errors == 0:
            if self._fault_alert_active and self.cfg.get("notify_recovery", False):
                self.db.enqueue_notification({
                    "type": "recovery",
                    "uid": 0,
                    "name": "系统",
                    "session_key": "",
                    "dedupe_key": f"recovery:{int(now)}",
                    "title": "B站直播监控已恢复正常",
                    "body": f"接口访问已恢复，检测频率已恢复正常。\n恢复时间：{fmt_ts(now)}",
                    "url": "",
                    "icon": "",
                    "group_name": self.cfg.get("bark_group", "B站直播"),
                    "level": self.cfg.get("bark_level", "active"),
                    "sound": self.cfg.get("bark_sound", ""),
                    "max_attempts": 3,
                    "expires_at": now + 600,
                })
            if self._fault_alert_active:
                self._fault_alert_active = False
                self.db.set_meta("fault_alert_active", False)

    def _schedule_avatar_cache(self, face_url: str, uid: int):
        """提交头像缓存任务到固定上限线程池（2 线程）：同 UID 在途去重、已缓存跳过、失败记日志。"""
        if not self.avatar_dir or not face_url:
            return
        uid = int(uid)
        key = (uid, face_url)
        with self._avatar_pool_lock:
            if uid in self._avatar_inflight or time.time()-self._avatar_recent_done.get(key, 0) < 60:
                self._avatar_stats["dedup_skipped"] += 1
                return
            self._avatar_inflight.add(uid)
            self._avatar_stats["max_pending"] = max(self._avatar_stats["max_pending"], len(self._avatar_inflight))
            if self._avatar_pool is None:
                self._avatar_pool = concurrent.futures.ThreadPoolExecutor(
                    max_workers=2, thread_name_prefix="AvatarCache"
                )
            pool = self._avatar_pool
            self._avatar_stats["submitted"] += 1

        def _job():
            try:
                p = self.bili.cache_avatar(face_url, self.avatar_dir, uid)
                with self._avatar_pool_lock:
                    if p:
                        self._avatar_stats["succeeded"] += 1
                    else:
                        self._avatar_stats["failed"] += 1
                if p:
                    with self._avatar_pool_lock:
                        self._avatar_recent_done[key] = time.time()
                        while len(self._avatar_recent_done) > 512:
                            self._avatar_recent_done.popitem(last=False)
                else:
                    logger.debug("头像缓存未完成（下载失败或无效响应）uid=%s", uid)
            except Exception as e:
                with self._avatar_pool_lock:
                    self._avatar_stats["failed"] += 1
                logger.warning("头像缓存任务异常 uid=%s: %s", uid, e)
            finally:
                with self._avatar_pool_lock:
                    self._avatar_inflight.discard(uid)

        try:
            pool.submit(_job)
        except Exception as e:
            with self._avatar_pool_lock:
                self._avatar_inflight.discard(uid)
            logger.warning("头像缓存任务提交失败 uid=%s: %s", uid, e)


class PushWorker:
    """异步推送线程：独立线程发送与重试，任何推送耗时/失败都不阻塞监控检测。"""

    def __init__(self, db, cfg, secret_store, bark_client, tick_sec: float = 1.0):
        self.db = db
        self.cfg = cfg
        self.secrets = secret_store
        self.bark = bark_client
        self.tick_sec = tick_sec
        self.stop_event = threading.Event()
        self._thread = None
        self._perf_lock = threading.Lock()
        self._perf = {
            "processed_total": 0, "success_total": 0, "partial_total": 0, "failed_total": 0,
            "retry_total": 0, "last_batch_size": 0, "last_batch_ms": 0.0, "max_batch_ms": 0.0,
        }

    def get_stats(self) -> dict:
        with self._perf_lock:
            d = dict(self._perf)
        d["success_rate"] = round(d["success_total"] / d["processed_total"], 4) if d["processed_total"] else 1.0
        return d

    def _p_inc(self, key: str, n: int = 1):
        with self._perf_lock:
            self._perf[key] = self._perf.get(key, 0) + n

    def start(self):
        self.stop_event.clear()
        self._thread = threading.Thread(target=self._run, name="PushWorker", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 6.0):
        self.stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=timeout)

    def _run(self):
        logger.info("推送工作线程已启动")
        while not self.stop_event.is_set():
            try:
                self.process_once()
            except Exception as e:
                logger.exception("推送工作循环异常: %s", e)
            self.stop_event.wait(self.tick_sec)
        logger.info("推送工作线程已退出")

    def process_once(self, now: float | None = None) -> int:
        t0 = time.monotonic()
        now = float(now if now is not None else time.time())
        due = self.db.get_due_notifications(now, limit=8)
        handled = 0
        for n in due:
            self._process_one(n, now)
            handled += 1
        if handled:
            ms = round((time.monotonic() - t0) * 1000.0, 2)
            with self._perf_lock:
                self._perf["last_batch_size"] = handled
                self._perf["last_batch_ms"] = ms
                if ms > self._perf["max_batch_ms"]:
                    self._perf["max_batch_ms"] = ms
        return handled

    def _process_one(self, n: dict, now: float):
        nid = n["id"]
        self._p_inc("processed_total")
        if n.get("expires_at") and now > float(n["expires_at"]):
            reason = (n.get("last_error") or "")
            msg = (reason + "；" if reason else "") + "已超过推送有效期，停止自动重试（可在推送记录中手动重新发送）"
            self.db.update_notification(nid, {"status": "failed", "last_error": msg})
            self._p_inc("failed_total")
            logger.warning("推送通知 #%s 已过期停止重试", nid)
            return

        keys = self.secrets.get_keys()
        if not keys:
            self.db.update_notification(nid, {
                "status": "pending", "next_retry_at": now + 10,
                "last_error": "未配置 Bark 设备密钥，请先在程序设置中填写",
            })
            return

        attempts = int(n.get("attempts") or 0) + 1
        if attempts > 1 or n.get("status") == "retrying":
            self._p_inc("retry_total")
        # 先记录尝试次数，防止进程崩溃后丢失重试计数
        self.db.update_notification(nid, {"status": "retrying", "attempts": attempts})

        payload = {
            "title": n["title"],
            "body": n["body"],
            "url": n["url"],
            "icon": n["icon"],
            "group_name": n["group_name"],
            "level": n["level"] or self.cfg.get("bark_level", "active"),
            "sound": n["sound"],
            "is_archive": self.cfg.get("bark_is_archive", True),
            "bark_id": n["session_key"] or "",  # 同场次重试共用 id 防 iPhone 重复提醒
        }
        res = self.bark.send_to_many(self.cfg.get("bark_server"), keys, payload)
        server = self.cfg.get("bark_server")

        if res.get("ok"):
            detail = f"成功（{res.get('success_count', len(keys))}/{len(keys)} 设备）"
            self.db.update_notification(nid, {
                "status": "success", "response_code": 200, "last_error": "", "detail": detail,
            })
            self.db.set_meta("last_bark_result", {
                "ts": now, "ok": True, "text": f"{n['title']} · 成功",
            })
            logger.info("Bark 推送成功 [类型=%s, 第%d次尝试]: %s", n["type"], attempts, n["title"])
            self._p_inc("success_total")
            if n["type"] == "start" and n.get("session_key"):
                self.db.mark_session_notified(n["session_key"])
            return

        results = res.get("results", [])
        ok_count = res.get("success_count", 0)
        err_parts = []
        for r in results:
            if not r.get("ok"):
                err_parts.append(f"设备#{r.get('device_index')}:{r.get('message', '失败')}")
        err_summary = "；".join(err_parts)[:300] or res.get("message", "推送失败")

        if res.get("partial") and ok_count > 0:
            # 至少一台设备成功：视为本场已送达（手动重发时 Bark id 也会折叠）
            self.db.update_notification(nid, {
                "status": "partial", "response_code": results[0].get("code", 200) if results else 0,
                "last_error": "部分设备失败：" + err_summary,
                "detail": f"部分成功（{ok_count}/{len(keys)} 设备）",
            })
            self.db.set_meta("last_bark_result", {"ts": now, "ok": True, "text": f"{n['title']} · 部分成功"})
            self._p_inc("partial_total")
            logger.warning("Bark 部分推送成功 [%s]: %s", n["title"], err_summary)
            if n["type"] == "start" and n.get("session_key"):
                self.db.mark_session_notified(n["session_key"])
            return

        max_attempts = int(n.get("max_attempts") or self.cfg.get("push_max_attempts", 4))
        if attempts < max_attempts and (not n.get("expires_at") or now < float(n["expires_at"])):
            base = float(self.cfg.get("push_backoff_base_sec", 8))
            delay = base * (2 ** min(attempts - 1, 6)) + random.uniform(0, min(base, 5))
            next_at = min(float(n["expires_at"]), now + delay) if n.get("expires_at") else now + delay
            self.db.update_notification(nid, {
                "status": "retrying", "next_retry_at": next_at, "last_error": err_summary,
                "response_code": int(results[0].get("code", -1)) if results else -1,
                "detail": f"第 {attempts}/{max_attempts} 次失败，将于 {int(max(1, delay))} 秒后重试",
            })
            self.db.set_meta("last_bark_result", {"ts": now, "ok": False, "text": f"{n['title']} · 重试中({attempts})"})
            logger.warning("Bark 推送失败（第 %d/%d 次），%.1f 秒后重试：%s", attempts, max_attempts, delay, err_summary)
        else:
            self.db.update_notification(nid, {
                "status": "failed", "last_error": err_summary,
                "response_code": int(results[0].get("code", -1)) if results else -1,
                "detail": f"已尝试 {attempts} 次仍未成功",
            })
            self.db.set_meta("last_bark_result", {"ts": now, "ok": False, "text": f"{n['title']} · 推送失败"})
            self._p_inc("failed_total")
            logger.error("Bark 推送最终失败（共 %d 次）：%s -> %s", attempts, n["title"], err_summary)
