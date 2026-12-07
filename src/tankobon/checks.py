"""設定、脚本、ネームの機械検査。モデルは呼ばない。

マンガの読みやすさの決まりの多くは、数えられる。絵を作る前に分かる食い違いは、ここで止める。
決まりの出どころは README の「検査している決まり」にまとめてある。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from . import layout
from .models import LETTERED, Koma, Line, Name, Script, chapter_of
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


def chars(text: str) -> int:
    return len(re.sub(r"\s", "", text))


def koma_lines(koma: Koma, script: Script) -> list[Line]:
    """このコマに文字として載る行（ト書きは除く）。"""
    by_id = {l.id: l for l in script.lines()}
    return [by_id[i] for i in koma.lines if i in by_id and by_id[i].kind in LETTERED]


# ---------- 設定とシリーズ構成 ----------

def check_bible(p: Project) -> list[Problem]:
    out: list[Problem] = []
    E = lambda w, m: out.append(Problem("エラー", w, m))
    W = lambda w, m: out.append(Problem("警告", w, m))
    people, places, series = p.characters(), p.places(), p.series()
    known = [c.id for c in p.index().chapters]

    for kind, items in (("人物", people), ("場所", places)):
        for i in items:
            if not ID_OK.match(i):
                E(f"{kind} {i}", "ID は半角の小文字、数字、アンダースコアで書く")
    for c in people.values():
        if not c.looks:
            W(f"人物 {c.id}", "外見（looks）が空。キャラクター表を作れない")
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
    size = {c.id: c.paragraphs for c in p.index().chapters}
    pid = lambda c, n: f"{c}-P{n:03d}"
    num = lambda para: int(para.rsplit("P", 1)[1])
    spans: dict[str, list[tuple[int, int, int]]] = {}   # 章 → [(最初の段落, 最後の段落, 話数)]
    target = plan.episode_pages * plan.source_chars_per_page
    for e in series.episodes:
        if not e.chapters:
            E(f"第{e.num}話", "原作の章が1つも割り当てられていない")
        bad = False
        for c in e.chapters:
            if c not in known:
                E(f"第{e.num}話", f"章 {c} が原作にない")
                bad = True
                continue
            used.setdefault(c, f"第{e.num}話")
            if known.index(c) < last:
                W(f"第{e.num}話", f"章 {c} が原作の順と入れ替わっている")
            last = max(last, known.index(c))
        for label, para, ch in (("start", e.start, e.chapters[:1]), ("end", e.end, e.chapters[-1:])):
            if para and (not ch or chapter_of(para) != ch[0] or not 1 <= num(para) <= size.get(ch[0], 0)):
                E(f"第{e.num}話", f"{label} の段落 {para} が、{'最初' if label == 'start' else '最後'}の章（{ch[0] if ch else 'なし'}）にない")
                bad = True
        if bad:
            continue
        for i, c in enumerate(e.chapters):
            a = num(e.start) if e.start and i == 0 else 1
            b = num(e.end) if e.end and i == len(e.chapters) - 1 else size[c]
            if a > b:
                E(f"第{e.num}話", f"章 {c} の範囲が逆（{pid(c, a)} から {pid(c, b)}）")
                continue
            spans.setdefault(c, []).append((a, b, e.num))
        chars_ = sum(chars(t) for t in p.episode_paragraphs(e).values())
        if target and chars_ > target * 1.5:
            W(f"第{e.num}話", f"原作が {chars_} 字ある（目安は {target} 字。{plan.episode_pages} ページ × {plan.source_chars_per_page} 字）。"
                             "ページに収まらない。段落で区切って、話を分ける")
    # 分けた章は、段落が1つも漏れず、重ならないこと
    for c, parts in spans.items():
        at = 1
        for a, b, n in sorted(parts):
            if a > at:
                E("series", f"章 {c} の段落 {pid(c, at)}〜{pid(c, a - 1)} が、どの話にも入っていない")
            elif a < at:
                E(f"第{n}話", f"章 {c} の段落 {pid(c, a)}〜{pid(c, min(b, at - 1))} が、前の話と重なっている")
            at = max(at, b + 1)
        if at <= size[c]:
            E("series", f"章 {c} の段落 {pid(c, at)}〜{pid(c, size[c])} が、どの話にも入っていない")
    for o in series.omitted:
        if o.chapter not in known:
            E("omitted", f"章 {o.chapter} が原作にない")
        elif o.chapter in used:
            E("omitted", f"章 {o.chapter} は {used[o.chapter]} に入っているのに、マンガにしない章にも入っている")
        elif not o.reason.strip():
            E("omitted", f"章 {o.chapter} をマンガにしない理由が空")
        used.setdefault(o.chapter, "omitted")
    # 原作の章は、どれかの話に入れるか、理由を付けて外すかのどちらか。黙って落とさせない
    for c in known:
        if c not in used:
            E("series", f"章 {c} がどの話にも入っておらず、マンガにしない章（omitted）にもない")
    return out


# ---------- 脚本 ----------

def check_script(p: Project, script: Script) -> list[Problem]:
    out: list[Problem] = []
    E = lambda w, m: out.append(Problem("エラー", w, m))
    W = lambda w, m: out.append(Problem("警告", w, m))
    people, places, cfg = p.characters(), p.places(), p.config.name
    ep = next((e for e in p.series().episodes if e.num == script.episode), None)
    if not ep:
        return [Problem("エラー", "script", f"第{script.episode}話がシリーズ構成にない")]
    paras = p.episode_paragraphs(ep)
    in_chapters = p.paragraphs(ep.chapters)
    narration = p.plan().narration

    if not script.lines():
        E("script", "行が1つもない")
    for s in script.scenes:
        if s.place and s.place not in places:
            E(s.id, f"場所 {s.place} が設定にない")
        for c in s.characters:
            if c not in people:
                E(s.id, f"人物 {c} が設定にない")
        for l in s.lines:
            if not l.text.strip():
                E(l.id, "中身が空")
            if l.kind in ("セリフ", "モノローグ"):
                if l.who not in people:
                    E(l.id, f"話し手 {l.who or '（空）'} が設定にない")
                elif l.who not in s.characters:
                    E(l.id, f"話し手 {l.who} が、この場にいる人物に入っていない")
            if l.kind == "ナレーション" and not narration:
                E(l.id, "企画でナレーションを使わないと決めている")
            # 長いセリフは、大きな吹き出し1つに詰めず、分ける
            if l.kind in LETTERED and chars(l.text) > cfg.max_balloon_chars:
                E(l.id, f"{chars(l.text)} 字ある。吹き出し1つは {cfg.max_balloon_chars} 字まで。行を分ける")
            if l.source:
                if l.source not in paras:
                    outside = l.source in in_chapters or (chapter_of(l.source) and chapter_of(l.source) not in ep.chapters)
                    where = "この話の範囲の外" if outside else "原作にない"
                    E(l.id, f"出どころの段落 {l.source} が{where}")
                # 台詞の最後の句点は比べない。原作は「……です」と閉じ、吹き出しでは「……です。」と書くことがある
                elif l.verbatim and _norm(l.text).rstrip("。") not in _norm(paras[l.source]):
                    E(l.id, f"原作どおり（verbatim）としているが、段落 {l.source} に同じ文がない")
            elif l.verbatim:
                E(l.id, "原作どおり（verbatim）としているが、出どころの段落がない")

    lettered = script.lettered()
    added = [l for l in lettered if not l.source]
    if lettered and added:
        W("script", f"原作に出どころのない行が {len(added)} 行（文字になる行の {len(added) * 100 // len(lettered)}%）")
    # 小説の地の文やモノローグを、そのまま枠に貼ると「情報の羅列」になる。絵で見せる
    total = sum(chars(l.text) for l in lettered)
    told = sum(chars(l.text) for l in lettered if l.kind in ("ナレーション", "モノローグ"))
    if total and told / total > cfg.max_narration_ratio:
        W("script", f"文字の {told * 100 // total}% がナレーションとモノローグ（目安は {cfg.max_narration_ratio:.0%} まで）。"
                    "絵で伝わることは、ト書きにして絵に任せる")
    if paras:
        used = {l.source for l in script.lines() if l.source in paras}
        W("script", f"原作の段落 {len(paras)} のうち、脚本が出どころにしたのは {len(used)}（{len(used) * 100 // len(paras)}%）")
    return out


# ---------- ネーム ----------

def check_name(p: Project, script: Script, name: Name) -> list[Problem]:
    out: list[Problem] = []
    E = lambda w, m: out.append(Problem("エラー", w, m))
    W = lambda w, m: out.append(Problem("警告", w, m))
    cfg, page_cfg = p.config.name, p.config.page
    scenes = {s.id: s for s in script.scenes}
    lines = {l.id: l for l in script.lines()}
    order = {l.id: i for i, l in enumerate(script.lines())}
    places = p.places()

    if not name.pages:
        return [Problem("エラー", "name", "ページが1つもない")]
    n_pages, target = len(name.pages), p.plan().episode_pages
    lo, hi = round(target * cfg.min_ratio), round(target * cfg.max_ratio)
    if not lo <= n_pages <= hi:
        E("name", f"{n_pages} ページで、目安（{lo}〜{hi} ページ）から外れている")
    # 1ページ目は左ページ。偶数ページで終われば右ページで終わり、次の話がまた左ページから始まる
    if n_pages % 2:
        E("name", f"{n_pages} ページ。ページ数は偶数にする（次の話を左ページから始めるため）")

    seen: dict[str, str] = {}
    last, hiki = -1, 0
    for page in name.pages:
        where = f"{page.num}ページ"
        komas = page.komas()
        rects = layout.koma_rects(page, page_cfg)
        left_page = page.num % 2 == 1  # 右綴じでは、奇数ページが左（めくる直前）
        if not komas:
            E(where, "コマが1つもない")
            continue
        if len(komas) > cfg.max_komas:
            E(where, f"コマが {len(komas)} 個ある。1ページは {cfg.max_komas} コマまで")
        if len(page.rows) > cfg.max_rows:
            E(where, f"段が {len(page.rows)} 段ある。{cfg.max_rows} 段まで")
        for r in page.rows:
            if len(r.komas) > cfg.max_row_komas:
                E(where, f"1段にコマが {len(r.komas)} 個ある。{cfg.max_row_komas} 個まで")
        # 同じ大きさのコマを並べると、どこが大事かが伝わらない
        if len(komas) >= 4 and len({(round(r.w), round(r.h)) for r in rects}) == 1:
            W(where, "コマがすべて同じ大きさ。伝えたい強さで大きさに差をつける")
        page_chars = 0

        for i, (k, rect) in enumerate(zip(komas, rects, strict=True)):
            scene = scenes.get(k.scene)
            if not scene:
                E(k.id, f"シーン {k.scene} が脚本にない")
            if k.place and k.place not in places:
                E(k.id, f"場所 {k.place} が設定にない")
            if not k.action.strip():
                E(k.id, "コマに描くもの（action）が空")
            if k.figure and k.characters:
                E(k.id, "図解のコマ（figure）に人物は描けない。characters を空にするか、図解をやめる")
            for ch in k.characters:
                if scene and ch not in scene.characters:
                    E(k.id, f"人物 {ch} が、シーン {k.scene} の場にいる人物に入っていない")

            mine: list[Line] = []
            for lid in k.lines:
                l = lines.get(lid)
                if not l:
                    E(k.id, f"行 {lid} が脚本にない")
                    continue
                if l.kind not in LETTERED:
                    continue
                if scene and all(x.id != lid for x in scene.lines):
                    E(k.id, f"行 {lid} は別のシーンの行")
                if lid in seen:
                    E(k.id, f"行 {lid} は {seen[lid]} にも載っている")
                seen[lid] = k.id
                if order[lid] < last:
                    E(k.id, f"行 {lid} の順が脚本と入れ替わっている")
                last = max(last, order[lid])
                mine.append(l)
            n_chars = sum(chars(l.text) for l in mine)
            page_chars += n_chars
            if len(mine) > cfg.max_koma_balloons:
                E(k.id, f"吹き出しが {len(mine)} 個ある。1コマは {cfg.max_koma_balloons} 個まで。コマを分ける")
            if n_chars > cfg.max_koma_chars:
                E(k.id, f"文字が {n_chars} 字ある。1コマは {cfg.max_koma_chars} 字まで。コマを分ける")
            if mine:
                boxes = layout.place_balloons(rect, mine, page_cfg)
                if boxes is None:
                    E(k.id, "吹き出しがコマに収まらない。コマを大きくするか、行を別のコマに移す")
                elif sum(b.area for b in boxes) > rect.area * cfg.max_balloon_area:
                    E(k.id, f"吹き出しがコマの {sum(b.area for b in boxes) * 100 / rect.area:.0f}% を占める"
                            f"（{cfg.max_balloon_area:.0%} まで）。絵が見えなくなる")
            # 吹き出しは右から読む。先に話す人物が左にいると、しっぽが交差する（たすきがけ）
            spots = [k.characters.index(l.who) for l in mine if l.kind == "セリフ" and l.who in k.characters]
            if any(b < a for a, b in zip(spots, spots[1:], strict=False)):
                W(k.id, "話す順と立ち位置が逆。先に話す人物を右に置く（characters は右から左の順）")

            first, final = i == 0, i == len(komas) - 1
            if k.beat == "引き":
                hiki += 1
                if not (left_page and final):
                    E(k.id, "「引き」は、左ページ（奇数ページ）の最後のコマに置く。めくる直前のコマだから")
            elif k.beat == "受け":
                if left_page or not first:
                    E(k.id, "「受け」は、右ページ（偶数ページ）の最初のコマに置く。めくって最初に目に入るコマだから")
            if k.beat in ("受け", "見せ場"):
                if rect.area < max(r.area for r in rects) - 1:
                    E(k.id, f"「{k.beat}」なのに、このページでいちばん大きいコマではない")
            if k.beat == "見せ場" and left_page and page.num > 1 and not first:
                W(k.id, "「見せ場」が左ページの途中にある。めくる前に目に入り、驚きが弱まる")
        if page_chars > cfg.max_koma_chars * 4:
            W(where, f"文字が {page_chars} 字ある。読むページになっている")

    # 文字になる行は、どれかのコマに必ず1回だけ載せる。脚本を黙って削らせない
    for l in script.lettered():
        if l.id not in seen:
            E("name", f"行 {l.id}（{l.text[:15]}）がどのコマにも載っていない")
    turns = (n_pages - 1) // 2  # めくる回数
    if turns and hiki < max(1, turns // 2):
        W("name", f"「引き」が {hiki} か所（めくりは {turns} 回）。めくらせる仕掛けが少ない")
    return out
