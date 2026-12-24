"""B站直播监控助手 桌面管理界面（CustomTkinter + Pillow，原生轻量桌面 UI）。

视觉规范：参考 Fluent 2 的冷静中性表面阶梯、1px 细边框与克制的单一强调色，
结合现代效率工具的紧凑信息层级与清晰字阶；左侧导航栏 + 右侧内容区，
支持系统深/浅色主题与高 DPI。关闭窗口仅隐藏到托盘并停止一切周期刷新，
后台监控继续运行。
"""
import csv
import logging
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageTk

from . import autostart
from .db import fmt_ts, fmt_dur
from .icons import draw_tv_on_bg, ensure_app_icon
from .monitor import STATUS_TEXT
from .security import key_label
from .tray import format_duration

logger = logging.getLogger(__name__)

# ---------------- 设计令牌 ----------------
# Windows 11 自带清晰无衬线 UI 字体；中文与英数混排稳定，不依赖第三方字体文件
FONT = "Microsoft YaHei UI"


def F(size: int, bold: bool = False):
    return (FONT, size, "bold") if bold else (FONT, size)


T_PAGE = F(20, True)      # 页面标题
T_SUB = F(11)             # 页面副标题
T_METRIC = F(25, True)    # 指标数字
T_METRIC_SM = F(21, True)
T_SECTION = F(13, True)   # 分组标题
T_BODY = F(13)            # 主要正文
T_FORM = F(12)            # 表单标签
T_MUTED = F(11)           # 辅助说明
T_TINY = F(10)            # 徽标/脚注
T_TABLE_H = (FONT, 11, "bold")
T_TABLE = (FONT, 11)

# 颜色元组：(浅色, 深色) —— 表面阶梯：画布 → 侧栏/卡片 → 内嵌面板
C_BG = ("#f4f6f9", "#0f1116")
C_SIDEBAR = ("#ffffff", "#161920")
C_CARD = ("#ffffff", "#1b1f27")
C_CARD_ALT = ("#f7f8fb", "#222732")
C_INNER = ("#f8fafc", "#202531")
C_TEXT = ("#181c24", "#f2f4f8")
C_MUTED = ("#667085", "#98a2b3")
C_PRIMARY = ("#2563eb", "#4b8bff")
C_PRIMARY_HOVER = ("#1d4ed8", "#3b82f6")
C_NAV_ACTIVE_BG = ("#eaf1ff", "#1c2a42")
C_NAV_ACTIVE_TEXT = ("#1d4ed8", "#8ab6ff")
C_BORDER = ("#e4e7ec", "#2c3240")
C_BORDER_STRONG = ("#d0d5dd", "#3b4354")
C_SUCCESS = ("#16a34a", "#4ade80")
C_WARNING = ("#d97706", "#fbbf24")
C_DANGER = ("#dc2626", "#f87171")
C_WHITE = ("#ffffff", "#ffffff")

STATUS_PILL = {
    1: ("#dcfce7", "#14532d", "#16a34a", "#4ade80"),    # 直播中
    2: ("#fef3c7", "#78350f", "#92400e", "#fbbf24"),    # 轮播
    0: ("#eef1f5", "#475467", "#667085", "#98a2b3"),    # 未开播
    -1: ("#f3e8ff", "#581c87", "#7e22ce", "#d8b4fe"),   # 未知
    -2: ("#eef1f5", "#475467", "#667085", "#98a2b3"),   # 已暂停
}

LEVEL_LABELS = {
    "active": "active - 默认立即亮屏",
    "timeSensitive": "timeSensitive - 时效性通知",
    "passive": "passive - 静默入通知列表",
    "critical": "critical - 重要警告(破勿扰)",
}
LEVEL_REV = {v: k for k, v in LEVEL_LABELS.items()}
THEME_LABELS = {"System": "跟随系统", "Light": "浅色", "Dark": "深色"}
THEME_REV = {v: k for k, v in THEME_LABELS.items()}
GROUP_MODE_LABELS = {"app": "按直播监控项目分组", "anchor": "按主播分组"}
GROUP_MODE_REV = {v: k for k, v in GROUP_MODE_LABELS.items()}

COMMON_SOUNDS = [
    "默认铃声(留空)", "minuet", "alarm", "bell", "birdsong", "bloom", "calypso", "chime", "choo",
    "descent", "electronic", "fanfare", "glass", "gotosleep", "horn", "ladder", "mailsent",
    "multiwayinvitation", "newmail", "newsflash", "noir", "paymentsuccess", "shake",
    "sherwoodforest", "silence", "spell", "suspense", "telegraph", "tiptoes", "typewriters", "update",
]

PAGE_SUBTITLES = {
    "监控概览": "运行状态、最近检测与常用操作",
    "主播管理": "添加主播、单独开关监控与开播提醒",
    "直播历史": "仅记录程序实际监测到的场次，接口时间与检测时间分开展示",
    "推送记录": "查看通知送达结果，失败条目可手动重发",
    "程序设置": "Bark 推送、通知样式、检测行为与系统维护",
}

PAGES = [
    ("监控概览", "overview"),
    ("主播管理", "anchors"),
    ("直播历史", "history"),
    ("推送记录", "pushes"),
    ("程序设置", "settings"),
]
PAGE_ICONS = dict(PAGES)


def enable_high_dpi():
    import ctypes
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass


def _nav_icon_pil(kind: str, color: str) -> Image.Image:
    """用 Pillow 绘制 20px 线性导航图标（4x 超采样保证细线清晰）。"""
    S = 96
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    w = 7
    if kind == "overview":
        d.rounded_rectangle((14, 14, 82, 82), radius=14, outline=color, width=w)
        d.line((28, 62, 42, 48, 56, 54, 70, 32), fill=color, width=w, joint="curve")
        d.ellipse((63, 25, 75, 37), fill=color)
    elif kind == "anchors":
        d.ellipse((34, 20, 62, 48), outline=color, width=w)
        d.arc((18, 48, 78, 100), start=180, end=360, fill=color, width=w)
    elif kind == "history":
        d.ellipse((14, 14, 82, 82), outline=color, width=w)
        d.line((48, 28, 48, 50, 64, 58), fill=color, width=w, joint="curve")
    elif kind == "pushes":
        d.arc((24, 18, 72, 70), start=180, end=360, fill=color, width=w)
        d.line((24, 48, 24, 68, 72, 68, 72, 48), fill=color, width=w, joint="curve")
        d.arc((38, 60, 58, 80), start=0, end=180, fill=color, width=w)
        d.ellipse((44, 74, 52, 82), fill=color)
    elif kind == "settings":
        for y, x in ((28, 34), (48, 60), (68, 38)):
            d.line((16, y, 80, y), fill=color, width=w)
            d.ellipse((x - 10, y - 10, x + 10, y + 10), fill=color)
    return im.resize((20, 20), Image.LANCZOS)


class _SegmentedControl:
    """自绘分段筛选器：解决 CTkSegmentedButton 默认浅色文字在白底上难读的问题。"""
    def __init__(self, parent, values, default: str, command, text_color, height: int = 34):
        self.values = list(values)
        self.command = command
        self._default_text = text_color
        self._value = ""
        self.frame = ctk.CTkFrame(parent, fg_color=C_CARD, corner_radius=8,
                                  border_width=1, border_color=C_BORDER_STRONG, height=height)
        self.buttons = {}
        for v in self.values:
            b = ctk.CTkButton(
                self.frame, text=v, width=0, height=height - 4, corner_radius=6,
                font=T_FORM, fg_color="transparent", text_color=text_color,
                hover_color=C_CARD_ALT, border_width=0,
                command=lambda vv=v: self.set(vv, fire=True),
            )
            b.pack(side="left", padx=2, pady=2)
            self.buttons[v] = b
        self.set(default)

    def pack(self, **kw):
        self.frame.pack(**kw)

    def grid(self, **kw):
        self.frame.grid(**kw)

    def get(self):
        return self._value

    def set(self, value, fire: bool = False):
        if value not in self.buttons:
            return
        self._value = value
        for v, b in self.buttons.items():
            if v == value:
                b.configure(fg_color=C_PRIMARY, text_color=C_WHITE, hover_color=C_PRIMARY_HOVER)
            else:
                b.configure(fg_color="transparent", text_color=self._default_text, hover_color=C_CARD_ALT)
        if fire and self.command:
            self.command(value)


class _Tooltip:
    """轻量悬停提示，用于展示被省略的长标题或字段说明。"""
    def __init__(self, widget, text: str, delay: int = 450):
        self.widget = widget
        self.text = text
        self.delay = delay
        self.tip = None
        self._after = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _event=None):
        self._hide()
        self._after = self.widget.after(self.delay, self._show)

    def _show(self):
        if not self.text or not self.widget.winfo_exists():
            return
        try:
            self.tip = tk.Toplevel(self.widget)
            self.tip.wm_overrideredirect(True)
            self.tip.wm_attributes("-topmost", True)
            x = self.widget.winfo_rootx() + 8
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
            self.tip.wm_geometry(f"+{max(0, x)}+{max(0, y)}")
            tk.Label(
                self.tip, text=self.text, font=F(11), justify="left",
                background="#232936", foreground="#f2f4f8",
                borderwidth=0, padx=10, pady=7,
            ).pack()
        except Exception:
            self.tip = None

    def _hide(self, _event=None):
        if self._after:
            try:
                self.widget.after_cancel(self._after)
            except Exception:
                pass
            self._after = None
        if self.tip:
            try:
                self.tip.destroy()
            except Exception:
                pass
            self.tip = None


class MonitorGUI:
    def __init__(self, engine, db, cfg, secret_store, paths: dict, actions: dict, start_visible: bool = True):
        enable_high_dpi()
        ctk.set_appearance_mode(cfg.get("theme", "System"))
        ctk.set_default_color_theme("blue")

        self.engine = engine
        self.db = db
        self.cfg = cfg
        self.secrets = secret_store
        self.paths = paths
        self.actions = actions

        self.root = ctk.CTk()
        self.root.withdraw()  # 立即隐藏，后台模式启动绝不闪现任何窗口
        self.root.title("B站直播监控助手 · Bili Live Monitor")
        self.root.geometry("1180x800")
        self.root.minsize(1040, 700)
        self.root.configure(fg_color=C_BG)
        self.root.protocol("WM_DELETE_WINDOW", self.hide_window)
        try:
            self.root.iconbitmap(paths.get("icon_path"))
        except Exception:
            pass

        self._visible = False
        self._refresh_job = None
        self._ui_queue: "queue.Queue" = queue.Queue()
        self._current_page = "概览"
        self._avatar_ctk_cache = {}     # key -> CTkImage
        self._avatar_pil_cache = {}     # key -> PIL.Image
        self._last_anchor_sig = None
        self._last_history_sig = None
        self._last_push_sig = None
        self._test_watch = {}           # nid -> deadline
        self._history_filter_map = {}

        self._init_style()
        self._build_layout()
        self._show_page("监控概览")

        self.root.after(150, self._process_ui_queue)
        if start_visible:
            self._show_impl()

    # ---------------- 主题与样式 ----------------
    def _is_dark(self) -> bool:
        try:
            return ctk.get_appearance_mode().lower() == "dark"
        except Exception:
            return False

    def _hex(self, pair):
        return pair[1] if self._is_dark() else pair[0]

    def _init_style(self):
        style = ttk.Style(self.root)
        try:
            style.theme_use("default")
        except Exception:
            pass
        dark = self._is_dark()
        bg = self._hex(C_CARD)
        alt = self._hex(C_CARD_ALT)
        border = self._hex(C_BORDER)
        fg = self._hex(C_TEXT)
        muted = self._hex(C_MUTED)
        sel_bg = "#1c2a42" if dark else "#eaf1ff"
        style.configure(
            "Treeview", background=bg, foreground=fg, fieldbackground=bg,
            rowheight=36, borderwidth=0, relief="flat", font=T_TABLE,
        )
        style.configure(
            "Treeview.Heading", background=self._hex(C_INNER), foreground=muted,
            relief="flat", borderwidth=0, font=T_TABLE_H, padding=(10, 9),
        )
        style.map("Treeview", background=[("selected", sel_bg)], foreground=[("selected", fg)])
        style.map("Treeview.Heading", background=[("active", alt)])
        # 斑马纹与状态标签
        for tree in (getattr(self, "hist_tree", None), getattr(self, "push_tree", None)):
            if tree is not None:
                tree.tag_configure("odd", background=alt)
                tree.tag_configure("failed", foreground=self._hex(C_DANGER))
                tree.tag_configure("success", foreground=self._hex(C_SUCCESS))
                tree.tag_configure("live", foreground=self._hex(C_DANGER))
        try:
            self.root.configure(fg_color=self._hex(C_BG))
        except Exception:
            pass

    def apply_theme(self, mode: str):
        ctk.set_appearance_mode(mode)
        self.cfg.save({"theme": mode})
        self.root.after(150, self._on_theme_applied)

    def _on_theme_applied(self):
        self._init_style()
        self._refresh_nav_icons()
        for seg in (getattr(self, "anchor_filter", None), getattr(self, "theme_seg", None)):
            if seg is not None:
                seg._default_text = self._hex(C_TEXT)
                seg.set(seg.get())
        self._last_anchor_sig = None
        self._last_history_sig = None
        self._last_push_sig = None
        self.refresh_current_page(force=True)

    # ---------------- 框架布局 ----------------
    def _build_layout(self):
        self.root.grid_columnconfigure(1, weight=1)
        self.root.grid_rowconfigure(0, weight=1)

        # 左侧导航栏（冷静白/深灰表面 + 1px 分隔线）
        self.sidebar = ctk.CTkFrame(self.root, fg_color=C_SIDEBAR, corner_radius=0, width=212)
        self.sidebar.grid(row=0, column=0, sticky="nsw")
        self.sidebar.grid_propagate(False)
        self.sidebar.grid_rowconfigure(2, weight=1)
        self.sidebar.grid_columnconfigure(0, weight=1)
        ctk.CTkFrame(self.sidebar, fg_color=C_BORDER, corner_radius=0, width=1).grid(
            row=0, column=1, rowspan=4, sticky="nse"
        )

        brand = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        brand.grid(row=0, column=0, sticky="ew", padx=16, pady=(22, 16))
        logo_pil = draw_tv_on_bg((37, 99, 235, 255), (255, 255, 255, 255), 96).resize((34, 34), Image.LANCZOS)
        self._brand_logo = ctk.CTkImage(light_image=logo_pil, dark_image=logo_pil, size=(34, 34))
        ctk.CTkLabel(brand, image=self._brand_logo, text="").pack(side="left")
        btxt = ctk.CTkFrame(brand, fg_color="transparent")
        btxt.pack(side="left", padx=(10, 0))
        ctk.CTkLabel(btxt, text="B站直播监控", font=F(14, True), text_color=C_TEXT).pack(anchor="w")
        ctk.CTkLabel(btxt, text="Bili Live Monitor", font=T_TINY, text_color=C_MUTED).pack(anchor="w", pady=(1, 0))
        self._divider(self.sidebar).grid(row=1, column=0, sticky="ew", padx=16)

        # 导航区
        nav = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        nav.grid(row=2, column=0, sticky="new", padx=10, pady=(12, 8))
        nav.grid_columnconfigure(0, weight=1)
        self.nav_buttons = {}
        self._nav_icons = {}
        for label, kind in PAGES:
            normal = ctk.CTkImage(
                light_image=_nav_icon_pil(kind, self._hex(C_MUTED)),
                dark_image=_nav_icon_pil(kind, self._hex(C_MUTED)), size=(20, 20),
            )
            active = ctk.CTkImage(
                light_image=_nav_icon_pil(kind, self._hex(C_NAV_ACTIVE_TEXT)),
                dark_image=_nav_icon_pil(kind, self._hex(C_NAV_ACTIVE_TEXT)), size=(20, 20),
            )
            self._nav_icons[label] = (normal, active)
            b = ctk.CTkButton(
                nav, text=label, image=normal, compound="left", anchor="w",
                height=38, corner_radius=8, font=T_FORM,
                fg_color="transparent", text_color=C_TEXT, hover_color=C_CARD_ALT,
                command=lambda k=label: self._show_page(k),
            )
            b.pack(fill="x", padx=0, pady=2)
            self.nav_buttons[label] = b

        # 底部状态卡与配置入口
        bottom = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        bottom.grid(row=3, column=0, sticky="sew", padx=12, pady=14)
        self.side_status_card = ctk.CTkFrame(bottom, fg_color=C_INNER, corner_radius=10,
                                             border_width=1, border_color=C_BORDER)
        self.side_status_card.pack(fill="x", pady=(0, 8))
        self.side_status_label = ctk.CTkLabel(self.side_status_card, text="● 监控正常", font=F(12, True),
                                              text_color=C_SUCCESS, anchor="w")
        self.side_status_label.pack(anchor="w", padx=12, pady=(10, 3))
        self.side_status_sub = ctk.CTkLabel(self.side_status_card, text="", font=T_TINY,
                                            text_color=C_MUTED, anchor="w", justify="left")
        self.side_status_sub.pack(anchor="w", padx=12, pady=(0, 10))
        ctk.CTkButton(bottom, text="打开配置文件夹", height=30, font=T_TINY, fg_color="transparent",
                      text_color=C_MUTED, hover_color=C_CARD_ALT, border_width=1, border_color=C_BORDER,
                      command=self._open_config_dir).pack(fill="x")

        # 右侧主区域：固定顶栏 + 内容区
        right = ctk.CTkFrame(self.root, fg_color=C_BG, corner_radius=0)
        right.grid(row=0, column=1, sticky="nsew")
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(1, weight=1)

        self.topbar = ctk.CTkFrame(right, fg_color=C_BG, corner_radius=0, height=76)
        self.topbar.grid(row=0, column=0, sticky="ew")
        self.topbar.grid_columnconfigure(0, weight=1)
        head = ctk.CTkFrame(self.topbar, fg_color="transparent")
        head.grid(row=0, column=0, sticky="w", padx=28, pady=(16, 14))
        self.page_title_lbl = ctk.CTkLabel(head, text="监控概览", font=T_PAGE, text_color=C_TEXT, anchor="w")
        self.page_title_lbl.pack(anchor="w")
        self.top_hint_lbl = ctk.CTkLabel(head, text="", font=T_SUB, text_color=C_MUTED, anchor="w")
        self.top_hint_lbl.pack(anchor="w", pady=(3, 0))

        top_actions = ctk.CTkFrame(self.topbar, fg_color="transparent")
        top_actions.grid(row=0, column=1, sticky="e", padx=28)
        self.top_pause_btn = ctk.CTkButton(top_actions, text="暂停监控", width=96, height=34,
                                           font=T_FORM, fg_color=C_CARD, text_color=C_TEXT,
                                           hover_color=C_CARD_ALT, border_width=1, border_color=C_BORDER_STRONG,
                                           corner_radius=8, command=self._toggle_pause)
        self.top_pause_btn.pack(side="left", padx=(0, 10))
        ctk.CTkButton(top_actions, text="立即检测", width=96, height=34, font=F(12, True),
                      fg_color=C_PRIMARY, hover_color=C_PRIMARY_HOVER, text_color=C_WHITE,
                      corner_radius=8, command=self._check_now).pack(side="left")
        self._divider(right).grid(row=0, column=0, sticky="sew")

        self.container = ctk.CTkFrame(right, fg_color="transparent", corner_radius=0)
        self.container.grid(row=1, column=0, sticky="nsew", padx=28, pady=(18, 20))
        self.container.grid_columnconfigure(0, weight=1)
        self.container.grid_rowconfigure(0, weight=1)

        self.pages = {}
        self.pages["监控概览"] = self._build_overview_page()
        self.pages["主播管理"] = self._build_anchors_page()
        self.pages["直播历史"] = self._build_history_page()
        self.pages["推送记录"] = self._build_pushes_page()
        self.pages["程序设置"] = self._build_settings_page()

    # ---------------- 通用小部件 ----------------
    def _divider(self, parent):
        return ctk.CTkFrame(parent, fg_color=C_BORDER, corner_radius=0, height=1)

    def _card(self, parent, **pack_kw):
        f = ctk.CTkFrame(parent, fg_color=C_CARD, corner_radius=12, border_width=1, border_color=C_BORDER)
        if pack_kw:
            f.pack(**pack_kw)
        return f

    def _section_card(self, parent, title: str, desc: str = ""):
        """带标题与说明的标准分组卡片。"""
        c = self._card(parent)
        c.grid_columnconfigure(0, weight=1)
        head = ctk.CTkFrame(c, fg_color="transparent")
        head.pack(fill="x", padx=20, pady=(16, 12))
        ctk.CTkLabel(head, text=title, font=T_SECTION, text_color=C_TEXT, anchor="w").pack(anchor="w")
        if desc:
            ctk.CTkLabel(head, text=desc, font=T_MUTED, text_color=C_MUTED, anchor="w").pack(anchor="w", pady=(3, 0))
        self._divider(c).pack(fill="x", padx=20)
        return c

    def _setting_row(self, parent, title: str, desc: str, control_fn, last: bool = False):
        """Fluent 2 风格设置行：左侧标题+说明，右侧控件。"""
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=20)
        left = ctk.CTkFrame(row, fg_color="transparent")
        left.pack(side="left", fill="both", expand=True, pady=12)
        ctk.CTkLabel(left, text=title, font=T_FORM, text_color=C_TEXT, anchor="w").pack(anchor="w")
        if desc:
            ctk.CTkLabel(left, text=desc, font=T_MUTED, text_color=C_MUTED, anchor="w",
                         wraplength=460, justify="left").pack(anchor="w", pady=(2, 0))
        right = ctk.CTkFrame(row, fg_color="transparent")
        right.pack(side="right", padx=(16, 0))
        control_fn(right)
        if not last:
            self._divider(parent).pack(fill="x", padx=20)

    def _btn(self, parent, text, cmd, primary=False, width=None, height=34, secondary=False):
        if primary:
            fg, hover, tc = C_PRIMARY, C_PRIMARY_HOVER, C_WHITE
        elif secondary:
            fg, hover, tc = C_CARD, C_CARD_ALT, C_TEXT
        else:
            fg, hover, tc = C_CARD_ALT, C_BORDER, C_TEXT
        return ctk.CTkButton(
            parent, text=text, command=cmd, width=width or 0, height=height, corner_radius=8,
            font=F(12, primary), fg_color=fg, hover_color=hover, text_color=tc,
            border_width=1 if secondary else 0, border_color=C_BORDER_STRONG if secondary else fg,
        )

    def _empty_state(self, parent, title: str, subtitle: str):
        holder = ctk.CTkFrame(parent, fg_color="transparent")
        ctk.CTkLabel(holder, text=title, font=F(14, True), text_color=C_TEXT).pack()
        ctk.CTkLabel(holder, text=subtitle, font=T_MUTED, text_color=C_MUTED,
                     justify="center").pack(pady=(6, 0))
        return holder

    def _fit_tree_columns(self, tree, minimums, weights):
        """按当前可用宽度动态分配列宽；仅在目标宽度变化时更新，避免 Configure 反馈循环。"""
        state = {"last": None}

        def _layout(_event=None):
            avail = tree.winfo_width() - 22
            if avail < 480:
                return
            n = len(minimums)
            base = sum(minimums)
            if avail <= base:
                widths = list(minimums)
            else:
                extra = avail - base
                ws = sum(weights)
                widths = [minimums[i] + int(extra * weights[i] / ws) for i in range(n)]
            if widths == state["last"]:
                return
            state["last"] = widths
            for col, w in zip(tree["columns"], widths):
                tree.column(col, width=w, stretch=False)
        tree.bind("<Configure>", _layout)
        tree.after(80, _layout)

    def _run_async(self, fn, on_done=None):
        def _wrap():
            try:
                res = fn()
                self._ui_queue.put(("done", on_done, res, None))
            except Exception as e:
                logger.exception("后台任务异常: %s", e)
                self._ui_queue.put(("done", on_done, None, str(e)))
        threading.Thread(target=_wrap, daemon=True).start()

    def post_ui(self, fn):
        """供 IPC/托盘/后台线程安全投递 UI 操作到主线程执行（避免跨线程 root.after 偶发丢事件）。"""
        self._ui_queue.put(("fn", fn))

    def _process_ui_queue(self):
        try:
            while True:
                item = self._ui_queue.get_nowait()
                if item[0] == "fn":
                    try:
                        item[1]()
                    except Exception as e:
                        logger.exception("UI 队列任务异常: %s", e)
                elif item[0] == "done":
                    _, cb, res, err = item
                    if cb:
                        try:
                            cb(res, err)
                        except Exception as e:
                            logger.exception("UI 回调异常: %s", e)
        except queue.Empty:
            pass
        try:
            self.root.after(150, self._process_ui_queue)
        except Exception:
            pass

    # ---------------- 页面切换与显隐 ----------------
    def _refresh_nav_icons(self):
        for label, btn in self.nav_buttons.items():
            pair = self._nav_icons.get(label)
            if not pair:
                continue
            kind = PAGE_ICONS.get(label, "overview")
            normal, active = pair
            muted_icon = _nav_icon_pil(kind, self._hex(C_MUTED))
            active_icon = _nav_icon_pil(kind, self._hex(C_NAV_ACTIVE_TEXT))
            normal.configure(light_image=muted_icon, dark_image=muted_icon)
            active.configure(light_image=active_icon, dark_image=active_icon)
            btn.configure(image=active if label == self._current_page else normal)

    def _show_page(self, key: str):
        self._current_page = key
        for k, f in self.pages.items():
            if k == key:
                f.grid(row=0, column=0, sticky="nsew")
            else:
                f.grid_forget()
        for k, b in self.nav_buttons.items():
            pair = self._nav_icons.get(k)
            if k == key:
                b.configure(fg_color=C_NAV_ACTIVE_BG, text_color=C_NAV_ACTIVE_TEXT,
                            hover_color=C_NAV_ACTIVE_BG, image=pair[1] if pair else None)
            else:
                b.configure(fg_color="transparent", text_color=self._hex(C_TEXT),
                            hover_color=self._hex(C_CARD_ALT), image=pair[0] if pair else None)
        self.page_title_lbl.configure(text=key)
        self.top_hint_lbl.configure(text=PAGE_SUBTITLES.get(key, ""))
        self.refresh_current_page(force=True)

    def show_window(self):
        self.post_ui(self._show_impl)

    def _show_impl(self):
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.attributes("-topmost", True)
            self.root.after(200, lambda: self.root.attributes("-topmost", False))
            self.root.focus_force()
            if not self._visible:
                self._visible = True
                self.refresh_current_page(force=True)
                self._schedule_refresh()
        except Exception as e:
            logger.warning("唤醒窗口异常: %s", e)

    def hide_window(self):
        self.post_ui(self._hide_impl)

    def _hide_impl(self):
        self._visible = False
        if self._refresh_job is not None:
            try:
                self.root.after_cancel(self._refresh_job)
            except Exception:
                pass
            self._refresh_job = None
        try:
            self.root.withdraw()
        except Exception:
            pass

    def is_visible(self) -> bool:
        return bool(self._visible)

    def destroy(self):
        try:
            if self._refresh_job is not None:
                self.root.after_cancel(self._refresh_job)
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass

    def mainloop(self):
        self.root.mainloop()

    def _schedule_refresh(self):
        if not self._visible:
            return
        self._refresh_job = self.root.after(1000, self._tick_refresh)

    def _tick_refresh(self):
        self._refresh_job = None
        if not self._visible:
            return
        try:
            self.refresh_current_page(force=False)
        except Exception as e:
            logger.debug("界面刷新异常: %s", e)
        self._schedule_refresh()

    # ---------------- 各页面刷新入口 ----------------
    def refresh_current_page(self, force: bool = False):
        if self._current_page == "监控概览":
            self._refresh_overview(force)
        elif self._current_page == "主播管理":
            self._refresh_anchors(force)
        elif self._current_page == "直播历史":
            self._refresh_history(force)
        elif self._current_page == "推送记录":
            self._refresh_pushes(force)
        elif self._current_page == "程序设置":
            self._refresh_settings_meta(force)
        self._refresh_sidebar()

    def _refresh_sidebar(self):
        ov = self.engine.get_overview()
        colors = {"ok": "#16a34a", "warning": "#d97706", "critical": "#dc2626", "paused": "#667085"}
        c = colors.get(ov["health"], "#16a34a")
        self.side_status_label.configure(text=f"● {ov['health_label']}", text_color=c)
        last_ok = ov.get("last_success_check") or 0
        self.side_status_sub.configure(
            text=f"监控 {ov['anchor_count']} · 在播 {ov['live_count']}\n最近检测 {time.strftime('%H:%M:%S', time.localtime(last_ok)) if last_ok else '-'}"
        )
        self.top_pause_btn.configure(text="恢复监控" if ov["paused"] else "暂停监控")

    # ---------------- 1. 监控概览 ----------------
    def _build_overview_page(self):
        f = ctk.CTkScrollableFrame(self.container, fg_color="transparent", corner_radius=0,
                                   scrollbar_button_color=C_BORDER, scrollbar_button_hover_color=C_BORDER_STRONG)
        f.grid_columnconfigure((0, 1, 2, 3), weight=1, uniform="kpi")

        self.ov_cards = {}
        specs = [
            ("status", "运行状态", "正常"),
            ("anchors", "监控主播", "0 位"),
            ("live", "正在直播", "0 位"),
            ("uptime", "连续运行时间", "-"),
        ]
        for i, (key, title, val) in enumerate(specs):
            card = self._card(f)
            card.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 8, 0 if i == 3 else 8), pady=(0, 14))
            card.grid_columnconfigure(0, weight=1)
            ctk.CTkLabel(card, text=title, font=T_MUTED, text_color=C_MUTED, anchor="w").grid(
                row=0, column=0, sticky="w", padx=18, pady=(16, 8)
            )
            lbl = ctk.CTkLabel(card, text=val, font=T_METRIC, text_color=C_TEXT, anchor="w")
            lbl.grid(row=1, column=0, sticky="w", padx=18)
            sub = ctk.CTkLabel(card, text="", font=T_MUTED, text_color=C_MUTED, anchor="w", wraplength=190, justify="left")
            sub.grid(row=2, column=0, sticky="w", padx=18, pady=(6, 16))
            self.ov_cards[key] = (lbl, sub)

        # 两栏：左状态明细、右快捷操作（消除原先大片空白）
        lower = ctk.CTkFrame(f, fg_color="transparent")
        lower.grid(row=1, column=0, columnspan=4, sticky="ew", pady=(0, 12))
        lower.grid_rowconfigure(0, weight=1)
        lower.grid_columnconfigure(0, weight=3, uniform="lower")
        lower.grid_columnconfigure(1, weight=2, uniform="lower")

        detail = self._section_card(lower, "运行状态明细", "检测与推送的最新观测结果")
        detail.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        rows = [
            ("last_check", "最近成功检测", "最近一次完整查询成功的时间"),
            ("next_check", "下次计划检测", "按当前检测间隔自动执行"),
            ("api_health", "B 站接口状态", "公开直播状态接口的响应情况"),
            ("bark_result", "Bark 最近推送", "最近一次推送到 iPhone 的结果"),
        ]
        self.ov_fields = {}
        for idx, (k, label, desc) in enumerate(rows):
            row = ctk.CTkFrame(detail, fg_color="transparent")
            row.pack(fill="x", padx=20, pady=0)
            left = ctk.CTkFrame(row, fg_color="transparent")
            left.pack(side="left", pady=10)
            ctk.CTkLabel(left, text=label, font=T_FORM, text_color=C_TEXT, anchor="w").pack(anchor="w")
            ctk.CTkLabel(left, text=desc, font=T_TINY, text_color=C_MUTED, anchor="w").pack(anchor="w", pady=(1, 0))
            v = ctk.CTkLabel(row, text="-", font=T_FORM, text_color=C_TEXT, anchor="e", wraplength=340, justify="right")
            v.pack(side="right", padx=(12, 0))
            self.ov_fields[k] = v
            if idx != len(rows) - 1:
                self._divider(detail).pack(fill="x", padx=20)

        ops = self._section_card(lower, "快捷操作", "常用操作无需离开本页")
        ops.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        op_defs = [
            ("立即检测一次", "马上查询所有主播当前状态", self._check_now, True),
            ("发送 Bark 测试通知", "验证 iPhone 能否收到推送", self._send_test_bark, False),
            ("打开运行日志", "查看按天轮转的详细日志", self.actions["open_logs"], False),
        ]
        for i, (title, desc, cmd, primary) in enumerate(op_defs):
            row = ctk.CTkFrame(ops, fg_color="transparent")
            row.pack(fill="x", padx=20, pady=10)
            ctk.CTkLabel(row, text=title, font=T_FORM, text_color=C_TEXT, anchor="w").pack(anchor="w")
            ctk.CTkLabel(row, text=desc, font=T_TINY, text_color=C_MUTED, anchor="w").pack(anchor="w", pady=(1, 0))
            self._btn(row, "执行" if primary else "打开", cmd, primary=primary,
                      secondary=not primary, width=76, height=30).pack(side="right")
            if i != len(op_defs) - 1:
                self._divider(ops).pack(fill="x", padx=20)
        self.ov_op_hint = ctk.CTkLabel(ops, text="", font=T_MUTED, text_color=C_MUTED,
                                       anchor="w", wraplength=340, justify="left")
        self.ov_op_hint.pack(anchor="w", padx=20, pady=(0, 14))

        self.ov_warn_card = ctk.CTkFrame(f, fg_color=("#fff8eb", "#3a2b12"), corner_radius=10,
                                         border_width=1, border_color=("#f5d9a8", "#6b4f1d"))
        self.ov_warn_label = ctk.CTkLabel(self.ov_warn_card, text="", font=T_FORM,
                                          text_color=("#92400e", "#fbbf24"), wraplength=980, justify="left")
        self.ov_warn_label.pack(anchor="w", padx=16, pady=12)
        return f

    def _refresh_overview(self, force: bool):
        ov = self.engine.get_overview()
        hcolor = {"ok": "#16a34a", "warning": "#d97706", "critical": "#dc2626", "paused": "#667085"}.get(ov["health"], "#16a34a")
        l, sub = self.ov_cards["status"]
        l.configure(text=ov["health_label"], text_color=hcolor,
                    font=F(19 if len(ov["health_label"]) > 5 else 23, True))
        sub.configure(text="已暂停自动轮询" if ov["paused"] else f"检测间隔 {ov['interval_sec']} 秒")

        l, sub = self.ov_cards["anchors"]
        l.configure(text=f"{ov['anchor_count']} 位")
        sub.configure(text=f"启用监控（列表共 {ov['total_anchor_count']} 位）")

        l, sub = self.ov_cards["live"]
        l.configure(text=f"{ov['live_count']} 位", text_color="#e11d48" if ov["live_count"] else self._hex(C_TEXT))
        names = "、".join(ov.get("live_names") or [])
        sub.configure(text=(names[:18] + "…") if len(names) > 18 else (names or f"轮播 {ov['round_count']} 位（不计入正式直播）"))

        l, sub = self.ov_cards["uptime"]
        l.configure(text=format_duration(ov["uptime_sec"]), font=T_METRIC_SM)
        sub.configure(text="自程序本次启动起连续运行")

        self.ov_fields["last_check"].configure(
            text=fmt_ts(ov["last_success_check"]) if ov["last_success_check"] else "尚未成功检测"
        )
        next_in = max(0, int(ov["next_check_ts"] - time.time()))
        self.ov_fields["next_check"].configure(
            text=f"{fmt_ts(ov['next_check_ts']) if ov['next_check_ts'] > time.time() else '即将检测'} · 约 {next_in} 秒后"
        )
        lat = ov.get("api_latency_ms") or 0
        self.ov_fields["api_health"].configure(
            text=f"{ov['api_health']}" + (f" · {lat} ms" if ov["api_health"] == "正常" and lat else ""),
            text_color=self._hex(C_MUTED) if ov["api_health"] in ("正常", "已暂停检测") else self._hex(C_WARNING),
        )
        lb = ov.get("last_bark") or {}
        btxt = (time.strftime("%H:%M:%S", time.localtime(lb["ts"])) + " · " + lb.get("text", "")) if lb else "暂无推送记录"
        self.ov_fields["bark_result"].configure(text=btxt)

        warns = []
        if ov.get("config_warning"):
            warns.append(ov["config_warning"])
        if not ov.get("bark_configured"):
            warns.append("尚未配置 Bark 设备密钥：请到「程序设置」添加密钥，否则无法向 iPhone 发送开播推送。")
        if ov.get("failed_push_count"):
            warns.append(f"有 {ov['failed_push_count']} 条推送记录处于失败/部分失败状态，可在「推送记录」查看并重发。")
        if warns:
            self.ov_warn_label.configure(text="\n".join("• " + w for w in warns))
            self.ov_warn_card.grid(row=2, column=0, columnspan=4, sticky="ew", pady=(12, 0))
        else:
            self.ov_warn_card.grid_forget()

    # ---------------- 2. 主播管理 ----------------
    def _build_anchors_page(self):
        f = ctk.CTkFrame(self.container, fg_color="transparent")
        f.grid_rowconfigure(2, weight=1)
        f.grid_columnconfigure(0, weight=1)

        add_card = self._section_card(f, "添加主播", "支持 UID、直播间号、个人空间链接或直播间链接，自动获取昵称与头像")
        add_card.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        row = ctk.CTkFrame(add_card, fg_color="transparent")
        row.pack(fill="x", padx=20, pady=(14, 4))
        self.add_entry = ctk.CTkEntry(
            row, placeholder_text="粘贴 UID、直播间号或 B 站链接，例如 123456 / https://live.bilibili.com/123456",
            font=T_FORM, height=38, corner_radius=8, border_width=1, border_color=C_BORDER_STRONG,
        )
        self.add_entry.pack(side="left", fill="x", expand=True, padx=(0, 10))
        self.add_entry.bind("<Return>", lambda e: self._add_anchor())
        self.add_btn = self._btn(row, "添加主播", self._add_anchor, primary=True, width=104, height=38)
        self.add_btn.pack(side="left")
        self.add_hint = ctk.CTkLabel(add_card, text="", font=T_MUTED, text_color=C_MUTED, anchor="w")
        self.add_hint.pack(anchor="w", padx=20, pady=(0, 14))

        toolbar = ctk.CTkFrame(f, fg_color="transparent")
        toolbar.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        self.anchor_search = ctk.CTkEntry(
            toolbar, placeholder_text="搜索昵称 / 直播标题 / UID", width=250, height=34,
            font=T_FORM, corner_radius=8, border_width=1, border_color=C_BORDER_STRONG,
        )
        self.anchor_search.pack(side="left", padx=(0, 12))
        self.anchor_search.bind("<KeyRelease>", lambda e: self._refresh_anchors(True))
        self.anchor_filter = _SegmentedControl(
            toolbar, ["全部", "直播中", "轮播", "未开播", "已暂停"], "全部",
            lambda v: self._refresh_anchors(True), self._hex(C_TEXT), height=34,
        )
        self.anchor_filter.pack(side="left")

        self.anchor_scroll = ctk.CTkScrollableFrame(
            f, fg_color="transparent", corner_radius=0,
            scrollbar_button_color=C_BORDER, scrollbar_button_hover_color=C_BORDER_STRONG,
        )
        self.anchor_scroll.grid(row=2, column=0, sticky="nsew")
        self.anchor_scroll.grid_columnconfigure(0, weight=1)
        self._avatar_jobs_inflight = set()
        return f

    def _get_avatar_ctk(self, uid: int, name: str, face: str):
        key = f"{uid}_{face[-12:] if face else 'default'}"
        if key in self._avatar_ctk_cache:
            return self._avatar_ctk_cache[key]
        local = self._find_cached_avatar(uid, face)
        if not local and face and key not in self._avatar_jobs_inflight:
            self._avatar_jobs_inflight.add(key)
            avatar_dir = self.paths["avatar_dir"]
            def _dl():
                try:
                    self.engine.bili.cache_avatar(face, avatar_dir, uid)
                finally:
                    self._avatar_jobs_inflight.discard(key)
                    self._avatar_ctk_cache.pop(key, None)
                    self._ui_queue.put(("done", lambda r, e: self._refresh_anchors(True) if self._visible else None, None, None))
            threading.Thread(target=_dl, daemon=True).start()
        if local and os.path.exists(local):
            try:
                im = Image.open(local).convert("RGB").resize((44, 44), Image.LANCZOS)
            except Exception:
                im = self._placeholder_avatar(uid)
        else:
            im = self._placeholder_avatar(uid)
        im = self._round_image(im, 44)
        ctkim = ctk.CTkImage(light_image=im, dark_image=im, size=(44, 44))
        self._avatar_ctk_cache[key] = ctkim
        return ctkim

    def _find_cached_avatar(self, uid: int, face: str) -> str:
        import glob, hashlib
        if face:
            h = hashlib.md5(face.encode("utf-8")).hexdigest()[:10]
            p = os.path.join(self.paths["avatar_dir"], f"{uid}_{h}.jpg")
            if os.path.exists(p):
                return p
        files = sorted(glob.glob(os.path.join(self.paths["avatar_dir"], f"{uid}_*.jpg")), key=os.path.getmtime, reverse=True)
        return files[0] if files else ""

    def _placeholder_avatar(self, uid: int) -> Image.Image:
        palette = [(37, 99, 235, 255), (219, 39, 119, 255), (16, 185, 129, 255), (139, 92, 246, 255), (217, 119, 6, 255)]
        bg = palette[int(uid) % len(palette)]
        return draw_tv_on_bg(bg, (255, 255, 255, 255), 96).resize((44, 44), Image.LANCZOS)

    @staticmethod
    def _round_image(im: Image.Image, size: int) -> Image.Image:
        im = im.resize((size, size), Image.LANCZOS).convert("RGBA")
        mask = Image.new("L", (size, size), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
        out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        out.paste(im, (0, 0), mask)
        return out

    def _add_anchor(self):
        text = self.add_entry.get().strip()
        if not text:
            return
        self.add_btn.configure(state="disabled")
        self.add_hint.configure(text="正在识别并获取主播信息…", text_color=self._hex(C_MUTED))
        def _done(res, err):
            self.add_btn.configure(state="normal")
            if err:
                self.add_hint.configure(text=err, text_color=self._hex(C_DANGER))
                return
            ok, msg = res
            self.add_hint.configure(text=msg, text_color=self._hex(C_SUCCESS) if ok else self._hex(C_DANGER))
            if ok:
                self.add_entry.delete(0, "end")
            self._refresh_anchors(True)
        self._run_async(lambda: self.engine.add_anchor_by_input(text), _done)

    def _refresh_anchors(self, force: bool = False):
        anchors = self.db.list_anchors()
        kw = self.anchor_search.get().strip().lower() if hasattr(self, "anchor_search") else ""
        filt = self.anchor_filter.get() if hasattr(self, "anchor_filter") else "全部"
        filtered = []
        for a in anchors:
            disp = a.get("custom_name") or a.get("name")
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

        now = time.time()
        sig = (
            tuple(
                (a["uid"], a["custom_name"], a["name"], a["enabled"], a["notify_start"], a["live_status"],
                 a["title"], a["room_id"], a["face"], a["session_key"], a["offline_streak"],
                 int(now // 60) if a["live_status"] == 1 else 0)
                for a in filtered
            ),
            self._is_dark(),
        )
        if not force and sig == self._last_anchor_sig:
            return
        self._last_anchor_sig = sig

        for child in list(self.anchor_scroll.winfo_children()):
            child.destroy()
        if not filtered:
            self._empty_state(
                self.anchor_scroll, "暂无符合条件的主播",
                "在上方输入 UID 或直播间链接添加，或切换筛选条件",
            ).pack(pady=48)
            return
        for idx, a in enumerate(filtered):
            self._build_anchor_card(a)

    def _build_anchor_card(self, a: dict):
        uid = a["uid"]
        card = self._card(self.anchor_scroll)
        card.pack(fill="x", pady=4, padx=2)
        card.grid_columnconfigure(0, weight=0, minsize=44)
        card.grid_columnconfigure(1, weight=5, minsize=170)
        card.grid_columnconfigure(2, weight=6, minsize=230)
        card.grid_columnconfigure(3, weight=0, minsize=258)

        disp_name = a.get("custom_name") or a.get("name") or f"UID {uid}"
        av = self._get_avatar_ctk(uid, disp_name, a.get("face") or "")
        ctk.CTkLabel(card, image=av, text="").grid(row=0, column=0, rowspan=2, padx=(16, 12), pady=14)

        # 左列：昵称 + 状态徽章 + UID/房间
        left = ctk.CTkFrame(card, fg_color="transparent")
        left.grid(row=0, column=1, rowspan=2, sticky="nw", pady=14)
        name_row = ctk.CTkFrame(left, fg_color="transparent")
        name_row.pack(anchor="w", fill="x")
        lbl_name = ctk.CTkLabel(name_row, text=disp_name, font=F(13, True), text_color=C_TEXT, anchor="w")
        lbl_name.pack(side="left")
        ls = a["live_status"] if a["enabled"] else -2
        p = STATUS_PILL.get(ls, STATUS_PILL[-1])
        pill_txt = "已暂停" if ls == -2 else STATUS_TEXT.get(ls, "未知")
        ctk.CTkLabel(name_row, text=f" {pill_txt} ", font=T_TINY, fg_color=(p[0], p[1]),
                     text_color=(p[2], p[3]), corner_radius=6).pack(side="left", padx=(8, 0), pady=2)
        _Tooltip(lbl_name, disp_name)
        ctk.CTkLabel(left, text=f"UID {uid} · 房间 {a['room_id']}", font=T_MUTED,
                     text_color=C_MUTED, anchor="w").pack(anchor="w", pady=(5, 0))

        # 中列：直播标题与时间说明（两行上限，超长悬停显示全文）
        mid = ctk.CTkFrame(card, fg_color="transparent")
        mid.grid(row=0, column=2, rowspan=2, sticky="nsew", padx=(12, 8), pady=14)
        title_txt = a.get("title") or "（暂无直播标题）"
        short_title = title_txt if len(title_txt) <= 38 else title_txt[:36] + "…"
        lbl_title = ctk.CTkLabel(mid, text=short_title, font=T_FORM, text_color=C_TEXT,
                                 anchor="w", wraplength=300, justify="left")
        lbl_title.pack(anchor="w")
        _Tooltip(lbl_title, title_txt)
        now = time.time()
        if a["live_status"] == 1 and a["last_start_ts"]:
            tinfo = f"本场已播 {now_dur(a['last_start_ts'])} · 开播于 {time.strftime('%H:%M:%S', time.localtime(a['last_start_ts']))}"
        elif a["live_status"] == 1 and a["session_first_seen"]:
            tinfo = f"本场已播约 {now_dur(a['session_first_seen'])}（按检测时间）"
        else:
            sess = self.db.list_sessions(uid=uid, limit=1)
            tinfo = f"最近开播 {fmt_ts(sess[0]['api_start_ts'] or sess[0]['first_detected_ts'])}" if sess else "尚未监测到开播记录"
        ctk.CTkLabel(mid, text=tinfo, font=T_MUTED, text_color=C_MUTED, anchor="w").pack(anchor="w", pady=(5, 0))

        # 右列：开关与操作按钮（两行清晰分区）
        right = ctk.CTkFrame(card, fg_color="transparent")
        right.grid(row=0, column=3, rowspan=2, sticky="ne", padx=(0, 16), pady=12)
        sw_row = ctk.CTkFrame(right, fg_color="transparent")
        sw_row.pack(anchor="e", pady=(0, 6))
        en_var = tk.BooleanVar(value=bool(a["enabled"]))
        nt_var = tk.BooleanVar(value=bool(a["notify_start"]))
        ctk.CTkSwitch(sw_row, text="监控", variable=en_var, width=60, font=T_MUTED,
                      progress_color=C_PRIMARY,
                      command=lambda u=uid, v=en_var: self._set_anchor_field(u, "enabled", 1 if v.get() else 0)).pack(side="left", padx=(0, 6))
        ctk.CTkSwitch(sw_row, text="通知", variable=nt_var, width=60, font=T_MUTED,
                      progress_color=C_PRIMARY,
                      command=lambda u=uid, v=nt_var: self._set_anchor_field(u, "notify_start", 1 if v.get() else 0)).pack(side="left")

        btn_row = ctk.CTkFrame(right, fg_color="transparent")
        btn_row.pack(anchor="e")
        self._btn(btn_row, "↑", lambda u=uid: self._move(u, -1), width=28, height=28).pack(side="left", padx=2)
        self._btn(btn_row, "↓", lambda u=uid: self._move(u, 1), width=28, height=28).pack(side="left", padx=2)
        self._btn(btn_row, "直播间", lambda r=a["room_id"], u=uid: self._open_live_room(r, u),
                  width=56, height=28, secondary=True).pack(side="left", padx=2)
        self._btn(btn_row, "编辑", lambda row=a: self._edit_anchor_dialog(row),
                  width=42, height=28).pack(side="left", padx=2)
        self._btn(btn_row, "删除", lambda u=uid, n=disp_name: self._delete_anchor(u, n),
                  width=42, height=28).pack(side="left", padx=2)

    def _set_anchor_field(self, uid: int, field: str, val: int):
        self.db.update_anchor(uid, {field: int(val)})
        self._last_anchor_sig = None
        logger.info("主播 uid=%s 设置 %s=%s", uid, field, val)

    def _move(self, uid: int, direction: int):
        self.db.move_anchor(uid, direction)
        self._last_anchor_sig = None
        self._refresh_anchors(True)

    def _open_live_room(self, room_id: int, uid: int):
        url = f"https://live.bilibili.com/{room_id or uid}"
        os.startfile(url)

    def _delete_anchor(self, uid: int, name: str):
        if messagebox.askyesno("删除主播", f"确定从监控列表中删除「{name}」吗？\n历史直播记录仍会保留。"):
            self.db.delete_anchor(uid)
            self._last_anchor_sig = None
            self._refresh_anchors(True)

    def _edit_anchor_dialog(self, row: dict):
        win = ctk.CTkToplevel(self.root)
        win.title("编辑主播信息")
        win.geometry("440x270")
        win.transient(self.root)
        ctk.CTkLabel(win, text=f"UID {row['uid']} · 房间 {row['room_id']}", font=T_MUTED,
                     text_color=C_MUTED).pack(pady=(22, 8))
        ctk.CTkLabel(win, text="备注昵称（留空则自动同步 B 站昵称）", font=T_FORM,
                     text_color=C_TEXT).pack(anchor="w", padx=24)
        entry = ctk.CTkEntry(win, width=392, font=T_FORM, height=36)
        entry.insert(0, row.get("custom_name") or "")
        entry.pack(padx=24, pady=(6, 14))
        nt_var = tk.BooleanVar(value=bool(row["notify_start"]))
        ctk.CTkSwitch(win, text="发送开播通知", variable=nt_var, font=T_FORM).pack(anchor="w", padx=24)
        def _save():
            self.db.update_anchor(row["uid"], {"custom_name": entry.get().strip(), "notify_start": 1 if nt_var.get() else 0})
            self._last_anchor_sig = None
            self._refresh_anchors(True)
            win.destroy()
        self._btn(win, "保存", _save, primary=True, width=110).pack(pady=18)

    # ---------------- 3. 直播历史 ----------------
    def _build_history_page(self):
        f = ctk.CTkFrame(self.container, fg_color="transparent")
        f.grid_rowconfigure(2, weight=1)
        f.grid_columnconfigure(0, weight=1)

        bar = self._card(f)
        bar.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        inner = ctk.CTkFrame(bar, fg_color="transparent")
        inner.pack(fill="x", padx=16, pady=12)
        ctk.CTkLabel(inner, text="主播", font=T_FORM, text_color=C_MUTED).pack(side="left", padx=(0, 8))
        self.hist_anchor_menu = ctk.CTkOptionMenu(inner, values=["全部"], width=190, height=32,
                                                  font=T_FORM, command=lambda v: self._refresh_history(True))
        self.hist_anchor_menu.pack(side="left", padx=(0, 16))
        ctk.CTkLabel(inner, text="日期", font=T_FORM, text_color=C_MUTED).pack(side="left", padx=(0, 8))
        self.hist_date_entry = ctk.CTkEntry(inner, placeholder_text="YYYY-MM-DD（留空全部）",
                                            width=165, height=32, font=T_FORM)
        self.hist_date_entry.pack(side="left", padx=(0, 6))
        self._btn(inner, "今天", lambda: self._set_hist_today(0), height=32, secondary=True).pack(side="left", padx=3)
        self._btn(inner, "清除", lambda: self._clear_hist_date(), height=32, secondary=True).pack(side="left", padx=3)
        self._btn(inner, "导出 CSV", self._export_history_csv, primary=True, height=32).pack(side="right")

        note = ctk.CTkLabel(
            f, text=            "说明：仅记录本程序实际运行期间监测到的场次，不伪造未监控期间的历史；"
                    "「接口开播」为 B 站返回的实际开播时间，「检测开播」为本机首次发现时间（表中时间省略年份）。",
            font=T_MUTED, text_color=C_MUTED, anchor="w", wraplength=1080, justify="left",
        )
        note.grid(row=1, column=0, sticky="w", pady=(0, 8))

        box = self._card(f)
        box.grid(row=2, column=0, sticky="nsew")
        cols = ("name", "status", "api_start", "det_start", "det_end", "dur", "basis", "notified")
        self.hist_tree = ttk.Treeview(box, columns=cols, show="headings", selectmode="browse")
        heads = {
            "name": ("主播", 90), "status": ("状态", 58), "api_start": ("接口开播", 138),
            "det_start": ("检测开播", 138), "det_end": ("确认下播", 138), "dur": ("直播时长", 74),
            "basis": ("时长依据", 82), "notified": ("已通知", 56),
        }
        for k, (t, w) in heads.items():
            self.hist_tree.heading(k, text=t)
            self.hist_tree.column(k, width=w, anchor="w" if k == "name" else "center", stretch=False)
        self._fit_tree_columns(self.hist_tree,
                               [v[1] for v in heads.values()],
                               [2, 1, 2, 2, 2, 1.5, 1.5, 1])
        sb = ttk.Scrollbar(box, orient="vertical", command=self.hist_tree.yview)
        self.hist_tree.configure(yscrollcommand=sb.set)
        self.hist_tree.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=8)
        sb.pack(side="right", fill="y", pady=8, padx=(0, 8))
        self.hist_empty = self._empty_state(
            box, "还没有直播历史记录",
            "程序会自动记录每次实际监测到的开播场次，无需手动添加",
        )
        self.hist_empty.place(relx=0.5, rely=0.45, anchor="center")

        self.hist_count_lbl = ctk.CTkLabel(f, text="", font=T_MUTED, text_color=C_MUTED)
        self.hist_count_lbl.grid(row=3, column=0, sticky="w", pady=(8, 0))
        self._init_style()
        return f

    def _set_hist_today(self, days_ago: int):
        self.hist_date_entry.delete(0, "end")
        self.hist_date_entry.insert(0, time.strftime("%Y-%m-%d", time.localtime(time.time() - days_ago * 86400)))
        self._refresh_history(True)

    def _clear_hist_date(self):
        self.hist_date_entry.delete(0, "end")
        self._refresh_history(True)

    def _selected_hist_uid(self):
        v = self.hist_anchor_menu.get()
        return self._history_filter_map.get(v)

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
        rows = self.db.list_sessions(uid=uid, date_str=date_s)
        sig = (tuple((r["session_key"], r["title"], r["end_detected_ts"], r["notified"], int(time.time() // 60) if r["end_detected_ts"] is None else 0) for r in rows), self._is_dark())
        if not force and sig == self._last_history_sig:
            return
        self._last_history_sig = sig
        for it in self.hist_tree.get_children():
            self.hist_tree.delete(it)
        for idx, r in enumerate(rows):
            if r["end_detected_ts"] is not None:
                dur = fmt_dur(r["duration_sec"])
            else:
                dur = now_dur(r["api_start_ts"] or r["first_detected_ts"])
            tags = ("odd",) if idx % 2 else ()
            if r["end_detected_ts"] is None:
                tags = tags + ("live",)
            self.hist_tree.insert("", "end", tags=tags, values=(
                r["name"], "直播中" if r["end_detected_ts"] is None else "已下播",
                _short_ts(r["api_start_ts"]) if r["api_start_ts"] else "无（按检测）",
                _short_ts(r["first_detected_ts"]), _short_ts(r["end_detected_ts"]),
                dur, "接口时间" if r["duration_basis"] == "api" else "检测时间",
                "是" if r["notified"] else "否",
            ))
        if rows:
            self.hist_empty.place_forget()
        else:
            self.hist_empty.place(relx=0.5, rely=0.45, anchor="center")
        self.hist_count_lbl.configure(text=f"共显示 {len(rows)} 条场次记录")

    def _export_history_csv(self):
        uid = self._selected_hist_uid()
        date_s = self.hist_date_entry.get().strip() or None
        default_name = f"直播历史_{date_s or '全部'}_{time.strftime('%Y%m%d_%H%M%S')}.csv"
        path = filedialog.asksaveasfilename(
            initialdir=self.paths["export_dir"], initialfile=default_name,
            defaultextension=".csv", filetypes=[("CSV 文件", "*.csv")],
        )
        if not path:
            return
        n = self.db.export_sessions_csv(path, uid=uid, date_str=date_s)
        messagebox.showinfo("导出成功", f"已导出 {n} 条直播历史到：\n{path}")

    # ---------------- 4. 推送记录 ----------------
    def _build_pushes_page(self):
        f = ctk.CTkFrame(self.container, fg_color="transparent")
        f.grid_rowconfigure(1, weight=1)
        f.grid_columnconfigure(0, weight=1)

        bar = self._card(f)
        bar.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        inner = ctk.CTkFrame(bar, fg_color="transparent")
        inner.pack(fill="x", padx=16, pady=12)
        self.push_only_failed = tk.BooleanVar(value=False)
        ctk.CTkSwitch(inner, text="仅看失败 / 部分成功 / 重试中", variable=self.push_only_failed,
                      font=T_FORM, command=lambda: self._refresh_pushes(True)).pack(side="left", padx=(0, 16))
        self._btn(inner, "刷新", lambda: self._refresh_pushes(True), height=32, secondary=True).pack(side="left", padx=3)
        self._btn(inner, "查看详情", self._show_selected_push_detail, height=32, secondary=True).pack(side="left", padx=3)
        self._btn(inner, "重发全部失败", self._resend_all_failed, height=32, secondary=True).pack(side="right", padx=3)
        self._btn(inner, "重发选中通知", self._resend_selected_push, primary=True, height=32).pack(side="right", padx=3)

        box = self._card(f)
        box.grid(row=1, column=0, sticky="nsew")
        cols = ("time", "type", "name", "title", "status", "attempts", "msg")
        self.push_tree = ttk.Treeview(box, columns=cols, show="headings", selectmode="browse")
        heads = {
            "time": ("发送时间", 132), "type": ("类型", 60), "name": ("主播/来源", 96),
            "title": ("通知标题", 200), "status": ("结果", 76), "attempts": ("尝试", 50),
            "msg": ("结果说明 / 失败原因", 220),
        }
        for k, (t, w) in heads.items():
            self.push_tree.heading(k, text=t)
            self.push_tree.column(k, width=w, anchor="center" if k in ("type", "status", "attempts") else "w", stretch=False)
        self._fit_tree_columns(self.push_tree,
                               [v[1] for v in heads.values()],
                               [2, 1, 1.4, 2.6, 1.2, 0.8, 3])
        sb = ttk.Scrollbar(box, orient="vertical", command=self.push_tree.yview)
        self.push_tree.configure(yscrollcommand=sb.set)
        self.push_tree.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=8)
        sb.pack(side="right", fill="y", pady=8, padx=(0, 8))
        self.push_tree.bind("<Double-1>", lambda e: self._show_selected_push_detail())
        self.push_empty = self._empty_state(
            box, "暂无推送记录",
            "主播开播或点击「发送 Bark 测试通知」后，记录会显示在这里",
        )
        self.push_empty.place(relx=0.5, rely=0.45, anchor="center")

        ctk.CTkLabel(
            f, text="标记 [测试] 的为手动测试通知；模拟状态触发的通知也会标注来源。"
                    "手动重发开播通知沿用同一通知 ID，不会在 iPhone 上重复叠加。",
            font=T_MUTED, text_color=C_MUTED, anchor="w", wraplength=1080, justify="left",
        ).grid(row=2, column=0, sticky="w", pady=(8, 0))
        self._init_style()
        return f

    def _refresh_pushes(self, force: bool = False):
        only_fail = bool(self.push_only_failed.get())
        rows = self.db.list_notifications(only_failed=only_fail, limit=500)
        sig = (tuple((r["id"], r["status"], r["attempts"], r["last_error"], r["detail"]) for r in rows), self._is_dark())
        if not force and sig == self._last_push_sig:
            return
        self._last_push_sig = sig
        for it in self.push_tree.get_children():
            self.push_tree.delete(it)
        tmap = {"start": "开播", "offline": "下播", "title": "改标题", "test": "测试", "fault": "故障", "recovery": "恢复"}
        smap = {"success": "成功", "partial": "部分成功", "failed": "失败", "retrying": "重试中", "pending": "待发送"}
        for idx, r in enumerate(rows):
            tag_txt = "[测试] " if r["type"] == "test" else ("[模拟] " if r["is_simulated"] else "")
            tags = ("odd",) if idx % 2 else ()
            if r["status"] in ("failed", "partial"):
                tags = tags + ("failed",)
            elif r["status"] == "success":
                tags = tags + ("success",)
            self.push_tree.insert("", "end", iid=str(r["id"]), tags=tags, values=(
                time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["created_at"])),
                tmap.get(r["type"], r["type"]), r["name"], tag_txt + r["title"],
                smap.get(r["status"], r["status"]), f"{r['attempts']}/{r['max_attempts']}",
                r["detail"] or r["last_error"] or ("已送达" if r["status"] == "success" else "-"),
            ))
        if rows:
            self.push_empty.place_forget()
        else:
            self.push_empty.place(relx=0.5, rely=0.45, anchor="center")

    def _selected_push_id(self):
        sel = self.push_tree.selection()
        return int(sel[0]) if sel else None

    def _resend_selected_push(self):
        nid = self._selected_push_id()
        if not nid:
            return
        self.db.retry_notification(nid, float(self.cfg.get("push_ttl_minutes", 15)) * 60, int(self.cfg.get("push_max_attempts", 4)))
        self._last_push_sig = None
        self._refresh_pushes(True)

    def _resend_all_failed(self):
        ttl = float(self.cfg.get("push_ttl_minutes", 15)) * 60
        ma = int(self.cfg.get("push_max_attempts", 4))
        cnt = 0
        for r in self.db.list_notifications(only_failed=True, limit=500):
            if r["status"] in ("failed", "partial"):
                self.db.retry_notification(r["id"], ttl, ma)
                cnt += 1
        self._last_push_sig = None
        self._refresh_pushes(True)
        messagebox.showinfo("重新发送", f"已将 {cnt} 条失败/部分成功通知加入重发队列（未配置密钥时将在密钥保存后发送）。")

    def _show_selected_push_detail(self):
        nid = self._selected_push_id()
        if not nid:
            return
        n = self.db.get_notification(nid)
        if not n:
            return
        win = ctk.CTkToplevel(self.root)
        win.title(f"推送记录详情 #{nid}")
        win.geometry("620x500")
        win.transient(self.root)
        txt = ctk.CTkTextbox(win, font=T_FORM, wrap="word")
        txt.pack(fill="both", expand=True, padx=16, pady=(16, 8))
        info = (
            f"时间：{fmt_ts(n['created_at'])}\n类型：{n['type']}    状态：{n['status']}    尝试次数：{n['attempts']}\n"
            f"标题：{n['title']}\n跳转链接：{n['url']}\n分组：{n['group_name']}    铃声：{n['sound'] or '默认'}    级别：{n['level']}\n"
            f"正文：\n{n['body']}\n\n设备结果摘要：{n['detail']}\n最近错误：{n['last_error'] or '无'}"
        )
        txt.insert("1.0", info)
        txt.configure(state="disabled")
        self._btn(win, "重新发送此通知", lambda: (self.db.retry_notification(nid, float(self.cfg.get("push_ttl_minutes", 15)) * 60, 4), win.destroy(), self._refresh_pushes(True)),
                  primary=True, height=36).pack(pady=(0, 16))

    # ---------------- 5. 程序设置 ----------------
    def _build_settings_page(self):
        f = ctk.CTkFrame(self.container, fg_color="transparent")
        f.grid_rowconfigure(1, weight=1)
        f.grid_columnconfigure(0, weight=1)

        top_bar = ctk.CTkFrame(f, fg_color="transparent")
        top_bar.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        self.settings_save_msg = ctk.CTkLabel(top_bar, text="修改后请保存；Bark 密钥与自启开关即时生效",
                                              font=T_MUTED, text_color=C_MUTED)
        self.settings_save_msg.pack(side="left")
        self._btn(top_bar, "保存全部设置", self._save_settings, primary=True, height=34).pack(side="right")

        self.settings_scroll = ctk.CTkScrollableFrame(
            f, fg_color="transparent", corner_radius=0,
            scrollbar_button_color=C_BORDER, scrollbar_button_hover_color=C_BORDER_STRONG,
        )
        self.settings_scroll.grid(row=1, column=0, sticky="nsew")
        self.settings_scroll.grid_columnconfigure(0, weight=1)

        self.set_num_entries = {}
        self.set_switches = {}

        # --- 卡片 1：Bark 推送 ---
        c1 = self._section_card(self.settings_scroll, "Bark 推送配置", "通过 iPhone 上的 Bark App 接收开播提醒")
        c1.pack(fill="x", padx=2, pady=(0, 14))
        self._setting_row(c1, "服务器地址", "使用官方 https://api.day.app；自建服务器请填写自己的地址",
                          lambda r: self._entry_in(r, 360, lambda e: setattr(self, "set_bark_server", e)))
        self._setting_row(c1, "通知附带主播头像", "推送消息中显示主播头像图标",
                          lambda r: self._switch_in(r, True, lambda v: setattr(self, "set_bark_icon", v)))
        self._setting_row(c1, "保存到 Bark 历史", "在 Bark App 中保留历史通知记录",
                          lambda r: self._switch_in(r, True, lambda v: setattr(self, "set_bark_archive", v)), last=True)

        # 设备密钥内嵌面板
        key_card = ctk.CTkFrame(c1, fg_color=C_INNER, corner_radius=10, border_width=1, border_color=C_BORDER)
        key_card.pack(fill="x", padx=20, pady=(0, 18))
        self.key_store_hint = ctk.CTkLabel(key_card, text="", font=T_MUTED, text_color=C_MUTED,
                                           anchor="w", wraplength=720, justify="left")
        self.key_store_hint.pack(anchor="w", padx=14, pady=(12, 6))
        self.key_list_frame = ctk.CTkFrame(key_card, fg_color="transparent")
        self.key_list_frame.pack(fill="x", padx=10)
        addk = ctk.CTkFrame(key_card, fg_color="transparent")
        addk.pack(fill="x", padx=10, pady=(8, 4))
        self.new_key_entry = ctk.CTkEntry(
            addk, placeholder_text="粘贴 Bark App 中的设备密钥（可添加多台设备）",
            height=34, font=T_FORM, show="*", border_width=1, border_color=C_BORDER_STRONG,
        )
        self.new_key_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self._btn(addk, "添加密钥", self._add_bark_key, primary=True, height=34).pack(side="left", padx=(0, 8))
        self._btn(addk, "发送测试推送", self._send_test_bark, secondary=True, height=34).pack(side="left")
        self.bark_test_hint = ctk.CTkLabel(key_card, text="", font=T_MUTED, text_color=C_MUTED,
                                           anchor="w", wraplength=720, justify="left")
        self.bark_test_hint.pack(anchor="w", padx=14, pady=(6, 12))

        # --- 卡片 2：通知样式 ---
        c2 = self._section_card(self.settings_scroll, "通知样式", "铃声、时效级别与分组方式")
        c2.pack(fill="x", padx=2, pady=(0, 14))
        self._setting_row(c2, "通知铃声", "留空使用 Bark 默认铃声，也可从常用列表中选择",
                          lambda r: self._sound_controls(r))
        self._setting_row(c2, "通知级别", "希望穿透专注模式时可选 timeSensitive 或 critical",
                          lambda r: self._combobox_in(r, list(LEVEL_LABELS.values()), 250, lambda w: setattr(self, "set_level", w)))
        self._setting_row(c2, "分组方式", "决定 iPhone 上通知按项目还是按主播归类",
                          lambda r: self._combobox_in(r, list(GROUP_MODE_LABELS.values()), 240, lambda w: setattr(self, "set_group_mode", w)))
        self._setting_row(c2, "分组名称", "Bark 通知中显示的分组标题",
                          lambda r: self._entry_in(r, 240, lambda e: setattr(self, "set_group_name", e)), last=True)

        # --- 卡片 3：检测与通知行为 ---
        c3 = self._section_card(self.settings_scroll, "检测与通知行为", "间隔、补发窗口与各类提醒开关")
        c3.pack(fill="x", padx=2, pady=(0, 14))
        num_defs = [
            ("interval_sec", "检测间隔", "每隔多少秒查询一次主播状态（秒）", 92),
            ("catchup_window_minutes", "停机补发窗口", "重启时仍在播且在此窗口内开播才补发（分钟）", 92),
            ("offline_confirm_count", "下播确认次数", "连续检测到非正式直播多少次才确认下播", 76),
            ("min_renotify_minutes", "最短重推间隔", "避免短时间内反复开播造成刷屏（分钟）", 76),
        ]
        for i, (key, title, desc, w) in enumerate(num_defs):
            self._setting_row(c3, title, desc,
                              lambda r, width=w, k=key: self._num_in(r, width, k), last=False)

        sw_defs = [
            ("notify_offline", "下播通知", "主播结束直播时发送提醒"),
            ("notify_title_change", "直播标题变更通知", "直播中更换标题时发送提醒"),
            ("notify_on_first_add", "首次添加正在直播也推送", "添加时对方已在播则立即提醒"),
            ("catchup_after_downtime", "停机期间新开播补发", "电脑关机期间新开且仍在播时补发一次"),
            ("notify_fault", "持续异常故障提醒", "网络或接口持续异常时提醒（有限频）"),
            ("notify_recovery", "异常恢复提醒", "故障恢复后发送一条恢复通知"),
        ]
        for k, title, desc in sw_defs:
            self._setting_row(c3, title, desc,
                              lambda r, key=k: self._switch_in(r, False, lambda v, kk=key: self.set_switches.__setitem__(kk, v)))

        # --- 卡片 4：系统与维护 ---
        c4 = self._section_card(self.settings_scroll, "系统与维护", "开机自启、日志与配置备份")
        c4.pack(fill="x", padx=2, pady=(0, 24))
        self._setting_row(c4, "开机 / 登录自启", "通过任务计划程序以静默无窗口方式启动后台监控",
                          lambda r: self._autostart_switch_in(r))
        self._setting_row(c4, "日志保留天数", "按天自动轮转清理，默认 14 天",
                          lambda r: self._num_in(r, 76, None, "set_log_days", 14))
        self._setting_row(c4, "外观主题", "跟随系统、始终浅色或始终深色",
                          lambda r: self._combobox_in(r, list(THEME_LABELS.values()), 150, lambda w: setattr(self, "theme_seg", w),
                                                      segmented=True))
        io_row = ctk.CTkFrame(c4, fg_color="transparent")
        io_row.pack(fill="x", padx=20, pady=(14, 18))
        self._btn(io_row, "导入配置", self._import_config, secondary=True, height=32).pack(side="left", padx=(0, 8))
        self._btn(io_row, "导出配置（不含密钥）", self._export_config_no_secret, secondary=True, height=32).pack(side="left", padx=(0, 8))
        self._btn(io_row, "导出完整备份（含密钥）", self._export_config_with_secret, secondary=True, height=32).pack(side="left", padx=(0, 8))
        self._btn(io_row, "刷新自启状态", self._refresh_autostart_state, secondary=True, height=32).pack(side="left")
        self._divider(c4).pack(fill="x", padx=20)
        return f

    # 设置行控件工厂
    def _entry_in(self, r, width, setter):
        e = ctk.CTkEntry(r, width=width, height=34, font=T_FORM, corner_radius=8,
                         border_width=1, border_color=C_BORDER_STRONG)
        e.pack()
        setter(e)

    def _num_in(self, r, width, key, attr=None, default=0):
        e = ctk.CTkEntry(r, width=width, height=34, font=T_FORM, corner_radius=8,
                         border_width=1, border_color=C_BORDER_STRONG, justify="center")
        e.pack()
        if key:
            self.set_num_entries[key] = e
        else:
            setattr(self, attr, e)

    def _switch_in(self, r, default, setter):
        var = tk.BooleanVar(value=default)
        ctk.CTkSwitch(r, text="", variable=var, width=48, font=T_FORM,
                      progress_color=C_PRIMARY).pack()
        setter(var)

    def _combobox_in(self, r, values, width, setter, segmented=False):
        if segmented:
            w = _SegmentedControl(r, values, values[0],
                                  lambda lbl: self.apply_theme(THEME_REV.get(lbl, "System")),
                                  self._hex(C_TEXT), height=32)
            w.pack()
        else:
            w = ctk.CTkOptionMenu(r, values=values, width=width, height=34, font=T_FORM,
                                  corner_radius=8)
            w.pack()
        setter(w)

    def _sound_controls(self, r):
        box = ctk.CTkFrame(r, fg_color="transparent")
        box.pack()
        self.set_sound = ctk.CTkEntry(box, width=150, height=34, placeholder_text="留空为默认",
                                      font=T_FORM, border_width=1, border_color=C_BORDER_STRONG)
        self.set_sound.pack(side="left", padx=(0, 8))
        sound_menu = ctk.CTkOptionMenu(box, values=COMMON_SOUNDS, width=150, height=34, font=T_FORM,
                                       command=lambda v: (self.set_sound.delete(0, "end"),
                                                          self.set_sound.insert(0, "" if v.startswith("默认") else v)))
        sound_menu.set("常用铃声选择")
        sound_menu.pack(side="left")

    def _autostart_switch_in(self, r):
        self.autostart_var = tk.BooleanVar(value=False)
        self.autostart_sw = ctk.CTkSwitch(r, text="", variable=self.autostart_var, width=48,
                                          progress_color=C_PRIMARY, command=self._toggle_autostart)
        self.autostart_sw.pack()

    def _settings_loaded_once(self):
        return hasattr(self, "_settings_initialised")

    def _populate_settings_values(self):
        c = self.cfg.data
        def set_entry(e, val):
            e.delete(0, "end")
            e.insert(0, str(val))
        set_entry(self.set_bark_server, c.get("bark_server", ""))
        set_entry(self.set_sound, c.get("bark_sound", ""))
        self.set_level.set(LEVEL_LABELS.get(c.get("bark_level", "active"), LEVEL_LABELS["active"]))
        self.set_group_mode.set(GROUP_MODE_LABELS.get(c.get("bark_group_mode", "app")))
        set_entry(self.set_group_name, c.get("bark_group", "B站直播"))
        self.set_bark_icon.set(bool(c.get("bark_icon", True)))
        self.set_bark_archive.set(bool(c.get("bark_is_archive", True)))
        for k, e in self.set_num_entries.items():
            set_entry(e, c.get(k, 0))
        for k, v in self.set_switches.items():
            v.set(bool(c.get(k, False)))
        set_entry(self.set_log_days, c.get("log_retention_days", 14))
        self.theme_seg.set(THEME_LABELS.get(c.get("theme", "System"), "跟随系统"))
        self._settings_initialised = True
        self._refresh_key_list()
        self._refresh_autostart_state()

    def _refresh_settings_meta(self, force: bool):
        if force or not self._settings_loaded_once():
            self._populate_settings_values()
        self.key_store_hint.configure(
            text=f"密钥存储方式：Windows 凭据管理器（后端 {self.secrets.backend}），明文不会写入 config.json。已配置 {len(self.secrets.get_keys())} 台设备。"
        )

    def _refresh_key_list(self):
        for w in list(self.key_list_frame.winfo_children()):
            w.destroy()
        keys = self.secrets.get_keys()
        if not keys:
            ctk.CTkLabel(self.key_list_frame, text="尚未添加 Bark 密钥", font=T_MUTED,
                         text_color=C_MUTED, anchor="w").pack(anchor="w", pady=2)
            return
        for idx, k in enumerate(keys):
            row = ctk.CTkFrame(self.key_list_frame, fg_color="transparent")
            row.pack(fill="x", pady=2)
            ctk.CTkLabel(row, text=f"设备 {idx + 1}：{key_label(k)}", font=T_FORM,
                         text_color=C_TEXT).pack(side="left")
            self._btn(row, "移除", lambda i=idx: self._remove_bark_key(i), width=64, height=26).pack(side="right")

    def _add_bark_key(self):
        k = self.new_key_entry.get().strip()
        if not k:
            return
        if len(k) < 8:
            self.bark_test_hint.configure(text="该 Key 看起来太短，请检查是否完整复制", text_color=self._hex(C_DANGER))
            return
        self.secrets.add_key(k)
        self.new_key_entry.delete(0, "end")
        self._refresh_key_list()
        self.bark_test_hint.configure(text=f"已安全保存密钥（{key_label(k)}）", text_color=self._hex(C_SUCCESS))

    def _remove_bark_key(self, index: int):
        self.secrets.remove_key(index)
        self._refresh_key_list()

    def _send_test_bark(self):
        if not self.secrets.get_keys():
            msg = "尚未添加 Bark 密钥，请先在「程序设置」中添加后再测试。"
            if self._current_page == "程序设置":
                self.bark_test_hint.configure(text=msg, text_color=self._hex(C_DANGER))
            else:
                self.ov_op_hint.configure(text=msg, text_color=self._hex(C_DANGER))
                messagebox.showwarning("Bark 测试", msg)
            return
        self.engine.cfg.save({"bark_server": self._current_bark_server_val()})
        nid = self.engine.send_test_bark()
        hint = "测试通知已加入发送队列，正在等待发送结果…"
        if self._current_page == "程序设置":
            self.bark_test_hint.configure(text=hint, text_color=self._hex(C_MUTED))
        else:
            self.ov_op_hint.configure(text=hint, text_color=self._hex(C_MUTED))
        deadline = time.time() + 25
        def _poll():
            n = self.db.get_notification(nid)
            if n and n["status"] in ("success", "failed", "partial"):
                txt = f"真实推送测试成功：已送达 {n['detail']}（请查看 iPhone 通知）" if n["status"] == "success" else f"推送未完全成功（{n['status']}）：{n['last_error'] or n['detail']}"
                color = self._hex(C_SUCCESS) if n["status"] == "success" else self._hex(C_DANGER)
                if self._current_page == "程序设置":
                    self.bark_test_hint.configure(text=txt, text_color=color)
                else:
                    self.ov_op_hint.configure(text=txt, text_color=color)
                return
            if time.time() < deadline and self._visible:
                self.root.after(1200, _poll)
        self.root.after(1200, _poll)

    def _current_bark_server_val(self):
        try:
            s = self.set_bark_server.get().strip().rstrip("/")
            return s or "https://api.day.app"
        except Exception:
            return self.cfg.get("bark_server", "https://api.day.app")

    def _save_settings(self):
        updates = {
            "bark_server": self._current_bark_server_val(),
            "bark_sound": self.set_sound.get().strip(),
            "bark_level": LEVEL_REV.get(self.set_level.get(), "active"),
            "bark_group": self.set_group_name.get().strip() or "B站直播",
            "bark_group_mode": GROUP_MODE_REV.get(self.set_group_mode.get(), "app"),
            "bark_icon": bool(self.set_bark_icon.get()),
            "bark_is_archive": bool(self.set_bark_archive.get()),
            "log_retention_days": int(self.set_log_days.get() or 14) if str(self.set_log_days.get()).isdigit() else 14,
        }
        for k, e in self.set_num_entries.items():
            try:
                updates[k] = int(e.get().strip())
            except ValueError:
                pass
        for k, var in self.set_switches.items():
            updates[k] = bool(var.get())
        self.cfg.save(updates)
        self.engine.request_check_now()
        self.settings_save_msg.configure(text="设置已保存并即时生效 ✓", text_color=self._hex(C_SUCCESS))
        self.root.after(3500, lambda: self.settings_save_msg.configure(text=""))

    def _toggle_autostart(self):
        want = bool(self.autostart_var.get())
        self.autostart_sw.configure(state="disabled")
        def _work():
            from app.paths import ensure_dirs
            paths = ensure_dirs(self.paths["home"])
            import sys
            pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
            if not os.path.exists(pythonw):
                pythonw = sys.executable
            return autostart.set_enabled(want, paths, pythonw)
        def _done(res, err):
            self.autostart_sw.configure(state="normal")
            ok = (not err and res[0])
            if not ok:
                self.autostart_var.set(not want)
                self.bark_test_hint.configure(text=f"自启设置失败：{err or (res[1] if res else '')}", text_color=self._hex(C_DANGER))
            else:
                self.bark_test_hint.configure(text=res[1], text_color=self._hex(C_SUCCESS))
        self._run_async(_work, _done)

    def _refresh_autostart_state(self):
        def _work():
            return autostart.status()
        def _done(res, err):
            self.autostart_var.set(bool(res and res.get("enabled")))
        self._run_async(_work, _done)

    def _import_config(self):
        p = filedialog.askopenfilename(filetypes=[("JSON 配置", "*.json")])
        if not p:
            return
        ok, msg = self.cfg.import_from(p, self.secrets)
        self._populate_settings_values()
        self._settings_save_feedback(msg, ok)

    def _export_config_no_secret(self):
        p = filedialog.asksaveasfilename(initialdir=self.paths["export_dir"],
                                         initialfile=f"bili_live_monitor_config_{time.strftime('%Y%m%d')}.json",
                                         defaultextension=".json", filetypes=[("JSON", "*.json")])
        if p:
            self.cfg.export_to(p, self.secrets, include_secrets=False)
            self._settings_save_feedback("已导出配置（不包含 Bark 密钥）", True)

    def _export_config_with_secret(self):
        if not messagebox.askyesno("敏感信息提醒", "完整备份会包含 Bark 设备密钥明文，请妥善保管导出文件，不要发给他人或上传公共仓库。确定继续？"):
            return
        p = filedialog.asksaveasfilename(initialdir=self.paths["export_dir"],
                                         initialfile=f"bili_live_monitor_backup_{time.strftime('%Y%m%d')}.json",
                                         defaultextension=".json", filetypes=[("JSON", "*.json")])
        if p:
            self.cfg.export_to(p, self.secrets, include_secrets=True)
            self._settings_save_feedback("已导出完整备份（含密钥）", True)

    def _settings_save_feedback(self, msg: str, ok: bool):
        self.settings_save_msg.configure(text=msg, text_color=self._hex(C_SUCCESS) if ok else self._hex(C_DANGER))

    # ---------------- 顶部与通用动作 ----------------
    def _check_now(self):
        self.engine.request_check_now()
        if self._current_page == "监控概览":
            self.ov_op_hint.configure(text="已请求立即检测（正在后台执行）…", text_color=self._hex(C_MUTED))
        self.root.after(800, lambda: self.refresh_current_page(force=True))

    def _toggle_pause(self):
        self.engine.toggle_paused()
        self._refresh_sidebar()

    def _open_config_dir(self):
        os.startfile(self.paths["home"])


def now_dur(start_ts: float) -> str:
    return fmt_dur(max(0.0, time.time() - start_ts))


def _short_ts(ts) -> str:
    """表格中省略年份，避免时间列被截断；无值时显示短横线。"""
    try:
        return time.strftime("%m-%d %H:%M:%S", time.localtime(float(ts))) if ts else "-"
    except (TypeError, ValueError, OSError):
        return "-"
