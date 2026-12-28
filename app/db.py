"""SQLite 持久化层：主播状态、直播场次历史、推送记录、运行元数据。
开启 WAL，单连接配合 RLock，保证多线程（监控/推送/IPC/GUI）安全且写入原子。"""
import csv
import json
import logging
import os
import sqlite3
import threading
import time
from contextlib import contextmanager

logger = logging.getLogger(__name__)

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS anchors (
    uid INTEGER PRIMARY KEY,
    room_id INTEGER NOT NULL DEFAULT 0,
    short_id INTEGER NOT NULL DEFAULT 0,
    name TEXT NOT NULL DEFAULT '',
    custom_name TEXT NOT NULL DEFAULT '',
    face TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    notify_start INTEGER NOT NULL DEFAULT 1,
    position INTEGER NOT NULL DEFAULT 0,
    live_status INTEGER NOT NULL DEFAULT -1,
    title TEXT NOT NULL DEFAULT '',
    last_start_ts REAL NOT NULL DEFAULT 0,
    session_key TEXT NOT NULL DEFAULT '',
    session_first_seen REAL NOT NULL DEFAULT 0,
    session_notified INTEGER NOT NULL DEFAULT 0,
    session_notified_at REAL NOT NULL DEFAULT 0,
    offline_streak INTEGER NOT NULL DEFAULT 0,
    last_checked_ts REAL NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid INTEGER NOT NULL,
    session_key TEXT NOT NULL UNIQUE,
    room_id INTEGER NOT NULL DEFAULT 0,
    name TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    api_start_ts REAL NOT NULL DEFAULT 0,
    first_detected_ts REAL NOT NULL,
    last_seen_live_ts REAL NOT NULL,
    end_detected_ts REAL,
    duration_sec REAL,
    duration_basis TEXT NOT NULL DEFAULT 'api',
    notified INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_sessions_uid ON sessions(uid, first_detected_ts DESC);
CREATE INDEX IF NOT EXISTS ix_sessions_first ON sessions(first_detected_ts DESC);
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    uid INTEGER NOT NULL DEFAULT 0,
    name TEXT NOT NULL DEFAULT '',
    type TEXT NOT NULL,
    session_key TEXT NOT NULL DEFAULT '',
    dedupe_key TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    url TEXT NOT NULL DEFAULT '',
    icon TEXT NOT NULL DEFAULT '',
    group_name TEXT NOT NULL DEFAULT '',
    level TEXT NOT NULL DEFAULT 'active',
    sound TEXT NOT NULL DEFAULT '',
    is_simulated INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 4,
    next_retry_at REAL NOT NULL DEFAULT 0,
    expires_at REAL NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    response_code INTEGER NOT NULL DEFAULT 0,
    detail TEXT NOT NULL DEFAULT '',
    manual_resends INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_notif_status_retry ON notifications(status, next_retry_at);
CREATE INDEX IF NOT EXISTS ix_notif_created ON notifications(created_at DESC);
CREATE INDEX IF NOT EXISTS ix_notif_uid_type_status ON notifications(uid, type, status, id DESC);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


def _row_to_dict(row):
    return dict(row) if row is not None else None


class SessionPages:
    """保留表格的全局行号，只按需读取最近访问的 64 行。"""
    def __init__(self, db, uid, date_str):
        self.db, self.uid, self.date_str = db, uid, date_str
        sql, args = db.session_query(uid, date_str)
        with db._lock_ctx():
            self.total = db._conn.execute("SELECT COUNT(*) " + sql, args).fetchone()[0]
        self.offset = -1
        self.chunk = []

    def __len__(self):
        return self.total

    def __getitem__(self, index):
        if not 0 <= index < self.total:
            raise IndexError(index)
        offset = index // 64 * 64
        if self.offset != offset:
            self.chunk = self.db.list_sessions(self.uid, self.date_str, 64, offset)
            self.offset = offset
        return self.chunk[index - offset]


class Database:
    def __init__(self, db_path: str):
        os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
        self.path = db_path
        self._lock = threading.RLock()
        self._tx_depth = 0
        self._db_stats = {
            "commit_count": 0, "commit_total_ms": 0.0, "commit_max_ms": 0.0,
            "tx_count": 0, "rollback_count": 0,
            "lock_acquire_count": 0, "lock_wait_total_ms": 0.0, "lock_wait_max_ms": 0.0,
            "lock_wait_over_50ms": 0,
        }
        self._conn = sqlite3.connect(db_path, check_same_thread=False, timeout=30)
        self._conn.row_factory = sqlite3.Row
        with self._lock_ctx():
            self._conn.executescript(SCHEMA)
            self._conn.execute("PRAGMA wal_autocheckpoint=1000")
            self._commit()

    def close(self):
        with self._lock_ctx():
            try:
                self._commit()
                self._conn.close()
            except Exception:
                pass

    # ---------------- 锁 / 事务 / 性能统计 ----------------
    @contextmanager
    def _lock_ctx(self):
        t0 = time.monotonic()
        self._lock.acquire()
        wait_ms = (time.monotonic() - t0) * 1000.0
        st = self._db_stats
        try:
            st["lock_acquire_count"] += 1
            st["lock_wait_total_ms"] += wait_ms
            if wait_ms > st["lock_wait_max_ms"]:
                st["lock_wait_max_ms"] = round(wait_ms, 3)
            if wait_ms > 50.0:
                st["lock_wait_over_50ms"] += 1
            yield
        finally:
            self._lock.release()

    def _commit(self):
        """统一提交入口：嵌套在 transaction() 内时延迟到最外层一次提交，保证事务原子性。"""
        if self._tx_depth > 0:
            return
        t0 = time.monotonic()
        self._conn.commit()
        ms = (time.monotonic() - t0) * 1000.0
        st = self._db_stats
        st["commit_count"] += 1
        st["commit_total_ms"] += ms
        if ms > st["commit_max_ms"]:
            st["commit_max_ms"] = round(ms, 3)

    @contextmanager
    def transaction(self):
        """事务上下文：持有 RLock 期间内层所有数据库方法自动合并为单个原子事务。
        正常退出仅 commit 一次；抛出异常则 rollback 全部内层写入，避免半批次状态落库。"""
        with self._lock_ctx():
            outer = (self._tx_depth == 0)
            self._tx_depth += 1
            if outer:
                self._db_stats["tx_count"] += 1
            try:
                yield self
            except Exception:
                self._tx_depth -= 1
                if outer:
                    try:
                        self._conn.rollback()
                    finally:
                        self._db_stats["rollback_count"] += 1
                raise
            else:
                self._tx_depth -= 1
                if outer:
                    self._commit()

    def get_db_stats(self) -> dict:
        with self._lock:
            st = dict(self._db_stats)
        st["commit_avg_ms"] = round(st["commit_total_ms"] / st["commit_count"], 3) if st["commit_count"] else 0.0
        st["lock_wait_avg_ms"] = round(st["lock_wait_total_ms"] / st["lock_acquire_count"], 4) if st["lock_acquire_count"] else 0.0
        st["in_transaction"] = self._tx_depth > 0
        return st

    def wal_checkpoint_passive(self) -> tuple:
        """非阻塞被动检查点（不等待读者/写者，不锁主业务）。"""
        with self._lock_ctx():
            try:
                row = self._conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
                return tuple(row) if row is not None else ()
            except Exception as e:
                logger.debug("WAL passive checkpoint 跳过: %s", e)
                return ()

    # ---------------- 批量 meta / 状态统计 ----------------
    def get_metas(self, keys) -> dict:
        keys = [str(k) for k in keys]
        if not keys:
            return {}
        qs = ",".join("?" for _ in keys)
        with self._lock_ctx():
            rows = self._conn.execute(f"SELECT key, value FROM meta WHERE key IN ({qs})", keys).fetchall()
        out = {}
        for r in rows:
            try:
                out[r["key"]] = json.loads(r["value"])
            except Exception:
                out[r["key"]] = r["value"]
        return out

    def set_metas(self, mapping: dict):
        if not mapping:
            return
        with self._lock_ctx():
            for k, v in mapping.items():
                txt = json.dumps(v, ensure_ascii=False)
                self._conn.execute(
                    "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (str(k), txt),
                )
            self._commit()

    def count_notification_status(self) -> dict:
        """按状态聚合统计失败/待推送数量，避免每次概览拉取上千条完整通知正文到 Python。"""
        out = {"pending": 0, "retrying": 0, "failed": 0, "partial": 0}
        with self._lock_ctx():
            rows = self._conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM notifications "
                "WHERE status IN ('pending','retrying','failed','partial') GROUP BY status"
            ).fetchall()
        for r in rows:
            out[r["status"]] = int(r["cnt"])
        return out

    # ---------------- meta ----------------
    def get_meta(self, key: str, default=None):
        with self._lock_ctx():
            row = self._conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            if not row:
                return default
            try:
                return json.loads(row["value"])
            except Exception:
                return row["value"]

    def set_meta(self, key: str, value):
        txt = json.dumps(value, ensure_ascii=False)
        with self._lock_ctx():
            self._conn.execute(
                "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, txt),
            )
            self._commit()

    # ---------------- anchors ----------------
    def list_anchors(self, enabled_only: bool = False) -> list[dict]:
        sql = "SELECT * FROM anchors"
        if enabled_only:
            sql += " WHERE enabled=1"
        sql += " ORDER BY position ASC, created_at ASC"
        with self._lock_ctx():
            return [dict(r) for r in self._conn.execute(sql).fetchall()]

    def get_anchor(self, uid: int) -> dict | None:
        with self._lock_ctx():
            return _row_to_dict(self._conn.execute("SELECT * FROM anchors WHERE uid=?", (uid,)).fetchone())

    def add_anchor(self, info: dict, notify_start: bool = True) -> tuple[bool, str]:
        uid = int(info["uid"])
        now = time.time()
        with self._lock_ctx():
            exists = self._conn.execute("SELECT uid FROM anchors WHERE uid=?", (uid,)).fetchone()
            if exists:
                return False, f"主播已在监控列表中（UID {uid}）"
            maxpos = self._conn.execute("SELECT COALESCE(MAX(position), -1) FROM anchors").fetchone()[0]
            self._conn.execute(
                """INSERT INTO anchors(uid, room_id, short_id, name, face, enabled, notify_start, position,
                   live_status, title, created_at, updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    uid,
                    int(info.get("room_id") or 0),
                    int(info.get("short_id") or 0),
                    info.get("name") or info.get("uname") or "",
                    info.get("face") or "",
                    1,
                    1 if notify_start else 0,
                    maxpos + 1,
                    int(info.get("live_status") if info.get("live_status") is not None else -1),
                    info.get("title") or "",
                    now,
                    now,
                ),
            )
            self._commit()
        return True, f"已添加主播 {info.get('name') or uid}"

    def update_anchor(self, uid: int, fields: dict):
        if not fields:
            return
        fields = dict(fields)
        fields["updated_at"] = time.time()
        cols = ", ".join(f"{k}=?" for k in fields)
        vals = list(fields.values()) + [int(uid)]
        with self._lock_ctx():
            self._conn.execute(f"UPDATE anchors SET {cols} WHERE uid=?", vals)
            self._commit()

    def update_anchors_batch(self, updates: dict) -> int:
        """批量更新主播字段：整个映射在一个事务内完成，仅提交一次。键为 uid，值为字段字典。"""
        items = [(int(k), dict(v)) for k, v in (updates or {}).items() if v]
        if not items:
            return 0
        now = time.time()
        with self.transaction():
            for uid, fields in items:
                fields["updated_at"] = now
                cols = ", ".join(f"{k}=?" for k in fields)
                vals = list(fields.values()) + [uid]
                self._conn.execute(f"UPDATE anchors SET {cols} WHERE uid=?", vals)
        return len(items)

    def delete_anchor(self, uid: int):
        with self._lock_ctx():
            self._conn.execute("DELETE FROM anchors WHERE uid=?", (int(uid),))
            self._commit()

    def move_anchor(self, uid: int, direction: int) -> bool:
        """direction: -1 上移, +1 下移"""
        with self._lock_ctx():
            rows = [r["uid"] for r in self._conn.execute("SELECT uid FROM anchors ORDER BY position ASC, created_at ASC").fetchall()]
            if uid not in rows:
                return False
            idx = rows.index(uid)
            new_idx = idx + direction
            if new_idx < 0 or new_idx >= len(rows):
                return False
            rows[idx], rows[new_idx] = rows[new_idx], rows[idx]
            for i, u in enumerate(rows):
                self._conn.execute("UPDATE anchors SET position=? WHERE uid=?", (i, u))
            self._commit()
            return True

    # ---------------- sessions ----------------
    def open_session(self, session_key: str, uid: int, room_id: int, name: str, title: str,
                     api_start_ts: float, detected_ts: float):
        with self._lock_ctx():
            self._conn.execute(
                """INSERT OR IGNORE INTO sessions(session_key, uid, room_id, name, title, api_start_ts,
                   first_detected_ts, last_seen_live_ts, created_at) VALUES(?,?,?,?,?,?,?,?,?)""",
                (session_key, uid, room_id, name, title, api_start_ts or 0, detected_ts, detected_ts, detected_ts),
            )
            self._commit()

    def fill_session_start(self, key, ts):
        with self._lock_ctx():
            self._conn.execute("UPDATE sessions SET api_start_ts=?, duration_basis='api' "
                               "WHERE session_key=? AND end_detected_ts IS NULL", (ts, key))
            self._commit()

    def touch_session(self, session_key: str, seen_ts: float, title: str | None = None, name: str | None = None):
        with self._lock_ctx():
            if title is not None and name is not None:
                self._conn.execute(
                    "UPDATE sessions SET last_seen_live_ts=?, title=?, name=? WHERE session_key=? AND end_detected_ts IS NULL",
                    (seen_ts, title, name, session_key),
                )
            else:
                self._conn.execute(
                    "UPDATE sessions SET last_seen_live_ts=? WHERE session_key=? AND end_detected_ts IS NULL",
                    (seen_ts, session_key),
                )
            self._commit()

    def close_session(self, session_key: str, end_ts: float):
        if not session_key:
            return
        with self._lock_ctx():
            row = self._conn.execute("SELECT * FROM sessions WHERE session_key=?", (session_key,)).fetchone()
            if row and row["end_detected_ts"] is None:
                # 直播时长优先依据接口提供的开播时间计算到程序确认下播的时刻；同时保留检测时长依据
                if row["api_start_ts"] and row["api_start_ts"] > 946684800:
                    dur = max(0.0, end_ts - row["api_start_ts"])
                    basis = "api"
                else:
                    dur = max(0.0, end_ts - row["first_detected_ts"])
                    basis = "detected"
                self._conn.execute(
                    "UPDATE sessions SET end_detected_ts=?, duration_sec=?, duration_basis=? WHERE session_key=?",
                    (end_ts, dur, basis, session_key),
                )
            elif row and row["duration_sec"] is None:
                pass
            self._commit()

    def mark_session_notified(self, session_key: str):
        if not session_key:
            return
        with self._lock_ctx():
            self._conn.execute("UPDATE anchors SET session_notified=1, session_notified_at=? "
                               "WHERE session_key=? AND live_status=1", (time.time(), session_key))
            self._conn.execute("UPDATE sessions SET notified=1 WHERE session_key=?", (session_key,))
            self._commit()

    def close_dangling_sessions(self, now: float):
        """进程异常退出后重启时，把上次遗留未关闭的场次按最后检测到的时间封口（不伪造时长）。"""
        with self._lock_ctx():
            rows = self._conn.execute(
                "SELECT session_key, last_seen_live_ts FROM sessions WHERE end_detected_ts IS NULL"
            ).fetchall()
            for r in rows:
                end = r["last_seen_live_ts"]
                srow = self._conn.execute("SELECT * FROM sessions WHERE session_key=?", (r["session_key"],)).fetchone()
                api_s = srow["api_start_ts"]
                dur = max(0.0, (end - api_s) if api_s and api_s > 946684800 else (end - srow["first_detected_ts"]))
                basis = "api" if api_s and api_s > 946684800 else "detected"
                self._conn.execute(
                    "UPDATE sessions SET end_detected_ts=?, duration_sec=?, duration_basis=? WHERE session_key=?",
                    (end, dur, basis, r["session_key"]),
                )
            self._commit()

    def session_pages(self, uid=None, date_str=None):
        return SessionPages(self, uid, date_str)

    @staticmethod
    def session_query(uid, date_str):
        sql = "FROM sessions WHERE 1=1"
        args = []
        if uid:
            sql += " AND uid=?"
            args.append(int(uid))
        if date_str:
            # date_str = YYYY-MM-DD，按节目被检测到的日期过滤
            try:
                t0 = time.mktime(time.strptime(date_str, "%Y-%m-%d"))
                t1 = t0 + 86400
                sql += " AND first_detected_ts >= ? AND first_detected_ts < ?"
                args.extend([t0, t1])
            except ValueError:
                raise ValueError("请输入有效日期，例如 2026-12-28") from None
        return sql, args

    def list_sessions(self, uid=None, date_str=None, limit=2000, offset=0):
        sql, args = self.session_query(uid, date_str)
        sql = "SELECT * " + sql + " ORDER BY first_detected_ts DESC, id DESC LIMIT ? OFFSET ?"
        args.extend((limit, offset))
        with self._lock_ctx():
            return [dict(r) for r in self._conn.execute(sql, args).fetchall()]

    def export_sessions_csv(self, dest_path: str, uid: int | None = None, date_str: str | None = None) -> int:
        sql, args = self.session_query(uid, date_str)
        sql = "SELECT * " + sql + " ORDER BY first_detected_ts DESC, id DESC"
        count = 0
        headers = [
            "主播昵称", "UID", "直播间号", "直播标题", "状态",
            "接口实际开播时间", "程序首次检测开播时间", "程序确认下播时间",
            "最后检测到在播时间", "直播时长(秒)", "时长依据", "开播通知已发送",
        ]
        from contextlib import closing
        with closing(sqlite3.connect(self.path)) as reader, open(dest_path, "w", encoding="utf-8-sig", newline="") as f:
            reader.row_factory = sqlite3.Row
            rows = reader.execute(sql, args)
            w = csv.writer(f)
            w.writerow(headers)
            for r in rows:
                count += 1
                w.writerow([
                    r["name"], r["uid"], r["room_id"], r["title"],
                    "直播中" if r["end_detected_ts"] is None else "已下播",
                    fmt_ts(r["api_start_ts"]), fmt_ts(r["first_detected_ts"]),
                    fmt_ts(r["end_detected_ts"]), fmt_ts(r["last_seen_live_ts"]),
                    round(r["duration_sec"], 1) if r["duration_sec"] is not None else "",
                    "接口开播时间" if r["duration_basis"] == "api" else "程序检测时间",
                    "是" if r["notified"] else "否",
                ])
        return count

    # ---------------- notifications ----------------
    def enqueue_notification(self, n: dict) -> tuple[bool, int | None]:
        """利用 dedupe_key UNIQUE 原子去重；已存在返回 (False, 已存在id)。"""
        now = float(n.get("created_at") or time.time())
        n = dict(n)
        dedupe = n.get("dedupe_key") or f"manual:{now}:{n.get('uid',0)}:{n.get('title','')}"
        with self._lock_ctx():
            existing = self._conn.execute(
                "SELECT id, status FROM notifications WHERE dedupe_key=?", (dedupe,)
            ).fetchone()
            if existing:
                return False, existing["id"]
            cur = self._conn.execute(
                """INSERT INTO notifications(created_at, updated_at, uid, name, type, session_key, dedupe_key,
                   title, body, url, icon, group_name, level, sound, is_simulated, status, attempts, max_attempts,
                   next_retry_at, expires_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    now, now, int(n.get("uid") or 0), n.get("name") or "", n.get("type") or "test",
                    n.get("session_key") or "", dedupe, n.get("title") or "", n.get("body") or "",
                    n.get("url") or "", n.get("icon") or "", n.get("group_name") or "",
                    n.get("level") or "active", n.get("sound") or "", 1 if n.get("is_simulated") else 0,
                    n.get("status") or "pending", 0, int(n.get("max_attempts") or 4),
                    float(n.get("next_retry_at") or now), float(n.get("expires_at") or (now + 900)),
                ),
            )
            self._commit()
            return True, cur.lastrowid

    def get_due_notifications(self, now: float, limit: int = 5) -> list[dict]:
        with self._lock_ctx():
            rows = self._conn.execute(
                """SELECT * FROM notifications WHERE status IN ('pending','retrying') AND next_retry_at <= ?
                   ORDER BY created_at ASC LIMIT ?""",
                (now, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def update_notification(self, nid: int, fields: dict):
        fields = dict(fields)
        fields["updated_at"] = time.time()
        cols = ", ".join(f"{k}=?" for k in fields)
        vals = list(fields.values()) + [int(nid)]
        with self._lock_ctx():
            self._conn.execute(f"UPDATE notifications SET {cols} WHERE id=?", vals)
            self._commit()

    def retry_notification(self, nid: int, ttl_sec: float = 900, max_attempts: int = 4) -> bool:
        now = time.time()
        with self._lock_ctx():
            row = self._conn.execute("SELECT id, status FROM notifications WHERE id=?", (nid,)).fetchone()
            if not row:
                return False
            self._conn.execute(
                """UPDATE notifications SET status='pending', next_retry_at=?, expires_at=?, attempts=0,
                   max_attempts=?, last_error='', manual_resends=manual_resends+1 WHERE id=?""",
                (now, now + ttl_sec, max_attempts, nid),
            )
            self._commit()
            return True

    def retry_failed(self, ttl_sec, max_attempts):
        now = time.time()
        with self._lock_ctx():
            cur = self._conn.execute(
                """UPDATE notifications SET status='pending', next_retry_at=?, expires_at=?,
                   attempts=0, max_attempts=?, last_error='', manual_resends=manual_resends+1
                   WHERE status IN ('failed','partial')""", (now, now + ttl_sec, max_attempts))
            self._commit()
            return cur.rowcount

    def notification_count(self, only_failed=False):
        where = " WHERE status IN ('failed','partial','retrying')" if only_failed else ""
        with self._lock_ctx():
            return self._conn.execute("SELECT COUNT(*) FROM notifications" + where).fetchone()[0]

    def list_notifications(self, only_failed: bool = False, limit: int = 500, offset: int = 0) -> list[dict]:
        sql = "SELECT * FROM notifications"
        if only_failed:
            sql += " WHERE status IN ('failed','partial','retrying')"
        sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
        with self._lock_ctx():
            return [dict(r) for r in self._conn.execute(sql, (limit, offset)).fetchall()]

    def get_notification(self, nid: int) -> dict | None:
        with self._lock_ctx():
            return _row_to_dict(self._conn.execute("SELECT * FROM notifications WHERE id=?", (nid,)).fetchone())

    def last_start_success_ts(self, uid: int) -> float:
        with self._lock_ctx():
            row = self._conn.execute(
                """SELECT created_at FROM notifications WHERE uid=? AND type='start'
                   AND status IN ('success','partial') ORDER BY id DESC LIMIT 1""",
                (int(uid),),
            ).fetchone()
            return float(row["created_at"]) if row else 0.0

    def cleanup_old(self, days: int = 90):
        cutoff = time.time() - days * 86400
        with self._lock_ctx():
            self._conn.execute("DELETE FROM sessions WHERE first_detected_ts < ? AND end_detected_ts IS NOT NULL", (cutoff,))
            self._conn.execute(
                "DELETE FROM notifications WHERE created_at < ? AND status IN ('success','failed','partial')", (cutoff,)
            )
            self._commit()


def fmt_ts(ts) -> str:
    if not ts:
        return "-"
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts)))
    except Exception:
        return "-"


def fmt_dur(seconds) -> str:
    if seconds is None:
        return "-"
    try:
        s = int(max(0, seconds))
    except Exception:
        return "-"
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}"
