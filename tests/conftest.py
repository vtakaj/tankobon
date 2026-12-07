"""偽のモデルと、その場で組み立てた小さな epub（本編2章と奥付）で動かす作品を作る。"""
from __future__ import annotations

import re
import zipfile

import pytest

from openanimator.cli import main
from openanimator.llm import FakeBackend
from openanimator.models import (
    BibleProposal, Board, Character, Cut, Digest, Episode, Line, Omitted, Place, Scene, Script,
)
from openanimator.pipeline import Harness
from openanimator.project import Project

CH2_ONLY = "封をした手紙"  # 第二章にしかない言葉

CONTAINER = """<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""

OPF = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="id">test</dc:identifier><dc:title>岬の灯台</dc:title>
    <dc:creator>試験 太郎</dc:creator><dc:language>ja</dc:language>
  </metadata>
  <manifest>
    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
    <item id="c1" href="text/ch1.xhtml" media-type="application/xhtml+xml"/>
    <item id="c2" href="text/ch2.xhtml" media-type="application/xhtml+xml"/>
    <item id="c3" href="text/colophon.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine><itemref idref="nav"/><itemref idref="c1"/><itemref idref="c2"/><itemref idref="c3"/></spine>
</package>"""


def _page(body: str) -> str:
    return ('<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml">'
            f"<head><title>t</title><style>p{{margin:0}}</style></head><body>{body}</body></html>")


CH1 = _page("<h1>第一章　灯台</h1>"
            "<p>　<ruby>岬<rt>みさき</rt></ruby>の灯台は、十年前に灯を落とした。</p>"
            "<p>「まだ登れるの？」と澪は聞いた。</p>"
            "<p>「階段は生きてる」と老人は答えた。<br/>澪は錆びた扉を押した。</p>")
CH2 = _page("<h1>第二章　手紙</h1>"
            f"<p>最上階の机に、{CH2_ONLY}が一通あった。</p>"
            "<p>「これは、あなたのお母さんのだ」と老人は言った。</p>"
            "<p>澪は手紙を開けずに、ポケットに入れた。</p>")
COLOPHON = _page("<p>奥付　二〇二六年</p>")


def make_epub(path, extra: dict[str, str] | None = None):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", CONTAINER)
        z.writestr("OEBPS/content.opf", OPF)
        z.writestr("OEBPS/nav.xhtml", _page("<nav><ol><li>第一章</li></ol></nav>"))
        z.writestr("OEBPS/text/ch1.xhtml", CH1)
        z.writestr("OEBPS/text/ch2.xhtml", CH2)
        z.writestr("OEBPS/text/colophon.xhtml", COLOPHON)
        for name, body in (extra or {}).items():
            z.writestr(name, body)
    return path


def digest(user: str) -> Digest:
    if "奥付" in user:
        return Digest(kind="本編以外", summary="奥付")
    return Digest(kind="本編", summary="澪が灯台を訪ねる")


def make_bible() -> BibleProposal:
    return BibleProposal(
        characters=[Character(id="mio", name="澪", looks=["肩までの黒髪", "紺のコート"], speech="くだけた口調"),
                    Character(id="rojin", name="老人", looks=["白いひげ", "灰色の作業着"])],
        places=[Place(id="todai", name="岬の灯台", looks="白い塔。塗装がはげている")],
        episodes=[Episode(num=1, title="灯台", chapters=["C001"], summary="澪が灯台に入る", hook="扉が開く"),
                  Episode(num=2, title="手紙", chapters=["C002"], summary="澪が手紙を受け取る")],
        omitted=[Omitted(chapter="C003", reason="奥付")],
        notes=["澪の年齢は原作にない"])


def make_script(ep: int) -> Script:
    if ep == 1:
        lines = [Line(kind="ト書き", text="岬の灯台。灯は消えている。", source="C001-P001"),
                 Line(kind="セリフ", who="mio", text="まだ登れるの？", source="C001-P002", verbatim=True),
                 Line(kind="セリフ", who="rojin", text="階段は生きてる", source="C001-P003", verbatim=True),
                 Line(kind="ト書き", text="澪が錆びた扉を押す。", source="C001-P004")]
    else:
        lines = [Line(kind="セリフ", who="rojin", text="これは、あなたのお母さんのだ", source="C002-P002", verbatim=True),
                 Line(kind="ナレーション", text="澪は手紙を開けなかった。", source="C002-P003")]
    return Script(episode=ep, scenes=[Scene(place="todai", characters=["mio", "rojin"], lines=lines)])


def make_board(ep: int) -> Board:
    s = f"E{ep:02d}-S01"
    if ep == 1:
        cuts = [Cut(scene=s, seconds=3, size="ロング", place="todai", action="岬に立つ灯台。灯は消えている"),
                Cut(scene=s, seconds=3, size="バストアップ", place="todai", characters=["mio"],
                    action="澪が塔を見上げる", lines=["E01-L002"]),
                Cut(scene=s, seconds=3, size="ミディアム", place="todai", characters=["rojin"],
                    action="老人が扉の前でうなずく", lines=["E01-L003"])]
    else:
        cuts = [Cut(scene=s, seconds=3.5, place="todai", characters=["rojin"], action="老人が手紙を差し出す",
                    lines=["E02-L001"]),
                Cut(scene=s, seconds=4, place="todai", characters=["mio"], action="澪が手紙をポケットに入れる",
                    lines=["E02-L002"])]
    return Board(episode=ep, cuts=cuts)


def _episode(user: str) -> int:
    return int(re.search(r"第(\d+)話の脚本を書いて", user).group(1))


@pytest.fixture
def epub(tmp_path):
    return make_epub(tmp_path / "book.epub")


@pytest.fixture
def harness(tmp_path, epub) -> Harness:
    root = tmp_path / "work"
    main(["new", str(root), "--epub", str(epub)])
    (root / "plan.yaml").write_text(
        'title: "岬の灯台"\nrights:\n  basis: "自作"\npolicy: "原作の順を保つ"\nepisode_seconds: 10\n', encoding="utf-8")
    (root / "look.md").write_text("# 絵柄の仕様\n\n- 画風：水彩ふうの淡い色\n", encoding="utf-8")
    fake = FakeBackend()
    fake.queue("digest", digest)
    fake.queue("planner", make_bible())
    fake.queue("scriptwriter", lambda user: make_script(_episode(user)))
    fake.queue("director", lambda user: make_board(2 if "E02-L001" in user else 1))
    return Harness(Project(root), backend=fake)


def set_voices(h: Harness) -> None:
    h.project.cast_path.write_text('narrator: "Kyoko"\nvoices:\n  mio: "Kyoko"\n  rojin: "Otoya"\n', encoding="utf-8")


@pytest.fixture
def boarded(harness) -> Harness:
    """第1話の絵コンテの承認まで済ませた作品。"""
    h = harness
    h.approve("plan")
    h.bible()
    h.approve("bible")
    h.cast()
    set_voices(h)
    h.approve("cast")
    h.make_script(1)
    h.approve("script:1")
    h.make_board(1)
    h.approve("board:1")
    return h
