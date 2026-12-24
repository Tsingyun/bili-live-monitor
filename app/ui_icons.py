"""Pillow 4x 超采样绘制的极简线性图标（Lucide 风格，24 网格）。"""
from __future__ import annotations

import math
from PIL import Image, ImageDraw

_CACHE: dict = {}


def _hex_rgba(h: str, alpha: int = 255):
    h = h.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), alpha)


def icon_image(name: str, color: str, px_size: int, stroke: float = 1.65) -> Image.Image:
    key = (name, color, int(px_size), round(stroke, 2))
    if key in _CACHE:
        return _CACHE[key]
    k = 4
    S = int(max(16, px_size)) * k
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    u = S / 24.0
    c = _hex_rgba(color)
    w = max(2, int(round(stroke * u)))

    def P(x, y):
        return (x * u, y * u)

    def line(pts, width=None, joint="curve"):
        d.line([P(x, y) for x, y in pts], fill=c, width=width or w, joint=joint)
        # 圆头端点让细线更柔和
        r = (width or w) / 2.0
        for px, py in (pts[0], pts[-1]):
            d.ellipse([px * u - r, py * u - r, px * u + r, py * u + r], fill=c)

    def rrect(box, rad=2.5, width=None):
        x1, y1, x2, y2 = box
        d.rounded_rectangle([x1 * u, y1 * u, x2 * u, y2 * u], radius=rad * u, outline=c, width=width or w)

    if name == "overview":
        rrect((3.5, 3.5, 10.2, 10.2), 2)
        rrect((13.8, 3.5, 20.5, 10.2), 2)
        rrect((3.5, 13.8, 10.2, 20.5), 2)
        rrect((13.8, 13.8, 20.5, 20.5), 2)
    elif name == "anchors":
        d.ellipse([8 * u, 3.5 * u, 16 * u, 11.5 * u], outline=c, width=w)
        d.arc([4.5 * u, 13.5 * u, 19.5 * u, 28 * u], 180, 360, fill=c, width=w)
    elif name == "history":
        d.ellipse([3.5 * u, 3.5 * u, 20.5 * u, 20.5 * u], outline=c, width=w)
        line([(12, 7), (12, 12.2), (15.5, 14.2)])
    elif name == "pushes":
        d.arc([6 * u, 3.5 * u, 18 * u, 15.5 * u], 180, 360, fill=c, width=w)
        line([(6, 9.5), (6, 14.8), (4, 17.5), (20, 17.5), (18, 14.8), (18, 9.5)])
        line([(10, 20.3), (14, 20.3)])
    elif name == "settings":
        line([(4, 7), (20, 7)])
        line([(4, 12), (20, 12)])
        line([(4, 17), (20, 17)])
        for cx, cy in ((9, 7), (15, 12), (8, 17)):
            d.ellipse([(cx - 2.4) * u, (cy - 2.4) * u, (cx + 2.4) * u, (cy + 2.4) * u], fill=c)
    elif name == "panel":
        rrect((3.5, 4.5, 20.5, 19.5), 2.5)
        line([(9.5, 4.5), (9.5, 19.5)])
        line([(6.8, 10), (5.5, 12), (6.8, 14)])
    elif name == "sun":
        d.ellipse([8 * u, 8 * u, 16 * u, 16 * u], outline=c, width=w)
        for a in range(0, 360, 45):
            r1, r2 = 8.2, 10.5
            rad = math.radians(a)
            line([(12 + r1 * math.cos(rad), 12 + r1 * math.sin(rad)),
                  (12 + r2 * math.cos(rad), 12 + r2 * math.sin(rad))])
    elif name == "contrast":
        d.ellipse([4 * u, 4 * u, 20 * u, 20 * u], outline=c, width=w)
        d.pieslice([5.2 * u, 5.2 * u, 18.8 * u, 18.8 * u], 90, 270, fill=c)
    elif name == "minus":
        line([(6, 12), (18, 12)])
    elif name == "max":
        rrect((5.5, 5.5, 18.5, 18.5), 1.5)
    elif name == "restore":
        line([(9, 4.5), (19.5, 4.5), (19.5, 15), (15, 15)])
        rrect((4.5, 9, 15, 19.5), 1.5)
    elif name == "close":
        line([(6.5, 6.5), (17.5, 17.5)])
        line([(17.5, 6.5), (6.5, 17.5)])
    elif name == "refresh":
        d.arc([4.5 * u, 4.5 * u, 19.5 * u, 19.5 * u], 35, 305, fill=c, width=w)
        rad = math.radians(305)
        px, py = 12 + 7.5 * math.cos(rad), 12 + 7.5 * math.sin(rad)
        line([(px - 3.2, py - 0.4), (px, py), (px + 0.4, py - 3.2)])
    elif name == "search":
        d.ellipse([3.5 * u, 3.5 * u, 16.5 * u, 16.5 * u], outline=c, width=w)
        line([(15.3, 15.3), (20.5, 20.5)])
    elif name == "chev_down":
        line([(6, 9.5), (12, 15.5), (18, 9.5)])
    elif name == "chev_up":
        line([(6, 14.5), (12, 8.5), (18, 14.5)])
    elif name == "chev_left":
        line([(14.5, 6), (8.5, 12), (14.5, 18)])
    elif name == "chev_right":
        line([(9.5, 6), (15.5, 12), (9.5, 18)])
    elif name == "external":
        line([(14, 4.5), (4.5, 4.5), (4.5, 19.5), (19.5, 19.5), (19.5, 10)])
        line([(10.5, 13.5), (20, 4)])
        line([(14.5, 4), (20, 4), (20, 9.5)])
    elif name == "edit":
        d.polygon([P(4, 17.5), P(15.5, 6), P(18.5, 9), P(7, 20.5), P(4, 20.5)], outline=c, width=w)
        line([(13.5, 8), (16.5, 11)])
    elif name == "trash":
        line([(4, 6.5), (20, 6.5)])
        line([(9, 6.5), (9, 4), (15, 4), (15, 6.5)])
        line([(6, 6.5), (7, 20), (17, 20), (18, 6.5)])
        line([(10, 10.5), (10.2, 16)])
        line([(14, 10.5), (13.8, 16)])
    elif name == "check":
        line([(4.5, 12.5), (9.5, 17.5), (19.5, 7)])
    elif name == "export":
        line([(12, 3.5), (12, 14.5)])
        line([(7.5, 10.5), (12, 15), (16.5, 10.5)])
        line([(4.5, 16.5), (4.5, 20), (19.5, 20), (19.5, 16.5)])
    elif name == "plus":
        line([(12, 5), (12, 19)])
        line([(5, 12), (19, 12)])
    elif name == "folder":
        d.polygon([P(3.5, 6), P(9.5, 6), P(11.5, 8.5), P(20.5, 8.5), P(20.5, 19), P(3.5, 19)], outline=c, width=w)
        line([(3.5, 6), (3.5, 19)])

    out = im.convert("RGBa").resize((max(12, int(px_size)), max(12, int(px_size))), Image.Resampling.LANCZOS).convert("RGBA")
    if len(_CACHE) > 600:
        _CACHE.clear()
    _CACHE[key] = out
    return out
