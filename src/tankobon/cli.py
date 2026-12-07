"""tankobon コマンド。"""
from __future__ import annotations

import argparse
import shutil
import sys
from importlib import resources
from pathlib import Path

from . import context as ctx
from .checks import check_bible, check_name, check_script, errors
from .llm import LLMError
from .media import MediaError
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
    src = resources.files("tankobon") / "templates" / "project"
    with resources.as_file(src) as p:
        shutil.copytree(p, dest, dirs_exist_ok=True)
    print(f"{dest} を作った。")
    if args.epub:
        index = Harness(Project(dest)).ingest(Path(args.epub))
        print(f"「{index.title}」（{index.author}）を取り込んだ。{len(index.chapters)} 章。")
    print("次にすること：\n"
          "  1. plan.yaml を埋める（権利の根拠、脚色の方針、1話のページ数）\n"
          "  2. look.md に絵柄を書く → `tankobon approve plan`\n"
          "  3. `tankobon status` で次の一手を確かめる")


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
    for t, label in (("plan", "企画"), ("bible", "設定とシリーズ構成"), ("sheets", "キャラクター表")):
        print(f"  {label}: {p.approval_state(t)}")
    if p.has_bible():
        ledger = p.ledger()
        for e in p.series().episodes:
            ep = e.num
            if h.episode_is_done(ep):
                state = "完成"
            elif p.name_path(ep).exists():
                script, komas = p.script(ep), h.komas(ep)
                ok = sum(1 for k, r in komas if h.is_accepted(k, r, script))
                state = f"ネーム {p.approval_state(f'name:{ep}')}（{len(p.name(ep).pages)} ページ）、コマ {ok}/{len(komas)} 採用"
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
    print(f"\n次の一手（{who}）: {msg}\n  tankobon {cmd}")


def cmd_check(args) -> None:
    p = _harness(args).project
    p.require_source()
    problems = check_bible(p) if p.has_bible() else []
    if p.has_bible():
        for e in p.series().episodes:
            if p.script_path(e.num).exists():
                script = p.script(e.num)
                problems += check_script(p, script)
                if p.name_path(e.num).exists():
                    problems += check_name(p, script, p.name(e.num))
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
    print("読んで直し、`tankobon check` が通ったら `tankobon approve bible`")


def cmd_sheets(args) -> None:
    made = _harness(args).sheets(args.character or "", redo=args.redo)
    print(f"キャラクター表を {len(made)} 枚、assets/characters/ に作った。" if made else "作るキャラクター表はなかった。")
    print("見分けがつくかを確かめて `tankobon approve sheets`")


def cmd_script(args) -> None:
    h = _harness(args)
    r = h.make_script(args.episode, redo=args.redo, note=args.note or "")
    print(f"第{r['episode']}話の脚本を scripts/ に書いた。軽微な指摘 {r['minor']} 件。")
    if r["blockers"]:
        print("重大な指摘が残っている：")
        for x in r["blockers"]:
            print(f"  - {x}")
    print(f"  点検: {r['review'].relative_to(h.project.root)}")
    print(f"読んで、承認するなら `tankobon approve script:{args.episode}`、"
          f"直すなら `tankobon script {args.episode} --note \"...\"`")


def cmd_name(args) -> None:
    problems = _harness(args).make_name(args.episode, redo=args.redo, note=args.note or "")
    print(f"第{args.episode}話のネームを names/ に書いた。")
    _show(problems)
    print(f"読んで直し、`tankobon approve name:{args.episode}`")


def _print_take(r: dict) -> None:
    print(f"{r['koma']} テイク {r['take']}（かかった額 {r['cost']:g}）、軽微な指摘 {r['minor']} 件")
    if r["blockers"]:
        print("重大な指摘が残っている：")
        for x in r["blockers"]:
            print(f"  - {x}")
    print(f"  絵と点検: takes/{r['koma']}/take{r['take']}/")


def cmd_draw(args) -> None:
    h = _harness(args)
    koma = args.koma
    if koma == "next":
        kind, arg, msg = h.next_action()
        if kind != "draw":
            raise HarnessError(f"いま描けるコマはない。次の一手：{msg}")
        koma = arg
    _print_take(h.draw(koma, redo=args.redo))
    print(f"確かめて、採用するなら `tankobon accept {koma}`、描き直すなら `tankobon draw {koma} --redo`")


def cmd_accept(args) -> None:
    n = _harness(args).accept(args.koma, force=args.force, reason=args.reason or "")
    print(f"{args.koma} のテイク {n} を採用した")


def cmd_bind(args) -> None:
    r = _harness(args).bind(args.episode)
    print(f"{r['dir']} に {r['pages']} ページを組んだ。")
    print(f"通して読み、`tankobon approve episode:{args.episode}`")


def cmd_approve(args) -> None:
    print(_harness(args).approve(args.target, force=args.force, reason=args.reason or ""))


def cmd_context(args) -> None:
    """モデルや絵の生成に実際に渡る文面を表示する。"""
    h = _harness(args)
    p = h.project
    what, _, arg = args.what.partition(":")
    if what == "script" and arg.isdigit():
        print(ctx.script_context(p, int(arg)))
    elif what == "name" and arg.isdigit():
        print(ctx.name_context(p, p.script(int(arg))))
    else:
        koma, rect, script = h._koma(args.what)
        print(h._draw_inputs(koma, rect, script)[0])


def cmd_cost(args) -> None:
    h = _harness(args)
    p = h.project
    rest = 0
    if p.has_bible():
        for e in p.series().episodes:
            if p.name_path(e.num).exists():
                script = p.script(e.num)
                rest += sum(1 for k, r in h.komas(e.num) if not k.figure and not h.is_accepted(k, r, script))
    cap, unit = p.config.budget.max_cost, p.config.image.unit_cost
    print(f"使った額: {p.ledger().spent:g}\nネームのある話の、絵を作るコマの残り: {rest} 個（見込み {rest * unit:g}）\n"
          f"上限: {f'{cap:g}' if cap else 'なし'}")


def cmd_export(args) -> None:
    r = _harness(args).export()
    print(f"{r['path']} に書き出した（第{r['episodes'][0]}話〜第{r['episodes'][-1]}話、{r['pages']} ページ）。")
    if r["auto_cover"]:
        print("  表紙は題名だけの仮のもの。作品のフォルダに cover.png を置くと、それを使う")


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
        elif kind == "sheets":
            h.sheets()
        elif kind == "script":
            h.make_script(int(arg))
        elif kind == "name":
            h.make_name(int(arg))
        elif kind == "draw":
            _print_take(h.draw(arg))
        elif kind == "accept":
            h.accept(arg)  # 重大な指摘が残っていれば、ここでエラーになって止まる
            print(f"  {arg} を自動で採用した")
        elif kind == "bind":
            h.bind(int(arg))
    print("\n--max-steps に達したので止まる")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="tankobon", description="epub の小説をマンガの epub にするためのハーネス")
    ap.add_argument("--project", help="作品のフォルダ（省略すると、今のフォルダから上へ探す）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help_):
        p = sub.add_parser(name, help=help_)
        p.set_defaults(fn=fn)
        return p

    p = add("new", cmd_new, "新しい作品のフォルダを作る")
    p.add_argument("dir"); p.add_argument("--epub", help="原作の epub")
    p = add("ingest", cmd_ingest, "epub を章と段落に分けて取り込む")
    p.add_argument("epub", nargs="?"); p.add_argument("--redo", action="store_true")
    add("status", cmd_status, "進み具合と次の一手を表示する")
    add("check", cmd_check, "設定、脚本、ネームの食い違いを機械的に検査する")
    add("bible", cmd_bible, "原作を読み、設定とシリーズ構成の案を作る").add_argument("--redo", action="store_true")
    p = add("sheets", cmd_sheets, "人物のキャラクター表を作る")
    p.add_argument("character", nargs="?"); p.add_argument("--redo", action="store_true")
    for name, fn, help_ in (("script", cmd_script, "1話ぶんの脚本を作り、点検する"),
                            ("name", cmd_name, "1話ぶんのネーム（コマ割り）を作る")):
        p = add(name, fn, help_)
        p.add_argument("episode", type=int); p.add_argument("--redo", action="store_true")
        p.add_argument("--note", help="人の指示を付けて作り直す")
    p = add("draw", cmd_draw, "コマの絵を作り、点検する")
    p.add_argument("koma", help="コマ ID、または next"); p.add_argument("--redo", action="store_true")
    p = add("accept", cmd_accept, "テイクを採用する")
    p.add_argument("koma"); p.add_argument("--force", action="store_true"); p.add_argument("--reason")
    add("bind", cmd_bind, "採用した絵に枠と吹き出しを載せ、1話ぶんのページを組む").add_argument("episode", type=int)
    p = add("approve", cmd_approve, "承認する")
    p.add_argument("target", help="plan / bible / sheets / script:話数 / name:話数 / episode:話数")
    p.add_argument("--force", action="store_true"); p.add_argument("--reason")
    add("context", cmd_context, "モデルや絵の生成に渡す文面を表示する").add_argument(
        "what", help="script:話数 / name:話数 / コマ ID")
    add("cost", cmd_cost, "使った額と、残りの見込みを表示する")
    add("export", cmd_export, "承認した話を1冊の epub に書き出す")
    p = add("run", cmd_run, "人の判断が要るところまで自動で進める")
    p.add_argument("--auto-accept", action="store_true", help="重大な指摘がなければ自動で採用する")
    p.add_argument("--max-steps", type=int, default=500)
    return ap


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    try:
        args.fn(args)
    except (HarnessError, LLMError, MediaError, ValueError) as e:
        print(f"tankobon: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
