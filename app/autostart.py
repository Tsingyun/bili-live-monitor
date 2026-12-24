"""通过 Windows 任务计划程序实现用户登录自启（无窗口 pythonw，异常退出自动重启，不限运行时长）。
实现方式：PowerShell 官方 ScheduledTasks 模块（EncodedCommand 传输，中文路径无乱码，子进程无窗口）。
"""
import base64
import ctypes
import json
import logging
import subprocess

logger = logging.getLogger(__name__)

TASK_NAME = "BiliLiveMonitor_Autostart"
CREATE_NO_WINDOW = 0x08000000


def _ps_encoded(script: str, timeout: int = 40) -> tuple[int, str]:
    enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    p = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", enc],
        capture_output=True, creationflags=CREATE_NO_WINDOW, timeout=timeout,
    )
    out = (p.stdout or b"").decode("utf-8", errors="replace")
    err = (p.stderr or b"").decode("utf-8", errors="replace")
    return p.returncode, (out + "\n" + err).strip()


def current_user_sid() -> str:
    import ctypes.wintypes as wt
    adv = ctypes.windll.advapi32
    kernel32 = ctypes.windll.kernel32
    kernel32.GetCurrentProcess.restype = wt.HANDLE
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    token = wt.HANDLE()
    adv.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
    adv.OpenProcessToken.restype = wt.BOOL
    if not adv.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
        raise OSError("OpenProcessToken failed")
    try:
        needed = wt.DWORD(0)
        adv.GetTokenInformation.argtypes = [wt.HANDLE, wt.DWORD, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD)]
        adv.GetTokenInformation.restype = wt.BOOL
        adv.GetTokenInformation(token, 1, None, 0, ctypes.byref(needed))
        buf = (ctypes.c_byte * needed.value)()
        if not adv.GetTokenInformation(token, 1, buf, needed, ctypes.byref(needed)):
            raise OSError("GetTokenInformation failed")
        sid_ptr = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]
        sid_str = wt.LPWSTR()
        adv.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.LPWSTR)]
        adv.ConvertSidToStringSidW.restype = wt.BOOL
        if not adv.ConvertSidToStringSidW(sid_ptr, ctypes.byref(sid_str)):
            raise OSError("ConvertSidToStringSidW failed")
        s = sid_str.value
        kernel32.LocalFree(sid_str)
        return s
    finally:
        kernel32.CloseHandle(token)


def _ps_quote(s: str) -> str:
    return "'" + str(s).replace("'", "''") + "'"


def build_task_ps(pythonw: str, workdir: str, extra_args: str = "--background --autostart") -> str:
    sid = current_user_sid()
    args = f"-X utf8 -m app.main {extra_args}"
    desc = "B站直播监控助手 (Bili Live Monitor) - 用户登录后静默后台监控"
    return f"""
$ErrorActionPreference = 'Stop'
$sid = {sid_literal(sid)}
$action = New-ScheduledTaskAction -Execute {_ps_quote(pythonw)} -Argument {_ps_quote(args)} -WorkingDirectory {_ps_quote(workdir)}
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $sid
$principal = New-ScheduledTaskPrincipal -UserId $sid -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::FromSeconds(0)) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
$settings.AllowHardTerminate = $false
Register-ScheduledTask -TaskName {_ps_quote(TASK_NAME)} -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Description {_ps_quote(desc)} -Force | Out-Null
"""


def sid_literal(sid: str) -> str:
    return _ps_quote(sid)


def query_task_detail() -> dict | None:
    script = (
        f"$t = Get-ScheduledTask -TaskName '{TASK_NAME}' -ErrorAction SilentlyContinue; "
        "if ($null -ne $t) { "
        "@{State=[string]$t.State; Exec=$t.Actions[0].Execute; Args=$t.Actions[0].Arguments; "
        "Workdir=$t.Actions[0].WorkingDirectory; "
        "User=$t.Principal.UserId; RunLevel=[string]$t.Principal.RunLevel; "
        "TriggerType=[string]$t.Triggers[0].CimClass.CimClassName; "
        "ExecLimit=[string]$t.Settings.ExecutionTimeLimit; "
        "RestartCount=$t.Settings.RestartCount; "
        "RestartInterval=[string]$t.Settings.RestartInterval} | ConvertTo-Json -Compress }"
    )
    rc, out = _ps_encoded(script, timeout=30)
    if rc != 0 or not out:
        return None
    # 提取最后一行 JSON（防 CLIXML 前导）
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except Exception:
                pass
    try:
        return json.loads(out)
    except Exception:
        return None


def status() -> dict:
    d = query_task_detail()
    exists = d is not None
    enabled = exists and d.get("State") != "Disabled"
    return {"exists": exists, "enabled": enabled, "detail": d or {}, "raw": d or {}}


def set_enabled(enable: bool, home_paths: dict | None = None, pythonw: str | None = None) -> tuple[bool, str]:
    if not enable:
        return remove_task()
    import os, sys
    if not pythonw:
        pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        if not os.path.exists(pythonw):
            pythonw = sys.executable
    app_pkg_dir = os.path.dirname(os.path.abspath(__file__))
    workdir = os.path.dirname(app_pkg_dir)
    script = build_task_ps(pythonw, workdir)
    rc, out = _ps_encoded(script)
    st = status()
    if rc == 0 and st["exists"] and st["enabled"]:
        logger.info("已创建/更新登录自启任务 %s -> %s", TASK_NAME, pythonw)
        return True, "开机/登录自启已开启（任务计划程序，登录后静默运行）"
    logger.error("创建登录自启任务失败 rc=%s: %s", rc, out[:600])
    return False, f"自启任务创建失败：{out[-300:]}"


def remove_task() -> tuple[bool, str]:
    st = status()
    if not st["exists"]:
        return True, "登录自启任务不存在（当前未开启）"
    script = f"$ErrorActionPreference='Stop'; Unregister-ScheduledTask -TaskName '{TASK_NAME}' -Confirm:$false"
    rc, out = _ps_encoded(script)
    ok = (not status()["exists"])
    if rc == 0 and ok:
        logger.info("已删除登录自启任务 %s", TASK_NAME)
        return True, "登录自启已关闭"
    return False, f"删除自启任务失败：{out[-300:]}"


def run_task_now() -> tuple[bool, str]:
    rc, out = _ps_encoded(f"Start-ScheduledTask -TaskName '{TASK_NAME}' -ErrorAction Stop")
    return rc == 0, out
