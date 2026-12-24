"""测试辅助工具：模拟 Bark HTTP 服务器、进程/窗口/资源检测。"""
import ctypes
import ctypes.wintypes as w
import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CREATE_NO_WINDOW = 0x08000000


class MemorySecretStore:
    def __init__(self, keys=None):
        self.keys = list(keys or [])
        self.backend = "memory_test"

    def get_keys(self):
        return list(self.keys)

    def set_keys(self, keys):
        self.keys = list(dict.fromkeys(k for k in keys if k))
        return self.backend

    def add_key(self, key):
        if key and key not in self.keys:
            self.keys.append(key)
        return True

    def remove_key(self, idx):
        if 0 <= idx < len(self.keys):
            self.keys.pop(idx)
            return True
        return False

    def get_secrets_for_mask(self):
        return self.keys


class _BarkHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(n)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            payload = {"_raw": raw.decode("utf-8", errors="replace")}
        srv = self.server
        behavior = srv.default_behavior
        if srv.script:
            behavior = srv.script.pop(0)
        idx = len(srv.received)
        srv.received.append({"ts": time.time(), "path": self.path, "json": payload, "behavior": behavior})

        if behavior == "timeout":
            time.sleep(1.8)
        code = 200
        body = {"code": 200, "message": "success", "timestamp": int(time.time())}
        if behavior == 500 or behavior == "err500":
            code = 500
            body = {"code": 500, "message": "simulated server error"}
        elif behavior == "badkey":
            code = 200
            body = {"code": 400, "message": "device key is invalid (simulated)"}
        elif behavior == "ratelimit":
            code = 429
            body = {"code": 429, "message": "rate limited"}
        data = json.dumps(body).encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except Exception:
            pass


class MockBarkServer:
    def __init__(self):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _BarkHandler)
        self.httpd.daemon_threads = True
        self.httpd.received = []
        self.httpd.script = []
        self.httpd.default_behavior = "ok"
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self._t = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._t.start()

    @property
    def received(self):
        return self.httpd.received

    @property
    def script(self):
        return self.httpd.script

    @script.setter
    def script(self, value):
        self.httpd.script = list(value)

    def set_default(self, val):
        self.httpd.default_behavior = val

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def ps_json(script: str) -> object:
    p = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True, creationflags=CREATE_NO_WINDOW, timeout=30,
    )
    out = (p.stdout or b"").decode("utf-8", errors="replace").strip()
    return json.loads(out) if out else None


def enum_top_windows():
    user32 = ctypes.windll.user32
    result = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)

    def cb(hwnd, lparam):
        vis = bool(user32.IsWindowVisible(hwnd))
        buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, buf, 256)
        tbuf = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, tbuf, 256)
        pid = w.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        result.append({"hwnd": int(hwnd), "visible": vis, "class": buf.value, "title": tbuf.value, "pid": int(pid.value)})
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return result


def python_and_conhost_processes():
    procs = ps_json(
        "Get-CimInstance Win32_Process -Filter \"Name like 'python%' or Name='conhost.exe'\" "
        "| Select-Object ProcessId,ParentProcessId,Name,CommandLine | ConvertTo-Json"
    )
    if procs is None:
        return []
    if isinstance(procs, dict):
        return [procs]
    return procs


def process_metrics(pids: list[int]) -> dict:
    pids = [int(p) for p in pids if p]
    if not pids:
        return {"cpu_s": 0.0, "ws_mb": 0.0, "private_mb": 0.0}
    ids = ",".join(str(p) for p in pids)
    data = ps_json(
        f"Get-Process -Id {ids} -ErrorAction SilentlyContinue | "
        "Select-Object Id,CPU,WorkingSet64,PrivateMemorySize64 | ConvertTo-Json"
    )
    rows = data if isinstance(data, list) else ([data] if data else [])
    cpu_s = sum(float(r.get("CPU") or 0) for r in rows)
    ws_mb = sum(float(r.get("WorkingSet64") or 0) for r in rows) / 1048576.0
    priv_mb = sum(float(r.get("PrivateMemorySize64") or 0) for r in rows) / 1048576.0
    return {"cpu_s": cpu_s, "ws_mb": round(ws_mb, 2), "private_mb": round(priv_mb, 2), "count": len(rows)}


def all_descendant_pids(root_pid: int, procs: list[dict]) -> list[int]:
    found = [int(root_pid)]
    frontier = [int(root_pid)]
    while frontier:
        cur = frontier.pop()
        for p in procs:
            pid = int(p["ProcessId"])
            if int(p["ParentProcessId"] or 0) == cur and pid not in found:
                found.append(pid)
                frontier.append(pid)
    return found


def load_existing_bark_config() -> tuple[str, str]:
    env_path = r"C:\Users\Tsing\WorkBuddy\2026-06-28-01-11-29\weibo-monitor\.env"
    kv = {}
    with open(env_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            kv[k.strip()] = v.strip().strip('"').strip("'")
    server = kv.get("BARK_SERVER") or "https://api.day.app"
    key = kv.get("BARK_KEY") or ""
    return server, key
