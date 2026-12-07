"""animator コマンド。"""
from __future__ import annotations

import argparse
import shutil
import sys
from importlib import resources
from pathlib import Path

from . import context as ctx
from .checks import check_bible, check_board, check_script, errors
from .llm import LLMError
from .media import MediaError
from .models import cut_key
from .pipeline import Harness
from .project import HarnessError, Project, find_root


def _harness(args) -> Harness:
    return Harness(Project(find_root(Path(args.project) if args.project else None)))


def _show(problems) -> None:
    for x in problems:
        print(f"  {x}")


def cmd_new(args) -> None:
    dest = Path(args.dir).resolve()
    if dest.exists() and any(dest.iterdir()):
        raise HarnessError(f"{dest} は空ではない。新しいフォルダを指定する")
    src = resources.files("openanimator") / "templates" / "project"
    with resources.as_file(src) as p:
        shutil.copytree(p, dest, dirs_exist_ok=True)
    print(f"{dest} を作った。")
    if args.epub:
        index = Harness(Project(dest)).ingest(Path(args.epub))
        print(f"「{index.title}」（{index.author}）を取り込んだ。{len(index.chapters)} 章。")
    print("次にすること：\n"
          "  1. plan.yaml を埋める（権利の根拠、脚色の方針、1話の尺）\n"
          "  2. look.md に絵柄を書く → `animator approve plan`\n"
          "  3. `animator status` で次の一手を確かめる")


def cmd_ingest(args) -> None:
    index = _harness(args).ingest(Path(args.epub) if args.epub else None, redo=args.redo)
    print(f"「{index.title}」（{index.author}）を取り込んだ。")
    for c in index.chapters:
        print(f"  {c.id} {c.title}（{c.paragraphs} 段落、{c.chars} 字）")


def cmd_status(args) -> None:
    h = _harness(args)
    p = h.project
    print(f"project: {p.root}")
    print(f"  原作: {'取込済み' if p.approval_state('source') == '承認済み' else '未取込または変更あり'}")
    for t, label in (("plan", "企画"), ("bible", "設定とシリーズ構成"), ("cast", "配役と設定画")):
        print(f"  {label}: {p.approval_state(t)}")
    if p.has_bible():
        ledger = p.ledger()
        for e in p.series().episodes:
            ep = e.num
            if ep in ledger.episodes_done:
                state = "完成"
            elif p.board_path(ep).exists():
                script, cuts = p.script(ep), p.board(ep).cuts
                ok = sum(1 for c in cuts if h.is_accepted(c, script))
                state = f"絵コンテ {p.approval_state(f'board:{ep}')}、カット {ok}/{len(cuts)} 採用"
            elif p.script_path(ep).exists():
                state = f"脚本 {p.approval_state(f'script:{ep}')}"
            else:
                state = "未着手"
            print(f"  第{ep}話「{e.title}」: {state}")
        cap = p.config.budget.max_cost
        print(f"  使った額: {ledger.spent:g}" + (f" / 上限 {cap:g}" if cap else "（上限なし）"))
    kind, arg, msg = h.next_action()
    who = "あなた" if kind in ("human", "accept", "done") else "ハーネス"
    cmd = {"human": arg, "accept": f"accept {arg}", "done": "export"}.get(kind, f"{kind} {arg}".strip())
    print(f"\n次の一手（{who}）: {msg}\n  animator {cmd}")


def cmd_check(args) -> None:
    p = _harness(args).project
    p.require_source()
    problems = check_bible(p) if p.has_bible() else []
    if p.has_bible():
        for e in p.series().episodes:
            if p.script_path(e.num).exists():
                script = p.script(e.num)
                problems += check_script(p, script)
                if p.board_path(e.num).exists():
                    problems += check_board(p, script, p.board(e.num))
    for x in problems:
        print(x)
    n_err = len(errors(problems))
    print(f"\nエラー {n_err} 件、警告 {len(problems) - n_err} 件")
    if n_err:
        sys.exit(1)


def cmd_bible(args) -> None:
    problems, notes = _harness(args).bible(redo=args.redo)
    print("bible/ に設定とシリーズ構成の案を書いた。")
    _show(problems)
    for n in notes:
        print(f"  メモ: {n}")
    print("読んで直し、`animator check` が通ったら `animator approve bible`")


def cmd_cast(args) -> None:
    made = _harness(args).cast(args.character or "", redo=args.redo)
    print(f"設定画を {len(made)} 枚、assets/characters/ に作った。" if made else "作る設定画はなかった。")
    print("設定画を確かめ、cast.yaml に声を割り当てて `animator approve cast`")


def cmd_script(args) -> None:
    r = _harness(args).make_script(args.episode, redo=args.redo, note=args.note or "")
    print(f"第{r['episode']}話の脚本を scripts/ に書いた。軽微な指摘 {r['minor']} 件。")
    if r["blockers"]:
        print("重大な指摘が残っている：")
        for x in r["blockers"]:
            print(f"  - {x}")
    print(f"  点検: {r['review'].relative_to(_harness(args).project.root)}")
    print(f"読んで、承認するなら `animator approve script:{args.episode}`、"
          f"直すなら `animator script {args.episode} --note \"...\"`")


def cmd_board(args) -> None:
    problems = _harness(args).make_board(args.episode, redo=args.redo, note=args.note or "")
    print(f"第{args.episode}話の絵コンテを boards/ に書いた。")
    _show(problems)
    print(f"読んで直し、`animator approve board:{args.episode}`")


def _print_take(r: dict) -> None:
    print(f"{r['cut']} テイク {r['take']}（かかった額 {r['cost']:g}）、軽微な指摘 {r['minor']} 件")
    if r["blockers"]:
        print("重大な指摘が残っている：")
        for x in r["blockers"]:
            print(f"  - {x}")
    print(f"  素材と点検: takes/{r['cut']}/take{r['take']}/")


def cmd_shoot(args) -> None:
    h = _harness(args)
    cut = args.cut
    if cut == "next":
        kind, arg, msg = h.next_action()
        if kind != "shoot":
            raise HarnessError(f"いま作れるカットはない。次の一手：{msg}")
        cut = arg
    _print_take(h.shoot(cut, redo=args.redo))
    print(f"確かめて、採用するなら `animator accept {cut}`、作り直すなら `animator shoot {cut} --redo`")


def cmd_accept(args) -> None:
    n = _harness(args).accept(args.cut, force=args.force, reason=args.reason or "")
    print(f"{args.cut} のテイク {n} を採用した")


def cmd_edit(args) -> None:
    r = _harness(args).edit(args.episode)
    print(f"{r['path']} に書き出した（{r['seconds']:g} 秒）。")
    if r["extended"]:
        print(f"  声が収まるよう尺を延ばしたカット: {'、'.join(r['extended'])}")
    print(f"通して見て、`animator approve episode:{args.episode}`")


def cmd_approve(args) -> None:
    print(_harness(args).approve(args.target, force=args.force, reason=args.reason or ""))


def cmd_context(args) -> None:
    """モデルや画像の生成に実際に渡る文面を表示する。"""
    h = _harness(args)
    p = h.project
    what, _, arg = args.what.partition(":")
    if what == "script" and arg.isdigit():
        print(ctx.script_context(p, int(arg)))
    elif what == "board" and arg.isdigit():
        print(ctx.board_context(p, p.script(int(arg))))
    else:
        ep, _ = cut_key(args.what)
        cut = next((c for c in p.board(ep).cuts if c.id == args.what), None)
        if not cut:
            raise HarnessError(f"カット {args.what} が絵コンテにない")
        print(ctx.frame_prompt(p, cut, p.script(ep), h._prompt("frame")[1]))


def cmd_cost(args) -> None:
    h = _harness(args)
    p = h.project
    ledger = p.ledger()
    rest = 0.0
    if p.has_bible():
        for e in p.series().episodes:
            if p.board_path(e.num).exists():
                script = p.script(e.num)
                rest += sum(h.estimate(c, script) for c in p.board(e.num).cuts if not h.is_accepted(c, script))
    cap = p.config.budget.max_cost
    print(f"使った額: {ledger.spent:g}\n絵コンテのある話の、残りのカットの見込み: {rest:g}\n"
          f"上限: {f'{cap:g}' if cap else 'なし'}")


def cmd_export(args) -> None:
    for path in _harness(args).export():
        print(path)


def cmd_run(args) -> None:
    """人の判断が要るところまで、ハーネスだけで進める。"""
    h = _harness(args)
    for _ in range(args.max_steps):
        kind, arg, msg = h.next_action()
        if kind in ("human", "done") or (kind == "accept" and not args.auto_accept):
            print(f"\nここで止まる。次の一手：{msg}")
            return
        print(f"→ {msg}")
        if kind == "ingest":
            h.ingest()
        elif kind == "bible":
            h.bible()
        elif kind == "cast":
            h.cast()
        elif kind == "script":
            h.make_script(int(arg))
        elif kind == "board":
            h.make_board(int(arg))
        elif kind == "shoot":
            _print_take(h.shoot(arg))
        elif kind == "accept":
            h.accept(arg)  # 重大な指摘が残っていれば、ここでエラーになって止まる
            print(f"  {arg} を自動で採用した")
        elif kind == "edit":
            h.edit(int(arg))
    print("\n--max-steps に達したので止まる")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="animator", description="epub の本をアニメにするためのハーネス")
    ap.add_argument("--project", help="作品のフォルダ（省略すると、今のフォルダから上へ探す）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help_):
        p = sub.add_parser(name, help=help_)
        p.set_defaults(fn=fn)
        return p

    def redo_note(p, note=True):
        p.add_argument("--redo", action="store_true")
        if note:
            p.add_argument("--note", help="人の指示を付けて作り直す")

    p = add("new", cmd_new, "新しい作品のフォルダを作る")
    p.add_argument("dir"); p.add_argument("--epub", help="原作の epub")
    p = add("ingest", cmd_ingest, "epub を章と段落に分けて取り込む")
    p.add_argument("epub", nargs="?"); p.add_argument("--redo", action="store_true")
    add("status", cmd_status, "進み具合と次の一手を表示する")
    add("check", cmd_check, "設定、脚本、絵コンテの食い違いを機械的に検査する")
    redo_note(add("bible", cmd_bible, "原作を読み、設定とシリーズ構成の案を作る"), note=False)
    p = add("cast", cmd_cast, "人物の設定画を作る")
    p.add_argument("character", nargs="?"); p.add_argument("--redo", action="store_true")
    p = add("script", cmd_script, "1話ぶんの脚本を作り、原作と照合する")
    p.add_argument("episode", type=int); redo_note(p)
    p = add("board", cmd_board, "1話ぶんの絵コンテを作る")
    p.add_argument("episode", type=int); redo_note(p)
    p = add("shoot", cmd_shoot, "カットの素材（絵、声、動画）を作り、点検する")
    p.add_argument("cut", help="カット ID、または next"); p.add_argument("--redo", action="store_true")
    p = add("accept", cmd_accept, "テイクを採用する")
    p.add_argument("cut"); p.add_argument("--force", action="store_true"); p.add_argument("--reason")
    add("edit", cmd_edit, "採用したテイクをつなぎ、1話の動画を作る").add_argument("episode", type=int)
    p = add("approve", cmd_approve, "承認する")
    p.add_argument("target", help="plan / bible / cast / script:話数 / board:話数 / episode:話数")
    p.add_argument("--force", action="store_true"); p.add_argument("--reason")
    add("context", cmd_context, "モデルや画像の生成に渡す文面を表示する").add_argument(
        "what", help="script:話数 / board:話数 / カット ID")
    add("cost", cmd_cost, "使った額と、残りの見込みを表示する")
    add("export", cmd_export, "承認した話を export/ に書き出す")
    p = add("run", cmd_run, "人の判断が要るところまで自動で進める")
    p.add_argument("--auto-accept", action="store_true", help="重大な指摘がなければ自動で採用する")
    p.add_argument("--max-steps", type=int, default=200)

    args = ap.parse_args(argv)
    try:
        args.fn(args)
    except (HarnessError, LLMError, MediaError, ValueError) as e:
        print(f"animator: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
