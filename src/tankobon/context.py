"""モデルに渡す文脈の組み立て。

何を渡し、何を渡さないかをここで決める。

- 脚本の担当には、その話に割り当てた章の本文だけを渡す。先の章は渡さない。
  「先の展開を前倒しするな」と頼むのではなく、そもそも見せない。
- ネームの担当には、承認した脚本だけを渡す。原作の本文は渡さない。
  小説の文を見ながらコマを割ると、文に引っ張られて地の文を貼ってしまうため。
- 原作との照合の担当には、原作と脚本だけを渡す。設定や方針は渡さない。
- 編集者役には、脚本だけを渡す。原作を読んでいない読者として読ませる。
- 絵の生成には、コマ1つぶんの情報と、描く人物の外見だけを渡す。
"""
from __future__ import annotations

from .checks import koma_lines
from .models import Character, Episode, Koma, Script
from .project import Project


def tag(name: str, body: str) -> str:
    return f"<{name}>\n{body.strip()}\n</{name}>" if body and body.strip() else ""


def join(*parts: str) -> str:
    return "\n\n".join(p for p in parts if p)


def episode(p: Project, ep: int) -> Episode | None:
    return next((e for e in p.series().episodes if e.num == ep), None)


def render_character(c: Character) -> str:
    rows = [("名前", f"{c.name}（{c.reading}）" if c.reading else c.name), ("ID", c.id), ("役割", c.role),
            ("年齢", c.age), ("外見", "、".join(c.looks)), ("服装", c.costume), ("口調", c.speech)]
    return "\n".join(f"- {k}：{v}" for k, v in rows if v)


def render_look(c: Character) -> str:
    """絵の生成に渡す人物。絵に見えることだけにする。読み、ID、役割、口調は絵にならず、文面を長くして効きを弱める。"""
    looks = "、".join(x.removeprefix("（補）") for x in c.looks)  # 補ったかどうかは、描く側には関係がない
    rows = [("名前", c.name), ("年齢", c.age), ("外見", looks), ("服装", c.costume)]
    return "\n".join(f"- {k}：{v}" for k, v in rows if v)


def render_bible(p: Project) -> str:
    people = "\n\n".join(render_character(c) for c in p.characters().values())
    places = "\n".join(f"- {x.id}（{x.name}）：{x.looks}" for x in p.places().values())
    return join(tag("人物", people), tag("場所", places))


def render_plan(p: Project) -> str:
    plan = p.plan()
    rows = [("題名", plan.title), ("脚色の方針", plan.policy), ("読む人", plan.audience),
            ("1話のページ数", f"{plan.episode_pages} ページ"), ("話数", str(plan.episodes) if plan.episodes else "構成に任せる"),
            ("ナレーション", "使う" if plan.narration else "使わない"), ("制約", "、".join(plan.constraints))]
    return "\n".join(f"- {k}：{v}" for k, v in rows if v)


def source_text(p: Project, e: Episode) -> str:
    return p.episode_text(e)


def episode_range(e: Episode) -> str:
    span = "、".join(e.chapters)
    if e.start or e.end:
        span += f"（{e.start or '章の頭'} から {e.end or '章の終わり'} まで）"
    return span


def render_line(l, names: dict[str, str]) -> str:
    who = f"{names.get(l.who, l.who)}（{l.who}）"
    return {"セリフ": f"{who}「{l.text}」", "モノローグ": f"{who}の心の声（{l.text}）",
            "ナレーション": f"N［{l.text}］"}.get(l.kind, f"（ト書き）{l.text}")


def render_script(script: Script, names: dict[str, str]) -> str:
    L = [f"# 第{script.episode}話 {script.title}".rstrip(), ""]
    for s in script.scenes:
        who = "、".join(f"{names.get(c, c)}（{c}）" for c in s.characters)
        L += [f"## {s.id}　場所：{s.place}　時：{s.time}　人物：{who}", s.summary, ""]
        L += [f"- {l.id} {render_line(l, names)}" for l in s.lines]
        L.append("")
    return "\n".join(L)


# ---------- 工程ごとの文脈 ----------

def digest_context(p: Project, chapter_id: str) -> str:
    return tag("章の本文", p.chapter_text(chapter_id))


def bible_context(p: Project) -> str:
    index = p.index()
    plan = p.plan()
    guide = (f"1話に入れる原作は {plan.episode_pages * plan.source_chars_per_page} 字ほど"
             f"（{plan.episode_pages} ページ × 1ページ {plan.source_chars_per_page} 字）")
    chapters = "\n".join(f"- {c.id}「{c.title}」{c.chars} 字、{c.paragraphs} 段落。{_running(p, c.id)}" for c in index.chapters)
    digests = "\n\n".join(f"## {c.id}\n" + (p.digests_dir / f"{c.id}.yaml").read_text(encoding="utf-8")
                          for c in index.chapters if (p.digests_dir / f"{c.id}.yaml").exists())
    return join(tag("企画", render_plan(p)), tag("絵柄の仕様", p.look()), tag("分量の目安", guide), tag("章の一覧", chapters),
                tag("章ごとの要約", digests))


def _running(p: Project, chapter_id: str, step: int = 10) -> str:
    """章の中で、どの段落までで何字になるか。話の区切りを字数で決めるための目盛り。"""
    total, marks = 0, []
    paras = list(p.paragraphs([chapter_id]).items())
    for n, (i, text) in enumerate(paras, 1):
        total += len(text)
        if n % step == 0 and n != len(paras):
            marks.append(f"{i.rsplit('-', 1)[1]}まで{total}字")
    return "累計：" + "、".join(marks) if marks else ""


def script_context(p: Project, ep: int, notes: str = "", current: str = "") -> str:
    e = episode(p, ep)
    prev = episode(p, ep - 1)
    row = f"第{e.num}話「{e.title}」\n- 原作の範囲：{episode_range(e)}\n- あらすじ：{e.summary}\n- 終わりの引き：{e.hook}"
    return join(tag("企画", render_plan(p)), render_bible(p),
                tag("前の話のあらすじ", prev.summary if prev else ""), tag("この話", row),
                tag("原作", source_text(p, e)), tag("今の脚本", current), tag("人の指示", notes))


def _names(p: Project) -> dict[str, str]:
    return {i: c.name for i, c in p.characters().items()}


def fidelity_context(p: Project, script: Script) -> str:
    e = episode(p, script.episode)
    return join(tag("原作", source_text(p, e)), tag("脚本", render_script(script, _names(p))))


def editor_context(p: Project, script: Script) -> str:
    return tag("脚本", render_script(script, _names(p)))


def name_context(p: Project, script: Script, notes: str = "", current: str = "") -> str:
    return join(render_bible(p), tag("脚本", render_script(script, _names(p))),
                tag("今のネーム", current), tag("人の指示", notes))


def render_koma(p: Project, koma: Koma, script: Script, speech: bool = True) -> str:
    names = _names(p)
    place = p.places().get(koma.place)
    when = next((sc.time for sc in script.scenes if sc.id == koma.scene), "")
    rows = [("コマ", koma.id), ("サイズ", koma.size), ("アングル", koma.angle),
            ("時（光と、窓の外の明るさはこれに合わせる）", when),
            ("場所", f"{place.name}。{place.looks}" if place else koma.place),
            ("描く人物（右から左の順）", "、".join(names.get(c, c) for c in koma.characters)),
            ("コマに描くもの", koma.action),
            ("このコマの台詞（表情の参考。文字は描かない）",
             " ／ ".join(render_line(l, names) for l in koma_lines(koma, script)) if speech else "")]
    return "\n".join(f"- {k}：{v}" for k, v in rows if v)


def koma_prompt(p: Project, koma: Koma, script: Script, template: str, width: int, height: int) -> str:
    """コマの絵を作らせる文面。描く人物の見た目と、このコマに描くものだけを入れる。

    台詞は入れない。表情と姿勢はネームの `action` に書いてある。台詞を入れると、絵の中に文字を
    描かれやすく、言い回しを直しただけで絵が古くなる。
    """
    people = "\n\n".join(render_look(c) for i, c in p.characters().items() if i in koma.characters)
    body = join(tag("絵柄の仕様", p.look()), tag("人物", people),
                tag("コマ", render_koma(p, koma, script, speech=False)))
    return join(body, template.replace("{{width}}", str(width)).replace("{{height}}", str(height)))


def figure_context(p: Project, koma: Koma, script: Script, width: int, height: int, previous: str = "") -> str:
    """図解のコマの部品を書かせるための資料。コマに描くものと、そこに載る行、コマの形だけを渡す。"""
    names = _names(p)
    rows = [("コマ", koma.id), ("コマの形", f"横 {width} × 縦 {height}（px）。横は縦の {width / height:.2f} 倍"),
            ("コマに描くもの", koma.action),
            ("このコマに載る行（吹き出しや枠で別に載る。図の中には書かない）",
             " ／ ".join(render_line(l, names) for l in koma_lines(koma, script)))]
    return join(tag("コマ", "\n".join(f"- {k}：{v}" for k, v in rows if v)), tag("前の図と、その指摘", previous))


def sheet_prompt(p: Project, c: Character, template: str) -> str:
    return join(tag("絵柄の仕様", p.look()), tag("人物", render_look(c)), template)


def visual_context(p: Project, koma: Koma, script: Script, sheets: list[str]) -> str:
    if koma.figure:  # 図解のコマは、人物も絵柄も関わらない
        return join(tag("コマ", render_koma(p, koma, script)), tag("画像の並び", "- 画像1：このコマの図"))
    people = "\n\n".join(render_character(c) for i, c in p.characters().items() if i in koma.characters)
    refs = "\n".join(f"- 画像{i}：{name} のキャラクター表" for i, name in enumerate(sheets, 2))
    return join(tag("絵柄の仕様", p.look()), tag("人物", people), tag("コマ", render_koma(p, koma, script)),
                tag("画像の並び", "- 画像1：このコマの絵\n" + refs))
