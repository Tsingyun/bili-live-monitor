"""Bili Live Monitor 主入口。

运行方式（均使用 pythonw.exe 无黑窗）：
  pythonw.exe -X utf8 -m app.main --background [--autostart]  # 纯后台+托盘（登录自启用）
  pythonw.exe -X utf8 -m app.main --gui                       # 打开管理界面（已有实例则唤醒现有窗口）
"""
import ctypes
import faulthandler
import logging
import os
import signal
import subprocess
import sys
import threading
import time
import traceback

# 确保包根目录在 sys.path 中，兼容脚本路径与 -m 两种启动方式
_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if __package__ in (None, ""):
    __package__ = "app"

from app.paths import ensure_dirs, INSTALL_DIR
from app.logging_setup import setup_logging, set_secret_getter

logger = logging.getLogger(__name__)

MUTEX_NAME = os.environ.get("BLM_MUTEX_NAME") or r"Local\BiliLiveMonitor_SingleInstance_v1"
ERROR_ALREADY_EXISTS = 183
_MUTEX_HANDLE = None
_FAULT_FILE = None


def _k32():
    return ctypes.WinDLL("kernel32", use_last_error=True)


def try_acquire_mutex(wait_timeout_sec: float = 0.0) -> bool:
    global _MUTEX_HANDLE
    k32 = _k32()
    k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    k32.CreateMutexW.restype = ctypes.c_void_p
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    k32.CloseHandle.restype = ctypes.c_bool
    deadline = time.time() + max(0.0, wait_timeout_sec)
    while True:
        h = k32.CreateMutexW(None, False, MUTEX_NAME)
        err = ctypes.get_last_error()
        if h and err != ERROR_ALREADY_EXISTS:
            _MUTEX_HANDLE = h
            return True
        # 注意：ERROR_ALREADY_EXISTS 时 h 仍是打开的有效句柄，必须立即关闭，
        # 否则等待方自身持有引用会导致旧进程退出后互斥锁对象永不销毁。
        if h:
            k32.CloseHandle(ctypes.c_void_p(h))
        if time.time() >= deadline:
            return False
        time.sleep(0.2)


def release_mutex():
    global _MUTEX_HANDLE
    if _MUTEX_HANDLE:
        try:
            _k32().CloseHandle(ctypes.c_void_p(_MUTEX_HANDLE))
        except Exception:
            pass
        _MUTEX_HANDLE = None


def set_process_dpi():
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


class AppRuntime:
    def __init__(self, paths: dict, cfg, db, secret_store, start_visible: bool):
        self.paths = paths
        self.cfg = cfg
        self.db = db
        self.secrets = secret_store
        self.start_visible = start_visible
        self.engine = None
        self.push_worker = None
        self.gui = None
        self.tray = None
        self.ipc = None
        self._quitting = False
        self._restart_child_pid = None

    def start(self):
        from app.monitor import MonitorEngine, PushWorker
        from app.qt_gui import MonitorGUI
        from app.tray import TrayController
        from app.ipc import IPCServer

        avatar_dir = self.paths["avatar_dir"]
        self.engine = MonitorEngine(self.db, self.cfg, self.secrets, avatar_dir=avatar_dir)
        self.push_worker = PushWorker(self.db, self.cfg, self.secrets, self.engine.bark, tick_sec=1.0)
        self.engine.push_worker = self.push_worker

        def _status_with_pid():
            ov = self.engine.get_overview()
            ov["pid"] = os.getpid()
            return ov

        def _window_state():
            return {
                "ok": True,
                "visible": self.gui.is_visible() if self.gui else False,
                "refresh_job_active": bool(self.gui and self.gui._refresh_job is not None),
                "page": self.gui._current_page if self.gui else "",
                "tray_visible": bool(self.tray and self.tray.icon and self.tray.icon.visible),
            }

        actions = {
            "status": _status_with_pid,
            "diagnostics": lambda: self.engine.get_diagnostics() if self.engine else {},
            "window_state": _window_state,
            "gui_page": lambda name: self.gui.post_ui(lambda: self.gui._show_page(name)) if (self.gui and name in ("监控概览", "主播管理", "直播历史", "推送记录", "程序设置")) else None,
            "open_gui": lambda: self.gui.show_window() if self.gui else None,
            "close_gui": lambda: self.gui.hide_window() if self.gui else None,
            "check_now": lambda: self.engine.request_check_now(),
            "test_bark": lambda: self.engine.send_test_bark(),
            "toggle_pause": lambda: self.engine.toggle_paused(),
            "set_paused": lambda p: self.engine.set_paused(p),
            "open_logs": lambda: self._open_logs(),
            "restart": lambda: self.restart(),
            "quit": lambda: self.quit(),
        }

        # 先启动监控核心与推送（即使界面/托盘异常也不影响监控）
        self.engine.start_background()
        self.push_worker.start()

        # 主线程创建 GUI（隐藏或显示）
        self.gui = MonitorGUI(self.engine, self.db, self.cfg, self.secrets, self.paths, actions,
                              start_visible=self.start_visible)

        # 托盘与本地 IPC
        self.tray = TrayController(self.engine, actions)
        self.tray.start()
        self.ipc = IPCServer(self.paths["ipc_path"], actions)
        self.ipc.start()

        # 关闭遗留未封口场次的兜底清理：由正常轮询关闭自然完成
        self.db.cleanup_old(days=90)
        logger.info("B站直播监控助手 启动完成 (pid=%d, background=%s)", os.getpid(), not self.start_visible)

        # 信号兜底（pythonw 通常无信号来源，主要用于调试）
        try:
            signal.signal(signal.SIGINT, lambda s, f: self.quit())
            signal.signal(signal.SIGTERM, lambda s, f: self.quit())
        except Exception:
            pass

    def _open_logs(self):
        p = self.paths["log_path"]
        if not os.path.exists(p):
            os.makedirs(os.path.dirname(p), exist_ok=True)
            open(p, "a", encoding="utf-8").close()
        os.startfile(p)

    def quit(self):
        if self._quitting:
            return
        self._quitting = True
        logger.info("开始优雅退出程序…")
        try:
            if self.engine:
                self.engine.stop(timeout=6)
            if self.push_worker:
                self.push_worker.stop(timeout=5)
            if self.tray:
                self.tray.stop()
            if self.ipc:
                self.ipc.stop()
        except Exception as e:
            logger.warning("退出清理部分异常: %s", e)

        def _destroy_ui():
            try:
                if self.gui:
                    self.gui.destroy()
            except Exception:
                pass
        try:
            if self.gui:
                self.gui.post_ui(_destroy_ui)
        except Exception:
            _destroy_ui()

        # 兜底强制退出定时器（2.5 秒后若仍未退出则直接退出进程，确保无残留）
        def _hard_exit():
            release_mutex()
            os._exit(0)
        t = threading.Timer(2.5, _hard_exit)
        t.daemon = True
        t.start()

    def restart(self):
        if self._quitting:
            return
        logger.info("收到重启指令：准备启动新实例并退出当前实例")
        pythonw = sys.executable
        if os.path.basename(pythonw).lower() == "python.exe":
            cand = os.path.join(os.path.dirname(pythonw), "pythonw.exe")
            if os.path.exists(cand):
                pythonw = cand
        flags = 0x08000000 | 0x00000008  # CREATE_NO_WINDOW | DETACHED_PROCESS
        try:
            subprocess.Popen(
                [pythonw, "-X", "utf8", "-m", "app.main", "--background", "--wait-mutex"],
                cwd=INSTALL_DIR, creationflags=flags, close_fds=True,
            )
        except Exception as e:
            logger.exception("拉起重启子进程失败: %s", e)
        self.quit()


def run_app(start_visible: bool, wait_mutex_sec: float = 0.0) -> int:
    global _FAULT_FILE
    set_process_dpi()
    home = ensure_dirs()
    paths = home
    # 异步刷新开始菜单/桌面快捷方式上的 AUMID 与图标，供任务栏正确匹配图标
    from app.taskbar import ensure_async
    ensure_async(INSTALL_DIR)

    # 先建日志目录句柄用于 faulthandler
    os.makedirs(paths["log_dir"], exist_ok=True)
    _FAULT_FILE = open(os.path.join(paths["log_dir"], "faulthandler.log"), "a", encoding="utf-8")
    faulthandler.enable(file=_FAULT_FILE, all_threads=False)

    from app.config import ConfigManager
    from app.db import Database
    from app.security import SecretStore

    cfg = ConfigManager(paths["config_path"])
    setup_logging(paths["log_dir"], int(cfg.get("log_retention_days", 14)), "INFO")

    # 单实例互斥
    if not try_acquire_mutex(wait_timeout_sec=wait_mutex_sec):
        logger.info("检测到已有监控实例在运行")
    secret_store = SecretStore(paths["data_dir"])
    set_secret_getter(secret_store.get_secrets_for_mask)

    # 迁移兼容：如果历史 config.json 曾误含明文 bark_keys，立刻迁入凭据管理器并抹除明文
    raw_keys_migrated = False
    if os.path.exists(paths["config_path"]):
        try:
            import json
            raw = json.load(open(paths["config_path"], encoding="utf-8"))
            if isinstance(raw, dict) and "bark_keys" in raw:
                if isinstance(raw["bark_keys"], list):
                    secret_store.set_keys(raw["bark_keys"])
                raw.pop("bark_keys", None)
                with open(paths["config_path"], "w", encoding="utf-8") as f:
                    json.dump(cfg.data, f, ensure_ascii=False, indent=2)
                raw_keys_migrated = True
        except Exception as e:
            logger.warning("明文密钥迁移检查异常: %s", e)
    if raw_keys_migrated:
        logger.info("已将明文 bark_keys 迁移至 Windows 凭据管理器")

    db = Database(paths["db_path"])
    rt = AppRuntime(paths, cfg, db, secret_store, start_visible)

    def _excepthook(t, v, tb):
        logger.critical("未捕获异常导致退出:\n%s", "".join(traceback.format_exception(t, v, tb)))
    sys.excepthook = _excepthook

    def _thread_hook(args):
        logger.critical("后台线程未捕获异常 %s:\n%s", args.thread.name if args.thread else "",
                        "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)))
    threading.excepthook = _thread_hook

    try:
        rt.start()
        # 主线程进入 Qt 事件循环（隐藏时同样运行以响应 IPC/唤醒/退出，但无任何周期 UI 刷新）
        if rt.gui:
            rt.gui.mainloop()
    except Exception as e:
        logger.critical("主程序运行异常:\n%s", "".join(traceback.format_exception(type(e), e, e.__traceback__)))
        try:
            # 无 GUI 致命异常时尝试记录并触发停机
            rt.quit()
        except Exception:
            pass
    finally:
        try:
            rt.quit()
        except Exception:
            pass
        try:
            db.close()
        except Exception:
            pass
        release_mutex()
        logger.info("进程结束")
    return 0


def _write_startup_crash(exc_text: str):
    """pythonw 下 stderr 为 None，早期未捕获异常必须落盘，否则无任何痕迹。"""
    try:
        log_dir = ensure_dirs()["log_dir"]
        os.makedirs(log_dir, exist_ok=True)
        with open(os.path.join(log_dir, "startup_error.log"), "a", encoding="utf-8") as f:
            f.write(f"=== {time.strftime('%Y-%m-%d %H:%M:%S')} pid={os.getpid()} ===\n{exc_text}\n")
    except Exception:
        pass


def main() -> int:
    try:
        return _main_inner()
    except Exception:
        _write_startup_crash(traceback.format_exc())
        raise


def _main_inner() -> int:
    # 必须在创建任何窗口前设置显式 AppUserModelID，避免任务栏按 pythonw.exe 分组显示 Python 图标
    from app.taskbar import set_app_user_model_id
    set_app_user_model_id()
    args = set(sys.argv[1:])
    if "--gui" in args:
        start_visible = True
        # 若已有实例：先直接通过现有 IPC 文件唤出，省得再启动 python 解释器开销
        home = ensure_dirs()["home"]
        from app.ipc import ipc_call
        # 先检查是否能直接连通（快路径）
        res = ipc_call(home, "/status", timeout=2.0)
        if res and isinstance(res, dict) and "health" in res:
            ipc_call(home, "/open", timeout=3.0)
            return 0
        return run_app(start_visible=True, wait_mutex_sec=8.0)
    wait_sec = 20.0 if "--wait-mutex" in args else 0.0
    return run_app(start_visible=False, wait_mutex_sec=wait_sec)


if __name__ == "__main__":
    sys.exit(main())
