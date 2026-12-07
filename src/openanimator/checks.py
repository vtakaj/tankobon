"""設定、脚本、絵コンテの機械検査。モデルは呼ばない。

素材づくりは金と時間がかかる。作る前に分かる食い違いは、ここで止める。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .models import Board, Cut, Line, Script, SPOKEN, chapter_of
from .project import Project

ID_OK = re.compile(r"^[a-z0-9_]+$")


@dataclass
class Problem:
    level: str  # エラー / 警告
    where: str
    msg: str

    def __str__(self) -> str:
        return f"[{self.level}] {self.where}: {self.msg}"


def errors(problems: list[Problem]) -> list[Problem]:
    return [p for p in problems if p.level == "エラー"]


def _norm(text: str) -> str:
    """原作どおりかを比べるための正規化。空白と、かぎ括弧を除く。"""
    return re.sub(r"[\s「」『』]", "", text)


def speech_seconds(lines: list[Line], p: Project) -> float:
    """行を読むのにかかる時間の見込み。"""
    cfg = p.config.speech
    spoken = [l for l in lines if l.kind in SPOKEN]
    if not spoken:
        return 0.0
    chars = sum(len(re.sub(r"\s", "", l.text)) for l in spoken)
    return cfg.lead + chars / cfg.chars_per_sec + cfg.gap * (len(spoken) - 1)


# ---------- 設定とシリーズ構成 ----------

def check_bible(p: Project) -> list[Problem]:
    out: list[Problem] = []
    E = lambda w, m: out.append(Problem("エラー", w, m))
    W = lambda w, m: out.append(Problem("警告", w, m))
    chars, places, series = p.characters(), p.places(), p.series()
    known = [c.id for c in p.index().chapters]

    for kind, items in (("人物", chars), ("場所", places)):
        for i in items:
            if not ID_OK.match(i):
                E(f"{kind} {i}", "ID は半角の小文字、数字、アンダースコアで書く")
    for c in chars.values():
        if not c.looks:
            W(f"人物 {c.id}", "外見（looks）が空。設定画を作れない")
        if c.first_chapter and c.first_chapter not in known:
            E(f"人物 {c.id}", f"初めて出る章 {c.first_chapter} が原作にない")

    if not series.episodes:
        E("series", "話が1つもない")
    nums = [e.num for e in series.episodes]
    if nums != list(range(1, len(nums) + 1)):
        E("series", f"話数は 1 から順に振る（今は {nums}）")
    plan = p.plan()
    if plan.episodes and plan.episodes != len(nums):
        W("series", f"企画の話数（{plan.episodes}）と構成の話数（{len(nums)}）が違う")

    used: dict[str, str] = {}
    last = -1
    for e in series.episodes:
        if not e.chapters:
            E(f"第{e.num}話", "原作の章が1つも割り当てられていない")
        for c in e.chapters:
            if c not in known:
                E(f"第{e.num}話", f"章 {c} が原作にない")
                continue
            if c in used:
                E(f"第{e.num}話", f"章 {c} は {used[c]} にも割り当てられている")
            used[c] = f"第{e.num}話"
            if known.index(c) < last:
                W(f"第{e.num}話", f"章 {c} が原作の順と入れ替わっている")
            last = max(last, known.index(c))
    for o in series.omitted:
        if o.chapter not in known:
            E("omitted", f"章 {o.chapter} が原作にない")
        elif o.chapter in used:
            E("omitted", f"章 {o.chapter} は {used[o.chapter]} に入っているのに、映像にしない章にも入っている")
        elif not o.reason.strip():
            E("omitted", f"章 {o.chapter} を映像にしない理由が空")
        used.setdefault(o.chapter, "omitted")
    # 原作の章は、どれかの話に入れるか、理由を付けて外すかのどちらか。黙って落とさせない
    for c in known:
        if c not in used:
            E("series", f"章 {c} がどの話にも入っておらず、映像にしない章（omitted）にもない")
    return out


# ---------- 脚本 ----------

def check_script(p: Project, script: Script) -> list[Problem]:
    out: list[Problem] = []
    E = lambda w, m: out.append(Problem("エラー", w, m))
    W = lambda w, m: out.append(Problem("警告", w, m))
    chars, places = p.characters(), p.places()
    ep = next((e for e in p.series().episodes if e.num == script.episode), None)
    if not ep:
        return [Problem("エラー", "script", f"第{script.episode}話がシリーズ構成にない")]
    paras = p.paragraphs(ep.chapters)
    narration = p.plan().narration

    if not script.spoken():
        E("script", "セリフもナレーションも1行もない")
    for s in script.scenes:
        if s.place and s.place not in places:
            E(s.id, f"場所 {s.place} が設定にない")
        for c in s.characters:
            if c not in chars:
                E(s.id, f"人物 {c} が設定にない")
        for l in s.lines:
            if not l.text.strip():
                E(l.id, "中身が空")
            if l.kind == "セリフ":
                if l.who not in chars:
                    E(l.id, f"話し手 {l.who or '（空）'} が設定にない")
                elif l.who not in s.characters:
                    E(l.id, f"話し手 {l.who} が、この場にいる人物に入っていない")
            if l.kind == "ナレーション" and not narration:
                E(l.id, "企画でナレーションを使わないと決めている")
            if l.source:
                if l.source not in paras:
                    where = "この話の範囲の外" if chapter_of(l.source) and chapter_of(l.source) not in ep.chapters else "原作にない"
                    E(l.id, f"出どころの段落 {l.source} が{where}")
                elif l.verbatim and _norm(l.text) not in _norm(paras[l.source]):
                    E(l.id, f"原作どおり（verbatim）としているが、段落 {l.source} に同じ文がない")
            elif l.verbatim:
                E(l.id, "原作どおり（verbatim）としているが、出どころの段落がない")

    spoken = script.spoken()
    added = [l for l in spoken if not l.source]
    if spoken and added:
        W("script", f"原作に出どころのない行が {len(added)} 行（話す行の {len(added) * 100 // len(spoken)}%）")
    if paras:
        used = {l.source for l in script.lines() if l.source in paras}
        W("script", f"原作の段落 {len(paras)} のうち、脚本が出どころにしたのは {len(used)}（{len(used) * 100 // len(paras)}%）")
    return out


# ---------- 絵コンテ ----------

def check_board(p: Project, script: Script, board: Board) -> list[Problem]:
    out: list[Problem] = []
    E = lambda w, m: out.append(Problem("エラー", w, m))
    W = lambda w, m: out.append(Problem("警告", w, m))
    cfg = p.config
    scenes = {s.id: s for s in script.scenes}
    lines = {l.id: l for l in script.lines()}
    order = {l.id: i for i, l in enumerate(script.lines())}
    places = p.places()

    if not board.cuts:
        return [Problem("エラー", "board", "カットが1つもない")]
    seen: dict[str, str] = {}
    last = -1
    for c in board.cuts:
        scene = scenes.get(c.scene)
        if not scene:
            E(c.id, f"シーン {c.scene} が脚本にない")
        if c.place and c.place not in places:
            E(c.id, f"場所 {c.place} が設定にない")
        if not c.action.strip():
            E(c.id, "画面に映るもの（action）が空")
        if c.seconds <= 0:
            E(c.id, "尺が 0 秒以下")
        elif c.seconds > cfg.board.max_cut_seconds:
            # 動画の生成は1回に作れる長さに上限がある。止め絵なら長くても作れる
            (E if cfg.video.backend != "none" else W)(
                c.id, f"尺 {c.seconds:g} 秒が、1カットの上限（{cfg.board.max_cut_seconds:g} 秒）を超えている")
        for ch in c.characters:
            if scene and ch not in scene.characters:
                E(c.id, f"人物 {ch} が、シーン {c.scene} の場にいる人物に入っていない")
        mine: list[Line] = []
        for lid in c.lines:
            l = lines.get(lid)
            if not l:
                E(c.id, f"行 {lid} が脚本にない")
                continue
            if l.kind not in SPOKEN:
                continue
            if scene and all(x.id != lid for x in scene.lines):
                E(c.id, f"行 {lid} は別のシーンの行")
            if lid in seen:
                E(c.id, f"行 {lid} は {seen[lid]} にも乗っている")
            seen[lid] = c.id
            if order[lid] < last:
                E(c.id, f"行 {lid} の順が脚本と入れ替わっている")
            last = max(last, order[lid])
            mine.append(l)
        need = speech_seconds(mine, p)
        if need > c.seconds:
            E(c.id, f"声が尺に収まらない見込み（声 {need:.1f} 秒、尺 {c.seconds:g} 秒）")
    # 話す行は、どれかのカットに必ず1回だけ乗せる。脚本を黙って削らせない
    for l in script.spoken():
        if l.id not in seen:
            E("board", f"行 {l.id}（{l.text[:15]}）がどのカットにも乗っていない")

    total, target = sum(c.seconds for c in board.cuts), p.plan().episode_seconds
    lo, hi = target * cfg.board.min_ratio, target * cfg.board.max_ratio
    if not lo <= total <= hi:
        E("board", f"尺の合計が {total:.0f} 秒で、目安（{lo:.0f}〜{hi:.0f} 秒）から外れている")
    return out


def cut_lines(cut: Cut, script: Script) -> list[Line]:
    """このカットで話す行（ト書きは除く）。"""
    by_id = {l.id: l for l in script.lines()}
    return [by_id[i] for i in cut.lines if i in by_id and by_id[i].kind in SPOKEN]
