"""应用图标与状态托盘图标绘制（极简几何声波风格 + 绿/黄/红/灰四态）。"""
import os

from PIL import Image, ImageDraw

COLORS = {
    "ok": (34, 197, 94, 255),        # 绿：监控正常
    "warning": (245, 158, 11, 255),  # 黄：网络异常/限流/重试
    "critical": (239, 68, 68, 255),  # 红：持续异常/心跳超时
    "paused": (156, 163, 175, 255),  # 灰：已暂停监控
}


def draw_signal_glyph(d: ImageDraw.ImageDraw, size: float, fg, lw: float, offset=(0.0, 0.0)):
    """在中心绘制 4 根高低错落的极简声波柱（无天线、无卡通五官）。"""
    ox, oy = offset
    bars = [(-0.24, 0.22), (-0.08, 0.52), (0.08, 0.34), (0.24, 0.16)]
    for bx, h in bars:
        x = size * (0.5 + bx) + ox
        half = size * h * 0.5
        cy = size * 0.53 + oy
        d.line([(x, cy - half), (x, cy + half)], fill=fg, width=max(1, int(round(lw))))


def draw_tv_on_bg(bg_rgba, fg_rgba=(255, 255, 255, 255), size: int = 128) -> Image.Image:
    """兼容旧调用名的主图标绘制函数：现在是墨黑/彩色底 + 极简声波图形。"""
    scale = 4
    S = size * scale
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([S * 0.04, S * 0.04, S * 0.96, S * 0.96], radius=int(S * 0.24), fill=bg_rgba)
    draw_signal_glyph(d, S, fg_rgba, lw=S * 0.065)
    return im.resize((size, size), Image.LANCZOS)


def create_status_icon(health: str) -> Image.Image:
    color = COLORS.get(health, COLORS["ok"])
    # 顶部中心 (32, 8) 保持纯状态色，供像素级测试校验
    return draw_tv_on_bg(color, (255, 255, 255, 255), size=128).resize((64, 64), Image.LANCZOS)


def ensure_app_icon(icon_path: str) -> str:
    os.makedirs(os.path.dirname(os.path.abspath(icon_path)), exist_ok=True)
    im = draw_tv_on_bg((15, 17, 21, 255), (249, 250, 251, 255), size=256)
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    im.save(icon_path, format="ICO", sizes=sizes)
    return icon_path
