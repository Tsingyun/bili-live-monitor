"""Bark 推送客户端：POST {server}/push，JSON 携带 device_key（不出现在 URL 路径中），
严格校验 HTTP 200 且响应 JSON code == 200 才视为推送成功。"""
import logging
import time

import requests

logger = logging.getLogger(__name__)


class BarkClient:
    def __init__(self, timeout: float = 10.0, session: requests.Session | None = None):
        self.timeout = timeout
        self.session = session or requests.Session()
        self.session.headers.update({"Content-Type": "application/json; charset=utf-8", "User-Agent": "BiliLiveMonitor/1.0"})

    def build_payload(self, payload: dict, device_key: str | None = None) -> dict:
        body = {
            "title": payload.get("title") or "B站直播监控助手",
            "body": payload.get("body") or "",
            "group": payload.get("group_name") or payload.get("group") or "B站直播",
            "level": payload.get("level") or "active",
            "isArchive": "1" if payload.get("is_archive", True) else "0",
        }
        if device_key:
            body["device_key"] = device_key
        if payload.get("sound"):
            body["sound"] = payload["sound"]
        if payload.get("icon"):
            body["icon"] = payload["icon"]
        if payload.get("url"):
            body["url"] = payload["url"]
        if payload.get("bark_id"):
            # APNs collapse id：超时重试或手动重发时相同 id 在 iPhone 端替换而非叠加新通知
            body["id"] = str(payload["bark_id"])[:64]
        return body

    def send_one(self, server: str, device_key: str, payload: dict) -> dict:
        """返回 {ok, code, message, retryable, uncertain}，不抛出异常。"""
        server = (server or "https://api.day.app").strip().rstrip("/")
        url = server if server.endswith("/push") else server + "/push"
        body = self.build_payload(payload, device_key)
        t0 = time.monotonic()
        try:
            resp = self.session.post(url, json=body, timeout=(5, self.timeout))
        except requests.exceptions.Timeout as e:
            # 超时不确定是否已送达 -> retryable=True, uncertain=True（依靠 id 折叠去重）
            return {
                "ok": False, "code": -1, "retryable": True, "uncertain": True,
                "message": f"请求超时，结果未知({type(e).__name__})，重试将携带相同通知ID去重",
                "elapsed_ms": int((time.monotonic() - t0) * 1000),
            }
        except requests.exceptions.RequestException as e:
            return {
                "ok": False, "code": -1, "retryable": True, "uncertain": False,
                "message": f"网络请求失败: {type(e).__name__}", "elapsed_ms": int((time.monotonic() - t0) * 1000),
            }
        code = resp.status_code
        msg = ""
        try:
            j = resp.json()
            code = int(j.get("code", resp.status_code))
            msg = str(j.get("message") or "").replace(device_key, "***")
        except Exception:
            msg = (resp.text or "")[:120].replace(device_key, "***")
        if resp.status_code == 200 and code == 200:
            return {"ok": True, "code": 200, "message": "success", "retryable": False, "uncertain": False,
                    "elapsed_ms": int((time.monotonic() - t0) * 1000)}
        retryable = resp.status_code in (429,) or resp.status_code >= 500 or code in (429, 500, 502, 503, 504)
        # 400/401 等密钥或参数错误一般不盲目重试（但仍由上层 max_attempts 控制次数）
        return {
            "ok": False, "code": code, "message": msg or f"HTTP {resp.status_code}", "retryable": retryable,
            "uncertain": False, "elapsed_ms": int((time.monotonic() - t0) * 1000),
        }

    def send_to_many(self, server: str, keys: list[str], payload: dict) -> dict:
        """推送到多个设备，返回聚合结果。全部成功 ok=True，部分成功 partial=True。"""
        if not keys:
            return {"ok": False, "partial": False, "results": [], "message": "未配置 Bark 设备密钥"}
        results = []
        ok_count = 0
        for idx, k in enumerate(keys, 1):
            r = self.send_one(server, k, payload)
            r["device_index"] = idx
            results.append(r)
            if r["ok"]:
                ok_count += 1
        total = len(keys)
        return {
            "ok": ok_count == total,
            "partial": 0 < ok_count < total,
            "success_count": ok_count,
            "total": total,
            "results": results,
        }
