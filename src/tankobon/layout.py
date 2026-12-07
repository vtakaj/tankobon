"""製版。コマの枠、吹き出し、文字をハーネスが組む。モデルも画像の生成も呼ばない。

画像の生成に描かせるのは、コマ1つぶんの絵だけ。枠、コマの間隔、吹き出し、文字は
ここで機械的に載せる。読む順（右から左、上から下）と字の正しさを、絵の出来に任せない。

前半（コマの位置、吹き出しの大きさ）は計算だけで、ネームの機械検査からも使う。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .models import Koma, Line, Page
from .project import PageCfg

NO_HEAD = "、。，．！？!?」』）)】…‥ーっゃゅょぁぃぅぇぉッャュョァィゥェォ"  # 列の頭に置かない字
ROTATE = "ー―—〜～…‥「」『』（）()【】－-=＝"                        # 縦書きでは 90 度回す字
UPPER_RIGHT = "、。，．"                                             # 縦書きではマスの右上に寄せる字
SMALL = "っゃゅょぁぃぅぇぉッャュョァィゥェォ"


@dataclass
class Rect:
    x: float
    y: float
    w: float
    h: float

    @property
    def area(self) -> float:
        return self.w * self.h


# ---------- コマの位置 ----------

def koma_rects(page: Page, cfg: PageCfg) -> list[Rect]:
    """ページの中のコマの枠。page.komas() と同じ順（上の段から、段の中は右から左）。

    左右に並ぶコマの間（gutter_h）は狭く、段の間（gutter_v）は広くする。
    目は狭いほうへ流れるので、これが読む順を示す。
    """
    out: list[Rect] = []
    rows = [r for r in page.rows if r.komas]
    if not rows:
        return out
    inner_w, inner_h = cfg.width - cfg.margin * 2, cfg.height - cfg.margin * 2
    unit_h = (inner_h - cfg.gutter_v * (len(rows) - 1)) / sum(max(1, r.height) for r in rows)
    y = float(cfg.margin)
    for r in rows:
        h = unit_h * max(1, r.height)
        unit_w = (inner_w - cfg.gutter_h * (len(r.komas) - 1)) / sum(max(1, k.width) for k in r.komas)
        right = float(cfg.width - cfg.margin)
        for k in r.komas:
            w = unit_w * max(1, k.width)
            out.append(Rect(right - w, y, w, h))
            right -= w + cfg.gutter_h
        y += h + cfg.gutter_v
    return out


# ---------- 吹き出しの大きさ ----------

def columns(text: str, n: int) -> list[str]:
    """文を、縦書きの列に分ける。1列は n 字まで。句読点や小さい仮名は列の頭に送らない。"""
    text = "".join(text.split())
    cols: list[str] = []
    while text:
        cut = min(n, len(text))
        while cut < len(text) and text[cut] in NO_HEAD and cut < n + 2:
            cut += 1
        cols.append(text[:cut])
        text = text[cut:]
    return cols


def balloon_size(line: Line, cfg: PageCfg) -> tuple[float, float]:
    """吹き出しの外形の (幅, 高さ)。セリフは楕円なので、文字のまわりを広めに取る。"""
    cols = columns(line.text, cfg.column_chars)
    fs = cfg.font_size
    text_w = len(cols) * fs * 1.25
    text_h = max((len(c) for c in cols), default=1) * fs * 1.06
    if line.kind == "セリフ":
        return text_w * 1.45 + fs, text_h * 1.3 + fs
    return text_w + fs * 1.2, text_h + fs * 1.2


def place_balloons(rect: Rect, lines: list[Line], cfg: PageCfg) -> list[Rect] | None:
    """コマの中の吹き出しの位置。右上から左へ、入らなければ下の段へ流す。収まらなければ None。

    2つ目は1つ目より少し下げる。目が右上から左下へ流れるようにするため。
    """
    inset, gap = cfg.font_size * 0.5, cfg.font_size * 0.4
    out: list[Rect] = []
    x_right, band_top, band_h, in_band = rect.x + rect.w - inset, rect.y + inset, 0.0, 0
    for l in lines:
        w, h = balloon_size(l, cfg)
        if w > rect.w - inset * 2:
            return None
        if x_right - w < rect.x + inset:  # この段には入らない。下の段の右端へ
            x_right, band_top, band_h, in_band = rect.x + rect.w - inset, band_top + band_h + gap, 0.0, 0
        y = band_top + in_band * cfg.font_size * 0.9
        if y + h > rect.y + rect.h - inset:
            return None
        out.append(Rect(x_right - w, y, w, h))
        band_h = max(band_h, y + h - band_top)
        x_right -= w + gap
        in_band += 1
    return out


def busy_map(art, shrink: int = 8):
    """絵のどこに「隠したくないもの」があるかの地図（明るいほど大事）。コマと同じ形の絵を渡す。

    線の多いところ（顔、手、物）と黒いところ（髪、服）を大事とみなし、広くぼかす。
    顔そのものは白くて線が少ないが、まわりの髪と目鼻がぼけて重なるので、大事なところになる。
    何もない壁や空は暗いままで、吹き出しはそこへ寄る。
    """
    from PIL import ImageChops, ImageFilter, ImageOps
    w, h = max(8, art.width // shrink), max(8, art.height // shrink)
    small = art.convert("L").resize((w, h))
    edges = small.filter(ImageFilter.FIND_EDGES).point(lambda v: min(255, v * 2))
    edges = ImageOps.expand(edges.crop((1, 1, w - 1, h - 1)), border=1, fill=0)  # 絵の端は、輪郭として拾わない
    dark = ImageOps.invert(small).point(lambda v: v // 3)
    return ImageChops.add(edges, dark).filter(ImageFilter.GaussianBlur(max(2, min(w, h) // 10)))


def settle_balloons(rect: Rect, boxes: list[Rect], art, cfg: PageCfg, steps: int = 8) -> list[Rect]:
    """吹き出しを、絵の空いたところへ寄せる。並び（右から左、上から下）は変えない。

    まず全体をまとめて動かし、次に1つずつ上下に動かす。置き場所が同じくらいなら、
    もとの位置（右上）に近いほうを選ぶ。読む人の目は右上から入るため。
    """
    from PIL import ImageStat
    if not boxes:
        return boxes
    busy = busy_map(art)
    sx, sy = busy.width / rect.w, busy.height / rect.h
    inset = cfg.font_size * 0.5

    def cost(b: Rect) -> float:
        box = (int((b.x - rect.x) * sx), int((b.y - rect.y) * sy),
               max(int((b.x - rect.x) * sx) + 1, int((b.x + b.w - rect.x) * sx)),
               max(int((b.y - rect.y) * sy) + 1, int((b.y + b.h - rect.y) * sy)))
        return ImageStat.Stat(busy.crop(box)).sum[0]

    area = sum(b.w * sx * b.h * sy for b in boxes)
    room_x = min(b.x for b in boxes) - (rect.x + inset)                      # 左へ動かせる幅
    room_y = (rect.y + rect.h - inset) - max(b.y + b.h for b in boxes)       # 下へ動かせる幅
    best, best_cost = boxes, None
    for i in range(steps + 1):
        for j in range(steps + 1):
            dx, dy = -room_x * i / steps, room_y * j / steps
            moved = [Rect(b.x + dx, b.y + dy, b.w, b.h) for b in boxes]
            # 動かすほど不利にする。下へ動かすのは、左へ動かすより不利にする
            c = sum(cost(b) for b in moved) + area * 255 * 0.06 * (0.5 * i / steps + j / steps)
            if best_cost is None or c < best_cost:
                best, best_cost = moved, c
    # 次に1つずつ、上下左右に動かして確かめる。ほかの吹き出しと重ならず、
    # 右にあったものが左のものを追い越さない位置だけを試す（読む順を変えないため）
    out = list(best)
    for _ in range(2):
        for n, b in enumerate(out):
            others = [o for m, o in enumerate(out) if m != n]
            x_lo, x_hi = rect.x + inset, rect.x + rect.w - inset - b.w
            for m, o in enumerate(out):
                if m == n or o.x + o.w <= best[n].x or best[n].x + best[n].w <= o.x:
                    pass
                else:
                    continue  # もともと縦に重なる（別の段の）吹き出しは、横の順を縛らない
                if m < n and best[m].x >= best[n].x + best[n].w:
                    x_hi = min(x_hi, o.x - b.w)       # 先に読むものより左にとどまる
                if m > n and best[m].x + best[m].w <= best[n].x:
                    x_lo = max(x_lo, o.x + o.w)       # 後に読むものより右にとどまる
            y_lo, y_hi = rect.y + inset, rect.y + rect.h - inset - b.h
            tries = [b]
            if x_hi >= x_lo and y_hi >= y_lo:
                tries += [Rect(x_lo + (x_hi - x_lo) * i / steps, y_lo + (y_hi - y_lo) * j / steps, b.w, b.h)
                          for i in range(steps + 1) for j in range(steps + 1)]
            ok = [t for t in tries if not any(_overlap(t, o) for o in others)]
            size = b.w * sx * b.h * sy * 255 * 0.06
            out[n] = min(ok or [b], key=lambda t: cost(t) + size * (
                abs(t.x - best[n].x) / max(1.0, rect.w) * 0.5 + abs(t.y - best[n].y) / max(1.0, rect.h)))
    return out


def _overlap(a: Rect, b: Rect) -> bool:
    return a.x < b.x + b.w and b.x < a.x + a.w and a.y < b.y + b.h and b.y < a.y + a.h


# ---------- 描画 ----------

def _draw_vertical(img, draw, text: str, box: Rect, font, fs: int, n: int) -> None:
    """box の中央に、縦書きで文字を置く。列は右から左。"""
    from PIL import Image, ImageDraw
    cols = columns(text, n)
    pitch_x, pitch_y = fs * 1.25, fs * 1.06
    total_w, total_h = len(cols) * pitch_x, max(len(c) for c in cols) * pitch_y
    x0 = box.x + (box.w + total_w) / 2 - pitch_x  # いちばん右の列の左端
    y0 = box.y + (box.h - total_h) / 2
    for ci, col in enumerate(cols):
        cx = x0 - ci * pitch_x + (pitch_x - fs) / 2
        for ri, ch in enumerate(col):
            cy = y0 + ri * pitch_y
            if ch in ROTATE:
                cell = Image.new("L", (fs * 2, fs * 2), 0)
                ImageDraw.Draw(cell).text((fs, fs), ch, font=font, fill=255, anchor="mm")
                cell = cell.rotate(-90)
                img.paste((0, 0, 0), (int(cx - fs / 2), int(cy - fs / 2)), cell)
            elif ch in UPPER_RIGHT:
                draw.text((cx + fs * 0.6, cy - fs * 0.55), ch, font=font, fill="black")
            elif ch in SMALL:
                draw.text((cx + fs * 0.1, cy - fs * 0.1), ch, font=font, fill="black")
            else:
                draw.text((cx + fs / 2, cy + fs / 2), ch, font=font, fill="black", anchor="mm")


def _draw_balloon(img, draw, line: Line, box: Rect, rect: Rect, speaker_x: float | None, font, cfg: PageCfg) -> None:
    xy = [box.x, box.y, box.x + box.w, box.y + box.h]
    if line.kind == "セリフ":
        if speaker_x is not None:
            # しっぽ。話している人物のいる側へ、下に向けて出す
            cx = box.x + box.w / 2
            tip_x = min(max(speaker_x, rect.x + cfg.font_size), rect.x + rect.w - cfg.font_size)
            tip_x = cx + max(-box.w * 0.6, min(box.w * 0.6, tip_x - cx))
            base, tip_y = box.y + box.h * 0.88, min(box.y + box.h + cfg.font_size * 1.3, rect.y + rect.h - 4)
            tail = [(cx - cfg.font_size * 0.35, base), (cx + cfg.font_size * 0.35, base), (tip_x, tip_y)]
            draw.polygon(tail, fill="white", outline="black", width=3)
        draw.ellipse(xy, fill="white", outline="black", width=3)
        if speaker_x is not None:  # 楕円としっぽの継ぎ目の線を消す
            draw.polygon([(cx - cfg.font_size * 0.3, base - 4), (cx + cfg.font_size * 0.3, base - 4),
                          (cx, base + 6)], fill="white")
    elif line.kind == "モノローグ":
        draw.rounded_rectangle(xy, radius=cfg.font_size * 0.6, fill="white", outline=(90, 90, 90), width=2)
    else:
        draw.rectangle(xy, fill="white", outline="black", width=3)
    _draw_vertical(img, draw, line.text, box, font, cfg.font_size, cfg.column_chars)


def speaker_pos(koma: Koma, rect: Rect, who: str) -> float | None:
    """話している人物の、コマの中での横の位置。人物は characters の順に右から左へ並ぶ。"""
    if who not in koma.characters:
        return None  # コマに描かれていない人物の声。しっぽは付けない
    i, n = koma.characters.index(who), len(koma.characters)
    return rect.x + rect.w * (1 - (i + 0.5) / n)


def render_page(page: Page, arts: dict[str, Path], lines: dict[str, Line], cfg: PageCfg):
    """1ページを組んで、画像を返す。arts はコマの ID → 採用した絵。"""
    from PIL import Image, ImageDraw, ImageOps

    from .media.local import load_font
    img = Image.new("RGB", (cfg.width, cfg.height), "white")
    draw = ImageDraw.Draw(img)
    font = load_font(cfg.font_size, cfg.font)
    for koma, rect in zip(page.komas(), koma_rects(page, cfg), strict=True):
        box = (int(rect.x), int(rect.y), int(rect.x + rect.w), int(rect.y + rect.h))
        size = (box[2] - box[0], box[3] - box[1])
        with Image.open(arts[koma.id]) as art:
            # 絵はコマの形に合わせ、はみ出す分を切る。白黒のマンガなので、色が付いて返ってきても落とす
            fitted = ImageOps.fit(art.convert("L" if cfg.mono else "RGB").convert("RGB"), size, Image.LANCZOS)
        img.paste(fitted, box[:2])
        draw.rectangle(box, outline="black", width=cfg.frame)
        mine = [lines[i] for i in koma.lines if i in lines]
        spots = place_balloons(rect, mine, cfg) or []
        if cfg.avoid_art:
            spots = settle_balloons(rect, spots, fitted, cfg)
        for l, b in zip(mine, spots, strict=False):
            sx = speaker_pos(koma, rect, l.who) if l.kind == "セリフ" else None
            _draw_balloon(img, draw, l, b, rect, sx, font, cfg)
    small = load_font(max(12, cfg.font_size // 2), cfg.font)
    draw.text((cfg.width / 2, cfg.height - cfg.margin / 2), str(page.num), font=small, fill=(90, 90, 90), anchor="mm")
    return img
