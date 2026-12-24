"""B站直播监控助手 桌面管理界面（CustomTkinter + Pillow，原生轻量桌面 UI）。

视觉：Windows 11 Fluent 卡片风格，左侧导航栏 + 右侧内容区，支持系统深/浅色主题与自动切换、
高 DPI 缩放；关闭窗口仅隐藏到托盘并停止一切周期刷新，后台监控继续运行。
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
from PIL import Image, ImageTk

from . import autostart
from .db import fmt_ts, fmt_dur
from .icons import draw_tv_on_bg, ensure_app_icon
from .monitor import STATUS_TEXT
from .security import key_label
from .tray import format_duration

logger = logging.getLogger(__name__)

FONT = "Microsoft YaHei UI"

# 颜色元组：(浅色, 深色)
C_BG = ("#f2f4f8", "#14171d")
C_SIDEBAR = ("#ffffff", "#1b1f27")
C_CARD = ("#ffffff", "#1e232d")
C_CARD_ALT = ("#f6f8fb", "#262c38")
C_TEXT = ("#1f2937", "#f3f4f6")
C_MUTED = ("#6b7280", "#9ca3af")
C_PRIMARY = ("#2563eb", "#3b82f6")
C_PRIMARY_HOVER = ("#1d4ed8", "#2563eb")
C_BORDER = ("#e5e7eb", "#323a49")

STATUS_PILL = {
    1: ("#dcfce7", "#14532d", "#16a34a", "#4ade80"),   # 浅底, 深字(暗主题底,亮字)
    2: ("#fef3c7", "#78350f", "#92400e", "#fbbf24"),
    0: ("#f1f5f9", "#334155", "#64748b", "#94a3b8"),
    -1: ("#f3e8ff", "#581c87", "#7e22ce", "#d8b4fe"),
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


def enable_high_dpi():
    import ctypes
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass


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
        self.root.geometry("1160x780")
        self.root.minsize(1020, 680)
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
        bg = C_CARD[1] if dark else C_CARD[0]
        alt = C_CARD_ALT[1] if dark else C_CARD_ALT[0]
        fg = "#f3f4f6" if dark else "#1f2937"
        style.configure(
            "Treeview", background=bg, foreground=fg, fieldbackground=bg,
            rowheight=34, borderwidth=0, relief="flat", font=(FONT, 10),
        )
        style.configure(
            "Treeview.Heading", background=alt, foreground=fg, relief="flat",
            borderwidth=0, font=(FONT, 10, "bold"), padding=(8, 6),
        )
        style.map("Treeview", background=[("selected", "#2563eb")], foreground=[("selected", "#ffffff")])
        style.map("Treeview.Heading", background=[("active", alt)])

    def apply_theme(self, mode: str):
        ctk.set_appearance_mode(mode)
        self.cfg.save({"theme": mode})
        self.root.after(150, self._on_theme_applied)

    def _on_theme_applied(self):
        self._init_style()
        self._last_anchor_sig = None
        self._last_history_sig = None
        self._last_push_sig = None
        self.refresh_current_page(force=True)

    # ---------------- 框架布局 ----------------
    def _build_layout(self):
        self.root.grid_columnconfigure(1, weight=1)
        self.root.grid_rowconfigure(0, weight=1)

        # 左侧导航栏
        self.sidebar = ctk.CTkFrame(self.root, fg_color=C_SIDEBAR, corner_radius=0, width=228)
        self.sidebar.grid(row=0, column=0, sticky="nsw")
        self.sidebar.grid_propagate(False)

        brand = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        brand.pack(fill="x", padx=18, pady=(22, 18))
        logo_pil = draw_tv_on_bg((59, 130, 246, 255), (255, 255, 255, 255), 96).resize((36, 36), Image.LANCZOS)
        self._brand_logo = ctk.CTkImage(light_image=logo_pil, dark_image=logo_pil, size=(36, 36))
        ctk.CTkLabel(brand, image=self._brand_logo, text="").pack(side="left")
        btxt = ctk.CTkFrame(brand, fg_color="transparent")
        btxt.pack(side="left", padx=(10, 0))
        ctk.CTkLabel(btxt, text="B站直播监控", font=(FONT, 16, "bold"), text_color=C_TEXT).pack(anchor="w")
        ctk.CTkLabel(btxt, text="Bili Live Monitor", font=(FONT, 11), text_color=C_MUTED).pack(anchor="w")

        self.nav_buttons = {}
        pages = [("监控概览", "监控概览"), ("主播管理", "主播管理"), ("直播历史", "直播历史"),
                 ("推送记录", "推送记录"), ("程序设置", "程序设置")]
        for label, key in pages:
            b = ctk.CTkButton(
                self.sidebar, text=label, anchor="w", height=42, corner_radius=10,
                font=(FONT, 13), fg_color="transparent", text_color=C_TEXT, hover_color=C_CARD_ALT,
                command=lambda k=key: self._show_page(k),
            )
            b.pack(fill="x", padx=12, pady=3)
            self.nav_buttons[key] = b

        # 侧边栏底部状态与主题切换
        bottom = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        bottom.pack(side="bottom", fill="x", padx=14, pady=18)
        self.side_status_card = ctk.CTkFrame(bottom, fg_color=C_CARD_ALT, corner_radius=10)
        self.side_status_card.pack(fill="x", pady=(0, 10))
        self.side_status_label = ctk.CTkLabel(self.side_status_card, text="● 监控正常", font=(FONT, 12, "bold"), text_color=C_TEXT)
        self.side_status_label.pack(anchor="w", padx=12, pady=(10, 2))
        self.side_status_sub = ctk.CTkLabel(self.side_status_card, text="", font=(FONT, 11), text_color=C_MUTED)
        self.side_status_sub.pack(anchor="w", padx=12, pady=(0, 10))
        ctk.CTkButton(bottom, text="打开配置文件夹", height=32, font=(FONT, 11), fg_color=C_CARD_ALT,
                      text_color=C_MUTED, hover_color=C_BORDER, command=self._open_config_dir).pack(fill="x", pady=2)

        # 右侧主区域：顶部栏 + 内容容器
        right = ctk.CTkFrame(self.root, fg_color=C_BG, corner_radius=0)
        right.grid(row=0, column=1, sticky="nsew")
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(1, weight=1)

        self.topbar = ctk.CTkFrame(right, fg_color=C_BG, corner_radius=0, height=68)
        self.topbar.grid(row=0, column=0, sticky="ew", padx=26, pady=(16, 4))
        self.topbar.columnconfigure(1, weight=1)
        self.page_title_lbl = ctk.CTkLabel(self.topbar, text="监控概览", font=(FONT, 22, "bold"), text_color=C_TEXT)
        self.page_title_lbl.grid(row=0, column=0, sticky="w")
        self.top_hint_lbl = ctk.CTkLabel(self.topbar, text="", font=(FONT, 11), text_color=C_MUTED)
        self.top_hint_lbl.grid(row=1, column=0, sticky="w", pady=(2, 0))

        top_actions = ctk.CTkFrame(self.topbar, fg_color="transparent")
        top_actions.grid(row=0, column=1, rowspan=2, sticky="e")
        self.top_pause_btn = ctk.CTkButton(top_actions, text="暂停监控", width=92, height=34, font=(FONT, 12),
                                          fg_color=C_CARD, text_color=C_TEXT, hover_color=C_CARD_ALT,
                                          command=self._toggle_pause)
        self.top_pause_btn.pack(side="left", padx=4)
        ctk.CTkButton(top_actions, text="立即检测", width=96, height=34, font=(FONT, 12, "bold"),
                      fg_color=C_PRIMARY, hover_color=C_PRIMARY_HOVER, text_color="#ffffff",
                      command=self._check_now).pack(side="left", padx=4)

        self.container = ctk.CTkFrame(right, fg_color="transparent", corner_radius=0)
        self.container.grid(row=1, column=0, sticky="nsew", padx=26, pady=(8, 20))
        self.container.grid_columnconfigure(0, weight=1)
        self.container.grid_rowconfigure(0, weight=1)

        self.pages = {}
        self.pages["监控概览"] = self._build_overview_page()
        self.pages["主播管理"] = self._build_anchors_page()
        self.pages["直播历史"] = self._build_history_page()
        self.pages["推送记录"] = self._build_pushes_page()
        self.pages["程序设置"] = self._build_settings_page()

    # ---------------- 通用小部件 ----------------
    def _card(self, parent, **pack_kw):
        f = ctk.CTkFrame(parent, fg_color=C_CARD, corner_radius=12, border_width=1, border_color=C_BORDER)
        if pack_kw:
            f.pack(**pack_kw)
        return f

    def _btn(self, parent, text, cmd, primary=False, width=None):
        return ctk.CTkButton(
            parent, text=text, command=cmd, width=width or 0, height=32, corner_radius=8,
            font=(FONT, 12), fg_color=C_PRIMARY if primary else C_CARD_ALT,
            hover_color=C_PRIMARY_HOVER if primary else C_BORDER,
            text_color="#ffffff" if primary else C_TEXT,
        )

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
    def _show_page(self, key: str):
        self._current_page = key
        for k, f in self.pages.items():
            if k == key:
                f.grid(row=0, column=0, sticky="nsew")
            else:
                f.grid_forget()
        for k, b in self.nav_buttons.items():
            if k == key:
                b.configure(fg_color=C_PRIMARY, text_color="#ffffff", hover_color=C_PRIMARY_HOVER)
            else:
                b.configure(fg_color="transparent", text_color=self._hex(C_TEXT), hover_color=self._hex(C_CARD_ALT))
        self.page_title_lbl.configure(text=key)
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
        colors = {"ok": "#16a34a", "warning": "#d97706", "critical": "#dc2626", "paused": "#6b7280"}
        c = colors.get(ov["health"], "#16a34a")
        self.side_status_label.configure(text=f"● {ov['health_label']}", text_color=c)
        last_ok = ov.get("last_success_check") or 0
        self.side_status_sub.configure(
            text=f"监控 {ov['anchor_count']} · 在播 {ov['live_count']}\n最近检测 {time.strftime('%H:%M:%S', time.localtime(last_ok)) if last_ok else '-'}"
        )
        self.top_pause_btn.configure(text="恢复监控" if ov["paused"] else "暂停监控")

    # ---------------- 1. 监控概览 ----------------
    def _build_overview_page(self) -> ctk.CTkFrame:
        f = ctk.CTkFrame(self.container, fg_color="transparent")
        f.grid_columnconfigure((0, 1, 2, 3), weight=1)

        self.ov_cards = {}
        specs = [
            ("status", "运行状态", "正常"),
            ("anchors", "监控主播", "0 位"),
            ("live", "正在直播", "0 位"),
            ("uptime", "连续运行时间", "-"),
        ]
        for i, (key, title, val) in enumerate(specs):
            card = self._card(f)
            card.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 6, 0 if i == 3 else 6), pady=(0, 14))
            card.columnconfigure(0, weight=1)
            ctk.CTkLabel(card, text=title, font=(FONT, 13), text_color=C_MUTED).grid(row=0, column=0, sticky="w", padx=20, pady=(18, 6))
            lbl = ctk.CTkLabel(card, text=val, font=(FONT, 26, "bold"), text_color=C_TEXT)
            lbl.grid(row=1, column=0, sticky="w", padx=20)
            sub = ctk.CTkLabel(card, text="", font=(FONT, 11), text_color=C_MUTED)
            sub.grid(row=2, column=0, sticky="w", padx=20, pady=(4, 18))
            self.ov_cards[key] = (lbl, sub)

        detail = self._card(f)
        detail.grid(row=1, column=0, columnspan=4, sticky="nsew", pady=(0, 14))
        detail.columnconfigure(1, weight=1)
        rows = [
            ("last_check", "最近成功检测时间"),
            ("next_check", "下次检测时间"),
            ("api_health", "B 站接口健康状态"),
            ("bark_result", "Bark 最近推送结果"),
        ]
        self.ov_fields = {}
        for idx, (k, label) in enumerate(rows):
            ctk.CTkLabel(detail, text=label, font=(FONT, 13), text_color=C_MUTED).grid(
                row=idx, column=0, sticky="w", padx=22, pady=13
            )
            v = ctk.CTkLabel(detail, text="-", font=(FONT, 13, "bold"), text_color=C_TEXT, anchor="w")
            v.grid(row=idx, column=1, sticky="w", padx=22, pady=13)
            self.ov_fields[k] = v

        ops = self._card(f)
        ops.grid(row=2, column=0, columnspan=4, sticky="ew")
        ctk.CTkLabel(ops, text="快捷操作", font=(FONT, 14, "bold"), text_color=C_TEXT).pack(anchor="w", padx=22, pady=(16, 8))
        row = ctk.CTkFrame(ops, fg_color="transparent")
        row.pack(fill="x", padx=22, pady=(0, 8))
        self._btn(row, "立即检测", self._check_now, primary=True).pack(side="left", padx=(0, 10))
        self._btn(row, "发送 Bark 测试通知", self._send_test_bark).pack(side="left", padx=(0, 10))
        self._btn(row, "打开运行日志", self.actions["open_logs"]).pack(side="left", padx=(0, 10))
        self.ov_op_hint = ctk.CTkLabel(ops, text="", font=(FONT, 12), text_color=C_MUTED)
        self.ov_op_hint.pack(anchor="w", padx=22, pady=(0, 14))

        self.ov_warn_card = ctk.CTkFrame(f, fg_color=("#fef3c7", "#451a03"), corner_radius=10)
        self.ov_warn_label = ctk.CTkLabel(self.ov_warn_card, text="", font=(FONT, 12), text_color=("#92400e", "#fbbf24"),
                                         wraplength=920, justify="left")
        self.ov_warn_label.pack(anchor="w", padx=16, pady=12)
        return f

    def _refresh_overview(self, force: bool):
        ov = self.engine.get_overview()
        hcolor = {"ok": "#16a34a", "warning": "#d97706", "critical": "#dc2626", "paused": "#6b7280"}.get(ov["health"], "#16a34a")
        l, sub = self.ov_cards["status"]
        l.configure(text=ov["health_label"], text_color=hcolor, font=(FONT, 20 if len(ov["health_label"]) > 5 else 24, "bold"))
        sub.configure(text="已暂停自动轮询" if ov["paused"] else f"检测间隔 {ov['interval_sec']} 秒")

        l, sub = self.ov_cards["anchors"]
        l.configure(text=f"{ov['anchor_count']} 位")
        sub.configure(text=f"启用监控（列表共 {ov['total_anchor_count']} 位）")

        l, sub = self.ov_cards["live"]
        l.configure(text=f"{ov['live_count']} 位", text_color="#e11d48" if ov["live_count"] else C_TEXT)
        names = "、".join(ov.get("live_names") or [])
        sub.configure(text=(names[:18] + "…") if len(names) > 18 else (names or f"轮播 {ov['round_count']} 位（不计入正式直播）"))

        l, sub = self.ov_cards["uptime"]
        l.configure(text=format_duration(ov["uptime_sec"]), font=(FONT, 22, "bold"))
        sub.configure(text="自程序本次启动起连续运行")

        self.ov_fields["last_check"].configure(
            text=fmt_ts(ov["last_success_check"]) if ov["last_success_check"] else "尚未成功检测"
        )
        next_in = max(0, int(ov["next_check_ts"] - time.time()))
        self.ov_fields["next_check"].configure(
            text=f"{fmt_ts(ov['next_check_ts']) if ov['next_check_ts'] > time.time() else '即将检测'}（约 {next_in} 秒后）"
        )
        lat = ov.get("api_latency_ms") or 0
        self.ov_fields["api_health"].configure(
            text=f"{ov['api_health']}" + (f" · 延迟 {lat}ms" if ov["api_health"] == "正常" and lat else ""),
            text_color=C_MUTED if ov["api_health"] in ("正常", "已暂停检测") else "#d97706",
        )
        lb = ov.get("last_bark") or {}
        btxt = (time.strftime("%H:%M:%S", time.localtime(lb["ts"])) + " · " + lb.get("text", "")) if lb else "暂无推送记录"
        self.ov_fields["bark_result"].configure(text=btxt, text_color=C_TEXT)

        warns = []
        if ov.get("config_warning"):
            warns.append(ov["config_warning"])
        if not ov.get("bark_configured"):
            warns.append("尚未配置 Bark 设备密钥：请到「程序设置」添加密钥，否则无法向 iPhone 发送开播推送。")
        if ov.get("failed_push_count"):
            warns.append(f"有 {ov['failed_push_count']} 条推送记录处于失败/部分失败状态，可在「推送记录」查看并重发。")
        if warns:
            self.ov_warn_label.configure(text="\n".join("• " + w for w in warns))
            self.ov_warn_card.grid(row=3, column=0, columnspan=4, sticky="ew", pady=(14, 0))
        else:
            self.ov_warn_card.grid_forget()

    # ---------------- 2. 主播管理 ----------------
    def _build_anchors_page(self) -> ctk.CTkFrame:
        f = ctk.CTkFrame(self.container, fg_color="transparent")
        f.grid_rowconfigure(2, weight=1)
        f.grid_columnconfigure(0, weight=1)

        add_card = self._card(f)
        add_card.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        row = ctk.CTkFrame(add_card, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=(14, 4))
        self.add_entry = ctk.CTkEntry(row, placeholder_text="输入 UID、直播间号、个人主页链接或直播间链接，如 1954091502 或 https://live.bilibili.com/25788785",
                                     font=(FONT, 12), height=36)
        self.add_entry.pack(side="left", fill="x", expand=True, padx=(0, 10))
        self.add_entry.bind("<Return>", lambda e: self._add_anchor())
        self.add_btn = self._btn(row, "添加主播", self._add_anchor, primary=True)
        self.add_btn.pack(side="left")
        self.add_hint = ctk.CTkLabel(add_card, text="", font=(FONT, 11), text_color=C_MUTED)
        self.add_hint.pack(anchor="w", padx=18, pady=(0, 12))

        toolbar = ctk.CTkFrame(f, fg_color="transparent")
        toolbar.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        self.anchor_search = ctk.CTkEntry(toolbar, placeholder_text="搜索昵称 / 直播标题 / UID", width=240, font=(FONT, 12))
        self.anchor_search.pack(side="left", padx=(0, 12))
        self.anchor_search.bind("<KeyRelease>", lambda e: self._refresh_anchors(True))
        self.anchor_filter = ctk.CTkSegmentedButton(
            toolbar, values=["全部", "直播中", "轮播", "未开播", "已暂停"], font=(FONT, 12),
            command=lambda v: self._refresh_anchors(True),
        )
        self.anchor_filter.set("全部")
        self.anchor_filter.pack(side="left")

        self.anchor_scroll = ctk.CTkScrollableFrame(f, fg_color="transparent", corner_radius=0)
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
                im = Image.open(local).convert("RGB").resize((48, 48), Image.LANCZOS)
            except Exception:
                im = self._placeholder_avatar(uid)
        else:
            im = self._placeholder_avatar(uid)
        # 圆形遮罩
        im = self._round_image(im, 48)
        ctkim = ctk.CTkImage(light_image=im, dark_image=im, size=(48, 48))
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
        palette = [(59, 130, 246, 255), (236, 72, 153, 255), (16, 185, 129, 255), (139, 92, 246, 255), (245, 158, 11, 255)]
        bg = palette[int(uid) % len(palette)]
        return draw_tv_on_bg(bg, (255, 255, 255, 255), 96).resize((48, 48), Image.LANCZOS)

    @staticmethod
    def _round_image(im: Image.Image, size: int) -> Image.Image:
        im = im.resize((size, size), Image.LANCZOS).convert("RGBA")
        mask = Image.new("L", (size, size), 0)
        from PIL import ImageDraw
        ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
        out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        out.paste(im, (0, 0), mask)
        return out

    def _add_anchor(self):
        text = self.add_entry.get().strip()
        if not text:
            return
        self.add_btn.configure(state="disabled")
        self.add_hint.configure(text="正在识别并获取主播信息…", text_color=C_MUTED)
        def _done(res, err):
            self.add_btn.configure(state="normal")
            if err:
                self.add_hint.configure(text=err, text_color="#dc2626")
                return
            ok, msg = res
            self.add_hint.configure(text=msg, text_color="#16a34a" if ok else "#dc2626")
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
            ctk.CTkLabel(self.anchor_scroll, text="暂无符合条件的主播。在上方输入 UID 或链接添加，或切换筛选条件。",
                         font=(FONT, 13), text_color=C_MUTED).pack(pady=40)
            return

        for idx, a in enumerate(filtered):
            self._build_anchor_card(a, idx == 0, idx == len(filtered) - 1)

    def _build_anchor_card(self, a: dict, is_first: bool, is_last: bool):
        uid = a["uid"]
        card = self._card(self.anchor_scroll)
        card.pack(fill="x", pady=5, padx=2)
        card.grid_columnconfigure(2, weight=1)

        # 头像
        disp_name = a.get("custom_name") or a.get("name") or f"UID {uid}"
        av = self._get_avatar_ctk(uid, disp_name, a.get("face") or "")
        ctk.CTkLabel(card, image=av, text="").grid(row=0, column=0, rowspan=2, padx=(14, 12), pady=12)

        # 名称与 ID
        ctk.CTkLabel(card, text=disp_name, font=(FONT, 14, "bold"), text_color=C_TEXT, anchor="w").grid(
            row=0, column=1, sticky="sw", padx=(0, 8), pady=(12, 0)
        )
        ctk.CTkLabel(card, text=f"UID {uid}  ·  房间 {a['room_id']}", font=(FONT, 11), text_color=C_MUTED).grid(
            row=1, column=1, sticky="nw", padx=(0, 8), pady=(2, 12)
        )

        # 状态徽标与标题
        ls = a["live_status"] if a["enabled"] else -2
        if ls == -2:
            pill_bg, pill_fg, pill_txt = ("#e2e8f0", "#475569"), ("#334155", "#cbd5e1"), "已暂停"
        else:
            p = STATUS_PILL.get(a["live_status"], STATUS_PILL[-1])
            pill_bg, pill_fg = (p[0], p[1]), (p[2], p[3])
            pill_txt = STATUS_TEXT.get(a["live_status"], "未知")
        badge = ctk.CTkLabel(card, text=f" {pill_txt} ", font=(FONT, 11, "bold"), fg_color=pill_bg, text_color=pill_fg, corner_radius=8)
        badge.grid(row=0, column=2, sticky="nw", padx=(4, 8), pady=(13, 0))

        title_box = ctk.CTkFrame(card, fg_color="transparent")
        title_box.grid(row=0, column=3, rowspan=2, sticky="nsew", padx=(0, 8))
        ctk.CTkLabel(title_box, text=a.get("title") or "（暂无直播标题）", font=(FONT, 13), text_color=C_TEXT,
                     wraplength=430, justify="left").pack(anchor="w", pady=(12, 2))
        if a["live_status"] == 1 and a["last_start_ts"]:
            dur = now_dur(a["last_start_ts"])
            tinfo = f"本场已播 {dur} · 开播于 {time.strftime('%H:%M:%S', time.localtime(a['last_start_ts']))}"
        elif a["live_status"] == 1 and a["session_first_seen"]:
            tinfo = f"本场已播约 {now_dur(a['session_first_seen'])}（按检测时间）"
        else:
            sess = self.db.list_sessions(uid=uid, limit=1)
            tinfo = f"最近开播 {fmt_ts(sess[0]['api_start_ts'] or sess[0]['first_detected_ts'])}" if sess else "尚未监测到开播记录"
        ctk.CTkLabel(title_box, text=tinfo, font=(FONT, 11), text_color=C_MUTED).pack(anchor="w", pady=(0, 10))

        # 开关与操作按钮
        right = ctk.CTkFrame(card, fg_color="transparent")
        right.grid(row=0, column=4, rowspan=2, sticky="e", padx=(4, 12), pady=10)
        sw_row = ctk.CTkFrame(right, fg_color="transparent")
        sw_row.pack(anchor="e", pady=(0, 6))
        en_var = tk.BooleanVar(value=bool(a["enabled"]))
        nt_var = tk.BooleanVar(value=bool(a["notify_start"]))
        ctk.CTkSwitch(sw_row, text="监控", variable=en_var, width=68, font=(FONT, 11),
                      command=lambda u=uid, v=en_var: self._set_anchor_field(u, "enabled", 1 if v.get() else 0)).pack(side="left", padx=(0, 8))
        ctk.CTkSwitch(sw_row, text="通知", variable=nt_var, width=68, font=(FONT, 11),
                      command=lambda u=uid, v=nt_var: self._set_anchor_field(u, "notify_start", 1 if v.get() else 0)).pack(side="left")

        btn_row = ctk.CTkFrame(right, fg_color="transparent")
        btn_row.pack(anchor="e")
        self._btn(btn_row, "↑", lambda u=uid: self._move(u, -1), width=30).pack(side="left", padx=1)
        self._btn(btn_row, "↓", lambda u=uid: self._move(u, 1), width=30).pack(side="left", padx=1)
        self._btn(btn_row, "直播间", lambda r=a["room_id"], u=uid: self._open_live_room(r, u), width=56).pack(side="left", padx=1)
        self._btn(btn_row, "编辑", lambda row=a: self._edit_anchor_dialog(row), width=46).pack(side="left", padx=1)
        self._btn(btn_row, "删除", lambda u=uid, n=disp_name: self._delete_anchor(u, n), width=46).pack(side="left", padx=1)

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
        win.geometry("420x250")
        win.transient(self.root)
        ctk.CTkLabel(win, text=f"UID {row['uid']} · 房间 {row['room_id']}", font=(FONT, 12), text_color=C_MUTED).pack(pady=(20, 6))
        ctk.CTkLabel(win, text="备注昵称（留空则自动同步主播 B 站昵称）", font=(FONT, 13), text_color=C_TEXT).pack(anchor="w", padx=24)
        entry = ctk.CTkEntry(win, width=360, font=(FONT, 13))
        entry.insert(0, row.get("custom_name") or "")
        entry.pack(padx=24, pady=(6, 12))
        nt_var = tk.BooleanVar(value=bool(row["notify_start"]))
        ctk.CTkSwitch(win, text="发送开播通知", variable=nt_var, font=(FONT, 12)).pack(anchor="w", padx=24)
        def _save():
            self.db.update_anchor(row["uid"], {"custom_name": entry.get().strip(), "notify_start": 1 if nt_var.get() else 0})
            self._last_anchor_sig = None
            self._refresh_anchors(True)
            win.destroy()
        self._btn(win, "保存", _save, primary=True).pack(pady=16)

    # ---------------- 3. 直播历史 ----------------
    def _build_history_page(self) -> ctk.CTkFrame:
        f = ctk.CTkFrame(self.container, fg_color="transparent")
        f.grid_rowconfigure(2, weight=1)
        f.grid_columnconfigure(0, weight=1)

        bar = self._card(f)
        bar.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        inner = ctk.CTkFrame(bar, fg_color="transparent")
        inner.pack(fill="x", padx=14, pady=12)
        ctk.CTkLabel(inner, text="主播：", font=(FONT, 12), text_color=C_TEXT).pack(side="left")
        self.hist_anchor_menu = ctk.CTkOptionMenu(inner, values=["全部"], width=190, font=(FONT, 12), command=lambda v: self._refresh_history(True))
        self.hist_anchor_menu.pack(side="left", padx=(0, 14))
        ctk.CTkLabel(inner, text="日期：", font=(FONT, 12), text_color=C_TEXT).pack(side="left")
        self.hist_date_entry = ctk.CTkEntry(inner, placeholder_text="YYYY-MM-DD（留空全部）", width=170, font=(FONT, 12))
        self.hist_date_entry.pack(side="left", padx=(0, 6))
        self._btn(inner, "今天", lambda: self._set_hist_today(0)).pack(side="left", padx=2)
        self._btn(inner, "全部日期", lambda: self._clear_hist_date()).pack(side="left", padx=2)
        self._btn(inner, "导出 CSV", self._export_history_csv, primary=True).pack(side="right")

        note = ctk.CTkLabel(f, text="说明：仅记录本程序实际运行期间监测到的场次，不伪造未监控期间的历史；接口实际开播时间与程序检测时间分开展示。",
                            font=(FONT, 11), text_color=C_MUTED, anchor="w")
        note.grid(row=1, column=0, sticky="w", pady=(0, 6))

        box = self._card(f)
        box.grid(row=2, column=0, sticky="nsew")
        cols = ("name", "status", "api_start", "det_start", "det_end", "dur", "basis", "notified")
        self.hist_tree = ttk.Treeview(box, columns=cols, show="headings")
        heads = {
            "name": ("主播", 110), "status": ("状态", 70), "api_start": ("接口实际开播时间", 150),
            "det_start": ("程序首次检测开播", 150), "det_end": ("程序确认下播时间", 150),
            "dur": ("直播时长", 90), "basis": ("时长依据", 90), "notified": ("开播已通知", 80),
        }
        for k, (t, w) in heads.items():
            self.hist_tree.heading(k, text=t)
            self.hist_tree.column(k, width=w, anchor="center", stretch=(k in ("name",)))
        sb = ttk.Scrollbar(box, orient="vertical", command=self.hist_tree.yview)
        self.hist_tree.configure(yscrollcommand=sb.set)
        self.hist_tree.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=8)
        sb.pack(side="right", fill="y", pady=8, padx=(0, 8))

        self.hist_count_lbl = ctk.CTkLabel(f, text="", font=(FONT, 11), text_color=C_MUTED)
        self.hist_count_lbl.grid(row=3, column=0, sticky="w", pady=(6, 0))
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
        for r in rows:
            if r["end_detected_ts"] is not None:
                dur = fmt_dur(r["duration_sec"])
            else:
                dur = f"{now_dur(r['api_start_ts'] or r['first_detected_ts'])}（进行中）"
            self.hist_tree.insert("", "end", values=(
                r["name"], "直播中" if r["end_detected_ts"] is None else "已下播",
                fmt_ts(r["api_start_ts"]) if r["api_start_ts"] else "无（按检测）",
                fmt_ts(r["first_detected_ts"]), fmt_ts(r["end_detected_ts"]) if r["end_detected_ts"] else "-",
                dur, "接口开播时间" if r["duration_basis"] == "api" else "程序检测时间",
                "是" if r["notified"] else "否",
            ))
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
    def _build_pushes_page(self) -> ctk.CTkFrame:
        f = ctk.CTkFrame(self.container, fg_color="transparent")
        f.grid_rowconfigure(1, weight=1)
        f.grid_columnconfigure(0, weight=1)

        bar = self._card(f)
        bar.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        inner = ctk.CTkFrame(bar, fg_color="transparent")
        inner.pack(fill="x", padx=14, pady=12)
        self.push_only_failed = tk.BooleanVar(value=False)
        ctk.CTkSwitch(inner, text="仅看失败 / 部分成功 / 重试中", variable=self.push_only_failed,
                      font=(FONT, 12), command=lambda: self._refresh_pushes(True)).pack(side="left", padx=(0, 16))
        self._btn(inner, "刷新", lambda: self._refresh_pushes(True)).pack(side="left", padx=3)
        self._btn(inner, "查看详情", self._show_selected_push_detail).pack(side="left", padx=3)
        self._btn(inner, "重发选中通知", self._resend_selected_push, primary=True).pack(side="right", padx=3)
        self._btn(inner, "重发全部失败通知", self._resend_all_failed).pack(side="right", padx=3)

        box = self._card(f)
        box.grid(row=1, column=0, sticky="nsew")
        cols = ("time", "type", "name", "title", "status", "attempts", "msg")
        self.push_tree = ttk.Treeview(box, columns=cols, show="headings")
        heads = {
            "time": ("发送时间", 140), "type": ("类型", 80), "name": ("主播/来源", 110),
            "title": ("通知标题", 230), "status": ("结果", 90), "attempts": ("尝试", 50), "msg": ("结果说明 / 失败原因", 320),
        }
        for k, (t, w) in heads.items():
            self.push_tree.heading(k, text=t)
            self.push_tree.column(k, width=w, anchor="center" if k in ("type", "status", "attempts") else "w",
                                  stretch=(k in ("title", "msg")))
        sb = ttk.Scrollbar(box, orient="vertical", command=self.push_tree.yview)
        self.push_tree.configure(yscrollcommand=sb.set)
        self.push_tree.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=8)
        sb.pack(side="right", fill="y", pady=8, padx=(0, 8))
        self.push_tree.bind("<Double-1>", lambda e: self._show_selected_push_detail())

        ctk.CTkLabel(f, text="标记 [测试] 的为手动测试通知；模拟状态触发的通知也会标注来源。手动重发开播通知沿用同一通知 ID，不会在 iPhone 上重复叠加。",
                     font=(FONT, 11), text_color=C_MUTED).grid(row=2, column=0, sticky="w", pady=(6, 0))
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
        for r in rows:
            tag = "[测试] " if r["type"] == "test" else ("[模拟] " if r["is_simulated"] else "")
            self.push_tree.insert("", "end", iid=str(r["id"]), values=(
                time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["created_at"])),
                tmap.get(r["type"], r["type"]), r["name"], tag + r["title"],
                smap.get(r["status"], r["status"]), f"{r['attempts']}/{r['max_attempts']}",
                r["detail"] or r["last_error"] or ("已送达" if r["status"] == "success" else "-"),
            ))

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
        win.geometry("600x480")
        win.transient(self.root)
        txt = ctk.CTkTextbox(win, font=(FONT, 12), wrap="word")
        txt.pack(fill="both", expand=True, padx=16, pady=(16, 8))
        info = (
            f"时间：{fmt_ts(n['created_at'])}\n类型：{n['type']}    状态：{n['status']}    尝试次数：{n['attempts']}\n"
            f"标题：{n['title']}\n跳转链接：{n['url']}\n分组：{n['group_name']}    铃声：{n['sound'] or '默认'}    级别：{n['level']}\n"
            f"正文：\n{n['body']}\n\n设备结果摘要：{n['detail']}\n最近错误：{n['last_error'] or '无'}"
        )
        txt.insert("1.0", info)
        txt.configure(state="disabled")
        self._btn(win, "重新发送此通知", lambda: (self.db.retry_notification(nid, float(self.cfg.get("push_ttl_minutes", 15)) * 60, 4), win.destroy(), self._refresh_pushes(True)),
                  primary=True).pack(pady=(0, 14))

    # ---------------- 5. 程序设置 ----------------
    def _build_settings_page(self) -> ctk.CTkFrame:
        f = ctk.CTkFrame(self.container, fg_color="transparent")
        f.grid_rowconfigure(0, weight=1)
        f.grid_columnconfigure(0, weight=1)

        top_bar = ctk.CTkFrame(f, fg_color="transparent")
        top_bar.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        self.settings_save_msg = ctk.CTkLabel(top_bar, text="", font=(FONT, 12), text_color="#16a34a")
        self.settings_save_msg.pack(side="left")
        self._btn(top_bar, "保存全部设置", self._save_settings, primary=True).pack(side="right")

        self.settings_scroll = ctk.CTkScrollableFrame(f, fg_color="transparent", corner_radius=0)
        self.settings_scroll.grid(row=1, column=0, sticky="nsew")
        self.settings_scroll.grid_columnconfigure(0, weight=1)
        # f 需要两行：修改 grid 权重
        f.grid_rowconfigure(0, weight=0)
        f.grid_rowconfigure(1, weight=1)

        # --- 卡片 1：Bark 推送 ---
        c1 = self._card(self.settings_scroll)
        c1.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        ctk.CTkLabel(c1, text="Bark 推送配置", font=(FONT, 15, "bold"), text_color=C_TEXT).pack(anchor="w", padx=20, pady=(16, 8))
        r = ctk.CTkFrame(c1, fg_color="transparent")
        r.pack(fill="x", padx=20, pady=4)
        ctk.CTkLabel(r, text="服务器地址", font=(FONT, 12), width=110, anchor="w").pack(side="left")
        self.set_bark_server = ctk.CTkEntry(r, width=340, font=(FONT, 12))
        self.set_bark_server.pack(side="left", padx=(8, 12))
        self.set_bark_icon = tk.BooleanVar(value=True)
        ctk.CTkSwitch(r, text="使用主播头像图标", variable=self.set_bark_icon, font=(FONT, 12)).pack(side="left", padx=6)
        self.set_bark_archive = tk.BooleanVar(value=True)
        ctk.CTkSwitch(r, text="保存到 Bark 历史", variable=self.set_bark_archive, font=(FONT, 12)).pack(side="left", padx=6)

        key_card = ctk.CTkFrame(c1, fg_color=C_CARD_ALT, corner_radius=8)
        key_card.pack(fill="x", padx=20, pady=8)
        self.key_store_hint = ctk.CTkLabel(key_card, text="", font=(FONT, 11), text_color=C_MUTED)
        self.key_store_hint.pack(anchor="w", padx=12, pady=(8, 4))
        self.key_list_frame = ctk.CTkFrame(key_card, fg_color="transparent")
        self.key_list_frame.pack(fill="x", padx=10)
        addk = ctk.CTkFrame(key_card, fg_color="transparent")
        addk.pack(fill="x", padx=10, pady=(4, 10))
        self.new_key_entry = ctk.CTkEntry(addk, placeholder_text="粘贴 Bark APP 中的 Key（支持添加多个设备）", width=340, font=(FONT, 12), show="*")
        self.new_key_entry.pack(side="left", padx=(0, 8))
        self._btn(addk, "添加密钥", self._add_bark_key, primary=True).pack(side="left", padx=4)
        self._btn(addk, "一键发送测试推送", self._send_test_bark).pack(side="left", padx=8)
        self.bark_test_hint = ctk.CTkLabel(key_card, text="", font=(FONT, 11), text_color=C_MUTED)
        self.bark_test_hint.pack(anchor="w", padx=12, pady=(0, 10))

        # --- 卡片 2：通知样式 ---
        c2 = self._card(self.settings_scroll)
        c2.grid(row=1, column=0, sticky="ew", pady=(0, 12))
        ctk.CTkLabel(c2, text="通知样式", font=(FONT, 15, "bold"), text_color=C_TEXT).pack(anchor="w", padx=20, pady=(16, 6))
        r1 = ctk.CTkFrame(c2, fg_color="transparent")
        r1.pack(fill="x", padx=20, pady=6)
        ctk.CTkLabel(r1, text="通知铃声", font=(FONT, 12), width=100, anchor="w").pack(side="left")
        self.set_sound = ctk.CTkEntry(r1, width=180, placeholder_text="留空为默认铃声", font=(FONT, 12))
        self.set_sound.pack(side="left", padx=(8, 6))
        sound_menu = ctk.CTkOptionMenu(r1, values=COMMON_SOUNDS, width=180, font=(FONT, 11),
                                       command=lambda v: (self.set_sound.delete(0, "end"), self.set_sound.insert(0, "" if v.startswith("默认") else v)))
        sound_menu.set("常用铃声选择")
        sound_menu.pack(side="left", padx=(0, 20))
        ctk.CTkLabel(r1, text="通知级别", font=(FONT, 12), width=70, anchor="w").pack(side="left")
        self.set_level = ctk.CTkOptionMenu(r1, values=list(LEVEL_LABELS.values()), width=230, font=(FONT, 11))
        self.set_level.pack(side="left", padx=8)

        r2 = ctk.CTkFrame(c2, fg_color="transparent")
        r2.pack(fill="x", padx=20, pady=(4, 16))
        ctk.CTkLabel(r2, text="分组方式", font=(FONT, 12), width=100, anchor="w").pack(side="left")
        self.set_group_mode = ctk.CTkOptionMenu(r2, values=list(GROUP_MODE_LABELS.values()), width=200, font=(FONT, 11))
        self.set_group_mode.pack(side="left", padx=(8, 16))
        ctk.CTkLabel(r2, text="分组名称", font=(FONT, 12)).pack(side="left")
        self.set_group_name = ctk.CTkEntry(r2, width=200, font=(FONT, 12))
        self.set_group_name.pack(side="left", padx=8)

        # --- 卡片 3：检测与通知开关 ---
        c3 = self._card(self.settings_scroll)
        c3.grid(row=2, column=0, sticky="ew", pady=(0, 12))
        ctk.CTkLabel(c3, text="检测与通知行为", font=(FONT, 15, "bold"), text_color=C_TEXT).pack(anchor="w", padx=20, pady=(16, 6))
        num_row = ctk.CTkFrame(c3, fg_color="transparent")
        num_row.pack(fill="x", padx=20, pady=8)
        self.set_num_entries = {}
        for key, label, w in [
            ("interval_sec", "检测间隔(秒)", 90), ("catchup_window_minutes", "补发窗口(分钟)", 90),
            ("offline_confirm_count", "下播确认次数", 70), ("min_renotify_minutes", "最短重推间隔(分)", 70),
        ]:
            ctk.CTkLabel(num_row, text=label, font=(FONT, 12)).pack(side="left", padx=(8, 4))
            e = ctk.CTkEntry(num_row, width=w, font=(FONT, 12))
            e.pack(side="left", padx=(0, 12))
            self.set_num_entries[key] = e

        grid_sw = ctk.CTkFrame(c3, fg_color="transparent")
        grid_sw.pack(fill="x", padx=16, pady=(4, 16))
        grid_sw.columnconfigure((0, 1, 2), weight=1)
        self.set_switches = {}
        sw_defs = [
            ("notify_offline", "下播通知（默认关）"),
            ("notify_title_change", "直播标题变更通知（默认关）"),
            ("notify_on_first_add", "首次添加正在直播也推送（默认关）"),
            ("catchup_after_downtime", "停机期间新开播补发通知（默认开）"),
            ("notify_fault", "持续异常故障 Bark 提醒（默认关）"),
            ("notify_recovery", "异常恢复 Bark 提醒（默认关）"),
        ]
        for i, (k, label) in enumerate(sw_defs):
            var = tk.BooleanVar(value=False)
            s = ctk.CTkSwitch(grid_sw, text=label, variable=var, font=(FONT, 12))
            s.grid(row=i // 2, column=i % 2, sticky="w", padx=8, pady=8)
            self.set_switches[k] = var

        # --- 卡片 4：系统与数据 ---
        c4 = self._card(self.settings_scroll)
        c4.grid(row=3, column=0, sticky="ew", pady=(0, 24))
        ctk.CTkLabel(c4, text="系统与维护", font=(FONT, 15, "bold"), text_color=C_TEXT).pack(anchor="w", padx=20, pady=(16, 8))

        sr = ctk.CTkFrame(c4, fg_color="transparent")
        sr.pack(fill="x", padx=20, pady=6)
        self.autostart_var = tk.BooleanVar(value=False)
        self.autostart_sw = ctk.CTkSwitch(sr, text="开机/登录自启（任务计划程序，静默后台）", variable=self.autostart_var,
                                          font=(FONT, 12), command=self._toggle_autostart)
        self.autostart_sw.pack(side="left", padx=(0, 24))
        ctk.CTkLabel(sr, text="日志保留天数", font=(FONT, 12)).pack(side="left", padx=(10, 4))
        self.set_log_days = ctk.CTkEntry(sr, width=70, font=(FONT, 12))
        self.set_log_days.pack(side="left", padx=(0, 24))
        ctk.CTkLabel(sr, text="主题", font=(FONT, 12)).pack(side="left", padx=(10, 4))
        self.theme_seg = ctk.CTkSegmentedButton(sr, values=list(THEME_LABELS.values()), font=(FONT, 12),
                                                command=lambda lbl: self.apply_theme(THEME_REV.get(lbl, "System")))
        self.theme_seg.pack(side="left", padx=8)

        io_row = ctk.CTkFrame(c4, fg_color="transparent")
        io_row.pack(fill="x", padx=20, pady=(8, 20))
        self._btn(io_row, "导入配置", self._import_config).pack(side="left", padx=(0, 10))
        self._btn(io_row, "导出配置（不含密钥）", self._export_config_no_secret).pack(side="left", padx=(0, 10))
        self._btn(io_row, "导出完整备份（含密钥）", self._export_config_with_secret).pack(side="left", padx=(0, 10))
        self._btn(io_row, "查看/刷新自启状态", self._refresh_autostart_state).pack(side="left", padx=(0, 10))
        return f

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
            # 首次进入时填充；若用户正在编辑则不覆盖未保存输入
            self._populate_settings_values()
        self.key_store_hint.configure(
            text=f"密钥存储方式：Windows 凭据管理器（后端 {self.secrets.backend}），明文不会写入 config.json。已配置 {len(self.secrets.get_keys())} 台设备。"
        )

    def _refresh_key_list(self):
        for w in list(self.key_list_frame.winfo_children()):
            w.destroy()
        keys = self.secrets.get_keys()
        if not keys:
            ctk.CTkLabel(self.key_list_frame, text="尚未添加 Bark 密钥", font=(FONT, 11), text_color=C_MUTED).pack(anchor="w", pady=2)
            return
        for idx, k in enumerate(keys):
            row = ctk.CTkFrame(self.key_list_frame, fg_color="transparent")
            row.pack(fill="x", pady=2)
            ctk.CTkLabel(row, text=f"设备 {idx + 1}：{key_label(k)}", font=(FONT, 12), text_color=C_TEXT).pack(side="left")
            self._btn(row, "移除", lambda i=idx: self._remove_bark_key(i), width=60).pack(side="right")

    def _add_bark_key(self):
        k = self.new_key_entry.get().strip()
        if not k:
            return
        if len(k) < 8:
            self.bark_test_hint.configure(text="该 Key 看起来太短，请检查是否完整复制", text_color="#dc2626")
            return
        self.secrets.add_key(k)
        self.new_key_entry.delete(0, "end")
        self._refresh_key_list()
        self.bark_test_hint.configure(text=f"已安全保存密钥（{key_label(k)}）", text_color="#16a34a")

    def _remove_bark_key(self, index: int):
        self.secrets.remove_key(index)
        self._refresh_key_list()

    def _send_test_bark(self):
        if not self.secrets.get_keys():
            msg = "尚未添加 Bark 密钥，请先在上方添加后再测试。"
            if self._current_page == "程序设置":
                self.bark_test_hint.configure(text=msg, text_color="#dc2626")
            else:
                self.ov_op_hint.configure(text=msg, text_color="#dc2626")
                messagebox.showwarning("Bark 测试", msg)
            return
        self.engine.cfg.save({"bark_server": self._current_bark_server_val()})
        nid = self.engine.send_test_bark()
        hint = "测试通知已加入发送队列，正在等待发送结果…"
        if self._current_page == "程序设置":
            self.bark_test_hint.configure(text=hint, text_color=C_MUTED)
        else:
            self.ov_op_hint.configure(text=hint, text_color=C_MUTED)
        deadline = time.time() + 25
        def _poll():
            n = self.db.get_notification(nid)
            if n and n["status"] in ("success", "failed", "partial"):
                txt = f"真实推送测试成功：已送达 {n['detail']}（请查看 iPhone 通知）" if n["status"] == "success" else f"推送未完全成功（{n['status']}）：{n['last_error'] or n['detail']}"
                color = "#16a34a" if n["status"] == "success" else "#dc2626"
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
        self.settings_save_msg.configure(text="设置已保存并即时生效 ✓", text_color="#16a34a")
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
                self.bark_test_hint.configure(text=f"自启设置失败：{err or (res[1] if res else '')}", text_color="#dc2626")
            else:
                self.bark_test_hint.configure(text=res[1], text_color="#16a34a")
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
        self.settings_save_msg.configure(text=msg, text_color="#16a34a" if ok else "#dc2626")

    # ---------------- 顶部与通用动作 ----------------
    def _check_now(self):
        self.engine.request_check_now()
        if self._current_page == "监控概览":
            self.ov_op_hint.configure(text="已请求立即检测（正在后台执行）…", text_color=C_MUTED)
        self.root.after(800, lambda: self.refresh_current_page(force=True))

    def _toggle_pause(self):
        self.engine.toggle_paused()
        self._refresh_sidebar()

    def _open_config_dir(self):
        os.startfile(self.paths["home"])


def now_dur(start_ts: float) -> str:
    return fmt_dur(max(0.0, time.time() - start_ts))
