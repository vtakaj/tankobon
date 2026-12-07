"""工程の本体。各工程は、前提（ゲート）を確かめてからモデルや絵づくりを呼び、結果をファイルに残す。"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from importlib import resources
from pathlib import Path
from typing import TypeVar

import yaml
from pydantic import BaseModel

from . import context as ctx
from . import figure as fig
from . import layout
from .checks import Problem, check_bible, check_name, check_script, errors
from .epub import EpubError, chapter_markdown, read_epub
from .epubout import BookPage, make_cover, write_epub
from .llm import Backend, LLMError, make_backend
from .llm.base import parse_reply, strict_schema
from .media import ImageBackend, make_image_backend
from .models import (
    RIGHTS,
    Adopted,
    BibleProposal,
    ChapterInfo,
    Critique,
    Digest,
    Figure,
    Koma,
    Name,
    Script,
    Series,
    SourceIndex,
    koma_key,
)
from .project import HarnessError, Project, now, sha256_file

T = TypeVar("T", bound=BaseModel)
SCRIPT_CRITICS = {"fidelity": "原作との照合", "editor": "編集者の読み"}


class Harness:
    def __init__(self, project: Project, backend: Backend | None = None, image: ImageBackend | None = None):
        self.project = project
        self._backend = backend
        self._image = image

    @property
    def backend(self) -> Backend:
        if self._backend is None:
            self._backend = make_backend(self.project.config.backend,
                                         refusal_fallback=self.project.config.refusal_fallback)
        return self._backend

    @property
    def image(self) -> ImageBackend:
        if self._image is None:
            self._image = make_image_backend(self.project.config)
        return self._image

    # ---------- モデル呼び出し ----------

    def _prompt(self, name: str) -> tuple[str, str]:
        """(system, 指示)。作品の prompts/ に同名のファイルがあれば、そちらを使う。"""
        override = self.project.root / "prompts" / f"{name}.md"
        if override.exists():
            text = override.read_text(encoding="utf-8")
        else:
            lang = self.project.config.language
            text = (resources.files("tankobon") / "prompts" / lang / f"{name}.md").read_text(encoding="utf-8")
        system, _, task = text.partition("\n---\n")
        return system.strip(), task.strip()

    def _call(self, role: str, prompt: str, context: str, *, schema: type[T] | None = None,
              fill: dict | None = None, images: list[Path] | None = None):
        system, task = self._prompt(prompt)
        for k, v in (fill or {}).items():
            task = task.replace("{{" + k + "}}", str(v))
        user = ctx.join(context, task)  # 資料を先、指示を最後に置く
        cfg = self.project.config
        kwargs = dict(role=role, model=cfg.model_for(role), effort=cfg.effort_for(role), system=system,
                      user=user, schema=strict_schema(schema) if schema else None, images=images)
        last: Exception | None = None
        for _ in (1, 2):
            reply = self.backend.complete(**kwargs)
            self.project.log_call({"role": role, "prompt": prompt, "backend": self.backend.name,
                                   "model": reply.model or kwargs["model"], "usage": reply.usage,
                                   "system": system, "user": user, "images": [str(i) for i in images or []],
                                   "reply": reply.text})
            if schema is None:
                return reply.text.strip()
            try:
                return parse_reply(reply.text, schema)
            except LLMError as e:
                last = e  # 形式が合わなければ1回だけやり直す
        raise last  # type: ignore[misc]

    def _require_no_errors(self, problems: list[Problem], what: str) -> None:
        errs = errors(problems)
        if errs:
            raise HarnessError(f"{what}に食い違いがある\n" + "\n".join(f"  {e}" for e in errs[:12]))

    def _notes(self, path: Path, note: str = "") -> str:
        """人が出した指示。足したものは残り、以後の作り直しにも引き継ぐ。"""
        old = path.read_text(encoding="utf-8") if path.exists() else ""
        if note.strip():
            old += f"- {note.strip()}\n"
            self.project.write(path, old)
        return old

    # ---------- 取込 ----------

    def ingest(self, epub: Path | None = None, redo: bool = False) -> SourceIndex:
        p = self.project
        if p.has_source() and not redo:
            raise HarnessError("原作は取込済み。取り込み直すなら --redo を付ける")
        if epub:
            p.epub_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(epub, p.epub_path)
        if not p.epub_path.exists():
            raise HarnessError(f"epub がない。`tankobon ingest 本.epub` で指定するか、{p.epub_path.relative_to(p.root)} に置く")
        try:
            book = read_epub(p.epub_path)
        except EpubError as e:
            raise HarnessError(str(e)) from None
        for d in (p.chapters_dir, p.digests_dir):
            shutil.rmtree(d, ignore_errors=True)
        index = SourceIndex(title=book.title, author=book.author, language=book.language,
                            epub_sha256=sha256_file(p.epub_path))
        for i, ch in enumerate(book.chapters, 1):
            cid = f"C{i:03d}"
            path = p.write(p.chapters_dir / f"{cid}.md", chapter_markdown(cid, ch))
            index.chapters.append(ChapterInfo(id=cid, title=ch.title, href=ch.href, paragraphs=len(ch.paragraphs),
                                              chars=sum(len(x) for x in ch.paragraphs), sha256=sha256_file(path)))
        p.save_yaml(p.index_path, index)
        p.approve("source")  # 原作は取込の時点で凍結する。あとから書き換えると先へ進めない
        return index

    # ---------- 原作の分析、設定、シリーズ構成 ----------

    def _digests(self) -> None:
        p = self.project
        todo = [c.id for c in p.index().chapters if not (p.digests_dir / f"{c.id}.yaml").exists()]

        def run(cid: str) -> None:
            d: Digest = self._call("digest", "digest", ctx.digest_context(p, cid), schema=Digest, fill={"chapter": cid})
            p.save_yaml(p.digests_dir / f"{cid}.yaml", d)

        # 章ごとに別の呼び出しにする。長い本でも、1回に渡すのは1章ぶん
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(run, todo))

    def bible(self, redo: bool = False) -> tuple[list[Problem], list[str]]:
        p = self.project
        p.require_source()
        p.require_approved("plan", "企画")
        if p.has_bible():
            if not redo:
                raise HarnessError("設定とシリーズ構成はすでにある。作り直すなら --redo を付ける（今の内容は上書きされる）")
            if any(p.script_path(e.num).exists() for e in p.series().episodes):
                raise HarnessError("脚本がある作品の設定は作り直せない。bible/ のファイルを直接直して承認し直す")
        self._digests()
        prop: BibleProposal = self._call("planner", "bible", ctx.bible_context(p), schema=BibleProposal)
        for sub in ("characters", "places"):
            shutil.rmtree(p.bible_dir / sub, ignore_errors=True)
        for c in prop.characters:
            p.save_yaml(p.bible_dir / "characters" / f"{c.id}.yaml", c)
        for x in prop.places:
            p.save_yaml(p.bible_dir / "places" / f"{x.id}.yaml", x)
        p.save_yaml(p.bible_dir / "series.yaml", Series(episodes=prop.episodes, omitted=prop.omitted))
        return check_bible(p), prop.notes

    # ---------- キャラクター表 ----------

    def sheets(self, char_id: str = "", redo: bool = False) -> list[str]:
        """人物のキャラクター表を作る。以後のコマの絵は、これを参照にして描かせる。"""
        p = self.project
        p.require_approved("bible", "設定とシリーズ構成")
        people = p.characters()
        if char_id and char_id not in people:
            raise HarnessError(f"人物 {char_id} が設定にない")
        if char_id and p.sheet_path(char_id).exists() and not redo:
            raise HarnessError(f"{char_id} のキャラクター表はすでにある。作り直すなら --redo を付ける")
        # 人物の設定、絵柄、絵の作り方が変わった表は古い。仮の絵で作った表を、本番の絵の参照に使わせない
        todo = [char_id] if char_id else [c for c in people if redo or not self.sheet_is_current(c)]
        _, template = self._prompt("sheet")
        cost = p.config.image.unit_cost
        for cid in todo:
            self._require_budget(cost, f"{cid} のキャラクター表")
            prompt = ctx.sheet_prompt(p, people[cid], template)
            p.write(p.sheet_path(cid).with_name("sheet_prompt.md"), prompt + "\n")
            self.image.image(prompt=prompt, refs=[], out=p.sheet_path(cid), width=1600, height=1200)
            p.write(p.sheet_path(cid).with_name("sheet.sha256"), self.sheet_hash(cid) + "\n")
            p.spend(f"キャラクター表 {cid}", cost)
        return todo

    def sheet_hash(self, char_id: str) -> str:
        """キャラクター表を決める入力（文面と、絵の作り方）のハッシュ。"""
        p, img = self.project, self.project.config.image
        data = {"prompt": ctx.sheet_prompt(p, p.characters()[char_id], self._prompt("sheet")[1]),
                "backend": [img.backend, img.model, img.command]}
        return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

    def sheet_is_current(self, char_id: str) -> bool:
        sheet = self.project.sheet_path(char_id)
        mark = sheet.with_name("sheet.sha256")
        return sheet.exists() and mark.exists() and mark.read_text(encoding="utf-8").strip() == self.sheet_hash(char_id)

    # ---------- 脚本 ----------

    def make_script(self, ep: int, redo: bool = False, note: str = "") -> dict:
        p = self.project
        p.require_source()
        p.require_approved("bible", "設定とシリーズ構成")
        self._require_no_errors(check_bible(p), "設定とシリーズ構成")
        if not ctx.episode(p, ep):
            raise HarnessError(f"第{ep}話がシリーズ構成にない")
        if ep > 1 and not p.script_path(ep - 1).exists():
            raise HarnessError(f"第{ep - 1}話の脚本がまだない。脚本は順に作る")
        path, current = p.script_path(ep), ""
        if path.exists():
            if not (redo or note):
                raise HarnessError(f"第{ep}話の脚本はすでにある。直しを指示するなら --note、最初から作り直すなら --redo")
            if p.name_path(ep).exists():
                raise HarnessError("ネームがある話の脚本は作り直せない（行の ID が変わる）。"
                                   "scripts/ のファイルを直接直して承認し直す")
            current = "" if redo else path.read_text(encoding="utf-8")
        notes = self._notes(path.with_name(f"EP{ep:02d}_notes.md"), note)
        plan, cfg = p.plan(), p.config.name
        script: Script = self._call("scriptwriter", "script", ctx.script_context(p, ep, notes, current), schema=Script,
                                    fill={"episode": ep, "pages": plan.episode_pages, "balloon": cfg.max_balloon_chars,
                                          "chars": plan.episode_pages * 120})
        script.episode = ep
        n = 0
        for i, s in enumerate(script.scenes, 1):  # ID はハーネスが振る
            s.id = f"E{ep:02d}-S{i:02d}"
            for l in s.lines:
                n += 1
                l.id = f"E{ep:02d}-L{n:03d}"
        p.save_yaml(path, script)
        return self._review_script(script)

    def _critique_path(self, ep: int) -> Path:
        return self.project.script_path(ep).with_name(f"EP{ep:02d}_critique.yaml")

    def _review_script(self, script: Script) -> dict:
        """機械検査と、2つの批評（原作との照合、編集者の読み）。結果を保存して判定を返す。"""
        p, ep = self.project, script.episode
        problems = check_script(p, script)
        kinds = [k for k in SCRIPT_CRITICS if k in p.config.critics]

        def run(kind: str) -> tuple[str, Critique]:
            context = ctx.fidelity_context(p, script) if kind == "fidelity" else ctx.editor_context(p, script)
            return kind, self._call(f"critic_{kind}", f"critic_{kind}", context, schema=Critique)

        # 観点ごとに別の呼び出しにし、並行で動かす。編集者役には原作を見せない
        with ThreadPoolExecutor(max_workers=2) as pool:
            critiques = dict(pool.map(run, kinds))
        # 批評は、そのとき読んだ脚本のハッシュと一緒に残す。脚本を書き換えたら、古い批評は判定に使わない
        p.save_yaml(self._critique_path(ep), {"hash": sha256_file(p.script_path(ep)),
                                              "critiques": {k: c.model_dump() for k, c in critiques.items()}})
        blockers = [str(x) for x in errors(problems)]
        blockers += [f"[{SCRIPT_CRITICS[k]}] {i.problem}" for k, c in critiques.items() for i in c.issues if i.severity == "重大"]
        L = [f"# 第{ep}話 脚本の点検", "", "- 判定：" + (f"重大な指摘 {len(blockers)} 件" if blockers else "重大な指摘なし"), "",
             "## 機械検査", ""] + ([f"- {x}" for x in problems] or ["- 該当なし"])
        for k, c in critiques.items():
            L += ["", f"## {SCRIPT_CRITICS[k]}", "", c.summary, ""]
            L += [f"- **{i.severity}** {i.where}：{i.problem}" + (f" → {i.suggestion}" if i.suggestion else "") for i in c.issues]
        review = p.write(p.script_path(ep).with_name(f"EP{ep:02d}_review.md"), "\n".join(L) + "\n")
        return {"episode": ep, "blockers": blockers, "problems": problems, "review": review,
                "minor": sum(1 for c in critiques.values() for i in c.issues if i.severity == "軽微")}

    def _script_blockers(self, ep: int) -> list[str]:
        """今の脚本を読んだ批評に残っている重大な指摘。"""
        path = self._critique_path(ep)
        if not path.exists():
            return []
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if raw.get("hash") != sha256_file(self.project.script_path(ep)):
            return []  # 人が書き換えた。批評は古いので、機械検査だけで判定する
        return [f"[{SCRIPT_CRITICS.get(k, k)}] {i.problem}" for k, c in (raw.get("critiques") or {}).items()
                for i in Critique.model_validate(c).issues if i.severity == "重大"]

    # ---------- ネーム ----------

    def make_name(self, ep: int, redo: bool = False, note: str = "") -> list[Problem]:
        p = self.project
        p.require_approved("plan", "企画")
        p.require_approved(f"script:{ep}", f"第{ep}話の脚本")
        script, path, current = p.script(ep), p.name_path(ep), ""
        if path.exists():
            if not (redo or note):
                raise HarnessError(f"第{ep}話のネームはすでにある。直しを指示するなら --note、最初から作り直すなら --redo")
            if any(koma_key(k)[0] == ep for k in p.ledger().adopted):
                raise HarnessError("採用したコマがある話のネームは作り直せない（コマの ID が変わる）。"
                                   "names/ のファイルを直接直して承認し直す。直したコマだけが描き直しになる")
            current = "" if redo else path.read_text(encoding="utf-8")
        notes = self._notes(path.with_name(f"EP{ep:02d}_notes.md"), note)
        cfg = p.config.name
        name: Name = self._call("namer", "name", ctx.name_context(p, script, notes, current), schema=Name,
                                fill={"pages": p.plan().episode_pages, "max_komas": cfg.max_komas,
                                      "max_rows": cfg.max_rows, "max_row_komas": cfg.max_row_komas,
                                      "max_koma_balloons": cfg.max_koma_balloons, "max_koma_chars": cfg.max_koma_chars})
        name.episode = ep
        for i, page in enumerate(name.pages, 1):  # ページとコマの ID はハーネスが振る
            page.num = i
            for j, k in enumerate(page.komas(), 1):
                k.id = f"E{ep:02d}-P{i:02d}-K{j}"
        p.save_yaml(path, name)
        return check_name(p, script, name)

    # ---------- 承認 ----------

    def approve(self, target: str, force: bool = False, reason: str = "") -> str:
        p = self.project
        kind, _, num = target.partition(":")
        extra: dict = {}
        if target == "source":
            raise HarnessError("原作は承認の対象ではない。取込（`tankobon ingest`）のときに凍結される")
        if target == "plan":
            plan = p.plan()
            if plan.rights.basis not in RIGHTS:
                raise HarnessError("plan.yaml の rights.basis が空。原作をマンガにしてよい根拠を、"
                                   f"{' / '.join(RIGHTS)} のどれかで書く。根拠がない本は、ここから先へ進めない")
            empty = [k for k in ("title", "policy") if not getattr(plan, k).strip()]
            if empty:
                raise HarnessError(f"plan.yaml の {'、'.join(empty)} が空")
            if plan.episode_pages < 2 or plan.episode_pages % 2:
                raise HarnessError("plan.yaml の episode_pages は偶数にする（話が右ページで終わり、次の話が左ページから始まるように）")
            if "TODO" in p.look():
                raise HarnessError("look.md に TODO が残っている。絵柄を決めてから承認する")
        elif target == "bible":
            p.require_source()
            self._require_no_errors(check_bible(p), "設定とシリーズ構成")
        elif target == "sheets":
            missing = [c for c in p.characters() if not self.sheet_is_current(c)]
            if missing:
                raise HarnessError(f"キャラクター表がないか、古い人物がいる: {'、'.join(missing)}。`tankobon sheets` で作る")
        elif kind == "script" and num.isdigit():
            ep = int(num)
            self._require_no_errors(check_script(p, p.script(ep)), f"第{ep}話の脚本")
            blockers = self._script_blockers(ep)
            if blockers and not force:
                raise HarnessError(
                    f"第{ep}話の脚本には、批評の重大な指摘が残っている\n" + "\n".join(f"  - {x}" for x in blockers)
                    + f"\n直しを指示するなら `tankobon script {ep} --note \"...\"`、"
                      f"承知のうえで承認するなら `tankobon approve {target} --force --reason \"...\"`")
            if blockers and not reason:
                raise HarnessError("--force で承認するときは --reason で理由を残す")
            if blockers:
                extra = {"forced": True, "reason": reason}
        elif kind == "name" and num.isdigit():
            ep = int(num)
            p.require_approved(f"script:{ep}", f"第{ep}話の脚本")
            self._require_no_errors(check_name(p, p.script(ep), p.name(ep)), f"第{ep}話のネーム")
        elif kind == "episode" and num.isdigit():
            ep = int(num)
            if not self.bind_is_current(ep):
                raise HarnessError(f"第{ep}話は、今の採用した絵と脚本でページに組まれていない。`tankobon bind {ep}` を実行する")
        p.approve(target, **extra)
        if kind == "episode":
            ledger = p.ledger()
            if int(num) not in ledger.episodes_done:
                ledger.episodes_done.append(int(num))
                p.save_ledger(ledger)
        return f"{target} を承認した"

    # ---------- 作画 ----------

    def _require_budget(self, estimate: float, what: str) -> None:
        cap, spent = self.project.config.budget.max_cost, self.project.ledger().spent
        if cap and spent + estimate > cap:
            raise HarnessError(f"{what}を作ると予算を超える（使った額 {spent:g}、見込み {estimate:g}、上限 {cap:g}）。"
                               "続けるなら、tankobon.yaml の budget.max_cost を人が上げる")

    def _koma(self, koma_id: str) -> tuple[Koma, layout.Rect, Script]:
        """ゲートを確かめ、コマと、ページの中でのコマの枠を返す。"""
        p = self.project
        ep, page_num, _ = koma_key(koma_id)
        p.require_source()
        p.require_approved("plan", "企画")
        p.require_approved("bible", "設定とシリーズ構成")
        p.require_approved("sheets", "キャラクター表")
        p.require_approved(f"script:{ep}", f"第{ep}話の脚本")
        p.require_approved(f"name:{ep}", f"第{ep}話のネーム")
        script, name = p.script(ep), p.name(ep)
        self._require_no_errors(check_name(p, script, name), f"第{ep}話のネーム")
        page = next((x for x in name.pages if x.num == page_num), None)
        found = [(k, r) for k, r in zip(page.komas(), layout.koma_rects(page, p.config.page), strict=True) if k.id == koma_id] if page else []
        if not found:
            raise HarnessError(f"コマ {koma_id} がネームにない")
        return found[0][0], found[0][1], script

    def _draw_inputs(self, koma: Koma, rect: layout.Rect, script: Script) -> tuple[str, list[Path], int, int]:
        p = self.project
        w, h = int(rect.w), int(rect.h)
        prompt = ctx.koma_prompt(p, koma, script, self._prompt("koma")[1], w, h)
        return prompt, [p.sheet_path(c) for c in koma.characters if p.sheet_path(c).exists()], w, h

    def card_hash(self, koma: Koma, rect: layout.Rect, script: Script) -> str:
        """コマの絵を決める入力すべてのハッシュ。

        絵の生成に渡す文面（絵柄、描く人物の見た目、コマに描くもの）、キャラクター表、
        コマの形、バックエンドのどれかが変わると値が変わり、そのコマの絵は古くなる。
        変わっていないコマは描き直さない。
        """
        if koma.figure:
            return self._figure_hash(koma, rect, script)
        prompt, refs, w, h = self._draw_inputs(koma, rect, script)
        img = self.project.config.image
        data = {"prompt": prompt, "sheets": [sha256_file(r) for r in refs], "size": [w, h],
                "backend": [img.backend, img.model, img.command]}
        return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

    def _figure_override(self, koma: Koma) -> Path:
        """人が書いた図。あれば、モデルに書かせずにこれを描く。"""
        return self.project.root / "figures" / f"{koma.id}.yaml"

    def _figure_hash(self, koma: Koma, rect: layout.Rect, script: Script) -> str:
        """図解のコマの入力。絵の生成を使わないので、バックエンドを替えても古くならない。"""
        p, own = self.project, self._figure_override(koma)
        page = p.config.page
        data = {"figure": ctx.figure_context(p, koma, script, int(rect.w), int(rect.h)), "task": self._prompt("figure"),
                "font": [page.font, page.font_size], "own": sha256_file(own) if own.exists() else ""}
        return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

    def _draw_figure(self, koma: Koma, rect: layout.Rect, script: Script, d: Path, last: int) -> None:
        """図解のコマを描く。部品をモデルに書かせ（人が書いた図があればそれを使い）、ハーネスが線と文字にする。"""
        p, own = self.project, self._figure_override(koma)
        w, h = int(rect.w), int(rect.h)
        if own.exists():
            try:
                figure = Figure.model_validate(yaml.safe_load(own.read_text(encoding="utf-8")))
            except (ValueError, yaml.YAMLError) as e:
                raise HarnessError(f"{own.relative_to(p.root)} を図として読めない: {e}") from e
        else:
            previous = ""
            old = p.take_dir(koma.id, last) / "figure.yaml" if last else None
            if old and old.exists():  # 描き直しでは、前の図と指摘を渡して直させる
                notes = p.take_meta(koma.id, last).get("blockers") or []
                previous = old.read_text(encoding="utf-8") + "\n指摘：\n" + "\n".join(f"- {x}" for x in notes)
            figure = self._call("figure", "figure", ctx.figure_context(p, koma, script, w, h, previous), schema=Figure)
        d.mkdir(parents=True, exist_ok=True)
        p.save_yaml(d / "figure.yaml", figure.model_dump())
        fig.render(figure, w, h, p.config.page.font_size, p.config.page.font).save(d / "art.png")

    def fresh_take(self, koma: Koma, rect: layout.Rect, script: Script) -> int | None:
        """今のネームで描いたテイクのうち、いちばん新しいもの。"""
        h, p = self.card_hash(koma, rect, script), self.project
        nums = [n for n in p.take_numbers(koma.id) if p.take_meta(koma.id, n).get("card_hash") == h]
        return nums[-1] if nums else None

    def is_accepted(self, koma: Koma, rect: layout.Rect, script: Script) -> bool:
        rec = self.project.ledger().adopted.get(koma.id)
        return bool(rec) and rec.card_hash == self.card_hash(koma, rect, script) \
            and (self.project.take_dir(koma.id, rec.take) / "take.yaml").exists()

    def komas(self, ep: int) -> list[tuple[Koma, layout.Rect]]:
        """1話ぶんのコマと枠。読む順。"""
        cfg = self.project.config.page
        return [(k, r) for page in self.project.name(ep).pages for k, r in zip(page.komas(), layout.koma_rects(page, cfg), strict=True)]

    def draw(self, koma_id: str, redo: bool = False) -> dict:
        """コマの絵を作り、点検する。"""
        p = self.project
        koma, rect, script = self._koma(koma_id)
        if self.fresh_take(koma, rect, script) and not redo:
            raise HarnessError(f"{koma_id} には、今のネームで描いたテイクがある。採用するなら `tankobon accept {koma_id}`、"
                               "同じ内容でもう1回描くなら --redo（金がかかる）")
        nums = p.take_numbers(koma_id)
        limit = p.config.budget.max_takes_per_koma
        if len(nums) >= limit:
            raise HarnessError(f"{koma_id} のテイクが上限（{limit} 回）に達した。ネームを見直すか、"
                               "tankobon.yaml の budget.max_takes_per_koma を人が上げる")
        cost = 0.0 if koma.figure else p.config.image.unit_cost  # 図解のコマは、絵の生成を使わない
        self._require_budget(cost, koma_id)
        last = nums[-1] if nums else 0
        n = last + 1
        d = p.take_dir(koma_id, n)
        shutil.rmtree(d, ignore_errors=True)  # 途中で失敗したテイクの残り
        if koma.figure:
            self._draw_figure(koma, rect, script, d, last)
        else:
            prompt, refs, w, h = self._draw_inputs(koma, rect, script)
            p.write(d / "prompt.md", prompt + "\n")
            self.image.image(prompt=prompt, refs=refs, out=d / "art.png", width=w, height=h)
            p.spend(f"{koma_id} take{n}", cost)
        verdict = self._review_take(koma, rect, script, n)
        p.save_yaml(d / "take.yaml", {"koma": koma_id, "take": n, "card_hash": self.card_hash(koma, rect, script),
                                      "cost": cost, "at": now(), **verdict})
        return {"koma": koma_id, "take": n, "cost": cost, **verdict}

    def _review_take(self, koma: Koma, rect: layout.Rect, script: Script, n: int) -> dict:
        """機械検査と絵の批評。結果を保存して判定を返す。"""
        p = self.project
        cfg, d = p.config, p.take_dir(koma.id, n)
        blockers: list[str] = []
        facts: list[str] = []

        from PIL import Image
        try:
            with Image.open(d / "art.png") as img:
                w, h = img.size
            facts.append(f"絵：{w}×{h}（コマは {rect.w:.0f}×{rect.h:.0f}）")
            # 形が違う絵は、コマに合わせて端を切ることになる。大きく違えば、描いたものが切れる
            if abs((w / h) / (rect.w / rect.h) - 1) > 0.15:
                blockers.append(f"絵の縦横比がコマと違う（絵 {w}×{h}、コマ {rect.w:.0f}×{rect.h:.0f}）")
        except OSError:
            blockers.append("絵のファイルを画像として開けない")

        critique = Critique()
        if "visual" not in cfg.critics:
            facts.append("絵の批評：設定で外している")
        elif koma.figure:
            critique = self._call("critic_visual", "critic_figure", ctx.visual_context(p, koma, script, []),
                                  schema=Critique, images=[d / "art.png"])
            blockers += [f"[図] {i.problem}" for i in critique.issues if i.severity == "重大"]
        elif cfg.image.backend == "slate":
            facts.append("絵の批評：仮の絵（slate）なので省いた")
        else:
            people = p.characters()
            sheets = [c for c in koma.characters if p.sheet_path(c).exists()]
            critique = self._call("critic_visual", "critic_visual",
                                  ctx.visual_context(p, koma, script, [people[c].name for c in sheets]), schema=Critique,
                                  images=[d / "art.png", *[p.sheet_path(c) for c in sheets]])
            blockers += [f"[絵] {i.problem}" for i in critique.issues if i.severity == "重大"]
        minor = sum(1 for i in critique.issues if i.severity == "軽微")

        L = [f"# {koma.id} テイク {n} の点検", "", "- 判定：" + (f"重大な指摘 {len(blockers)} 件" if blockers else "重大な指摘なし"), ""]
        if blockers:
            L += ["## 重大", ""] + [f"- {x}" for x in blockers] + [""]
        L += ["## 機械検査", ""] + [f"- {x}" for x in facts] + ["", "## 絵の批評", "", critique.summary or "なし", ""]
        L += [f"- **{i.severity}** {i.problem}" + (f" → {i.suggestion}" if i.suggestion else "") for i in critique.issues]
        p.write(d / "review.md", "\n".join(L) + "\n")
        return {"blockers": blockers, "minor": minor}

    def accept(self, koma_id: str, force: bool = False, reason: str = "") -> int:
        p = self.project
        koma, rect, script = self._koma(koma_id)
        n = self.fresh_take(koma, rect, script)
        if n is None:
            raise HarnessError(f"{koma_id} には、今のネームで描いたテイクがない。`tankobon draw {koma_id}` で描く")
        blockers = p.take_meta(koma_id, n).get("blockers") or []
        if blockers and not force:
            raise HarnessError(
                f"{koma_id} のテイク {n} には重大な指摘が残っている\n" + "\n".join(f"  - {x}" for x in blockers)
                + f"\n描き直すなら `tankobon draw {koma_id} --redo`、"
                  f"承知のうえで採用するなら `tankobon accept {koma_id} --force --reason \"...\"`")
        if blockers and not reason:
            raise HarnessError("--force で採用するときは --reason で理由を残す")
        ledger = p.ledger()
        ledger.adopted[koma_id] = Adopted(take=n, card_hash=self.card_hash(koma, rect, script), forced=bool(blockers),
                                          reason=reason, at=now())
        p.save_ledger(ledger)
        return n

    # ---------- 製版 ----------

    def _bind_state(self, ep: int) -> dict:
        """ページを組むのに使うもの。採用した絵と、文字を決める脚本・ネーム・ページの設定。"""
        p = self.project
        adopted = p.ledger().adopted
        return {"takes": {k.id: adopted[k.id].take for k, _ in self.komas(ep) if k.id in adopted},
                "script": sha256_file(p.script_path(ep)), "name": sha256_file(p.name_path(ep)),
                "page": p.config.page.model_dump()}

    def bind_is_current(self, ep: int) -> bool:
        """今の採用した絵と脚本で組んだページがあるか。"""
        p = self.project
        rec_path = p.pages_dir(ep) / "bind.yaml"
        if not (rec_path.exists() and p.name_path(ep).exists()):
            return False
        script = p.script(ep)
        if not all(self.is_accepted(k, r, script) for k, r in self.komas(ep)):
            return False
        rec = yaml.safe_load(rec_path.read_text(encoding="utf-8")) or {}
        return rec.get("state") == self._bind_state(ep) and all(
            p.page_path(ep, page.num).exists() for page in p.name(ep).pages)

    def episode_is_done(self, ep: int) -> bool:
        """承認した話が、今も承認したときのままか。

        承認のあとで絵の作り方、キャラクター表、ネームが変わると、コマの絵が古くなる。
        ページのファイルは前のまま残るので、承認だけを見ると「完成」に見えてしまう。
        """
        p = self.project
        return ep in p.ledger().episodes_done and p.approval_state(f"episode:{ep}") == "承認済み" \
            and self.bind_is_current(ep)

    def bind(self, ep: int) -> dict:
        """採用した絵をコマにはめ、枠と吹き出しと文字を載せて、1話ぶんのページを作る。"""
        p = self.project
        if not p.name_path(ep).exists():
            raise HarnessError(f"第{ep}話のネームがない")
        komas = self.komas(ep)
        if not komas:
            raise HarnessError(f"第{ep}話のネームにコマがない")
        _, _, script = self._koma(komas[0][0].id)
        pending = [k.id for k, r in komas if not self.is_accepted(k, r, script)]
        if pending:
            raise HarnessError(f"まだ採用されていないコマがある: {'、'.join(pending[:8])}"
                               + (f" ほか {len(pending) - 8}" if len(pending) > 8 else ""))
        adopted = p.ledger().adopted
        arts = {k.id: p.take_dir(k.id, adopted[k.id].take) / "art.png" for k, _ in komas}
        lines = {l.id: l for l in script.lettered()}
        shutil.rmtree(p.pages_dir(ep), ignore_errors=True)
        paths = []
        for page in p.name(ep).pages:
            out = p.page_path(ep, page.num)
            out.parent.mkdir(parents=True, exist_ok=True)
            layout.render_page(page, arts, lines, p.config.page).save(out, "PNG")
            paths.append(out)
        p.save_yaml(p.pages_dir(ep) / "bind.yaml", {"episode": ep, "at": now(), "state": self._bind_state(ep)})
        return {"dir": p.pages_dir(ep), "pages": len(paths)}

    # ---------- 状態と次の一手 ----------

    def next_action(self) -> tuple[str, str, str]:
        """(種類, 引数, 説明)。種類が human なら人の作業、それ以外はハーネスが実行できる。"""
        p = self.project
        if p.approval_state("source") != "承認済み":
            return ("ingest", "", "原作の epub を取り込む") if not p.has_source() else \
                ("human", "ingest --redo", "原作のテキストが書き換えられている。取り込み直す")
        if p.approval_state("plan") != "承認済み":
            return "human", "approve plan", "企画（plan.yaml）と絵柄（look.md）を埋めて承認する"
        if not p.has_bible():
            return "bible", "", "原作を読み、設定とシリーズ構成の案を作る"
        if p.approval_state("bible") != "承認済み":
            return "human", "approve bible", "設定とシリーズ構成（bible/）を確かめ、直して承認する"
        if any(not self.sheet_is_current(c) for c in p.characters()):
            return "sheets", "", "人物のキャラクター表を作る（ないもの、古くなったもの）"
        if p.approval_state("sheets") != "承認済み":
            return "human", "approve sheets", "キャラクター表（assets/characters/）を確かめて承認する"
        for e in p.series().episodes:
            ep = e.num
            if self.episode_is_done(ep):
                continue
            if not p.script_path(ep).exists():
                return "script", str(ep), f"第{ep}話の脚本を作る"
            if p.approval_state(f"script:{ep}") != "承認済み":
                return "human", f"approve script:{ep}", f"第{ep}話の脚本（scripts/）と点検を確かめ、直して承認する"
            if not p.name_path(ep).exists():
                return "name", str(ep), f"第{ep}話のネームを作る"
            if p.approval_state(f"name:{ep}") != "承認済み":
                return "human", f"approve name:{ep}", f"第{ep}話のネーム（names/）を確かめ、直して承認する"
            script = p.script(ep)
            for k, r in self.komas(ep):
                if self.is_accepted(k, r, script):
                    continue
                if self.fresh_take(k, r, script) is None:
                    return "draw", k.id, f"{k.id} の絵を描く"
                return "accept", k.id, f"{k.id} のテイクを確かめ、採用するか描き直す"
            if not self.bind_is_current(ep):
                return "bind", str(ep), f"第{ep}話をページに組む"
            return "human", f"approve episode:{ep}", f"第{ep}話のページ（pages/）を通して読み、承認する"
        return "done", "", "全話ができた。`tankobon export` で epub にする"

    # ---------- epub ----------

    def export(self) -> dict:
        """承認した話を、第1話から続いているところまで、1冊の epub にする。"""
        p = self.project
        plan, cfg = p.plan(), p.config.page
        names = {i: c.name for i, c in p.characters().items()}
        pages: list[BookPage] = []
        included = []
        for e in p.series().episodes:
            if not self.episode_is_done(e.num):
                break
            script = p.script(e.num)
            by_id = {l.id: l for l in script.lettered()}
            for page in p.name(e.num).pages:
                alt = " ".join(ctx.render_line(by_id[i], names) for k in page.komas() for i in k.lines if i in by_id)
                label = f"第{e.num}話 {e.title}".strip() if page.num == 1 else ""
                pages.append(BookPage(image=p.page_path(e.num, page.num), alt=alt, label=label))
            included.append(e.num)
        if not pages:
            raise HarnessError("承認した話がまだない（第1話から順に入れる）")
        cover, made_cover = p.cover_path, False
        if not cover.exists():
            cover = make_cover(p.root / "export" / "cover_auto.png", plan.title, plan.author,
                               (cfg.width, cfg.height), cfg.font)
            made_cover = True
        stem = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", plan.title).strip(" .") or "manga"  # 題名をファイル名にする
        out = write_epub(p.root / "export" / f"{stem}.epub", title=plan.title, author=plan.author,
                         cover=cover, pages=pages, size=(cfg.width, cfg.height), lang=p.config.language)
        return {"path": out, "episodes": included, "pages": len(pages), "auto_cover": made_cover}
