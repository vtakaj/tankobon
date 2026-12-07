"""企画、原作の索引、設定、脚本、絵コンテ、台帳のスキーマ。

モデルに構造化出力させる型（Digest、BibleProposal、Script、Board、Critique）は、
辞書や Optional を避けて単純な型だけで組む。構造化出力の JSON Schema の制約に収めるため。
ID（シーン、行、カット）はモデルに付けさせず、ハーネスが振り直す。
"""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

CUT_ID = re.compile(r"^E(\d{2})-C(\d{3})$")
PARA_ID = re.compile(r"^(C\d{3})-P\d{3}$")
RIGHTS = ("自作", "パブリックドメイン", "許諾済み")
SPOKEN = ("セリフ", "ナレーション")


def cut_key(cut_id: str) -> tuple[int, int]:
    """カット ID（E01-C003）を (話数, 順番) にする。"""
    m = CUT_ID.match(cut_id)
    if not m:
        raise ValueError(f"カット ID の形式が違う（E01-C003 の形で書く）: {cut_id!r}")
    return int(m.group(1)), int(m.group(2))


def chapter_of(para_id: str) -> str:
    """段落 ID（C003-P012）から章 ID（C003）を取り出す。形式が違えば空文字。"""
    m = PARA_ID.match(para_id)
    return m.group(1) if m else ""


class M(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------- 企画 ----------

class Rights(M):
    basis: str = Field("", description="原作を映像にしてよい根拠。自作 / パブリックドメイン / 許諾済み")
    note: str = Field("", description="根拠の補足（著者の没年、許諾の範囲と相手 など）")


class Plan(M):
    title: str = ""
    author: str = ""
    rights: Rights = Rights()
    policy: str = Field("", description="脚色の方針。何を残し、何を削ってよいか")
    audience: str = ""
    episode_seconds: int = Field(180, description="1話の尺（秒）")
    episodes: int = Field(0, description="話数。0 なら構成の案に任せる")
    narration: bool = Field(True, description="ナレーションを使うか")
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

class Character(M):
    id: str = Field(description="半角英数字の ID。ファイル名になる")
    name: str
    reading: str = ""
    role: str = ""
    age: str = ""
    looks: list[str] = Field(default_factory=list, description="外見。原作に書かれていることと、補ったことを分けて書く")
    costume: str = ""
    voice: str = Field("", description="声の印象（高さ、速さ、質）")
    speech: str = Field("", description="口調、一人称、呼び方")
    first_chapter: str = Field("", description="初めて出る章の ID")


class Place(M):
    id: str
    name: str
    looks: str = Field("", description="見た目、光、色、時代")


class Episode(M):
    num: int
    title: str = ""
    chapters: list[str] = Field(default_factory=list, description="この話にする章の ID")
    summary: str = ""
    hook: str = Field("", description="話の終わりの引き")


class Omitted(M):
    chapter: str
    reason: str


class Series(M):
    episodes: list[Episode] = Field(default_factory=list)
    omitted: list[Omitted] = Field(default_factory=list, description="映像にしない章と、その理由")


class BibleProposal(M):
    characters: list[Character]
    places: list[Place]
    episodes: list[Episode]
    omitted: list[Omitted]
    notes: list[str] = Field(default_factory=list, description="人に確かめてほしいこと")


# ---------- 脚本 ----------

class Line(M):
    id: str = Field("", description="ハーネスが振る（E01-L001）")
    kind: Literal["セリフ", "ナレーション", "ト書き"]
    who: str = Field("", description="セリフのときは人物の ID")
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

    def spoken(self) -> list[Line]:
        return [l for l in self.lines() if l.kind in SPOKEN]

    def scene_of(self, line_id: str) -> Scene | None:
        return next((s for s in self.scenes if any(l.id == line_id for l in s.lines)), None)


# ---------- 絵コンテ ----------

class Cut(M):
    id: str = Field("", description="ハーネスが振る（E01-C001）")
    scene: str = Field(description="シーンの ID")
    seconds: float = Field(description="尺（秒）")
    size: str = Field("", description="ロング / フル / ミディアム / バストアップ / アップ など")
    camera: str = Field("", description="アングルとカメラの動き。動かさないなら「固定」")
    place: str = Field("", description="場所の ID")
    characters: list[str] = Field(default_factory=list, description="画面に映る人物の ID")
    action: str = Field(description="画面に映るもの。誰が、どこで、何をしているか")
    lines: list[str] = Field(default_factory=list, description="このカットに乗せる行の ID")
    sfx: str = ""
    note: str = ""


class Board(M):
    episode: int
    cuts: list[Cut] = Field(default_factory=list)


# ---------- 批評 ----------

class Issue(M):
    severity: Literal["重大", "軽微"]
    where: str = ""
    problem: str
    suggestion: str = ""


class Critique(M):
    issues: list[Issue] = Field(default_factory=list)
    summary: str = ""


# ---------- 配役と台帳（人とハーネスが書く。モデルの出力には使わない） ----------

class Cast(M):
    narrator: str = Field("", description="ナレーションの声")
    voices: dict[str, str] = Field(default_factory=dict, description="人物の ID → 声")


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
    adopted: dict[str, Adopted] = Field(default_factory=dict, description="カットの ID → 採用したテイク")
    episodes_done: list[int] = Field(default_factory=list)

    @property
    def spent(self) -> float:
        return round(sum(s.cost for s in self.spends), 4)
