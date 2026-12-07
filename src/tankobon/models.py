"""企画、原作の索引、設定、脚本、ネーム、台帳のスキーマ。

モデルに構造化出力させる型（Digest、BibleProposal、Script、Name、Critique）は、
辞書や Optional を避けて単純な型だけで組む。構造化出力の JSON Schema の制約に収めるため。
ID（シーン、行、ページ、コマ）はモデルに付けさせず、ハーネスが振る。
"""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

KOMA_ID = re.compile(r"^E(\d{2})-P(\d{2,3})-K(\d)$")
PARA_ID = re.compile(r"^(C\d{3})-P\d{3}$")
RIGHTS = ("自作", "パブリックドメイン", "許諾済み")
LETTERED = ("セリフ", "モノローグ", "ナレーション")  # 紙面に文字として載る行


def koma_key(koma_id: str) -> tuple[int, int, int]:
    """コマ ID（E01-P03-K2）を (話数, ページ, 順番) にする。"""
    m = KOMA_ID.match(koma_id)
    if not m:
        raise ValueError(f"コマ ID の形式が違う（E01-P03-K2 の形で書く）: {koma_id!r}")
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def chapter_of(para_id: str) -> str:
    """段落 ID（C003-P012）から章 ID（C003）を取り出す。形式が違えば空文字。"""
    m = PARA_ID.match(para_id)
    return m.group(1) if m else ""


class M(BaseModel):
    model_config = ConfigDict(extra="forbid")


SAFE_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


class Named(M):
    """ID がファイル名になるもの。モデルが決めた ID で、作品フォルダの外に書かせない。"""
    id: str

    @field_validator("id")
    @classmethod
    def _safe_id(cls, v: str) -> str:
        if not SAFE_ID.match(v):
            raise ValueError(f"ID は半角の英小文字、数字、_、- で 32 字まで: {v!r}")
        return v


# ---------- 企画 ----------

class Rights(M):
    basis: str = Field("", description="原作をマンガにしてよい根拠。自作 / パブリックドメイン / 許諾済み")
    note: str = Field("", description="根拠の補足（著者の没年、許諾の範囲と相手 など）")


class Plan(M):
    title: str = ""
    author: str = Field("", description="原作者")
    rights: Rights = Rights()
    policy: str = Field("", description="脚色の方針。何を残し、何を削ってよいか")
    audience: str = ""
    episode_pages: int = Field(16, description="1話のページ数（偶数）")
    source_chars_per_page: int = Field(200, description="マンガ1ページに入れる原作の字数の目安。話の区切りを決めるのに使う")
    episodes: int = Field(0, description="話数。0 なら構成の案に任せる")
    narration: bool = Field(True, description="ナレーションの枠を使うか")
    constraints: list[str] = Field(default_factory=list, description="内容の制約")
    open_questions: list[str] = Field(default_factory=list, description="まだ決まっていないこと")


# ---------- 原作 ----------

class ChapterInfo(M):
    id: str
    title: str = ""
    href: str = Field("", description="epub の中のファイル")
    paragraphs: int = 0
    chars: int = 0
    sha256: str = Field("", description="取り込んだ章ファイルのハッシュ")


class SourceIndex(M):
    title: str = ""
    author: str = ""
    language: str = ""
    epub_sha256: str = ""
    chapters: list[ChapterInfo] = Field(default_factory=list)


class DigestPerson(M):
    name: str
    note: str = Field("", description="この章で分かる外見、年齢、口調、立場")


class DigestEvent(M):
    summary: str
    paragraphs: list[str] = Field(default_factory=list, description="根拠の段落 ID")


class Digest(M):
    kind: Literal["本編", "本編以外"] = Field("本編", description="表紙、目次、奥付、あとがきは「本編以外」")
    summary: str = ""
    people: list[DigestPerson] = Field(default_factory=list)
    places: list[str] = Field(default_factory=list)
    events: list[DigestEvent] = Field(default_factory=list)


# ---------- 設定とシリーズ構成 ----------

class Character(Named):
    id: str = Field(description="半角英数字の ID。ファイル名になる")
    name: str
    reading: str = ""
    role: str = ""
    age: str = ""
    looks: list[str] = Field(default_factory=list, description="外見。原作に書かれていることと、補ったことを分けて書く")
    costume: str = ""
    speech: str = Field("", description="口調、一人称、呼び方")
    first_chapter: str = Field("", description="初めて出る章の ID")


class Place(Named):
    id: str
    name: str
    looks: str = Field("", description="見た目、光、時代")


class Episode(M):
    num: int
    title: str = ""
    chapters: list[str] = Field(default_factory=list, description="この話にする章の ID")
    start: str = Field("", description="最初の章を途中から始めるときの、最初の段落 ID。空なら章の頭から")
    end: str = Field("", description="最後の章を途中で終えるときの、最後の段落 ID。空なら章の終わりまで")

    @field_validator("start", "end")
    @classmethod
    def _para(cls, v: str) -> str:
        if v and not PARA_ID.match(v):
            raise ValueError(f"段落 ID の形（C001-P001）ではない: {v!r}")
        return v

    def covers(self, para_id: str) -> bool:
        """この話の範囲に、段落が入っているか。段落 ID は桁をそろえてあるので、文字列で比べられる。"""
        ch = chapter_of(para_id)
        if ch not in self.chapters:
            return False
        if self.start and ch == self.chapters[0] and para_id < self.start:
            return False
        return not (self.end and ch == self.chapters[-1] and para_id > self.end)
    summary: str = ""
    hook: str = Field("", description="話の終わりの引き")


class Omitted(M):
    chapter: str
    reason: str


class Series(M):
    episodes: list[Episode] = Field(default_factory=list)
    omitted: list[Omitted] = Field(default_factory=list, description="マンガにしない章と、その理由")


class BibleProposal(M):
    characters: list[Character]
    places: list[Place]
    episodes: list[Episode]
    omitted: list[Omitted]
    notes: list[str] = Field(default_factory=list, description="人に確かめてほしいこと")


# ---------- 脚本 ----------

class Line(M):
    id: str = Field("", description="ハーネスが振る（E01-L001）")
    kind: Literal["セリフ", "モノローグ", "ナレーション", "ト書き"]
    who: str = Field("", description="セリフとモノローグのときは人物の ID")
    text: str
    source: str = Field("", description="出どころの段落 ID。原作にない行は空")
    verbatim: bool = Field(False, description="原作の文をそのまま使った行なら true")


class Scene(M):
    id: str = Field("", description="ハーネスが振る（E01-S01）")
    place: str = Field("", description="場所の ID")
    time: str = ""
    characters: list[str] = Field(default_factory=list, description="場にいる人物の ID")
    summary: str = ""
    lines: list[Line] = Field(default_factory=list)


class Script(M):
    episode: int
    title: str = ""
    scenes: list[Scene] = Field(default_factory=list)

    def lines(self) -> list[Line]:
        return [l for s in self.scenes for l in s.lines]

    def lettered(self) -> list[Line]:
        return [l for l in self.lines() if l.kind in LETTERED]


# ---------- ネーム ----------

class Koma(M):
    id: str = Field("", description="ハーネスが振る（E01-P03-K2）")
    scene: str = Field(description="シーンの ID")
    width: int = Field(1, description="同じ段の中での幅の比（1〜3）")
    size: str = Field("", description="ロング / フル / ミディアム / バストアップ / アップ など")
    angle: str = Field("", description="アングル（正面、あおり、ふかん など）")
    place: str = Field("", description="場所の ID")
    characters: list[str] = Field(default_factory=list, description="コマに描く人物の ID")
    action: str = Field(description="コマに描くもの。誰が、どこで、どんな姿勢と表情で、何をしているか")
    lines: list[str] = Field(default_factory=list, description="このコマに載せる行の ID")
    figure: bool = Field(False, description="図解のコマ（模式図、グラフ、式や数字を書いたメモ）なら true。"
                                            "絵の生成には出さず、線と文字でハーネスが描く")
    beat: Literal["", "引き", "受け", "見せ場"] = Field(
        "", description="引き：めくらせるコマ。受け：めくった先の最初のコマ。見せ場：大きく見せるコマ")


class Row(M):
    height: int = Field(1, description="ページの中での段の高さの比（1〜4）")
    komas: list[Koma] = Field(default_factory=list, description="段の中のコマ。右から左の順")


class Page(M):
    num: int = Field(0, description="ハーネスが振る（1 から）")
    rows: list[Row] = Field(default_factory=list, description="段。上から下の順")

    def komas(self) -> list[Koma]:
        return [k for r in self.rows for k in r.komas]


class Name(M):
    episode: int
    pages: list[Page] = Field(default_factory=list)

    def komas(self) -> list[Koma]:
        return [k for p in self.pages for k in p.komas()]


# ---------- 図解 ----------

FIGURE_POINTS = {"円": (3, 3), "文字": (2, 2), "四角": (4, 4), "波": (4, 4)}  # 部品ごとの points の個数（下限、上限）


class Shape(M):
    """図の部品。座標は、コマの左上を (0, 0)、右下を (100, 100) とする。x は右へ、y は下へ増える。"""
    kind: Literal["線", "点線", "曲線", "波", "矢印", "両矢印", "四角", "円", "文字"]
    points: list[float] = Field(description="x, y の順に並べた座標。線・点線・曲線・矢印・両矢印は通る点を2つ以上。"
                                            "波は始点と終点。四角は向かい合う2つの角。円は中心と半径（半径はコマの高さを 100 とした値）。"
                                            "文字は中心の1点")
    text: str = Field("", description="文字のときの中身。横書きで載る。短くする")
    weight: Literal["細", "中", "太"] = Field("中", description="線の太さ。文字のときは字の大きさ")
    fill: Literal["なし", "白", "灰", "黒"] = Field("なし", description="四角と円の塗り")
    waves: float = Field(0, description="波のときの、始点から終点までの山の数")
    amp: float = Field(0, description="波のときの、山の高さ（中心の線から山の頂まで。y の単位）")

    @model_validator(mode="after")
    def _shape(self) -> Shape:
        lo, hi = FIGURE_POINTS.get(self.kind, (4, 400))
        n = len(self.points)
        if not lo <= n <= hi or (self.kind != "円" and n % 2):
            raise ValueError(f"{self.kind} の points の個数が違う（{n} 個）")
        if self.kind == "文字" and not self.text.strip():
            raise ValueError("文字の text が空")
        if self.kind == "波" and (self.waves <= 0 or self.amp <= 0):
            raise ValueError("波には waves（山の数）と amp（山の高さ）が要る")
        return self


class Figure(M):
    shapes: list[Shape] = Field(default_factory=list, description="描く順。あとのものが上に重なる")
    note: str = Field("", description="図で何を見せたか。1〜2文")


# ---------- 批評 ----------

class Issue(M):
    severity: Literal["重大", "軽微"]
    where: str = ""
    problem: str
    suggestion: str = ""


class Critique(M):
    issues: list[Issue] = Field(default_factory=list)
    summary: str = ""


# ---------- 台帳（ハーネスが書く。モデルの出力には使わない） ----------

class Spend(M):
    what: str
    cost: float
    at: str


class Adopted(M):
    take: int
    card_hash: str
    forced: bool = False
    reason: str = ""
    at: str = ""


class Ledger(M):
    spends: list[Spend] = Field(default_factory=list)
    adopted: dict[str, Adopted] = Field(default_factory=dict, description="コマの ID → 採用したテイク")
    episodes_done: list[int] = Field(default_factory=list)

    @property
    def spent(self) -> float:
        return round(sum(s.cost for s in self.spends), 4)
