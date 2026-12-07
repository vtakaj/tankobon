from __future__ import annotations

import shutil

import pytest
import yaml

from openanimator import context as ctx
from openanimator.checks import check_bible, check_board, check_script, errors
from openanimator.epub import EpubError, read_epub
from openanimator.llm.base import strict_schema
from openanimator.models import BibleProposal, Board, Critique, Issue, Script
from openanimator.project import HarnessError

from conftest import CH2_ONLY, make_epub

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg がない")


def msgs(problems) -> str:
    return "\n".join(str(p) for p in errors(problems))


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
    path = make_epub(tmp_path / "drm.epub", {"META-INF/encryption.xml": enc})
    with pytest.raises(EpubError, match="DRM"):
        read_epub(path)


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


def test_look_with_todo_cannot_be_approved(harness):
    harness.project.look_path.write_text("TODO\n", encoding="utf-8")
    with pytest.raises(HarnessError, match="TODO"):
        harness.approve("plan")


def test_bible_needs_approved_plan(harness):
    with pytest.raises(HarnessError, match="企画が承認されていない"):
        harness.bible()


def test_script_needs_approved_bible(harness):
    harness.approve("plan")
    harness.bible()
    with pytest.raises(HarnessError, match="設定とシリーズ構成が承認されていない"):
        harness.make_script(1)


def test_cast_needs_sheets_and_voices(harness):
    harness.approve("plan")
    harness.bible()
    harness.approve("bible")
    with pytest.raises(HarnessError, match="設定画がない"):
        harness.approve("cast")
    assert harness.cast() == ["mio", "rojin"]
    with pytest.raises(HarnessError, match="声が割り当てられていない: mio、rojin、narrator"):
        harness.approve("cast")


def test_editing_after_approval_invalidates_it(boarded):
    p = boarded.project
    path = p.script_path(1)
    path.write_text(path.read_text(encoding="utf-8") + "\n# 書き換えた\n", encoding="utf-8")
    assert p.approval_state("script:1") == "変更あり"
    with pytest.raises(HarnessError, match="脚本が承認のあとに書き換えられている"):
        boarded.shoot("E01-C001")


# ---------- 機械検査 ----------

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


def test_script_ids_are_assigned_by_harness(boarded):
    script = boarded.project.script(1)
    assert script.scenes[0].id == "E01-S01"
    assert [l.id for l in script.lines()] == ["E01-L001", "E01-L002", "E01-L003", "E01-L004"]


def test_script_verbatim_and_range_are_checked(boarded):
    p = boarded.project
    script = p.script(1)
    script.scenes[0].lines[1].text = "まだ登れるかな？"          # 原作どおりと言いながら違う
    script.scenes[0].lines[2].source = "C002-P002"              # 第2話の範囲の段落
    script.scenes[0].lines[3].who, script.scenes[0].lines[3].kind = "nobody", "セリフ"
    text = msgs(check_script(p, script))
    assert "E01-L002: 原作どおり（verbatim）としているが、段落 C001-P002 に同じ文がない" in text
    assert "E01-L003: 出どころの段落 C002-P002 がこの話の範囲の外" in text
    assert "E01-L004: 話し手 nobody が設定にない" in text


def test_board_must_carry_every_spoken_line_and_fit_the_voice(boarded):
    p = boarded.project
    script, board = p.script(1), p.board(1)
    assert not errors(check_board(p, script, board))
    board.cuts[2].lines = []
    board.cuts[1].seconds = 1.0
    board.cuts[0].characters = ["ghost"]
    text = msgs(check_board(p, script, board))
    assert "行 E01-L003（階段は生きてる）がどのカットにも乗っていない" in text
    assert "E01-C002: 声が尺に収まらない見込み" in text
    assert "E01-C001: 人物 ghost が、シーン E01-S01 の場にいる人物に入っていない" in text


def test_board_total_length_is_checked(boarded):
    p = boarded.project
    board = p.board(1)
    for c in board.cuts:
        c.seconds = 8
    assert "尺の合計が 24 秒で、目安（7〜13 秒）から外れている" in msgs(check_board(p, p.script(1), board))


# ---------- 渡す情報 ----------

def test_scriptwriter_sees_only_this_episodes_chapters(boarded):
    p = boarded.project
    assert CH2_ONLY not in ctx.script_context(p, 1)
    assert CH2_ONLY in ctx.script_context(p, 2)
    sent = [c for c in boarded.backend.calls if c["role"] == "scriptwriter"]
    assert sent and all(CH2_ONLY not in c["user"] for c in sent)


def test_director_does_not_see_the_source(boarded):
    sent = [c for c in boarded.backend.calls if c["role"] == "director"]
    assert sent and all("十年前に灯を落とした" not in c["user"] for c in sent)


def test_frame_prompt_has_only_people_in_the_cut(boarded):
    p = boarded.project
    cut = p.board(1).cuts[1]  # 澪だけが映る
    prompt = ctx.frame_prompt(p, cut, p.script(1), "描いて")
    assert "紺のコート" in prompt and "白いひげ" not in prompt
    assert "水彩ふう" in prompt


# ---------- 脚本の批評 ----------

def test_fidelity_blocker_stops_script_approval(harness):
    h = harness
    h.approve("plan"); h.bible(); h.approve("bible")
    h.backend.queue("critic_fidelity", Critique(
        issues=[Issue(severity="重大", where="E01-L003", problem="老人が原作にない約束をしている")], summary="食い違いあり"))
    r = h.make_script(1)
    assert r["blockers"] == ["[原作との照合] 老人が原作にない約束をしている"]
    with pytest.raises(HarnessError, match="原作との照合で重大な指摘"):
        h.approve("script:1")
    with pytest.raises(HarnessError, match="--reason"):
        h.approve("script:1", force=True)
    h.approve("script:1", force=True, reason="次の話で回収する")
    rec = yaml.safe_load((h.project.meta / "approvals.yaml").read_text(encoding="utf-8"))["script:1"]
    assert rec["forced"] and rec["reason"] == "次の話で回収する"


def test_fidelity_critic_does_not_see_the_bible(harness):
    h = harness
    h.approve("plan"); h.bible(); h.approve("bible")
    h.make_script(1)
    sent = [c for c in h.backend.calls if c["role"] == "critic_fidelity"]
    assert sent and "肩までの黒髪" not in sent[0]["user"] and "十年前に灯を落とした" in sent[0]["user"]


# ---------- 素材 ----------

def test_shoot_makes_frame_and_voices_and_records_them(boarded):
    r = boarded.shoot("E01-C002")
    d = boarded.project.take_dir("E01-C002", 1)
    assert r["take"] == 1 and not r["blockers"]
    assert (d / "frame.png").exists() and (d / "E01-L002.wav").exists() and (d / "prompt.md").exists()
    assert "仮の絵（slate）なので省いた" in (d / "review.md").read_text(encoding="utf-8")
    with pytest.raises(HarnessError, match="今の絵コンテで作ったテイクがある"):
        boarded.shoot("E01-C002")


def test_take_limit_and_budget_are_enforced(boarded):
    p = boarded.project
    p.config.budget.max_takes_per_cut = 2
    boarded.shoot("E01-C001")
    boarded.shoot("E01-C001", redo=True)
    with pytest.raises(HarnessError, match="上限（2 回）"):
        boarded.shoot("E01-C001", redo=True)
    p.config.image.unit_cost, p.config.budget.max_cost = 5.0, 8.0
    boarded.shoot("E01-C002")
    assert p.ledger().spent == 5.0
    with pytest.raises(HarnessError, match="予算を超える"):
        boarded.shoot("E01-C003")


def test_voice_longer_than_cut_blocks_accept(boarded):
    from openanimator.media.local import SilenceVoice
    boarded.media.voice = SilenceVoice(chars_per_sec=1.0)  # 実際の声が、見込みより遅かった
    r = boarded.shoot("E01-C002")
    assert "声が尺に収まらない" in r["blockers"][0]
    with pytest.raises(HarnessError, match="重大な指摘が残っている"):
        boarded.accept("E01-C002")
    with pytest.raises(HarnessError, match="--reason"):
        boarded.accept("E01-C002", force=True)
    boarded.accept("E01-C002", force=True, reason="V コンなので")
    assert boarded.project.ledger().adopted["E01-C002"].forced


def test_empty_voice_blocks_accept(boarded):
    import wave

    class Mute:
        name = "mute"

        def speak(self, *, text, voice, out):  # 失敗したのに、中身のないファイルを書いて正常に終わる
            out.parent.mkdir(parents=True, exist_ok=True)
            with wave.open(str(out), "wb") as w:
                w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000)

    boarded.media.voice = Mute()
    assert boarded.shoot("E01-C002")["blockers"] == ["声が空（長さ 0 秒）: E01-L002"]


def test_editing_one_cut_invalidates_only_that_cut(boarded):
    p = boarded.project
    for c in ("E01-C001", "E01-C002"):
        boarded.shoot(c)
        boarded.accept(c)
    board = p.board(1)
    board.cuts[0].action = "夕暮れの岬に立つ灯台"
    p.save_yaml(p.board_path(1), board)
    boarded.approve("board:1")
    script, board = p.script(1), p.board(1)
    assert not boarded.is_accepted(board.cuts[0], script)   # 直したカットは作り直し
    assert boarded.is_accepted(board.cuts[1], script)       # 直していないカットはそのまま
    assert boarded.next_action()[:2] == ("shoot", "E01-C001")


def test_visual_critic_gets_frame_and_sheets(boarded):
    boarded.project.config.image.backend = "command"  # 本番の絵のつもりにする（作るのは slate のまま）
    boarded.backend.queue("critic_visual", Critique(
        issues=[Issue(severity="重大", problem="髪の色が設定画と違う")], summary="別人に見える"))
    r = boarded.shoot("E01-C002")
    assert r["blockers"] == ["[絵] 髪の色が設定画と違う"]
    call = [c for c in boarded.backend.calls if c["role"] == "critic_visual"][0]
    assert [i.rsplit("/", 1)[-1] for i in call["images"]] == ["frame.png", "sheet.png"]


# ---------- 通し ----------

def test_next_action_walks_the_whole_pipeline(harness):
    h = harness
    assert h.next_action()[:2] == ("human", "approve plan")
    h.approve("plan")
    assert h.next_action()[0] == "bible"
    h.bible()
    assert h.next_action()[:2] == ("human", "approve bible")
    h.approve("bible")
    assert h.next_action()[0] == "cast"
    h.cast()
    assert h.next_action()[:2] == ("human", "approve cast")


@needs_ffmpeg
def test_full_flow_to_exported_video(boarded, capsys):
    from openanimator.cli import main
    from openanimator.edit import duration
    h, p = boarded, boarded.project
    with pytest.raises(HarnessError, match="まだ採用されていないカット"):
        h.edit(1)
    for c in p.board(1).cuts:
        h.shoot(c.id)
        h.accept(c.id)
    assert h.next_action()[:2] == ("edit", "1")
    with pytest.raises(HarnessError, match="今の採用テイクで編集されていない"):
        h.approve("episode:1")
    r = h.edit(1)
    assert abs(duration(r["path"]) - 9.0) < 0.3 and not r["extended"]
    srt = p.episode_path(1).with_suffix(".srt").read_text(encoding="utf-8")
    assert "00:00:03,300 --> " in srt and "まだ登れるの？" in srt  # 2カット目の頭から 0.3 秒後
    assert h.next_action()[:2] == ("human", "approve episode:1")
    h.approve("episode:1")
    assert h.next_action()[:2] == ("script", "2")
    h.make_script(2); h.approve("script:2"); h.make_board(2); h.approve("board:2")
    for c in p.board(2).cuts:
        h.shoot(c.id)
        h.accept(c.id)
    h.edit(2)
    h.approve("episode:2")
    assert h.next_action()[0] == "done"
    assert [x.name for x in h.export()] == ["岬の灯台_第1話.mp4", "岬の灯台_第1話.srt", "岬の灯台_第2話.mp4", "岬の灯台_第2話.srt"]
    main(["--project", str(p.root), "status"])
    assert "第1話「灯台」: 完成" in capsys.readouterr().out


# ---------- モデルの出力の形 ----------

@pytest.mark.parametrize("model", [BibleProposal, Script, Board, Critique])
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
