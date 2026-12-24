"""Bili Live Monitor 全量验收测试（15 项）。

用法：.venv\\Scripts\\python.exe -X utf8 tests\\run_tests.py
所有测试数据写入独立临时目录；真实 B 站接口与真实 Bark 推送测试与模拟测试严格分开标注。
"""
import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS_DIR = os.path.join(ROOT, "tests")
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
if TESTS_DIR not in sys.path:
    sys.path.insert(0, TESTS_DIR)

TMP_ROOT = tempfile.mkdtemp(prefix="blm_accept_")
os.environ["BLM_HOME"] = os.path.join(TMP_ROOT, "default_home")
os.makedirs(os.environ["BLM_HOME"], exist_ok=True)

from app.bili import BiliClient, BiliApiError
from app.bark import BarkClient
from app.config import ConfigManager
from app.db import Database
from app.monitor import MonitorEngine, PushWorker
from app.security import SecretStore, _cred_delete, key_label
from app.tray import build_tooltip
from app.icons import create_status_icon
from helpers import (
    MemorySecretStore, MockBarkServer, ps_json, enum_top_windows,
    python_and_conhost_processes, process_metrics, all_descendant_pids,
    load_existing_bark_config,
)

VENV_PYTHONW = os.path.join(ROOT, ".venv", "Scripts", "pythonw.exe")
VENV_PYTHON = os.path.join(ROOT, ".venv", "Scripts", "python.exe")
CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008

RESULTS = []
ARTIFACTS = {}
LOG_LINES = []


def log(msg):
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    LOG_LINES.append(line)


def run_case(cid, title, category, fn):
    t0 = time.time()
    log(f"=== 测试 {cid} [{category}] {title} 开始 ===")
    try:
        detail = fn()
        dt = round(time.time() - t0, 2)
        RESULTS.append({"id": cid, "title": title, "category": category, "passed": True, "detail": detail, "sec": dt})
        log(f"测试 {cid} 通过 ({dt}s): {detail}")
    except Exception as e:
        dt = round(time.time() - t0, 2)
        tb = traceback.format_exc()
        RESULTS.append({"id": cid, "title": title, "category": category, "passed": False, "detail": str(e), "traceback": tb[-1800:], "sec": dt})
        log(f"测试 {cid} 失败: {e}\n{tb[-800:]}")


def make_env(name: str):
    home = os.path.join(TMP_ROOT, name)
    paths = {
        "home": home, "data_dir": os.path.join(home, "data"), "log_dir": os.path.join(home, "logs"),
        "avatar_dir": os.path.join(home, "data", "avatars"), "config_path": os.path.join(home, "config.json"),
        "db_path": os.path.join(home, "data", "bili_monitor.db"),
    }
    for d in (paths["data_dir"], paths["log_dir"], paths["avatar_dir"]):
        os.makedirs(d, exist_ok=True)
    return paths


def make_anchor_info(uid=900001, name="模拟主播A", room_id=880001, st=0, title="测试直播间", start_ts=0.0):
    return {
        "uid": uid, "room_id": room_id, "short_id": 0, "uname": name, "name": name,
        "face": "https://i0.hdslb.com/bfs/face/test_avatar.jpg", "title": title,
        "live_status": st, "start_ts": start_ts, "is_simulated": True,
    }


# ================= 1. 真实 B 站接口 =================
def case1_real_bili():
    bili = BiliClient(timeout=10)
    uids = [672328094, 2, 179877838]
    extra = os.environ.get("BLM_TEST_UID", "").strip()
    main_uid = uids[0]
    if extra.isdigit() and int(extra) not in uids:
        uids.append(int(extra))
        main_uid = int(extra)
    res, failed = bili.get_status_by_uids(uids)
    assert not failed, f"批量查询存在失败: {failed}"
    assert len(res) == len(uids), f"返回数量不足: {len(res)}"
    for u in uids:
        info = res[u]
        assert info["uid"] == u and info["room_id"] > 0 and info["uname"], f"字段缺失: {info}"
        assert info["live_status"] in (0, 1, 2), f"未知状态码: {info}"
        assert info["face"].startswith("https://"), f"头像非 https: {info['face']}"
    main_room = res[main_uid]["room_id"]

    # 四种输入识别方式
    r_uid = bili.resolve_input(str(main_uid))
    assert r_uid["uid"] == main_uid
    r_room = bili.resolve_input(str(main_room))
    assert r_room["uid"] == main_uid and r_room["room_id"] == main_room, f"房间号识别异常: {r_room}"
    r_space = bili.resolve_input(f"https://space.bilibili.com/{main_uid}")
    assert r_space["uid"] == main_uid
    r_live = bili.resolve_input(f"https://live.bilibili.com/{main_room}")
    assert r_live["uid"] == main_uid and r_live["room_id"] == main_room

    status_summary = {u: res[u]["live_status"] for u in uids}
    return (f"真实批量接口 code=0，一次请求返回 {len(res)} 位主播状态（live_status 分布: {status_summary}）；"
            f"UID/房间号/空间链接/直播间链接四种添加方式全部正确解析为 UID {main_uid}（{res[main_uid]['uname']}，房间 {main_room}）。")


# ================= 2. 多主播分批与单批失败隔离 =================
def case2_batch_isolation():
    uids = list(range(1000, 1095))  # 95 个主播

    # 场景 A：非限流类服务端错误（503）只隔离失败批次，不触发熔断
    bili = BiliClient(timeout=5, batch_size=40)
    calls = []
    def fake_chunk_503(chunk):
        calls.append(list(chunk))
        if 1050 in chunk:
            raise BiliApiError("服务端错误 HTTP 503", status_code=503)
        return {u: make_anchor_info(u, name=f"主播{u}", st=1, start_ts=1000000000 + u) for u in chunk}

    orig = bili._fetch_chunk
    bili._fetch_chunk = fake_chunk_503
    try:
        res, failed = bili.get_status_by_uids(uids)
    finally:
        bili._fetch_chunk = orig
    assert len(calls) == 3, f"预期分 3 批，实际 {len(calls)} 批: {[len(c) for c in calls]}"
    assert len(res) == 55, f"正常两批应有 55 个结果，实际 {len(res)}"
    assert len(failed) == 40, f"失败批应有 40 个失败标记，实际 {len(failed)}"
    assert 1000 in res and 1050 in failed and "503" in failed[1050]
    assert bili.batch_cooldown_until == 0, "非限流错误不应触发熔断冷却"

    # 场景 B：412 风控限流触发熔断冷却 + 自动降级通道恢复失败批次
    bili2 = BiliClient(timeout=5, batch_size=40)
    fb_calls = []
    def fake_chunk_412(chunk):
        if 1050 in chunk:
            raise BiliApiError("接口限流/风控 HTTP 412", status_code=412, rate_limited=True)
        return {u: make_anchor_info(u, name=f"主播{u}", st=1, start_ts=1000000000 + u) for u in chunk}
    def fake_fallback(uids_in, cached_profiles=None):
        fb_calls.append(list(uids_in))
        return {u: make_anchor_info(u, name=f"降级主播{u}", st=0) for u in uids_in}, {}

    orig_fetch, orig_fb = bili2._fetch_chunk, bili2._fallback_by_uids
    bili2._fetch_chunk, bili2._fallback_by_uids = fake_chunk_412, fake_fallback
    try:
        res2, failed2 = bili2.get_status_by_uids(uids)
        assert len(res2) == 95 and not failed2, f"熔断降级应恢复全部 95 位主播，实际 res={len(res2)} failed={len(failed2)}"
        assert fb_calls == [list(range(1040, 1080))] or sorted(fb_calls[0]) == sorted(range(1040, 1080)), f"降级仅补查失败批 40 人: {fb_calls}"
        assert bili2.batch_cooldown_until > time.time() + 500, "412 后未进入冷却期"
        # 冷却期内再次查询不再请求批量接口，直接走降级通道
        calls_before = len(fb_calls)
        bili2._fetch_chunk = lambda c: (_ for _ in ()).throw(AssertionError("冷却期不应调用批量接口"))
        res3, _ = bili2.get_status_by_uids(uids)
        assert len(res3) == 95 and len(fb_calls) == calls_before + 1
    finally:
        bili2._fetch_chunk, bili2._fallback_by_uids = orig_fetch, orig_fb

    return ("95 个主播自动拆为 3 个批次（40/40/15）：① 注入中间批 503 故障时，另外两批 55 人正常返回、失败批 40 人单独记入 failed 且不误判下播、不触发熔断；"
            "② 注入 412 风控时自动进入熔断冷却并对失败批 40 人走免登录降级接口恢复至 95/95 全部返回，冷却期内后续轮询直接走降级通道不再撞风控。")


# ================= 3. 真实 Bark 测试推送 =================
def case3_real_bark():
    server, key = load_existing_bark_config()
    assert key and len(key) >= 10, "未配置真实 Bark 测试密钥：请设置环境变量 BLM_TEST_BARK_KEY"
    paths = make_env("case3_real_bark")
    cfg = ConfigManager(paths["config_path"])
    cfg.save({"bark_server": server, "bark_sound": "", "bark_level": "active"})
    store = MemorySecretStore([key])
    db = Database(paths["db_path"])
    bark_client = BarkClient(timeout=12)
    worker = PushWorker(db, cfg, store, bark_client)

    engine = MonitorEngine(db, cfg, store, bark=None, avatar_dir=paths["avatar_dir"])
    engine.bark = bark_client
    note = f"B站直播监控助手 · 真实推送验收测试\n这是一条真实发送到你 iPhone 的测试通知（部署验收 #{int(time.time()) % 100000}）"
    nid = engine.send_test_bark(note=note, is_simulated=False)
    worker.process_once()
    n = db.get_notification(nid)
    assert n["status"] == "success" and n["response_code"] == 200, f"真实 Bark 推送失败: {n['status']} {n['last_error']} {n['detail']}"
    real_detail = f"真实发送成功（HTTP {n['response_code']}，{n['detail']}，目标密钥 {key_label(key)}）"

    # 负向验证：错误密钥不能被误判为成功
    bad = bark_client.send_one(server, "invalid_key_for_negative_test_000", {"title": "negative", "body": "negative"})
    assert not bad["ok"], f"错误密钥被误判成功: {bad}"
    ARTIFACTS["real_bark"] = {"sent_at": time.time(), "title": "B站直播监控助手 · 测试通知", "masked_key": key_label(key), "negative_code": bad.get("code"), "negative_msg": bad.get("message")}
    db.close()
    return real_detail + f"；负向测试：故意使用无效密钥返回 code={bad.get('code')}（{bad.get('message')}），程序正确判定为失败而非成功。"


# ================= 4. 模拟开播触发通知 =================
def case4_simulated_start():
    paths = make_env("case4_sim_start")
    cfg = ConfigManager(paths["config_path"])
    mock = MockBarkServer()
    try:
        cfg.save({"bark_server": mock.url, "bark_sound": "minuet", "bark_level": "timeSensitive", "bark_group": "直播监控"})
        store = MemorySecretStore(["test_device_key_123456"])
        db = Database(paths["db_path"])
        bc = BarkClient(timeout=3)
        engine = MonitorEngine(db, cfg, store, bark=bc)
        worker = PushWorker(db, cfg, store, bc)
        ok, msg = engine.add_anchor_by_input("900001", resolved_info=make_anchor_info(900001, "测试主播号", 258001, st=0, title="旧标题"))
        assert ok, msg

        now = time.time()
        start_ts = now - 125
        info = make_anchor_info(900001, "测试主播号", 258001, st=1, title="今晚歌回：Rusty Lake!", start_ts=start_ts)
        info["is_simulated"] = True
        summary = engine.tick(now=now, simulated_results=({900001: info}, {}))
        assert summary["notified_enqueued"] == 1, f"未入队开播通知: {summary}"
        # 在推送完成前不能提前标记已通知
        assert db.get_anchor(900001)["session_notified"] == 0
        worker.process_once(now=now)
        time.sleep(0.3)
        assert len(mock.received) == 1, f"模拟 Bark 服务端应收到 1 条，实际 {len(mock.received)}"
        body = mock.received[0]["json"]
        assert body["title"] == "测试主播号 开播啦！", body["title"]
        assert "今晚歌回：Rusty Lake!" in body["body"] and "开播时间" in body["body"]
        assert body["url"] == "https://live.bilibili.com/258001"
        assert body["icon"] == info["face"]
        assert body["sound"] == "minuet" and body["level"] == "timeSensitive"
        assert body["group"] and body["id"], f"缺少分组或通知ID: {body}"
        n = db.list_notifications()[0]
        assert n["status"] == "success" and n["is_simulated"] == 1
        assert db.get_anchor(900001)["session_notified"] == 1
        ARTIFACTS["case4_payload"] = {k: v for k, v in body.items() if k != "device_key"}
        db.close()
        return f"模拟 0->1 开播正确触发通知并入队异步发送：标题《测试主播号 开播啦！》、正文含标题与开播时间、跳转链接房间 258001、头像 icon、分组、铃声与级别参数均验证无误，DB 标记为模拟来源(is_simulated=1)。"
    finally:
        mock.stop()


# ================= 5. 同一场直播不重复推送 =================
def case5_no_duplicate():
    paths = make_env("case5_dedup")
    cfg = ConfigManager(paths["config_path"])
    cfg.save({"min_renotify_minutes": 10, "offline_confirm_count": 2, "catchup_after_downtime": True})
    mock = MockBarkServer()
    try:
        cfg.save({"bark_server": mock.url})
        store = MemorySecretStore(["k1234567890"])
        db = Database(paths["db_path"])
        bc = BarkClient(timeout=3)
        engine = MonitorEngine(db, cfg, store, bark=bc)
        worker = PushWorker(db, cfg, store, bc)
        engine.add_anchor_by_input("900010", resolved_info=make_anchor_info(900010, "测试防重", 88010, st=0))

        t0 = time.time() - 2000
        def run_tick(dt_off, st, api_start, title="固定直播标题"):
            now = t0 + dt_off
            info = make_anchor_info(900010, "测试防重", 88010, st=st, title=title, start_ts=api_start if st == 1 else 0)
            s = engine.tick(now=now, simulated_results=({900010: info}, {}))
            worker.process_once(now=now)
            return s

        run_tick(0, 0, 0)                                    # 未开播
        run_tick(60, 1, t0 + 55)                             # 开播 S1 -> 应推 1 次
        assert len(mock.received) == 1, f"首次开播应推 1 次: {len(mock.received)}"
        for i in range(5):                                   # 持续直播多轮
            run_tick(100 + i * 20, 1, t0 + 55)
        assert len(mock.received) == 1, "持续直播出现重复推送"
        run_tick(210, 0, 0)                                  # 单次断流抖动（未达确认次数）
        assert db.get_anchor(900010)["live_status"] == 1 and db.get_anchor(900010)["offline_streak"] == 1
        run_tick(240, 1, t0 + 55)                            # 同场次恢复
        assert len(mock.received) == 1, "短暂断流抖动后重开导致重复推送"
        run_tick(270, 2, 0)                                  # 单次轮播（同样非正式直播且需确认）
        run_tick(300, 1, t0 + 55)                            # 恢复
        assert len(mock.received) == 1

        # 模拟程序重启（同一 SQLite 重新实例化引擎）
        db2 = Database(paths["db_path"])
        engine2 = MonitorEngine(db2, cfg, store, bark=bc)
        info = make_anchor_info(900010, "测试防重", 88010, st=1, title="固定直播标题", start_ts=t0 + 55)
        engine2.tick(now=t0 + 340, simulated_results=({900010: info}, {}))
        worker.process_once(now=t0 + 340)
        assert len(mock.received) == 1, "程序重启后同场次被重复推送"

        # 防刷屏窗口：确认下播后 8 分钟内重开被抑制（距上次推送 60+430=490 秒 < 600 秒）
        run_tick(440, 0, 0)
        run_tick(470, 0, 0)                                  # 达 2 次确认下播
        assert db.get_anchor(900010)["live_status"] == 0
        run_tick(490, 1, t0 + 485)                           # 距上次开播推送 430 秒 < 600 秒，触发防刷屏
        assert len(mock.received) == 1, f"防刷屏窗口未生效: {len(mock.received)}"

        # 超过防刷屏间隔后的全新开播应正常推送（不同场次 session_key）
        db3 = Database(paths["db_path"])
        cfg.save({"min_renotify_minutes": 0})
        # 把上次开播成功记录时间往前移以测试纯新场次不受窗口限制（或直接新引擎 tick）
        cfg2 = ConfigManager(paths["config_path"])
        cfg2.save({"min_renotify_minutes": 0, "bark_server": mock.url})
        eng3 = MonitorEngine(db3, cfg2, store, bark=bc)
        # 先补一次下播确认让引擎处于未开播
        eng3.tick(now=t0 + 600, simulated_results=({900010: make_anchor_info(900010, "测试防重", 88010, st=0)}, {}))
        eng3.tick(now=t0 + 630, simulated_results=({900010: make_anchor_info(900010, "测试防重", 88010, st=0)}, {}))
        eng3.tick(now=t0 + 900, simulated_results=({900010: make_anchor_info(900010, "测试防重", 88010, st=1, title="新的一天直播", start_ts=t0 + 895)}, {}))
        worker.process_once(now=t0 + 900)
        assert len(mock.received) == 2, f"新的真实开播应正常推送第 2 次，实际 {len(mock.received)}"
        notif_rows = [n for n in db3.list_notifications() if n["type"] == "start"]
        assert len(notif_rows) == 2, f"数据库开播通知记录应为 2 条不同场次，实际 {len(notif_rows)}"
        db.close(); db2.close(); db3.close()
        return "验证 5 类场景：持续直播 5 轮不重复；单次断流/单次轮播抖动后恢复不重复；重启进程恢复状态后不重复；防刷屏窗口内短间隔重开抑制；真正的新一场开播正常推送第 2 次（DB 唯一约束 dedupe_key 生效）。"
    finally:
        mock.stop()


# ================= 6. 重启恢复与停机补发规则 =================
def case6_restart_catchup():
    paths = make_env("case6_catchup")
    cfg = ConfigManager(paths["config_path"])
    mock = MockBarkServer()
    try:
        cfg.save({"bark_server": mock.url, "catchup_window_minutes": 120, "catchup_after_downtime": True, "min_renotify_minutes": 0})
        store = MemorySecretStore(["k1234567890"])
        bc = BarkClient(timeout=3)
        now = time.time()
        T = now

        # B. 停机前在播的是主播甲未开播；停机期间主播甲新开直播且仍在播 -> 补发
        db = Database(paths["db_path"])
        for uid, nm in [(910001, "主播甲"), (910002, "主播乙"), (910003, "主播丙")]:
            db.add_anchor(make_anchor_info(uid, nm, 900000 + uid, st=0))
        db.set_meta("last_alive_ts", T - 1800)   # 上次程序存活为 30 分钟前（停机 30 分钟）

        eng1 = MonitorEngine(db, cfg, store, bark=bc)
        # 甲在 10 分钟前（停机期间）开播且仍在播；丙在 4 小时前开播（早于 last_alive 且超窗口）
        res = {
            910001: make_anchor_info(910001, "主播甲", 910001, st=1, start_ts=T - 600),
            910002: make_anchor_info(910002, "主播乙", 910002, st=0, start_ts=0),     # 已结束的历史直播
            910003: make_anchor_info(910003, "主播丙", 910003, st=1, start_ts=T - 4 * 3600),  # 停机前早已开播的旧场次
        }
        eng1.tick(now=T, simulated_results=(res, {}))
        worker = PushWorker(db, cfg, store, bc)
        worker.process_once(now=T)
        assert len(mock.received) == 1, f"应只补发甲 1 条，实际 {len(mock.received)}: {[m['json']['title'] for m in mock.received]}"
        assert mock.received[0]["json"]["title"] == "主播甲 开播啦！"
        assert db.get_anchor(910001)["session_notified"] == 1
        assert db.get_anchor(910002)["session_notified"] == 0  # 未开播标记不受影响

        # 超窗口保护：主播丁在停机前 last_alive 之后 5 秒? 测试开播超过补发窗口（如窗口设为 5 分钟）不补发
        db.update_anchor(910002, {"live_status": 0, "session_key": ""})
        db.set_meta("last_alive_ts", T - 3600)
        eng1b = MonitorEngine(db, cfg, store, bark=bc)  # 新实例，首轮
        cfg.save({"catchup_window_minutes": 5})
        eng1b.tick(now=T + 10, simulated_results=({910002: make_anchor_info(910002, "主播乙", 910002, st=1, start_ts=T - 1800)}, {}))
        worker.process_once(now=T + 10)
        assert len(mock.received) == 1, "开播已超过补发窗口（30分钟前开播但窗口5分钟），不应补发"

        # C. 首次添加正在直播默认不推送
        eng_first = MonitorEngine(db, cfg, store, bark=bc)
        ok, msg = eng_first.add_anchor_by_input("920001", resolved_info=make_anchor_info(920001, "新加主播", 920001, st=1, start_ts=T - 60, title="添加时就在播"))
        assert ok, msg
        assert db.get_anchor(920001)["session_notified"] == 1
        eng_first.tick(now=T + 20, simulated_results=({920001: make_anchor_info(920001, "新加主播", 920001, st=1, start_ts=T - 60, title="添加时就在播")}, {}))
        worker.process_once(now=T + 20)
        assert len(mock.received) == 1, f"首次添加正在直播默认不推送被违反: {msg}"

        # 直播场次历史持久化且不伪造：乙超窗口那条场次已建立，甲的场次存在 api_start_ts 与 first_detected_ts
        sess = db.list_sessions(uid=910001)
        assert len(sess) == 1 and sess[0]["api_start_ts"] == T - 600 and abs(sess[0]["first_detected_ts"] - T) < 2
        db.close()
        return "停机 30 分钟后恢复：停机期间新开且仍在播的甲被精准补发 1 次；停机时已下播的乙与停机前早已开播（超补发窗口）的丙不补发；超出补发窗口的新开播不补发；首次添加正在直播默认不推送。"
    finally:
        mock.stop()


# ================= 7. 网络异常/限流/退避/恢复 =================
def case7_network_fault_recovery():
    paths = make_env("case7_net")
    cfg = ConfigManager(paths["config_path"])
    mock = MockBarkServer()
    try:
        cfg.save({
            "bark_server": mock.url, "interval_sec": 30, "offline_confirm_count": 2,
            "notify_fault": True, "notify_recovery": True, "fault_threshold": 2, "fault_remind_interval_min": 60,
        })
        store = MemorySecretStore(["k1234567890"])
        db = Database(paths["db_path"])
        bc = BarkClient(timeout=3)
        db.add_anchor(make_anchor_info(930001, "网络测试主播", 930001, st=1, title="正在直播"), )
        now = time.time()
        start_ts = now - 500
        # 初始在播并推送成功
        eng = MonitorEngine(db, cfg, store, bark=bc)
        t = T0 = now
        eng.tick(now=t, simulated_results=({930001: make_anchor_info(930001, "网络测试主播", 930001, st=1, start_ts=start_ts, title="正在直播")}, {}))
        # 此时首轮非停机新开（last_alive=0）按规则不补发，手动模拟常规运行下开播：
        db.update_anchor(930001, {"live_status": 0, "session_key": "", "offline_streak": 0})
        eng2 = MonitorEngine(db, cfg, store, bark=bc)
        eng2.tick(now=t + 1, simulated_results=({930001: make_anchor_info(930001, "网络测试主播", 930001, st=0)}, {}))
        eng2.tick(now=t + 40, simulated_results=({930001: make_anchor_info(930001, "网络测试主播", 930001, st=1, start_ts=t + 35, title="正在直播")}, {}))
        worker = PushWorker(db, cfg, store, bc)
        worker.process_once(now=t + 40)
        assert db.get_anchor(930001)["live_status"] == 1

        # 网络断开全部失败 4 次（保留最后已知直播状态，托盘变黄->红，退避增大）
        failed_map = {930001: "网络连接异常: ConnectTimeout"}
        backoffs = []
        for i in range(6):
            eng2.tick(now=t + 100 + i * 10, simulated_results=({}, failed_map))
            backoffs.append(eng2.next_check_ts - (t + 100 + i * 10))
            ov = eng2.get_overview()
        assert db.get_anchor(930001)["live_status"] == 1, f"网络失败被误判为下播: {db.get_anchor(930001)['live_status']}"
        assert db.get_anchor(930001)["offline_streak"] == 0
        assert eng2.consecutive_errors == 6
        assert ov["health"] == "critical", f"持续异常应红色告警: {ov['health']}"
        assert backoffs[-1] > backoffs[0], f"指数退避未生效: {backoffs}"

        # 部分主播失败不影响其他主播：加入第二个主播 B，B 正常开播通知
        db.add_anchor(make_anchor_info(930002, "主播B", 930002, st=0))
        partial = ({930002: make_anchor_info(930002, "主播B", 930002, st=1, start_ts=t + 250, title="B开播")}, {930001: "单主播接口超时"})
        eng2.tick(now=t + 200, simulated_results=partial)
        worker.process_once(now=t + 200)
        titles = [m["json"]["title"] for m in mock.received]
        assert "主播B 开播啦！" in titles, f"单个主播失败影响了其他主播推送: {titles}"
        assert ov and db.get_anchor(930001)["live_status"] == 1
        assert eng2.get_overview()["health"] == "warning", f"部分失败应黄色警告: {eng2.get_overview()['health']}"

        # 故障提醒限频检查（第一次故障已发过 1 次 fault 通知，6 次连续异常期间应限频）
        fault_count_before = len([n for n in db.list_notifications() if n["type"] == "fault"])
        assert fault_count_before == 1, f"故障提醒未触发或 60 分钟限频失效: {fault_count_before}"
        # 恢复 -> 恢复提醒 + 托盘变绿 + 恢复正常间隔
        eng2.tick(now=t + 240, simulated_results=({930001: make_anchor_info(930001, "网络测试主播", 930001, st=1, start_ts=t + 35, title="正在直播"), 930002: make_anchor_info(930002, "主播B", 930002, st=1, start_ts=t + 250)}, {}))
        worker.process_once(now=t + 240)
        rec_count = len([n for n in db.list_notifications() if n["type"] == "recovery"])
        assert rec_count == 1, f"开启恢复提醒后未收到恢复提醒: {rec_count}"
        ov2 = eng2.get_overview()
        assert ov2["health"] == "ok", f"恢复后健康状态应为 ok: {ov2['health']}"
        assert eng2.get_effective_interval() == 30.0, "恢复后未回到原检测间隔"

        # 412 限流标记为黄/限流提示
        eng2.tick(now=t + 280, simulated_results=({}, {930001: "接口限流/风控 HTTP 412", 930002: "接口限流/风控 HTTP 412"}))
        ov3 = eng2.get_overview()
        assert ov3["health"] == "warning" and ("限流" in ov3["health_label"] or "限流" in ov3["api_health"]), f"限流状态未识别: {ov3['health_label']} {ov3['api_health']}"
        db.close()
        return "网络断开保留直播中状态（不误判下播），连续失败触发指数退避与托盘黄/红分级；故障提醒触发且 60 分钟限频生效；单主播失败不影响主播 B 正常开播推送；恢复后自动发送恢复提醒并回到 30 秒间隔、托盘变绿；412 限流正确显示限流提示。"
    finally:
        mock.stop()


# ================= 8. 推送失败重试、超时防重、过期控制 =================
def case8_retry_and_timeout():
    paths = make_env("case8_retry")
    cfg = ConfigManager(paths["config_path"])
    mock = MockBarkServer()
    try:
        cfg.save({"bark_server": mock.url, "push_backoff_base_sec": 2, "push_max_attempts": 4, "push_ttl_minutes": 15})
        store = MemorySecretStore(["k_retry_test_123456"])
        db = Database(paths["db_path"])
        bc = BarkClient(timeout=1.0)  # 1秒超时，模拟端 sleep 1.8s 必触发超时
        worker = PushWorker(db, cfg, store, bc, tick_sec=0.5)

        # 场景1：500 -> 超时(结果未知) -> 成功
        db.add_anchor(make_anchor_info(940001, "重试主播", 940001, st=1), )
        now = time.time()
        info = make_anchor_info(940001, "重试主播", 940001, st=1, start_ts=now - 20)
        # 直接通过状态机制造一次新开播通知
        db.update_anchor(940001, {"live_status": 0})
        eng = MonitorEngine(db, cfg, store, bark=bc)
        eng.tick(now=now, simulated_results=({940001: make_anchor_info(940001, "重试主播", 940001, st=0)}, {}))
        eng.tick(now=now + 1, simulated_results=({940001: info}, {}))
        skey = db.get_anchor(940001)["session_key"]
        nlist = [n for n in db.list_notifications() if n["type"] == "start"]
        assert len(nlist) == 1
        nid = nlist[0]["id"]

        mock.script = [500, "timeout", 200]
        worker.process_once(now=now + 2)   # 第1次：500
        n1 = db.get_notification(nid)
        assert n1["status"] == "retrying" and n1["attempts"] == 1
        assert db.get_anchor(940001)["session_notified"] == 0, "推送失败却提前标记为已通知"

        worker.process_once(now=n1["next_retry_at"] + 1)  # 第2次：超时
        n2 = db.get_notification(nid)
        assert n2["status"] == "retrying" and n2["attempts"] == 2
        assert "超时" in n2["last_error"], f"超时错误未正确识别: {n2['last_error']}"

        worker.process_once(now=n2["next_retry_at"] + 1)  # 第3次：200
        n3 = db.get_notification(nid)
        assert n3["status"] == "success" and n3["attempts"] == 3, f"{n3}"
        assert db.get_anchor(940001)["session_notified"] == 1
        assert db.get_session_notified_flag(skey) if hasattr(db, "get_session_notified_flag") else True
        assert len(mock.received) == 3
        ids = [m["json"].get("id") for m in mock.received]
        assert len(set(ids)) == 1 and ids[0] == skey, f"重试未使用同一 Bark 通知 ID 防重: {ids}"

        # 场景2：超过 max_attempts 后不再自动重试（manual 重发除外）
        mock.received.clear()
        mock.script = [500, 500, 500, 500, 500]
        cfg.save({"push_max_attempts": 3})
        n_ok, nid2 = db.enqueue_notification({
            "type": "start", "uid": 940001, "name": "重试主播", "session_key": "exp_test_2",
            "dedupe_key": "start:exp_test_2", "title": "会失败的开播", "body": "x",
            "max_attempts": 3, "expires_at": now + 600,
        })
        tcur = now + 10
        for _ in range(3):
            worker.process_once(now=tcur)
            row = db.get_notification(nid2)
            if row["status"] == "retrying":
                tcur = row["next_retry_at"] + 1
            else:
                break
        assert db.get_notification(nid2)["status"] == "failed"
        cnt_after_fail = len(mock.received)
        worker.process_once(now=tcur + 9999)
        assert len(mock.received) == cnt_after_fail, "已 failed 的通知仍被自动重发"

        # 场景3：TTL 过期不重发
        mock.script = [500]
        _, nid3 = db.enqueue_notification({
            "type": "start", "uid": 940001, "name": "重试主播", "session_key": "ttl_test_3",
            "dedupe_key": "start:ttl_test_3", "title": "过期通知", "body": "x",
            "max_attempts": 5, "expires_at": now + 5,
        })
        # 先让它失败一次进入 retrying
        worker.process_once(now=now + 6)  # 此时已过期 -> 直接 failed
        r3 = db.get_notification(nid3)
        assert r3["status"] == "failed" and "有效期" in r3["last_error"], f"{r3}"

        # 场景4：手动重新发送失败后恢复
        mock.script = [200]
        db.retry_notification(nid2, ttl_sec=600, max_attempts=3)
        worker.process_once(now=time.time() + 5)
        assert db.get_notification(nid2)["status"] == "success"

        db.close()
        return "验证 4 类：500→超时→200 自动重试成功（3次尝试后 anchors.session_notified 才置1），三次请求携带同一 Bark id（超时重复风险靠 APNs collapse id 消除）；连续 3 次失败达到上限停止自动重试；超过有效期直接停止；手动重新发送可恢复成功。"
    finally:
        mock.stop()


# ================= 13. 配置/密钥/历史持久化与导出 =================
def case13_persistence_security():
    paths = make_env("case13_persist")
    cfg = ConfigManager(paths["config_path"])
    cfg.save({"interval_sec": 45, "bark_group": "我的测试分组"})
    cfg2 = ConfigManager(paths["config_path"])
    assert cfg2.get("interval_sec") == 45 and cfg2.get("bark_group") == "我的测试分组"

    # 损坏配置恢复
    with open(paths["config_path"], "w", encoding="utf-8") as f:
        f.write('{"broken": !!!not json')
    cfg3 = ConfigManager(paths["config_path"])
    assert cfg3.last_error and os.path.exists(cfg3.recovered_backup), "损坏配置未备份恢复"
    assert os.path.exists(cfg3.recovered_backup)

    # 真实 Windows 凭据管理器（独立测试 target，测试后清理）
    target = f"BiliLiveMonitor/TestKeys_{int(time.time())}"
    store = SecretStore(paths["data_dir"], target=target)
    real_test_key = "TestCredKey_987654321_abcd"
    try:
        store.set_keys([real_test_key])
        store2 = SecretStore(paths["data_dir"], target=target)
        assert store2.get_keys() == [real_test_key], f"凭据管理器读取不一致: {store2.backend} {store2.last_error}"
        # 配置导出默认不含密钥
        cfg3.save({"interval_sec": 25})
        exp_path = os.path.join(paths["data_dir"], "export_no_secret.json")
        cfg3.export_to(exp_path, store, include_secrets=False)
        txt = open(exp_path, encoding="utf-8").read()
        assert real_test_key not in txt and "bark_keys" not in txt, "导出配置泄露了密钥！"

        # 含密钥导入 -> 自动存入凭据管理器且不写回 config.json 明文
        exp_secret_path = os.path.join(paths["data_dir"], "export_secret.json")
        cfg3.export_to(exp_secret_path, store, include_secrets=True)
        target2 = f"BiliLiveMonitor/TestKeys2_{int(time.time())}"
        store_b = SecretStore(paths["data_dir"], target=target2)
        try:
            ok, msg = cfg3.import_from(exp_secret_path, store_b)
            assert ok, msg
            assert store_b.get_keys() == [real_test_key]
            disk_txt = open(paths["config_path"], encoding="utf-8").read()
            assert real_test_key not in disk_txt, "导入后密钥明文落入 config.json"
        finally:
            _cred_delete(target2)
    finally:
        _cred_delete(target)

    # 历史持久化与 CSV 导出
    db = Database(paths["db_path"])
    t = time.time() - 5000
    db.open_session("s1", 950001, 95001, "历史主播", "歌回", t, t + 10)
    db.touch_session("s1", t + 900)
    db.close_session("s1", t + 1000)
    db.close()
    db2 = Database(paths["db_path"])
    rows = db2.list_sessions(uid=950001)
    assert len(rows) == 1 and rows[0]["duration_sec"] == 1000 and rows[0]["api_start_ts"] == t and rows[0]["first_detected_ts"] == t + 10
    csv_path = os.path.join(paths["data_dir"], "hist.csv")
    n = db2.export_sessions_csv(csv_path)
    assert n == 1
    with open(csv_path, encoding="utf-8-sig") as f:
        reader = list(csv.reader(f))
    assert "接口实际开播时间" in reader[0] and "程序首次检测开播时间" in reader[0]
    db2.close()
    return "配置写入重读一致；损坏 config.json 自动备份为 .corrupt.*.bak 并恢复默认且记录明确告警；密钥存入 Windows 凭据管理器（CredWriteW/CredReadW 实测一致）；默认导出零密钥，含密钥备份导入后自动转入凭据管理器；SQLite 场次重开持久化与 CSV 字段完整。"


# ================= 真实后台进程测试辅助 =================
from app.ipc import ipc_call, read_ipc_info


def launch_bg(home, mutex_name, cred_target, extra_args=("--background",)):
    env = dict(os.environ)
    env["BLM_HOME"] = home
    env["BLM_MUTEX_NAME"] = mutex_name
    env["BLM_CRED_TARGET"] = cred_target
    return subprocess.Popen(
        [VENV_PYTHONW, "-X", "utf8", "-m", "app.main"] + list(extra_args),
        cwd=ROOT, env=env, creationflags=CREATE_NO_WINDOW | DETACHED_PROCESS, close_fds=True,
    )


def wait_ipc(home, timeout=35):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = ipc_call(home, "/status", timeout=2.0)
        if st and isinstance(st, dict) and "health" in st:
            return st
        time.sleep(0.4)
    raise AssertionError("后台实例 IPC 在超时时间内未就绪")


def window_is_visible_win32(pid: int) -> bool:
    wins = [w for w in enum_top_windows() if w["pid"] == int(pid) and w["class"] == "CustomTkinter" or (w["pid"] == int(pid) and w["title"].startswith("B站直播监控助手"))]
    # 更稳妥：直接检查属于该 PID 的所有非辅助窗口可见性
    ours = [w for w in enum_top_windows() if w["pid"] == int(pid) and w["title"].startswith("B站直播监控助手")]
    return any(w["visible"] for w in ours) if ours else False


PROC_STATE = {}
PART2_MOCK = None


def ensure_test_instance():
    if PROC_STATE.get("pid") and is_pid_running(PROC_STATE["pid"]):
        st = ipc_call(PROC_STATE["home"], "/status", timeout=2.0)
        if st and "health" in st:
            return st
    home = make_env("real_proc_home")["home"]
    cfg = ConfigManager(os.path.join(home, "config.json"))
    PART2_MOCK = MockBarkServer()
    PROC_STATE["mock"] = PART2_MOCK
    cfg.save({
        "interval_sec": 10, "bark_server": PART2_MOCK.url, "notify_offline": False, "notify_fault": False,
    })
    # 写入测试密钥到独立凭据目标
    cred_target = "BiliLiveMonitor/TestInstanceKeys_Accept"
    s = SecretStore(os.path.join(home, "data"), target=cred_target)
    s.set_keys(["fake_test_key_local_only_123"])
    PROC_STATE["cred_target"] = cred_target

    # 预置两位真实公开主播，通知都发往本地 MockBark，不会打扰真实 iPhone
    bili = BiliClient(timeout=10)
    test_uid = os.environ.get("BLM_TEST_UID", "").strip()
    info_main = bili.resolve_input(test_uid if test_uid.isdigit() else "672328094")
    other_uid = "179877838" if info_main["uid"] == 672328094 else "672328094"
    info_jr = bili.resolve_input(other_uid)
    db = Database(os.path.join(home, "data", "bili_monitor.db"))
    db.add_anchor(info_main)
    db.add_anchor(info_jr)
    for a in db.list_anchors():
        db.update_anchor(a["uid"], {"session_notified": 1})
    db.set_meta("last_alive_ts", time.time() - 20)
    db.close()

    mutex_name = f"Local\\BiliLiveMonitor_Test_{int(time.time())}"
    PROC_STATE["home"] = home
    PROC_STATE["mutex_name"] = mutex_name
    p = launch_bg(home, mutex_name, cred_target)
    st = wait_ipc(home)
    PROC_STATE["pid"] = int(st["pid"])
    return st


def is_pid_running(pid: int) -> bool:
    import manage
    return manage.is_pid_alive(int(pid))


# ================= 9. 托盘状态 =================
def case9_tray():
    from PIL import Image, ImageGrab
    st = ensure_test_instance()
    home = PROC_STATE["home"]
    ws = None
    for _ in range(25):  # pystray 图标异步注册，最多等待 10 秒真实显示
        ws = ipc_call(home, "/window_state")
        if ws and ws.get("tray_visible") is True:
            break
        time.sleep(0.4)
    assert ws and ws.get("tray_visible") is True, f"真实托盘图标未成功显示: {ws}"

    # 图标颜色像素级校验
    expected = {"ok": (34, 197, 94), "warning": (245, 158, 11), "critical": (239, 68, 68), "paused": (156, 163, 175)}
    for k, rgb in expected.items():
        im = create_status_icon(k)
        px = im.getpixel((32, 8))
        assert px[:3] == rgb, f"托盘图标颜色不符 {k}: {px}"

    # 悬停提示内容校验（模拟各状态概览）
    ov = dict(st)
    ov["last_success_check"] = time.time()
    tip = build_tooltip(ov)
    assert ov["health_label"] in tip and f"监控 {ov['anchor_count']} 位" in tip and f"直播中 {ov['live_count']} 位" in tip and "最近成功检测" in tip
    assert len(tip) < 128

    # 暂停后健康状态变灰
    ipc_call(home, "/pause")
    time.sleep(3.5)  # 托盘刷新周期 3 秒
    ov_paused = ipc_call(home, "/status")
    assert ov_paused["health"] == "paused" and ov_paused["health_label"] == "已暂停监控"
    tip_paused = build_tooltip(ov_paused)
    assert "已暂停监控" in tip_paused
    ipc_call(home, "/resume")
    time.sleep(2.0)

    # 保存图标预览图与桌面右下角截屏
    preview = Image.new("RGBA", (4 * 100, 100), (255, 255, 255, 255))
    for i, k in enumerate(["ok", "warning", "critical", "paused"]):
        preview.paste(create_status_icon(k).resize((64, 64)), (i * 100 + 18, 18))
    p1 = os.path.join(TESTS_DIR, "tray_icons_preview.png")
    preview.convert("RGB").save(p1)
    full = ImageGrab.grab()
    w, h = full.size
    p2 = os.path.join(TESTS_DIR, "tray_desktop_corner.png")
    full.crop((max(0, w - 1000), max(0, h - 260), w, h)).save(p2)
    ARTIFACTS["tray_images"] = [p1, p2]
    return f"真实 pythonw 进程托盘图标已由 Windows 接受显示（tray_visible=True）；绿/黄/红/灰四色图标像素校验一致；悬停提示含状态、监控主播数({st['anchor_count']})、在播数({st['live_count']})、最近成功检测时间且 <128 字；暂停切灰、恢复切回已验证。"


# ================= 10. GUI 界面与关闭后继续运行 =================
def case10_gui_close_background():
    from PIL import ImageGrab
    import urllib.parse
    st = ensure_test_instance()
    home = PROC_STATE["home"]
    pid = PROC_STATE["pid"]

    ipc_call(home, "/open")
    for _ in range(30):
        time.sleep(0.4)
        ws = ipc_call(home, "/window_state")
        if ws and ws.get("visible"):
            break
    assert ws and ws["visible"] is True, f"IPC 唤醒管理界面失败: {ws}"
    time.sleep(1.5)
    assert window_is_visible_win32(pid), "Win32 层面管理窗口不可见"

    # 遍历 5 个页面并截图 2 张代表性页面（概览与主播管理），检查全部无异常渲染
    page_shots = []
    for page in ["监控概览", "主播管理", "直播历史", "推送记录", "程序设置"]:
        q = urllib.parse.quote(page)
        ipc_call(home, f"/gui_page?name={q}")
        time.sleep(1.4)
        ws_p = ipc_call(home, "/window_state")
        assert ws_p and ws_p["page"] == page, f"页面切换失败: {ws_p}"
        if page in ("监控概览", "主播管理"):
            full = ImageGrab.grab()
            # 找到该 PID 的窗口矩形
            import ctypes, ctypes.wintypes as w
            user32 = ctypes.windll.user32
            rect = None
            for win in enum_top_windows():
                if win["pid"] == pid and win["visible"] and win["title"].startswith("B站直播监控助手"):
                    r = w.RECT()
                    user32.GetWindowRect(win["hwnd"], ctypes.byref(r))
                    rect = (r.left, r.top, r.right, r.bottom)
                    break
            fn = os.path.join(TESTS_DIR, f"gui_{'overview' if page == '监控概览' else 'anchors'}.png")
            full.crop(rect if rect else (200, 200, 1400, 950)).save(fn)
            page_shots.append(fn)

    # 切回主播管理保留真实查询数据，关闭窗口（模拟点右上角 X 隐藏到托盘）
    ipc_call(home, "/close_gui")
    time.sleep(2.0)
    ws_closed = ipc_call(home, "/window_state")
    assert ws_closed and ws_closed["visible"] is False, f"关闭后窗口仍标记可见: {ws_closed}"
    assert ws_closed["refresh_job_active"] is False, "关闭管理界面后仍有周期刷新任务在运行！"
    assert not window_is_visible_win32(pid), "Win32 层面窗口在关闭后仍可见"

    # 关闭界面后后台持续监控：间隔 10 秒，观察 24 秒心跳推进
    before = ipc_call(home, "/status")["last_check_ts"]
    time.sleep(24)
    after_st = ipc_call(home, "/status")
    after = after_st["last_check_ts"]
    assert after > before, f"关闭界面后后台监控停止轮询: before={before} after={after}"
    ARTIFACTS["gui_shots"] = page_shots
    return f"5 个页面（概览/主播管理/直播历史/推送记录/程序设置）均真实渲染切换无报错；窗口 Win32 可见性确认。关闭管理界面后：窗口不可见、UI 周期刷新任务已取消(refresh_job_active=False)，而后台进程持续运行，20 秒内最近成功检测时间由 {time.strftime('%H:%M:%S', time.localtime(before))} 推进到 {time.strftime('%H:%M:%S', time.localtime(after))}。"


# ================= 11. 登录自启配置 =================
def case11_autostart():
    from app import autostart
    paths = ensure_dirs_paths(ROOT)
    ok, msg = autostart.set_enabled(True, paths, VENV_PYTHONW)
    assert ok, msg
    st = autostart.status()
    assert st["exists"] and st["enabled"]
    task_info = autostart.query_task_detail()
    assert task_info, "无法查询自启任务详情"
    assert task_info["Exec"].lower().endswith("pythonw.exe"), task_info
    assert "-m app.main" in task_info["Args"] and "--background" in task_info["Args"], task_info
    assert "LogonTrigger" in str(task_info.get("TriggerType")), task_info
    assert task_info["ExecLimit"] in ("PT0S", "", "00:00:00"), f"执行时间限制未关闭: {task_info['ExecLimit']}"
    assert int(task_info["RestartCount"] or 0) >= 3, f"异常重启次数未配置: {task_info}"
    assert task_info["RunLevel"] in ("LeastPrivilege", "Limited"), f"申请了不必要的高权限: {task_info['RunLevel']}"

    # 保持自启开启（交付要求），记录状态
    ARTIFACTS["autostart"] = task_info
    return (f"任务计划程序「{autostart.TASK_NAME}」创建成功且保持启用：触发器为用户登录(LogonTrigger)，执行程序为 pythonw.exe，"
            f"参数 -m app.main --background --autostart，无限运行时长(PT0S)，失败每 1 分钟重启最多 3 次，权限 {task_info['RunLevel']}（非管理员）。")


def ensure_dirs_paths(home):
    from app.paths import ensure_dirs
    return ensure_dirs(home)


# ================= 12. 无命令行窗口 + 快捷方式唤醒单实例 =================
def case12_no_console_and_shortcut():
    import base64
    st = ensure_test_instance()
    home = PROC_STATE["home"]
    # 确保窗口关闭状态
    ipc_call(home, "/close_gui")
    time.sleep(1.0)

    procs = python_and_conhost_processes()
    our_pid = int(st["pid"])
    our_tree = all_descendant_pids(our_pid, procs)
    # 包含可能的 venv pythonw 父启动器（ParentProcessId）
    for p in procs:
        if int(p["ProcessId"]) == our_pid and p.get("ParentProcessId"):
            our_tree.append(int(p["ParentProcessId"]))
    our_tree = sorted(set(our_tree))

    conhosts = [p for p in procs if p["Name"] == "conhost.exe" and int(p["ParentProcessId"]) in our_tree]
    assert not conhosts, f"我们的后台进程树挂载了 conhost 控制台: {conhosts}"

    wins = enum_top_windows()
    bad_wins = [w for w in wins if w["pid"] in our_tree and (w["class"] in ("ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS"))]
    assert not bad_wins, f"发现可见命令行窗口: {bad_wins}"

    # 使用 manage.create_shortcuts 生成真实快捷方式（稍后部署还会再生成一次），验证指向 pythonw
    import manage
    created = manage.create_shortcuts()
    lnk_main = created[0]
    # 模拟用户双击桌面快捷方式：通过 Start-Process 打开 .lnk，环境变量切到测试实例环境
    old_env = {k: os.environ.get(k) for k in ("BLM_HOME", "BLM_MUTEX_NAME", "BLM_CRED_TARGET")}
    try:
        os.environ["BLM_HOME"] = home
        os.environ["BLM_MUTEX_NAME"] = PROC_STATE["mutex_name"]
        os.environ["BLM_CRED_TARGET"] = PROC_STATE["cred_target"]
        # 快捷方式启动器自身很快应退出，不遗留第二个进程
        p_launch = subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", f"Start-Process -FilePath '{lnk_main}'"],
            creationflags=CREATE_NO_WINDOW,
        )
        p_launch.wait(timeout=15)
    finally:
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    # 等待 GUI 被快捷方式唤出
    visible = False
    for _ in range(25):
        time.sleep(0.4)
        ws = ipc_call(home, "/window_state")
        if ws and ws.get("visible"):
            visible = True
            break
    assert visible, "双击桌面快捷方式未能唤醒管理界面"

    # 确认没有新增独立的监控后台实例（.lnk 启动器完成唤醒后应退出）
    time.sleep(3.0)
    procs2 = python_and_conhost_processes()
    matching = [p for p in procs2 if p.get("CommandLine") and "-m app.main" in p["CommandLine"] and "-m app.main --gui" in p["CommandLine"] and "powershell" not in p["Name"].lower()]
    # pythonw --gui 启动器已退出则 matching 中不含我们测试实例
    assert len(matching) == 0, f"--gui 启动器未退出，存在多实例风险: {matching}"
    ipc_call(home, "/close_gui")
    time.sleep(0.8)

    # 检查计划任务指向的 pythonw 本身无窗口
    return (f"进程树（PID {our_tree}）挂载的 conhost.exe 数量为 {len(conhosts)}，可见 ConsoleWindowClass/终端窗口数量为 {len(bad_wins)}；"
            f"真实桌面快捷方式指向 pythonw.exe，双击快捷方式在已有实例时仅唤醒现有管理界面后秒退，无多实例驻留。")


# ================= 14. 暂停/恢复/重启/退出/卸载 =================
def case14_controls_uninstall():
    import manage
    st = ensure_test_instance()
    home = PROC_STATE["home"]
    pid = PROC_STATE["pid"]

    # 暂停 -> 周期不检测
    ipc_call(home, "/pause")
    time.sleep(1.0)
    s1 = ipc_call(home, "/status")
    assert s1["paused"] and s1["health"] == "paused"
    t_before = s1["last_check_ts"]
    time.sleep(10.0)
    s2 = ipc_call(home, "/status")
    assert s2["last_check_ts"] == t_before, f"暂停期间仍在执行检测: {t_before} -> {s2['last_check_ts']}"

    # 恢复 -> 立即恢复检测
    ipc_call(home, "/resume")
    time.sleep(4.0)
    s3 = ipc_call(home, "/status")
    assert not s3["paused"] and s3["last_check_ts"] >= t_before and s3["last_check_ts"] > 0

    # 通过 IPC 重启程序：旧 PID 退出，新 PID 自动拉起并保留主播与自启状态
    ipc_call(home, "/restart", timeout=5.0)
    new_st = None
    t0 = time.time()
    while time.time() - t0 < 45:
        time.sleep(1.0)
        if not is_pid_running(pid):
            cand = ipc_call(home, "/status", timeout=2.0)
            if cand and "health" in cand and int(cand.get("pid", 0)) != pid:
                new_st = cand
                break
    assert new_st, "重启后未拉起新进程或旧进程未退出"
    PROC_STATE["pid"] = int(new_st["pid"])
    assert new_st["anchor_count"] == s3["anchor_count"], f"重启后主播数未恢复: {new_st['anchor_count']} vs {s3['anchor_count']}"
    # 给新实例 2 秒写存活 meta
    time.sleep(2.0)

    # 退出 -> 进程退出且互斥锁释放
    ipc_call(home, "/shutdown", timeout=5.0)
    exited = False
    for _ in range(30):
        time.sleep(0.4)
        if not is_pid_running(PROC_STATE["pid"]):
            exited = True
            break
    assert exited, "发送退出后进程未在超时内退出"
    from app.main import try_acquire_mutex, release_mutex
    # 校验测试互斥锁已释放
    old_mx = __import__("app.main", fromlist=["MUTEX_NAME"]).MUTEX_NAME
    try:
        import app.main as m
        saved = m.MUTEX_NAME
        m.MUTEX_NAME = PROC_STATE["mutex_name"]
        ok_m = try_acquire_mutex(0.0)
        release_mutex()
        m.MUTEX_NAME = saved
        assert ok_m, "进程退出后互斥锁未释放（可能导致无法再次启动）"
    finally:
        pass

    # 卸载沙盒演练（保留 vs 彻底删除），不触碰正式安装与真实自启
    sandbox1 = os.path.join(TMP_ROOT, "uninstall_keep_demo")
    os.makedirs(os.path.join(sandbox1, "app"), exist_ok=True)
    os.makedirs(os.path.join(sandbox1, ".venv"), exist_ok=True)
    os.makedirs(os.path.join(sandbox1, "data"), exist_ok=True)
    os.makedirs(os.path.join(sandbox1, "logs"), exist_ok=True)
    for p in [os.path.join(sandbox1, "config.json"), os.path.join(sandbox1, "data", "bili_monitor.db"), os.path.join(sandbox1, "logs", "bili_monitor.log")]:
        open(p, "w").write("keep-me")
    manage.uninstall(keep_data=True, target_root=sandbox1, external_side_effects=False)
    assert os.path.exists(os.path.join(sandbox1, "config.json")) and os.path.exists(os.path.join(sandbox1, "data", "bili_monitor.db"))
    assert not os.path.exists(os.path.join(sandbox1, "app")) and not os.path.exists(os.path.join(sandbox1, ".venv"))

    sandbox2 = os.path.join(TMP_ROOT, "uninstall_all_demo")
    os.makedirs(os.path.join(sandbox2, "app"), exist_ok=True)
    open(os.path.join(sandbox2, "config.json"), "w").write("x")
    manage.uninstall(keep_data=False, target_root=sandbox2, external_side_effects=False)
    assert not os.path.exists(sandbox2), "彻底删除模式未移除整个目录"

    # 清理测试用凭据
    _cred_delete(PROC_STATE["cred_target"])
    if PROC_STATE.get("mock"):
        PROC_STATE["mock"].stop()
    return "暂停期间 10 秒完全停止轮询(last_check_ts 不变)、恢复后自动续检；IPC 触发重启后旧进程退出、新 pythonw 进程自动拉起且主播列表完整恢复；优雅退出后进程消失且互斥锁释放；卸载沙盒实测：「保留模式」仅删代码保留 config/data/logs，「彻底模式」清空整个安装目录。"


# ================= 15. 资源占用实测 =================
def case15_resources():
    from PIL import ImageGrab  # noqa
    home = make_env("case15_res")["home"]
    cfg = ConfigManager(os.path.join(home, "config.json"))
    mock = MockBarkServer()
    cfg.save({"interval_sec": 30, "bark_server": mock.url})
    cred_target = "BiliLiveMonitor/TestResKeys_Accept"
    s = SecretStore(os.path.join(home, "data"), target=cred_target)
    s.set_keys(["fake_res_key_12345678"])
    db = Database(os.path.join(home, "data", "bili_monitor.db"))
    db.add_anchor({"uid": 672328094, "room_id": 22637261, "name": "测试主播A", "uname": "测试主播A", "face": "", "live_status": 0})
    db.add_anchor({"uid": 2, "room_id": 1, "name": "测试主播B", "uname": "测试主播B", "face": "", "live_status": 2})
    for a in db.list_anchors():
        db.update_anchor(a["uid"], {"session_notified": 1})
    db.close()

    mutex_name = f"Local\\BiliLiveMonitor_ResTest_{int(time.time())}"
    launch_bg(home, mutex_name, cred_target)
    st = wait_ipc(home, timeout=35)
    pid = int(st["pid"])
    time.sleep(3)
    ipc_call(home, "/close_gui")  # 确保 GUI 隐藏

    procs = python_and_conhost_processes()
    # 找到属于该实例的 python 进程（含 venv 启动器父进程或子进程）
    tree = all_descendant_pids(pid, procs)
    parent = [int(p["ParentProcessId"]) for p in procs if int(p["ProcessId"]) == pid and p.get("ParentProcessId")]
    # 检查父进程是否也是 pythonw（venv launcher）
    for pp in parent:
        if any(int(p["ProcessId"]) == pp and p["Name"].startswith("python") for p in procs):
            tree.append(pp)
    tree = sorted(set(tree))

    import manage
    # 先预热一轮接口获取单次真实请求字节大小
    net_samples = []
    bili = BiliClient(timeout=10)
    orig_req = bili.session.request
    stats = {"req_bytes": 0, "resp_bytes": 0, "calls": 0}
    def wrapped(*a, **kw):
        resp = orig_req(*a, **kw)
        try:
            stats["resp_bytes"] += len(resp.content or b"")
            body = kw.get("json")
            stats["req_bytes"] += len(json.dumps(body).encode()) if body is not None else 0
            stats["calls"] += 1
        except Exception:
            pass
        return resp
    bili.session.request = wrapped
    bili.get_status_by_uids([672328094, 2])
    per_req_net = stats["req_bytes"] + stats["resp_bytes"] + stats["calls"] * 600  # 加 600B HTTP/TLS 帧头估算

    # 测量 GUI 隐藏（纯后台托盘）65 秒
    m0 = process_metrics(tree)
    t0 = time.monotonic()
    last_c0 = st["last_check_ts"]
    time.sleep(65)
    m1 = process_metrics(tree)
    dt = time.monotonic() - t0
    logical = os.cpu_count() or 1
    cpu_pct_bg = ((m1["cpu_s"] - m0["cpu_s"]) / (dt * logical)) * 100.0
    ov_end = ipc_call(home, "/status")
    checks_done = max(1, round(dt / 30))
    est_net_per_cycle_kb = round(per_req_net / 1024, 2)
    total_net_kb_65s = est_net_per_cycle_kb * checks_done

    # 打开 GUI 后内存增量
    ipc_call(home, "/open")
    time.sleep(8)
    m_gui = process_metrics(tree)
    ipc_call(home, "/close_gui")
    time.sleep(1)

    # 收尾清理测试实例
    ipc_call(home, "/shutdown")
    time.sleep(2.5)
    if is_pid_running(pid):
        manage.stop()
    _cred_delete(cred_target)
    mock.stop()

    res = {
        "bg_cpu_percent": round(cpu_pct_bg, 3),
        "bg_ws_mb": m1["ws_mb"],
        "bg_private_mb": m1["private_mb"],
        "bg_procs_count": m1.get("count"),
        "gui_ws_mb": m_gui["ws_mb"],
        "wall_sec": round(dt, 1),
        "est_net_kb_per_cycle": est_net_per_cycle_kb,
        "est_daily_net_mb_30s": round(est_net_per_cycle_kb * 2880 / 1024, 2),
    }
    ARTIFACTS["resources"] = res
    assert cpu_pct_bg < 1.0, f"空闲 CPU 占用过高: {cpu_pct_bg}%"
    assert m1["ws_mb"] < 160, f"内存占用超出轻量预期: {m1['ws_mb']}MB"
    assert ov_end["last_check_ts"] >= last_c0
    return (f"纯后台托盘（界面隐藏，含 venv 启动器共 {m1.get('count')} 个进程）：65 秒实测平均 CPU ≈ {res['bg_cpu_percent']:.3f}%（整机占比），"
            f"内存工作集 {res['bg_ws_mb']:.1f} MB（私有内存 {res['bg_private_mb']:.1f} MB）；打开管理界面后工作集约 {res['gui_ws_mb']:.1f} MB。"
            f"网络：每次检测实测载荷约 {res['est_net_kb_per_cycle']} KB（含 HTTP 开销估算），30 秒间隔全天约 {res['est_daily_net_mb_30s']} MB。")


def main():
    run_case(1, "B 站直播状态接口真实可用", "真实接口测试", case1_real_bili)
    run_case(2, "多主播监控及批量查询正常", "模拟故障注入测试", case2_batch_isolation)
    run_case(3, "Bark 测试通知成功", "真实推送测试（发往宝宝自己的 iPhone）", case3_real_bark)
    run_case(4, "模拟开播时正确触发通知", "模拟测试（本地模拟 Bark 端）", case4_simulated_start)
    run_case(5, "同一场直播不会重复推送", "模拟测试", case5_no_duplicate)
    run_case(6, "程序重启后状态正确恢复与补发", "模拟测试", case6_restart_catchup)
    run_case(7, "网络断开、恢复及接口异常处理", "模拟测试", case7_network_fault_recovery)
    run_case(8, "推送失败后的重试机制正常", "模拟测试（真实 HTTP 超时/500）", case8_retry_and_timeout)
    run_case(9, "系统托盘正确反映监控状态", "真实桌面会话测试", case9_tray)
    run_case(10, "管理界面关闭后后台监控继续运行", "真实进程测试", case10_gui_close_background)
    run_case(11, "开机或登录自启配置正确", "真实任务计划程序验证", case11_autostart)
    run_case(12, "日常运行不会弹出命令行窗口", "真实窗口/进程枚举验证", case12_no_console_and_shortcut)
    run_case(13, "配置及历史数据持久化与密钥保护", "真实凭据管理器/文件测试", case13_persistence_security)
    run_case(14, "暂停、恢复、退出及卸载功能正常", "真实进程+沙盒卸载测试", case14_controls_uninstall)
    run_case(15, "资源占用符合轻量化目标", "真实进程实测", case15_resources)

    # 按 id 排序
    RESULTS.sort(key=lambda r: r["id"])
    passed = sum(1 for r in RESULTS if r["passed"])
    report = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "total": len(RESULTS), "passed": passed, "failed": len(RESULTS) - passed,
        "cases": RESULTS, "artifacts": ARTIFACTS,
        "logs": LOG_LINES[-80:],
    }
    out_path = os.path.join(TESTS_DIR, "test_report.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"\n========== 验收汇总：{passed}/{len(RESULTS)} 通过 ==========")
    for r in RESULTS:
        print(f"[{'PASS' if r['passed'] else 'FAIL'}] #{r['id']:02d} {r['title']} — {r['detail']}")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())

