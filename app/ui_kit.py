"""纯 Tkinter 现代桌面 UI 组件库（无 ttk 原生灰色外观）。

组件全部基于 tk.Frame / tk.Canvas 自绘：
- Button / IconButton：圆角实色、描边与幽灵按钮
- Entry：圆角 1px 描边输入框（聚焦高亮、占位文字）
- Switch / Segmented / MenuSelect：统一视觉的开关、分段器与下拉弹层
- SmoothScroll：5px 细悬浮圆角滚动条 + 惯性平滑滚轮
- DataTable：固定表头 + 精确像素列宽 + 分页 + 悬停/选中行
"""
from __future__ import annotations

import math
import queue
import tkinter as tk
import tkinter.font as tkfont
import weakref

from functools import lru_cache
from PIL import Image, ImageDraw, ImageTk
from .ui_icons import icon_image

SCALE = 1.0
FONTS = None
PALETTE: dict = {}

_FONT_CACHE: dict = {}
_IMG_CACHE: dict = {}
_CTX_GEN = 0
_CELL_RECYCLE = None  # 当前正在重绘的单元格复用上下文（_CellRecycler）


def set_context(scale: float, fonts, palette: dict):
    global SCALE, FONTS, PALETTE, _CTX_GEN
    SCALE = float(scale)
    FONTS = fonts
    PALETTE = palette
    _CTX_GEN += 1
    _FONT_CACHE.clear()


def S(v: float) -> int:
    return int(round(float(v) * SCALE))


def C(key: str) -> str:
    return PALETTE.get(key, "#000000")


def F(size: float, weight: str = "regular", mono: bool = False):
    key = (size, weight, mono)
    if key not in _FONT_CACHE:
        _FONT_CACHE[key] = tkfont.Font(font=FONTS.f(size, weight, mono))
    return _FONT_CACHE[key]


def font_tuple(size: float, weight: str = "regular", mono: bool = False):
    return FONTS.f(size, weight, mono)


def measure(text: str, font_spec) -> int:
    f = font_spec if isinstance(font_spec, tkfont.Font) else F(*font_spec) if isinstance(font_spec, tuple) and len(font_spec) == 3 and isinstance(font_spec[0], (int, float)) else None
    if f is None:
        f = tkfont.Font(font=font_spec)
    return f.measure(str(text or ""))


def fit_text(text: str, font_spec, max_px: int) -> str:
    text = str(text or "")
    f = font_spec if isinstance(font_spec, tkfont.Font) else F(*font_spec)
    if max_px <= 12:
        return ""
    full_w = f.measure(text)
    if full_w <= max_px:
        return text
    ell = "…"
    ell_w = f.measure(ell)
    target = max(8, max_px - ell_w - 2)
    n = len(text)
    # 先按整串平均字宽保守估算切点，再线性微调，比二分十几次 measure 快 3 倍以上
    est = max(1, min(n, int(n * (target / max(1, full_w)) * 0.95)))
    while est > 1 and f.measure(text[:est]) > target:
        step = max(1, est // 8)
        est = max(1, est - step)
    while est < n and f.measure(text[:est + 1]) <= target:
        est += 1
    return text[:est] + ell


def parent_bg(widget) -> str:
    try:
        return str(widget.cget("bg"))
    except Exception:
        return C("surface")


def _pil_hex_rgba(h: str, alpha: int = 255):
    h = str(h or "#000000").lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), int(alpha))


def _lerp_hex(c1: str, c2: str, t: float) -> str:
    a = _pil_hex_rgba(c1)
    b = _pil_hex_rgba(c2)
    t = max(0.0, min(1.0, float(t)))
    return "#%02x%02x%02x" % tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


def _pil_downsample(im, size):
    """预乘 Alpha 后缩小再还原，避免透明区黑像素导致圆角边缘出现深色/白色毛边。"""
    w, h = max(1, int(size[0])), max(1, int(size[1]))
    return im.convert("RGBa").resize((w, h), Image.Resampling.LANCZOS).convert("RGBA")


@lru_cache(maxsize=768)
def pil_rr(w, h, r, fill, outline=None, ow=1.0):
    """4x 超采样抗锯齿圆角矩形（RGBA 透明底）。缓存纯 PIL 对象，不跨控件共享 Tcl PhotoImage。"""
    w, h = max(1, int(round(w))), max(1, int(round(h)))
    r = max(0.0, min(float(r), w / 2.0, h / 2.0))
    if r < 0.8 and not outline:
        return Image.new("RGBA", (w, h), _pil_hex_rgba(fill))
    ss = 4
    W, H = w * ss, h * ss
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(im, "RGBA")
    box = [0, 0, W - 1, H - 1]
    if outline:
        d.rounded_rectangle(box, radius=r * ss, fill=_pil_hex_rgba(fill),
                            outline=_pil_hex_rgba(outline), width=max(1, int(round(float(ow) * ss))))
    else:
        d.rounded_rectangle(box, radius=r * ss, fill=_pil_hex_rgba(fill))
    return _pil_downsample(im, (w, h))


@lru_cache(maxsize=256)
def pil_circle(d_px, color):
    """8x 超采样抗锯齿正圆，用于小状态圆点。"""
    d_px = max(2, int(round(d_px)))
    ss = 8
    S_ = d_px * ss
    im = Image.new("RGBA", (S_, S_), (0, 0, 0, 0))
    d = ImageDraw.Draw(im, "RGBA")
    d.ellipse([0, 0, S_ - 1, S_ - 1], fill=_pil_hex_rgba(color))
    return _pil_downsample(im, (d_px, d_px))


@lru_cache(maxsize=512)
def pil_switch(w, h, t_pct, dark, primary, on_primary, thumb):
    """开关轨道+滑块一体 4x 超采样渲染；t_pct 0(关)~100(开)，支持颜色与位置平滑插值。"""
    w, h = max(4, int(round(w))), max(4, int(round(h)))
    t = max(0.0, min(1.0, t_pct / 100.0))
    ss = 4
    im = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))
    d = ImageDraw.Draw(im, "RGBA")
    # 逻辑外框 38x24：轨道占 x=1..37、y=2..22（宽 36、高 20 逻辑单位）
    u_x = (w * ss) / 38.0
    u_y = (h * ss) / 24.0
    x0, x1 = 1.0 * u_x, 37.0 * u_x
    y0, y1 = 2.0 * u_y, 22.0 * u_y
    th = y1 - y0
    u = th / 20.0
    inset = 3.0 * u
    kr = th / 2.0 - inset  # 滑块半径：轨道内上下各留 3 单位净空
    cy = (y0 + y1) / 2.0
    cx_off = x0 + inset + kr
    cx_on = x1 - inset - kr
    cx = cx_off + (cx_on - cx_off) * t

    track_color = _lerp_hex(thumb, primary, t)
    d.rounded_rectangle([x0, y0, x1, y1], radius=th / 2.0, fill=_pil_hex_rgba(track_color))

    # 滑块柔和投影（限制在轨道内部混合，alpha 不穿透轨道）
    ov = Image.new("RGBA", im.size, (0, 0, 0, 0))
    od = ImageDraw.Draw(ov, "RGBA")
    od.ellipse([cx - kr, cy - kr + 0.55 * u, cx + kr, cy + kr + 0.55 * u], fill=(0, 0, 0, int(30 * (1.0 if dark else 0.75))))
    im = Image.alpha_composite(im, ov)
    d = ImageDraw.Draw(im, "RGBA")
    off_knob = "#FFFFFF"
    on_knob = on_primary
    knob_color = _lerp_hex(off_knob, on_knob, t)
    d.ellipse([cx - kr, cy - kr, cx + kr, cy + kr], fill=_pil_hex_rgba(knob_color))
    return _pil_downsample(im, (w, h))


def pil_surface_corner_patch(size_px: int, radius_px: float, fill: str, outer: str):
    """主画布左上角圆角小贴片（固定极小尺寸、纯 RGB 不透明）。

    画布自身背景色设为 surface，只有左上角 16px 圆角外侧需要露出 shell 色，
    因此只需一块 size_px 见方的小贴片，窗口缩放时完全不需要重绘整张画布大图。
    """
    k = max(4, int(size_px))
    ss = 4
    K = k * ss
    R = max(0.0, min(float(radius_px), k)) * ss
    im = Image.new("RGB", (K, K), _pil_hex_rgba(fill)[:3])
    if R >= 1.0:
        d = ImageDraw.Draw(im)
        # 左上角圆弧外侧区域填 outer(shell) 色；圆心位于 (R, R)
        pts = [(0.0, 0.0), (R, 0.0)]
        for i in range(65):
            ang = math.radians(-90.0 - 90.0 * i / 64.0)
            pts.append((R + R * math.cos(ang), R + R * math.sin(ang)))
        pts.append((0.0, 0.0))
        d.polygon(pts, fill=_pil_hex_rgba(outer)[:3])
        # 超采样边缘后缩小为清晰 RGB（无 alpha 通道，杜绝透明叠底）
        small = im.resize((k, k), Image.Resampling.LANCZOS)
        return small
    return im.resize((k, k), Image.Resampling.LANCZOS)


def canvas_set_img(c: tk.Canvas, item_id, x, y, pil_im, anchor="nw"):
    """先更新 Canvas 图像项再返回新的 PhotoImage 引用，保证旧引用释放时不会误删仍在显示的 Tcl 图像。"""
    ph = ImageTk.PhotoImage(pil_im)
    if item_id is None:
        item_id = c.create_image(x, y, anchor=anchor, image=ph)
    else:
        c.itemconfigure(item_id, image=ph, state="normal")
        c.coords(item_id, x, y)
    return item_id, ph


def round_window_corners(win, dark=False):
    """让 Windows 11 DWM 给无边框 Toplevel（模态框、下拉弹层）套上原生圆角裁剪。"""
    try:
        import ctypes
        from ctypes import wintypes
        win.update_idletasks()
        hwnd = wintypes.HWND(win.winfo_id())
        dwm = ctypes.windll.dwmapi
        pref = ctypes.c_int(2)  # DWMWCP_ROUND
        dwm.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref))
        dark_v = ctypes.c_int(1 if dark else 0)
        dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark_v), ctypes.sizeof(dark_v))
    except Exception:
        pass


def rr_points(x1, y1, x2, y2, r):
    r = max(0.0, min(float(r), abs(x2 - x1) / 2.0, abs(y2 - y1) / 2.0))
    if r < 0.5:
        return [x1, y1, x2, y1, x2, y2, x1, y2]
    pts = []
    corners = [
        (x2 - r, y1 + r, -90, 0),
        (x2 - r, y2 - r, 0, 90),
        (x1 + r, y2 - r, 90, 180),
        (x1 + r, y1 + r, 180, 270),
    ]
    for cx, cy, a0, a1 in corners:
        for i in range(5):
            a = math.radians(a0 + (a1 - a0) * i / 4.0)
            pts.extend([cx + r * math.cos(a), cy + r * math.sin(a)])
    return pts


def draw_rr(c: tk.Canvas, item_id, x1, y1, x2, y2, r, **kw):
    pts = rr_points(x1, y1, x2, y2, r)
    if item_id is None:
        return c.create_polygon(*pts, **kw)
    c.coords(item_id, *pts)
    c.itemconfigure(item_id, **kw)
    return item_id


def set_tooltip(widget, text: str):
    """可重复调用的 Tooltip 绑定：复用已存在的 Tooltip 实例，避免 add='+' 绑定叠加泄漏。"""
    tip = getattr(widget, "_tooltip_obj", None)
    if tip is not None:
        tip.set_text(text)
        return tip
    tip = Tooltip(widget, text)
    widget._tooltip_obj = tip
    return tip


class _CellRecycler:
    """DataTable 单元格重绘期间的控件复用器：优先按类型复用旧控件，仅清理未复用的旧控件。"""

    def __init__(self, cells):
        self.cells = list(cells)
        self._pool = {id(c): list(c.winfo_children()) for c in self.cells}
        self._cur = {id(c): 0 for c in self.cells}
        self._pool_ids = {str(w) for c in self.cells for w in self._pool.get(id(c), [])}
        self.claimed = set()

    def claim(self, parent, pred):
        key = id(parent)
        lst = self._pool.get(key, [])
        i = self._cur.get(key, 0)
        for j in range(i, len(lst)):
            w = lst[j]
            try:
                if w.winfo_exists() and pred(w):
                    self._cur[key] = j + 1
                    self.claimed.add(str(w))
                    return w
            except Exception:
                continue
        self._cur[key] = len(lst)
        return None

    def track(self, widget):
        self.claimed.add(str(widget))

    def cleanup_unclaimed(self):
        for c in self.cells:
            try:
                for w in list(c.winfo_children()):
                    wid = str(w)
                    if wid in self._pool_ids and wid not in self.claimed:
                        w.destroy()
            except Exception:
                pass


def _recycle_claim(parent, pred):
    rec = _CELL_RECYCLE
    if rec is not None:
        return rec.claim(parent, pred)
    return None


def _recycle_track(widget):
    if _CELL_RECYCLE is not None:
        _CELL_RECYCLE.track(widget)


class Tooltip:
    # 进程内全部提示浮层注册表（弱引用，随控件销毁自动回收）
    _ALL = weakref.WeakSet()
    _SUPPRESSED = False

    def __init__(self, widget, text: str, delay: int = 420):
        self.w = widget
        self.text = text
        self.delay = delay
        self._job = None
        self.tip = None
        widget._tooltip_obj = self
        Tooltip._ALL.add(self)
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    @classmethod
    def hide_all(cls):
        """立即隐藏所有已弹出的提示浮层（窗口缩放/移动/隐藏/切页前调用）。"""
        for tip in tuple(cls._ALL):
            try:
                tip._hide()
            except Exception:
                pass

    @classmethod
    def set_suppressed(cls, flag: bool):
        """交互期间抑制弹出并清掉已有浮层，防止提示条残留挡住界面元素。"""
        cls._SUPPRESSED = bool(flag)
        if cls._SUPPRESSED:
            cls.hide_all()

    def set_text(self, text: str):
        self.text = text

    def _schedule(self, _e=None):
        self._cancel()
        if self.text:
            self._job = self.w.after(self.delay, self._show)

    def _cancel(self):
        if self._job is not None:
            try:
                self.w.after_cancel(self._job)
            except Exception:
                pass
            self._job = None

    def _show(self):
        self._job = None
        if Tooltip._SUPPRESSED or self.tip is not None or not self.text:
            return
        try:
            if not self.w.winfo_ismapped():
                return
            tip = tk.Toplevel(self.w)
            self.tip = tip
            tip.overrideredirect(True)
            # 归属主窗口层级：跟随主窗口 Z 序，绝不 -topmost 钉死在所有窗口之上
            tip.transient(self.w)
            round_window_corners(tip, dark=True)
            outer = tk.Frame(tip, bg="#2A2B2E", bd=0)
            outer.pack(fill="both", expand=True, padx=1, pady=1)
            tk.Label(outer, text=self.text, font=F(11.5), bg="#1F2024", fg="#F5F5F7",
                     padx=S(10), pady=S(6), justify="left", wraplength=S(420)).pack()
            tip.update_idletasks()
            x = self.w.winfo_rootx() + S(8)
            y = self.w.winfo_rooty() + self.w.winfo_height() + S(8)
            # 防止超出当前屏幕右下边缘
            sw, sh = self.w.winfo_screenwidth(), self.w.winfo_screenheight()
            if x + tip.winfo_reqwidth() > sw - 12:
                x = max(8, sw - tip.winfo_reqwidth() - 16)
            if y + tip.winfo_reqheight() > sh - 40:
                y = self.w.winfo_rooty() - tip.winfo_reqheight() - S(8)
            tip.geometry(f"+{int(x)}+{int(y)}")
        except Exception:
            self.tip = None

    def _hide(self, _e=None):
        self._cancel()
        if self.tip is not None:
            try:
                self.tip.destroy()
            except Exception:
                pass
            self.tip = None


class Button(tk.Canvas):
    def __init__(self, master, text="", command=None, kind="secondary", icon=None,
                 width=None, height=34, font_size=13, weight=None, tooltip=None):
        self._kind = kind
        self._text = text
        self._command = command
        self._icon_name = icon
        self._state_enabled = True
        self._auto_w = width is None
        self._h_logical = height
        self._font = F(font_size, weight or ("medium" if kind == "primary" else "regular"))
        self._w_logical = width or 90
        self._hover = False
        super().__init__(master, bg=parent_bg(master), highlightthickness=0, bd=0,
                         cursor="hand2", height=S(height))
        self._poly = None
        self._icon_item = None
        self._text_item = None
        self._compute_width()
        super().configure(width=S(self._w_logical), height=S(height))
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonRelease-1>", self._on_click)
        self._last_cfg_size = (0, 0)
        self._draw_sig = None
        self.bind("<Configure>", self._on_configure)
        if tooltip:
            Tooltip(self, tooltip)

    def _compute_width(self):
        if not self._auto_w:
            return
        tw = self._font.measure(self._text or "")
        iw = S(16) + S(7) if self._icon_name else 0
        self._w_logical = max(64, int(round((tw + iw + S(30)) / SCALE)))

    def _on_configure(self, e):
        sz = (int(e.width), int(e.height))
        if e.width < 8 or sz == self._last_cfg_size:
            return
        self._last_cfg_size = sz
        self._redraw()

    def _colors(self):
        kind = self._kind
        if kind == "primary":
            return C("primary"), (C("primary_hover") if self._hover else C("primary")), C("on_primary"), None
        if kind == "secondary":
            return (C("hover") if self._hover else C("surface")), C("border3") if self._hover else C("border2"), C("text"), None
        if kind == "soft":
            return (C("active") if self._hover else C("subtle")), C("active") if self._hover else C("subtle"), C("text"), None
        if kind == "danger_ghost":
            return (C("danger_soft") if self._hover else parent_bg(self.master)), (C("danger_soft") if self._hover else parent_bg(self.master)), C("red"), None
        # ghost
        pbg = parent_bg(self.master)
        return (C("hover") if self._hover else pbg), (C("hover") if self._hover else pbg), C("text"), None

    def _redraw(self):
        bg, border, fg, _ = self._colors()
        if not self._state_enabled:
            fg = C("text3")
            bg = C("subtle") if self._kind == "primary" else bg
        w, h = self.winfo_width(), self.winfo_height()
        if w < 8 or h < 8:
            w, h = S(self._w_logical), S(self._h_logical)
        pbg = parent_bg(self.master)
        sig = (w, h, bg, border, fg, pbg, self._text, self._icon_name, self._state_enabled)
        if sig == self._draw_sig:
            return
        self._draw_sig = sig
        super().configure(bg=pbg)
        if bg == pbg and not border:
            # 幽灵态直接透出父背景，避免任何矩形色差缝
            if self._poly is not None:
                self.itemconfigure(self._poly, state="hidden")
        else:
            self._poly, self._bg_photo_ref = canvas_set_img(
                self, self._poly, 0, 0, pil_rr(w, h, S(8), bg, outline=border, ow=1.0))
            self.tag_lower(self._poly)
        icon_sz = S(15)
        iw = icon_sz if self._icon_name else 0
        gap = S(7) if self._icon_name and self._text else 0
        tw = self._font.measure(self._text or "") if self._text else 0
        total = iw + gap + tw
        x = max(S(10), int((w - total) / 2))
        if self._icon_name:
            im = ImageTk.PhotoImage(icon_image(self._icon_name, fg, max(12, icon_sz)))
            self._icon_photo_ref = im
            if self._icon_item is None:
                self._icon_item = self.create_image(x + icon_sz / 2, h / 2, image=im)
            else:
                self.itemconfigure(self._icon_item, image=im, state="normal")
                self.coords(self._icon_item, x + icon_sz / 2, h / 2)
        else:
            if self._icon_item is not None:
                self.delete(self._icon_item)
                self._icon_item = None
        if self._text:
            tx = x + iw + gap if self._icon_name else w / 2
            anchor = "w" if self._icon_name else "center"
            if self._text_item is None:
                self._text_item = self.create_text(tx, h / 2, text=self._text, font=self._font, fill=fg, anchor=anchor)
            else:
                self.itemconfigure(self._text_item, text=self._text, fill=fg, font=self._font, anchor=anchor)
                self.coords(self._text_item, tx, h / 2)
        elif self._text_item is not None:
            self.delete(self._text_item)
            self._text_item = None

    def set(self, text=None, state=None, kind=None):
        changed = False
        if text is not None and text != self._text:
            self._text = text
            self._compute_width()
            super().configure(width=S(self._w_logical))
            changed = True
        if state is not None:
            en = state in ("normal", True)
            if en != self._state_enabled:
                self._state_enabled = en
                super().configure(cursor="hand2" if self._state_enabled else "arrow")
                changed = True
        if kind is not None and kind != self._kind:
            self._kind = kind
            changed = True
        if changed:
            self._redraw()

    configure = set
    config = set

    def _on_enter(self, _e):
        self._hover = True
        self._redraw()

    def _on_leave(self, _e):
        self._hover = False
        self._redraw()

    def _on_click(self, e):
        if not self._state_enabled:
            return
        if 0 <= e.x <= (self.winfo_width() or 999) and 0 <= e.y <= (self.winfo_height() or 999) and self._command:
            self._command()


class IconButton(tk.Canvas):
    def __init__(self, master, icon, command=None, size=30, icon_size=16, tooltip=None,
                 color_key="text2", hover_bg=None, hover_fg=None, rounded=8, square_hover=False):
        self._icon = icon
        self._command = command
        self._size = size
        self._icon_size = icon_size
        self._color_key = color_key
        self._hover_bg = hover_bg
        self._hover_fg = hover_fg
        self._rounded = rounded
        self._hover = False
        super().__init__(master, bg=parent_bg(master), width=S(size), height=S(size),
                         highlightthickness=0, bd=0, cursor="hand2")
        self._poly = None
        self._img_item = None
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonRelease-1>", self._on_click)
        self._last_cfg_size = (int(self.winfo_width()), int(self.winfo_height()))
        self._draw_sig = None
        self.bind("<Configure>", self._on_configure)
        self._redraw()
        if tooltip:
            Tooltip(self, tooltip)

    def _on_configure(self, e):
        sz = (int(e.width), int(e.height))
        if e.width < 8 or sz == self._last_cfg_size:
            return
        self._last_cfg_size = sz
        self._redraw()

    def _redraw(self):
        pbg = parent_bg(self.master)
        if self._hover:
            bg = self._hover_bg or C("hover")
        else:
            bg = pbg
        fg = (self._hover_fg if (self._hover and self._hover_fg) else
              C(self._color_key) if self._color_key in PALETTE else self._color_key)
        w, h = self.winfo_width(), self.winfo_height()
        if w < 8 or h < 8:
            w = h = S(self._size)
        sig = (w, h, bg, pbg, fg, self._icon)
        if sig == self._draw_sig:
            return
        self._draw_sig = sig
        super().configure(bg=pbg)
        if bg == pbg:
            if self._poly is not None:
                self.itemconfigure(self._poly, state="hidden")
        else:
            self._poly, self._bg_photo_ref = canvas_set_img(
                self, self._poly, 0, 0, pil_rr(w, h, S(self._rounded), bg))
            self.tag_lower(self._poly)
        im = ImageTk.PhotoImage(icon_image(self._icon, fg, S(self._icon_size)))
        self._icon_photo_ref = im
        if self._img_item is None:
            self._img_item = self.create_image(w / 2, h / 2, image=im)
        else:
            self.itemconfigure(self._img_item, image=im)
            self.coords(self._img_item, w / 2, h / 2)

    def set_icon(self, icon):
        if icon != self._icon:
            self._icon = icon
            self._redraw()

    def _on_enter(self, _e):
        self._hover = True
        self._redraw()

    def _on_leave(self, _e):
        self._hover = False
        self._redraw()

    def _on_click(self, e):
        if 0 <= e.x <= self.winfo_width() and 0 <= e.y <= self.winfo_height() and self._command:
            self._command()


class Entry(tk.Canvas):
    def __init__(self, master, placeholder="", width=None, height=36, font_size=13,
                 justify="left", command=None):
        super().__init__(master, bg=parent_bg(master), highlightthickness=0, bd=0,
                         height=S(height), width=S(width) if width else 120)
        self._placeholder = placeholder or ""
        self._ph_on = False
        self._cmd = command
        self._font = F(font_size)
        self._poly = None
        self.entry = tk.Entry(self, font=self._font, bd=0, highlightthickness=0,
                             bg=C("surface"), fg=C("text"),
                             relief="flat", justify=justify, insertwidth=1)
        self._draw_frame(C("border2"))
        self.entry.place(x=S(12), y=0, relheight=1.0, height=-S(6), relwidth=1.0, width=-S(24))
        self.entry.bind("<FocusIn>", self._on_focus_in)
        self.entry.bind("<FocusOut>", self._on_focus_out)
        self.entry.bind("<KeyRelease>", self._on_key)
        self.bind("<Button-1>", lambda e: self.entry.focus_set())
        self._show_placeholder()
        self.bind("<Configure>", self._on_cfg)

    def _draw_frame(self, border=None):
        w, h = self.winfo_width(), self.winfo_height()
        if w < 8 or h < 8:
            w = self.winfo_reqwidth() or S(120)
            h = self.winfo_reqheight() or S(36)
        bc = border or (C("accent") if self.entry == self.focus_get() else C("border2"))
        sig = (int(w), int(h), str(bc))
        if getattr(self, "_frame_sig", None) == sig and self._poly is not None:
            return
        self._frame_sig = sig
        self._poly, self._bg_photo_ref = canvas_set_img(
            self, self._poly, 0, 0, pil_rr(w, h, S(8), C("surface"), outline=bc, ow=1.0))
        self.entry.place_configure(x=S(11), y=0, relheight=1.0, height=-S(6), relwidth=1.0, width=-S(22))

    def _on_cfg(self, e):
        bg = C("surface")
        fg = C("text3") if (self._ph_on or (self._placeholder and self.entry.get() == self._placeholder)) else C("text")
        if str(self.entry.cget("bg")) != bg:
            self.entry.configure(bg=bg)
        if str(self.entry.cget("fg")) != fg:
            self.entry.configure(fg=fg)
        self._draw_frame(C("accent") if self.entry == self.focus_get() else C("border2"))

    def _show_placeholder(self):
        if self._placeholder and not self.entry.get():
            self._ph_on = True
            self.entry.configure(fg=C("text3"))
            self.entry.insert(0, self._placeholder)

    def _on_focus_in(self, _e):
        self._draw_frame(C("accent"))
        if self._ph_on:
            self.entry.delete(0, "end")
            self._ph_on = False
            self.entry.configure(fg=C("text"))

    def _on_focus_out(self, _e):
        self._draw_frame(C("border2"))
        self._show_placeholder()

    def _on_key(self, e):
        if self._ph_on:
            return
        if self._cmd:
            self._cmd()

    def bind(self, seq, func=None, add=None):
        if seq == "<Configure>" or func is None:
            return super().bind(seq, func, add=add) if func is not None else super().bind(seq)
        return self.entry.bind(seq, func, add=add)

    def get(self) -> str:
        return "" if self._ph_on else self.entry.get()

    def set(self, text):
        self.entry.configure(bg=C("surface"))
        self.entry.delete(0, "end")
        self._ph_on = False
        if text:
            self.entry.insert(0, str(text))
            self.entry.configure(fg=C("text"))
        else:
            self._show_placeholder()

    def insert(self, pos, text):
        if self._ph_on:
            self.entry.delete(0, "end")
            self._ph_on = False
            self.entry.configure(fg=C("text"))
        self.entry.insert(pos, text)

    def delete(self, first, last=None):
        self.entry.delete(first, last)
        if not self.entry.get() and self._placeholder:
            self.after_idle(self._show_placeholder)


class Switch(tk.Canvas):
    def __init__(self, master, value=False, command=None):
        self._value = bool(value)
        self._command = command
        self._t = 1.0 if self._value else 0.0
        self._anim_job = None
        self._img_item = None
        self._photo_ref = None
        super().__init__(master, bg=parent_bg(master), width=S(38), height=S(24),
                         highlightthickness=0, bd=0, cursor="hand2")
        self._redraw()
        self.bind("<ButtonRelease-1>", self._toggle)
        self._last_cfg_size = (0, 0)
        self.bind("<Configure>", self._on_configure)
        self.bind("<Destroy>", self._on_destroy)

    def _is_dark_pal(self) -> bool:
        try:
            h = C("surface").lstrip("#")
            r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
            return (0.299 * r + 0.587 * g + 0.114 * b) < 128
        except Exception:
            return False

    def _on_configure(self, e):
        sz = (int(e.width), int(e.height))
        if e.width < 8 or sz == self._last_cfg_size:
            return
        self._last_cfg_size = sz
        self._draw_at(self._t)

    def _draw_at(self, t: float):
        bg = parent_bg(self.master)
        w, h = self.winfo_width(), self.winfo_height()
        if w < 8 or h < 8:
            w, h = S(38), S(24)
        sig = (int(w), int(h), int(round(t * 100)), self._is_dark_pal(), str(bg), self._value, str(C("primary")), str(C("thumb")))
        if getattr(self, "_draw_sig", None) == sig and self._img_item is not None:
            return
        self._draw_sig = sig
        super().configure(bg=bg)
        im = pil_switch(w, h, int(round(t * 100)), self._is_dark_pal(),
                        C("primary"), C("on_primary"), C("thumb"))
        self._img_item, self._photo_ref = canvas_set_img(self, self._img_item, w / 2, h / 2, im, anchor="center")

    def _redraw(self):
        self._t = 1.0 if self._value else 0.0
        self._draw_at(self._t)

    def _cancel_anim(self):
        if self._anim_job is not None:
            try:
                self.after_cancel(self._anim_job)
            except Exception:
                pass
            self._anim_job = None

    def _on_destroy(self, _e=None):
        self._cancel_anim()

    def get(self) -> bool:
        return self._value

    def set(self, v, fire=False, animate=False):
        self._value = bool(v)
        target = 1.0 if self._value else 0.0
        self._cancel_anim()
        if animate:
            import time as _time
            t0 = self._t
            start_ms = _time.monotonic()
            dur_ms = 95.0

            def step():
                if not self.winfo_exists():
                    return
                elapsed = (_time.monotonic() - start_ms) * 1000.0
                p = max(0.0, min(1.0, elapsed / dur_ms))
                ease = 1.0 - (1.0 - p) ** 3
                self._t = t0 + (target - t0) * ease
                self._draw_at(self._t)
                if p < 1.0:
                    self._anim_job = self.after(16, step)
                else:
                    self._anim_job = None
            step()
        else:
            self._t = target
            self._draw_at(self._t)
        if fire and self._command:
            self._command(self._value)

    def _toggle(self, _e=None):
        self.set(not self._value, fire=True, animate=True)

class Segmented(tk.Canvas):
    def __init__(self, master, values, default=None, command=None, font_size=12.5, height=33):
        self.values = list(values)
        self._value = default if default in self.values else (self.values[0] if self.values else "")
        self._command = command
        self._font = F(font_size, "medium")
        self._font_reg = F(font_size)
        self._height = height
        widths = []
        for v in self.values:
            tw = self._font.measure(v)
            widths.append(max(S(52), tw + S(24)))
        self._widths = widths
        total_w = sum(widths) + S(6)
        super().__init__(master, bg=parent_bg(master), width=total_w, height=S(height),
                         highlightthickness=0, bd=0, cursor="hand2")
        self._base = None
        self._active_pill = None
        self._texts = []
        self._hover_idx = -1
        self.bind("<ButtonRelease-1>", self._click)
        self.bind("<Motion>", self._motion)
        self.bind("<Leave>", self._leave)
        self._redraw()

    def _redraw(self):
        super().configure(bg=parent_bg(self.master))
        w = sum(self._widths) + S(6)
        h = S(self._height)
        pad = S(3)
        self._base, self._base_photo = canvas_set_img(
            self, self._base, 0, 0, pil_rr(w, h, S(9), C("subtle")), anchor="nw")
        x = pad
        for i, v in enumerate(self.values):
            sw = self._widths[i]
            cx = x + sw / 2
            fg = C("text") if v == self._value else C("text2")
            fnt = self._font if v == self._value else self._font_reg
            if len(self._texts) <= i:
                self._texts.append(self.create_text(cx, h / 2, text=v, font=fnt, fill=fg))
            else:
                self.itemconfigure(self._texts[i], text=v, font=fnt, fill=fg)
                self.coords(self._texts[i], cx, h / 2)
            x += sw
        idx = self.values.index(self._value) if self._value in self.values else 0
        ax1 = pad + sum(self._widths[:idx])
        ax2 = ax1 + self._widths[idx]
        pw, ph_ = max(2, ax2 - ax1), max(2, h - 2 * pad)
        self._active_pill, self._pill_photo = canvas_set_img(
            self, self._active_pill, ax1, pad, pil_rr(pw, ph_, S(7), C("surface"), outline=C("border2"), ow=1.0),
            anchor="nw")
        if self._base is not None:
            self.tag_raise(self._active_pill, self._base)
        for t in self._texts:
            self.tag_raise(t, self._active_pill)

    def _click(self, e):
        pad = S(3)
        if e.x < pad or e.x > sum(self._widths) + pad:
            return
        x = pad
        for i, sw in enumerate(self._widths):
            if x <= e.x <= x + sw:
                self.set(self.values[i], fire=True)
                return
            x += sw

    def _motion(self, e):
        pad = S(3)
        x = pad
        idx = -1
        for i, sw in enumerate(self._widths):
            if x <= e.x <= x + sw:
                idx = i
                break
            x += sw
        if idx != self._hover_idx:
            self._hover_idx = idx

    def _leave(self, _e):
        self._hover_idx = -1

    def get(self):
        return self._value

    def set(self, value, fire=False):
        if value not in self.values:
            return
        self._value = value
        self._redraw()
        if fire and self._command:
            self._command(value)

    def configure(self, **kw):
        if "values" in kw:
            self.values = list(kw.pop("values"))
            fnt = self._font
            widths = [max(S(52), fnt.measure(v) + S(24)) for v in self.values]
            self._widths = widths
            if self._value not in self.values and self.values:
                self._value = self.values[0]
            super().configure(width=sum(widths) + S(6), height=S(self._height))
        if kw:
            super().configure(**kw)
        self._redraw()


class MenuSelect(tk.Canvas):
    def __init__(self, master, values, default=None, width=200, command=None, font_size=13):
        self.values = list(values)
        self._value = default if default in self.values else (self.values[0] if self.values else "")
        self._command = command
        self._width = width
        self._font = F(font_size)
        self._hover = False
        self._popup = None
        super().__init__(master, bg=parent_bg(master), width=S(width), height=S(34),
                         highlightthickness=0, bd=0, cursor="hand2")
        self._poly = None
        self._txt = None
        self._chev = None
        self.bind("<Enter>", self._enter)
        self.bind("<Leave>", self._leave)
        self.bind("<ButtonRelease-1>", self._open_popup)
        self._redraw()

    def _redraw(self):
        super().configure(bg=parent_bg(self.master))
        w, h = self.winfo_width(), self.winfo_height()
        if w < 20:
            w = S(self._width)
        if h < 10:
            h = S(34)
        self._poly, self._bg_photo_ref = canvas_set_img(
            self, self._poly, 0, 0, pil_rr(w, h, S(8), C("surface"), outline=C("border3") if self._hover else C("border2"), ow=1.0))
        self.tag_lower(self._poly)
        txt = fit_text(self._value, self._font, w - S(44))
        if self._txt is None:
            self._txt = self.create_text(S(12), h / 2, text=txt, font=self._font, fill=C("text"), anchor="w")
        else:
            self.itemconfigure(self._txt, text=txt)
            self.coords(self._txt, S(12), h / 2)
        im = ImageTk.PhotoImage(icon_image("chev_down", C("text3"), S(14)))
        self._chev_photo_ref = im
        if self._chev is None:
            self._chev = self.create_image(w - S(16), h / 2, image=im)
        else:
            self.itemconfigure(self._chev, image=im)
            self.coords(self._chev, w - S(16), h / 2)

    def _enter(self, _e):
        self._hover = True
        self._redraw()

    def _leave(self, _e):
        self._hover = False
        self._redraw()

    def configure(self, **kw):
        if "values" in kw:
            self.values = list(kw.pop("values"))
            if self._value not in self.values and self.values:
                self._value = self.values[0]
            self._redraw()
        if kw:
            super().configure(**kw)

    def cget(self, key):
        if key == "values":
            return tuple(self.values)
        return super().cget(key)

    def get(self):
        return self._value

    def set(self, value):
        self._value = str(value)
        self._redraw()

    def _open_popup(self, _e=None):
        if self._popup is not None:
            self._close_popup()
            return
        self._redraw()
        root = self.winfo_toplevel()
        pop = tk.Toplevel(self)
        self._popup = pop
        pop.overrideredirect(True)
        pop.attributes("-topmost", True)
        pop.configure(bg=C("border2"))
        is_dark_p = False
        try:
            hh = C("surface").lstrip("#")
            is_dark_p = (0.299 * int(hh[0:2], 16) + 0.587 * int(hh[2:4], 16) + 0.114 * int(hh[4:6], 16)) < 128
        except Exception:
            pass
        round_window_corners(pop, dark=is_dark_p)
        holder = tk.Frame(pop, bg=C("surface"), padx=S(4), pady=S(4))
        holder.pack(fill="both", expand=True, padx=1, pady=1)

        max_tw = max([self._font.measure(v) for v in self.values] + [S(80)])
        pw = min(max(S(self._width), max_tw + S(54)), S(360))

        def close(*_):
            if self._popup is pop:
                self._popup = None
            try:
                pop.grab_release()
            except Exception:
                pass
            try:
                pop.destroy()
            except Exception:
                pass

        for v in self.values:
            sel = (v == self._value)
            lbl = tk.Label(
                holder,
                text=(f"✓  {v}" if sel else f"    {v}"),
                font=F(13, "medium") if sel else F(13),
                bg=C("subtle") if sel else C("surface"),
                fg=C("accent") if sel else C("text"),
                anchor="w", justify="left", padx=S(10), pady=S(8),
            )
            lbl.pack(fill="x")

            def on_enter(_ev, l=lbl):
                l.configure(bg=C("hover"))

            def on_leave(_ev, l=lbl, val=v):
                l.configure(bg=C("subtle") if val == self._value else C("surface"))

            def on_pick(_ev, val=v):
                self.set(val)
                close()
                if self._command:
                    self._command(val)
                return "break"

            lbl.bind("<Enter>", on_enter)
            lbl.bind("<Leave>", on_leave)
            lbl.bind("<Button-1>", on_pick)

        pop.update_idletasks()
        ph = pop.winfo_reqheight()
        max_h = S(330)
        if ph > max_h:
            # 保持简洁：限制高度（常用选项均小于该高度）
            pass
        x = self.winfo_rootx()
        y = self.winfo_rooty() + self.winfo_height() + S(4)
        # 显示器工作区边缘防溢出
        try:
            import ctypes
            u = ctypes.windll.user32
            class RECT(ctypes.Structure):
                _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long), ("r", ctypes.c_long), ("b", ctypes.c_long)]
            # 找当前鼠标所在显示器工作区
            pt_x, pt_y = int(self.winfo_pointerx()), int(self.winfo_pointery())
            mon = u.MonitorFromPoint(ctypes.c_long(pt_x) | (ctypes.c_ulong(pt_y & 0xFFFFFFFF) << 32 & 0), 1) if False else None
            # 简化：若底部超出屏幕高度则向上弹出
            sh = root.winfo_screenheight()
            if y + min(ph, max_h) > sh - 40:
                y = self.winfo_rooty() - min(ph, max_h) - S(4)
        except Exception:
            pass
        pop.geometry(f"{int(pw)}x{int(min(ph, max_h))}+{int(x)}+{int(y)}")
        pop.bind("<Button-1>", close)
        pop.bind("<Escape>", close)
        pop.bind("<FocusOut>", lambda _ev: pop.after(80, lambda: close() if pop.winfo_exists() and pop.focus_get() is None else None))
        try:
            pop.focus_set()
            pop.grab_set()
        except Exception:
            pass


def is_descendant(root_w, maybe_child) -> bool:
    w = maybe_child
    while w is not None:
        if w == root_w:
            return True
        w = getattr(w, "master", None)
    return False


def bind_row_hover(rf, on_change, on_click=None, on_double=None):
    """给行容器及全部后代绑定悬停（忽略行内子控件间移动）与点击事件。"""
    def _inside():
        w = rf.winfo_containing(rf.winfo_pointerx(), rf.winfo_pointery())
        return is_descendant(rf, w)

    def enter(_e):
        on_change(True)

    def leave(_e):
        rf.after(25, lambda: on_change(False) if rf.winfo_exists() and not _inside() else None)

    def click(_e):
        if on_click:
            on_click()
        return None

    def dbl(_e):
        if on_double:
            on_double()
        return "break"

    rf.bind("<Enter>", enter)
    rf.bind("<Leave>", leave)
    if on_click:
        rf.bind("<Button-1>", click)
    if on_double:
        rf.bind("<Double-1>", dbl)
    for ch in rf.winfo_children():
        ch.bind("<Enter>", enter)
        ch.bind("<Leave>", leave)
        if on_click:
            ch.bind("<Button-1>", click)
        if on_double:
            ch.bind("<Double-1>", dbl)
        bind_row_hover(ch, on_change, on_click, on_double)


class SmoothScroll(tk.Frame):
    """5px 细悬浮滚动条 + 惯性平滑滚轮的垂直滚动容器。"""

    def __init__(self, master, bg=None, gutter=12):
        bg = bg or C("surface")
        super().__init__(master, bg=bg)
        self._bg = bg
        self._gutter = gutter
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0, yscrollincrement=1)
        self.canvas.pack(fill="both", expand=True)
        self.inner = tk.Frame(self.canvas, bg=bg)
        self._win = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self._thumb_photo_ref = None
        self._thumb, self._thumb_photo_ref = canvas_set_img(
            self.canvas, None, 0, 0, pil_rr(max(2, S(5)), 30, min(S(2.5), S(2.5)), C("thumb")), anchor="nw")
        self.canvas.itemconfigure(self._thumb, state="hidden")
        self._thumb_box = (0, 0, 0, 0)
        self._cur_px = 0.0
        self._target_px = 0.0
        self._anim_job = None
        self._drag = None

        self.canvas.bind("<Configure>", self._on_canvas_cfg)
        self.inner.bind("<Configure>", self._on_inner_cfg)
        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_motion)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)

    def _on_canvas_cfg(self, _e):
        cw = max(50, self.canvas.winfo_width())
        self.canvas.itemconfigure(self._win, width=max(40, cw - S(self._gutter)))
        self._update_region()
        self._sync_thumb()

    def _on_inner_cfg(self, _e):
        self._update_region()
        self._sync_thumb()

    def _total_h(self) -> int:
        return max(self.inner.winfo_reqheight(), self.canvas.winfo_height(), 1)

    def max_scroll(self) -> float:
        return float(max(0, self._total_h() - self.canvas.winfo_height()))

    def _update_region(self):
        cw = max(50, self.canvas.winfo_width() - S(self._gutter))
        th = max(self.inner.winfo_reqheight(), self.canvas.winfo_height())
        self.canvas.configure(scrollregion=(0, 0, cw, th))

    def _sync_thumb(self):
        ch = self.canvas.winfo_height()
        total = self._total_h()
        if total <= ch + 2 or ch < 20:
            if self.canvas.itemcget(self._thumb, "state") != "hidden":
                self.canvas.itemconfigure(self._thumb, state="hidden")
            self._thumb_box = (0, 0, 0, 0)
            self._thumb_sig = None
            return
        if self.canvas.itemcget(self._thumb, "state") != "normal":
            self.canvas.itemconfigure(self._thumb, state="normal")
        cw = self.canvas.winfo_width()
        margin_y = S(6)
        track_h = max(20, ch - margin_y * 2)
        th = max(S(28), track_h * ch / total)
        frac = max(0.0, min(1.0, self.canvas.yview()[0] if total > ch else 0.0))
        top = margin_y + (track_h - th) * frac
        x2 = cw - S(4)
        x1 = x2 - S(5)
        self._thumb_box = (x1, top, x2, top + th)
        tw_px = max(2, int(round(x2 - x1)))
        th_px = max(6, int(round(th)))
        sig = (tw_px, th_px, int(round(x1)), int(round(top)))
        if getattr(self, "_thumb_sig", None) == sig:
            return
        self._thumb_sig = sig
        self._thumb, self._thumb_photo_ref = canvas_set_img(
            self.canvas, self._thumb, x1, top, pil_rr(tw_px, th_px, min(S(2.5), tw_px / 2.0), C("thumb")), anchor="nw")
        self.canvas.tag_raise(self._thumb)

    def wheel(self, delta):
        ms = self.max_scroll()
        if ms <= 0:
            return False
        step = -float(delta) * 0.82 * SCALE
        # 单次大滚轮适度封顶，触控板小步进保持线性
        if abs(step) > S(170):
            step = S(170) if step > 0 else -S(170)
        target = max(0.0, min(ms, self._target_px + step))
        if abs(target - self._target_px) < 0.5 and abs(target - self._cur_px) < 1:
            return False
        self._target_px = target
        self._cur_px = self._current_from_view() if self._anim_job is None else self._cur_px
        if self._anim_job is None:
            self._anim_job = self.after(16, self._anim)
        return True

    def _current_from_view(self) -> float:
        return float(self.canvas.yview()[0]) * self._total_h()

    def _anim(self):
        self._anim_job = None
        ms = self.max_scroll()
        self._target_px = max(0.0, min(ms, self._target_px))
        diff = self._target_px - self._cur_px
        if abs(diff) < 0.7:
            self._cur_px = self._target_px
        else:
            self._cur_px += diff * 0.38
        total = self._total_h()
        self.canvas.yview_moveto(max(0.0, self._cur_px) / max(total, 1))
        self._sync_thumb()
        if abs(self._target_px - self._cur_px) >= 0.7:
            self._anim_job = self.after(16, self._anim)

    def scroll_to_top(self):
        self._cur_px = self._target_px = 0.0
        self.canvas.yview_moveto(0.0)
        self._sync_thumb()

    def _on_press(self, e):
        cw = self.canvas.winfo_width()
        if e.x < cw - S(18):
            return
        x1, y1, x2, y2 = self._thumb_box
        if y1 - 4 <= e.y <= y2 + 4 and self._thumb_box != (0, 0, 0, 0):
            self._drag = (e.y_root, self.canvas.yview()[0] * self._total_h())
        else:
            ms = self.max_scroll()
            page = self.canvas.winfo_height() * 0.85
            self._target_px = self._cur_px = max(0.0, min(ms, self._cur_px + (page if e.y > y2 else -page)))
            total = self._total_h()
            self.canvas.yview_moveto(self._cur_px / max(total, 1))
            self._sync_thumb()

    def _on_motion(self, e):
        if not self._drag:
            return
        start_y, start_px = self._drag
        track_h = max(1.0, self.canvas.winfo_height() - S(12))
        thumb_ratio = track_h / max(track_h, self._total_h())
        px_per_unit = track_h * (1.0 - thumb_ratio) / max(1.0, self.max_scroll())
        # 直接按滚动条轨道比例换算像素位移
        frac_per_px = 1.0 / max(1.0, track_h)
        ms = self.max_scroll()
        new_px = start_px + (e.y_root - start_y) * (ms / max(1.0, track_h * (1 - S(28) / track_h)))
        new_px = max(0.0, min(ms, new_px))
        self._cur_px = self._target_px = new_px
        total = self._total_h()
        self.canvas.yview_moveto(new_px / max(total, 1))
        self._sync_thumb()

    def _on_release(self, _e):
        self._drag = None


class DataTable(tk.Frame):
    """固定表头 + 自绘行 + 分页的数据表。列宽按权重与最小宽度精确分配（行/单元格控件池化复用）。"""

    def __init__(self, master, columns, render_row, row_height=60, page_size=30, on_double=None):
        super().__init__(master, bg=C("surface"))
        self.columns = columns
        self.render_row = render_row
        self.row_h = row_height
        self.page_size = page_size
        self._in_set_rows = False
        self.on_double = on_double
        self.rows = []
        self.page = 0
        self.selected_key = None
        self._key_fn = lambda r, i: r.get("id", i)
        self._row_frames = []       # 当前页可见的行 Frame
        self._row_pool = []         # 全部已创建的行 Frame（分页/刷新只 pack_forget 或原位复用，不销毁）
        self._row_sig_fn = None
        self._last_view_sig = None
        self._col_widths = []

        self.header = tk.Frame(self, bg=C("shell"), height=S(38))
        self.header.pack(fill="x")
        self.header.pack_propagate(False)
        self.header_hairline = tk.Frame(self, bg=C("border2"), height=1)
        self.header_hairline.pack(fill="x")

        self.scroll = SmoothScroll(self, bg=C("surface"))
        self.scroll.pack(fill="both", expand=True)

        self.footer = tk.Frame(self, bg=C("surface"), height=S(44))
        self.footer.pack(fill="x", side="bottom")
        self.footer.pack_propagate(False)
        self.foot_hair = tk.Frame(self, bg=C("border1"), height=1)
        self.foot_hair.pack(fill="x", side="bottom")

        self.count_lbl = tk.Label(self.footer, text="", font=F(12), bg=C("surface"), fg=C("text3"), anchor="w")
        self.count_lbl.pack(side="left", padx=(S(4), 0))

        pg_box = tk.Frame(self.footer, bg=C("surface"))
        pg_box.pack(side="right")
        self.prev_btn = Button(pg_box, text="上一页", kind="ghost", height=28, font_size=12,
                               command=self._prev_page)
        self.prev_btn.pack(side="left", padx=S(3))
        self.page_lbl = tk.Label(pg_box, text="1 / 1", font=F(12, mono=True), bg=C("surface"), fg=C("text2"), width=8)
        self.page_lbl.pack(side="left")
        self.next_btn = Button(pg_box, text="下一页", kind="ghost", height=28, font_size=12,
                               command=self._next_page)
        self.next_btn.pack(side="left", padx=S(3))

        self._relayout_job = None
        self._fit_job = None
        self._resize_active = False
        self._deferred_fit_ps = None
        self._last_layout_dims = (0, 0)
        self.header.bind("<Configure>", self._schedule_relayout, add="+")
        self.scroll.canvas.bind("<Configure>", self._schedule_relayout, add="+")
        self.header_labels = []
        for col in self.columns:
            lbl = tk.Label(self.header, text=col["title"], font=F(12, "medium"), bg=C("shell"),
                           fg=C("text3"), anchor=col.get("align", "w"), bd=0)
            self.header_labels.append(lbl)
        self.empty_frame = tk.Frame(self.scroll.inner, bg=C("surface"))
        self.empty_title = tk.Label(self.empty_frame, text="暂无数据", font=F(14, "medium"),
                                    bg=C("surface"), fg=C("text2"))
        self.empty_sub = tk.Label(self.empty_frame, text="", font=F(12),
                                  bg=C("surface"), fg=C("text3"))
        self.empty_title.pack()
        self.empty_sub.pack(pady=(S(6), 0))

        self.bind("<Destroy>", self._cancel_layout, add="+")

    def _cancel_layout(self, event):
        for job in (self._relayout_job, self._fit_job):
            if job is not None:
                self.after_cancel(job)

    def _schedule_relayout(self, _e=None):
        if self._relayout_job is not None:
            return
        self._relayout_job = self.after(16, self._run_relayout_job)

    def _run_relayout_job(self):
        self._relayout_job = None
        self._relayout()

    def set_key_fn(self, fn):
        self._key_fn = fn

    def set_row_sig_fn(self, fn):
        self._row_sig_fn = fn

    def set_empty_text(self, title, sub=""):
        self.empty_title.configure(text=title)
        self.empty_sub.configure(text=sub)

    def _compute_widths(self, total_w: int) -> list[int]:
        fixed_cols = []
        flex_cols = []
        for i, c in enumerate(self.columns):
            if c.get("fixed"):
                fixed_cols.append((i, S(c["fixed"])))
            else:
                flex_cols.append((i, max(S(48), S(c.get("min", 90))), float(c.get("flex", 1.0))))
        fixed_sum = sum(w for _, w in fixed_cols)
        avail = max(0, total_w - fixed_sum - S(4))
        min_sum = sum(m for _, m, _ in flex_cols)
        widths = {}
        for i, w in fixed_cols:
            widths[i] = w
        if avail >= min_sum:
            extra = avail - min_sum
            wsum = sum(w for _, _, w in flex_cols) or 1.0
            acc = min_sum
            for i, m, fw in flex_cols:
                w = int(round(m + extra * fw / wsum))
                widths[i] = w
                acc += w - m
        else:
            scale = avail / max(1, min_sum)
            for i, m, _ in flex_cols:
                widths[i] = max(36, int(round(m * scale)))
        out = [widths[i] for i in range(len(self.columns))]
        diff = total_w - sum(out)
        if flex_cols and diff:
            out[flex_cols[0][0]] += diff
        return out

    def _relayout(self):
        hw = self.header.winfo_width()
        if hw < 50:
            return
        ch = self.scroll.canvas.winfo_height()
        dims = (int(hw), int(ch))
        if dims != self._last_layout_dims:
            prev_dims = self._last_layout_dims
            self._last_layout_dims = dims
            import time as _t
            now_m = _t.monotonic()
            self._in_continuous_resize = (prev_dims != (0, 0)) and ((now_m - getattr(self, '_last_dim_change_ts', 0.0)) < 0.25)
            self._last_dim_change_ts = now_m
            widths = self._compute_widths(hw - S(self.scroll._gutter))
            widths_changed = (widths != self._col_widths)
            self._col_widths = widths
            if widths_changed:
                x = S(4)
                for i, col in enumerate(self.columns):
                    w = widths[i]
                    lbl = self.header_labels[i]
                    pad_l = S(12)
                    lbl.place_configure(x=x + pad_l, y=0, width=max(20, w - pad_l - S(10)), height=S(38))
                    x += w
                for rf in self._row_frames:
                    self._apply_row_widths(rf, widths)
        if ch >= S(200) and not self._in_set_rows:
            fit_ps = max(3, (ch - S(6)) // max(1, S(self.row_h)))
            if self._resize_active:
                self._deferred_fit_ps = fit_ps
                return
            if fit_ps != self.page_size:
                self.page_size = fit_ps
                if self.rows:
                    if self._fit_job is not None:
                        try:
                            self.after_cancel(self._fit_job)
                        except Exception:
                            pass
                    if getattr(self, '_in_continuous_resize', False):
                        self._fit_job = self.after(200, self._repaginate_fit_debounced)
                    else:
                        self._fit_job = self.after(20, self._repaginate_fit_debounced)

    def set_resize_active(self, active: bool):
        """由主窗口缩放手柄调用：拖拽期间挂起分页重建，松手后按最终高度一次精确适配。"""
        self._resize_active = bool(active)
        if not active:
            if self._fit_job is not None:
                try:
                    self.after_cancel(self._fit_job)
                except Exception:
                    pass
                self._fit_job = None
            self._deferred_fit_ps = None
            self._relayout()
            if self.rows:
                ch = self.scroll.canvas.winfo_height()
                if ch >= S(200):
                    fit_ps = max(3, (ch - S(6)) // max(1, S(self.row_h)))
                    if fit_ps != self.page_size:
                        self.page_size = fit_ps
                        self.set_rows(self.rows, keep_page=True)

    def _repaginate_fit_debounced(self):
        self._fit_job = None
        self._repaginate_fit()

    def _repaginate_fit(self):
        if not self._in_set_rows and self.rows and self.winfo_exists():
            self.set_rows(self.rows, keep_page=True)

    def _row_sig(self, r):
        if self._row_sig_fn is not None:
            try:
                return self._row_sig_fn(r)
            except Exception:
                pass
        try:
            return tuple(sorted((str(k), repr(v)) for k, v in r.items()))
        except Exception:
            return repr(r)

    def _create_row_shell(self):
        rf = tk.Frame(self.scroll.inner, bg=C("surface"), height=S(self.row_h))
        rf.pack(fill="x")
        rf.pack_propagate(False)
        rf._hair = tk.Frame(rf, bg=C("border1"), height=1)
        rf._hair.place(relx=0.0, rely=1.0, x=S(16), relwidth=1.0, width=-S(32), height=1)
        cells = []
        for _ in self.columns:
            cells.append(tk.Frame(rf, bg=C("surface")))
        rf._cells = cells
        rf._row_data = None
        rf._key = None
        rf._content_sig = None
        rf._children_ready = False
        rf._last_col_widths = None
        rf._last_cell_bg = None
        self._apply_row_widths(rf)
        self._row_pool.append(rf)
        return rf

    def _apply_row_widths(self, rf, widths=None):
        if widths is None:
            widths = self._col_widths or self._compute_widths(
                max(600, self.header.winfo_width() - S(self.scroll._gutter)))
        if list(widths) == rf._last_col_widths:
            return
        cx = S(4)
        for i, cf in enumerate(rf._cells):
            if i >= len(widths):
                break
            cf.place_configure(x=cx, width=widths[i], relheight=1.0)
            cx += widths[i]
        rf._last_col_widths = list(widths)

    def set_rows(self, rows, keep_page=True):
        ch_now = self.scroll.canvas.winfo_height()
        if ch_now >= S(200) and not self._in_set_rows:
            self.page_size = max(3, (ch_now - S(6)) // max(1, S(self.row_h)))
        self._in_set_rows = True
        try:
            if not keep_page:
                self.page = 0
            self.rows = rows if hasattr(rows, "__getitem__") else list(rows)
            total_pages = max(1, math.ceil(len(self.rows) / self.page_size))
            self.page = max(0, min(self.page, total_pages - 1))

            start = self.page * self.page_size
            end = min(len(self.rows), start + self.page_size)
            page_items = [(self._key_fn(self.rows[i], i), self.rows[i]) for i in range(start, end)]
            view_sig = (
                self.page_size,
                self.page,
                _CTX_GEN,
                tuple((k, self._row_sig(r)) for k, r in page_items),
            )

            if view_sig != self._last_view_sig:
                n = len(page_items)
                while len(self._row_pool) < n:
                    self._create_row_shell()
                for i, (key, r) in enumerate(page_items):
                    rf = self._row_pool[i]
                    if str(rf.winfo_manager()) != "pack":
                        rf.pack(fill="x")
                    rf._row_data = r
                    rf._key = key
                    self._paint_row(rf)
                for rf in self._row_pool[n:]:
                    if str(rf.winfo_manager()) == "pack":
                        rf.pack_forget()
                self._row_frames = [self._row_pool[i] for i in range(n)]
                self._last_view_sig = view_sig
            else:
                # 数据与页码完全未变：只处理选中态外观，不碰任何行控件内容
                for rf in self._row_frames:
                    self._apply_row_appearance(rf)

            if not self.rows:
                if not self.empty_frame.winfo_ismapped():
                    self.empty_frame.pack(fill="both", expand=True, pady=S(90))
            else:
                if self.empty_frame.winfo_ismapped():
                    self.empty_frame.pack_forget()

            total_pages = max(1, math.ceil(len(self.rows) / self.page_size))
            cnt_txt = f"共 {len(self.rows)} 条记录" + (f" · 第 {self.page + 1} 页" if total_pages > 1 else "")
            pg_txt = f"{self.page + 1} / {total_pages}"
            if self.count_lbl.cget("text") != cnt_txt:
                self.count_lbl.configure(text=cnt_txt)
            if self.page_lbl.cget("text") != pg_txt:
                self.page_lbl.configure(text=pg_txt)
            self.prev_btn.set(state="normal" if self.page > 0 else "disabled")
            self.next_btn.set(state="normal" if self.page < total_pages - 1 else "disabled")
            self.scroll._sync_thumb()
            if self._relayout_job is None:
                self._relayout_job = self.after_idle(self._run_relayout_job)
        finally:
            self._in_set_rows = False

    def _apply_row_appearance(self, rf):
        selected = (rf._key == self.selected_key)
        bg = C("active") if selected else C("surface")
        if rf._last_cell_bg == bg and getattr(rf, "_last_sel_flag", None) == selected:
            return
        rf.configure(bg=bg)
        for cf in rf._cells:
            cf.configure(bg=bg)

        def _walk(w):
            for ch in w.winfo_children():
                try:
                    if isinstance(ch, tk.Label):
                        if ch.cget("bg") in (C("surface"), C("hover"), C("active"), C("shell")):
                            ch.configure(bg=bg)
                    elif getattr(ch, "_follow_parent_bg", False):
                        ch.set_bg(bg)
                except Exception:
                    pass
                _walk(ch)
        _walk(rf)
        rf._last_cell_bg = bg
        rf._last_sel_flag = selected

        rail = getattr(rf, "_rail", None)
        if selected:
            if rail is None:
                rail = tk.Frame(rf, bg=C("primary"))
                rf._rail = rail
            rail.place_configure(x=0, y=S(10), width=S(2.5), height=S(self.row_h - 20)) if str(rail.winfo_manager()) == "place" else rail.place(x=0, y=S(10), width=S(2.5), height=S(self.row_h - 20))
            rail.lift()
        elif rail is not None and str(rail.winfo_manager()) == "place":
            rail.place_forget()

    def _paint_row(self, rf, force: bool = False):
        global _CELL_RECYCLE
        r = rf._row_data
        self._apply_row_widths(rf)
        content_sig = (rf._key, self._row_sig(r), _CTX_GEN)
        need_content = force or (not rf._children_ready) or (rf._content_sig != content_sig)

        # 确保 render_row 内 parent_bg(cells[i]) 读取到当前选中态背景色
        selected = (rf._key == self.selected_key)
        bg = C("active") if selected else C("surface")
        if rf._last_cell_bg != bg:
            rf.configure(bg=bg)
            for cf in rf._cells:
                cf.configure(bg=bg)
            rf._last_cell_bg = bg
            rf._last_sel_flag = selected

        if need_content:
            rec = _CellRecycler(rf._cells)
            prev_rec = _CELL_RECYCLE
            _CELL_RECYCLE = rec
            ok = False
            try:
                self.render_row(rf, r, rf._cells)
                ok = True
            finally:
                _CELL_RECYCLE = prev_rec
                rec.cleanup_unclaimed()
            if ok:
                rf._children_ready = True
                rf._content_sig = content_sig
                # 新创建的 Label 已按当前 bg 创建；再统一确保一次（含 StatusDot 背景同步）
                rf._last_sel_flag = None
                self._apply_row_appearance(rf)
                bind_row_hover(rf, lambda enter, rf=rf: self._hover_row(rf, enter),
                               on_click=lambda rf=rf: self._select(rf._key),
                               on_double=(lambda rf=rf: self.on_double(rf._key)) if self.on_double else None)
                # bind_row_hover 的 Leave 延迟回调结束后保持选中态一致

    def _hover_row(self, rf, enter: bool):
        bg = C("active") if rf._key == self.selected_key else (C("hover") if enter else C("surface"))
        if rf._last_cell_bg == bg and getattr(rf, "_hover_flag", None) == bool(enter):
            return
        rf._hover_flag = bool(enter)
        rf._last_cell_bg = bg
        rf._last_sel_flag = (rf._key == self.selected_key)
        rf.configure(bg=bg)
        for cf in rf._cells:
            cf.configure(bg=bg)

        def rec(w):
            for ch in w.winfo_children():
                try:
                    if isinstance(ch, tk.Label):
                        cur_bg = ch.cget("bg")
                        if cur_bg in (C("surface"), C("hover"), C("active"), C("shell")):
                            ch.configure(bg=bg)
                    elif getattr(ch, "_follow_parent_bg", False):
                        ch.set_bg(bg)
                except Exception:
                    pass
                rec(ch)
        rec(rf)

    def _select(self, key):
        changed = key != self.selected_key
        self.selected_key = key
        for rf in self._row_frames:
            self._apply_row_appearance(rf)
        cb = getattr(self, "on_select", None)
        if cb:
            cb(key)
        return changed

    def _prev_page(self):
        if self.page > 0:
            self.page -= 1
            self.set_rows(self.rows, keep_page=True)
            self.scroll.scroll_to_top()

    def _next_page(self):
        if (self.page + 1) * self.page_size < len(self.rows):
            self.page += 1
            self.set_rows(self.rows, keep_page=True)
            self.scroll.scroll_to_top()


def _cell_label_refit(lbl, _e=None):
    try:
        w = lbl.winfo_width()
        if w < 12:
            if lbl.cget("text") != lbl._full_text:
                lbl.configure(text=lbl._full_text)
            lbl._fit_last_w = -1
            return
        full = lbl._full_text
        fnt = lbl._refit_font
        fkey = str(fnt)
        if (abs(w - getattr(lbl, "_fit_last_w", -999)) < 6
                and getattr(lbl, "_fit_last_full", None) == full
                and getattr(lbl, "_fit_last_font", None) == fkey):
            return
        lbl._fit_last_w = w
        lbl._fit_last_full = full
        lbl._fit_last_font = fkey
        fitted = fit_text(full, fnt, w - S(2))
        if lbl.cget("text") != fitted:
            lbl.configure(text=fitted)
    except Exception:
        pass


def cell_label(parent, text, font_size=12.5, weight="regular", mono=False, fg_key="text",
               x=12, y=None, relheight=None, anchor="w", pad_right=12):
    """在单元格 Frame 内放置宽度自适应且自动省略号截断的 Label（支持重绘时原位复用）。"""
    fg = C(fg_key) if fg_key in PALETTE else fg_key
    fnt = F(font_size, weight, mono)
    bg = parent_bg(parent)
    lbl = _recycle_claim(parent, lambda w: isinstance(w, tk.Label) and getattr(w, "_is_cell_label", False))
    created = lbl is None
    if created:
        lbl = tk.Label(parent, font=fnt, bg=bg, fg=fg, anchor=anchor, justify="left", bd=0)
        lbl._is_cell_label = True
        _recycle_track(lbl)
    else:
        lbl.configure(font=fnt, bg=bg, fg=fg, anchor=anchor)
    lbl._full_text = str(text or "")
    lbl._refit_font = fnt
    lbl._fit_last_w = -1
    if y is None:
        lbl.place(x=S(x), y=0, relwidth=1.0, width=-S(x + pad_right), relheight=1.0, anchor="nw")
    else:
        lbl_h = max(S(relheight or 20), int(fnt.metrics("linespace")) + S(4))
        lbl.place(x=S(x), y=S(y), relwidth=1.0, width=-S(x + pad_right), height=lbl_h, anchor=anchor)
    lbl.bind("<Configure>", lambda e, l=lbl: _cell_label_refit(l))
    lbl.after_idle(lambda l=lbl: _cell_label_refit(l))
    return lbl


def row_label(parent, text, font_size=12, weight="regular", fg=None, fg_key="text2",
              x=12, y=0, relheight=1.0, anchor="w"):
    """表格行内普通单行 Label 的复用友好构造器（与直接 tk.Label().place 视觉一致）。"""
    col = fg if fg is not None else (C(fg_key) if fg_key in PALETTE else fg_key)
    bg = parent_bg(parent)
    fnt = F(font_size, weight)
    lbl = _recycle_claim(parent, lambda w: isinstance(w, tk.Label) and getattr(w, "_is_row_label", False))
    if lbl is None:
        lbl = tk.Label(parent, font=fnt, bg=bg, fg=col, anchor=anchor, bd=0)
        lbl._is_row_label = True
        _recycle_track(lbl)
    else:
        lbl.configure(font=fnt, bg=bg, fg=col, anchor=anchor)
    lbl.configure(text=str(text or ""))
    lbl.place(x=S(x), y=S(y), relheight=relheight)
    return lbl


class Modal:
    """无边框圆角风格模态窗口（自绘标题栏与关闭按钮）。"""

    def __init__(self, gui, title: str, width=520, height=380):
        self.gui = gui
        self.root = gui.root
        self.win = tk.Toplevel(self.root)
        self.win.overrideredirect(True)
        self.win.configure(bg=C("border2"))
        self.win.transient(self.root)
        w, h = S(width), S(height)
        rx, ry = self.root.winfo_rootx(), self.root.winfo_rooty()
        rw, rh = self.root.winfo_width(), self.root.winfo_height()
        x = int(rx + max(0, (rw - w) / 2))
        y = int(ry + max(0, (rh - h) / 2))
        self.win.geometry(f"{w}x{h}+{x}+{y}")
        self.win.minsize(S(380), S(240))
        is_dark_m = False
        try:
            hh = C("surface").lstrip("#")
            is_dark_m = (0.299 * int(hh[0:2], 16) + 0.587 * int(hh[2:4], 16) + 0.114 * int(hh[4:6], 16)) < 128
        except Exception:
            pass
        round_window_corners(self.win, dark=is_dark_m)

        outer = tk.Frame(self.win, bg=C("surface"), bd=0)
        outer.pack(fill="both", expand=True, padx=1, pady=1)
        head = tk.Frame(outer, bg=C("surface"), height=S(48))
        head.pack(fill="x")
        head.pack_propagate(False)
        self.title_lbl = tk.Label(head, text=title, font=F(14.5, "medium"), bg=C("surface"), fg=C("text"), anchor="w")
        self.title_lbl.pack(side="left", padx=(S(20), 0))
        IconButton(head, "close", command=self.close, size=30, icon_size=14).pack(side="right", padx=(0, S(12)))
        tk.Frame(outer, bg=C("border2"), height=1).pack(fill="x")

        self.footer = tk.Frame(outer, bg=C("surface"), height=S(58))
        self.footer.pack(fill="x", side="bottom")
        self.footer.pack_propagate(False)
        foot_line = tk.Frame(outer, bg=C("border1"), height=1)
        foot_line.pack(fill="x", side="bottom")

        self.body = tk.Frame(outer, bg=C("surface"))
        self.body.pack(fill="both", expand=True)

        for wgt in (head, self.title_lbl):
            wgt.bind("<ButtonPress-1>", self._drag_start)
            wgt.bind("<B1-Motion>", self._drag_move)
        self.win.bind("<Escape>", lambda e: self.close())
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        try:
            self.win.grab_set()
        except Exception:
            pass
        self._dx = self._dy = 0

    def _drag_start(self, e):
        self._dx, self._dy = e.x_root, e.y_root

    def _drag_move(self, e):
        nx = self.win.winfo_x() + (e.x_root - self._dx)
        ny = self.win.winfo_y() + (e.y_root - self._dy)
        self.win.geometry(f"+{nx}+{ny}")
        self._dx, self._dy = e.x_root, e.y_root

    def close(self):
        try:
            self.win.grab_release()
        except Exception:
            pass
        try:
            self.win.destroy()
        except Exception:
            pass
