"""系统托盘：pystray 实现，动态图标颜色、悬停状态摘要与完整菜单。"""
import logging
import threading
import time

import pystray

from .icons import create_status_icon

logger = logging.getLogger(__name__)


def format_duration(seconds: float) -> str:
    s = int(max(0, seconds))
    d, rem = divmod(s, 86400)
    h, rem = divmod(rem, 3600)
    m, _ = divmod(rem, 60)
    if d:
        return f"{d}天{h}小时{m}分"
    if h:
        return f"{h}小时{m}分"
    return f"{m}分钟"


def build_tooltip(overview: dict) -> str:
    # Windows NOTIFYICONDATA szTip 上限 128 字符（含终止符），保持精简在 100 字内
    last_ok = overview.get("last_success_check") or 0
    last_txt = time.strftime("%H:%M:%S", time.localtime(last_ok)) if last_ok else "暂无"
    state = overview.get("health_label", "正常")
    a_cnt = overview.get("anchor_count", 0)
    l_cnt = overview.get("live_count", 0)
    tip = f"B站直播监控助手 · {state}\n监控 {a_cnt} 位 · 直播中 {l_cnt} 位\n最近成功检测 {last_txt}"
    return tip[:120]


class TrayController:
    def __init__(self, engine, actions: dict):
        self.engine = engine
        self.actions = actions
        self._stop = threading.Event()
        self._thread = None
        self._updater_thread = None
        self.icon = None
        self._last_health = None
        self._last_paused = None

    def _build_menu(self):
        a = self.actions
        return pystray.Menu(
            pystray.MenuItem("打开管理界面", lambda icon, item: a["open_gui"](), default=True),
            pystray.MenuItem("立即检测", lambda icon, item: a["check_now"]()),
            pystray.MenuItem("测试 Bark 推送", lambda icon, item: a["test_bark"]()),
            pystray.MenuItem(
                lambda item: "恢复监控" if self.engine.paused else "暂停监控",
                lambda icon, item: a["toggle_pause"](),
            ),
            pystray.MenuItem("查看运行日志", lambda icon, item: a["open_logs"]()),
            pystray.MenuItem("重启程序", lambda icon, item: a["restart"]()),
            pystray.MenuItem("退出程序", lambda icon, item: a["quit"]()),
        )

    def start(self):
        ov = self.engine.get_overview()
        self._last_health = ov["health"]
        self._last_paused = ov["paused"]
        self.icon = pystray.Icon(
            "BiliLiveMonitor",
            icon=create_status_icon(ov["health"]),
            title=build_tooltip(ov),
            menu=self._build_menu(),
        )
        self._thread = threading.Thread(target=self._run_tray, name="TrayIcon", daemon=True)
        self._thread.start()
        self._updater_thread = threading.Thread(target=self._update_loop, name="TrayUpdater", daemon=True)
        self._updater_thread.start()
        logger.info("系统托盘图标线程已启动")

    def _run_tray(self):
        try:
            self.icon.run()
        except Exception as e:
            logger.exception("托盘图标运行异常: %s", e)

    def _update_loop(self):
        while not self._stop.wait(3.0):
            try:
                self.update_now()
            except Exception as e:
                logger.debug("托盘状态刷新异常: %s", e)

    def update_now(self):
        icon = self.icon
        if not icon:
            return
        ov = self.engine.get_overview()
        icon.title = build_tooltip(ov)
        if ov["health"] != self._last_health:
            self._last_health = ov["health"]
            icon.icon = create_status_icon(ov["health"])
        if ov["paused"] != self._last_paused:
            self._last_paused = ov["paused"]
            try:
                icon.update_menu()
            except Exception:
                pass

    def notify(self, message: str, title: str = "B站直播监控助手"):
        try:
            if self.icon:
                self.icon.notify(message[:240], title)
        except Exception:
            pass

    def stop(self):
        self._stop.set()
        if self.icon:
            try:
                self.icon.stop()
            except Exception as e:
                logger.debug("托盘停止异常: %s", e)
