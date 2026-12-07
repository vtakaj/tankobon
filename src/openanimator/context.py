"""モデルに渡す文脈の組み立て。

何を渡し、何を渡さないかをここで決める。

- 脚本の担当には、その話に割り当てた章の本文だけを渡す。先の章は渡さない。
  「先の展開を前倒しするな」と頼むのではなく、そもそも見せない。
- 演出（絵コンテ）の担当には、承認した脚本だけを渡す。原作の本文は渡さない。
  脚本にない場面を原作から足せないようにするため。
- 原作との照合の担当には、原作と脚本だけを渡す。設定や方針は渡さない。
- 画像の生成には、カット1枚ぶんの情報と、映る人物の外見だけを渡す。
"""
from __future__ import annotations

from .checks import cut_lines
from .models import Character, Cut, Episode, Script
from .project import Project


def tag(name: str, body: str) -> str:
    return f"<{name}>\n{body.strip()}\n</{name}>" if body and body.strip() else ""


def join(*parts: str) -> str:
    return "\n\n".join(p for p in parts if p)


def episode(p: Project, ep: int) -> Episode | None:
    return next((e for e in p.series().episodes if e.num == ep), None)


def render_character(c: Character) -> str:
    rows = [("名前", f"{c.name}（{c.reading}）" if c.reading else c.name), ("ID", c.id), ("役割", c.role),
            ("年齢", c.age), ("外見", "、".join(c.looks)), ("服装", c.costume), ("声", c.voice), ("口調", c.speech)]
    return "\n".join(f"- {k}：{v}" for k, v in rows if v)


def render_bible(p: Project, only: list[str] | None = None) -> str:
    chars = [c for c in p.characters().values() if only is None or c.id in only]
    people = "\n\n".join(render_character(c) for c in chars)
    places = "\n".join(f"- {x.id}（{x.name}）：{x.looks}" for x in p.places().values())
    return join(tag("人物", people), tag("場所", places))


def render_plan(p: Project) -> str:
    plan = p.plan()
    rows = [("題名", plan.title), ("脚色の方針", plan.policy), ("見る人", plan.audience),
            ("1話の尺", f"{plan.episode_seconds} 秒"), ("話数", str(plan.episodes) if plan.episodes else "構成に任せる"),
            ("ナレーション", "使う" if plan.narration else "使わない"), ("制約", "、".join(plan.constraints))]
    return "\n".join(f"- {k}：{v}" for k, v in rows if v)


def source_text(p: Project, chapters: list[str]) -> str:
    return "\n\n".join(p.chapter_text(c).strip() for c in chapters)


def render_script(script: Script, names: dict[str, str]) -> str:
    L = [f"# 第{script.episode}話 {script.title}".rstrip(), ""]
    for s in script.scenes:
        who = "、".join(f"{names.get(c, c)}（{c}）" for c in s.characters)
        L += [f"## {s.id}　場所：{s.place}　時：{s.time}　人物：{who}", s.summary, ""]
        for l in s.lines:
            head = {"セリフ": f"{names.get(l.who, l.who)}（{l.who}）「{l.text}」", "ナレーション": f"N「{l.text}」"}.get(
                l.kind, f"（ト書き）{l.text}")
            L.append(f"- {l.id} {head}")
        L.append("")
    return "\n".join(L)


# ---------- 工程ごとの文脈 ----------

def digest_context(p: Project, chapter_id: str) -> str:
    return tag("章の本文", p.chapter_text(chapter_id))


def bible_context(p: Project) -> str:
    index = p.index()
    chapters = "\n".join(f"- {c.id}「{c.title}」{c.chars} 字" for c in index.chapters)
    digests = "\n\n".join(f"## {c.id}\n" + (p.digests_dir / f"{c.id}.yaml").read_text(encoding="utf-8")
                          for c in index.chapters if (p.digests_dir / f"{c.id}.yaml").exists())
    return join(tag("企画", render_plan(p)), tag("絵柄の仕様", p.look()), tag("章の一覧", chapters),
                tag("章ごとの要約", digests))


def script_context(p: Project, ep: int, notes: str = "", current: str = "") -> str:
    e = episode(p, ep)
    prev = episode(p, ep - 1)
    row = f"第{e.num}話「{e.title}」\n- 原作の章：{'、'.join(e.chapters)}\n- あらすじ：{e.summary}\n- 終わりの引き：{e.hook}"
    return join(tag("企画", render_plan(p)), render_bible(p),
                tag("前の話のあらすじ", prev.summary if prev else ""), tag("この話", row),
                tag("原作", source_text(p, e.chapters)), tag("今の脚本", current), tag("人の指示", notes))


def fidelity_context(p: Project, script: Script) -> str:
    e = episode(p, script.episode)
    names = {i: c.name for i, c in p.characters().items()}
    return join(tag("原作", source_text(p, e.chapters)), tag("脚本", render_script(script, names)))


def board_context(p: Project, script: Script, notes: str = "", current: str = "") -> str:
    names = {i: c.name for i, c in p.characters().items()}
    return join(tag("絵柄の仕様", p.look()), render_bible(p), tag("脚本", render_script(script, names)),
                tag("今の絵コンテ", current), tag("人の指示", notes))


def render_cut(p: Project, cut: Cut, script: Script) -> str:
    names = {i: c.name for i, c in p.characters().items()}
    place = p.places().get(cut.place)
    lines = cut_lines(cut, script)
    rows = [("カット", cut.id), ("尺", f"{cut.seconds:g} 秒"), ("サイズ", cut.size), ("カメラ", cut.camera),
            ("場所", f"{place.name}。{place.looks}" if place else cut.place),
            ("映る人物", "、".join(names.get(c, c) for c in cut.characters)),
            ("画面に映るもの", cut.action), ("効果音", cut.sfx), ("メモ", cut.note),
            ("このカットの声", " ／ ".join(f"{names.get(l.who, 'ナレーション')}「{l.text}」" for l in lines))]
    return "\n".join(f"- {k}：{v}" for k, v in rows if v)


def frame_prompt(p: Project, cut: Cut, script: Script, template: str) -> str:
    """カットの絵を作らせる文面。映る人物の外見と、このカットの情報だけを入れる。"""
    fmt = p.config.format
    people = "\n\n".join(render_character(c) for i, c in p.characters().items() if i in cut.characters)
    body = join(tag("絵柄の仕様", p.look()), tag("人物", people), tag("カット", render_cut(p, cut, script)))
    return join(body, template.replace("{{width}}", str(fmt.width)).replace("{{height}}", str(fmt.height)))


def sheet_prompt(p: Project, c: Character, template: str) -> str:
    return join(tag("絵柄の仕様", p.look()), tag("人物", render_character(c)), template)


def visual_context(p: Project, cut: Cut, script: Script, sheets: list[str]) -> str:
    people = "\n\n".join(render_character(c) for i, c in p.characters().items() if i in cut.characters)
    refs = "\n".join(f"- 画像{i}：{name} の設定画" for i, name in enumerate(sheets, 2))
    return join(tag("絵柄の仕様", p.look()), tag("人物", people), tag("カット", render_cut(p, cut, script)),
                tag("画像の並び", "- 画像1：このカットの絵\n" + refs))

