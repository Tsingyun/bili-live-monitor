"""路径定义。默认使用安装目录作为数据根目录，测试时可通过环境变量 BLM_HOME 隔离。"""
import os

APP_PKG_DIR = os.path.dirname(os.path.abspath(__file__))
INSTALL_DIR = os.path.dirname(APP_PKG_DIR)


def get_home() -> str:
    return os.path.abspath(os.environ.get("BLM_HOME") or INSTALL_DIR)


def ensure_dirs(home: str | None = None) -> dict:
    home = os.path.abspath(home or get_home())
    data_dir = os.path.join(home, "data")
    log_dir = os.path.join(home, "logs")
    avatar_dir = os.path.join(data_dir, "avatars")
    export_dir = os.path.join(data_dir, "exports")
    for d in (data_dir, log_dir, avatar_dir, export_dir):
        os.makedirs(d, exist_ok=True)
    return {
        "home": home,
        "data_dir": data_dir,
        "log_dir": log_dir,
        "avatar_dir": avatar_dir,
        "export_dir": export_dir,
        "config_path": os.path.join(home, "config.json"),
        "db_path": os.path.join(data_dir, "bili_monitor.db"),
        "ipc_path": os.path.join(data_dir, "ipc.json"),
        "icon_path": os.path.join(INSTALL_DIR, "app.ico"),
        "log_path": os.path.join(log_dir, "bili_monitor.log"),
    }
