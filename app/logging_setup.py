"""分级日志、按天轮转、保留天数清理与敏感信息脱敏。"""
import glob
import logging
import logging.handlers
import os
import time

from .security import mask_text

_SECRET_GETTER = None


def set_secret_getter(fn):
    global _SECRET_GETTER
    _SECRET_GETTER = fn


class MaskingFilter(logging.Filter):
    def filter(self, record):
        try:
            secrets = _SECRET_GETTER() if _SECRET_GETTER else []
        except Exception:
            secrets = []
        msg = record.getMessage()
        masked = mask_text(msg, secrets)
        if masked != msg:
            record.msg = masked
            record.args = ()
        if record.exc_info and record.exc_text:
            record.exc_text = mask_text(record.exc_text, secrets)
        elif record.exc_info:
            # 让 Formatter 生成后再脱敏
            fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
            text = fmt.formatException(record.exc_info)
            record.exc_info = None
            record.exc_text = mask_text(text, secrets)
        return True


class SafeFormatter(logging.Formatter):
    def format(self, record):
        s = super().format(record)
        try:
            secrets = _SECRET_GETTER() if _SECRET_GETTER else []
            return mask_text(s, secrets)
        except Exception:
            return s


def setup_logging(log_dir: str, retention_days: int = 14, level: str = "INFO") -> str:
    import sys
    os.makedirs(log_dir, exist_ok=True)
    # pythonw 下 sys.stderr 为 None，关闭 logging 内部向 stderr 打印异常
    logging.raiseExceptions = sys.stderr is not None
    retention_days = max(1, int(retention_days or 14))
    log_path = os.path.join(log_dir, "bili_monitor.log")
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    # 清理旧 handler 避免重复添加
    for h in list(root.handlers):
        root.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass

    fh = logging.handlers.TimedRotatingFileHandler(
        log_path, when="midnight", interval=1, backupCount=retention_days, encoding="utf-8"
    )
    fh.setFormatter(SafeFormatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    fh.addFilter(MaskingFilter())
    root.addHandler(fh)

    if __import__("sys").stderr is not None:
        ch = logging.StreamHandler()
        ch.setFormatter(SafeFormatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        ch.addFilter(MaskingFilter())
        root.addHandler(ch)

    # 清理超期日志文件（backupCount 之外的兜底）
    cutoff = time.time() - retention_days * 86400
    for f in glob.glob(os.path.join(log_dir, "bili_monitor.log*")):
        try:
            if os.path.isfile(f) and os.path.getmtime(f) < cutoff and not f.endswith(".log"):
                os.remove(f)
        except OSError:
            pass
    logging.getLogger(__name__).info("日志初始化完成，目录=%s，保留天数=%d", log_dir, retention_days)
    return log_path
