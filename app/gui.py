"""B站直播监控助手 桌面管理界面（DeepSeek Harness 灵感 · 纯 Tk 自绘组件）。

设计语言：
- 素雅克制：浅灰外壳 + 主内容纯白画布（左上角 16px 圆角），墨黑主按钮、单一克制的蓝强调色，
  状态色只出现在小圆点与极少量状态文字上，不堆砌彩色卡片与装饰。
- 无边框自绘窗口栏：与外壳融为一体的最小化 / 最大化 / 关闭按钮、拖拽移动、边缘缩放、
  双击顶栏最大化；关闭窗口仅隐藏到托盘并停止周期刷新。
- 字体：进程内私有加载 HarmonyOS Sans SC + JetBrains Mono，像素字号精确渲染。
- 图标：4x 超采样 Pillow 线性图标 + 极简声波应用图标。
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import glob
import hashlib
import logging
import math
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import filedialog
import winreg

from PIL import Image, ImageDraw, ImageTk

from . import autostart, ui_kit as uk
from .db import fmt_ts, fmt_dur
from .fonts import FontSpec, load_private_fonts
from .icons import ensure_app_icon
from .security import key_label
from .tray import format_duration
from .ui_icons import icon_image

logger = logging.getLogger(__name__)

# ---------------- 设计令牌（DeepSeek Harness design-platform.css 提炼） ----------------
LIGHT_PALETTE = {
    "shell": "#F8F9FB",          # 侧栏 / 顶栏一体浅灰（--dsw-specific-sidebar-fill）
    "surface": "#FFFFFF",        # 主画布纯白（--dsw-alias-bg-base）
    "subtle": "#F2F4F7",
    "hover": "#F2F4F7",
    "active": "#ECEEF2",
    "primary": "#0F1115",        # 墨黑主按钮（brand-primary / button-primary-fill）
    "primary_hover": "#2B2F36",
    "on_primary": "#FFFFFF",
    "text": "#0F1115",
    "text2": "#525860",
    "text3": "#737982",
    "accent": "#4176E6",         # deepseek-500
    "accent_soft": "#EDF3FE",
    "border1": "#F0F1F4",        # 行内细分隔线（~4% 黑）
    "border2": "#E4E6EB",        # 常规边框（~10% 黑）
    "border3": "#D2D6DC",        # 强边框（~16% 黑）
    "border_outer": "#DFE2E8",
    "thumb": "#CFD3DA",
    "green": "#15803D",
    "green_dot": "#22C55E",
    "amber": "#B45309",
    "amber_dot": "#F59E0B",
    "red": "#D93025",
    "red_dot": "#EF4444",
    "gray_dot": "#A6ABB3",
    "danger_soft": "#FEF2F2",
    "live_soft": "#ECFDF3",
    "live_text": "#15803D",
    "warn_bg": "#FFFBEB",
    "warn_border": "#F3E1B3",
    "warn_text": "#854D0E",
}

DARK_PALETTE = {
    "shell": "#1B1B1C",
    "surface": "#151517",
    "subtle": "#222224",
    "hover": "#262628",
    "active": "#2D2D30",
    "primary": "#F9FAFB",        # 深色下主按钮白底黑字（Harness 同款）
    "primary_hover": "#DCDEE4",
    "on_primary": "#151517",
    "text": "#F3F4F6",
    "text2": "#A3A8B0",
    "text3": "#7E838C",
    "accent": "#6E97F2",
    "accent_soft": "#1C2A45",
    "border1": "#222225",
    "border2": "#2C2D31",
    "border3": "#3D3E44",
    "border_outer": "#2C2D31",
    "thumb": "#3F4046",
    "green": "#4ADE80",
    "green_dot": "#22C55E",
    "amber": "#FBBF24",
    "amber_dot": "#F59E0B",
    "red": "#F87171",
    "red_dot": "#EF4444",
    "gray_dot": "#5E636D",
    "danger_soft": "#351C1E",
    "live_soft": "#142C21",
    "live_text": "#4ADE80",
    "warn_bg": "#2D2413",
    "warn_border": "#4B3B1D",
    "warn_text": "#FCD34D",
}

PAGES = [
    ("监控概览", "overview"),
    ("主播管理", "anchors"),
    ("直播历史", "history"),
    ("推送记录", "pushes"),
    ("程序设置", "settings"),
]
PAGE_SUBTITLES = {
    "监控概览": "监控状态、最近检测与常用操作",
    "主播管理": "管理监控名单、开播提醒与主播顺序",
    "直播历史": "按场次记录开播与下播，双击行打开直播间",
    "推送记录": "通知送达结果与失败重试明细",
    "程序设置": "Bark 推送、通知样式、检测行为与系统选项",
}

LEVEL_LABELS = {
    "active": "active · 默认立即亮屏",
    "timeSensitive": "timeSensitive · 时效性通知",
    "passive": "passive · 静默入列表",
    "critical": "critical · 重要提醒（破勿扰）",
}
LEVEL_REV = {v: k for k, v in LEVEL_LABELS.items()}
THEME_LABELS = {"System": "跟随系统", "Light": "浅色", "Dark": "深色"}
THEME_REV = {v: k for k, v in THEME_LABELS.items()}
GROUP_MODE_LABELS = {"app": "按监控项目分组", "anchor": "按主播分组"}
GROUP_MODE_REV = {v: k for k, v in GROUP_MODE_LABELS.items()}
COMMON_SOUNDS = [
    "默认铃声（留空）", "minuet", "alarm", "bell", "birdsong", "bloom", "calypso", "chime",
    "choo", "descent", "electronic", "fanfare", "glass", "gotosleep", "horn", "ladder",
    "mailsent", "multiwayinvitation", "newmail", "newsflash", "noir", "paymentsuccess",
    "shake", "sherwoodforest", "silence", "spell", "suspense", "telegraph", "tiptoes",
    "typewriters", "update",
]
SET_CATS = [
    ("push", "Bark 推送", "pushes"),
    ("style", "通知样式", "settings"),
    ("monitor", "检测与通知", "refresh"),
    ("system", "系统与外观", "panel"),
]


def S(v: float) -> int:
    return uk.S(v)


def C(key: str) -> str:
    return uk.C(key)


def F(size: float, weight: str = "regular", mono: bool = False):
    return uk.F(size, weight, mono)


def windows_prefers_dark() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            val, _ = winreg.QueryValueEx(k, "AppsUseLightTheme")
            return int(val) == 0
    except Exception:
        return False


def enable_high_dpi():
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def compute_ui_scale() -> float:
    env = os.environ.get("BLM_UI_SCALE")
    if env:
        try:
            return max(0.85, min(1.6, float(env)))
        except ValueError:
            pass
    try:
        # 用 Tk 临时根窗口或屏幕指标获取物理分辨率（2K 屏适度放大，1080P 保持 1.0）
        u32 = ctypes.windll.user32
        u32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        w = u32.GetSystemMetrics(0)
        h = u32.GetSystemMetrics(1)
        factor = min(max(max(w / 1920.0, h / 1080.0) * 0.92, 1.0), 1.24)
        return round(factor, 3)
    except Exception:
        return 1.15


def now_dur(start_ts: float) -> str:
    return fmt_dur(max(0.0, time.time() - float(start_ts or 0)))


def short_ts(ts) -> str:
    try:
        return time.strftime("%m-%d %H:%M:%S", time.localtime(float(ts))) if ts else "—"
    except (TypeError, ValueError, OSError):
        return "—"


# ---------------- Win32 原生窗口移动（WM_SYSCOMMAND SC_MOVE|HTCAPTION 异步移交原生模态循环） ----------------
WM_SYSCOMMAND = 0x0112
SC_MOVE_HTCAPTION = 0xF012  # SC_MOVE | HTCAPTION：由 Windows DefWindowProc 进入原生模态移动循环（同 HTCAPTION 非客户区）
SWP_MOVE_FLAGS = 0x0004 | 0x0010 | 0x0100  # SWP_NOZORDER | SWP_NOACTIVATE | SWP_NOCOPYBITS
# 缩放期仅冻结顶层窗口重绘：WM_SETREDRAW 会连带挂起该窗口及其全部子 HWND 的擦除/绘制与 Configure 派发，
# 松手后用 RedrawWindow(ALLCHILDREN|UPDATENOW) 一次完整恢复。不覆盖 WndProc、不启用 WS_EX_COMPOSITED。
WM_SETREDRAW = 0x000B
RDW_INVALIDATE = 0x0001
RDW_ERASE = 0x0004
RDW_ALLCHILDREN = 0x0080
RDW_UPDATENOW = 0x0100
RDW_FRAME = 0x0400
RECOVER_REDRAW_FLAGS = RDW_INVALIDATE | RDW_ERASE | RDW_FRAME | RDW_ALLCHILDREN | RDW_UPDATENOW


def _ensure_win32_move_protos():
    u32 = ctypes.windll.user32
    u32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    u32.GetCursorPos.restype = wintypes.BOOL
    u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    u32.GetWindowRect.restype = wintypes.BOOL
    u32.IsWindow.argtypes = [wintypes.HWND]
    u32.IsWindow.restype = wintypes.BOOL
    u32.ReleaseCapture.argtypes = []
    u32.ReleaseCapture.restype = wintypes.BOOL
    u32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    u32.GetAsyncKeyState.restype = wintypes.SHORT
    u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    u32.PostMessageW.restype = wintypes.BOOL
    u32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, wintypes.UINT]
    u32.SetWindowPos.restype = wintypes.BOOL


class StatusDot(tk.Canvas):
    _follow_parent_bg = True

    def __init__(self, master, color, size=8, bg=None):
        self._color = color
        self._sz = size
        self._bg = bg or uk.parent_bg(master)
        self._photo_ref = None
        self._item = None
        super().__init__(master, bg=self._bg, width=S(size + 4), height=S(size + 4),
                         highlightthickness=0, bd=0)
        self._draw()
        self.bind("<Configure>", self._recenter, add="+")

    def _draw(self):
        bg = self._bg
        if str(self.cget("bg")) != bg:
            super().configure(bg=bg)
        w = self.winfo_width()
        h = self.winfo_height()
        if w < 4 or h < 4:
            w = h = S(self._sz + 4)
        im = uk.pil_circle(max(2, S(self._sz)), self._color)
        self._item, self._photo_ref = uk.canvas_set_img(self, self._item, w / 2, h / 2, im, anchor="center")

    def _recenter(self, _e=None):
        if self._item is None:
            return
        w = self.winfo_width()
        h = self.winfo_height()
        if w >= 4 and h >= 4:
            self.coords(self._item, w / 2, h / 2)

    def bind_recenter(self):
        self.bind("<Configure>", self._recenter, add="+")

    def set_color(self, color):
        if color != self._color:
            self._color = color
            self._draw()

    def set_bg(self, bg):
        if bg and bg != self._bg:
            self._bg = bg
            super().configure(bg=bg)


class NavItem(tk.Canvas):
    """侧栏导航项：展开态（图标+文字+可选角标）与折叠态（纯图标）。"""

    def __init__(self, master, icon, label, command, collapsed=False, height=40, font_size=13):
        self.icon_name = icon
        self.label = label
        self.command = command
        self.collapsed = collapsed
        self.font_size = font_size
        self._active = False
        self._hover = False
        self._badge = ""
        self._img_cache = {}
        self._draw_sig = None
        self._height_logical = height
        super().__init__(master, bg=C("shell"), height=S(height), highlightthickness=0, bd=0, cursor="hand2")
        self.bind("<Enter>", self._enter)
        self.bind("<Leave>", self._leave)
        self.bind("<ButtonRelease-1>", lambda e: self.command(self.label))
        self.bind("<Configure>", lambda e: self._redraw() if e.width >= 20 else None)

    def set_active(self, active: bool):
        active = bool(active)
        if active != self._active:
            self._active = active
            self._redraw()

    def set_badge(self, text: str):
        text = str(text or "")
        if text != self._badge:
            self._badge = text
            self._redraw()

    def _enter(self, _e):
        self._hover = True
        self._redraw()

    def _leave(self, _e):
        self._hover = False
        self._redraw()

    def _icon_photo(self, color, px):
        key = (self.icon_name, color, px)
        if key not in self._img_cache:
            self._img_cache[key] = ImageTk.PhotoImage(icon_image(self.icon_name, color, px))
        return self._img_cache[key]

    def _redraw(self):
        w = self.winfo_width()
        if w < 20:
            return
        h = S(self._height_logical)
        pbg = uk.parent_bg(self.master)
        bg = C("active") if self._active else (C("hover") if self._hover else pbg)
        sig = (w, h, bg, pbg, self._active, self._hover, self._badge, self.collapsed)
        if sig == self._draw_sig:
            return
        self._draw_sig = sig
        super().configure(bg=pbg)
        self.delete("all")
        self._bg_photo_ref = None
        if self.collapsed:
            pad = max(S(8), int((w - S(36)) / 2))
            x1, x2 = pad, w - pad
        else:
            x1, x2 = S(2), w - S(2)
        if bg != pbg:
            pil_bg = uk.pil_rr(max(2, x2 - x1), max(2, h - S(4)), S(9), bg)
            _it, self._bg_photo_ref = uk.canvas_set_img(self, None, x1, S(2), pil_bg, anchor="nw")
        fg = C("text") if self._active else (C("text") if self._hover else C("text2"))
        px = S(18)
        im = self._icon_photo(fg, px)
        self._cur_img = im
        if self.collapsed:
            self.create_image(w / 2, h / 2, image=im)
        else:
            self.create_image(S(22), h / 2, image=im)
            self.create_text(S(40), h / 2, text=self.label, font=F(self.font_size, "medium" if self._active else "regular"),
                             fill=fg, anchor="w")
            if self._badge:
                self.create_text(x2 - S(12), h / 2, text=self._badge, font=F(11, mono=True),
                                 fill=C("accent") if self._active else C("text3"), anchor="e")

def _row_status_dot(parent, color, size, x, y, w=15, h=16):
    """表格行内状态圆点的复用友好构造器：复用已有 StatusDot 且仅在颜色变化时重绘圆点。"""
    bg = uk.parent_bg(parent)
    dot = uk._recycle_claim(parent, lambda wg: isinstance(wg, StatusDot))
    if dot is None:
        dot = StatusDot(parent, color, size=size, bg=bg)
        uk._recycle_track(dot)
    else:
        dot.set_color(color)
        dot.set_bg(bg)
    dot.place(x=S(x), y=S(y), width=S(w), height=S(h))
    return dot


class MonitorGUI:
    def __init__(self, engine, db, cfg, secret_store, paths: dict, actions: dict, start_visible: bool = True):
        self.engine = engine
        self.db = db
        self.cfg = cfg
        self.secrets = secret_store
        self.paths = paths
        self.actions = actions

        enable_high_dpi()
        n_fonts = load_private_fonts()
        logger.info("开源字体私有加载完成（%d/5），启用无边框界面", n_fonts)

        self.scale = compute_ui_scale()
        self._is_dark_eff = False
        self._theme_override = None
        self.palette = dict(LIGHT_PALETTE)
        self.root = self._make_root()
        self.font_spec = FontSpec(self.root, self.scale)
        uk.set_context(self.scale, self.font_spec, self.palette)

        self._ui_queue = queue.Queue()
        self._visible = False
        self._destroyed = False
        self._refresh_job = None
        self._ui_queue_job = None
        self._current_page = "监控概览"
        self._maximized = False
        self._sidebar_collapsed = False
        self._restore_geom = None
        self._pause_reasons = set()
        self._post_sync_job = None
        self._move_watch_job = None
        self._move_watch_deadline = 0.0
        self._maximize_chrome_dirty = False
        self._drag_origin = None
        self._fallback_drag_active = False
        self._fallback_target = None
        self._drag_fallback_job = None
        self._settings_cat = "push"
        self._settings_draft = dict(cfg.data)
        self._active_set_controls = []
        self._settings_initialised = False
        self._history_filter_map = {}
        self._last_anchor_sig = None
        self._last_history_sig = None
        self._last_push_sig = None
        self._push_sel_id = None
        self._avatar_img_cache = {}
        self._avatar_jobs_inflight = set()
        self._avatar_pool = None
        self._avatar_pool_lock = threading.Lock()
        self._avatar_pil_font_cache = {}
        self._anchor_rows = {}
        self._anchor_top_line = None
        self._anchor_empty_box = None
        self._ui_coalesce_tags = set()
        self._ui_coalesce_lock = threading.Lock()
        self._gui_perf = {
            "tick_count": 0, "tick_avg_ms": 0.0, "tick_max_ms": 0.0,
            "ui_cb_count": 0, "ui_cb_over_50ms": 0, "ui_cb_max_ms": 0.0,
            "ui_queue_max_backlog": 0, "ui_queue_last_batch_count": 0, "ui_queue_budget_exits": 0,
        }
        self._modals = []
        try:
            self.engine.gui_perf_provider = self.get_gui_perf_stats
        except Exception:
            pass

        self.root.configure(bg=C("shell"))
        self.root.title("B站直播监控助手")
        self.root.minsize(S(940), S(600))
        self.root.protocol("WM_DELETE_WINDOW", self.hide_window)
        try:
            ensure_app_icon(paths.get("icon_path") or os.path.join(paths["home"], "app.ico"))
            self.root.iconbitmap(paths.get("icon_path") or os.path.join(paths["home"], "app.ico"))
        except Exception as e:
            logger.debug("设置窗口图标失败: %s", e)

        self._build_shell()
        self._apply_win32_frameless()
        self._place_default_window()

        self._ui_queue_job = self.root.after(90, self._process_ui_queue)
        self.root.bind("<MouseWheel>", self._on_global_wheel, add="+")
        if start_visible:
            self._visible = True
            self._show_impl()
        else:
            self.root.withdraw()

    # ---------------- 基础初始化与 Win32 无边框 ----------------
    def _make_root(self):
        r = tk.Tk()
        r.withdraw()
        r.overrideredirect(True)
        return r

    @property
    def hwnd(self):
        if not hasattr(self, "_hwnd") or not self._hwnd:
            try:
                u32 = ctypes.windll.user32
                u32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
                u32.GetAncestor.restype = wintypes.HWND
                self._hwnd = int(u32.GetAncestor(self.root.winfo_id(), 2) or self.root.winfo_id())
            except Exception:
                self._hwnd = int(self.root.winfo_id())
        return self._hwnd

    def _apply_win32_frameless(self):
        try:
            u32 = ctypes.windll.user32
            u32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
            u32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
            u32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
            u32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
            u32.SetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
            u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
            u32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                        ctypes.c_int, ctypes.c_int, wintypes.UINT]

            hwnd = self.hwnd
            GWL_EXSTYLE = -20
            ex = u32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
            ex = (ex & ~0x80) | 0x40000  # 去 WS_EX_TOOLWINDOW，加 WS_EX_APPWINDOW（任务栏/Alt-Tab 正常显示）
            u32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex)
            u32.SetWindowTextW(hwnd, "B站直播监控助手")
            root_title = self.root.wm_title()
            if root_title != "B站直播监控助手":
                self.root.title("B站直播监控助手")

            # 应用 AUMID 与图标（窗口类图标 + WM_SETICON + 窗口 PropertyStore AUMID，句柄缓存复用不泄漏）
            icon_path = self.paths.get("icon_path") or os.path.join(paths_home(self.paths), "app.ico")
            from app.taskbar import apply_window_identity, set_app_user_model_id
            set_app_user_model_id()
            apply_window_identity(hwnd, icon_path)

            try:
                import ctypes as _ct
                dwm = _ct.windll.dwmapi
                pref = _ct.c_int(2)  # DWMWCP_ROUND
                dwm.DwmSetWindowAttribute(wintypes.HWND(hwnd), 33, _ct.byref(pref), _ct.sizeof(pref))
                dark_flag = _ct.c_int(1 if self._is_dark_eff else 0)
                dwm.DwmSetWindowAttribute(wintypes.HWND(hwnd), 20, _ct.byref(dark_flag), _ct.sizeof(dark_flag))
            except Exception:
                pass
            # SWP_FRAMECHANGED | SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER
            u32.SetWindowPos(wintypes.HWND(hwnd), None, 0, 0, 0, 0, 0x0020 | 0x0001 | 0x0002 | 0x0040)
        except Exception as e:
            logger.warning("无边框 Win32 样式应用异常: %s", e)

    def _primary_work_area(self):
        try:
            rect = wintypes.RECT()
            ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)
            return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
        except Exception:
            sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
            return 0, 0, sw, sh - 48

    def _place_default_window(self):
        l, t, r, b = self._primary_work_area()
        max_w = max(600, int((r - l) * 0.92))
        max_h = max(520, int((b - t) * 0.92))
        w = min(S(1200), max_w)
        h = min(S(780), max_h)
        w = max(S(940), w)
        h = max(S(600), h)
        x = int(l + ((r - l) - w) / 2)
        y = int(t + ((b - t) - h) / 2)
        self.root.geometry(f"{w}x{h}+{x}+{y}")
        self._restore_geom = (w, h, x, y)

    # ---------------- 窗口 chrome 交互：拖拽 / 缩放 / 最小化 / 最大化 ----------------
    def _window_rect(self):
        """纯 Win32 读取顶层窗口物理屏幕矩形 (x, y, w, h)，支持多显示器负坐标与高 DPI。"""
        try:
            u32 = ctypes.windll.user32
            _ensure_win32_move_protos()
            rc = wintypes.RECT()
            u32.GetWindowRect(wintypes.HWND(self.hwnd), ctypes.byref(rc))
            return int(rc.left), int(rc.top), int(rc.right - rc.left), int(rc.bottom - rc.top)
        except Exception:
            return self.root.winfo_x(), self.root.winfo_y(), self.root.winfo_width(), self.root.winfo_height()

    # ---- 移动/缩放期间暂停周期 UI 刷新（不影响后台监控线程、Bark 推送与持久化） ----
    def _begin_interactive_pause(self, reason: str):
        reasons = getattr(self, "_pause_reasons", None)
        if reasons is None:
            self._pause_reasons = set()
            reasons = self._pause_reasons
        reasons.add(reason)
        if self._refresh_job is not None:
            try:
                self.root.after_cancel(self._refresh_job)
            except Exception:
                pass
            self._refresh_job = None

    def _end_interactive_pause(self, reason: str, sync: bool = False):
        reasons = getattr(self, "_pause_reasons", None)
        if reasons is None:
            return
        reasons.discard(reason)
        if not reasons and not self._destroyed:
            if sync:
                self._schedule_post_interactive_sync()
            else:
                self._schedule_refresh()

    def _schedule_post_interactive_sync(self):
        if self._destroyed:
            return
        if getattr(self, "_post_sync_job", None) is None:
            self._post_sync_job = self.root.after(20, self._run_post_interactive_sync)

    def _run_post_interactive_sync(self):
        self._post_sync_job = None
        if self._destroyed or not self._visible:
            return
        self._pause_reasons.difference_update({"chrome_drag", "native_loop", "grip_resize"})
        if not self._maximized and getattr(self, "_resize_state", None) is None:
            rx, ry, rw, rh = self._window_rect()
            self._restore_geom = (rw, rh, rx, ry)
        if getattr(self, "_maximize_chrome_dirty", False):
            self._maximize_chrome_dirty = False
            try:
                self._sync_maximize_visuals()
            except Exception:
                pass
        try:
            self.refresh_current_page(force=True)
        except Exception as e:
            logger.debug("交互结束后界面同步异常: %s", e)
        self._schedule_refresh()

    # ---- 顶栏拖动：仅首次越过阈值时交接到 Windows 原生模态移动循环，后续移动零 Python 回调 ----
    def _chrome_drag_start(self, e):
        uk.Tooltip.set_suppressed(True)
        x, y, w, h = self._window_rect()
        self._drag_origin = (int(e.x_root), int(e.y_root), x, y, w, h)
        self._fallback_drag_active = False
        self._fallback_target = None

    def _chrome_drag_move(self, e):
        if self._drag_origin is None:
            return
        sx, sy, wx, wy, ww, wh = self._drag_origin
        dx, dy = int(e.x_root) - sx, int(e.y_root) - sy
        if abs(dx) < 4 and abs(dy) < 4:
            return

        if getattr(self, "_fallback_drag_active", False):
            self._fallback_target = (int(wx + dx), int(wy + dy))
            if getattr(self, "_drag_fallback_job", None) is None:
                self._drag_fallback_job = self.root.after(15, self._flush_fallback_drag)
            return

        # 越过拖拽阈值：清除 _drag_origin 并一次性移交给 Windows 原生移动循环
        self._drag_origin = None
        self._begin_interactive_pause("chrome_drag")
        handed_off = False
        try:
            u32 = ctypes.windll.user32
            _ensure_win32_move_protos()
            if self._maximized:
                # 最大化状态拖出：先按抓取点在顶栏横向比例原位还原尺寸，再移交原生移动循环
                pt = wintypes.POINT()
                u32.GetCursorPos(ctypes.byref(pt))
                cx, cy = int(pt.x), int(pt.y)
                rw, rh = (self._restore_geom[:2] if self._restore_geom else (S(1200), S(780)))
                fx = (sx - wx) / max(1, ww)
                nx = int(round(cx - rw * fx))
                ny = max(0, int(round(cy - S(22))))
                self._maximized = False
                self._restore_geom = (int(rw), int(rh), nx, ny)
                u32.SetWindowPos(wintypes.HWND(self.hwnd), None, nx, ny, int(rw), int(rh), SWP_MOVE_FLAGS)
                self._maximize_chrome_dirty = True
            # 异步投递系统移动命令并立即返回：由 Windows 在自身 C 层启动原生模态移动循环（与 WM_NCHITTEST=HTCAPTION
            # 触发的是同一套原生机制），不安装任何 Python WndProc 回调、不逐帧调用 geometry、不触发 ctypes GIL 重入
            u32.ReleaseCapture()
            ok = u32.PostMessageW(wintypes.HWND(self.hwnd), WM_SYSCOMMAND, SC_MOVE_HTCAPTION, 0)
            handed_off = bool(ok)
            if handed_off:
                self._move_watch_deadline = time.monotonic() + 30.0
                if getattr(self, "_move_watch_job", None) is None:
                    self._move_watch_job = self.root.after(80, self._watch_native_move_end)
        except Exception as ex:
            logger.debug("原生窗口移动交接异常，回退合并帧移动: %s", ex)

        if not handed_off:
            # 回退方案也不逐事件调用 root.geometry()，而是合并帧 SetWindowPos
            self._drag_origin = (sx, sy, wx, wy, ww, wh)
            self._fallback_drag_active = True
            self._fallback_target = (int(wx + dx), int(wy + dy))
            if getattr(self, "_drag_fallback_job", None) is None:
                self._drag_fallback_job = self.root.after(15, self._flush_fallback_drag)
            return

    def _flush_fallback_drag(self):
        self._drag_fallback_job = None
        pos = getattr(self, "_fallback_target", None)
        if pos is None or self._destroyed:
            return
        try:
            nx, ny = pos
            u32 = ctypes.windll.user32
            _ensure_win32_move_protos()
            u32.SetWindowPos(wintypes.HWND(self.hwnd), None, int(nx), int(ny), 0, 0,
                            0x0001 | SWP_MOVE_FLAGS)  # SWP_NOSIZE 其余标志
        except Exception:
            pass

    def _chrome_drag_end(self, _e=None):
        uk.Tooltip.set_suppressed(False)
        self._drag_origin = None
        if getattr(self, "_fallback_drag_active", False):
            self._fallback_drag_active = False
            job = getattr(self, "_drag_fallback_job", None)
            if job is not None:
                try:
                    self.root.after_cancel(job)
                except Exception:
                    pass
                self._drag_fallback_job = None
            self._flush_fallback_drag()
            rx, ry, rw, rh = self._window_rect()
            self._restore_geom = (rw, rh, rx, ry)
            self._end_interactive_pause("chrome_drag", sync=True)

    def _watch_native_move_end(self):
        """原生移动循环期间只按 60ms 节奏查询物理左键状态（零布局/零绘制），松手即恢复一次刷新。"""
        self._move_watch_job = None
        if self._destroyed:
            return
        try:
            u32 = ctypes.windll.user32
            _ensure_win32_move_protos()
            still_down = bool(u32.GetAsyncKeyState(0x01) & 0x8000)  # VK_LBUTTON
        except Exception:
            still_down = False
        if still_down and time.monotonic() < getattr(self, "_move_watch_deadline", 0.0) and self._visible:
            self._move_watch_job = self.root.after(60, self._watch_native_move_end)
            return
        self._end_interactive_pause("chrome_drag", sync=True)

    def _minimize(self):
        self.root.update_idletasks()
        ctypes.windll.user32.ShowWindow(wintypes.HWND(self.hwnd), 6)  # SW_MINIMIZE

    def _toggle_maximize(self):
        uk.Tooltip.hide_all()
        self._maximized = not self._maximized
        if self._maximized:
            self._restore_geom = (self.root.winfo_width(), self.root.winfo_height(),
                                  self.root.winfo_x(), self.root.winfo_y())
        else:
            if self._restore_geom:
                self.root.geometry(f"{self._restore_geom[0]}x{self._restore_geom[1]}"
                                   f"+{self._restore_geom[2]}+{self._restore_geom[3]}")
        self._apply_maximize_chrome()

    def _apply_maximize_chrome(self):
        u32 = ctypes.windll.user32
        hwnd = self.hwnd
        self.root.update_idletasks()
        if self._maximized:
            class MONITORINFO(ctypes.Structure):
                _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                            ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]
            mi = MONITORINFO()
            mi.cbSize = ctypes.sizeof(MONITORINFO)
            mon = u32.MonitorFromWindow(wintypes.HWND(hwnd), 2)
            u32.GetMonitorInfoW(wintypes.HWND(mon) and mon, ctypes.byref(mi))
            rc = mi.rcWork
            x, y, w, h = int(rc.left), int(rc.top), int(rc.right - rc.left), int(rc.bottom - rc.top)
            self.outer_shell.pack_configure(padx=0, pady=0)
            u32.SetWindowPos(wintypes.HWND(hwnd), None, x, y, w, h, 0x0040)
            self.root.geometry(f"{w}x{h}+{x}+{y}")
        else:
            self.outer_shell.pack_configure(padx=0, pady=0)
            if self._restore_geom:
                w, h, x, y = self._restore_geom
                self.root.geometry(f"{w}x{h}+{x}+{y}")
            u32.SetWindowPos(wintypes.HWND(hwnd), None, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0040)
        self._sync_maximize_visuals()

    def _sync_maximize_visuals(self):
        """只同步最大化/还原外观（图标、圆角、缩放把手），不改写窗口位置尺寸（供拖拽还原后使用）。"""
        self.max_btn.set_icon("restore" if self._maximized else "max")
        self._surface_radius = 0 if self._maximized else S(16)
        self._draw_surface_bg()
        self._place_grips()

    def _bind_resize_handles(self):
        self._grip_widgets = {}

        def mk(name, cursor):
            g = tk.Frame(self.root, bg=C("shell"), cursor=cursor, highlightthickness=0, bd=0)
            g.bind("<ButtonPress-1>", lambda e, n=name: self._resize_start(e, n))
            g.bind("<B1-Motion>", self._resize_move)
            g.bind("<ButtonRelease-1>", self._resize_end)
            self._grip_widgets[name] = g
            self._grips.append(g)

        mk("n", "size_ns")
        mk("s", "size_ns")
        mk("s_left", "size_ns")
        mk("w", "size_we")
        mk("e", "size_we")
        mk("nw", "size_nw_se")
        mk("ne", "size_ne_sw")
        mk("sw", "size_ne_sw")
        mk("se", "size_nw_se")
        # 把手全部使用相对定位由 Tk 自动跟随窗口尺寸；仅侧栏宽度变化时同步一次底边分段位置
        self._last_sidebar_w = 0
        self.sidebar.bind("<Configure>", self._sync_grip_layout, add="+")
        self._place_grips()

    def _sync_grip_layout(self, _e=None):
        try:
            sw_w = self.sidebar.winfo_width()
            if sw_w > 0 and abs(sw_w - getattr(self, "_last_sidebar_w", 0)) > 2:
                self._last_sidebar_w = sw_w
                self.after_idle(self._place_grips_now)
        except Exception:
            pass

    def _place_grips(self):
        self._place_grips_now()

    def _place_grips_now(self):
        if self._destroyed or not hasattr(self, "_grip_widgets"):
            return
        try:
            sw_w = max(80, self.sidebar.winfo_width())
            self._last_sidebar_w = self.sidebar.winfo_width()
            ch_h = S(44)
            c_shell = C("shell")
            c_surf = C("surface")
            if self._maximized:
                for g in self._grip_widgets.values():
                    if str(g.winfo_manager()) == "place":
                        g.place_forget()
                return
            # 左侧/上侧/左上为 shell 色，右侧/下右为 surface 色；全部相对定位一次放置后不再重排
            gw = {
                "n": (dict(x=0, y=0, relwidth=1.0, width=0, height=4), c_shell),
                "w": (dict(x=0, y=0, width=4, relheight=1.0, height=0), c_shell),
                "sw": (dict(x=0, rely=1.0, y=-10, width=10, height=10), c_shell),
                "nw": (dict(x=0, y=0, width=10, height=10), c_shell),
                "ne": (dict(relx=1.0, x=-10, y=0, width=10, height=10), c_shell),
                "e": (dict(relx=1.0, x=-4, y=ch_h, width=4, relheight=1.0, height=-ch_h - 10), c_surf),
                "se": (dict(relx=1.0, x=-10, rely=1.0, y=-10, width=10, height=10), c_surf),
                "s": (dict(x=sw_w, rely=1.0, y=-4, relwidth=1.0, width=-sw_w, height=4), c_surf),
                "s_left": (dict(x=0, rely=1.0, y=-4, width=sw_w, height=4), c_shell),
            }
            for k, (place_kw, col) in gw.items():
                wgt = self._grip_widgets[k]
                if str(wgt.cget("bg")) != col:
                    wgt.configure(bg=col)
                if str(wgt.winfo_manager()) != "place":
                    wgt.place(**place_kw)
                    wgt.lift()
                else:
                    wgt.place_configure(**place_kw)
        except Exception:
            pass

    def _set_tables_resize_active(self, active: bool):
        for pg in self.pages.values():
            stack = [pg]
            while stack:
                w = stack.pop()
                if isinstance(w, uk.DataTable):
                    try:
                        w.set_resize_active(active)
                    except Exception:
                        pass
                try:
                    stack.extend(w.winfo_children())
                except Exception:
                    pass

    def _set_window_redraw(self, enabled: bool, repaint: bool = True):
        """仅对顶层窗口开关重绘（连带挂起/恢复全部子 HWND），绝不遍历子窗口或挂钩 WndProc。"""
        if self._destroyed:
            return
        try:
            u32 = ctypes.windll.user32
            u32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            u32.SendMessageW.restype = ctypes.c_ssize_t
            u32.RedrawWindow.argtypes = [wintypes.HWND, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
            u32.RedrawWindow.restype = wintypes.BOOL
            hwnd = wintypes.HWND(self.hwnd)
            u32.SendMessageW(hwnd, WM_SETREDRAW, 1 if enabled else 0, 0)
            if enabled and repaint:
                # 一次完整擦除+重绘整窗与所有子窗口，避免恢复后白块/残影
                u32.RedrawWindow(hwnd, None, None, RECOVER_REDRAW_FLAGS)
        except Exception as ex:
            logger.debug("顶层窗口重绘开关异常 enabled=%s: %s", enabled, ex)

    def _resize_start(self, e, edge):
        uk.Tooltip.set_suppressed(True)
        self._set_tables_resize_active(True)
        self._begin_interactive_pause("grip_resize")
        self._set_window_redraw(False)
        x, y, w, h = self._window_rect()
        self._resize_state = (edge, int(e.x_root), int(e.y_root), x, y, w, h)
        self._resize_watch_deadline = time.monotonic() + 30.0
        if getattr(self, "_resize_watch_job", None) is None:
            self._resize_watch_job = self.root.after(80, self._watch_resize_end)

    def _watch_resize_end(self):
        """兜底：鼠标移出窄把手后松手时 <ButtonRelease-1> 可能丢失，只读检测左键抬起并结束缩放，避免重绘冻结残留。"""
        self._resize_watch_job = None
        if self._destroyed or getattr(self, "_resize_state", None) is None:
            return
        still_down = False
        try:
            u32 = ctypes.windll.user32
            still_down = bool(u32.GetAsyncKeyState(0x01) & 0x8000)  # VK_LBUTTON
        except Exception:
            pass
        if still_down and time.monotonic() < getattr(self, "_resize_watch_deadline", 0.0):
            self._resize_watch_job = self.root.after(80, self._watch_resize_end)
        else:
            self._resize_end()

    def _resize_move(self, e):
        if not hasattr(self, "_resize_state") or self._maximized:
            return
        edge, sx, sy, x0, y0, w0, h0 = self._resize_state
        dx, dy = e.x_root - sx, e.y_root - sy
        minw, minh = S(940), S(600)
        x, y, w, h = x0, y0, w0, h0
        if "e" in edge:
            w = max(minw, w0 + dx)
        if "s" in edge:
            h = max(minh, h0 + dy)
        if "w" in edge:
            w = max(minw, w0 - dx)
            x = x0 + (w0 - w)
        if "n" in edge:
            h = max(minh, h0 - dy)
            y = y0 + (h0 - h)
        self._pending_geom = (int(x), int(y), int(w), int(h))
        if getattr(self, "_resize_job", None) is None:
            self._resize_job = self.root.after(15, self._flush_resize)

    def _flush_resize(self):
        self._resize_job = None
        geom = getattr(self, "_pending_geom", None)
        if not geom:
            return
        x, y, w, h = geom
        try:
            u32 = ctypes.windll.user32
            u32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                         ctypes.c_int, ctypes.c_int, wintypes.UINT]
            # SWP_NOZORDER | SWP_NOACTIVATE：缩放期间已用 WM_SETREDRAW 冻结重绘，
            # 让系统拉伸旧窗口画面填充新区域（不再加 SWP_NOCOPYBITS，避免暴露空白条带）
            u32.SetWindowPos(wintypes.HWND(self.hwnd), None, x, y, w, h, 0x0004 | 0x0010)
        except Exception:
            try:
                self.root.geometry(f"{w}x{h}+{x}+{y}")
            except Exception:
                pass

    def _resize_end(self, _e=None):
        for attr in ("_resize_job", "_resize_watch_job"):
            job = getattr(self, attr, None)
            if job is not None:
                try:
                    self.root.after_cancel(job)
                except Exception:
                    pass
                setattr(self, attr, None)
        try:
            self._flush_resize()
        finally:
            # 先只解除冻结、不立刻整窗重绘，等 Tk 几何同步到最终尺寸后再统一画一次，避免双重绘制
            self._set_window_redraw(True, repaint=False)
        self._resize_state = None
        # WM_SETREDRAW 期间系统挂起了 WM_SIZE，恢复后必须把 Tk 内部几何同步到最终真实矩形，
        # 否则控件仍按旧尺寸排版、右侧留白
        rx, ry, rw, rh = self._window_rect()
        self._restore_geom = (rw, rh, rx, ry)
        try:
            self.root.geometry(f"{rw}x{rh}+{rx}+{ry}")
            self.root.update_idletasks()
        except Exception as ex:
            logger.debug("缩放结束同步最终几何异常: %s", ex)
        self._set_tables_resize_active(False)
        self._set_window_redraw(True, repaint=True)
        self._pause_reasons.discard("grip_resize")
        uk.Tooltip.set_suppressed(False)
        self._schedule_post_interactive_sync()

    def _effective_dark(self, mode: str | None = None) -> bool:
        m = mode or self.cfg.get("theme", "System")
        if m == "Dark":
            return True
        if m == "Light":
            return False
        return windows_prefers_dark()

    def apply_theme(self, mode: str, persist: bool = False):
        if mode not in ("System", "Light", "Dark"):
            mode = "System"
        self._theme_override = mode
        self._settings_draft["theme"] = mode
        if persist:
            self.cfg.save({"theme": mode})
        self._is_dark_eff = self._effective_dark(mode)
        self.palette = dict(DARK_PALETTE if self._is_dark_eff else LIGHT_PALETTE)
        self._rebuild_ui()

    def _rebuild_ui(self):
        if self._destroyed:
            return
        self._snapshot_settings_controls()
        self._preserve = {
            "hist_date": self.hist_date_entry.get() if hasattr(self, "hist_date_entry") else "",
            "anchor_search": self.anchor_search.get() if hasattr(self, "anchor_search") else "",
        }
        geom = self.root.geometry()
        was_visible = self._visible
        uk.set_context(self.scale, self.font_spec, self.palette)
        uk._IMG_CACHE.clear()
        self._avatar_img_cache.clear()
        for m in list(getattr(self, "_modals", [])):
            try:
                m.close()
            except Exception:
                pass
        self._modals = []
        for ch in list(self.root.winfo_children()):
            try:
                ch.destroy()
            except Exception:
                pass
        self._grips = []
        self.root.configure(bg=C("shell"))
        self._build_shell()
        self._apply_win32_frameless()
        self.root.geometry(geom)
        self._place_pages()
        self._show_page(self._current_page, initial=True)
        if self._maximized:
            self._apply_maximize_chrome()
        if not was_visible:
            self.root.withdraw()

    def _build_shell(self):
        self._is_dark_eff = self._effective_dark(getattr(self, "_theme_override", None) or self.cfg.get("theme", "System"))
        self.palette = dict(DARK_PALETTE if self._is_dark_eff else LIGHT_PALETTE)
        uk.set_context(self.scale, self.font_spec, self.palette)
        self._surface_radius = 0 if self._maximized else S(16)
        self._grips = []
        self._img_refs = []

        self.outer_shell = tk.Frame(self.root, bg=C("shell"), bd=0)
        self.outer_shell.pack(fill="both", expand=True, padx=0, pady=0)

        # 顶部通栏（与侧栏同浅灰底，无割裂横线）
        self.chrome = tk.Frame(self.outer_shell, bg=C("shell"), height=S(44))
        self.chrome.pack(fill="x", side="top")
        self.chrome.pack_propagate(False)

        left_ch = tk.Frame(self.chrome, bg=C("shell"))
        left_ch.pack(side="left", fill="y", padx=(S(10), 0))
        IconButton = uk.IconButton
        self._mk_icon_btn(left_ch, "panel", self._toggle_sidebar, size=32, icon_size=16,
                          tooltip="折叠 / 展开侧栏").pack(side="left", padx=(0, S(8)))

        # 应用小标（墨黑声波小圆角方块）+ 面包屑
        logo_cv = tk.Canvas(left_ch, bg=C("shell"), width=S(22), height=S(22), highlightthickness=0, bd=0)
        logo_cv.pack(side="left", padx=(0, S(9)), pady=S(11))
        im = ImageTk.PhotoImage(icon_image_logo(C("primary"), C("on_primary"), S(20)))
        self._img_refs.append(im)
        logo_cv.create_image(S(11), S(11), image=im)

        crumb1 = tk.Label(left_ch, text="B站直播监控", font=F(12.5), bg=C("shell"), fg=C("text3"), bd=0)
        crumb1.pack(side="left")
        crumb_sep = tk.Label(left_ch, text="  /  ", font=F(12.5), bg=C("shell"), fg=C("border3"), bd=0)
        crumb_sep.pack(side="left")
        self.crumb_page = tk.Label(left_ch, text=self._current_page, font=F(12.5, "medium"),
                                   bg=C("shell"), fg=C("text"), bd=0)
        self.crumb_page.pack(side="left")

        right_ch = tk.Frame(self.chrome, bg=C("shell"))
        right_ch.pack(side="right", fill="y")
        self._mk_icon_btn(right_ch, "contrast", self._toggle_theme_quick, size=44, icon_size=16,
                          tooltip="切换浅色 / 深色", rounded=0).pack(side="left")
        self._mk_icon_btn(right_ch, "minus", self._minimize, size=46, icon_size=16,
                          rounded=0, height=S(44)).pack(side="left")
        self.max_btn = self._mk_icon_btn(right_ch, "restore" if self._maximized else "max",
                                        self._toggle_maximize, size=46, icon_size=15,
                                        tooltip="最大化 / 还原", rounded=0)
        self.max_btn.configure(height=S(44))
        self.max_btn.pack(side="left")
        close_b = uk.IconButton(right_ch, "close", self.hide_window, size=46, icon_size=15,
                                tooltip="隐藏到托盘（监控继续运行）", color_key="text2",
                                hover_bg="#E5484D", hover_fg="#FFFFFF", rounded=0)
        close_b.configure(height=S(44))
        close_b.pack(side="left")

        for wgt in (self.chrome, left_ch, logo_cv, crumb1, crumb_sep, self.crumb_page):
            wgt.bind("<ButtonPress-1>", self._chrome_drag_start)
            wgt.bind("<B1-Motion>", self._chrome_drag_move)
            wgt.bind("<ButtonRelease-1>", self._chrome_drag_end)
            wgt.bind("<Double-Button-1>", lambda e: self._toggle_maximize())

        # 主体：左浅灰侧栏 + 右侧圆角白画布
        body_wrap = tk.Frame(self.outer_shell, bg=C("shell"))
        body_wrap.pack(fill="both", expand=True)
        self.body_wrap = body_wrap

        self.sidebar = tk.Frame(body_wrap, bg=C("shell"))
        self.sidebar.pack(side="left", fill="y")

        main_wrap = tk.Frame(body_wrap, bg=C("shell"))
        main_wrap.pack(side="left", fill="both", expand=True)
        self.main_wrap = main_wrap

        self.surface_canvas = tk.Canvas(main_wrap, bg=C("shell"), highlightthickness=0, bd=0)
        self.surface_canvas.place(x=0, y=0, relwidth=1, relheight=1)

        self.page_host = tk.Frame(main_wrap, bg=C("surface"))
        self.page_host.place(x=0, y=S(16), relwidth=1, relheight=1, height=-S(16))
        self.page_host.lift(self.surface_canvas)

        self._build_sidebar_content()

        # 页面内通用顶栏（标题 + 副标题 + 右侧操作）
        self.page_header = tk.Frame(self.page_host, bg=C("surface"), height=S(78))
        self.page_header.pack(fill="x")
        self.page_header.pack_propagate(False)
        ph_left = tk.Frame(self.page_header, bg=C("surface"))
        ph_left.pack(side="left", fill="y", padx=(S(28), 0), pady=(S(15), S(12)))
        self.page_title_lbl = tk.Label(ph_left, text=self._current_page, font=F(21, "medium"),
                                       bg=C("surface"), fg=C("text"), anchor="w", bd=0)
        self.page_title_lbl.pack(anchor="w")
        self.page_sub_lbl = tk.Label(ph_left, text=PAGE_SUBTITLES.get(self._current_page, ""),
                                     font=F(12), bg=C("surface"), fg=C("text3"), anchor="w", bd=0)
        self.page_sub_lbl.pack(anchor="w", pady=(S(3), 0))

        ph_right = tk.Frame(self.page_header, bg=C("surface"))
        ph_right.pack(side="right", padx=(0, S(28)), pady=S(22))
        self.top_pause_btn = uk.Button(ph_right, text="暂停监控", kind="secondary",
                                       width=98, height=34, font_size=12.5, command=self._toggle_pause)
        self.top_pause_btn.pack(side="left", padx=(0, S(8)))
        self.top_check_btn = uk.Button(ph_right, text="立即检测", kind="primary", icon="refresh",
                                       width=112, height=34, font_size=12.5, command=self._check_now)
        self.top_check_btn.pack(side="left")

        tk.Frame(self.page_host, bg=C("border1"), height=1).pack(fill="x")
        self.page_container = tk.Frame(self.page_host, bg=C("surface"))
        self.page_container.pack(fill="both", expand=True)
        self.page_container.grid_rowconfigure(0, weight=1)
        self.page_container.grid_columnconfigure(0, weight=1)

        self.pages = {
            "监控概览": self._build_overview_page(),
            "主播管理": self._build_anchors_page(),
            "直播历史": self._build_history_page(),
            "推送记录": self._build_pushes_page(),
            "程序设置": self._build_settings_page(),
        }
        self._place_pages()
        self._bind_resize_handles()
        self._show_page(self._current_page, initial=True)

    def _mk_icon_btn(self, master, icon, cmd, size=30, icon_size=15, tooltip=None, rounded=8, height=None):
        btn = uk.IconButton(master, icon, cmd, size=size, icon_size=icon_size, tooltip=tooltip,
                            color_key="text2", rounded=rounded)
        if height is not None:
            btn.configure(height=height)
        return btn

    def _draw_surface_bg_guard(self):
        pass

    def _draw_surface_bg(self):
        c = self.surface_canvas
        r = float(self._surface_radius)
        fill = C("surface")
        outer = C("shell")
        sig = (int(round(r)), fill, outer)
        if getattr(self, "_surface_sig", None) == sig:
            return
        self._surface_sig = sig
        try:
            c.configure(bg=fill)
        except Exception:
            pass
        if r < 0.8:
            if getattr(self, "_surface_photo_item", None) is not None:
                try:
                    c.itemconfigure(self._surface_photo_item, state="hidden")
                except Exception:
                    pass
            return
        pad_px = max(6, int(r + S(2)))
        im = uk.pil_surface_corner_patch(pad_px, r, fill, outer)
        item, ph = uk.canvas_set_img(c, getattr(self, "_surface_photo_item", None), 0, 0, im, anchor="nw")
        self._surface_photo_item = item
        self._surface_photo_ref = ph
        try:
            c.itemconfigure(self._surface_photo_item, state="normal")
            c.tag_lower(self._surface_photo_item)
        except Exception:
            pass

    def _build_sidebar_content(self):
        for w in list(self.sidebar.winfo_children()):
            w.destroy()
        self.nav_buttons = {}
        nav_box = tk.Frame(self.sidebar, bg=C("shell"))
        nav_box.pack(fill="x", padx=S(10 if not self._sidebar_collapsed else 6), pady=(S(4), S(8)))
        nav_box.pack_forget()

        inner = tk.Frame(self.sidebar, bg=C("shell"))
        inner.pack(fill="x", padx=S(10 if not self._sidebar_collapsed else 6), pady=(S(6), 0))
        self._nav_inner = inner
        for label, icon in PAGES:
            item = NavItem(inner, icon, label, self._show_page, collapsed=self._sidebar_collapsed,
                           height=40, font_size=13)
            item.pack(fill="x", pady=S(2))
            self.nav_buttons[label] = item

        # 侧栏底部：运行状态与目录入口
        bottom = tk.Frame(self.sidebar, bg=C("shell"))
        bottom.pack(side="bottom", fill="x", padx=S(10 if not self._sidebar_collapsed else 6), pady=S(12))
        self.side_bottom = bottom
        if not self._sidebar_collapsed:
            stat = tk.Frame(bottom, bg=C("surface"), highlightthickness=1,
                            highlightbackground=C("border2"), bd=0)
            stat.pack(fill="x", pady=(0, S(8)))
            top_l = tk.Frame(stat, bg=C("surface"))
            top_l.pack(fill="x", padx=S(12), pady=(S(10), S(2)))
            self.side_dot = StatusDot(top_l, C("green_dot"), size=8, bg=C("surface"))
            self.side_dot.pack(side="left", padx=(0, S(6)))
            self.side_status_lbl = tk.Label(top_l, text="监控正常", font=F(12, "medium"),
                                            bg=C("surface"), fg=C("text"), anchor="w")
            self.side_status_lbl.pack(side="left")
            self.side_status_sub = tk.Label(stat, text="", font=F(11.5), bg=C("surface"),
                                            fg=C("text3"), anchor="w", justify="left")
            self.side_status_sub.pack(anchor="w", padx=S(12), pady=(0, S(10)))
        else:
            self.side_dot = StatusDot(bottom, C("green_dot"), size=9, bg=C("shell"))
            self.side_dot.pack(pady=S(6))
            self.side_status_lbl = None
            self.side_status_sub = None
        uk.Button(bottom, text="" if self._sidebar_collapsed else "打开数据目录", icon="folder",
                  kind="ghost", height=30, font_size=11.5,
                  command=self._open_config_dir).pack(fill="x")
        self._apply_sidebar_width()

    def _toggle_sidebar(self):
        self._sidebar_collapsed = not self._sidebar_collapsed
        self._build_sidebar_content()
        self._refresh_nav()

    def _apply_sidebar_width(self):
        self.sidebar.configure(width=S(64 if self._sidebar_collapsed else 228))
        self.sidebar.pack_propagate(False)

    def _place_pages(self):
        for k, f in self.pages.items():
            if k == self._current_page:
                f.grid(row=0, column=0, sticky="nsew")
            else:
                f.grid(row=0, column=0, sticky="nsew")
                f.grid_remove()

    def _show_page(self, key: str, initial: bool = False):
        if key not in self.pages:
            return
        uk.Tooltip.hide_all()
        self._current_page = key
        for k, f in self.pages.items():
            if k == key:
                f.grid(row=0, column=0, sticky="nsew")
                f.tkraise()
            else:
                f.grid_remove()
        self.crumb_page.configure(text=key)
        self.page_title_lbl.configure(text=key)
        self.page_sub_lbl.configure(text=PAGE_SUBTITLES.get(key, ""))
        self._refresh_nav()
        self.refresh_current_page(force=True)

    def _refresh_nav(self, ov=None):
        if ov is None:
            ov = self.engine.get_overview()
        for k, item in self.nav_buttons.items():
            item.set_active(k == self._current_page)
            if k == "主播管理":
                item.set_badge(str(ov.get("live_count") or "") if ov.get("live_count") else "")
            elif k == "推送记录":
                fc = int(ov.get("failed_push_count") or 0)
                item.set_badge(str(fc) if fc else "")
            else:
                item.set_badge("")

    def _toggle_theme_quick(self):
        new_mode = "Light" if self._is_dark_eff else "Dark"
        self._settings_draft["theme"] = new_mode
        self.cfg.save({"theme": new_mode})
        self.apply_theme(new_mode)

    # ---------------- 生命周期与刷新队列 ----------------
    def post_ui(self, fn, tag: str | None = None, page: str | None = None):
        """投递任务到 Tk 主线程队列。

        tag：合并键。同一合并键尚未执行时重复投递会被直接合并，避免后台高频回调堆积重复刷新任务。
        page：可选的目标页面标记。当执行时窗口已切换离开该页面，视为过期页面更新丢弃（不触碰控件）。
        """
        if self._destroyed:
            return
        if tag is not None:
            with self._ui_coalesce_lock:
                if tag in self._ui_coalesce_tags:
                    self._gui_perf["ui_coalesced_dropped"] = self._gui_perf.get("ui_coalesced_dropped", 0) + 1
                    return
                self._ui_coalesce_tags.add(tag)
        self._ui_queue.put(("fn", fn, tag, page))

    def _run_async(self, fn, on_done=None):
        def _wrap():
            try:
                res = fn()
                self._ui_queue.put(("done", on_done, res, None))
            except Exception as e:
                logger.exception("后台任务异常: %s", e)
                self._ui_queue.put(("done", on_done, None, str(e)))
        threading.Thread(target=_wrap, daemon=True).start()

    def _process_ui_queue(self):
        """Tk 主线程定时消费 UI 队列：每轮最多 80 个任务或 35ms 时间预算，剩余交由下一轮。"""
        if self._destroyed:
            return
        t_start = time.monotonic()
        processed = 0
        max_items = 80
        budget_sec = 0.035
        backlog_before = self._ui_queue.qsize()
        self._gui_perf["ui_queue_max_backlog"] = max(self._gui_perf["ui_queue_max_backlog"], backlog_before)
        self._ui_queue_job = None
        while processed < max_items:
            if self._destroyed:
                return
            if processed > 0 and (time.monotonic() - t_start) >= budget_sec:
                self._gui_perf["ui_queue_budget_exits"] += 1
                break
            try:
                item = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            kind = item[0]
            try:
                if kind == "fn":
                    _, fn, tag, page = item
                    if tag is not None:
                        with self._ui_coalesce_lock:
                            self._ui_coalesce_tags.discard(tag)
                    # 页面已切换或窗口隐藏/销毁时，跳过针对特定页面的过期界面更新
                    if page is not None and self._current_page != page:
                        continue
                    tc = time.monotonic()
                    fn()
                    cb_ms = (time.monotonic() - tc) * 1000.0
                    self._gui_perf["ui_cb_count"] += 1
                    self._gui_perf["ui_cb_max_ms"] = max(self._gui_perf["ui_cb_max_ms"], round(cb_ms, 2))
                    if cb_ms > 50.0:
                        self._gui_perf["ui_cb_over_50ms"] += 1
                elif kind == "done":
                    _, cb, res, err = item
                    if cb:
                        cb(res, err)
            except Exception as e:
                logger.exception("UI 队列任务异常: %s", e)
            processed += 1
        self._gui_perf["ui_queue_last_batch_count"] = processed
        try:
            if not self._destroyed:
                self._ui_queue_job = self.root.after(20 if self._ui_queue.qsize() > 0 else 100, self._process_ui_queue)
        except Exception:
            pass

    def get_gui_perf_stats(self) -> dict:
        """轻量 GUI 性能快照（仅读取普通字典数字，可从非主线程安全调用，不触碰任何 Tk 控件）。"""
        d = dict(self._gui_perf)
        d["queue_backlog_now"] = self._ui_queue.qsize()
        with self._ui_coalesce_lock:
            d["coalesce_pending_tags"] = len(self._ui_coalesce_tags)
        return d

    def show_window(self):
        self.post_ui(self._show_impl)

    def _show_impl(self):
        try:
            self._pause_reasons.clear()
            if getattr(self, "_move_watch_job", None) is not None:
                try:
                    self.root.after_cancel(self._move_watch_job)
                except Exception:
                    pass
                self._move_watch_job = None
            if getattr(self, "_post_sync_job", None) is not None:
                try:
                    self.root.after_cancel(self._post_sync_job)
                except Exception:
                    pass
                self._post_sync_job = None
            u32 = ctypes.windll.user32
            u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
            self.root.deiconify()
            self.root.overrideredirect(True)
            self._apply_win32_frameless()
            if u32.IsIconic(wintypes.HWND(self.hwnd)):
                u32.ShowWindow(wintypes.HWND(self.hwnd), 9)  # SW_RESTORE
            self.root.update_idletasks()
            self._bring_to_front_win32()
            self.root.after(180, lambda: (not self._destroyed and self._visible) and self._bring_to_front_win32())
            self._visible = True
            self.refresh_current_page(force=True)
            self._schedule_refresh()
        except Exception as e:
            logger.warning("唤醒窗口异常: %s", e)

    def _bring_to_front_win32(self):
        """可靠把窗口带到前台：短暂置顶压过其它置顶窗，激活输入焦点后回到普通窗口栈顶（不常驻置顶）。"""
        try:
            u32 = ctypes.windll.user32
            k32 = ctypes.windll.kernel32
            u32.GetForegroundWindow.restype = wintypes.HWND
            u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
            u32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
            u32.SetForegroundWindow.argtypes = [wintypes.HWND]
            u32.BringWindowToTop.argtypes = [wintypes.HWND]
            u32.SetActiveWindow.argtypes = [wintypes.HWND]
            u32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                        ctypes.c_int, ctypes.c_int, wintypes.UINT]
            self.root.lift()
            hwnd = wintypes.HWND(self.hwnd)
            flags = 0x0001 | 0x0002 | 0x0040  # SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW
            u32.SetWindowPos(hwnd, wintypes.HWND(-1), 0, 0, 0, 0, flags)  # HWND_TOPMOST

            fg = u32.GetForegroundWindow()
            cur_tid = k32.GetCurrentThreadId()
            fg_tid = u32.GetWindowThreadProcessId(fg, None)
            attached = False
            if fg_tid and fg_tid != cur_tid:
                attached = bool(u32.AttachThreadInput(cur_tid, fg_tid, True))
            try:
                u32.BringWindowToTop(hwnd)
                u32.SetForegroundWindow(hwnd)
                u32.SetActiveWindow(hwnd)
            finally:
                if attached:
                    u32.AttachThreadInput(cur_tid, fg_tid, False)
            self.root.attributes("-topmost", False)
            # HWND_NOTOPMOST (-2)：取消置顶并放到非置顶窗口列表最前端
            u32.SetWindowPos(hwnd, wintypes.HWND(-2), 0, 0, 0, 0, flags)
        except Exception:
            pass

    def hide_window(self):
        self.post_ui(self._hide_impl)

    def _hide_impl(self):
        uk.Tooltip.hide_all()
        self._visible = False
        self._pause_reasons.clear()
        self._drag_origin = None
        if getattr(self, "_post_sync_job", None) is not None:
            try:
                self.root.after_cancel(self._post_sync_job)
            except Exception:
                pass
            self._post_sync_job = None
        if getattr(self, "_move_watch_job", None) is not None:
            try:
                self.root.after_cancel(self._move_watch_job)
            except Exception:
                pass
            self._move_watch_job = None
        if self._refresh_job is not None:
            try:
                self.root.after_cancel(self._refresh_job)
            except Exception:
                pass
            self._refresh_job = None
        # 关闭所有子弹窗（下拉、模态、提示浮层），避免残留孤立窗口
        for w in list(self.root.winfo_children()):
            try:
                if isinstance(w, tk.Toplevel):
                    w.destroy()
            except Exception:
                pass
        try:
            self.root.withdraw()
        except Exception:
            pass

    def is_visible(self) -> bool:
        return bool(self._visible)

    def destroy(self):
        if self._destroyed:
            return
        uk.Tooltip.set_suppressed(False)
        uk.Tooltip.hide_all()
        self._set_window_redraw(True)
        self._destroyed = True
        self._pause_reasons.clear()
        for jid in (self._refresh_job, self._ui_queue_job, getattr(self, "_move_watch_job", None),
                    getattr(self, "_post_sync_job", None), getattr(self, "_drag_fallback_job", None),
                    getattr(self, "_resize_job", None), getattr(self, "_resize_watch_job", None)):
            if jid is not None:
                try:
                    self.root.after_cancel(jid)
                except Exception:
                    pass
        self._refresh_job = None
        self._ui_queue_job = None
        self._post_sync_job = None
        self._drag_fallback_job = None
        self._move_watch_job = None
        self._resize_job = None
        self._resize_watch_job = None
        with self._ui_coalesce_lock:
            self._ui_coalesce_tags.clear()
        with self._avatar_pool_lock:
            pool = self._avatar_pool
            self._avatar_pool = None
            self._avatar_jobs_inflight.clear()
        if pool is not None:
            try:
                pool.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
        try:
            self.root.update_idletasks()
        except tk.TclError:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass

    def mainloop(self):
        self.root.mainloop()

    def _schedule_refresh(self):
        if not self._visible or self._destroyed or self._pause_reasons:
            return
        if self._refresh_job is not None:
            return
        self._refresh_job = self.root.after(1100, self._tick_refresh)

    def _tick_refresh(self):
        self._refresh_job = None
        if not self._visible or self._destroyed or self._pause_reasons:
            return
        t0 = time.monotonic()
        try:
            self.refresh_current_page(force=False)
        except Exception as e:
            logger.debug("界面刷新异常: %s", e)
        ms = (time.monotonic() - t0) * 1000.0
        gp = self._gui_perf
        gp["tick_count"] += 1
        gp["tick_avg_ms"] = round(gp["tick_avg_ms"] + (ms - gp["tick_avg_ms"]) / min(gp["tick_count"], 200), 3)
        gp["tick_max_ms"] = round(max(gp["tick_max_ms"], ms), 3)
        self._schedule_refresh()

    def refresh_current_page(self, force: bool = False):
        if self._destroyed or (self._pause_reasons and not force):
            return
        ov = self.engine.get_overview()
        self._refresh_nav(ov)
        hc = {"ok": "green_dot", "warning": "amber_dot", "critical": "red_dot", "paused": "gray_dot"}.get(ov["health"], "green_dot")
        if getattr(self, "side_dot", None) is not None and self.side_dot.winfo_exists():
            self.side_dot.set_color(C(hc))
        if getattr(self, "side_status_lbl", None) is not None and self.side_status_lbl.winfo_exists():
            self.side_status_lbl.configure(text=ov["health_label"])
            last_ok = ov.get("last_success_check") or 0
            t_ok = time.strftime("%H:%M:%S", time.localtime(last_ok)) if last_ok else "—"
            self.side_status_sub.configure(
                text=f"监控 {ov['anchor_count']} 位 · 在播 {ov['live_count']}\n上次检测 {t_ok}"
            )
        self.top_pause_btn.set(text="恢复监控" if ov["paused"] else "暂停监控")

        if self._current_page == "监控概览":
            self._refresh_overview(force, ov)
        elif self._current_page == "主播管理":
            self._refresh_anchors(force)
        elif self._current_page == "直播历史":
            self._refresh_history(force)
        elif self._current_page == "推送记录":
            self._refresh_pushes(force)
        elif self._current_page == "程序设置":
            self._refresh_settings_meta(force)

    def _on_global_wheel(self, e):
        try:
            target = self.root.winfo_containing(e.x_root, e.y_root)
        except Exception:
            return None
        candidates = []
        if self._current_page == "直播历史":
            candidates.append(self.hist_table.scroll)
        elif self._current_page == "推送记录":
            candidates.append(self.push_table.scroll)
        elif self._current_page == "主播管理":
            candidates.append(self.anchor_scroll)
        elif self._current_page == "监控概览":
            candidates.append(self.ov_scroll)
        elif self._current_page == "程序设置" and hasattr(self, "settings_scroll"):
            candidates.append(self.settings_scroll)

        def under(w, container):
            cur = w
            while cur is not None:
                if cur == container:
                    return True
                if cur == self.root:
                    break
                cur = getattr(cur, "master", None)
            return False

        def try_scroll(sc):
            if not (sc.winfo_exists() and sc.winfo_ismapped()):
                return False
            if sc.wheel(e.delta):
                return True
            # 表格分页页：本页内部无需滚动或已滚到上/下边界时，滚轮直接翻页
            for tbl in (getattr(self, "hist_table", None), getattr(self, "push_table", None)):
                if tbl is not None and tbl.winfo_exists() and getattr(tbl, "scroll", None) is sc:
                    y0, y1 = sc.canvas.yview()
                    can_next = (tbl.page + 1) * tbl.page_size < len(tbl.rows)
                    can_prev = tbl.page > 0
                    if e.delta < 0 and can_next and y1 >= 0.995:
                        tbl._next_page()
                        return True
                    if e.delta > 0 and can_prev and y0 <= 0.005:
                        tbl._prev_page()
                        return True
            return False

        for sc in candidates:
            if sc.winfo_exists() and under(target, sc.canvas):
                return "break" if try_scroll(sc) else None
        for sc in candidates:
            if sc.winfo_exists() and under(target, sc):
                return "break" if try_scroll(sc) else None
        for sc in candidates:
            if try_scroll(sc):
                return "break"
        return None

    # ---------------- 通用小部件构建辅助 ----------------
    def _sec_head(self, parent, title: str, desc: str = ""):
        box = tk.Frame(parent, bg=C("surface"))
        box.pack(fill="x", pady=(0, S(10)))
        tk.Label(box, text=title, font=F(14, "medium"), bg=C("surface"), fg=C("text"), anchor="w").pack(fill="x")
        if desc:
            tk.Label(box, text=desc, font=F(12), bg=C("surface"), fg=C("text3"), anchor="w",
                     wraplength=S(760), justify="left").pack(fill="x", pady=(S(4), 0))
        return box

    def _setting_row(self, parent, title: str, desc: str, builder, last=False):
        row = tk.Frame(parent, bg=C("surface"))
        row.pack(fill="x")
        left = tk.Frame(row, bg=C("surface"))
        left.pack(side="left", fill="both", expand=True, pady=S(12))
        tk.Label(left, text=title, font=F(13, "medium"), bg=C("surface"), fg=C("text"),
                 anchor="w", justify="left").pack(anchor="w")
        if desc:
            tk.Label(left, text=desc, font=F(11.5), bg=C("surface"), fg=C("text3"),
                     anchor="w", justify="left", wraplength=S(480)).pack(anchor="w", pady=(S(3), 0))
        right = tk.Frame(row, bg=C("surface"))
        right.pack(side="right", padx=(S(18), 0), pady=S(12))
        builder(right)
        if not last:
            tk.Frame(parent, bg=C("border1"), height=1).pack(fill="x")
        return row

    def _info_modal(self, title: str, text: str, width=480):
        m = uk.Modal(self, title, width=width, height=max(250, min(460, 190 + len(text) * 4)))
        self._modals.append(m)
        tk.Label(m.body, text=text, font=F(12.5), bg=C("surface"), fg=C("text2"),
                 wraplength=S(width - 64), justify="left", anchor="nw").pack(fill="both", expand=True,
                                                                          padx=S(24), pady=S(20))
        uk.Button(m.footer, text="知道了", kind="primary", width=88, height=32,
                  command=lambda: self._close_modal(m)).pack(side="right", padx=S(20), pady=S(13))
        return m

    def _confirm_modal(self, title: str, text: str, on_ok, width=440):
        m = uk.Modal(self, title, width=width, height=250)
        self._modals.append(m)
        tk.Label(m.body, text=text, font=F(12.5), bg=C("surface"), fg=C("text2"),
                 wraplength=S(width - 64), justify="left", anchor="nw").pack(fill="both", expand=True,
                                                                          padx=S(24), pady=S(20))

        def ok():
            self._close_modal(m)
            on_ok()
        uk.Button(m.footer, text="取消", kind="secondary", width=84, height=32,
                  command=lambda: self._close_modal(m)).pack(side="right", padx=(0, S(20)), pady=S(13))
        uk.Button(m.footer, text="确认删除" if "删除" in title else "确定", kind="primary", width=96, height=32,
                  command=ok).pack(side="right", padx=(0, S(8)), pady=S(13))
        return m

    def _close_modal(self, m):
        m.close()
        if m in self._modals:
            self._modals.remove(m)

    # ==================== 1. 监控概览 ====================
    def _build_overview_page(self):
        outer = tk.Frame(self.page_container, bg=C("surface"))
        self.ov_scroll = uk.SmoothScroll(outer, bg=C("surface"))
        self.ov_scroll.pack(fill="both", expand=True, padx=(S(28), S(22)), pady=(S(20), S(18)))
        f = self.ov_scroll.inner

        # 状态横幅：无卡片框，大字号状态 + 小圆点 + 右侧直播中摘要
        banner = tk.Frame(f, bg=C("surface"))
        banner.pack(fill="x", pady=(S(2), S(20)))
        b_left = tk.Frame(banner, bg=C("surface"))
        b_left.pack(side="left")
        br = tk.Frame(b_left, bg=C("surface"))
        br.pack(anchor="w")
        self.ov_big_dot = StatusDot(br, C("green_dot"), size=12, bg=C("surface"))
        self.ov_big_dot.pack(side="left", padx=(0, S(12)), pady=(S(6), 0))
        self.ov_status_lbl = tk.Label(br, text="监控正常", font=F(26, "medium"), bg=C("surface"),
                                      fg=C("text"), anchor="w")
        self.ov_status_lbl.pack(side="left")
        self.ov_status_sub = tk.Label(b_left, text="", font=F(12.5), bg=C("surface"), fg=C("text3"), anchor="w")
        self.ov_status_sub.pack(anchor="w", pady=(S(8), 0), padx=(S(2), 0))

        self.ov_live_pill = tk.Frame(banner, bg=C("subtle"), bd=0)
        self.ov_live_pill.pack(side="right", pady=S(10))
        self.ov_live_pill_lbl = tk.Label(self.ov_live_pill, text="当前无人在播", font=F(12, "medium"),
                                         bg=C("subtle"), fg=C("text2"), padx=S(14), pady=S(8))
        self.ov_live_pill_lbl.pack()

        tk.Frame(f, bg=C("border2"), height=1).pack(fill="x")

        # KPI 指标带：四列共享水平线 + 竖向细线分隔，不堆四张笨重卡
        kpi = tk.Frame(f, bg=C("surface"))
        kpi.pack(fill="x", pady=S(4))
        for i in range(4):
            kpi.grid_columnconfigure(i, weight=1, uniform="kpi")
        self.ov_kpis = {}
        specs = [
            ("anchors", "启用监控主播", "0 位", ""),
            ("live", "正在直播", "0 位", ""),
            ("uptime", "连续运行时间", "0 分钟", "自程序本次启动起"),
            ("latency", "接口响应延迟", "— ms", "B 站公开状态接口"),
        ]
        for i, (key, label, val, sub) in enumerate(specs):
            cell = tk.Frame(kpi, bg=C("surface"))
            cell.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else S(20), S(16)), pady=S(16))
            if i > 0:
                tk.Frame(kpi, bg=C("border2"), width=1).grid(row=0, column=i, sticky="ns", padx=(0, 0)) if False else None
            tk.Label(cell, text=label, font=F(12), bg=C("surface"), fg=C("text3"), anchor="w").pack(anchor="w")
            vl = tk.Label(cell, text=val, font=F(25, "medium", mono=(key in ("live", "uptime", "latency"))),
                          bg=C("surface"), fg=C("text"), anchor="w")
            vl.pack(anchor="w", pady=(S(8), S(4)))
            sl = tk.Label(cell, text=sub, font=F(11.5), bg=C("surface"), fg=C("text3"), anchor="w")
            sl.pack(anchor="w")
            self.ov_kpis[key] = (vl, sl, cell)
        # 竖向分隔线单独画在列间隙（用 place 叠加）
        for frac in (0.25, 0.5, 0.75):
            ln = tk.Frame(kpi, bg=C("border2"), width=1)
            ln.place(relx=frac, y=S(18), relheight=1.0, height=-S(36))

        tk.Frame(f, bg=C("border2"), height=1).pack(fill="x", pady=(0, S(20)))

        lower = tk.Frame(f, bg=C("surface"))
        lower.pack(fill="x")
        lower.grid_columnconfigure(0, weight=3, uniform="ovlow")
        lower.grid_columnconfigure(1, weight=2, uniform="ovlow")
        lower.grid_rowconfigure(0, weight=1)

        left_c = tk.Frame(lower, bg=C("surface"))
        left_c.grid(row=0, column=0, sticky="nsew", padx=(0, S(28)))
        self._sec_head(left_c, "运行明细", "检测线程与 Bark 推送的最新观测结果")
        self.ov_fields = {}
        det_specs = [
            ("last_check", "最近成功检测"),
            ("next_check", "下次计划检测"),
            ("api_health", "B 站接口状态"),
            ("bark_result", "Bark 最近推送"),
        ]
        for idx, (k, label) in enumerate(det_specs):
            r = tk.Frame(left_c, bg=C("surface"))
            r.pack(fill="x")
            tk.Label(r, text=label, font=F(12.5), bg=C("surface"), fg=C("text2"), anchor="w",
                     pady=S(11)).pack(side="left")
            v = tk.Label(r, text="—", font=F(12.5, mono=(k in ("last_check", "next_check"))),
                         bg=C("surface"), fg=C("text"), anchor="e", wraplength=S(260), justify="right")
            v.pack(side="right")
            self.ov_fields[k] = v
            tk.Frame(left_c, bg=C("border1"), height=1).pack(fill="x")

        right_c = tk.Frame(lower, bg=C("surface"))
        right_c.grid(row=0, column=1, sticky="nsew", padx=(S(6), 0))
        self._sec_head(right_c, "快捷操作", "常用动作直接执行")
        ops = [
            ("立即检测一次", "马上查询所有主播当前状态", "立即检测", self._check_now, True),
            ("发送 Bark 测试通知", "验证 iPhone 能否正常收到推送", "发送测试", self._send_test_bark, False),
            ("打开运行日志", "查看按天轮转的详细运行日志", "打开日志", self.actions.get("open_logs", self._open_config_dir), False),
        ]
        for title, desc, bt, cmd, primary in ops:
            r = tk.Frame(right_c, bg=C("surface"))
            r.pack(fill="x")
            lf = tk.Frame(r, bg=C("surface"))
            lf.pack(side="left", fill="both", expand=True, pady=S(9))
            tk.Label(lf, text=title, font=F(12.5), bg=C("surface"), fg=C("text"), anchor="w").pack(anchor="w")
            tk.Label(lf, text=desc, font=F(11.5), bg=C("surface"), fg=C("text3"), anchor="w").pack(anchor="w", pady=(S(2), 0))
            uk.Button(r, text=bt, kind="secondary", width=86, height=31, font_size=12,
                      command=cmd).pack(side="right", padx=(S(10), 0), pady=S(10))
            tk.Frame(right_c, bg=C("border1"), height=1).pack(fill="x")
        self.ov_op_hint = tk.Label(right_c, text="", font=F(11.5), bg=C("surface"), fg=C("text3"),
                                   anchor="w", wraplength=S(340), justify="left")
        self.ov_op_hint.pack(anchor="w", pady=(S(10), 0))

        self.ov_warn_frame = tk.Frame(f, bg=C("warn_bg"), highlightthickness=1,
                                      highlightbackground=C("warn_border"), bd=0)
        self.ov_warn_label = tk.Label(self.ov_warn_frame, text="", font=F(12), bg=C("warn_bg"),
                                      fg=C("warn_text"), anchor="w", justify="left",
                                      wraplength=S(780), padx=S(14), pady=S(11))
        self.ov_warn_label.pack(fill="x")
        return outer

    def _refresh_overview(self, force: bool, ov: dict | None = None):
        if ov is None:
            ov = self.engine.get_overview()
        dot_key = {"ok": "green_dot", "warning": "amber_dot", "critical": "red_dot", "paused": "gray_dot"}.get(ov["health"], "green_dot")
        self.ov_big_dot.set_color(C(dot_key))
        self.ov_status_lbl.configure(text=ov["health_label"])
        interval = int(self.cfg.get("interval_sec", 30))
        self.ov_status_sub.configure(text=("已暂停自动轮询，点击右上角「恢复监控」继续" if ov["paused"]
                                           else f"每 {interval} 秒自动查询一次 · 状态变化自动推送 Bark"))

        if ov.get("live_count"):
            names = "、".join(ov.get("live_names") or [])
            self.ov_live_pill.configure(bg=C("live_soft"))
            self.ov_live_pill_lbl.configure(bg=C("live_soft"), fg=C("live_text"),
                                            text=f"● 正在直播 {ov['live_count']} 位  ·  {names[:22]}"[:60])
        else:
            self.ov_live_pill.configure(bg=C("subtle"))
            self.ov_live_pill_lbl.configure(bg=C("subtle"), fg=C("text3"),
                                            text=f"当前无正式直播 · 轮播 {ov.get('round_count', 0)} 位")

        k = self.ov_kpis
        k["anchors"][0].configure(text=f"{ov['anchor_count']} 位")
        k["anchors"][1].configure(text=f"列表总计 {ov.get('total_anchor_count', ov['anchor_count'])} 位")
        k["live"][0].configure(text=f"{ov['live_count']} 位", fg=C("live_text") if ov["live_count"] else C("text"))
        names = "、".join(ov.get("live_names") or [])
        k["live"][1].configure(text=(names if len(names) <= 12 else names[:11] + "…") if names else "暂无在播主播")
        k["uptime"][0].configure(text=format_duration(ov["uptime_sec"]))
        lat = ov.get("api_latency_ms") or 0
        k["latency"][0].configure(text=f"{lat} ms" if lat else "—")
        k["latency"][1].configure(text="B 站公开状态接口")

        self.ov_fields["last_check"].configure(
            text=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ov["last_success_check"])) if ov["last_success_check"] else "尚未成功检测")
        next_in = max(0, int((ov.get("next_check_ts") or 0) - time.time()))
        next_ts = ov.get("next_check_ts") or 0
        self.ov_fields["next_check"].configure(
            text="恢复监控后继续" if self.cfg.get("paused", False) else f"{time.strftime('%H:%M:%S', time.localtime(next_ts)) if next_ts > time.time() else '即将检测'}（约 {next_in}s）")
        self.ov_fields["api_health"].configure(
            text=ov["api_health"],
            fg=C("text") if ov["api_health"] in ("正常", "已暂停检测") else C("amber"))
        lb = ov.get("last_bark") or {}
        self.ov_fields["bark_result"].configure(
            text=(time.strftime("%H:%M:%S", time.localtime(lb.get("ts", 0))) + " · " + str(lb.get("text", ""))) if lb else "暂无推送记录")

        warns = []
        if ov.get("config_warning"):
            warns.append(ov["config_warning"])
        if not ov.get("bark_configured"):
            warns.append("尚未配置 Bark 设备密钥：请到「程序设置 → Bark 推送」添加密钥，否则无法向 iPhone 推送开播提醒。")
        if ov.get("failed_push_count"):
            warns.append(f"有 {ov['failed_push_count']} 条推送处于失败/部分失败状态，可在「推送记录」查看并重发。")
        if warns:
            self.ov_warn_label.configure(text="\n".join("• " + w for w in warns))
            if not self.ov_warn_frame.winfo_ismapped():
                self.ov_warn_frame.pack(fill="x", pady=(S(18), S(4)))
        else:
            self.ov_warn_frame.pack_forget()

    # ==================== 2. 主播管理 ====================
    def _build_anchors_page(self):
        f = tk.Frame(self.page_container, bg=C("surface"))
        top = tk.Frame(f, bg=C("surface"))
        top.pack(fill="x", padx=(S(28), S(28)), pady=(S(18), S(10)))
        self.add_entry = uk.Entry(top, placeholder="输入 UID、直播间号或 B 站个人空间 / 直播间链接",
                                  height=36, font_size=13, command=None)
        self.add_entry.pack(side="left", fill="x", expand=True, padx=(0, S(10)))
        self.add_entry.bind("<Return>", lambda e: self._add_anchor())
        self.add_btn = uk.Button(top, text="添加主播", icon="plus", kind="primary",
                                 width=110, height=36, font_size=13, command=self._add_anchor)
        self.add_btn.pack(side="left")

        bar = tk.Frame(f, bg=C("surface"))
        bar.pack(fill="x", padx=(S(28), S(28)), pady=(0, S(8)))
        self.anchor_search = uk.Entry(bar, placeholder="搜索昵称 / 标题 / UID", width=236,
                                      height=34, font_size=12.5)
        self.anchor_search.pack(side="left", padx=(0, S(12)))
        self.anchor_search.bind("<KeyRelease>", lambda e: self._refresh_anchors(True))
        self.anchor_filter = uk.Segmented(bar, ["全部", "直播中", "轮播", "未开播", "已暂停"],
                                          default="全部", height=34, font_size=12,
                                          command=lambda v: self._refresh_anchors(True))
        self.anchor_filter.pack(side="left")
        self.add_hint = tk.Label(bar, text="", font=F(12), bg=C("surface"), fg=C("text3"), anchor="e")
        self.add_hint.pack(side="right")

        # 列表头说明行
        head = tk.Frame(f, bg=C("surface"))
        head.pack(fill="x", padx=(S(28), S(28)), pady=(0, S(2)))
        self.anchor_count_lbl = tk.Label(head, text="", font=F(11.5), bg=C("surface"), fg=C("text3"), anchor="w")
        self.anchor_count_lbl.pack(side="left")
        tk.Label(head, text="右侧：监控开关 · 通知开关 · 排序 / 打开 / 编辑 / 删除",
                 font=F(11), bg=C("surface"), fg=C("text3"), anchor="e").pack(side="right")

        self.anchor_scroll = uk.SmoothScroll(f, bg=C("surface"), gutter=14)
        self.anchor_scroll.pack(fill="both", expand=True, padx=(S(24), S(20)), pady=(0, S(12)))
        self._anchor_top_line = tk.Frame(self.anchor_scroll.inner, bg=C("border2"), height=1)
        self._anchor_top_line.pack(fill="x")
        self._anchor_rows = {}
        self._anchor_empty_box = None
        self._last_anchor_sig = None
        return f

    def _find_cached_avatar(self, uid: int, face: str) -> str:
        try:
            if face:
                h = hashlib.md5(face.encode("utf-8")).hexdigest()[:10]
                p = os.path.join(self.paths["avatar_dir"], f"{uid}_{h}.jpg")
                if os.path.exists(p):
                    return p
            files = sorted(glob.glob(os.path.join(self.paths["avatar_dir"], f"{uid}_*.jpg")),
                           key=os.path.getmtime, reverse=True)
            return files[0] if files else ""
        except Exception:
            return ""

    def _avatar_photo(self, uid: int, name: str, face: str, px: int):
        local = self._find_cached_avatar(uid, face)
        key = (int(uid), px, local, os.path.getmtime(local) if local and os.path.exists(local) else 0)
        if key in self._avatar_img_cache:
            return key, self._avatar_img_cache[key]
        im = None
        if local and os.path.exists(local):
            try:
                im = Image.open(local).convert("RGBA")
            except Exception:
                im = None
        if im is None:
            if face:
                self._submit_gui_avatar_job(uid, face)
            # 素色首字圆形占位（字体对象缓存复用，不重复读盘加载字体）
            ss = px * 4
            im = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
            d = ImageDraw.Draw(im)
            bg_hex = C("subtle")
            fg_hex = C("text2")
            d.ellipse([0, 0, ss - 1, ss - 1], fill=bg_hex, outline=C("border2"), width=max(2, ss // 96))
            ch = (name or "·")[0]
            from PIL import ImageFont
            pil_font = self._avatar_pil_font_cache.get(ss)
            if pil_font is None:
                font_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets", "fonts", "HarmonyOS_Sans_SC_Medium.ttf")
                try:
                    pil_font = ImageFont.truetype(font_path, int(ss * 0.44))
                except Exception:
                    pil_font = ImageFont.load_default()
                self._avatar_pil_font_cache[ss] = pil_font
            bbox = d.textbbox((0, 0), ch, font=pil_font)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            d.text(((ss - tw) / 2 - bbox[0], (ss - th) / 2 - bbox[1]), ch, font=pil_font, fill=fg_hex)
            out = ImageTk.PhotoImage(im.resize((px, px), Image.LANCZOS))
            self._cache_put_avatar(key, out)
            return key, out
        im = im.resize((px, px), Image.LANCZOS).convert("RGBA")
        mask = Image.new("L", (px * 4, px * 4), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, px * 4 - 1, px * 4 - 1), fill=255)
        mask = mask.resize((px, px), Image.LANCZOS)
        out_im = Image.new("RGBA", (px, px), (0, 0, 0, 0))
        out_im.paste(im, (0, 0), mask)
        out = ImageTk.PhotoImage(out_im)
        self._cache_put_avatar(key, out)
        return key, out

    def _cache_put_avatar(self, key, out):
        if len(self._avatar_img_cache) >= 512:
            for old_k in list(self._avatar_img_cache.keys())[:64]:
                self._avatar_img_cache.pop(old_k, None)
        self._avatar_img_cache[key] = out

    def _submit_gui_avatar_job(self, uid: int, face: str):
        uid = int(uid)
        with self._avatar_pool_lock:
            job_key = (uid, face)
            if job_key in self._avatar_jobs_inflight:
                return
            self._avatar_jobs_inflight.add(job_key)
            if self._avatar_pool is None:
                import concurrent.futures
                self._avatar_pool = concurrent.futures.ThreadPoolExecutor(
                    max_workers=2, thread_name_prefix="GuiAvatar"
                )
            pool = self._avatar_pool
        avatar_dir = self.paths["avatar_dir"]

        def _dl():
            ok = False
            try:
                ok = bool(self.engine.bili.cache_avatar(face, avatar_dir, uid))
            except Exception as e:
                logger.debug("GUI 头像下载异常 uid=%s: %s", uid, e)
            finally:
                with self._avatar_pool_lock:
                    self._avatar_jobs_inflight.discard(job_key)
            if ok:
                self.post_ui(lambda u=uid, f=face: self._on_gui_avatar_ready(u, f),
                             tag=f"gui_avatar_{uid}", page="主播管理")

        try:
            pool.submit(_dl)
        except Exception as e:
            with self._avatar_pool_lock:
                self._avatar_jobs_inflight.discard(job_key)
            logger.debug("GUI 头像任务提交失败: %s", e)

    def _on_gui_avatar_ready(self, uid: int, face: str):
        """单个头像下载完成：只失效该 UID 的旧头像缓存并原位更新该行，绝不清空全部头像缓存。"""
        if self._destroyed:
            return
        for k in list(self._avatar_img_cache.keys()):
            if k[0] == uid:
                self._avatar_img_cache.pop(k, None)
        row = self._anchor_rows.get(uid)
        if row is not None and row.winfo_exists():
            self._update_anchor_avatar(row, row._anchor_data, force=True)

    def _update_anchor_avatar(self, row, a: dict, force: bool = False):
        uid = int(a["uid"])
        av_px = S(44)
        disp_name = a.get("custom_name") or a.get("name") or f"UID {uid}"
        if not force:
            # 常规刷新仅在 face 变化或尚未设置头像时重算（避免每次 tick 都做磁盘 glob/getmtime）
            if row._av_face_sig == (uid, av_px, a.get("face") or "") and row.av_lbl.cget("image"):
                return
        else:
            row._av_face_sig = None
        av_key, av_ph = self._avatar_photo(uid, disp_name, a.get("face") or "", av_px)
        row._av_face_sig = (uid, av_px, a.get("face") or "")
        if force or getattr(row, "_av_photo_key", None) != av_key or not row.av_lbl.cget("image"):
            row.av_lbl._photo_ref = av_ph
            row.av_lbl.configure(image=av_ph)
            row._av_photo_key = av_key

    def _refresh_anchors(self, force: bool = False):
        """按 UID 复用主播行：只创建新增行、只销毁移除行、原位更新变化字段，分钟时长跳动零重建。"""
        if not hasattr(self, "anchor_scroll") or not self.anchor_scroll.winfo_exists():
            return
        anchors = self.db.list_anchors()
        kw = self.anchor_search.get().strip().lower() if hasattr(self, "anchor_search") else ""
        filt = self.anchor_filter.get() if hasattr(self, "anchor_filter") else "全部"
        filtered = []
        for a in anchors:
            disp = a.get("custom_name") or a.get("name") or ""
            if kw and kw not in disp.lower() and kw not in (a.get("title") or "").lower() and kw not in str(a["uid"]):
                continue
            if filt == "直播中" and not (a["enabled"] and a["live_status"] == 1):
                continue
            if filt == "轮播" and not (a["enabled"] and a["live_status"] == 2):
                continue
            if filt == "未开播" and not (a["enabled"] and a["live_status"] == 0):
                continue
            if filt == "已暂停" and a["enabled"]:
                continue
            filtered.append(a)

        self.anchor_count_lbl.configure(text=f"共 {len(filtered)} 位符合条件（列表总计 {len(anchors)} 位）")
        inner = self.anchor_scroll.inner
        desired_uids = [int(a["uid"]) for a in filtered]
        desired_set = set(desired_uids)

        # 1) 只有从数据库真正删除的主播才销毁其行控件；筛选/搜索未命中的行仅 pack_forget 留在池中复用
        db_uids = {int(a["uid"]) for a in anchors}
        for uid in list(self._anchor_rows.keys()):
            if uid not in db_uids:
                w = self._anchor_rows.pop(uid)
                try:
                    w.destroy()
                except Exception:
                    pass
            elif uid not in desired_set:
                w = self._anchor_rows[uid]
                if str(w.winfo_manager()) == "pack":
                    w.pack_forget()

        # 2) 空列表占位（惰性创建一次，后续只 pack/pack_forget 切换，不反复销毁）
        if not filtered:
            if self._anchor_empty_box is None or not self._anchor_empty_box.winfo_exists():
                box = tk.Frame(inner, bg=C("surface"))
                tk.Label(box, text="没有符合条件的主播", font=F(13, "medium"), bg=C("surface"), fg=C("text2")).pack()
                tk.Label(box, text="在上方粘贴 UID 或直播间链接添加，或切换筛选条件", font=F(12),
                         bg=C("surface"), fg=C("text3")).pack(pady=(S(6), 0))
                self._anchor_empty_box = box
            if not self._anchor_empty_box.winfo_ismapped():
                self._anchor_empty_box.pack(pady=S(56))
            self._last_anchor_sig = None
            return
        if self._anchor_empty_box is not None and self._anchor_empty_box.winfo_ismapped():
            self._anchor_empty_box.pack_forget()

        # 3) 新增行创建 + 原位更新已有行
        now = time.time()
        for a in filtered:
            uid = int(a["uid"])
            row = self._anchor_rows.get(uid)
            if row is None or not row.winfo_exists():
                row = self._create_anchor_row(uid)
                self._anchor_rows[uid] = row
            self._update_anchor_row(row, a, now)

        # 4) 仅在顺序发生变化时调整 pack 顺序（pack_forget/pack 不销毁控件与图片）
        top_line = self._anchor_top_line
        if top_line is not None and top_line.winfo_exists() and str(top_line.winfo_manager()) != "pack":
            top_line.pack(fill="x", before=self._anchor_rows[desired_uids[0]] if desired_uids else None)
        desired_widgets = [self._anchor_rows[u] for u in desired_uids]
        row_set = set(self._anchor_rows.values())
        current_widgets = [ch for ch in inner.pack_slaves() if ch in row_set]
        # 映射回 uid 顺序比较，避免 set 遍历开销
        cur_uids = [int(getattr(w, "_uid", -1)) for w in current_widgets]
        if cur_uids != desired_uids or (top_line is not None and inner.winfo_children() and inner.winfo_children()[0] is not top_line):
            if top_line is not None and top_line.winfo_exists():
                top_line.pack_forget()
                top_line.pack(fill="x")
            for w in desired_widgets:
                w.pack_forget()
            for w in desired_widgets:
                w.pack(fill="x")

        self._last_anchor_sig = (tuple(desired_uids), self._is_dark_eff)

    def _create_anchor_row(self, uid: int):
        bg = C("surface")
        row = tk.Frame(self.anchor_scroll.inner, bg=bg, height=S(78))
        row._uid = uid
        row._anchor_data = {}
        row.pack_propagate(False)
        tk.Frame(row, bg=C("border1"), height=1).place(relx=0, rely=1.0, y=-1, relwidth=1.0, height=1)

        acts = tk.Frame(row, bg=bg)
        acts.pack(side="right", padx=(S(8), S(10)))
        specs = [
            ("chev_up", "上移顺序", lambda u=uid: self._move_anchor(u, -1), "text2", None),
            ("chev_down", "下移顺序", lambda u=uid: self._move_anchor(u, 1), "text2", None),
            ("external", "打开直播间", lambda r=row: self._open_live_room(r._anchor_data.get("room_id", 0), r._uid), "text2", None),
            ("edit", "编辑备注 / 通知", lambda r=row: self._edit_anchor_dialog(dict(r._anchor_data)), "text2", None),
            ("trash", "删除主播", lambda r=row: self._delete_anchor(r._uid, r._anchor_data.get("custom_name") or r._anchor_data.get("name") or str(r._uid)), "text3", C("red")),
        ]
        for icon, tip, cmd, col, hfg in specs:
            ib = uk.IconButton(acts, icon, cmd, size=29, icon_size=15, tooltip=tip, color_key=col, hover_fg=hfg)
            ib.pack(side="left", padx=S(1))
        row._acts_frame = acts

        sw_box = tk.Frame(row, bg=bg)
        sw_box.pack(side="right", padx=(S(6), S(10)))
        sw1 = uk.Switch(sw_box, value=True, command=lambda v, u=uid: self._set_anchor_field(u, "enabled", 1 if v else 0))
        sw1.pack(side="left", padx=(S(2), S(5)), pady=S(27))
        lbl_mon = tk.Label(sw_box, text="监控", font=F(11.5), bg=bg, fg=C("text2"))
        lbl_mon.pack(side="left", padx=(0, S(12)))
        sw2 = uk.Switch(sw_box, value=True, command=lambda v, u=uid: self._set_anchor_field(u, "notify_start", 1 if v else 0))
        sw2.pack(side="left", padx=(0, S(5)), pady=S(27))
        lbl_ntf = tk.Label(sw_box, text="通知", font=F(11.5), bg=bg, fg=C("text2"))
        lbl_ntf.pack(side="left")
        row._sw_box = sw_box
        row._sw1 = sw1
        row._sw2 = sw2
        row._lbl_mon = lbl_mon
        row._lbl_ntf = lbl_ntf

        av_lbl = tk.Label(row, bg=bg, bd=0, highlightthickness=0)
        av_lbl.pack(side="left", padx=(S(10), S(12)), pady=S(17))
        row.av_lbl = av_lbl
        row._av_face_sig = None
        row._av_photo_key = None

        mid = tk.Frame(row, bg=bg)
        mid.pack(side="left", fill="both", expand=True, padx=(0, S(6)), pady=S(6))
        line1 = tk.Frame(mid, bg=bg)
        name_lbl = tk.Label(line1, text="", font=F(13, "medium"), bg=bg, fg=C("text"), anchor="w", bd=0)
        name_lbl.pack(side="left")
        st_lbl = tk.Label(line1, text="", font=F(11.5), bg=bg, fg=C("text3"), anchor="w")
        st_lbl.pack(side="left")
        line1.pack_forget()
        l1_h = max(line1.winfo_reqheight() or 0, F(13, "medium").metrics("linespace"))
        l1_y = S(3)
        line1.place(x=0, y=l1_y, relwidth=1.0, height=l1_h)
        row._mid = mid
        row._line1 = line1
        row._name_lbl = name_lbl
        row._st_lbl = st_lbl

        lbl_sub = tk.Label(mid, text="", font=F(11.5), bg=bg, fg=C("text3"), anchor="w", bd=0)
        lbl_sub.place(x=0, y=l1_y + l1_h + S(4), relwidth=1.0)
        lbl_sub._full_sub = ""
        def _fit_sub(e=None, lb=lbl_sub):
            w = e.width if (e is not None and hasattr(e, "width")) else lb.winfo_width()
            if w and w > 24:
                full = getattr(lb, "_full_sub", "")
                t = uk.fit_text(full, F(11.5), w - 4)
                if lb.cget("text") != t:
                    lb.configure(text=t)
        lbl_sub._refit_sub = _fit_sub
        lbl_sub.bind("<Configure>", _fit_sub)
        row._lbl_sub = lbl_sub
        row._sub_tip_txt = None
        return row

    def _update_anchor_row(self, row, a: dict, now: float):
        row._anchor_data = dict(a)
        uid = int(a["uid"])
        bg = C("surface")
        disp_name = a.get("custom_name") or a.get("name") or f"UID {uid}"

        # 仅字段变化时才 configure
        if row._name_lbl.cget("text") != disp_name:
            row._name_lbl.configure(text=disp_name)
            uk.set_tooltip(row._name_lbl, disp_name)

        ls = a["live_status"] if a["enabled"] else -2
        if ls == 1:
            st_txt, st_fg = "直播中", C("green")
        elif ls == 2:
            st_txt, st_fg = "轮播中", C("amber")
        elif ls == -2:
            st_txt, st_fg = "已暂停监控", C("text3")
        elif ls == 0:
            st_txt, st_fg = "未开播", C("text3")
        else:
            st_txt, st_fg = "状态未知", C("text3")
        full_st = f"  ·  {st_txt}"
        if row._st_lbl.cget("text") != full_st:
            row._st_lbl.configure(text=full_st)
        if row._st_lbl.cget("fg") != st_fg:
            row._st_lbl.configure(fg=st_fg)

        row._sw1.set(bool(a["enabled"]))
        row._sw2.set(bool(a["notify_start"]))

        if a["live_status"] == 1 and a["enabled"]:
            st_ts = a.get("last_start_ts") or a.get("session_first_seen") or 0
            time_part = f"已播 {now_dur(st_ts)}" if st_ts else "直播中"
            sub_txt = f"{a.get('title') or '（无标题）'}   ·   {time_part}"
        else:
            sub_txt = f"UID {uid} · 房间 {a['room_id']}   ·   {a.get('title') or '（暂无直播标题）'}"
        lb = row._lbl_sub
        if lb._full_sub != sub_txt:
            lb._full_sub = sub_txt
            w = lb.winfo_width()
            if w > 24:
                lb.configure(text=uk.fit_text(sub_txt, F(11.5), w - 4))
            else:
                lb.configure(text=sub_txt)
            if row._sub_tip_txt != sub_txt:
                uk.set_tooltip(lb, sub_txt)
                row._sub_tip_txt = sub_txt
            lb._refit_sub()

        self._update_anchor_avatar(row, a)

    def _set_anchor_field(self, uid: int, field: str, val: int):
        self.db.update_anchor(uid, {field: int(val)})
        self._last_anchor_sig = None
        self.refresh_current_page(force=True)

    def _move_anchor(self, uid: int, direction: int):
        self.db.move_anchor(uid, direction)
        self._last_anchor_sig = None
        self._refresh_anchors(True)

    def _open_live_room(self, room_id: int, uid: int):
        os.startfile(f"https://live.bilibili.com/{int(room_id) or int(uid)}")

    def _delete_anchor(self, uid: int, name: str):
        self._confirm_modal("删除主播", f"确定从监控列表中删除「{name}」吗？\n已记录的历史直播场次仍会保留。",
                            lambda: (self.db.delete_anchor(uid), setattr(self, "_last_anchor_sig", None),
                                     self._refresh_anchors(True)))

    def _edit_anchor_dialog(self, row: dict):
        m = uk.Modal(self, "编辑主播信息", width=480, height=290)
        self._modals.append(m)
        uid = row["uid"]
        tk.Label(m.body, text=f"{row.get('name') or ''}   ·   UID {uid} · 房间 {row['room_id']}",
                 font=F(12), bg=C("surface"), fg=C("text3"), anchor="w").pack(anchor="w", padx=S(24), pady=(S(18), S(14)))
        tk.Label(m.body, text="备注昵称（留空则显示 B 站原始昵称）", font=F(12.5),
                 bg=C("surface"), fg=C("text"), anchor="w").pack(anchor="w", padx=S(24))
        e = uk.Entry(m.body, placeholder="输入备注昵称", height=36, font_size=13)
        e.pack(fill="x", padx=S(24), pady=(S(8), S(14)))
        if row.get("custom_name"):
            e.set(row["custom_name"])
        sw_row = tk.Frame(m.body, bg=C("surface"))
        sw_row.pack(anchor="w", padx=S(24))
        sw = uk.Switch(sw_row, value=bool(row["notify_start"]))
        sw.pack(side="left")
        tk.Label(sw_row, text="为该主播发送开播通知", font=F(12.5), bg=C("surface"), fg=C("text")).pack(side="left", padx=(S(10), 0))

        def _save():
            self.db.update_anchor(uid, {"custom_name": e.get().strip(), "notify_start": 1 if sw.get() else 0})
            self._last_anchor_sig = None
            self._close_modal(m)
            self._refresh_anchors(True)
        uk.Button(m.footer, text="取消", kind="secondary", width=84, height=32,
                  command=lambda: self._close_modal(m)).pack(side="right", padx=(0, S(20)), pady=S(13))
        uk.Button(m.footer, text="保存", kind="primary", width=84, height=32,
                  command=_save).pack(side="right", padx=(0, S(8)), pady=S(13))

    def _add_anchor(self):
        text = self.add_entry.get().strip()
        if not text:
            return
        self.add_btn.set(state="disabled")
        self.add_hint.configure(text="正在识别主播信息…", fg=C("text3"))

        def _done(res, err):
            self.add_btn.set(state="normal")
            if err:
                self.add_hint.configure(text=f"添加失败：{err}", fg=C("red"))
                return
            ok, msg = res
            self.add_hint.configure(text=msg, fg=C("green") if ok else C("red"))
            if ok:
                self.add_entry.set("")
            self._last_anchor_sig = None
            self._refresh_anchors(True)
        self._run_async(lambda: self.engine.add_anchor_by_input(text), _done)

    # ==================== 3. 直播历史（重点重构） ====================
    def _build_history_page(self):
        f = tk.Frame(self.page_container, bg=C("surface"))

        bar = tk.Frame(f, bg=C("surface"))
        bar.pack(fill="x", padx=(S(28), S(28)), pady=(S(18), S(10)))
        self.hist_anchor_menu = uk.MenuSelect(bar, ["全部"], default="全部", width=204,
                                              command=lambda v: self._refresh_history(True), font_size=12.5)
        self.hist_anchor_menu.pack(side="left")
        self.hist_date_entry = uk.Entry(bar, placeholder="日期 YYYY-MM-DD", width=152,
                                        height=34, font_size=12.5)
        self.hist_date_entry.pack(side="left", padx=(S(10), S(8)))
        self.hist_date_entry.bind("<KeyRelease>", lambda e: self._refresh_history(True))
        self.hist_date_entry.bind("<Return>", lambda e: self._refresh_history(True))
        uk.Button(bar, text="今天", kind="ghost", height=32, font_size=12,
                  command=lambda: self._set_hist_today(0)).pack(side="left", padx=(0, S(2)))
        uk.Button(bar, text="清除日期", kind="ghost", height=32, font_size=12,
                  command=self._clear_hist_date).pack(side="left")
        uk.Button(bar, text="导出 CSV", icon="export", kind="secondary", width=112, height=34,
                  font_size=12.5, command=self._export_history_csv).pack(side="right")

        # 表格直接铺在纯白画布上（无厚卡片、无原生箭头滚动条）
        table_wrap = tk.Frame(f, bg=C("surface"))
        table_wrap.pack(fill="both", expand=True, padx=(S(24), S(20)), pady=(0, S(2)))

        cols = [
            {"key": "name", "title": "主播 / 直播标题", "flex": 2.4, "min": 196},
            {"key": "status", "title": "状态", "fixed": 92},
            {"key": "start", "title": "接口开播 / 检测时间", "flex": 1.5, "min": 180},
            {"key": "end", "title": "确认下播时间", "flex": 1.4, "min": 168},
            {"key": "dur", "title": "时长", "flex": 1.0, "min": 122},
            {"key": "push", "title": "开播推送", "fixed": 88},
        ]
        self.hist_table = uk.DataTable(table_wrap, cols, self._render_history_row,
                                       row_height=62, page_size=25, on_double=self._open_hist_row)
        self.hist_table.set_key_fn(lambda r, i: r.get("session_key") or str(i))
        self.hist_table.set_empty_text("还没有直播历史记录", "程序运行期间监测到的开播场次会自动记录在这里")
        self.hist_table.pack(fill="both", expand=True)
        self.hist_table.on_select = lambda key: None

        tk.Label(f, text="仅记录程序运行期间实际监测到的场次，不伪造未监控期间历史；「接口开播」为 B 站返回的开播时间，「检测」为本机首次发现时间。双击行打开直播间。",
                 font=F(11.5), bg=C("surface"), fg=C("text3"), anchor="w").pack(
            fill="x", padx=(S(28), S(28)), pady=(0, S(12)))
        return f

    def _render_history_row(self, rf, r, cells):
        bg = uk.parent_bg(cells[0])
        live = r["end_detected_ts"] is None
        name = r.get("name") or str(r.get("uid", ""))
        title = r.get("title") or "（无标题）"
        # 1. 主播 + 标题
        c0 = cells[0]
        uk.cell_label(c0, name, 12.5, "medium", fg_key="text", x=12, y=10, relheight=20)
        lbl_t = uk.cell_label(c0, title, 12, "regular", fg_key="text2", x=12, y=32, relheight=20)
        uk.set_tooltip(lbl_t, f"{name}：{title}")

        # 2. 状态（小圆点 + 状态小字，直播中不整行染色）
        c1 = cells[1]
        _row_status_dot(c1, C("green_dot") if live else C("gray_dot"), size=7, x=11, y=23, w=15, h=16)
        uk.row_label(c1, "直播中" if live else "已下播", font_size=12, weight="medium" if live else "regular",
                     fg=C("green") if live else C("text3"), x=28, y=0, relheight=1.0)

        # 3. 接口开播 / 检测时间
        c2 = cells[2]
        api_txt = short_ts(r.get("api_start_ts")) if r.get("api_start_ts") else "无接口时间"
        uk.cell_label(c2, api_txt, 12.5, "regular", mono=bool(r.get("api_start_ts")),
                      fg_key="text", x=12, y=10, relheight=20)
        uk.cell_label(c2, f"检测 {short_ts(r.get('first_detected_ts'))}", 11.5,
                      fg_key="text3", x=12, y=32, relheight=20)

        # 4. 确认下播 / 最后心跳
        c3 = cells[3]
        if live:
            uk.cell_label(c3, "进行中…", 12, fg_key="text2", x=12, y=10, relheight=20)
        else:
            uk.cell_label(c3, short_ts(r.get("end_detected_ts")), 12.5, "regular", mono=True,
                          fg_key="text", x=12, y=10, relheight=20)
        ls_ts = r.get("last_seen_live_ts")
        hb = f"心跳 {time.strftime('%H:%M:%S', time.localtime(ls_ts))}" if ls_ts else "—"
        lbl_hb = uk.cell_label(c3, hb, 11.5, mono=False, fg_key="text3", x=12, y=32, relheight=20)

        # 5. 时长 + 依据
        c4 = cells[4]
        dur = now_dur(r.get("api_start_ts") or r.get("first_detected_ts")) if live else fmt_dur(r.get("duration_sec"))
        lbl_dur = uk.cell_label(c4, dur, 12.5, "regular", mono=True, fg_key="text", x=12, y=10, relheight=20)
        rf._hist_dur_lbl = lbl_dur
        rf._hist_hb_lbl = lbl_hb
        basis = "接口时间" if r.get("duration_basis") == "api" else "检测时间"
        uk.cell_label(c4, basis, 11.5, fg_key="text3", x=12, y=32, relheight=20)

        # 6. 推送状态
        c5 = cells[5]
        notified = bool(r.get("notified"))
        _row_status_dot(c5, C("green_dot") if notified else C("gray_dot"), size=6, x=10, y=23, w=14, h=16)
        uk.row_label(c5, "已通知" if notified else "未推送", font_size=11.5,
                     fg=C("text2") if notified else C("text3"), x=25, y=0, relheight=1.0)

    def _set_hist_today(self, days_ago: int):
        self.hist_date_entry.set(time.strftime("%Y-%m-%d", time.localtime(time.time() - days_ago * 86400)))
        self._refresh_history(True)

    def _clear_hist_date(self):
        self.hist_date_entry.set("")
        self._refresh_history(True)

    def _selected_hist_uid(self):
        return self._history_filter_map.get(self.hist_anchor_menu.get())

    def _refresh_history(self, force: bool = False):
        anchors = self.db.list_anchors()
        opts = ["全部"] + [f"{a['custom_name'] or a['name']} ({a['uid']})" for a in anchors]
        self._history_filter_map = {f"{a['custom_name'] or a['name']} ({a['uid']})": int(a["uid"]) for a in anchors}
        cur = self.hist_anchor_menu.get()
        if set(self.hist_anchor_menu.cget("values")) != set(opts):
            self.hist_anchor_menu.configure(values=opts)
        if cur not in opts:
            self.hist_anchor_menu.set("全部")

        uid = self._selected_hist_uid()
        date_s = self.hist_date_entry.get().strip() or None
        try:
            rows = self.db.session_pages(uid=uid, date_str=date_s)
        except ValueError as exc:
            self._last_history_sig = None
            self.hist_table.set_empty_text("日期无效", str(exc))
            self.hist_table.set_rows([], keep_page=False)
            return
        self.hist_table.set_empty_text("还没有直播历史记录", "程序运行期间监测到的开播场次会自动记录在这里")
        # 结构性签名不含在播心跳秒数与实时分钟时长：仅时长/心跳变化时走原位标签差分更新，不进入整表 set_rows
        ht = self.hist_table
        start = ht.page * ht.page_size
        visible = [rows[i] for i in range(start, min(start + ht.page_size, len(rows)))]
        sig = (uid, date_s, len(rows), start, tuple((r["session_key"], r["title"], r["end_detected_ts"], r["notified"],
                                   r.get("api_start_ts"), r.get("duration_basis"),
                                   r.get("duration_sec") if r["end_detected_ts"] is not None else 0) for r in visible),
               self._is_dark_eff)
        if not force and sig == self._last_history_sig:
            ht.rows = rows
            self._update_live_history_labels(visible)
            return
        self._last_history_sig = sig
        self.hist_table.set_rows(rows, keep_page=True)

    def _update_live_history_labels(self, rows: list[dict]):
        """仅更新当前页可见的「直播中」行的时长与心跳文本，保留页码、选中行与全部控件实例。"""
        ht = self.hist_table
        by_key = {r["session_key"]: r for r in rows}
        for rf in getattr(ht, "_row_frames", []):
            r = by_key.get(rf._key)
            if not r or r.get("end_detected_ts") is not None:
                continue
            rf._row_data = r
            lb_dur = getattr(rf, "_hist_dur_lbl", None)
            lb_hb = getattr(rf, "_hist_hb_lbl", None)
            if lb_dur is not None and lb_dur.winfo_exists():
                dur = now_dur(r.get("api_start_ts") or r.get("first_detected_ts"))
                if lb_dur.cget("text") != dur:
                    lb_dur.configure(text=dur)
            if lb_hb is not None and lb_hb.winfo_exists():
                ls_ts = r.get("last_seen_live_ts")
                hb = f"心跳 {time.strftime('%H:%M:%S', time.localtime(ls_ts))}" if ls_ts else "—"
                if lb_hb.cget("text") != hb:
                    lb_hb.configure(text=hb)

    def _open_hist_row(self, key):
        for rf in self.hist_table._row_frames:
            r = rf._row_data
            if (r.get("session_key") or "") == key:
                self._open_live_room(r.get("room_id"), r.get("uid"))
                return

    def _export_history_csv(self):
        uid = self._selected_hist_uid()
        date_s = self.hist_date_entry.get().strip() or None
        if date_s:
            try:
                time.strptime(date_s, "%Y-%m-%d")
            except ValueError:
                self._info_modal("日期无效", "请输入有效日期，例如 2026-12-28")
                return
        default_name = f"直播历史_{date_s or '全部'}_{time.strftime('%Y%m%d_%H%M%S')}.csv"
        path = filedialog.asksaveasfilename(
            parent=self.root, initialdir=self.paths["export_dir"], initialfile=default_name,
            defaultextension=".csv", filetypes=[("CSV 文件", "*.csv")],
        )
        if not path:
            return
        try:
            n = self.db.export_sessions_csv(path, uid=uid, date_str=date_s)
            self._info_modal("导出成功", f"已导出 {n} 条直播历史记录到：\n{path}")
        except Exception as e:
            self._info_modal("导出失败", str(e))

    # ==================== 4. 推送记录 ====================
    def _build_pushes_page(self):
        f = tk.Frame(self.page_container, bg=C("surface"))
        bar = tk.Frame(f, bg=C("surface"))
        bar.pack(fill="x", padx=(S(28), S(28)), pady=(S(18), S(10)))

        self.push_only_failed_sw = uk.Switch(bar, value=False, command=lambda v: self._refresh_pushes(True))
        self.push_only_failed_sw.pack(side="left", padx=(0, S(8)))
        tk.Label(bar, text="仅看失败与重试中", font=F(12.5), bg=C("surface"), fg=C("text2"),
                 anchor="w").pack(side="left")

        uk.IconButton(bar, "refresh", lambda: self._refresh_pushes(True), size=32, icon_size=15,
                      tooltip="刷新列表").pack(side="right", padx=(S(4), 0))
        self.push_resend_all_btn = uk.Button(bar, text="重发全部失败", kind="secondary",
                                            height=32, font_size=12, command=self._resend_all_failed)
        self.push_resend_all_btn.pack(side="right", padx=S(4))
        self.push_detail_btn = uk.Button(bar, text="详情", kind="secondary", height=32,
                                        font_size=12, command=self._show_selected_push_detail)
        self.push_detail_btn.pack(side="right", padx=S(4))
        self.push_resend_btn = uk.Button(bar, text="重发选中", kind="primary", height=32,
                                        font_size=12, command=self._resend_selected_push)
        self.push_resend_btn.pack(side="right", padx=S(4))
        self.push_resend_btn.set(state="disabled")
        self.push_detail_btn.set(state="disabled")

        table_wrap = tk.Frame(f, bg=C("surface"))
        table_wrap.pack(fill="both", expand=True, padx=(S(24), S(20)), pady=(0, S(2)))
        cols = [
            {"key": "time", "title": "时间", "fixed": 150},
            {"key": "type", "title": "类型", "fixed": 82},
            {"key": "title", "title": "通知标题与主播", "flex": 2.2, "min": 220},
            {"key": "status", "title": "结果", "fixed": 106},
            {"key": "detail", "title": "结果说明与尝试次数", "flex": 1.8, "min": 210},
        ]
        self.push_table = uk.DataTable(table_wrap, cols, self._render_push_row,
                                       row_height=58, page_size=25, on_double=lambda key: self._show_selected_push_detail(key))
        self.push_table.set_key_fn(lambda r, i: int(r["id"]))
        self.push_table.set_empty_text("暂无推送记录", "主播开播或发送测试通知后，记录会显示在这里")
        self.push_table.pack(fill="both", expand=True)
        self.push_table.on_select = self._on_push_select

        tk.Label(f, text="手动重发开播通知沿用同一通知 ID，不会在 iPhone 上重复叠加；双击任意一行可查看完整推送内容与返回结果。",
                 font=F(11.5), bg=C("surface"), fg=C("text3"), anchor="w").pack(
            fill="x", padx=(S(28), S(28)), pady=(0, S(12)))
        return f

    def _render_push_row(self, rf, r, cells):
        bg = uk.parent_bg(cells[0])
        tmap = {"start": "开播", "offline": "下播", "title": "改标题", "test": "测试", "fault": "故障", "recovery": "恢复"}
        smap = {"success": ("成功", "green", "green_dot"), "partial": ("部分成功", "amber", "amber_dot"),
                "failed": ("失败", "red", "red_dot"), "retrying": ("重试中", "amber", "amber_dot"),
                "pending": ("待发送", "text2", "gray_dot")}
        st_txt, st_col, dot_key = smap.get(r["status"], (r["status"], "text2", "gray_dot"))

        uk.cell_label(cells[0], time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["created_at"])),
                      11.5, mono=True, fg_key="text2", x=12)

        c1 = cells[1]
        uk.row_label(c1, tmap.get(r["type"], r["type"]), font_size=12, fg=C("text2"),
                     x=12, y=0, relheight=1.0)

        tag = "测试 · " if r["type"] == "test" else ("模拟 · " if r["is_simulated"] else "")
        title_txt = tag + (r.get("title") or "")
        c2 = cells[2]
        uk.cell_label(c2, title_txt, 12.5, "medium", fg_key="text", x=12, y=9, relheight=20)
        sub2 = r.get("name") or "系统"
        if r.get("group_name"):
            sub2 += f"  ·  分组 {r['group_name']}"
        lbl_sub = uk.cell_label(c2, sub2, 11.5, fg_key="text3", x=12, y=31, relheight=20)
        uk.set_tooltip(lbl_sub, sub2)

        c3 = cells[3]
        _row_status_dot(c3, C(dot_key), size=7, x=10, y=21, w=15, h=16)
        uk.row_label(c3, st_txt, font_size=12, weight="medium" if st_col in ("red", "amber") else "regular",
                     fg=C(st_col), x=26, y=0, relheight=1.0)

        c4 = cells[4]
        detail = r.get("detail") or r.get("last_error") or ("已送达全部目标设备" if r["status"] == "success" else "—")
        if r.get("last_error") and r.get("detail") and r["last_error"] not in detail:
            detail = f"{detail} · {r['last_error']}"
        lbl_d = uk.cell_label(c4, detail, 12, fg_key="red" if r["status"] == "failed" and r.get("last_error") else "text2",
                              x=12, y=9, relheight=20)
        uk.set_tooltip(lbl_d, detail)
        sub4 = f"尝试 {r['attempts']}/{r['max_attempts']}"
        if r.get("manual_resends"):
            sub4 += f"  ·  手动重发 {r['manual_resends']} 次"
        if r.get("response_code"):
            sub4 += f"  ·  HTTP {r['response_code']}"
        uk.cell_label(c4, sub4, 11.5, fg_key="text3", x=12, y=31, relheight=20)

    def _refresh_pushes(self, force: bool = False):
        only_fail = bool(self.push_only_failed_sw.get())
        rows = self.db.list_notifications(only_failed=only_fail, limit=500)
        sig = (only_fail, tuple((r["id"], r["status"], r["attempts"], r["last_error"], r["detail"],
                                 r.get("manual_resends")) for r in rows), self._is_dark_eff)
        if self._push_sel_id is not None:
            found = any(int(r["id"]) == int(self._push_sel_id) for r in rows)
            self.push_table.selected_key = int(self._push_sel_id) if found else None
        else:
            self.push_table.selected_key = None
        if force or sig != self._last_push_sig or getattr(self, "_push_last_sel", None) != self.push_table.selected_key:
            self._push_last_sel = self.push_table.selected_key
            self._last_push_sig = sig
            self.push_table.set_rows(rows, keep_page=True)
        counts = self.db.count_notification_status()
        can_retry = counts.get("failed", 0) or counts.get("partial", 0)
        self.push_resend_all_btn.set(state="normal" if can_retry else "disabled")
        has_sel = self.push_table.selected_key is not None
        self.push_resend_btn.set(state="normal" if has_sel else "disabled")
        self.push_detail_btn.set(state="normal" if has_sel else "disabled")

    def _on_push_select(self, key):
        self._push_sel_id = int(key) if key is not None else None
        self.push_resend_btn.set(state="normal" if self._push_sel_id else "disabled")
        self.push_detail_btn.set(state="normal" if self._push_sel_id else "disabled")

    def _selected_push_id(self):
        return self._push_sel_id

    def _resend_selected_push(self):
        nid = self._selected_push_id()
        if not nid:
            return
        self.db.retry_notification(nid, float(self.cfg.get("push_ttl_minutes", 15)) * 60,
                                   int(self.cfg.get("push_max_attempts", 4)))
        self._last_push_sig = None
        self._refresh_pushes(True)

    def _resend_all_failed(self):
        ttl = float(self.cfg.get("push_ttl_minutes", 15)) * 60
        ma = int(self.cfg.get("push_max_attempts", 4))
        cnt = self.db.retry_failed(ttl, ma)
        self._last_push_sig = None
        self._refresh_pushes(True)
        self._info_modal("重新发送", f"已将 {cnt} 条失败/部分成功通知加入重发队列。")

    def _show_selected_push_detail(self, key=None):
        nid = int(key) if isinstance(key, (int, str)) and str(key).isdigit() else self._selected_push_id()
        if not nid:
            return
        n = self.db.get_notification(nid)
        if not n:
            return
        m = uk.Modal(self, f"推送记录详情 #{nid}", width=620, height=520)
        self._modals.append(m)
        info = (
            f"时间：{fmt_ts(n['created_at'])}      状态：{n['status']}      尝试：{n['attempts']}/{n['max_attempts']}\n"
            f"类型：{n['type']}      分组：{n['group_name']}      级别：{n['level']}      铃声：{n['sound'] or '默认'}\n"
            f"链接：{n['url'] or '—'}\n\n"
            f"标题：{n['title']}\n\n正文：\n{n['body']}\n\n"
            f"设备结果摘要：{n['detail'] or '—'}\n最近错误：{n['last_error'] or '无'}"
        )
        txt = tk.Text(m.body, font=F(12), bg=C("subtle"), fg=C("text"), bd=0, highlightthickness=1,
                      highlightbackground=C("border2"), wrap="word", padx=S(14), pady=S(12))
        txt.insert("1.0", info)
        txt.configure(state="disabled")
        txt.pack(fill="both", expand=True, padx=S(24), pady=(S(16), S(12)))

        def resend():
            self.db.retry_notification(nid, float(self.cfg.get("push_ttl_minutes", 15)) * 60,
                                       int(self.cfg.get("push_max_attempts", 4)))
            self._last_push_sig = None
            self._close_modal(m)
            self._refresh_pushes(True)
        uk.Button(m.footer, text="关闭", kind="secondary", width=80, height=32,
                  command=lambda: self._close_modal(m)).pack(side="right", padx=(0, S(20)), pady=S(13))
        uk.Button(m.footer, text="重新发送此通知", kind="primary", width=132, height=32,
                  command=resend).pack(side="right", padx=(0, S(8)), pady=S(13))

    # ==================== 5. 程序设置 ====================
    def _build_settings_page(self):
        f = tk.Frame(self.page_container, bg=C("surface"))

        # 二级分类侧栏（DSH 设置页风格）
        cat_bar = tk.Frame(f, bg=C("surface"), width=S(172))
        cat_bar.pack(side="left", fill="y", padx=(S(24), S(8)), pady=(S(18), S(12)))
        cat_bar.pack_propagate(False)
        tk.Label(cat_bar, text="设置分类", font=F(11.5), bg=C("surface"), fg=C("text3"),
                 anchor="w").pack(fill="x", padx=S(10), pady=(0, S(8)))
        self.set_cat_buttons = {}
        for key, label, icon in SET_CATS:
            item = NavItem(cat_bar, icon, label, self._select_settings_cat, collapsed=False, height=38, font_size=12.5)
            item.label_text = label
            # NavItem 回调传 label，而我们需要 cat key -> 用自定义映射
            item.unbind("<ButtonRelease-1>")
            item.bind("<ButtonRelease-1>", lambda e, k=key: self._select_settings_cat(k))
            # 显示名改为简短分类名（去掉 NavItem 里的文字重绘差异，直接以 key label）
            item.label = label
            item._redraw()
            item.pack(fill="x", pady=S(2))
            self.set_cat_buttons[key] = item

        right_col = tk.Frame(f, bg=C("surface"))
        right_col.pack(side="left", fill="both", expand=True, padx=(0, S(26)), pady=(S(18), S(12)))

        top_bar = tk.Frame(right_col, bg=C("surface"))
        top_bar.pack(fill="x", pady=(0, S(10)))
        self.settings_save_msg = tk.Label(top_bar, text="修改后点击保存生效；Bark 密钥与自启开关即时生效",
                                          font=F(11.5), bg=C("surface"), fg=C("text3"), anchor="w")
        self.settings_save_msg.pack(side="left")
        self.set_save_btn = uk.Button(top_bar, text="保存全部设置", kind="primary", width=122, height=34,
                                      font_size=12.5, command=self._save_settings)
        self.set_save_btn.pack(side="right")

        tk.Frame(right_col, bg=C("border2"), height=1).pack(fill="x")

        self.settings_scroll = uk.SmoothScroll(right_col, bg=C("surface"), gutter=14)
        self.settings_scroll.pack(fill="both", expand=True, pady=(S(4), 0))
        self.set_sec_host = self.settings_scroll.inner

        self._active_set_controls = []
        self._populate_settings_category()
        self._refresh_nav_cat_active()
        return f

    def _select_settings_cat(self, key: str):
        if key not in dict((k, l) for k, l, _ in SET_CATS):
            # 兼容传入 label 的情况
            rev = {l: k for k, l, _ in SET_CATS}
            key = rev.get(key, self._settings_cat)
        if key == self._settings_cat and self._active_set_controls:
            return
        self._snapshot_settings_controls()
        self._settings_cat = key
        self.settings_scroll.scroll_to_top()
        self._populate_settings_category()
        self._refresh_nav_cat_active()
        self._refresh_settings_meta(force=False)

    def _refresh_nav_cat_active(self):
        for k, item in getattr(self, "set_cat_buttons", {}).items():
            item.set_active(k == self._settings_cat)

    def _snapshot_settings_controls(self):
        for key, widget, kind in getattr(self, "_active_set_controls", []):
            try:
                if not widget.winfo_exists():
                    continue
                val = widget.get()
                self._settings_draft[key] = val
            except Exception:
                pass

    def _populate_settings_category(self):
        for w in list(self.set_sec_host.winfo_children()):
            w.destroy()
        self._active_set_controls = []
        self._settings_draft = {**self._settings_draft, **{k: self.cfg.get(k) for k in self.cfg.data if k not in self._settings_draft}}
        b = self.set_sec_host
        d = self._settings_draft
        cat = self._settings_cat

        def reg_entry(key, parent, width, placeholder="", numeric=False):
            e = uk.Entry(parent, placeholder=placeholder, width=width, height=34, font_size=12.5,
                         justify="center" if numeric else "left")
            e.pack()
            val = d.get(key, "")
            if val is not None and str(val) != "":
                e.set(str(val))
            self._active_set_controls.append((key, e, "entry"))
            return e

        def reg_switch(key, parent):
            sw = uk.Switch(parent, value=bool(d.get(key, False)))
            sw.pack(pady=S(4))
            self._active_set_controls.append((key, sw, "switch"))
            return sw

        def reg_select(key, parent, labels: dict, rev: dict, width=230):
            cur_label = labels.get(d.get(key), list(labels.values())[0])
            ms = uk.MenuSelect(parent, list(labels.values()), default=cur_label, width=width, font_size=12)
            ms.pack()
            # 将 label 映射回配置值，读取时包装
            holder = {"w": ms}
            self._active_set_controls.append((key, _MappedValue(ms, rev), "mapped"))
            return ms

        if cat == "push":
            tk.Label(b, text="Bark 推送", font=F(16, "medium"), bg=C("surface"), fg=C("text")).pack(anchor="w", pady=(S(8), S(2)))
            tk.Label(b, text="通过 iPhone 上的 Bark App 接收开播提醒；密钥保存在系统凭据管理器，不写入配置文件。",
                     font=F(12), bg=C("surface"), fg=C("text3")).pack(anchor="w", pady=(0, S(10)))
            self._setting_row(b, "服务器地址", "官方为 https://api.day.app；自建 Bark 服务填写自己的地址",
                              lambda r: reg_entry("bark_server", r, 280, "https://api.day.app"))

            # 密钥面板
            key_box = tk.Frame(b, bg=C("subtle"), bd=0)
            key_box.pack(fill="x", pady=S(14))
            inner_k = tk.Frame(key_box, bg=C("subtle"))
            inner_k.pack(fill="x", padx=S(16), pady=S(12))
            self.key_store_hint = tk.Label(inner_k, text="", font=F(11.5), bg=C("subtle"), fg=C("text2"),
                                           anchor="w", wraplength=S(640), justify="left")
            self.key_store_hint.pack(anchor="w")
            self.key_list_frame = tk.Frame(inner_k, bg=C("subtle"))
            self.key_list_frame.pack(fill="x", pady=(S(6), S(4)))
            addk = tk.Frame(inner_k, bg=C("subtle"))
            addk.pack(fill="x", pady=(S(6), S(4)))
            self.new_key_entry = uk.Entry(addk, placeholder="粘贴 Bark App 设备密钥（支持多台设备）",
                                          height=34, font_size=12.5)
            self.new_key_entry.pack(side="left", fill="x", expand=True, padx=(0, S(8)))
            uk.Button(addk, text="添加密钥", kind="primary", width=96, height=34, font_size=12,
                      command=self._add_bark_key).pack(side="left", padx=(0, S(8)))
            uk.Button(addk, text="发送测试推送", kind="secondary", width=110, height=34, font_size=12,
                      command=self._send_test_bark).pack(side="left")
            self.bark_test_hint = tk.Label(inner_k, text="", font=F(11.5), bg=C("subtle"), fg=C("text3"),
                                           anchor="w", wraplength=S(640), justify="left")
            self.bark_test_hint.pack(anchor="w", pady=(S(4), 0))
            self._refresh_key_list()
            self._setting_row(b, "通知附带主播头像", "推送消息中显示主播头像图标",
                              lambda r: reg_switch("bark_icon", r))
            self._setting_row(b, "保存到 Bark 历史", "在 Bark App 的历史记录里保留通知",
                              lambda r: reg_switch("bark_is_archive", r), last=True)

        elif cat == "style":
            tk.Label(b, text="通知样式", font=F(16, "medium"), bg=C("surface"), fg=C("text")).pack(anchor="w", pady=(S(8), S(10)))

            def sound_ctrl(r):
                sb = tk.Frame(r, bg=C("surface"))
                sb.pack()
                self.set_sound = uk.Entry(sb, placeholder="留空为默认", width=150, height=34, font_size=12)
                self.set_sound.pack(side="left", padx=(0, S(8)))
                if d.get("bark_sound"):
                    self.set_sound.set(d.get("bark_sound"))
                self._active_set_controls.append(("bark_sound", self.set_sound, "entry"))
                uk.MenuSelect(sb, COMMON_SOUNDS, default=COMMON_SOUNDS[0], width=172, font_size=12,
                              command=lambda v: self.set_sound.set("" if v.startswith("默认") else v)).pack(side="left")
            self._setting_row(b, "通知铃声", "留空使用 Bark 默认铃声，也可从常用列表选择", sound_ctrl)

            def level_ctrl(r):
                ms = uk.MenuSelect(r, list(LEVEL_LABELS.values()),
                                   default=LEVEL_LABELS.get(d.get("bark_level"), LEVEL_LABELS["active"]),
                                   width=250, font_size=12)
                ms.pack()
                self._active_set_controls.append(("bark_level", _MappedValue(ms, LEVEL_REV), "mapped"))
            self._setting_row(b, "通知级别", "需要穿透专注模式时可选 timeSensitive 或 critical", level_ctrl)

            def gm_ctrl(r):
                ms = uk.MenuSelect(r, list(GROUP_MODE_LABELS.values()),
                                   default=GROUP_MODE_LABELS.get(d.get("bark_group_mode"), GROUP_MODE_LABELS["app"]),
                                   width=220, font_size=12)
                ms.pack()
                self._active_set_controls.append(("bark_group_mode", _MappedValue(ms, GROUP_MODE_REV), "mapped"))
            self._setting_row(b, "分组方式", "决定 iPhone 上通知按项目还是按主播归类", gm_ctrl)
            self._setting_row(b, "分组名称", "Bark 通知中显示的分组标题",
                              lambda r: reg_entry("bark_group", r, 220), last=True)

        elif cat == "monitor":
            tk.Label(b, text="检测与通知行为", font=F(16, "medium"), bg=C("surface"), fg=C("text")).pack(anchor="w", pady=(S(8), S(2)))
            tk.Label(b, text="数值项需为整数，保存时自动限制在合法范围内。",
                     font=F(12), bg=C("surface"), fg=C("text3")).pack(anchor="w", pady=(0, S(8)))
            num_defs = [
                ("interval_sec", "检测间隔（秒）", "每隔多少秒查询一次主播状态（建议 20~60 秒）", 100),
                ("catchup_window_minutes", "停机补发窗口（分钟）", "重启时仍在播且在此窗口内开播才补发", 100),
                ("offline_confirm_count", "下播确认次数", "连续多少次检测到非正式直播才确认下播", 100),
                ("min_renotify_minutes", "最短重推间隔（分钟）", "避免短时间内反复开播刷屏（0 为关闭）", 100),
                ("fault_remind_interval_min", "故障提醒间隔（分钟）", "持续异常提醒的最小间隔", 100),
            ]
            for key, title, desc, w in num_defs:
                self._setting_row(b, title, desc,
                                  lambda r, k=key, ww=w: reg_entry(k, r, ww, numeric=True))
            sw_defs = [
                ("notify_offline", "下播通知", "主播结束直播时发送提醒"),
                ("notify_title_change", "直播标题变更通知", "直播中更换标题时发送提醒"),
                ("notify_on_first_add", "首次添加正在直播也推送", "添加时对方已在播则立即提醒"),
                ("catchup_after_downtime", "停机期间新开播补发", "电脑关机期间新开且仍在播时补发一次"),
                ("notify_fault", "持续异常故障提醒", "网络或接口持续异常时提醒（有限频）"),
                ("notify_recovery", "异常恢复提醒", "故障恢复后发送一条恢复通知"),
            ]
            for idx, (key, title, desc) in enumerate(sw_defs):
                self._setting_row(b, title, desc, lambda r, k=key: reg_switch(k, r), last=(idx == len(sw_defs) - 1))

        elif cat == "system":
            tk.Label(b, text="系统与外观", font=F(16, "medium"), bg=C("surface"), fg=C("text")).pack(anchor="w", pady=(S(8), S(10)))
            self._setting_row(b, "开机 / 登录自启", "通过任务计划程序以静默无窗口方式启动后台监控",
                              self._autostart_ctrl)

            def theme_ctrl(r):
                seg = uk.Segmented(r, list(THEME_LABELS.values()),
                                   default=THEME_LABELS.get(d.get("theme") or self.cfg.get("theme", "System"), "跟随系统"),
                                   height=32, font_size=12, command=self._set_theme_choice)
                seg.pack()
            self._setting_row(b, "外观主题", "选择后立即预览并保存（跟随系统读取 Windows 深色模式）", theme_ctrl)
            self._setting_row(b, "日志保留天数", "按天自动轮转清理，默认 14 天",
                              lambda r: reg_entry("log_retention_days", r, 100, numeric=True))

            io_box = tk.Frame(b, bg=C("surface"))
            io_box.pack(fill="x", pady=(S(20), S(10)))
            uk.Button(io_box, text="导入配置", kind="secondary", height=32, font_size=12,
                      command=self._import_config).pack(side="left", padx=(0, S(8)))
            uk.Button(io_box, text="导出配置（不含密钥）", kind="secondary", height=32, font_size=12,
                      command=self._export_config_no_secret).pack(side="left", padx=(0, S(8)))
            uk.Button(io_box, text="导出完整备份（含密钥）", kind="secondary", height=32, font_size=12,
                      command=self._export_config_with_secret).pack(side="left")

    def _autostart_ctrl(self, r):
        self.autostart_sw = uk.Switch(r, value=False, command=lambda v: self._toggle_autostart(v))
        self.autostart_sw.pack(pady=S(4))
        self._autostart_loaded = False

    def _set_theme_choice(self, label: str):
        code = THEME_REV.get(label, "System")
        self._snapshot_settings_controls()
        self._settings_draft["theme"] = code
        self.apply_theme(code, persist=True)

    def _refresh_settings_meta(self, force: bool):
        # 密钥提示与自启状态只在对应分类存在时刷新；不覆盖未保存的表单编辑
        if hasattr(self, "key_store_hint") and self.key_store_hint.winfo_exists():
            try:
                backend_name = "Windows 凭据管理器" if getattr(self.secrets, "backend", "") == "credential_manager" else "本机加密文件（DPAPI）"
                self.key_store_hint.configure(
                    text=f"密钥存储：{backend_name} · 当前已配置 {len(self.secrets.get_keys())} 台设备。明文绝不写入 config.json。")
            except Exception:
                pass
        if getattr(self, "_autostart_loaded", False) is False and hasattr(self, "autostart_sw") and self.autostart_sw.winfo_exists():
            self._autostart_loaded = True
            self._refresh_autostart_state()

    def _refresh_key_list(self):
        if not hasattr(self, "key_list_frame") or not self.key_list_frame.winfo_exists():
            return
        for w in list(self.key_list_frame.winfo_children()):
            w.destroy()
        keys = self.secrets.get_keys()
        bg = C("subtle")
        if not keys:
            tk.Label(self.key_list_frame, text="尚未添加 Bark 密钥", font=F(11.5),
                     bg=bg, fg=C("text3"), anchor="w").pack(anchor="w", pady=S(2))
            return
        for idx, k in enumerate(keys):
            r = tk.Frame(self.key_list_frame, bg=bg)
            r.pack(fill="x", pady=S(3))
            tk.Label(r, text=f"设备 {idx + 1}   ·   {key_label(k)}", font=F(12, mono=True),
                     bg=bg, fg=C("text"), anchor="w").pack(side="left")
            uk.Button(r, text="移除", kind="ghost", width=60, height=26, font_size=11.5,
                      command=lambda i=idx: self._remove_bark_key(i)).pack(side="right")

    def _add_bark_key(self):
        k = self.new_key_entry.get().strip()
        if not k:
            return
        if len(k) < 8:
            self.bark_test_hint.configure(text="该 Key 看起来太短，请检查是否完整复制", fg=C("red"))
            return
        self.secrets.add_key(k)
        self.new_key_entry.set("")
        self._refresh_key_list()
        self.bark_test_hint.configure(text=f"已安全保存密钥（{key_label(k)}）", fg=C("green"))
        self._refresh_settings_meta(True)

    def _remove_bark_key(self, index: int):
        self.secrets.remove_key(index)
        self._refresh_key_list()
        self._refresh_settings_meta(True)

    def _current_bark_server_val(self):
        try:
            if hasattr(self, "set_bark_server") and self.set_bark_server.winfo_exists():
                return self.set_bark_server.get().strip().rstrip("/") or "https://api.day.app"
        except Exception:
            pass
        # set_bark_server 可能只存在于 Bark 推送分类控件列表中
        for key, w, _ in getattr(self, "_active_set_controls", []):
            if key == "bark_server":
                try:
                    return w.get().strip().rstrip("/") or "https://api.day.app"
                except Exception:
                    pass
        return str(self.cfg.get("bark_server", "https://api.day.app")).rstrip("/")

    def _send_test_bark(self):
        target_lbl = None
        if self._current_page == "程序设置" and hasattr(self, "bark_test_hint") and self.bark_test_hint.winfo_exists():
            target_lbl = self.bark_test_hint
        elif hasattr(self, "ov_op_hint") and self.ov_op_hint.winfo_exists():
            target_lbl = self.ov_op_hint

        if not self.secrets.get_keys():
            msg = "尚未添加 Bark 密钥，请先在「程序设置 → Bark 推送」中添加后再测试。"
            if target_lbl is not None:
                target_lbl.configure(text=msg, fg=C("red"))
            else:
                self._info_modal("Bark 测试", msg)
            return
        try:
            self.cfg.save({"bark_server": self._current_bark_server_val()})
        except Exception:
            pass
        nid = self.engine.send_test_bark()
        if target_lbl is not None:
            target_lbl.configure(text="测试通知已加入发送队列，正在等待真实发送结果…", fg=C("text3"))
        deadline = time.time() + 25

        def _poll():
            if self._destroyed:
                return
            n = self.db.get_notification(nid)
            if n and n["status"] in ("success", "failed", "partial"):
                txt = (f"真实推送测试成功：{n['detail'] or '已送达'}（请查看 iPhone 通知）"
                       if n["status"] == "success" else f"推送未完全成功（{n['status']}）：{n['last_error'] or n['detail']}")
                col = C("green") if n["status"] == "success" else C("red")
                lbl = target_lbl if target_lbl is not None and target_lbl.winfo_exists() else None
                if lbl is not None:
                    lbl.configure(text=txt, fg=col)
                return
            if time.time() < deadline and self._visible:
                self.root.after(1200, _poll)
        self.root.after(1200, _poll)

    def _save_settings(self):
        self._snapshot_settings_controls()
        d = dict(self._settings_draft)
        updates = {
            "bark_server": str(d.get("bark_server") or "https://api.day.app").strip().rstrip("/") or "https://api.day.app",
            "bark_sound": str(d.get("bark_sound") or "").strip(),
            "bark_level": str(d.get("bark_level") or "active"),
            "bark_group": str(d.get("bark_group") or "B站直播").strip() or "B站直播",
            "bark_group_mode": str(d.get("bark_group_mode") or "app"),
            "bark_icon": bool(d.get("bark_icon", True)),
            "bark_is_archive": bool(d.get("bark_is_archive", True)),
        }
        for k in ("interval_sec", "catchup_window_minutes", "offline_confirm_count", "min_renotify_minutes",
                  "fault_remind_interval_min", "log_retention_days"):
            try:
                updates[k] = int(str(d.get(k)).strip())
            except (TypeError, ValueError):
                pass
        for k in ("notify_offline", "notify_title_change", "notify_on_first_add", "catchup_after_downtime",
                  "notify_fault", "notify_recovery"):
            if k in d:
                updates[k] = bool(d[k])
        try:
            self.cfg.save(updates)
            self._settings_draft.update(self.cfg.data)
            self.engine.request_check_now()
            self._settings_save_feedback("设置已保存并即时生效 ✓", True)
        except Exception as e:
            self._settings_save_feedback(f"保存失败：{e}", False)

    def _settings_save_feedback(self, msg: str, ok: bool):
        if hasattr(self, "settings_save_msg") and self.settings_save_msg.winfo_exists():
            self.settings_save_msg.configure(text=msg, fg=C("green") if ok else C("red"))
            self.root.after(4200, lambda: (
                self.settings_save_msg.winfo_exists() and
                self.settings_save_msg.configure(text="修改后点击保存生效；Bark 密钥与自启开关即时生效", fg=C("text3"))))

    def _toggle_autostart(self, want: bool):
        want = bool(want)

        def _work():
            from app.paths import ensure_dirs
            paths = ensure_dirs(self.paths["home"])
            import sys
            pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
            if not os.path.exists(pythonw):
                pythonw = sys.executable
            return autostart.set_enabled(want, paths, pythonw)

        def _done(res, err):
            ok = (not err and bool(res and res[0]))
            if hasattr(self, "autostart_sw") and self.autostart_sw.winfo_exists():
                self.autostart_sw.set(want if ok else (not want), fire=False)
            if ok:
                self._settings_save_feedback(str(res[1]), True)
            else:
                self._settings_save_feedback(f"自启设置失败：{err or (res[1] if res else '未知错误')}", False)
        self._run_async(_work, _done)

    def _refresh_autostart_state(self):
        def _done(res, err):
            if hasattr(self, "autostart_sw") and self.autostart_sw.winfo_exists() and res is not None:
                self.autostart_sw.set(bool(res.get("enabled")), fire=False)
        self._run_async(lambda: autostart.status(), _done)

    def _import_config(self):
        p = filedialog.askopenfilename(parent=self.root, filetypes=[("JSON 配置", "*.json")])
        if not p:
            return
        ok, msg = self.cfg.import_from(p, self.secrets)
        self._settings_draft = dict(self.cfg.data)
        self.apply_theme(self.cfg.get("theme", "System"))
        self._settings_save_feedback(msg, ok)

    def _export_config_no_secret(self):
        p = filedialog.asksaveasfilename(parent=self.root, initialdir=self.paths["export_dir"],
                                         initialfile=f"bili_live_monitor_config_{time.strftime('%Y%m%d')}.json",
                                         defaultextension=".json", filetypes=[("JSON", "*.json")])
        if p:
            self.cfg.export_to(p, self.secrets, include_secrets=False)
            self._settings_save_feedback("已导出配置（不包含 Bark 密钥）", True)

    def _export_config_with_secret(self):
        def do_exp():
            p = filedialog.asksaveasfilename(parent=self.root, initialdir=self.paths["export_dir"],
                                             initialfile=f"bili_live_monitor_backup_{time.strftime('%Y%m%d')}.json",
                                             defaultextension=".json", filetypes=[("JSON", "*.json")])
            if p:
                self.cfg.export_to(p, self.secrets, include_secrets=True)
                self._settings_save_feedback("已导出完整备份（含密钥，请妥善保管）", True)
        m = self._confirm_modal("敏感信息提醒", "完整备份会包含 Bark 设备密钥明文，请勿发给他人或上传公共仓库。确定继续？", do_exp)
        # 将确认按钮文案保持「确定」即可（标题不含删除二字）
        return m

    # ---------------- 顶部与通用动作 ----------------
    def _check_now(self):
        self.engine.request_check_now()
        if hasattr(self, "ov_op_hint") and self.ov_op_hint.winfo_exists():
            self.ov_op_hint.configure(text="已请求立即检测（正在后台执行）…", fg=C("text3"))
        self.root.after(900, lambda: (not self._destroyed) and self.refresh_current_page(force=True))

    def _toggle_pause(self):
        self.engine.toggle_paused()
        self.refresh_current_page(force=True)

    def _open_config_dir(self):
        os.startfile(self.paths["home"])


class _MappedValue:
    """让 MenuSelect 在 _snapshot_settings_controls 中返回配置枚举值而非显示文案。"""
    def __init__(self, widget, rev: dict):
        self._w = widget
        self._rev = rev

    def winfo_exists(self):
        return self._w.winfo_exists()

    def get(self):
        val = self._w.get()
        return self._rev.get(val, val)


def icon_image_logo(bg_hex: str, fg_hex: str, px: int):
    """顶栏小应用图标：4x 超采样圆角实色底 + 4 根圆头声波柱 + 预乘 Alpha 抗锯齿缩小。"""
    k = 4
    px = max(16, int(px))
    S_ = px * k
    im = Image.new("RGBA", (S_, S_), (0, 0, 0, 0))
    d = ImageDraw.Draw(im, "RGBA")
    d.rounded_rectangle([0, 0, S_ - 1, S_ - 1], radius=int(S_ * 0.26), fill=bg_hex)
    bars = [(-0.24, 0.22), (-0.08, 0.50), (0.08, 0.34), (0.24, 0.16)]
    lw = max(2, int(S_ * 0.078))
    for bx, h in bars:
        x = S_ * (0.5 + bx)
        half = S_ * h * 0.5
        cy = S_ * 0.52
        d.rounded_rectangle([x - lw / 2.0, cy - half, x + lw / 2.0, cy + half], radius=lw / 2.0, fill=fg_hex)
    return uk._pil_downsample(im, (px, px))


def paths_home(paths: dict) -> str:
    return paths.get("home") or os.path.dirname(os.path.abspath(paths.get("db_path", ".")))
