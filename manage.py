"""Bili Live Monitor 安装、启动、停止、重启、状态检查、自启与卸载管理脚本。

命令行用法（人工在终端执行）：
  python manage.py install     # 生成快捷方式 + 配置登录自启 + 启动后台监控
  python manage.py start       # 无窗口启动后台监控
  python manage.py stop        # 通过本地 IPC 优雅停止后台监控
  python manage.py restart     # 无窗口重启后台监控
  python manage.py status      # 查看运行状态、自启状态与 IPC 心跳
  python manage.py diag        # 输出监控线程、HTTP、数据库、推送与 GUI 性能诊断 JSON
  python manage.py uninstall --keep-data | --delete-data
"""
import base64
import ctypes
import json
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app import autostart
from app.ipc import ipc_call
from app.paths import ensure_dirs

VENV_PYTHONW = os.path.join(ROOT, ".venv", "Scripts", "pythonw.exe")
VENV_PYTHON = os.path.join(ROOT, ".venv", "Scripts", "python.exe")
CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008
DESKTOP = os.path.join(os.environ.get("USERPROFILE", ""), "Desktop")
if not os.path.isdir(DESKTOP):
    DESKTOP = os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows")
START_MENU_DIR = os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows", "Start Menu", "Programs", "B站直播监控助手")

LNK_MAIN = os.path.join(DESKTOP, "B站直播监控助手.lnk")
LNK_OPEN = os.path.join(START_MENU_DIR, "打开管理界面.lnk")
LNK_STOP = os.path.join(START_MENU_DIR, "停止监控.lnk")
LNK_UNINSTALL = os.path.join(START_MENU_DIR, "卸载助手.lnk")


def ps_encoded(script: str, timeout: int = 30) -> tuple[int, str]:
    b = script.encode("utf-16-le")
    enc = base64.b64encode(b).decode("ascii")
    p = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", enc],
        capture_output=True, creationflags=CREATE_NO_WINDOW, timeout=timeout,
    )
    out = (p.stdout or b"").decode("utf-8", errors="replace") + (p.stderr or b"").decode("utf-8", errors="replace")
    return p.returncode, out.strip()


def _make_shortcut(lnk_path: str, target: str, arguments: str, workdir: str, icon: str):
    os.makedirs(os.path.dirname(lnk_path), exist_ok=True)
    def esc(s):
        return "'" + str(s).replace("'", "''") + "'"
    ps = (
        f"$ws = New-Object -ComObject WScript.Shell; "
        f"$s = $ws.CreateShortcut({esc(lnk_path)}); "
        f"$s.TargetPath = {esc(target)}; "
        f"$s.Arguments = {esc(arguments)}; "
        f"$s.WorkingDirectory = {esc(workdir)}; "
        f"$s.IconLocation = {esc(icon)}; "
        f"$s.WindowStyle = 7; "  # 7 = Minimized（pythonw 本身无窗口，双保险）
        f"$s.Save()"
    )
    rc, out = ps_encoded(ps)
    if rc != 0 or not os.path.exists(lnk_path):
        raise RuntimeError(f"创建快捷方式失败 {lnk_path}: {out}")


def create_shortcuts() -> list[str]:
    icon = os.path.join(ROOT, "app.ico")
    pyw = VENV_PYTHONW if os.path.exists(VENV_PYTHONW) else VENV_PYTHON
    created = []
    _make_shortcut(LNK_MAIN, pyw, "-X utf8 -m app.main --gui", ROOT, icon)
    created.append(LNK_MAIN)
    _make_shortcut(LNK_OPEN, pyw, "-X utf8 -m app.main --gui", ROOT, icon)
    created.append(LNK_OPEN)
    _make_shortcut(LNK_STOP, pyw, f'-X utf8 -c "import manage; manage.stop()"', ROOT, icon)
    created.append(LNK_STOP)
    _make_shortcut(LNK_UNINSTALL, pyw, f'-X utf8 "{os.path.join(ROOT, "uninstall_gui.py")}"', ROOT, icon)
    created.append(LNK_UNINSTALL)
    # 写入显式 AppUserModelID，保证任务栏按本软件 AUMID 匹配到 app.ico 图标而非 pythonw.exe
    try:
        from app.taskbar import ensure_taskbar_shortcuts
        ensure_taskbar_shortcuts(ROOT, DESKTOP)
    except Exception:
        pass
    return created


def remove_shortcuts():
    for p in (LNK_MAIN, LNK_OPEN, LNK_STOP, LNK_UNINSTALL):
        try:
            if os.path.exists(p):
                os.remove(p)
        except OSError:
            pass
    try:
        if os.path.isdir(START_MENU_DIR) and not os.listdir(START_MENU_DIR):
            os.rmdir(START_MENU_DIR)
    except OSError:
        pass


def start() -> bool:
    # 若已在运行则无需重复启动
    st = ipc_call(ROOT, "/status", timeout=2.0)
    if st and "health" in st:
        print("监控程序已在运行中 (pid=%s)" % (st.get("pid") or ""))
        return True
    pyw = VENV_PYTHONW if os.path.exists(VENV_PYTHONW) else VENV_PYTHON
    subprocess.Popen(
        [pyw, "-X", "utf8", "-m", "app.main", "--background"],
        cwd=ROOT, creationflags=CREATE_NO_WINDOW | DETACHED_PROCESS, close_fds=True,
    )
    for _ in range(30):
        time.sleep(0.5)
        st = ipc_call(ROOT, "/status", timeout=2.0)
        if st and "health" in st:
            print("后台监控已启动，IPC 端口通信正常。")
            return True
    print("已发出启动命令，但暂未收到 IPC 响应，请查看 logs 目录日志。")
    return False


def stop() -> bool:
    res = ipc_call(ROOT, "/shutdown", timeout=4.0)
    for _ in range(20):
        time.sleep(0.3)
        if ipc_call(ROOT, "/status", timeout=1.0) is None:
            # 确认进程已退出（检查 PID）
            from app.ipc import read_ipc_info
            info = read_ipc_info(ROOT)
            if info is None:
                print("监控程序已停止。")
                return True
    print("已发送停止命令。")
    return bool(res)


def restart() -> bool:
    stop()
    time.sleep(1.5)
    return start()


def status():
    ipc_st = ipc_call(ROOT, "/status", timeout=3.0)
    ast = autostart.status()
    print("=== B站直播监控助手 状态 ===")
    print("登录自启任务:", "已开启" if ast["enabled"] else "未开启")
    if ipc_st and "health" in ipc_st:
        print(f"后台进程: 运行中 | 状态: {ipc_st['health_label']} | 监控主播: {ipc_st['anchor_count']} | 正在直播: {ipc_st['live_count']}")
        print(f"Bark 已配置密钥: {ipc_st['bark_configured']} | 最近推送: {(ipc_st.get('last_bark') or {}).get('text', '无')}")
        return {"running": True, "autostart": ast["enabled"], "overview": ipc_st}
    else:
        print("后台进程: 未运行（或正在启动）")
        return {"running": False, "autostart": ast["enabled"]}


def diag():
    """输出内部性能与稳定性诊断（JSON），不影响运行中的实例与界面。"""
    d = ipc_call(ROOT, "/diagnostics", timeout=5.0)
    if not d:
        print("后台进程未运行或 IPC 暂不可达。")
        return None
    print(json.dumps(d, ensure_ascii=False, indent=2))
    return d


def install(enable_autostart: bool = True):
    from app.icons import ensure_app_icon
    ensure_app_icon(os.path.join(ROOT, "app.ico"))
    if not os.path.exists(VENV_PYTHONW):
        # 自动寻找系统 Python 创建独立虚拟环境并安装依赖
        import glob, shutil
        candidates = sorted(glob.glob(os.path.expandvars(r"%LOCALAPPDATA%\Programs\Python\Python3*\python.exe")))
        base_py = shutil.which("python") or (candidates[-1] if candidates else "python")
        subprocess.run([base_py, "-m", "venv", os.path.join(ROOT, ".venv")], check=True, creationflags=CREATE_NO_WINDOW)
        subprocess.run([VENV_PYTHON, "-m", "pip", "install", "-r", os.path.join(ROOT, "requirements.txt"),
                        "-i", "https://pypi.tuna.tsinghua.edu.cn/simple"], check=True, creationflags=CREATE_NO_WINDOW)
    shortcuts = create_shortcuts()
    print("快捷方式已创建：", *shortcuts, sep="\n  - ")
    ok, msg = autostart.set_enabled(enable_autostart, {"home": ROOT}, VENV_PYTHONW)
    print("登录自启:", msg)
    start()
    return ok


def uninstall(keep_data: bool = True, target_root: str | None = None, external_side_effects: bool = True) -> dict:
    root = target_root or ROOT
    print(f"开始卸载（{'保留配置/历史/日志' if keep_data else '彻底删除全部数据'}）…")
    old_pid = None
    info_path = os.path.join(root, "data", "ipc.json")
    try:
        info = json.load(open(info_path, encoding="utf-8"))
        old_pid = info.get("pid")
    except Exception:
        pass
    if external_side_effects:
        stop()
        if old_pid:
            for _ in range(20):
                if not is_pid_alive(old_pid):
                    break
                time.sleep(0.3)
        autostart.remove_task()
        remove_shortcuts()
        if not keep_data:
            try:
                from app.security import _cred_delete
                _cred_delete("BiliLiveMonitor/BarkKeys")
            except Exception:
                pass
    # 删除代码/虚拟环境（保留用户数据或彻底删除）
    removed_items = []
    for rel in (["app", ".venv", "tests", "scripts"] if keep_data else None) or []:
        p = os.path.join(root, rel)
        if os.path.exists(p):
            removed_items.append(rel)
    del_dirs = [rel for rel in removed_items if os.path.exists(os.path.join(root, rel))]
    del_literal = "; ".join(f"Remove-Item -LiteralPath '{os.path.join(root, d)}' -Recurse -Force -ErrorAction SilentlyContinue" for d in del_dirs)
    if not keep_data:
        del_cmd = f"Start-Sleep -Seconds 1; Remove-Item -LiteralPath '{root}' -Recurse -Force -ErrorAction SilentlyContinue"
    else:
        del_cmd = f"Start-Sleep -Seconds 1; {del_literal}"

    report = {"keep_data": keep_data, "root": root, "removed_code_dirs": removed_items, "del_cmd": del_cmd}
    if external_side_effects:
        ps_encoded_async(del_cmd)
        print("自启任务、快捷方式与运行实例已清理。")
    else:
        # 测试沙盒：同步执行清理（自身进程不在 target_root 内）
        ps_encoded(del_cmd, timeout=60)
    return report


def ps_encoded_async(script: str):
    b = script.encode("utf-16-le")
    enc = base64.b64encode(b).decode("ascii")
    subprocess.Popen(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-EncodedCommand", enc],
        creationflags=CREATE_NO_WINDOW | DETACHED_PROCESS, close_fds=True,
    )


def is_pid_alive(pid: int) -> bool:
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_bool, ctypes.c_ulong]
    h = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    try:
        code = ctypes.c_ulong(0)
        if k32.GetExitCodeProcess(ctypes.c_void_p(h), ctypes.byref(code)):
            return code.value == 259  # STILL_ACTIVE
        return True
    finally:
        k32.CloseHandle(ctypes.c_void_p(h))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "install":
        install()
    elif cmd == "start":
        start()
    elif cmd == "stop":
        stop()
    elif cmd == "restart":
        restart()
    elif cmd == "status":
        status()
    elif cmd == "diag":
        diag()
    elif cmd == "uninstall":
        keep = "--delete-data" not in sys.argv
        uninstall(keep_data=keep)
    else:
        print(__doc__)
