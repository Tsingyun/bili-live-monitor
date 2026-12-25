"""配置读写：原子保存、损坏自动备份恢复、导入导出（默认排除密钥）。"""
import json
import logging
import os
import shutil
import time

logger = logging.getLogger(__name__)

DEFAULT_CONFIG = {
    "version": 1,
    "interval_sec": 30,
    "request_timeout_sec": 10,
    "offline_confirm_count": 2,
    "min_renotify_minutes": 10,
    "catchup_window_minutes": 120,
    "notify_on_first_add": False,
    "catchup_after_downtime": True,
    "notify_offline": False,
    "notify_title_change": False,
    "notify_fault": False,
    "notify_recovery": False,
    "fault_remind_interval_min": 60,
    "fault_threshold": 3,
    "bark_server": "https://api.day.app",
    "bark_sound": "",
    "bark_level": "active",
    "bark_group": "B站直播",
    "bark_group_mode": "app",
    "bark_icon": True,
    "bark_is_archive": True,
    "push_max_attempts": 4,
    "push_ttl_minutes": 15,
    "push_backoff_base_sec": 8,
    "paused": False,
    "theme": "System",
    "log_retention_days": 14,
    "max_backoff_sec": 300,
    "stuck_timeout_sec": 0,
}

# 数值型配置的合法范围
_RANGES = {
    "interval_sec": (5, 86400),
    "request_timeout_sec": (3, 120),
    "offline_confirm_count": (1, 20),
    "min_renotify_minutes": (0, 1440),
    "catchup_window_minutes": (0, 10080),
    "fault_remind_interval_min": (5, 10080),
    "fault_threshold": (1, 100),
    "push_max_attempts": (1, 20),
    "push_ttl_minutes": (1, 1440),
    "push_backoff_base_sec": (1, 600),
    "log_retention_days": (1, 365),
    "max_backoff_sec": (30, 86400),
    "stuck_timeout_sec": (0, 600),
}
_ENUMS = {
    "bark_level": ("active", "timeSensitive", "passive", "critical"),
    "bark_group_mode": ("app", "anchor"),
    "theme": ("System", "Light", "Dark"),
}


def sanitize_config(raw: dict) -> dict:
    out = dict(DEFAULT_CONFIG)
    if not isinstance(raw, dict):
        return out
    for k in DEFAULT_CONFIG:
        if k not in raw:
            continue
        v = raw[k]
        if k in _RANGES:
            lo, hi = _RANGES[k]
            try:
                out[k] = max(lo, min(hi, int(v)))
            except (TypeError, ValueError):
                pass
        elif k in _ENUMS:
            if v in _ENUMS[k]:
                out[k] = v
        elif isinstance(DEFAULT_CONFIG[k], bool):
            out[k] = bool(v)
        elif k == "bark_server":
            s = str(v or "").strip().rstrip("/")
            if s.startswith("http://") or s.startswith("https://"):
                out[k] = s
        else:
            out[k] = str(v if v is not None else "")
    return out


class ConfigManager:
    def __init__(self, path: str):
        self.path = path
        self.data = dict(DEFAULT_CONFIG)
        self.last_error = ""          # 非空表示曾发生配置损坏并已安全恢复
        self.recovered_backup = ""
        self.load()

    def load(self) -> dict:
        self.last_error = ""
        self.recovered_backup = ""
        if not os.path.exists(self.path):
            self.data = dict(DEFAULT_CONFIG)
            self.save({})
            return self.data
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if not isinstance(raw, dict):
                raise ValueError("配置文件根节点不是对象")
            self.data = sanitize_config(raw)
        except Exception as e:
            ts = time.strftime("%Y%m%d_%H%M%S")
            bak = self.path + f".corrupt.{ts}.bak"
            try:
                shutil.copy2(self.path, bak)
                self.recovered_backup = bak
            except OSError:
                pass
            self.last_error = f"检测到配置文件损坏，已备份损坏文件并恢复默认配置（{e}）"
            logger.error("%s", self.last_error)
            self.data = dict(DEFAULT_CONFIG)
            self.save({})
        return self.data

    def get(self, key, default=None):
        return self.data.get(key, default)

    def save(self, updates: dict | None = None) -> dict:
        if updates:
            merged = dict(self.data)
            merged.update(updates)
            self.data = sanitize_config(merged)
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)
        return self.data

    def export_to(self, dest_path: str, secret_store=None, include_secrets: bool = False) -> dict:
        payload = dict(self.data)
        payload["exported_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        payload["includes_secrets"] = bool(include_secrets)
        if include_secrets and secret_store is not None:
            payload["bark_keys"] = secret_store.get_keys()
        with open(dest_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        return payload

    def import_from(self, src_path: str, secret_store=None) -> tuple[bool, str]:
        try:
            with open(src_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if not isinstance(raw, dict):
                return False, "导入文件不是有效的配置对象"
            if "bark_keys" in raw:
                keys = raw.pop("bark_keys")
                if secret_store is not None and isinstance(keys, list):
                    secret_store.set_keys([str(k) for k in keys])
            self.save(sanitize_config(raw))
            logger.info("配置已从 %s 导入", os.path.basename(src_path))
            return True, "配置导入成功（密钥如有包含已安全存入凭据管理器）"
        except Exception as e:
            logger.warning("配置导入失败: %s", e)
            return False, f"导入失败：{e}"
