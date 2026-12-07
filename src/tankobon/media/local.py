"""外のサービスを呼ばないバックエンド。金がかからない。

slate：コマの情報を文字で描いた仮の絵。ネームをページに組んで読むために使う。
"""
from __future__ import annotations

import re
from pathlib import Path

FONTS = (
    "/System/Library/Fonts/ヒラギノ角ゴシック W3.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/ipafont-gothic/ipag.ttf",
    "C:/Windows/Fonts/meiryo.ttc",
)


def load_font(size: int, path: str = ""):
    """日本語の出るフォントを探す。見つからなければ、Pillow の組み込みのフォントにする。"""
    from PIL import ImageFont
    for candidate in ([path] if path else []) + list(FONTS):
        if Path(candidate).exists():
            try:
                return ImageFont.truetype(candidate, size)
            except OSError:
                continue
    return ImageFont.load_default(size)


class SlateImage:
    name = "slate"

    def __init__(self, font: str = ""):
        self.font = font

    def image(self, *, prompt: str, refs: list[Path], out: Path, width: int, height: int) -> None:
        from PIL import Image, ImageDraw
        # 文面のうち、コマ（または人物）の情報だけを描く
        m = re.findall(r"<(コマ|人物)>\n(.*?)\n</\1>", prompt, re.S)
        body = m[-1][1] if m else prompt
        img = Image.new("RGB", (width, height), (236, 236, 232))
        draw = ImageDraw.Draw(img)
        size = max(14, min(width, height) // 22)
        font = load_font(size, self.font)
        margin, y = size, size
        per_line = max(6, (width - margin * 2) // size)
        for raw in body.splitlines():
            for line in [raw[i:i + per_line] for i in range(0, len(raw), per_line)] or [""]:  # 日本語は空白で折れない
                if y > height - margin - size:
                    break
                draw.text((margin, y), line, font=font, fill=(120, 120, 116))
                y += int(size * 1.45)
        out.parent.mkdir(parents=True, exist_ok=True)
        img.save(out, "PNG")
