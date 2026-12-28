"""B站直播状态接口客户端（免登录、不依赖 Cookie）。

主用批量接口 get_status_info_by_uids（一次请求查多位主播）；
实测发现该路径在短时间高频请求后可能被 WAF 返回 HTTP 412 临时封禁，因此内置：
  1. 熔断冷却（默认 10 分钟起，指数延长封顶 1 小时），冷却期内不反复撞风控接口；
  2. 自动无缝降级到免登录可用的 getRoomInfoOld（区分 liveStatus 正式直播 / roundStatus 轮播）
     + 仅对在播主播补查轻量 room_init 获取精确开播时间戳与真实房间号，昵称/头像沿用本地缓存并定期慢同步。
live_status: 0 未开播, 1 正式直播中, 2 轮播中, -1 未知。请求失败绝不当作未开播。
"""
import collections
import hashlib
import logging
import os
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import requests

logger = logging.getLogger(__name__)

BATCH_URL = "https://api.live.bilibili.com/room/v1/Room/get_status_info_by_uids"
ROOM_INIT_URL = "https://api.live.bilibili.com/room/v1/Room/room_init"
ROOM_OLD_URL = "https://api.live.bilibili.com/room/v1/Room/getRoomInfoOld"
MASTER_INFO_URL = "https://api.live.bilibili.com/live_user/v1/Master/info"

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


class BiliApiError(Exception):
    def __init__(self, message: str, code: int | None = None, status_code: int | None = None,
                 rate_limited: bool = False):
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.rate_limited = rate_limited


class BiliClient:
    def __init__(self, timeout: float = 10.0, batch_size: int = 30, session: requests.Session | None = None):
        self.timeout = timeout
        self.batch_size = batch_size
        self._main_thread_ident = threading.get_ident()
        self._headers = {
            "User-Agent": UA,
            "Referer": "https://live.bilibili.com/",
            "Origin": "https://live.bilibili.com",
            "Accept": "application/json, text/plain, */*",
        }
        # requests.Session 非线程安全：主线程沿用 self.session（兼容外部 session 注入/包装），
        # 其它工作线程通过 threading.local() 各自持有独立 Session，既隔离并发状态又保留连接复用。
        self.session = session or requests.Session()
        self.session.headers.update(self._headers)
        self._tls = threading.local()
        self._sessions_lock = threading.Lock()
        self._owned_sessions = [self.session]
        self._closed = False

        self._stats_lock = threading.Lock()
        self.last_latency_ms = 0
        self.last_error = ""
        self.last_status_code = 200
        self.last_mode = "batch"          # batch / fallback / mixed
        self.batch_cooldown_until = 0.0
        self._ban_streak = 0
        self._master_sync_map: dict[int, float] = {}   # 降级模式下昵称头像慢同步时间
        self._lock = threading.Lock()
        self._latencies_ms = collections.deque(maxlen=200)
        self._perf = {
            "request_count": 0, "avg_latency_ms": 0.0, "max_latency_ms": 0.0,
            "batch_req_count": 0, "batch_avg_ms": 0.0, "fallback_req_count": 0, "fallback_avg_ms": 0.0,
            "round_count": 0, "last_round_ms": 0.0, "avg_round_ms": 0.0, "max_round_ms": 0.0,
            "batch_round_ms": 0.0, "fallback_round_ms": 0.0,
        }

    def _get_session(self) -> requests.Session:
        if threading.get_ident() == self._main_thread_ident:
            return self.session
        s = getattr(self._tls, "session", None)
        if s is None:
            s = requests.Session()
            s.headers.update(self._headers)
            with self._sessions_lock:
                if self._closed:
                    # 客户端已关闭后仍有迟到调用时兜底用主 session 或临时新建短连接
                    return s
                self._owned_sessions.append(s)
            self._tls.session = s
        return s

    def close(self):
        with self._sessions_lock:
            if self._closed:
                return
            self._closed = True
            sessions = list(self._owned_sessions)
            self._owned_sessions.clear()
        for s in sessions:
            try:
                s.close()
            except Exception:
                pass

    def _record_request_latency(self, ms: int, status_code: int | None):
        kind = getattr(self._tls, "req_kind", None)
        with self._stats_lock:
            self.last_latency_ms = int(ms)
            self._latencies_ms.append(int(ms))
            p = self._perf
            p["request_count"] += 1
            p["avg_latency_ms"] = round(p["avg_latency_ms"] + (ms - p["avg_latency_ms"]) / p["request_count"], 2)
            if ms > p["max_latency_ms"]:
                p["max_latency_ms"] = int(ms)
            if kind == "batch":
                p["batch_req_count"] += 1
                p["batch_avg_ms"] = round(p["batch_avg_ms"] + (ms - p["batch_avg_ms"]) / p["batch_req_count"], 2)
            elif kind == "fallback":
                p["fallback_req_count"] += 1
                p["fallback_avg_ms"] = round(p["fallback_avg_ms"] + (ms - p["fallback_avg_ms"]) / p["fallback_req_count"], 2)
            if status_code is not None:
                self.last_status_code = status_code

    def _record_round(self, t0: float, mode: str):
        ms = round((time.perf_counter() - t0) * 1000.0, 2)
        with self._stats_lock:
            p = self._perf
            p["round_count"] += 1
            p["last_round_ms"] = ms
            p["avg_round_ms"] = round(p["avg_round_ms"] + (ms - p["avg_round_ms"]) / p["round_count"], 2)
            if ms > p["max_round_ms"]:
                p["max_round_ms"] = ms
            if mode == "fallback":
                p["fallback_round_ms"] = ms
            else:
                p["batch_round_ms"] = ms

    def get_perf_stats(self) -> dict:
        with self._stats_lock:
            d = dict(self._perf)
            recent = list(self._latencies_ms)
            d["recent_count"] = len(recent)
            d["recent_avg_ms"] = round(sum(recent) / len(recent), 2) if recent else 0.0
            d["batch_cooldown_until"] = self.batch_cooldown_until
            d["last_mode"] = self.last_mode
            return d

    def _request_json(self, method: str, url: str, **kwargs) -> dict:
        t0 = time.perf_counter()
        sess = self._get_session()
        try:
            resp = sess.request(method, url, timeout=(5, self.timeout), **kwargs)
        except requests.exceptions.Timeout as e:
            self._record_request_latency(int((time.perf_counter() - t0) * 1000), -1)
            raise BiliApiError(f"请求超时: {type(e).__name__}") from e
        except requests.exceptions.RequestException as e:
            self._record_request_latency(int((time.perf_counter() - t0) * 1000), -1)
            raise BiliApiError(f"网络连接异常: {type(e).__name__}: {e}") from e
        ms = int((time.perf_counter() - t0) * 1000)
        self._record_request_latency(ms, resp.status_code)
        if resp.status_code in (412, 429):
            raise BiliApiError(f"接口限流/风控 HTTP {resp.status_code}", status_code=resp.status_code, rate_limited=True)
        if resp.status_code >= 500:
            raise BiliApiError(f"服务端错误 HTTP {resp.status_code}", status_code=resp.status_code)
        if resp.status_code != 200:
            raise BiliApiError(f"HTTP {resp.status_code}", status_code=resp.status_code)
        try:
            data = resp.json()
        except Exception as e:
            raise BiliApiError(f"返回内容非 JSON: {e}") from e
        code = data.get("code", -999)
        if code != 0:
            msg = data.get("message") or data.get("msg") or ""
            rl = code in (-412, 412, 429, -352)
            raise BiliApiError(f"接口返回 code={code} ({msg})", code=code, status_code=resp.status_code, rate_limited=rl)
        return data

    @staticmethod
    def _normalize_batch_item(item: dict, fallback_uid: int) -> dict:
        try:
            ls = int(item.get("live_status", -1))
        except (TypeError, ValueError):
            ls = -1
        if ls not in (0, 1, 2):
            ls = -1
        live_time = item.get("live_time") or 0
        try:
            live_time = int(live_time)
        except (TypeError, ValueError):
            live_time = 0
        now = int(time.time())
        start_ts = float(live_time) if (ls == 1 and 946684800 <= live_time <= now + 300) else 0.0
        face = str(item.get("face") or "")
        if face.startswith("http://"):
            face = "https://" + face[len("http://"):]
        uname = str(item.get("uname") or "")
        return {
            "uid": int(item.get("uid") or fallback_uid),
            "room_id": int(item.get("room_id") or 0),
            "short_id": int(item.get("short_id") or 0),
            "uname": uname,
            "name": uname,
            "face": face,
            "title": str(item.get("title") or ""),
            "live_status": ls,
            "start_ts": start_ts,
            "online": int(item.get("online") or 0),
            "area_v2_name": str(item.get("area_v2_name") or ""),
        }

    def _fetch_chunk(self, uids: list[int]) -> dict:
        prev_kind = getattr(self._tls, "req_kind", None)
        self._tls.req_kind = "batch"
        try:
            return self._fetch_chunk_inner(uids)
        finally:
            self._tls.req_kind = prev_kind

    def _fetch_chunk_inner(self, uids: list[int]) -> dict:
        try:
            data = self._request_json("POST", BATCH_URL, json={"uids": [int(u) for u in uids]})
        except BiliApiError as e:
            if e.rate_limited:
                raise
            logger.warning("批量 POST 失败，尝试 GET 兜底: %s", e)
            params = [("uids[]", str(int(u))) for u in uids]
            data = self._request_json("GET", BATCH_URL, params=params)
        raw_map = data.get("data")
        if not isinstance(raw_map, dict):
            raw_map = {}
        out = {}
        for u in uids:
            item = raw_map.get(str(u)) or raw_map.get(u)
            if isinstance(item, dict) and item:
                out[int(u)] = self._normalize_batch_item(item, int(u))
        return out

    def _fallback_single(self, uid: int, cached: dict | None, sync_profile: bool) -> dict:
        """降级单查：getRoomInfoOld 区分正式直播与轮播；正式直播补 room_init 拿精确开播时间。"""
        d = self._request_json("GET", ROOM_OLD_URL, params={"mid": int(uid)}).get("data") or {}
        room_status = int(d.get("roomStatus") or 0)
        round_status = int(d.get("roundStatus") or 0)
        try:
            live_status = int(d.get("liveStatus", d.get("live_status", 0)) or 0)
        except (TypeError, ValueError):
            live_status = 0
        roomid_short = int(d.get("roomid") or 0)
        real_room_id = roomid_short
        start_ts = 0.0
        if room_status == 0:
            ls = 0
        elif round_status == 1 or live_status == 2:
            ls = 2  # 轮播，绝不作为正式直播
        elif live_status == 1:
            ls = 1
            try:
                ri = self.room_init(roomid_short or 1)
                real_room_id = int(ri.get("room_id") or real_room_id)
                lt = int(ri.get("live_time") or 0)
                now = int(time.time())
                if 946684800 <= lt <= now + 300:
                    start_ts = float(lt)
            except BiliApiError as e:
                logger.debug("降级补查 room_init 失败 uid=%s: %s（本轮按未知防误报处理）", uid, e)
                # room_init 失败时若状态为直播但无场次时间，仍可报告直播，但按保守策略给 start_ts=0
                ls = 1
        else:
            ls = 0

        # 昵称与头像优先用本地缓存，定期慢同步
        uname = (cached or {}).get("name") or ""
        face = (cached or {}).get("face") or ""
        if face.startswith("http://"):
            face = "https://" + face[len("http://"):]
        if sync_profile or not uname:
            try:
                mi = self.master_info(uid)
                uname = mi.get("uname") or uname
                face = mi.get("face") or face
            except BiliApiError:
                pass
        return {
            "uid": int(uid), "room_id": real_room_id, "short_id": 0,
            "uname": uname, "name": uname, "face": face,
            "title": str(d.get("title") or ""), "live_status": ls, "start_ts": start_ts,
        }

    def _fallback_by_uids(self, uids: list[int], cached_profiles: dict | None) -> tuple[dict, dict]:
        prev_kind = getattr(self._tls, "req_kind", None)
        self._tls.req_kind = "fallback"
        try:
            return self._fallback_by_uids_inner(uids, cached_profiles)
        finally:
            self._tls.req_kind = prev_kind

    def _fallback_by_uids_inner(self, uids: list[int], cached_profiles: dict | None) -> tuple[dict, dict]:
        cached_profiles = cached_profiles or {}
        results, failed = {}, {}
        now = time.time()
        # 限制并发为 3 且每个任务起始小错峰，避免瞬时并发触发 WAF
        def _job(i, u):
            time.sleep(min(1.0, 0.15 * (i % 4)))
            with self._lock:
                last_sync = self._master_sync_map.get(int(u), 0)
            sync_profile = (now - last_sync) > 1800  # 每 30 分钟慢同步一次昵称头像
            info = self._fallback_single(int(u), cached_profiles.get(int(u)), sync_profile)
            if sync_profile and info.get("uname"):
                with self._lock:
                    self._master_sync_map[int(u)] = now
            return u, info

        if len(uids) == 1:
            jobs_res = []
            try:
                jobs_res.append(_job(0, uids[0]))
            except BiliApiError as e:
                failed[int(uids[0])] = str(e)
        else:
            jobs_res = []
            with ThreadPoolExecutor(max_workers=3) as ex:
                futs = {ex.submit(_job, i, u): u for i, u in enumerate(uids)}
                for fut, u in futs.items():
                    try:
                        jobs_res.append(fut.result())
                    except BiliApiError as e:
                        failed[int(u)] = str(e)
        for u, info in jobs_res:
            results[int(u)] = info
        return results, failed

    def get_status_by_uids(self, uids: list[int], cached_profiles: dict | None = None) -> tuple[dict, dict]:
        rt0 = time.perf_counter()
        res, failed = self._get_status_by_uids_impl(uids, cached_profiles)
        mode = self.last_mode or "batch"
        self._record_round(rt0, "fallback" if mode == "fallback" else "batch")
        return res, failed

    def _get_status_by_uids_impl(self, uids: list[int], cached_profiles: dict | None = None) -> tuple[dict, dict]:
        """返回 (results_map, failed_map)。单批失败只影响该批 UID，自动熔断降级保证可用性。"""
        unique = []
        for u in uids:
            u = int(u)
            if u not in unique:
                unique.append(u)
        if not unique:
            return {}, {}
        self.last_error = ""
        now = time.time()

        # 熔断冷却期内直接使用免登录降级通道
        with self._lock:
            cooldown_active = now < self.batch_cooldown_until
        if cooldown_active:
            with self._lock:
                self.last_mode = "fallback"
            res, failed = self._fallback_by_uids(unique, cached_profiles)
            self.last_error = "; ".join(sorted(set(str(v) for v in failed.values()))) if failed else ""
            return res, failed

        chunks = [unique[i:i + self.batch_size] for i in range(0, len(unique), self.batch_size)]
        results = {}
        failed_chunks_uids = []
        chunk_errors: dict[int, str] = {}
        rate_limit_hit = False

        if len(chunks) > 1:
            with ThreadPoolExecutor(max_workers=min(3, len(chunks))) as ex:
                futs = {ex.submit(self._fetch_chunk, c): c for c in chunks}
                for fut, c in futs.items():
                    try:
                        results.update(fut.result())
                    except BiliApiError as e:
                        failed_chunks_uids.extend(c)
                        for u in c:
                            chunk_errors[int(u)] = str(e)
                        if e.rate_limited or e.status_code in (412, 429):
                            rate_limit_hit = True
        else:
            try:
                results.update(self._fetch_chunk(chunks[0]))
            except BiliApiError as e:
                failed_chunks_uids.extend(chunks[0])
                for u in chunks[0]:
                    chunk_errors[int(u)] = str(e)
                if e.rate_limited or e.status_code in (412, 429):
                    rate_limit_hit = True

        if rate_limit_hit:
            # 批量触发风控：熔断冷却（10 分钟起翻倍，上限 60 分钟），对失败批次无缝走降级查询
            with self._lock:
                self._ban_streak += 1
                streak = self._ban_streak
                cooldown = min(3600, 600 * (2 ** min(streak - 1, 3)))
                self.batch_cooldown_until = now + cooldown
            logger.warning("批量接口触发风控，进入熔断冷却 %d 秒并自动切换免登录降级接口", cooldown)
            fb_res, fb_failed = self._fallback_by_uids(failed_chunks_uids, cached_profiles)
            results.update(fb_res)
            failed = fb_failed
            with self._lock:
                self.last_mode = "mixed" if results else "fallback"
        else:
            with self._lock:
                self._ban_streak = 0
            failed = {int(u): chunk_errors.get(int(u), "批量接口请求失败") for u in failed_chunks_uids if int(u) not in results}
            with self._lock:
                self.last_mode = "batch_partial" if failed else "batch"

        # 正常批量下未返回的 UID 单独复核（无直播间或特殊状态），不误判下播
        if not failed_chunks_uids or results:
            missing = [u for u in unique if u not in results and u not in failed and u not in failed_chunks_uids]
            for u in missing:
                try:
                    info = self.master_info(u)
                    results[u] = {
                        "uid": u, "room_id": int(info.get("room_id") or 0), "short_id": 0,
                        "uname": info.get("uname") or "", "name": info.get("uname") or "",
                        "face": info.get("face") or "", "title": "", "live_status": -1, "start_ts": 0.0,
                    }
                except BiliApiError as e:
                    failed[u] = f"批量未返回该UID，复核失败: {e}"

        self.last_error = "; ".join(sorted(set(str(v) for v in failed.values()))) if failed else ""
        return results, failed

    def room_init(self, room_id: int) -> dict:
        data = self._request_json("GET", ROOM_INIT_URL, params={"id": int(room_id)})
        return data.get("data") or {}

    def master_info(self, uid: int) -> dict:
        data = self._request_json("GET", MASTER_INFO_URL, params={"uid": int(uid)})
        d = data.get("data") or {}
        info = d.get("info") or {}
        return {
            "uid": int(info.get("uid") or uid),
            "uname": info.get("uname") or "",
            "face": str(info.get("face") or "").replace("http://", "https://"),
            "room_id": int(d.get("room_id") or 0),
        }

    def resolve_input(self, text: str) -> dict:
        """支持 UID、直播间号、个人主页链接、直播间链接。"""
        text = (text or "").strip()
        if not text:
            raise BiliApiError("请输入 UID、直播间号或链接")
        kind = None
        num = None
        m = re.search(r"space\.bilibili\.com/(\d+)", text, re.I)
        if m:
            kind, num = "uid", int(m.group(1))
        if kind is None:
            m = re.search(r"live\.bilibili\.com/(?:blanc/)?(\d+)", text, re.I)
            if m:
                kind, num = "room", int(m.group(1))
        if kind is None:
            m = re.search(r"[?&](?:mid|uid)=(\d+)", text)
            if m:
                kind, num = "uid", int(m.group(1))
            else:
                m2 = re.search(r"[?&]room_id=(\d+)", text)
                if m2:
                    kind, num = "room", int(m2.group(1))
        if kind is None:
            if re.fullmatch(r"\d{4,}", text):
                kind, num = "auto", int(text)
            else:
                raise BiliApiError("无法识别输入，请使用 UID、纯数字房间号、space.bilibili.com 或 live.bilibili.com 链接")

        if kind == "uid":
            return self._resolve_by_uid(num)
        if kind == "room":
            return self._resolve_by_room(num)
        # auto：纯数字优先按直播间号解析（room_init 会把短号/长号归一到主播的标准房间），
        # 查无此房间时再按 UID 解析。不能先拿数字去当 UID 批量查——房间号经常与陌生人的 UID 数值相同，
        # 若先匹配 UID 会把粘贴房间号的用户错误导到另一个主播直播间。
        try:
            return self._resolve_by_room(num)
        except BiliApiError:
            return self._resolve_by_uid(num)

    def _resolve_by_uid(self, uid: int) -> dict:
        try:
            res = self._fetch_chunk([int(uid)])
            if int(uid) in res:
                return res[int(uid)]
        except BiliApiError:
            pass
        # 降级/兜底：Master/info + 降级状态查询
        mi = self.master_info(int(uid))
        cached = {"name": mi.get("uname") or "", "face": mi.get("face") or ""}
        try:
            info = self._fallback_single(int(uid), cached, False)
            return info
        except BiliApiError:
            return {
                "uid": int(mi["uid"]), "room_id": int(mi.get("room_id") or 0), "short_id": 0,
                "uname": mi.get("uname") or "", "name": mi.get("uname") or "", "face": mi.get("face") or "",
                "title": "", "live_status": -1, "start_ts": 0.0,
            }

    def _resolve_by_room(self, room_no: int) -> dict:
        ri = self.room_init(int(room_no))
        real_uid = int(ri.get("uid") or 0)
        if real_uid <= 0:
            raise BiliApiError(f"未找到直播间 {room_no} 对应的主播")
        return self._resolve_by_uid(real_uid)

    def cache_avatar(self, face_url: str, avatar_dir: str, uid: int, size: int = 96) -> str:
        """下载并缩放头像到本地缓存，返回本地路径（失败返回空字符串，不影响主流程）。"""
        if not face_url:
            return ""
        os.makedirs(avatar_dir, exist_ok=True)
        h = hashlib.md5(face_url.encode("utf-8")).hexdigest()[:10]
        dest = os.path.join(avatar_dir, f"{uid}_{h}.jpg")
        if os.path.exists(dest) and os.path.getsize(dest) > 0:
            return dest
        try:
            r = self._get_session().get(face_url, timeout=(5, 8), headers={"Referer": "https://www.bilibili.com/"})
            if r.status_code != 200:
                return ""
            tmp = dest + ".tmp"
            with open(tmp, "wb") as f:
                f.write(r.content)
            from PIL import Image
            with Image.open(tmp) as im:
                im = im.convert("RGB").resize((size, size), Image.LANCZOS)
                im.save(dest, "JPEG", quality=85)
            os.remove(tmp)
            return dest
        except Exception as e:
            logger.debug("头像缓存失败 uid=%s: %s", uid, e)
            return ""
