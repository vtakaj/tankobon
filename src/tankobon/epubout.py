"""マンガの epub の書き出し。固定レイアウト（1ページ1画像）、右から左へのページ送り。

EPUB 3.3（https://www.w3.org/TR/epub-33/）の固定レイアウトの決まりに従う。

- rendition:layout を pre-paginated にする
- spine の page-progression-direction を rtl にする
- 各ページの XHTML に、幅と高さの両方を書いた viewport を置く
- 表紙は1枚で見せ（rendition:page-spread-center）、本文は左右の対にする。
  1ページ目は左（page-spread-left）。右綴じでは奇数ページが左になる
"""
from __future__ import annotations

import io
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from html import escape
from pathlib import Path

CONTAINER = """<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>
"""

PAGE = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="{lang}" lang="{lang}">
<head>
<meta charset="UTF-8"/>
<title>{title}</title>
<meta name="viewport" content="width={w}, height={h}"/>
<style>html, body {{ margin: 0; padding: 0; }} img {{ display: block; width: {w}px; height: {h}px; }}</style>
</head>
<body><img src="../image/{image}" alt="{alt}"/></body>
</html>
"""


@dataclass
class BookPage:
    image: Path
    alt: str = ""      # そのページの文字。絵を見られない読者のための代替テキストになる
    label: str = ""    # 目次に載せる見出し（話の最初のページだけ）


def _jpeg(path: Path, size: tuple[int, int]) -> bytes:
    from PIL import Image
    with Image.open(path) as img:
        img = img.convert("RGB")
        if img.size != size:
            img = img.resize(size, Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=90)
        return buf.getvalue()


def write_epub(out: Path, *, title: str, author: str, cover: Path, pages: list[BookPage],
               size: tuple[int, int], lang: str = "ja") -> Path:
    w, h = size
    book_id = uuid.uuid5(uuid.NAMESPACE_URL, f"tankobon:{title}:{author}")  # 同じ本は、作り直しても同じ ID
    modified = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    items = ['<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
             '<item id="cover-image" href="image/cover.jpg" media-type="image/jpeg" properties="cover-image"/>',
             '<item id="cover" href="text/cover.xhtml" media-type="application/xhtml+xml"/>']
    refs = ['<itemref idref="cover" properties="rendition:page-spread-center"/>']
    toc = []
    for i, page in enumerate(pages, 1):
        items.append(f'<item id="i{i:04d}" href="image/p{i:04d}.jpg" media-type="image/jpeg"/>')
        items.append(f'<item id="p{i:04d}" href="text/p{i:04d}.xhtml" media-type="application/xhtml+xml"/>')
        side = "page-spread-left" if i % 2 else "page-spread-right"
        refs.append(f'<itemref idref="p{i:04d}" properties="{side}"/>')
        if page.label:
            toc.append(f'<li><a href="text/p{i:04d}.xhtml">{escape(page.label)}</a></li>')
    opf = f"""<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="book-id" xml:lang="{lang}">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
<dc:identifier id="book-id">urn:uuid:{book_id}</dc:identifier>
<dc:title>{escape(title)}</dc:title>
<dc:language>{lang}</dc:language>
{f'<dc:creator>{escape(author)}</dc:creator>' if author else ''}
<meta property="dcterms:modified">{modified}</meta>
<meta property="rendition:layout">pre-paginated</meta>
<meta property="rendition:spread">landscape</meta>
</metadata>
<manifest>
{chr(10).join(items)}
</manifest>
<spine page-progression-direction="rtl">
{chr(10).join(refs)}
</spine>
</package>
"""
    nav = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="{lang}" lang="{lang}">
<head><meta charset="UTF-8"/><title>{escape(title)}</title></head>
<body><nav epub:type="toc" id="toc"><h1>目次</h1><ol>
<li><a href="text/cover.xhtml">表紙</a></li>
{chr(10).join(toc)}
</ol></nav></body>
</html>
"""
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        # mimetype は先頭に、圧縮せずに置く決まり
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", CONTAINER)
        z.writestr("OEBPS/content.opf", opf)
        z.writestr("OEBPS/nav.xhtml", nav)
        z.writestr("OEBPS/image/cover.jpg", _jpeg(cover, size), compress_type=zipfile.ZIP_STORED)
        z.writestr("OEBPS/text/cover.xhtml", PAGE.format(lang=lang, title=escape(title), w=w, h=h,
                                                         image="cover.jpg", alt=escape(title, quote=True)))
        for i, page in enumerate(pages, 1):
            z.writestr(f"OEBPS/image/p{i:04d}.jpg", _jpeg(page.image, size), compress_type=zipfile.ZIP_STORED)
            z.writestr(f"OEBPS/text/p{i:04d}.xhtml", PAGE.format(
                lang=lang, title=f"{i}", w=w, h=h, image=f"p{i:04d}.jpg", alt=escape(page.alt, quote=True)))
    return out


def make_cover(out: Path, title: str, author: str, size: tuple[int, int], font_path: str = "") -> Path:
    """題名と原作者だけの仮の表紙。作品のフォルダに cover.png を置けば、そちらを使う。"""
    from PIL import Image, ImageDraw

    from .media.local import load_font
    w, h = size
    img = Image.new("RGB", size, (250, 249, 245))
    draw = ImageDraw.Draw(img)
    draw.rectangle([w * 0.06, h * 0.04, w * 0.94, h * 0.96], outline=(30, 30, 30), width=6)
    big = load_font(max(24, w // max(8, len(title) + 2)), font_path)
    draw.text((w / 2, h * 0.38), title, font=big, fill=(20, 20, 20), anchor="mm")
    if author:
        draw.text((w / 2, h * 0.56), f"原作　{author}", font=load_font(w // 26, font_path), fill=(60, 60, 60), anchor="mm")
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, "PNG")
    return out
