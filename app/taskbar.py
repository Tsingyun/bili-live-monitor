"""Windows 任务栏图标与 AppUserModelID (AUMID) 管理。

为什么需要显式设置 AUMID？
- 本软件以 `.venv/Scripts/pythonw.exe -m app.main` 启动，若不显式指定 AUMID，
  Windows 会把进程隐式归组为 pythonw.exe，任务栏按钮会按 pythonw.exe 的
  可执行文件/关联快捷方式取图标（即蓝黄 Python 图标），忽略窗口图标。
- 修复方式：
  1) 进程启动最早调用 SetCurrentProcessExplicitAppUserModelID 指定独立 AUMID；
  2) 给顶层窗口通过 SHGetPropertyStoreForWindow 写入 System.AppUserModel.ID；
  3) 在开始菜单/桌面快捷方式 (.lnk) 中通过 IPropertyStore 写入同一
     System.AppUserModel.ID，并将 IconLocation 指向项目 app.ico；
  4) 同时设置窗口类图标 (GCLP_HICON / GCLP_HICONSM) 与 WM_SETICON（复用 HICON 句柄不泄漏）。
纯 ctypes COM 实现，不依赖 pywin32，也不调用 PowerShell/COM 外部命令。
"""
from __future__ import annotations

import ctypes
import logging
import os
import struct
import sys
import threading
import uuid
from ctypes import wintypes

logger = logging.getLogger(__name__)

APP_USER_MODEL_ID = "Tsingyun.BiliLiveMonitor"

CLSCTX_INPROC_SERVER = 0x1
VT_LPWSTR = 31
WM_SETICON = 0x0080
ICON_SMALL = 0
ICON_BIG = 1
GCLP_HICON = -14
GCLP_HICONSM = -34

SHCNE_UPDATEITEM = 0x00002000
SHCNF_PATHW = 0x0005


class GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16),
                ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def from_str(cls, s: str) -> "GUID":
        b = uuid.UUID(s).bytes_le
        d1, d2, d3 = struct.unpack("<IHH", b[:8])
        return cls(d1, d2, d3, (ctypes.c_ubyte * 8)(*b[8:]))


class PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", ctypes.c_uint32)]


class PROPVARIANT(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_uint16), ("wReserved1", ctypes.c_uint16),
                ("wReserved2", ctypes.c_uint16), ("wReserved3", ctypes.c_uint16),
                ("pwszVal", ctypes.c_void_p), ("pad", ctypes.c_uint64 * 3)]


IID_IShellLinkW = GUID.from_str("{000214F9-0000-0000-C000-000000000046}")
CLSID_ShellLink = GUID.from_str("{00021401-0000-0000-C000-000000000046}")
IID_IPropertyStore = GUID.from_str("{886d8eeb-8cf2-4446-8d02-cdba1dbdcf99}")
IID_IPersistFile = GUID.from_str("{0000010b-0000-0000-C000-000000000046}")

PKEY_AppUserModel_ID = PROPERTYKEY(GUID.from_str("{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}"), 5)


def _com_call(obj_ptr, index: int, argtypes, *args):
    vtable = ctypes.cast(obj_ptr, ctypes.POINTER(ctypes.c_void_p))[0]
    func_addr = ctypes.cast(vtable + index * ctypes.sizeof(ctypes.c_void_p),
                           ctypes.POINTER(ctypes.c_void_p))[0]
    proto = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)
    fn = proto(func_addr)
    return fn(obj_ptr, *args)


def _release(obj_ptr):
    try:
        if obj_ptr and obj_ptr.value:
            _com_call(obj_ptr, 2, [])
    except Exception:
        pass


def _set_store_aumid(store):
    buf = ctypes.create_unicode_buffer(APP_USER_MODEL_ID)
    pv = PROPVARIANT()
    pv.vt = VT_LPWSTR
    pv.pwszVal = ctypes.cast(buf, ctypes.c_void_p).value
    hr = _com_call(store, 6, [ctypes.POINTER(PROPERTYKEY), ctypes.POINTER(PROPVARIANT)],
                   ctypes.byref(PKEY_AppUserModel_ID), ctypes.byref(pv))
    # HRESULT 负数才是失败（如 STG_E_ACCESSDENIED 0x80030005）；0x1 (S_FALSE) 表示值已一致
    if hr < 0:
        raise OSError(f"IPropertyStore.SetValue failed: {hr & 0xffffffff:#x}")
    hr = _com_call(store, 7, [])
    if hr != 0:
        raise OSError(f"IPropertyStore.Commit failed: {hr:#x}")


def set_app_user_model_id() -> bool:
    """必须在创建任何 Tk/Win32 窗口之前调用，任务栏分组才会脱离 pythonw.exe。"""
    if os.name != "nt":
        return False
    try:
        shell32 = ctypes.windll.shell32
        shell32.SetCurrentProcessExplicitAppUserModelID.argtypes = [wintypes.LPCWSTR]
        shell32.SetCurrentProcessExplicitAppUserModelID.restype = ctypes.c_long
        hr = shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
        return hr == 0
    except Exception as e:
        logger.debug("设置进程 AUMID 失败: %s", e)
        return False


def _open_shell_link(lnk_path: str):
    ole32 = ctypes.windll.ole32
    ole32.CoInitializeEx(None, 0x2)
    link = ctypes.c_void_p()
    hr = ole32.CoCreateInstance(ctypes.byref(CLSID_ShellLink), None, CLSCTX_INPROC_SERVER,
                                ctypes.byref(IID_IShellLinkW), ctypes.byref(link))
    if hr != 0 or not link.value:
        raise OSError(f"CoCreateInstance(ShellLink) failed: {hr:#x}")
    if os.path.exists(lnk_path):
        ppf = ctypes.c_void_p()
        hr = _com_call(link, 0, [ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)],
                       ctypes.byref(IID_IPersistFile), ctypes.byref(ppf))
        pf = ctypes.c_void_p(ppf.value)
        if hr == 0 and pf.value:
            _com_call(pf, 5, [ctypes.c_wchar_p, wintypes.DWORD], lnk_path, 0x0002)  # Load(STGM_READWRITE=0x0002)
            _release(pf)
    return link


def _save_and_set_aumid(link, lnk_path: str, target=None, args=None, workdir=None, icon_path=None):
    if target is not None:
        _com_call(link, 20, [ctypes.c_wchar_p], target)  # SetPath
    if args is not None:
        _com_call(link, 11, [ctypes.c_wchar_p], args)  # SetArguments
    if workdir is not None:
        _com_call(link, 9, [ctypes.c_wchar_p], workdir)  # SetWorkingDirectory
    if icon_path is not None:
        _com_call(link, 17, [ctypes.c_wchar_p, ctypes.c_int], icon_path, 0)  # SetIconLocation
    _com_call(link, 15, [ctypes.c_int], 1)  # SetShowCmd(SW_SHOWNORMAL)

    pps = ctypes.c_void_p()
    hr = _com_call(link, 0, [ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)],
                   ctypes.byref(IID_IPropertyStore), ctypes.byref(pps))
    store = ctypes.c_void_p(pps.value)
    if hr == 0 and store.value:
        try:
            _set_store_aumid(store)
        finally:
            _release(store)

    ppf = ctypes.c_void_p()
    hr = _com_call(link, 0, [ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)],
                   ctypes.byref(IID_IPersistFile), ctypes.byref(ppf))
    pf = ctypes.c_void_p(ppf.value)
    if hr == 0 and pf.value:
        try:
            hr_save = _com_call(pf, 6, [ctypes.c_wchar_p, wintypes.BOOL], lnk_path, True)
            if hr_save != 0:
                raise OSError(f"IPersistFile.Save failed: {hr_save:#x}")
        finally:
            _release(pf)
    os.makedirs(os.path.dirname(lnk_path), exist_ok=True)  # 若上面 Save 前目录不存在会失败，这里兜底由调用方先建目录
    try:
        ctypes.windll.shell32.SHChangeNotify(SHCNE_UPDATEITEM, SHCNF_PATHW, lnk_path, None)
    except Exception:
        pass


def ensure_taskbar_shortcuts(root_dir: str, desktop_dir: str | None = None) -> list[str]:
    """幂等确保开始菜单与桌面快捷方式带正确的 AUMID 与 app.ico 图标。返回处理的 lnk 路径。"""
    if os.name != "nt":
        return []
    root_dir = os.path.abspath(root_dir)
    icon_path = os.path.join(root_dir, "app.ico")
    pyw = os.path.join(root_dir, ".venv", "Scripts", "pythonw.exe")
    if not os.path.exists(pyw):
        pyw = sys.executable

    appdata = os.environ.get("APPDATA") or os.path.expanduser("~")
    sm_root = os.path.join(appdata, "Microsoft", "Windows", "Start Menu", "Programs")
    sm_open = os.path.join(sm_root, "B站直播监控助手", "打开管理界面.lnk")
    # 复用开始菜单子文件夹内已有的「打开管理界面.lnk」作为任务栏 AUMID 锚点（Windows 会递归索引开始菜单）
    sm_anchor = sm_open if os.path.exists(sm_open) else os.path.join(sm_root, "B站直播监控助手", "B站直播监控助手.lnk")

    if not desktop_dir:
        desktop_dir = os.path.join(os.path.expanduser("~"), "Desktop")
        if not os.path.isdir(desktop_dir):
            desktop_dir = appdata
    desktop_lnk = os.path.join(desktop_dir, "B站直播监控助手.lnk")

    # 兼容桌面被 DeskBox 等桌面收纳软件接管的情况（快捷方式被移动到 DeskBox 子目录）
    extra_desktop_lnks = []
    try:
        deskbox_root = os.path.join(os.path.expanduser("~"), "DeskBox")
        if os.path.isdir(deskbox_root):
            for cur_dir, _sub, files in os.walk(deskbox_root):
                if cur_dir[len(deskbox_root):].count(os.sep) > 2:
                    continue
                for fn in files:
                    if fn == "B站直播监控助手.lnk":
                        extra_desktop_lnks.append(os.path.join(cur_dir, fn))
    except Exception:
        pass

    done = []
    specs = [
        # 开始菜单 AUMID 锚点快捷方式：目标与参数完整确保为 --gui 启动器
        (sm_anchor, True, pyw, "-X utf8 -m app.main --gui", root_dir),
        # 已有开始菜单「打开管理界面」与桌面快捷方式：只补 AUMID 与图标，保留其原有目标/参数
        (sm_open, False, None, None, None),
        (desktop_lnk, False, None, None, None),
    ] + [(p, False, None, None, None) for p in extra_desktop_lnks]
    seen_paths = set()
    for lnk_path, rebuild, target, args, workdir in specs:
        try:
            if lnk_path in seen_paths:
                continue
            seen_paths.add(lnk_path)
            if not rebuild and not os.path.exists(lnk_path):
                continue
            os.makedirs(os.path.dirname(lnk_path), exist_ok=True)
            link = _open_shell_link(lnk_path)
            try:
                _save_and_set_aumid(
                    link, lnk_path,
                    target=target if rebuild else None,
                    args=args if rebuild else None,
                    workdir=workdir if rebuild else None,
                    icon_path=icon_path if os.path.exists(icon_path) else None,
                )
            finally:
                _release(link)
            done.append(lnk_path)
        except Exception as e:
            logger.warning("设置快捷方式 AUMID 失败 %s: %s", lnk_path, e)
    return done


_HICON_CACHE = None


def _load_icon_handles(icon_path: str):
    """用 ExtractIconExW 一次提取大小图标句柄并全局缓存复用（避免每次重设泄漏 GDI 句柄）。"""
    global _HICON_CACHE
    if _HICON_CACHE is not None:
        return _HICON_CACHE
    if not icon_path or not os.path.exists(icon_path):
        return (0, 0)
    try:
        shell32 = ctypes.windll.shell32
        shell32.ExtractIconExW.argtypes = [wintypes.LPCWSTR, ctypes.c_int,
                                          ctypes.POINTER(wintypes.HANDLE), ctypes.POINTER(wintypes.HANDLE),
                                          wintypes.UINT]
        shell32.ExtractIconExW.restype = wintypes.UINT
        h_large = wintypes.HANDLE(0)
        h_small = wintypes.HANDLE(0)
        n = shell32.ExtractIconExW(icon_path, 0, ctypes.byref(h_large), ctypes.byref(h_small), 1)
        _HICON_CACHE = (int(h_large.value or 0), int(h_small.value or 0))
        return _HICON_CACHE
    except Exception:
        return (0, 0)


def apply_window_identity(hwnd: int, icon_path: str | None = None) -> bool:
    """把 AUMID 写入窗口 PropertyStore，并设置类图标与窗口图标（任务栏/Alt-Tab 一致）。"""
    if os.name != "nt" or not hwnd:
        return False
    ok = False
    try:
        ole32 = ctypes.windll.ole32
        ole32.CoInitializeEx(None, 0x2)
        shell32 = ctypes.windll.shell32
        store = ctypes.c_void_p()
        shell32.SHGetPropertyStoreForWindow.argtypes = [
            wintypes.HWND, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)
        ]
        hr = shell32.SHGetPropertyStoreForWindow(wintypes.HWND(hwnd), ctypes.byref(IID_IPropertyStore), ctypes.byref(store))
        if hr == 0 and store.value:
            try:
                _set_store_aumid(store)
                ok = True
            finally:
                _release(store)
    except Exception as e:
        logger.debug("设置窗口 AUMID 属性失败: %s", e)

    try:
        u32 = ctypes.windll.user32
        u32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u32.SetClassLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        u32.SetClassLongPtrW.restype = ctypes.c_ssize_t
        h_big, h_sm = _load_icon_handles(icon_path)
        if h_big and h_sm:
            u32.SendMessageW(wintypes.HWND(hwnd), WM_SETICON, ICON_BIG, h_big)
            u32.SendMessageW(wintypes.HWND(hwnd), WM_SETICON, ICON_SMALL, h_sm)
            # GCLP_HICONSM 原先为 NULL 时任务栏常回退到 exe 图标，这里一并补齐窗口类图标
            u32.SetClassLongPtrW(wintypes.HWND(hwnd), GCLP_HICONSM, h_sm)
            u32.SetClassLongPtrW(wintypes.HWND(hwnd), GCLP_HICON, h_big)
            ok = True
    except Exception as e:
        logger.debug("设置窗口图标句柄失败: %s", e)
    return ok


def ensure_async(root_dir: str, desktop_dir: str | None = None):
    """后台线程执行快捷方式写入，绝不阻塞界面或监控启动。"""
    t = threading.Thread(target=lambda: ensure_taskbar_shortcuts(root_dir, desktop_dir),
                         name="blm-taskbar-shortcuts", daemon=True)
    t.start()
    return t
