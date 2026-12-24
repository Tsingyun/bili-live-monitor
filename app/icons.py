"""使用 Pillow 绘制小电视图标与状态托盘图标（绿/黄/红/灰）及应用 .ico 文件。"""
import os

from PIL import Image, ImageDraw

COLORS = {
    "ok": (34, 197, 94, 255),        # 绿：监控正常
    "warning": (245, 158, 11, 255),  # 黄：网络异常/限流/重试
    "critical": (239, 68, 68, 255),  # 红：持续异常/心跳超时
    "paused": (156, 163, 175, 255),  # 灰：已暂停监控
}


def draw_tv_on_bg(bg_rgba, fg_rgba=(255, 255, 255, 255), size: int = 128) -> Image.Image:
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    # 圆角背景
    radius = int(size * 0.23)
    d.rounded_rectangle([size * 0.04, size * 0.04, size * 0.96, size * 0.96], radius=radius, fill=bg_rgba)
    # 天线
    lw = max(3, int(size * 0.055))
    cx = size / 2
    d.line([(cx - size * 0.16, size * 0.24), (cx - size * 0.25, size * 0.15)], fill=fg_rgba, width=lw)
    d.line([(cx + size * 0.16, size * 0.24), (cx + size * 0.25, size * 0.15)], fill=fg_rgba, width=lw)
    # 电视机身（圆角矩形）
    x0, y0, x1, y1 = size * 0.20, size * 0.24, size * 0.80, size * 0.80
    d.rounded_rectangle([x0, y0, x1, y1], radius=int(size * 0.10), fill=fg_rgba)
    # 眼睛（用背景色画两个小椭圆）
    ew = size * 0.065
    ey0, ey1 = size * 0.41, size * 0.56
    d.rounded_rectangle([size * 0.36 - ew / 2, ey0, size * 0.36 + ew / 2, ey1], radius=int(ew / 2), fill=bg_rgba)
    d.rounded_rectangle([size * 0.64 - ew / 2, ey0, size * 0.64 + ew / 2, ey1], radius=int(ew / 2), fill=bg_rgba)
    return im


def create_status_icon(health: str) -> Image.Image:
    color = COLORS.get(health, COLORS["ok"])
    return draw_tv_on_bg(color, (255, 255, 255, 255), size=128).resize((64, 64), Image.LANCZOS)


def ensure_app_icon(icon_path: str) -> str:
    os.makedirs(os.path.dirname(os.path.abspath(icon_path)), exist_ok=True)
    # 应用主图标：B站粉蓝渐变风格的蓝底小电视 + 粉色装饰
    base = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    d = ImageDraw.Draw(base)
    for y in range(256):
        ratio = y / 255
        r = int(32 + (96 - 32) * ratio)
        g = int(140 + (96 - 140) * ratio)
        b = int(240 + (240 - 240) * ratio)
        d.line([(0, y), (256, y)], fill=(r, g, b, 255))
    mask = Image.new("L", (256, 256), 0)
    ImageDraw.Draw(mask).rounded_rectangle([6, 6, 250, 250], radius=56, fill=255)
    out = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    out.paste(base, (0, 0), mask)
    tv = draw_tv_on_bg((0, 0, 0, 0), (255, 255, 255, 255), 256)
    # 只取中间电视部分覆盖
    out.alpha_composite(tv)
    # 右下角粉色状态点
    ImageDraw.Draw(out).ellipse([178, 178, 244, 244], fill=(251, 114, 153, 255), outline=(255, 255, 255, 255), width=5)
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    out.save(icon_path, format="ICO", sizes=sizes)
    return icon_path
