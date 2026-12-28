"""Offline preview sharing the production window with a disposable database."""
import time
import tempfile
from app.qt_gui import MonitorGUI
from app.qt_anchors import seed
from app.paths import ensure_dirs
from app.db import Database
from app.config import ConfigManager
from app.monitor import MonitorEngine


class DemoKeys:
    def __init__(self):
        self.keys = ["DemoDeviceLocal0000"]

    def get_keys(self):
        return self.keys.copy()

    def add_key(self, value):
        self.keys.append(value)
        return True

    def set_keys(self, values):
        self.keys = list(values)

    def remove_key(self, index):
        self.keys.pop(index)


def preview(folder):
    paths = ensure_dirs(folder)
    cfg, db = ConfigManager(paths["config_path"]), Database(paths["db_path"])
    secrets = DemoKeys()
    seed(db)
    now = time.time()
    engine = MonitorEngine(db, cfg, secrets, avatar_dir=paths["avatar_dir"])
    engine.bili.last_latency_ms = 86
    engine.process_started_at = now-14539
    engine.next_check_ts = now+30
    db.set_metas(dict(last_success_check_ts=now-3, last_check_ts=now-3, engine_heartbeat_ts=now,
                      last_bark_result={"text":"森野弥生开播啦！ · 已送达","ts":now-532}))
    entries = list(enumerate(db.list_anchors()))
    def event_time(pair):
        i, a = pair
        return a["last_start_ts"] or now-86400-i*6000
    for i, a in sorted(entries, key=event_time):
        uid = a["uid"]
        db.update_anchor(uid, {"last_checked_ts": now-3})
        live = a["live_status"] == 1
        st = a["last_start_ts"] if live else now-86400-i*6000
        key = str(uid)
        db.open_session(key, uid, a["room_id"], a["name"], a["title"], st, st+8)
        db.touch_session(key, now-3 if live else st+4390)
        if not live:
            db.close_session(key, st+4400)
        if a["notify_start"]:
            db.mark_session_notified(key)
        _, nid = db.enqueue_notification(dict(type="start" if live else "offline", uid=uid,
             name=a["name"], title=a["name"]+("开播啦！" if live else "已下播"), body=a["title"],
             created_at=st if live else st+4400, dedupe_key=key, session_key=key,
             status="failed" if i==3 else "success", group_name="B站直播", url=f"https://live.bilibili.com/{a['room_id']}"))
        db.update_notification(nid, dict(attempts=4 if i==3 else 1, detail="" if i==3 else "已送达 1 台设备",
                                         last_error="设备连接超时" if i==3 else ""))
    win = MonitorGUI(engine, db, cfg, secrets, paths, {"open_logs":lambda:win.notice("示例模式没有运行日志。")}, True, True)
    return win


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        win = preview(tmp)
        win.mainloop()
        win.db.close()
