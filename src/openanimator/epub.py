"""epub の取込。章と段落に分け、段落に ID を振る。モデルは呼ばない。

DRM のかかった epub は読まない。解除もしない。
"""
from __future__ import annotations

import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote
from xml.etree import ElementTree as ET

BLOCK = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote", "div", "section", "article",
         "body", "tr", "dd", "dt", "pre", "figcaption"}
HEADING = {"h1", "h2", "h3", "h4", "h5", "h6"}
SKIP = {"script", "style", "head", "nav", "rt", "rp"}  # rt / rp はルビの読み。本文には入れない
# フォントの難読化は DRM ではない
FONT_OBFUSCATION = {"http://www.idpf.org/2008/embedding", "http://ns.adobe.com/pdf/enc#RC"}


class EpubError(Exception):
    """epub を読めなかった。メッセージをそのまま利用者に見せる。"""


@dataclass
class RawChapter:
    href: str
    title: str = ""
    paragraphs: list[str] = field(default_factory=list)


@dataclass
class RawBook:
    title: str = ""
    author: str = ""
    language: str = ""
    chapters: list[RawChapter] = field(default_factory=list)


class _Text(HTMLParser):
    """XHTML から、見出しと段落の文字だけを取り出す。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.paragraphs: list[str] = []
        self.heading = ""
        self.title = ""
        self._buf: list[str] = []
        self._skip = 0
        self._in_title = False
        self._in_heading = False

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self._in_title = True
        if tag in SKIP:
            self._skip += 1
        elif tag == "br":
            self._buf.append("\n")
        elif tag in BLOCK:
            self._flush()
            self._in_heading = tag in HEADING

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag in SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag in BLOCK:
            self._flush()

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if not self._skip:
            self._buf.append(data)

    def _flush(self):
        text, self._buf = "".join(self._buf), []
        for part in text.split("\n"):
            # 原作の文字は変えない。半角の空白の連なり（XHTML の整形）だけを1つにし、字下げを落とす
            part = re.sub(r"[ \t\r\f\v]+", " ", part).strip(" 　")
            if not part:
                continue
            if self._in_heading:
                self.heading = self.heading or part
            else:
                self.paragraphs.append(part)
        self._in_heading = False

    def close(self):
        super().close()
        self._flush()


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _check_drm(z: zipfile.ZipFile) -> None:
    names = set(z.namelist())
    if "META-INF/rights.xml" in names:
        raise EpubError("この epub には DRM がかかっている。OpenAnimator は DRM を解除しない")
    if "META-INF/encryption.xml" in names:
        root = ET.fromstring(z.read("META-INF/encryption.xml"))
        for el in root.iter():
            if _local(el.tag) == "EncryptionMethod" and el.get("Algorithm", "") not in FONT_OBFUSCATION:
                raise EpubError("この epub には DRM がかかっている。OpenAnimator は DRM を解除しない")


def read_epub(path: Path) -> RawBook:
    try:
        z = zipfile.ZipFile(path)
    except FileNotFoundError:
        raise EpubError(f"epub がない: {path}") from None
    except zipfile.BadZipFile:
        raise EpubError(f"epub として読めない: {path}") from None
    with z:
        _check_drm(z)
        try:
            container = ET.fromstring(z.read("META-INF/container.xml"))
            opf_path = next(el.get("full-path") for el in container.iter() if _local(el.tag) == "rootfile")
            opf = ET.fromstring(z.read(opf_path))
        except (KeyError, StopIteration, ET.ParseError):
            raise EpubError(f"epub の目録（OPF）が読めない: {path}") from None

        book = RawBook()
        manifest: dict[str, tuple[str, str, str]] = {}
        spine: list[str] = []
        for el in opf.iter():
            name = _local(el.tag)
            if name == "title" and not book.title:
                book.title = (el.text or "").strip()
            elif name == "creator" and not book.author:
                book.author = (el.text or "").strip()
            elif name == "language" and not book.language:
                book.language = (el.text or "").strip()
            elif name == "item":
                manifest[el.get("id", "")] = (el.get("href", ""), el.get("media-type", ""), el.get("properties", ""))
            elif name == "itemref":
                spine.append(el.get("idref", ""))

        base = posixpath.dirname(opf_path)
        for idref in spine:
            href, media, props = manifest.get(idref, ("", "", ""))
            if "html" not in media or "nav" in props.split():
                continue
            member = posixpath.normpath(posixpath.join(base, unquote(href)))
            try:
                raw = z.read(member).decode("utf-8", errors="replace")
            except KeyError:
                continue
            parser = _Text()
            parser.feed(raw)
            parser.close()
            if parser.paragraphs:
                book.chapters.append(RawChapter(href=member, title=parser.heading or parser.title.strip(),
                                                paragraphs=parser.paragraphs))
    if not book.chapters:
        raise EpubError(f"本文のある章が1つも見つからなかった: {path}")
    return book


def chapter_markdown(chapter_id: str, ch: RawChapter) -> str:
    """章のファイルの中身。1段落を1行にし、行頭に段落 ID を置く。"""
    lines = [f"# {ch.title or chapter_id}", ""]
    lines += [f"[{chapter_id}-P{i:03d}] {text}" for i, text in enumerate(ch.paragraphs, 1)]
    return "\n".join(lines) + "\n"
