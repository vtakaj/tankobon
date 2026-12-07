from __future__ import annotations

import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
import yaml
from conftest import CH2_ONLY, fake_backend, make_epub, make_script

from tankobon import context as ctx
from tankobon import layout
from tankobon.checks import check_bible, check_name, check_script, errors
from tankobon.epub import EpubError, read_epub
from tankobon.llm.base import strict_schema
from tankobon.models import BibleProposal, Critique, Figure, Issue, Koma, Line, Name, Page, Row, Script, Shape
from tankobon.pipeline import Harness
from tankobon.project import HarnessError, PageCfg, Project


def msgs(problems, level="エラー") -> str:
    return "\n".join(str(p) for p in problems if p.level == level)


# ---------- 取込 ----------

def test_ingest_splits_chapters_and_numbers_paragraphs(harness):
    p = harness.project
    index = p.index()
    assert (index.title, index.author) == ("岬の灯台", "試験 太郎")
    assert [c.id for c in index.chapters] == ["C001", "C002", "C003"]  # 目次（nav）は章にしない
    assert index.chapters[0].title == "第一章　灯台"
    paras = p.paragraphs(["C001"])
    assert paras["C001-P001"] == "岬の灯台は、十年前に灯を落とした。"  # ルビの読みと字下げは入れない
    assert paras["C001-P004"] == "澪は錆びた扉を押した。"  # <br> は段落の切れ目にする


def test_drm_epub_is_refused(tmp_path):
    enc = ('<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
           '<EncryptedData xmlns="http://www.w3.org/2001/04/xmlenc#">'
           '<EncryptionMethod Algorithm="http://www.w3.org/2001/04/xmlenc#aes128-cbc"/></EncryptedData></encryption>')
    with pytest.raises(EpubError, match="DRM"):
        read_epub(make_epub(tmp_path / "drm.epub", {"META-INF/encryption.xml": enc}))


def test_font_obfuscation_is_not_drm(tmp_path):
    enc = ('<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
           '<EncryptedData xmlns="http://www.w3.org/2001/04/xmlenc#">'
           '<EncryptionMethod Algorithm="http://www.idpf.org/2008/embedding"/></EncryptedData></encryption>')
    assert read_epub(make_epub(tmp_path / "font.epub", {"META-INF/encryption.xml": enc})).chapters


def test_editing_source_after_ingest_blocks_everything(harness):
    harness.approve("plan")
    ch = harness.project.chapters_dir / "C001.md"
    ch.write_text(ch.read_text(encoding="utf-8").replace("十年前", "百年前"), encoding="utf-8")
    with pytest.raises(HarnessError, match="原作のテキストが取込のあとに書き換えられている"):
        harness.bible()


# ---------- ゲート ----------

def test_plan_without_rights_cannot_be_approved(harness):
    harness.project.plan_path.write_text('title: "x"\npolicy: "y"\n', encoding="utf-8")
    with pytest.raises(HarnessError, match="rights.basis"):
        harness.approve("plan")


def test_plan_needs_even_pages_and_a_decided_look(harness):
    p = harness.project
    p.plan_path.write_text('title: "x"\npolicy: "y"\nrights:\n  basis: "自作"\nepisode_pages: 15\n', encoding="utf-8")
    with pytest.raises(HarnessError, match="偶数"):
        harness.approve("plan")
    p.plan_path.write_text('title: "x"\npolicy: "y"\nrights:\n  basis: "自作"\n', encoding="utf-8")
    p.look_path.write_text("TODO\n", encoding="utf-8")
    with pytest.raises(HarnessError, match="TODO"):
        harness.approve("plan")


def test_each_stage_needs_the_one_before(harness):
    h = harness
    with pytest.raises(HarnessError, match="企画が承認されていない"):
        h.bible()
    h.approve("plan")
    h.bible()
    with pytest.raises(HarnessError, match="設定とシリーズ構成が承認されていない"):
        h.make_script(1)
    h.approve("bible")
    with pytest.raises(HarnessError, match="キャラクター表がないか、古い人物がいる: mio、rojin"):
        h.approve("sheets")
    assert h.sheets() == ["mio", "rojin"]
    h.make_script(1)
    with pytest.raises(HarnessError, match="脚本が承認されていない"):
        h.make_name(1)
    h.approve("script:1")
    h.make_name(1)
    h.approve("name:1")
    with pytest.raises(HarnessError, match="キャラクター表が承認されていない"):
        h.draw("E01-P01-K1")


def test_editing_after_approval_invalidates_it(named):
    p = named.project
    path = p.script_path(1)
    path.write_text(path.read_text(encoding="utf-8") + "\n# 書き換えた\n", encoding="utf-8")
    assert p.approval_state("script:1") == "変更あり"
    with pytest.raises(HarnessError, match="脚本が承認のあとに書き換えられている"):
        named.draw("E01-P01-K1")


# ---------- 設定と脚本の機械検査 ----------

def test_bible_must_place_or_omit_every_chapter(harness):
    harness.approve("plan")
    harness.bible()
    p = harness.project
    assert not errors(check_bible(p))
    series = p.series()
    series.omitted = []
    p.save_yaml(p.bible_dir / "series.yaml", series)
    assert "章 C003 がどの話にも入っておらず" in msgs(check_bible(p))
    with pytest.raises(HarnessError, match="C003"):
        harness.approve("bible")


def split_series(harness):
    """第一章を段落で2つに分け、後半と第二章を第2話にする。"""
    harness.approve("plan")
    harness.bible()
    p = harness.project
    series = p.series()
    one, two = series.episodes
    one.end, two.chapters, two.start = "C001-P002", ["C001", "C002"], "C001-P003"
    p.save_yaml(p.bible_dir / "series.yaml", series)
    return p, series


def test_a_chapter_can_be_split_between_episodes(harness):
    p, series = split_series(harness)
    assert not errors(check_bible(p))
    one, two = series.episodes
    assert list(p.episode_paragraphs(one)) == ["C001-P001", "C001-P002"]
    assert list(p.episode_paragraphs(two))[:3] == ["C001-P003", "C001-P004", "C002-P001"]
    # 脚本の担当には、その話の範囲の段落だけを渡す
    first, second = ctx.script_context(p, 1), ctx.script_context(p, 2)
    assert "まだ登れるの？" in first and "階段は生きてる" not in first
    assert "階段は生きてる" in second and "まだ登れるの？" not in second and CH2_ONLY in second
    assert "C001（章の頭 から C001-P002 まで）" in first


def test_split_must_not_leave_gaps_or_overlaps(harness):
    p, series = split_series(harness)
    series.episodes[1].start = "C001-P004"
    p.save_yaml(p.bible_dir / "series.yaml", series)
    assert "章 C001 の段落 C001-P003〜C001-P003 が、どの話にも入っていない" in msgs(check_bible(p))
    series.episodes[1].start = "C001-P002"
    p.save_yaml(p.bible_dir / "series.yaml", series)
    assert "章 C001 の段落 C001-P002〜C001-P002 が、前の話と重なっている" in msgs(check_bible(p))
    series.episodes[1].start = "C002-P001"   # 最初の章（C001）の段落ではない
    p.save_yaml(p.bible_dir / "series.yaml", series)
    assert "start の段落 C002-P001 が、最初の章（C001）にない" in msgs(check_bible(p))


def test_script_line_from_the_other_half_is_out_of_range(harness):
    p, _ = split_series(harness)
    harness.approve("bible")
    script = make_script(1)
    script.episode = 1
    for i, l in enumerate(script.scenes[0].lines, 1):
        l.id = f"E01-L{i:03d}"
    script.scenes[0].id = "E01-S01"
    assert "E01-L003: 出どころの段落 C001-P003 がこの話の範囲の外" in msgs(check_script(p, script))


def test_too_much_source_for_one_episode_is_warned(harness):
    p = harness.project
    harness.approve("plan")
    harness.bible()
    plan = p.plan_path.read_text(encoding="utf-8") + "source_chars_per_page: 5\n"   # 2 ページ × 5 字 = 10 字
    p.plan_path.write_text(plan, encoding="utf-8")
    assert "ページに収まらない。段落で区切って、話を分ける" in msgs(check_bible(p), "警告")


def test_ids_are_assigned_by_harness(named):
    p = named.project
    script, name = p.script(1), p.name(1)
    assert script.scenes[0].id == "E01-S01"
    assert [l.id for l in script.lines()] == ["E01-L001", "E01-L002", "E01-L003", "E01-L004"]
    assert [page.num for page in name.pages] == [1, 2]
    assert [k.id for k in name.komas()] == ["E01-P01-K1", "E01-P01-K2", "E01-P01-K3",
                                            "E01-P02-K1", "E01-P02-K2", "E01-P02-K3"]


def test_script_is_checked_against_the_source(named):
    p = named.project
    script = p.script(1)
    lines = script.scenes[0].lines
    lines[1].text = "まだ登れるかな？"                  # 原作どおりと言いながら違う
    lines[2].source = "C002-P002"                      # 第2話の範囲の段落
    lines[3].who, lines[3].kind = "nobody", "セリフ"
    text = msgs(check_script(p, script))
    assert "E01-L002: 原作どおり（verbatim）としているが、段落 C001-P002 に同じ文がない" in text
    assert "E01-L003: 出どころの段落 C002-P002 がこの話の範囲の外" in text
    assert "E01-L004: 話し手 nobody が設定にない" in text


def test_verbatim_ignores_a_trailing_period(named):
    """原作の「まだ登れるの？」と澪は…… のような台詞に、脚本が句点を付けても、原作どおりとみなす。"""
    p = named.project
    script = p.script(1)
    line = script.scenes[0].lines[2]          # 「階段は生きてる」と老人は答えた。
    line.text = "階段は生きてる。"
    assert "E01-L003" not in msgs(check_script(p, script))
    line.text = "階段は死んでる。"
    assert "E01-L003: 原作どおり" in msgs(check_script(p, script))


def test_long_lines_and_pasted_narration_are_flagged(named):
    p = named.project
    script = p.script(1)
    lines = script.scenes[0].lines
    lines[1].text, lines[1].verbatim = "あ" * 31, False
    lines[0].kind = "ナレーション"  # 地の文を、そのまま語りの枠に入れた
    lines[2].kind = "モノローグ"
    problems = check_script(p, script)
    assert "E01-L002: 31 字ある。吹き出し1つは 30 字まで" in msgs(problems)
    assert "がナレーションとモノローグ" in msgs(problems, "警告")


# ---------- 紙面の計算 ----------

def test_komas_run_right_to_left_and_gutters_show_the_order():
    cfg = PageCfg()
    k = lambda **kw: Koma(scene="s", action="a", **kw)
    page = Page(num=1, rows=[Row(height=2, komas=[k()]), Row(height=1, komas=[k(width=2), k(width=1)])])
    top, right, left = layout.koma_rects(page, cfg)
    assert (top.x, top.y, top.w) == (90, 90, 1420)
    assert right.x > left.x                                  # 段の中の1つ目のコマが右
    assert right.w == pytest.approx(left.w * 2)
    assert left.x == pytest.approx(90) and right.x + right.w == pytest.approx(1600 - 90)
    assert right.x - (left.x + left.w) == pytest.approx(30)  # 左右のコマの間は狭い
    assert right.y - (top.y + top.h) == pytest.approx(56)    # 段の間は広い
    assert top.h == pytest.approx(right.h * 2)


def test_balloons_move_off_the_busy_side_of_the_art():
    from PIL import Image, ImageDraw
    cfg = PageCfg()
    rect = layout.Rect(100, 100, 1200, 600)
    lines = [Line(kind="セリフ", who="a", text="まだ登れるの？"), Line(kind="セリフ", who="b", text="階段は生きてる")]
    base = layout.place_balloons(rect, lines, cfg)
    assert base[0].x > base[1].x and base[0].x + base[0].w > rect.x + rect.w * 0.9   # 何もなければ右上から

    art = Image.new("RGB", (1200, 600), "white")                # 右半分に人物（黒い髪と線）、左半分は白い壁
    d = ImageDraw.Draw(art)
    d.ellipse((750, 20, 1150, 420), fill="black")
    for x in range(700, 1200, 12):
        d.line((x, 0, x, 600), fill="black")
    moved = layout.settle_balloons(rect, base, art, cfg)
    assert all(b.x + b.w < rect.x + 700 for b in moved)          # 白い壁のほうへ寄る
    assert moved[0].x > moved[1].x                                # 並び（右が先）は変えない
    assert all(rect.x <= b.x and b.x + b.w <= rect.x + rect.w and rect.y <= b.y and b.y + b.h <= rect.y + rect.h
               for b in moved)

    blank = Image.new("RGB", (1200, 600), "white")
    still = layout.settle_balloons(rect, base, blank, cfg)
    assert [(round(b.x), round(b.y)) for b in still] == [(round(b.x), round(b.y)) for b in base]   # 空いていれば動かさない


def test_colored_art_is_made_monochrome_on_the_page():
    from PIL import Image
    cfg = PageCfg()
    page = Page(num=1, rows=[Row(height=1, komas=[Koma(id="E01-P01-K1", scene="s", action="a")])])
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        art = Path(tmp) / "art.png"
        Image.new("RGB", (400, 600), (20, 30, 160)).save(art)   # 紺色で返ってきた絵
        r, g, b = layout.render_page(page, {"E01-P01-K1": art}, {}, cfg).getpixel((800, 1200))
    assert r == g == b


def test_columns_keep_punctuation_off_the_head():
    assert layout.columns("まだ登れるの？", 8) == ["まだ登れるの？"]
    assert layout.columns("これは、あなたのお母さんのだ", 8) == ["これは、あなたの", "お母さんのだ"]
    assert layout.columns("あいうえおかきく。けこ", 8) == ["あいうえおかきく。", "けこ"]


# ---------- ネームの機械検査 ----------

def edit_name(named, fn) -> str:
    p = named.project
    name = p.name(1)
    fn(name)
    return msgs(check_name(p, p.script(1), name))


def test_good_name_passes(named):
    p = named.project
    assert not errors(check_name(p, p.script(1), p.name(1)))


def test_name_must_carry_every_line_once_in_order(named):
    def drop(name):
        name.pages[0].rows[1].komas[1].lines = []
    assert "行 E01-L003（階段は生きてる）がどのコマにも載っていない" in edit_name(named, drop)

    def swap(name):
        a, b = name.pages[0].rows[1].komas
        a.lines, b.lines = b.lines, a.lines
    assert "E01-P01-K3: 行 E01-L002 の順が脚本と入れ替わっている" in edit_name(named, swap)


def test_page_count_and_koma_count_are_limited(named):
    def one_more(name):
        name.pages.append(name.pages[1].model_copy(deep=True))
        name.pages[2].num = 3
    text = edit_name(named, one_more)
    assert "3 ページで、目安（2〜2 ページ）から外れている" in text
    assert "ページ数は偶数にする" in text

    def crowd(name):
        row = name.pages[1].rows[1]
        row.komas = [row.komas[0].model_copy(deep=True) for _ in range(4)]
        name.pages[1].rows += [row.model_copy(deep=True) for _ in range(4)]
    text = edit_name(named, crowd)
    assert "2ページ: コマが 21 個ある。1ページは 8 コマまで" in text
    assert "2ページ: 段が 6 段ある。4 段まで" in text and "1段にコマが 4 個ある。3 個まで" in text


def test_hiki_and_uke_must_sit_at_the_page_turn(named):
    def move(name):
        name.pages[0].rows[1].komas[1].beat = ""
        name.pages[0].rows[1].komas[0].beat = "引き"   # 左ページの最後のコマではない
        name.pages[1].rows[0].komas[0].beat = ""
        name.pages[1].rows[1].komas[1].beat = "受け"   # 右ページの最初のコマではなく、いちばん大きくもない
    text = edit_name(named, move)
    assert "E01-P01-K2: 「引き」は、左ページ（奇数ページ）の最後のコマに置く" in text
    assert "E01-P02-K3: 「受け」は、右ページ（偶数ページ）の最初のコマに置く" in text
    assert "E01-P02-K3: 「受け」なのに、このページでいちばん大きいコマではない" in text


def test_missing_hiki_and_equal_komas_are_warned(named):
    p = named.project
    name = p.name(1)
    name.pages += [x.model_copy(deep=True) for x in name.pages]
    for i, page in enumerate(name.pages, 1):
        page.num = i
        for k in page.komas():
            k.beat, k.lines = "", []
    name.pages[3].rows = [Row(height=1, komas=[Koma(scene="E01-S01", action="a"), Koma(scene="E01-S01", action="b")])
                          for _ in range(2)]
    text = msgs(check_name(p, p.script(1), name), "警告")
    assert "「引き」が 0 か所（めくりは 1 回）" in text
    assert "4ページ: コマがすべて同じ大きさ" in text


def test_balloons_must_fit_the_koma_and_speakers_stand_in_reading_order(named):
    p = named.project

    def squeeze(name):
        a, b = name.pages[0].rows[1].komas
        a.lines, b.lines = ["E01-L002", "E01-L003"], []
        a.characters = ["rojin", "mio"]   # 先に話す澪が左にいる
    assert "話す順と立ち位置が逆" in msgs(check_name(p, p.script(1), (lambda n: (squeeze(n), n)[1])(p.name(1))), "警告")

    p.config.page.font_size = 150  # 文字が大きすぎて、吹き出しがコマに入らない
    assert "E01-P01-K2: 吹き出しがコマに収まらない" in msgs(check_name(p, p.script(1), p.name(1)))
    p.config.page.font_size, p.config.name.max_balloon_area = 34, 0.05
    assert "（5% まで）。絵が見えなくなる" in msgs(check_name(p, p.script(1), p.name(1)))


# ---------- 渡す情報 ----------

def test_scriptwriter_sees_only_this_episodes_chapters(named):
    p = named.project
    assert CH2_ONLY not in ctx.script_context(p, 1)
    assert CH2_ONLY in ctx.script_context(p, 2)
    sent = [c for c in named.backend.calls if c["role"] == "scriptwriter"]
    assert sent and all(CH2_ONLY not in c["user"] for c in sent)


def test_namer_and_editor_do_not_see_the_source(named):
    for role in ("namer", "critic_editor"):
        sent = [c for c in named.backend.calls if c["role"] == role]
        assert sent and all("十年前に灯を落とした" not in c["user"] for c in sent), role
    editor = [c for c in named.backend.calls if c["role"] == "critic_editor"][0]
    assert "肩までの黒髪" not in editor["user"]  # 編集者役は、脚本だけを読む
    fidelity = [c for c in named.backend.calls if c["role"] == "critic_fidelity"][0]
    assert "十年前に灯を落とした" in fidelity["user"] and "肩までの黒髪" not in fidelity["user"]


def test_sheet_goes_stale_when_the_character_or_the_backend_changes(named):
    h, p = named, named.project
    assert h.sheets() == []  # どれも新しい
    mio = p.characters()["mio"]
    mio.looks = ["短い黒髪"]
    p.save_yaml(p.bible_dir / "characters" / "mio.yaml", mio)
    assert not h.sheet_is_current("mio") and h.sheet_is_current("rojin")
    h.approve("bible")
    assert h.sheets() == ["mio"]  # 変わった人物の表だけを作り直す
    cfg = p.root / "tankobon.yaml"  # 仮の絵で作った表を、本番の絵の参照に使わせない
    cfg.write_text(cfg.read_text(encoding="utf-8").replace("backend: slate", 'backend: command\n  command: "x {out}"'), encoding="utf-8")
    assert not Harness(Project(p.root), backend=fake_backend()).sheet_is_current("rojin")


def test_koma_prompt_has_only_people_in_the_koma(named):
    koma, rect, script = named._koma("E01-P01-K2")  # 澪だけを描くコマ
    prompt, refs, w, h = named._draw_inputs(koma, rect, script)
    assert "紺のコート" in prompt and "白いひげ" not in prompt and "細い線の白黒" in prompt
    assert [r.parent.name for r in refs] == ["mio"]
    assert (w, h) == (int(rect.w), int(rect.h)) and f"{w}×{h}" in prompt


def test_koma_prompt_has_only_what_can_be_seen(named):
    koma, rect, script = named._koma("E01-P01-K2")
    prompt = named._draw_inputs(koma, rect, script)[0]
    assert "澪が塔を見上げる" in prompt and "肩までの黒髪" in prompt
    script.scenes[0].time = "夕方"  # 場面の時は絵に見える。場所の説明だけでは、昼か夜かが決まらない
    assert "夕方" in named._draw_inputs(koma, rect, script)[0]
    assert "くだけた口調" not in prompt and "まだ登れるの" not in prompt and "mio" not in prompt


# ---------- 脚本の批評 ----------

def test_critic_blocker_stops_script_approval(harness):
    h = harness
    h.approve("plan"); h.bible(); h.approve("bible")
    h.backend.queue("critic_editor", Critique(
        issues=[Issue(severity="重大", where="E01-L003", problem="老人が誰なのか、脚本だけでは分からない")], summary="伝わらない"))
    r = h.make_script(1)
    assert r["blockers"] == ["[編集者の読み] 老人が誰なのか、脚本だけでは分からない"]
    with pytest.raises(HarnessError, match="批評の重大な指摘"):
        h.approve("script:1")
    with pytest.raises(HarnessError, match="--reason"):
        h.approve("script:1", force=True)
    h.approve("script:1", force=True, reason="次のコマの絵で分かる")
    rec = yaml.safe_load((h.project.meta / "approvals.yaml").read_text(encoding="utf-8"))["script:1"]
    assert rec["forced"] and rec["reason"] == "次のコマの絵で分かる"


# ---------- 作画 ----------

def test_draw_makes_art_in_the_koma_shape_and_records_it(named):
    r = named.draw("E01-P01-K2")
    d = named.project.take_dir("E01-P01-K2", 1)
    assert r["take"] == 1 and not r["blockers"]
    assert (d / "art.png").exists() and (d / "prompt.md").exists()
    assert "仮の絵（slate）なので省いた" in (d / "review.md").read_text(encoding="utf-8")
    with pytest.raises(HarnessError, match="今のネームで描いたテイクがある"):
        named.draw("E01-P01-K2")


def test_take_limit_and_budget_are_enforced(named):
    p = named.project
    p.config.budget.max_takes_per_koma = 2
    named.draw("E01-P01-K1")
    named.draw("E01-P01-K1", redo=True)
    with pytest.raises(HarnessError, match="上限（2 回）"):
        named.draw("E01-P01-K1", redo=True)
    p.config.image.unit_cost, p.config.budget.max_cost = 5.0, 8.0
    named.draw("E01-P01-K2")
    assert p.ledger().spent == 5.0
    with pytest.raises(HarnessError, match="予算を超える"):
        named.draw("E01-P01-K3")


def _figure_koma(h) -> None:
    """1ページ目の最初のコマ（人物のいないコマ）を、図解のコマにする。"""
    p = h.project
    name = p.name(1)
    name.pages[0].rows[0].komas[0].figure = True
    p.save_yaml(p.name_path(1), name)
    h.approve("name:1")


def test_figure_koma_is_drawn_by_the_harness_without_the_image_backend(named):
    from PIL import Image
    p, fake = named.project, named.backend
    _figure_koma(named)
    p.config.image.unit_cost = 5.0
    fake.queue("figure", Figure(shapes=[Shape(kind="線", points=[10, 50, 90, 50], weight="太"),
                                        Shape(kind="文字", points=[50, 30], text="10m")], note="糸"))
    fake.queue("critic_visual", Critique(issues=[Issue(severity="重大", problem="糸が浮いている")]))
    r = named.draw("E01-P01-K1")
    d = p.take_dir("E01-P01-K1", 1)
    _, rect = named.komas(1)[0]
    with Image.open(d / "art.png") as img:
        assert img.size == (int(rect.w), int(rect.h))  # コマの形にぴったり描く
        assert img.convert("L").getextrema() == (0, 255)  # 白い地に黒い線
    assert (d / "figure.yaml").exists() and not (d / "prompt.md").exists()
    assert r["cost"] == 0 and p.ledger().spent == 0  # 絵の生成を使わないので、金はかからない
    assert r["blockers"] == ["[図] 糸が浮いている"]
    named.draw("E01-P01-K1", redo=True)  # 描き直しでは、前の図と指摘を渡す
    user = [c for c in fake.calls if c["role"] == "figure"][-1]["user"]
    assert "糸が浮いている" in user and "10m" in user


def test_figure_written_by_a_person_is_used_as_is(named):
    p, fake = named.project, named.backend
    _figure_koma(named)
    koma, rect = named.komas(1)[0]
    before = named.card_hash(koma, rect, p.script(1))
    p.config.image.model = "another"  # 絵の生成を替えても、図は古くならない
    assert named.card_hash(koma, rect, p.script(1)) == before
    own = p.root / "figures" / "E01-P01-K1.yaml"
    own.parent.mkdir()
    own.write_text("shapes:\n- kind: 波\n  points: [10, 50, 90, 50]\n  waves: 4\n  amp: 10\n", encoding="utf-8")
    assert named.card_hash(koma, rect, p.script(1)) != before  # 人が図を書いたら、描き直す
    named.draw("E01-P01-K1")
    assert not [c for c in fake.calls if c["role"] == "figure"]  # モデルには書かせない
    assert "波" in (p.take_dir("E01-P01-K1", 1) / "figure.yaml").read_text(encoding="utf-8")
    own.write_text("shapes:\n- kind: 円\n  points: [10, 50]\n", encoding="utf-8")
    with pytest.raises(HarnessError, match="図として読めない"):
        named.draw("E01-P01-K1")


def test_figure_koma_cannot_have_people(named):
    p = named.project
    name = p.name(1)
    name.pages[0].rows[1].komas[0].figure = True
    assert "図解のコマ（figure）に人物は描けない" in msgs(check_name(p, p.script(1), name))


def test_wrong_shape_blocks_accept(named):
    from PIL import Image

    class Wide:
        name = "wide"

        def image(self, *, prompt, refs, out, width, height):  # 頼んだ形を無視して、横長で返す
            out.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (1024, 256), "gray").save(out)

    named._image = Wide()
    r = named.draw("E01-P01-K1")
    assert "絵の縦横比がコマと違う" in r["blockers"][0]
    with pytest.raises(HarnessError, match="重大な指摘が残っている"):
        named.accept("E01-P01-K1")
    with pytest.raises(HarnessError, match="--reason"):
        named.accept("E01-P01-K1", force=True)
    named.accept("E01-P01-K1", force=True, reason="端が切れてもよい絵")
    assert named.project.ledger().adopted["E01-P01-K1"].forced


def test_visual_critic_gets_art_and_sheets(named):
    named.project.config.image.backend = "command"  # 本番の絵のつもりにする（描くのは slate のまま）
    named.approve("name:1")
    named.backend.queue("critic_visual", Critique(
        issues=[Issue(severity="重大", problem="吹き出しが絵に描かれている")], summary="文字が入っている"))
    r = named.draw("E01-P01-K2")
    assert r["blockers"] == ["[絵] 吹き出しが絵に描かれている"]
    call = [c for c in named.backend.calls if c["role"] == "critic_visual"][0]
    assert [i.rsplit("/", 1)[-1] for i in call["images"]] == ["art.png", "sheet.png"]


def test_editing_one_koma_invalidates_only_that_koma(named):
    p = named.project
    for k in ("E01-P01-K1", "E01-P01-K2"):
        named.draw(k)
        named.accept(k)
    name = p.name(1)
    name.pages[0].rows[0].komas[0].action = "夕暮れの岬に立つ灯台"
    p.save_yaml(p.name_path(1), name)
    named.approve("name:1")
    script = p.script(1)
    (k1, r1), (k2, r2) = named.komas(1)[:2]
    assert not named.is_accepted(k1, r1, script)   # 直したコマは描き直し
    assert named.is_accepted(k2, r2, script)       # 直していないコマはそのまま
    assert named.next_action()[:2] == ("draw", "E01-P01-K1")


# ---------- 通し ----------

def test_full_flow_to_fixed_layout_epub(named, capsys):
    from PIL import Image

    from tankobon.cli import main
    h, p = named, named.project
    with pytest.raises(HarnessError, match="まだ採用されていないコマ"):
        h.bind(1)
    for k, _ in h.komas(1):
        h.draw(k.id)
        h.accept(k.id)
    assert h.next_action()[:2] == ("bind", "1")
    with pytest.raises(HarnessError, match="ページに組まれていない"):
        h.approve("episode:1")
    assert h.bind(1)["pages"] == 2
    with Image.open(p.page_path(1, 1)) as img:
        assert img.size == (1600, 2400)
        assert img.getpixel((10, 10)) == (255, 255, 255)      # 余白は白
        assert img.getpixel((800, 92)) == (0, 0, 0)           # コマの枠線
    assert h.next_action()[:2] == ("human", "approve episode:1")
    h.approve("episode:1")
    assert h.next_action()[:2] == ("script", "2")
    h.make_script(2); h.approve("script:2"); h.make_name(2); h.approve("name:2")
    for k, _ in h.komas(2):
        h.draw(k.id)
        h.accept(k.id)
    h.bind(2)

    r = h.export()                      # 第2話はまだ承認していないので、第1話だけが入る
    assert (r["episodes"], r["pages"], r["auto_cover"]) == ([1], 2, True)
    h.approve("episode:2")
    assert h.next_action()[0] == "done"
    r = h.export()
    assert (r["episodes"], r["pages"]) == ([1, 2], 4) and r["path"].name == "岬の灯台.epub"

    with zipfile.ZipFile(r["path"]) as z:
        first = z.infolist()[0]
        assert first.filename == "mimetype" and first.compress_type == zipfile.ZIP_STORED
        assert z.read("mimetype") == b"application/epub+zip"
        opf = ET.fromstring(z.read("OEBPS/content.opf"))
        ns = {"o": "http://www.idpf.org/2007/opf", "dc": "http://purl.org/dc/elements/1.1/"}
        metas = {m.get("property"): m.text for m in opf.findall("o:metadata/o:meta", ns)}
        assert metas["rendition:layout"] == "pre-paginated" and "dcterms:modified" in metas
        assert opf.find("o:metadata/dc:title", ns).text == "岬の灯台"
        spine = opf.find("o:spine", ns)
        assert spine.get("page-progression-direction") == "rtl"
        assert [i.get("properties") for i in spine] == [
            "rendition:page-spread-center", "page-spread-left", "page-spread-right", "page-spread-left", "page-spread-right"]
        hrefs = {i.get("href") for i in opf.findall("o:manifest/o:item", ns)}
        assert hrefs == set(n.removeprefix("OEBPS/") for n in z.namelist() if n.startswith("OEBPS/")) - {"content.opf"}
        page1 = z.read("OEBPS/text/p0001.xhtml").decode()
        ET.fromstring(page1)  # XML として正しい
        assert 'content="width=1600, height=2400"' in page1
        assert "澪（mio）「まだ登れるの？」" in page1  # ページの文字が、絵の代替テキストに入る
        nav = z.read("OEBPS/nav.xhtml").decode()
        assert 'href="text/p0001.xhtml">第1話 灯台<' in nav and 'href="text/p0003.xhtml">第2話 手紙<' in nav
        with Image.open(z.open("OEBPS/image/p0001.jpg")) as img:
            assert img.format == "JPEG" and img.size == (1600, 2400)

    main(["--project", str(p.root), "status"])
    assert "第1話「灯台」: 完成" in capsys.readouterr().out


def test_changing_a_line_makes_the_bound_pages_stale(named):
    h, p = named, named.project
    for k, _ in h.komas(1):
        h.draw(k.id)
        h.accept(k.id)
    h.bind(1)
    assert h.bind_is_current(1)
    script = p.script(1)
    script.scenes[0].lines[2].text, script.scenes[0].lines[2].verbatim = "階段は、まだ生きてる", False
    p.save_yaml(p.script_path(1), script)
    h.approve("script:1"); h.approve("name:1")
    assert not h.bind_is_current(1)
    assert h.next_action()[:2] == ("bind", "1")  # 台詞は絵の文面に入らない。描き直さず、組み直すだけで済む


def test_approved_episode_is_not_done_once_its_art_goes_stale(named):
    h, p = named, named.project
    for k, _ in h.komas(1):
        h.draw(k.id)
        h.accept(k.id)
    h.bind(1)
    h.approve("episode:1")
    assert h.episode_is_done(1)
    cfg = p.root / "tankobon.yaml"  # 絵の作り方を変えると、全コマが描き直しになる
    cfg.write_text(cfg.read_text(encoding="utf-8").replace("backend: slate", 'backend: command\n  command: "x {out}"'), encoding="utf-8")
    h2 = Harness(Project(p.root), backend=fake_backend())
    assert not h2.episode_is_done(1) and h2.next_action()[0] == "sheets"


# ---------- モデルの出力の形 ----------

@pytest.mark.parametrize("model", [BibleProposal, Script, Name, Critique])
def test_output_schemas_are_strict(model):
    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node.get("additionalProperties") is False
                assert node["required"] == list(node["properties"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(strict_schema(model))
