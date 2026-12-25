"""开源字体私有加载（HarmonyOS Sans SC + JetBrains Mono）。

- 使用 Windows GDI AddFontResourceExW(FR_PRIVATE) 仅对当前进程生效，
  无需管理员权限、不修改系统字体目录、不在卸载后残留。
- 主界面字体选用 HarmonyOS Sans SC 官方 TTF（TrueType glyf 轮廓）。
  相比 CFF PostScript 轮廓的 OTF，它在 Windows GDI 下的小字号抗锯齿
  更饱满清晰，不易出现横笔过细、断笔发虚的问题。
- 字体文件位于项目 assets/fonts/：
  HarmonyOS Sans Fonts 按 HarmonyOS Sans Fonts License Agreement 授权，
  随软件未修改原样捆绑分发（许可全文见 assets/fonts/LICENSE-HarmonyOS-Sans.txt，
  软件 README 中已作显著声明）；JetBrains Mono 按 SIL OFL 1.1 授权。
- 若文件缺失或加载失败，自动降级到 思源黑体 CN / Microsoft YaHei UI 与 Consolas。
"""
from __future__ import annotations

import ctypes
import logging
import os
from ctypes import wintypes

logger = logging.getLogger(__name__)

FR_PRIVATE = 0x10
WM_FONTCHANGE = 0x001D
HWND_BROADCAST = 0xFFFF
SMTO_ABORTIFHUNG = 0x0002

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FONT_DIR = os.path.join(PROJECT_ROOT, "assets", "fonts")

_FONT_FILES = (
    "HarmonyOS_Sans_SC_Regular.ttf",
    "HarmonyOS_Sans_SC_Medium.ttf",
    "HarmonyOS_Sans_SC_Bold.ttf",
    "JetBrainsMono-Regular.ttf",
    "JetBrainsMono-Medium.ttf",
)

_registered = False


def load_private_fonts() -> int:
    """注册项目内置开源字体到当前进程，返回成功注册的文件数。"""
    global _registered
    if _registered:
        return len(_FONT_FILES)
    if os.name != "nt":
        return 0
    gdi = ctypes.windll.gdi32
    u32 = ctypes.windll.user32
    gdi.AddFontResourceExW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPVOID]
    gdi.AddFontResourceExW.restype = ctypes.c_int
    u32.SendMessageTimeoutW.argtypes = [
        wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
        wintypes.UINT, wintypes.UINT, ctypes.c_void_p,
    ]
    u32.SendMessageTimeoutW.restype = ctypes.c_ssize_t

    ok_count = 0
    for name in _FONT_FILES:
        path = os.path.join(FONT_DIR, name)
        if os.path.isfile(path):
            try:
                if gdi.AddFontResourceExW(path, FR_PRIVATE, None) > 0:
                    ok_count += 1
            except Exception as e:
                logger.warning("私有字体加载失败 %s: %s", name, e)
    if ok_count:
        # 异步超时广播，绝不因其它程序无响应而卡死启动
        res = wintypes.DWORD(0)
        u32.SendMessageTimeoutW(HWND_BROADCAST, WM_FONTCHANGE, 0, 0, SMTO_ABORTIFHUNG, 400, ctypes.byref(res))
        _registered = True
    return ok_count


def _tk_family_exists(root, family: str) -> bool:
    import tkinter.font as tkfont
    try:
        f = tkfont.Font(root=root, family=family, size=12)
        actual = str(f.actual().get("family", ""))
        return actual.lower() == family.lower()
    except Exception:
        return False


class FontSpec:
    """统一的字体族与字重映射；字号一律用负像素值精确指定物理像素。

    2K 小字号可读性策略：
    - 最小物理字号兜底 14px，避免 11*1.226=13.486 被 round 成 13px 造成过细断层；
    - 14px 及以下的小字正文字重自动用 Medium(500) 增强笔画饱和度（防发灰断笔）；
    - 15px 及以上正文 regular 使用 Regular(400) 保持清爽层次；
    - medium / bold 分别映射到独立的 Medium / Bold 字体家族，避免合成粗体糊字。
    """

    MIN_UI_PX = 14

    def __init__(self, root, scale: float):
        self.root = root
        self.scale = float(scale)

        self.ui_medium_separate = True
        self.ui_bold_separate = True

        if _tk_family_exists(root, "HarmonyOS Sans SC"):
            self.ui = "HarmonyOS Sans SC"
            self.ui_medium = "HarmonyOS Sans SC Medium"
            self.ui_bold = "HarmonyOS Sans SC Bold"
        elif _tk_family_exists(root, "思源黑体 CN"):
            self.ui = "思源黑体 CN"
            self.ui_medium = "思源黑体 CN Medium" if _tk_family_exists(root, "思源黑体 CN Medium") else self.ui
            self.ui_bold = self.ui
            self.ui_bold_separate = False
            self.ui_medium_separate = self.ui_medium != self.ui
        elif _tk_family_exists(root, "Noto Sans SC"):
            self.ui = "Noto Sans SC"
            self.ui_medium = "Noto Sans SC Medium" if _tk_family_exists(root, "Noto Sans SC Medium") else self.ui
            self.ui_bold = self.ui
            self.ui_bold_separate = False
            self.ui_medium_separate = self.ui_medium != self.ui
        else:
            self.ui = "Microsoft YaHei UI"
            self.ui_medium = self.ui
            self.ui_bold = self.ui
            self.ui_medium_separate = False
            self.ui_bold_separate = False

        if _tk_family_exists(root, "JetBrains Mono"):
            self.mono = "JetBrains Mono"
            self.mono_medium = "JetBrains Mono Medium" if _tk_family_exists(root, "JetBrains Mono Medium") else self.mono
        else:
            self.mono = "Consolas"
            self.mono_medium = self.mono

    def px(self, value: float) -> int:
        return max(self.MIN_UI_PX, int(round(value * self.scale)))

    def f(self, size: float, weight: str = "regular", mono: bool = False):
        """返回 Tk 字体元组；负号确保按物理像素渲染，不受系统 DPI 二次缩放。"""
        sz = -self.px(size)
        if mono:
            if weight == "medium":
                return (self.mono_medium, sz)
            if weight == "bold":
                return (self.mono_medium, sz) if self.mono_medium != self.mono else (self.mono, sz, "bold")
            return (self.mono, sz)
        if weight == "bold":
            if self.ui_bold_separate:
                return (self.ui_bold, sz)
            return (self.ui, sz, "bold")
        if weight == "medium":
            return (self.ui_medium, sz) if self.ui_medium_separate else (self.ui, sz, "bold")
        # regular 小字补偿：14px 及以下使用 Medium 字重保证笔画清晰完整
        if sz >= -14 and self.ui_medium_separate:
            return (self.ui_medium, sz)
        return (self.ui, sz)
