"""本机轻量通信接口（仅监听 127.0.0.1，随机 Token 头校验防跨站请求，不对外暴露网络）。
用于：快捷方式唤醒已运行实例的窗口、无窗口脚本启停/查询/重启、测试自动化。"""
import json
import logging
import os
import threading
import time
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

logger = logging.getLogger(__name__)


def write_ipc_info(path: str, port: int, token: str):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"port": port, "token": token, "pid": os.getpid(), "ts": time.time()}, f)
    os.replace(tmp, path)


def read_ipc_info(home: str) -> dict | None:
    p = os.path.join(home, "data", "ipc.json")
    try:
        with open(p, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def ipc_call(home: str, endpoint: str, timeout: float = 5.0) -> dict | None:
    info = read_ipc_info(home)
    if not info:
        return None
    url = f"http://127.0.0.1:{int(info['port'])}{endpoint}"
    req = urllib.request.Request(url, method="POST" if endpoint != "/status" else "GET")
    req.add_header("X-BLM-Token", str(info["token"]))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        logger.debug("IPC 调用 %s 失败: %s", endpoint, e)
        return None


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        logger.debug("IPC HTTP: " + fmt, *args)

    def _handle(self):
        expected = self.server.blm_token
        got = self.headers.get("X-BLM-Token", "")
        if not expected or got != expected:
            self.send_response(403)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok":false,"error":"forbidden"}')
            return
        cb = self.server.blm_callbacks
        path = self.path.split("?", 1)[0]
        result = {"ok": True}
        try:
            if path == "/diagnostics":
                result = cb["diagnostics"]() if cb.get("diagnostics") else {"ok": False, "error": "unsupported"}
            elif path == "/status":
                result = cb["status"]()
            elif path == "/open":
                cb["open_gui"]()
            elif path == "/close_gui":
                cb["close_gui"]()
            elif path == "/window_state":
                result = cb["window_state"]()
            elif path == "/gui_page":
                import urllib.parse
                qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                cb["gui_page"]((qs.get("name") or [""])[0])
                result = {"ok": True}
            elif path == "/check":
                cb["check_now"]()
            elif path == "/test_bark":
                nid = cb["test_bark"]()
                result = {"ok": True, "id": nid}
            elif path == "/pause":
                cb["set_paused"](True)
            elif path == "/resume":
                cb["set_paused"](False)
            elif path == "/toggle_pause":
                paused = cb["toggle_paused"]()
                result = {"ok": True, "paused": paused}
            elif path == "/shutdown":
                self._reply({"ok": True, "shutting_down": True})
                threading.Timer(0.35, cb["quit"]).start()
                return
            elif path == "/restart":
                self._reply({"ok": True, "restarting": True})
                threading.Timer(0.35, cb["restart"]).start()
                return
            else:
                self.send_response(404)
                self.end_headers()
                return
            self._reply(result)
        except Exception as e:
            logger.exception("IPC 处理异常 %s: %s", path, e)
            self._reply({"ok": False, "error": str(e)})

    def _reply(self, obj: dict):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    do_GET = _handle
    do_POST = _handle


class _UniqueHTTPServer(ThreadingHTTPServer):
    # Windows 下 SO_REUSEADDR 会导致多进程重复绑定同一端口；禁用复用确保 IPC 端口唯一
    allow_reuse_address = False
    daemon_threads = True


class IPCServer:
    def __init__(self, ipc_path: str, callbacks: dict, start_port: int = 18573):
        self.ipc_path = ipc_path
        self.callbacks = callbacks
        self.start_port = start_port
        self.token = uuid.uuid4().hex
        self.httpd = None
        self.port = None
        self._thread = None

    def start(self) -> bool:
        for port in range(self.start_port, self.start_port + 20):
            try:
                httpd = _UniqueHTTPServer(("127.0.0.1", port), _Handler)
                httpd.blm_token = self.token
                httpd.blm_callbacks = self.callbacks
                self.httpd = httpd
                self.port = port
                break
            except OSError:
                continue
        if not self.httpd:
            logger.error("无法绑定本地 IPC 端口（18573~18592 均被占用）")
            return False
        write_ipc_info(self.ipc_path, self.port, self.token)
        self._thread = threading.Thread(target=self.httpd.serve_forever, name="IPCHTTP", daemon=True)
        self._thread.start()
        logger.info("本地 IPC 服务已启动 127.0.0.1:%d", self.port)
        return True

    def stop(self):
        if self.httpd:
            try:
                self.httpd.shutdown()
                self.httpd.server_close()
            except Exception:
                pass
        try:
            if os.path.exists(self.ipc_path):
                info = read_ipc_info(os.path.dirname(os.path.dirname(self.ipc_path)))
                if info and info.get("pid") == os.getpid():
                    os.remove(self.ipc_path)
        except Exception:
            pass
