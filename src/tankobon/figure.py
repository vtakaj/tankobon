"""図解のコマを描く。部品（線、矢印、波、文字など）の一覧から、白黒の図を作る。

絵の生成は、糸とレールの位置の関係のような、正しさの要る図を描けない。文字も描かせられない。
図解のコマは、モデルに部品を座標で書かせ、ここで機械的に描く。同じ部品からは同じ図ができる。
"""
from __future__ import annotations

import math

from .models import Figure, Shape

SCALE = 2  # 大きく描いてから縮め、線のぎざぎざを消す
WEIGHT = {"細": 3, "中": 5, "太": 9}
TEXT = {"細": 0.8, "中": 1.0, "太": 1.4}
FILL = {"なし": None, "白": (255, 255, 255), "灰": (200, 200, 200), "黒": (0, 0, 0)}


def _pairs(s: Shape, w: int, h: int) -> list[tuple[float, float]]:
    return [(x * w / 100, y * h / 100) for x, y in zip(s.points[::2], s.points[1::2], strict=False)]


def _smooth(pts: list[tuple[float, float]], steps: int = 16) -> list[tuple[float, float]]:
    """点を通るなめらかな線（Catmull-Rom）。"""
    if len(pts) < 3:
        return pts
    ext = [pts[0], *pts, pts[-1]]
    out = []
    for i in range(1, len(ext) - 2):
        p0, p1, p2, p3 = ext[i - 1], ext[i], ext[i + 1], ext[i + 2]
        for t in (j / steps for j in range(steps)):
            out.append(tuple(0.5 * (2 * b + (c - a) * t + (2 * a - 5 * b + 4 * c - d) * t * t
                                    + (3 * b - a - 3 * c + d) * t ** 3)
                             for a, b, c, d in zip(p0, p1, p2, p3, strict=True)))
    return [*out, pts[-1]]


def _wave(a: tuple[float, float], b: tuple[float, float], waves: float, amp: float) -> list[tuple[float, float]]:
    """a から b へ進む波。最初の山は上（画面の上のほう）へ出る。"""
    length = math.hypot(b[0] - a[0], b[1] - a[1]) or 1.0
    ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
    n = max(24, int(waves * 24))
    out = []
    for i in range(n + 1):
        t = i / n
        d = -amp * math.sin(2 * math.pi * waves * t)
        out.append((a[0] + ux * length * t - uy * d, a[1] + uy * length * t + ux * d))
    return out


def _dashed(draw, pts, width: int, dash: float) -> None:
    on, left = True, dash
    for (x1, y1), (x2, y2) in zip(pts, pts[1:], strict=False):
        seg = math.hypot(x2 - x1, y2 - y1)
        pos = 0.0
        while seg - pos > 1e-6:
            step = min(left, seg - pos)
            if on:
                a, b = pos / seg, (pos + step) / seg
                draw.line([(x1 + (x2 - x1) * a, y1 + (y2 - y1) * a), (x1 + (x2 - x1) * b, y1 + (y2 - y1) * b)],
                          fill="black", width=width)
            pos, left = pos + step, left - step
            if left <= 1e-6:
                on, left = not on, dash


def _head(draw, tip, tail, width: int) -> None:
    """矢じり。tail から tip へ向く。"""
    ang = math.atan2(tip[1] - tail[1], tip[0] - tail[0])
    size = max(width * 3.5, 14.0 * SCALE)
    size = min(size, math.hypot(tip[0] - tail[0], tip[1] - tail[1]) * 0.4)  # 短い矢印で、矢じりどうしがぶつからないように
    wing = [(tip[0] - size * math.cos(ang + s * 0.45), tip[1] - size * math.sin(ang + s * 0.45)) for s in (1, -1)]
    draw.polygon([tip, *wing], fill="black")


def render(figure: Figure, width: int, height: int, font_size: int = 34, font: str = ""):
    """図を width×height の画像にして返す。"""
    from PIL import Image, ImageDraw

    from .media.local import load_font
    W, H = width * SCALE, height * SCALE
    img = Image.new("RGB", (W, H), "white")
    draw = ImageDraw.Draw(img)
    for s in figure.shapes:
        lw = WEIGHT[s.weight] * SCALE
        if s.kind == "文字":
            (x, y), = _pairs(s, W, H)
            f = load_font(int(font_size * TEXT[s.weight] * SCALE), font)
            box = draw.textbbox((x, y), s.text, font=f, anchor="mm")
            pad = font_size * SCALE * 0.12
            draw.rectangle([box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad], fill="white")  # 線の上でも読めるように
            draw.text((x, y), s.text, font=f, fill="black", anchor="mm")
        elif s.kind == "円":
            cx, cy, r = s.points[0] * W / 100, s.points[1] * H / 100, s.points[2] * H / 100
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=FILL[s.fill], outline="black", width=lw)
        elif s.kind == "四角":
            (x1, y1), (x2, y2) = _pairs(s, W, H)
            draw.rectangle([min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)], fill=FILL[s.fill], outline="black", width=lw)
        else:
            pts = _pairs(s, W, H)
            if s.kind == "曲線":
                pts = _smooth(pts)
            elif s.kind == "波":
                pts = _wave(pts[0], pts[1], s.waves, s.amp * H / 100)
            if s.kind == "点線":
                _dashed(draw, pts, lw, lw * 3.5)
            else:
                draw.line(pts, fill="black", width=lw, joint="curve")
            if s.kind in ("矢印", "両矢印"):
                _head(draw, pts[-1], pts[-2], lw)
            if s.kind == "両矢印":
                _head(draw, pts[0], pts[1], lw)
    return img.resize((width, height), Image.LANCZOS)
