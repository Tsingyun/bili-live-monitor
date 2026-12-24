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
import logging
import random
import threading
import time
import uuid

from .db import fmt_ts
from .bili import BiliApiError

logger = logging.getLogger(__name__)

STATUS_TEXT = {-1: "未知", 0: "未开播", 1: "直播中", 2: "轮播中"}


def make_session_key(uid: int, api_start: float, now: float) -> str:
    if api_start and api_start > 946684800:
        return f"{int(uid)}_{int(round(api_start))}"
    return f"{int(uid)}_t{int(now // 300)}"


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

    # ---------------- 生命周期 ----------------
    def start_background(self):
        """启动监控循环线程与看门狗（自恢复）线程。"""
        self.stop_event.clear()
        # 立即刷新内存与持久化心跳，避免停机较久后重启时读到上一轮旧心跳导致首屏误报异常
        now_ts = time.time()
        self.heartbeat_ts = now_ts
        self.db.set_meta("engine_heartbeat_ts", now_ts)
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
        # 记录本次存活结束时间，用于下次启动判断停机窗口
        now = time.time()
        self.db.set_meta("last_alive_ts", now)
        self.db.set_meta("last_clean_shutdown_ts", now)
        logger.info("监控引擎已停止")

    def _loop_main(self):
        logger.info("监控循环线程运行中")
        while not self.stop_event.is_set():
            try:
                interval = self.get_effective_interval()
                now = time.time()
                if now >= self.next_check_ts:
                    self.tick()
                else:
                    # 最多小睡 2 秒以便及时响应手动检测与停机；休眠唤醒后 wait 立即返回并触发循环检测
                    self.stop_event.wait(min(2.0, max(0.05, self.next_check_ts - now)))
            except Exception as e:
                logger.exception("监控循环未捕获异常（已兜底，继续运行）: %s", e)
                self.stop_event.wait(3.0)
        logger.info("监控循环线程已退出")

    def _supervisor_loop(self):
        """监控循环健康守护：若循环线程意外死亡则重启，限制每小时最多重启 12 次避免无限崩溃循环。"""
        while not self.stop_event.wait(10.0):
            try:
                now = time.time()
                self.heartbeat_ts = now if not self._loop_thread.is_alive() else self.heartbeat_ts
                # 写存活时间用于停机补发（每 15 秒一次轻量写入，非高频）
                if now - self._last_meta_alive_write >= 15:
                    self.db.set_meta("last_alive_ts", now)
                    self.db.set_meta("engine_heartbeat_ts", now)
                    self._last_meta_alive_write = now
                alive = self._loop_thread and self._loop_thread.is_alive()
                if not alive:
                    self._restart_times = [t for t in self._restart_times if now - t < 3600]
                    if len(self._restart_times) >= 12:
                        logger.error("监控循环一小时内重启超过 12 次，停止自动重启，标记严重异常")
                        self.db.set_meta("engine_fatal", "监控循环频繁异常退出，已停止自动重启")
                        return
                    logger.error("检测到监控循环线程退出，正在自动重启监控线程")
                    self._restart_times.append(now)
                    self._loop_thread = threading.Thread(target=self._loop_main, name="MonitorLoop", daemon=True)
                    self._loop_thread.start()
            except Exception as e:
                logger.exception("看门狗异常: %s", e)

    # ---------------- 状态查询 ----------------
    def get_effective_interval(self) -> float:
        base = float(self.cfg.get("interval_sec", 30))
        if self.consecutive_errors <= 0:
            return base
        backoff = min(float(self.cfg.get("max_backoff_sec", 300)), base * (2 ** min(self.consecutive_errors - 1, 6)))
        # 指数退避 + 随机抖动(0~20%)，网络恢复后立即恢复 base
        return backoff * (1 + random.uniform(0, 0.2))

    def is_stuck(self) -> bool:
        if self.last_tick_started and not self._check_lock.locked():
            return False
        return False

    def get_overview(self) -> dict:
        now = time.time()
        anchors = self.db.list_anchors()
        enabled = [a for a in anchors if a["enabled"]]
        live = [a for a in enabled if a["live_status"] == 1]
        round_play = [a for a in enabled if a["live_status"] == 2]
        last_success = float(self.db.get_meta("last_success_check_ts", 0) or 0)
        heartbeat = float(self.db.get_meta("engine_heartbeat_ts", self.heartbeat_ts) or self.heartbeat_ts)

        fatal = self.db.get_meta("engine_fatal", "")
        interval = float(self.cfg.get("interval_sec", 30))
        if self.paused:
            health, label = "paused", "已暂停监控"
        elif fatal or (now - heartbeat > max(120, 3 * interval)) or self.consecutive_errors >= max(
            int(self.cfg.get("fault_threshold", 3)) * 2, 6
        ) or (last_success and now - last_success > max(900, interval * 15) and enabled):
            health, label = "critical", ("监控持续异常" if not fatal else "监控线程异常停止")
        elif self.consecutive_errors > 0 or self.last_failed_uids:
            health, label = "warning", ("接口限流/风控" if self.last_rate_limited else "网络异常或部分查询失败，自动重试中")
        else:
            health, label = "ok", "监控正常"

        last_bark = self.db.get_meta("last_bark_result", None) or {}
        api_health = "正常" if (self.consecutive_errors == 0 and not self.last_failed_uids) else (
            f"异常：{self.db.get_meta('last_api_error', '') or '部分请求失败'}"
        )
        if self.paused:
            api_health = "已暂停检测"
        all_notif = self.db.list_notifications(limit=1000)
        failed_cnt = sum(1 for n in all_notif if n["status"] in ("failed", "partial"))
        pending_cnt = sum(1 for n in all_notif if n["status"] in ("pending", "retrying"))

        return {
            "health": health,
            "health_label": label,
            "paused": self.paused,
            "anchor_count": len(enabled),
            "total_anchor_count": len(anchors),
            "live_count": len(live),
            "round_count": len(round_play),
            "live_names": [a["custom_name"] or a["name"] for a in live],
            "last_check_ts": float(self.db.get_meta("last_check_ts", 0) or 0),
            "last_success_check": last_success,
            "next_check_ts": self.next_check_ts,
            "uptime_sec": max(0.0, now - self.process_started_at),
            "api_health": api_health,
            "api_latency_ms": getattr(self.bili, "last_latency_ms", 0),
            "last_bark": last_bark,
            "consecutive_errors": self.consecutive_errors,
            "last_api_error": self.db.get_meta("last_api_error", ""),
            "config_warning": self.cfg.last_error,
            "bark_configured": bool(self.secrets.get_keys()),
            "failed_push_count": failed_cnt,
            "pending_push_count": pending_cnt,
            "interval_sec": self.cfg.get("interval_sec", 30),
            "heartbeat_ts": heartbeat,
            "engine_fatal": fatal or "",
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
            "url": "https://live.bilibili.com/25788785",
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
        """执行一轮检测。simulated_results 仅供测试注入 (results_map, failed_map)，生产传 None。"""
        if not self._check_lock.acquire(blocking=False):
            logger.info("上一轮检测仍在执行，跳过重叠周期")
            return {"skipped": True}
        self.last_tick_started = time.time()
        try:
            now = float(now if now is not None else time.time())
            self.heartbeat_ts = now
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
                self.db.set_meta("heartbeat_ts", now)
                self.next_check_ts = now + db_interval
                self._prev_tick_finished_wall = now
                return {"paused": True}

            anchors = self.db.list_anchors(enabled_only=True)
            uids = [int(a["uid"]) for a in anchors]
            results, failed = ({}, {})
            top_error = None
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

            self.db.set_meta("last_check_ts", now)
            summary = {"checked": len(results), "failed": len(failed), "notified_enqueued": 0, "state_changes": []}

            if uids and not results and failed:
                # 全部失败：保留所有主播最后已知状态！绝不标记为下播
                self.consecutive_errors += 1
                self.last_failed_uids = failed
                self.last_rate_limited = any("限流" in str(v) or "412" in str(v) or "429" in str(v) for v in failed.values())
                err_str = next(iter(failed.values()), "网络异常")
                self.db.set_meta("last_api_error", err_str)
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
            self.db.set_meta("last_success_check_ts", now)
            self.db.set_meta("last_api_error", "; ".join(sorted(set(str(v) for v in failed.values()))) if failed else "")
            self.next_check_ts = now + db_interval
            self.db.set_meta("engine_heartbeat_ts", now)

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

        finally:
            self.last_tick_started = 0.0
            self._check_lock.release()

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
            eff_start = api_start or float(anchor.get("last_start_ts") or 0)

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
        if not self.avatar_dir:
            return
        def _run():
            try:
                self.bili.cache_avatar(face_url, self.avatar_dir, uid)
            except Exception:
                pass
        threading.Thread(target=_run, daemon=True, name="AvatarCache").start()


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
        now = float(now if now is not None else time.time())
        due = self.db.get_due_notifications(now, limit=8)
        handled = 0
        for n in due:
            self._process_one(n, now)
            handled += 1
        return handled

    def _process_one(self, n: dict, now: float):
        nid = n["id"]
        if n.get("expires_at") and now > float(n["expires_at"]):
            reason = (n.get("last_error") or "")
            msg = (reason + "；" if reason else "") + "已超过推送有效期，停止自动重试（可在推送记录中手动重新发送）"
            self.db.update_notification(nid, {"status": "failed", "last_error": msg})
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
            if n["type"] == "start" and n.get("session_key"):
                a = self.db.get_anchor(int(n["uid"]))
                if a and a.get("session_key") == n["session_key"]:
                    self.db.update_anchor(int(n["uid"]), {"session_notified": 1, "session_notified_at": time.time()})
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
            logger.warning("Bark 部分推送成功 [%s]: %s", n["title"], err_summary)
            if n["type"] == "start" and n.get("session_key"):
                self.db.update_anchor(int(n["uid"]), {"session_notified": 1, "session_notified_at": time.time()})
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
            logger.error("Bark 推送最终失败（共 %d 次）：%s -> %s", attempts, n["title"], err_summary)
