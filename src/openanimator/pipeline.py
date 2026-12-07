"""工程の本体。各工程は、前提（ゲート）を確かめてからモデルや素材づくりを呼び、結果をファイルに残す。"""
from __future__ import annotations

import hashlib
import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from importlib import resources
from pathlib import Path
from typing import TypeVar

import yaml
from pydantic import BaseModel

from . import context as ctx
from . import edit as ed
from .checks import Problem, check_bible, check_board, check_script, cut_lines, errors
from .epub import EpubError, chapter_markdown, read_epub
from .llm import Backend, LLMError, make_backend
from .llm.base import parse_reply, strict_schema
from .media import Media, make_media
from .models import (
    RIGHTS, Adopted, BibleProposal, Board, Cast, ChapterInfo, Critique, Cut, Digest, Script, Series,
    SourceIndex, cut_key,
)
from .project import HarnessError, Project, dump_yaml, now, sha256_file

T = TypeVar("T", bound=BaseModel)


class Harness:
    def __init__(self, project: Project, backend: Backend | None = None, media: Media | None = None):
        self.project = project
        self._backend = backend
        self._media = media

    @property
    def backend(self) -> Backend:
        if self._backend is None:
            self._backend = make_backend(self.project.config.backend,
                                         refusal_fallback=self.project.config.refusal_fallback)
        return self._backend

    @property
    def media(self) -> Media:
        if self._media is None:
            self._media = make_media(self.project.config)
        return self._media

    # ---------- モデル呼び出し ----------

    def _prompt(self, name: str) -> tuple[str, str]:
        """(system, 指示)。作品の prompts/ に同名のファイルがあれば、そちらを使う。"""
        override = self.project.root / "prompts" / f"{name}.md"
        if override.exists():
            text = override.read_text(encoding="utf-8")
        else:
            lang = self.project.config.language
            text = (resources.files("openanimator") / "prompts" / lang / f"{name}.md").read_text(encoding="utf-8")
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
            raise HarnessError(f"epub がない。`animator ingest 本.epub` で指定するか、{p.epub_path.relative_to(p.root)} に置く")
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

    # ---------- 配役と設定画 ----------

    def cast(self, char_id: str = "", redo: bool = False) -> list[str]:
        """人物の設定画を作る。声の割り当て（cast.yaml）は人が書く。"""
        p = self.project
        p.require_approved("bible", "設定とシリーズ構成")
        chars = p.characters()
        if char_id and char_id not in chars:
            raise HarnessError(f"人物 {char_id} が設定にない")
        if char_id and p.sheet_path(char_id).exists() and not redo:
            raise HarnessError(f"{char_id} の設定画はすでにある。作り直すなら --redo を付ける")
        todo = [char_id] if char_id else [c for c in chars if redo or not p.sheet_path(c).exists()]
        _, template = self._prompt("sheet")
        fmt, cost = p.config.format, p.config.image.unit_cost
        made = []
        for cid in todo:
            self._require_budget(cost, f"{cid} の設定画")
            prompt = ctx.sheet_prompt(p, chars[cid], template)
            p.write(p.sheet_path(cid).with_name("sheet_prompt.md"), prompt + "\n")
            self.media.image.image(prompt=prompt, refs=[], out=p.sheet_path(cid), width=fmt.width, height=fmt.height)
            p.spend(f"設定画 {cid}", cost)
            made.append(cid)
        if not p.cast_path.exists():
            p.write(p.cast_path, "# 声の割り当て。人物の ID ごとに、声のバックエンドに渡す声の名前を書く\n"
                    + dump_yaml(Cast(narrator="", voices={c: "" for c in chars})))
        return made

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
            if p.board_path(ep).exists():
                raise HarnessError("絵コンテがある話の脚本は作り直せない（行の ID が変わる）。"
                                   "scripts/ のファイルを直接直して承認し直す")
            current = "" if redo else path.read_text(encoding="utf-8")
        notes = self._notes(path.with_name(f"EP{ep:02d}_notes.md"), note)
        script: Script = self._call("scriptwriter", "script", ctx.script_context(p, ep, notes, current), schema=Script,
                                    fill={"episode": ep, "seconds": p.plan().episode_seconds})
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
        """機械検査と、原作との照合。結果を保存して判定を返す。"""
        p, ep = self.project, script.episode
        problems = check_script(p, script)
        critique = Critique()
        if "fidelity" in p.config.critics:
            critique = self._call("critic_fidelity", "critic_fidelity", ctx.fidelity_context(p, script), schema=Critique)
        # 批評は、そのとき読んだ脚本のハッシュと一緒に残す。脚本を書き換えたら、古い批評は判定に使わない
        p.save_yaml(self._critique_path(ep), {"hash": sha256_file(p.script_path(ep)), "critique": critique.model_dump()})
        blockers = [str(x) for x in errors(problems)] + [f"[原作との照合] {i.problem}" for i in critique.issues if i.severity == "重大"]
        L = [f"# 第{ep}話 脚本の点検", "", "- 判定：" + (f"重大な指摘 {len(blockers)} 件" if blockers else "重大な指摘なし"), "",
             "## 機械検査", ""] + ([f"- {x}" for x in problems] or ["- 該当なし"])
        L += ["", "## 原作との照合", "", critique.summary, ""]
        L += [f"- **{i.severity}** {i.where}：{i.problem}" + (f" → {i.suggestion}" if i.suggestion else "") for i in critique.issues]
        review = p.write(p.script_path(ep).with_name(f"EP{ep:02d}_review.md"), "\n".join(L) + "\n")
        return {"episode": ep, "blockers": blockers, "problems": problems, "review": review,
                "minor": sum(1 for i in critique.issues if i.severity == "軽微")}

    def _script_blockers(self, ep: int) -> list[str]:
        """今の脚本を読んだ批評に残っている重大な指摘。"""
        path = self._critique_path(ep)
        if not path.exists():
            return []
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if raw.get("hash") != sha256_file(self.project.script_path(ep)):
            return []  # 人が書き換えた。批評は古いので、機械検査だけで判定する
        return [i.problem for i in Critique.model_validate(raw.get("critique") or {}).issues if i.severity == "重大"]

    # ---------- 絵コンテ ----------

    def make_board(self, ep: int, redo: bool = False, note: str = "") -> list[Problem]:
        p = self.project
        p.require_approved("plan", "企画")
        p.require_approved(f"script:{ep}", f"第{ep}話の脚本")
        script, path, current = p.script(ep), p.board_path(ep), ""
        if path.exists():
            if not (redo or note):
                raise HarnessError(f"第{ep}話の絵コンテはすでにある。直しを指示するなら --note、最初から作り直すなら --redo")
            if any(cut_key(c)[0] == ep for c in p.ledger().adopted):
                raise HarnessError("採用したカットがある話の絵コンテは作り直せない（カットの ID が変わる）。"
                                   "boards/ のファイルを直接直して承認し直す。直したカットだけが作り直しになる")
            current = "" if redo else path.read_text(encoding="utf-8")
        notes = self._notes(path.with_name(f"EP{ep:02d}_notes.md"), note)
        cfg = p.config
        board: Board = self._call("director", "board", ctx.board_context(p, script, notes, current), schema=Board,
                                  fill={"seconds": p.plan().episode_seconds, "max_cut": f"{cfg.board.max_cut_seconds:g}",
                                        "cps": f"{cfg.speech.chars_per_sec:g}"})
        board.episode = ep
        for i, c in enumerate(board.cuts, 1):
            c.id = f"E{ep:02d}-C{i:03d}"
        p.save_yaml(path, board)
        return check_board(p, script, board)

    # ---------- 承認 ----------

    def approve(self, target: str, force: bool = False, reason: str = "") -> str:
        p = self.project
        kind, _, num = target.partition(":")
        extra: dict = {}
        if target == "source":
            raise HarnessError("原作は承認の対象ではない。取込（`animator ingest`）のときに凍結される")
        if target == "plan":
            plan = p.plan()
            if plan.rights.basis not in RIGHTS:
                raise HarnessError("plan.yaml の rights.basis が空。原作を映像にしてよい根拠を、"
                                   f"{' / '.join(RIGHTS)} のどれかで書く。根拠がない本は、ここから先へ進めない")
            empty = [k for k in ("title", "policy") if not getattr(plan, k).strip()]
            if empty:
                raise HarnessError(f"plan.yaml の {'、'.join(empty)} が空")
            if "TODO" in p.look():
                raise HarnessError("look.md に TODO が残っている。絵柄を決めてから承認する")
        elif target == "bible":
            p.require_source()
            self._require_no_errors(check_bible(p), "設定とシリーズ構成")
        elif target == "cast":
            cast, plan = p.cast(), p.plan()
            missing = [c for c in p.characters() if not p.sheet_path(c).exists()]
            if missing:
                raise HarnessError(f"設定画がない人物がいる: {'、'.join(missing)}。`animator cast` で作る")
            silent = [c for c in p.characters() if not cast.voices.get(c, "").strip()]
            if plan.narration and not cast.narrator.strip():
                silent.append("narrator")
            if silent:
                raise HarnessError(f"cast.yaml に声が割り当てられていない: {'、'.join(silent)}")
        elif kind == "script" and num.isdigit():
            ep = int(num)
            self._require_no_errors(check_script(p, p.script(ep)), f"第{ep}話の脚本")
            blockers = self._script_blockers(ep)
            if blockers and not force:
                raise HarnessError(
                    f"第{ep}話の脚本には、原作との照合で重大な指摘が残っている\n" + "\n".join(f"  - {x}" for x in blockers)
                    + f"\n直しを指示するなら `animator script {ep} --note \"...\"`、"
                      f"承知のうえで承認するなら `animator approve {target} --force --reason \"...\"`")
            if blockers and not reason:
                raise HarnessError("--force で承認するときは --reason で理由を残す")
            if blockers:
                extra = {"forced": True, "reason": reason}
        elif kind == "board" and num.isdigit():
            ep = int(num)
            p.require_approved(f"script:{ep}", f"第{ep}話の脚本")
            self._require_no_errors(check_board(p, p.script(ep), p.board(ep)), f"第{ep}話の絵コンテ")
        elif kind == "episode" and num.isdigit():
            ep = int(num)
            if not self.edit_is_current(ep):
                raise HarnessError(f"第{ep}話は、今の採用テイクで編集されていない。`animator edit {ep}` を実行する")
        p.approve(target, **extra)
        if kind == "episode":
            ledger = p.ledger()
            if int(num) not in ledger.episodes_done:
                ledger.episodes_done.append(int(num))
                p.save_ledger(ledger)
        return f"{target} を承認した"

    # ---------- 素材 ----------

    def _require_budget(self, estimate: float, what: str) -> None:
        cap, spent = self.project.config.budget.max_cost, self.project.ledger().spent
        if cap and spent + estimate > cap:
            raise HarnessError(f"{what}を作ると予算を超える（使った額 {spent:g}、見込み {estimate:g}、上限 {cap:g}）。"
                               "続けるなら、animator.yaml の budget.max_cost を人が上げる")

    def estimate(self, cut: Cut, script: Script) -> float:
        cfg = self.project.config
        chars = sum(len(l.text) for l in cut_lines(cut, script))
        video = cfg.video.unit_cost * cut.seconds if cfg.video.backend != "none" else 0.0
        return round(cfg.image.unit_cost + cfg.voice.unit_cost * chars / 1000 + video, 4)

    def card_hash(self, cut: Cut, script: Script) -> str:
        """カットの素材を決める入力すべてのハッシュ。

        絵コンテ、行の文、声、映る人物の設定と設定画、絵柄、バックエンドのどれかが変わると
        値が変わり、そのカットのテイクは古くなる。変わっていないカットは作り直さない。
        """
        p = self.project
        cfg, cast, chars = p.config, p.cast(), p.characters()
        lines = cut_lines(cut, script)
        place = p.places().get(cut.place)
        data = {
            "cut": cut.model_dump(),
            "lines": [[l.id, l.kind, l.who, l.text] for l in lines],
            "voices": [cast.narrator if l.kind == "ナレーション" else cast.voices.get(l.who, "") for l in lines],
            "people": [chars[c].model_dump() for c in cut.characters if c in chars],
            "sheets": [sha256_file(p.sheet_path(c)) for c in cut.characters if p.sheet_path(c).exists()],
            "place": place.model_dump() if place else None,
            "look": p.look(), "format": cfg.format.model_dump(),
            "backends": [[m.backend, m.model, m.command] for m in (cfg.image, cfg.voice, cfg.video)],
        }
        return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

    def _gate_shoot(self, cut_id: str) -> tuple[Cut, Script]:
        p = self.project
        ep, _ = cut_key(cut_id)
        p.require_source()
        p.require_approved("plan", "企画")
        p.require_approved("bible", "設定とシリーズ構成")
        p.require_approved("cast", "配役と設定画")
        p.require_approved(f"script:{ep}", f"第{ep}話の脚本")
        p.require_approved(f"board:{ep}", f"第{ep}話の絵コンテ")
        script, board = p.script(ep), p.board(ep)
        self._require_no_errors(check_board(p, script, board), f"第{ep}話の絵コンテ")
        cut = next((c for c in board.cuts if c.id == cut_id), None)
        if not cut:
            raise HarnessError(f"カット {cut_id} が絵コンテにない")
        return cut, script

    def fresh_take(self, cut: Cut, script: Script) -> int | None:
        """今の絵コンテで作ったテイクのうち、いちばん新しいもの。"""
        h = self.card_hash(cut, script)
        nums = [n for n in self.project.take_numbers(cut.id) if self.project.take_meta(cut.id, n).get("card_hash") == h]
        return nums[-1] if nums else None

    def is_accepted(self, cut: Cut, script: Script) -> bool:
        rec = self.project.ledger().adopted.get(cut.id)
        return bool(rec) and rec.card_hash == self.card_hash(cut, script) \
            and (self.project.take_dir(cut.id, rec.take) / "take.yaml").exists()

    def shoot(self, cut_id: str, redo: bool = False) -> dict:
        """カットの素材（絵、声、動画）を作り、点検する。"""
        p = self.project
        cut, script = self._gate_shoot(cut_id)
        if self.fresh_take(cut, script) and not redo:
            raise HarnessError(f"{cut_id} には、今の絵コンテで作ったテイクがある。採用するなら `animator accept {cut_id}`、"
                               "同じ内容でもう1回作るなら --redo（金がかかる）")
        nums = p.take_numbers(cut_id)
        limit = p.config.budget.max_takes_per_cut
        if len(nums) >= limit:
            raise HarnessError(f"{cut_id} のテイクが上限（{limit} 回）に達した。絵コンテを見直すか、"
                               "animator.yaml の budget.max_takes_per_cut を人が上げる")
        self._require_budget(self.estimate(cut, script), cut_id)
        n = (nums[-1] if nums else 0) + 1
        d = p.take_dir(cut_id, n)
        shutil.rmtree(d, ignore_errors=True)  # 途中で失敗したテイクの残り
        cfg, cast = p.config, p.cast()
        fmt, cost = cfg.format, 0.0

        prompt = ctx.frame_prompt(p, cut, script, self._prompt("frame")[1])
        p.write(d / "prompt.md", prompt + "\n")
        refs = [p.sheet_path(c) for c in cut.characters]
        self.media.image.image(prompt=prompt, refs=refs, out=d / "frame.png", width=fmt.width, height=fmt.height)
        p.spend(f"{cut_id} take{n} 絵", cfg.image.unit_cost)
        cost += cfg.image.unit_cost
        for l in cut_lines(cut, script):
            voice = cast.narrator if l.kind == "ナレーション" else cast.voices.get(l.who, "")
            self.media.voice.speak(text=l.text, voice=voice, out=d / f"{l.id}.wav")
            c = cfg.voice.unit_cost * len(l.text) / 1000
            p.spend(f"{cut_id} take{n} 声 {l.id}", c)
            cost += c
        if self.media.video:
            self.media.video.clip(prompt=prompt, frame=d / "frame.png", seconds=cut.seconds, out=d / "clip.mp4",
                                  width=fmt.width, height=fmt.height, fps=fmt.fps)
            c = cfg.video.unit_cost * cut.seconds
            p.spend(f"{cut_id} take{n} 動画", c)
            cost += c

        verdict = self._review_take(cut, script, n)
        p.save_yaml(d / "take.yaml", {"cut": cut_id, "take": n, "card_hash": self.card_hash(cut, script),
                                      "cost": round(cost, 4), "at": now(), **verdict})
        return {"cut": cut_id, "take": n, "cost": round(cost, 4), **verdict}

    def _review_take(self, cut: Cut, script: Script, n: int) -> dict:
        """機械検査と絵の批評。結果を保存して判定を返す。"""
        p = self.project
        cfg, d = p.config, p.take_dir(cut.id, n)
        blockers: list[str] = []
        facts: list[str] = []

        from PIL import Image
        try:
            with Image.open(d / "frame.png") as img:
                w, h = img.size
            facts.append(f"絵：{w}×{h}")
            if abs(w / h - cfg.format.width / cfg.format.height) > 0.02:
                blockers.append(f"絵の縦横比が違う（{w}×{h}、指定は {cfg.format.width}×{cfg.format.height}）")
        except OSError:
            blockers.append("絵のファイルを画像として開けない")

        durs = [ed.duration(d / f"{l.id}.wav") for l in cut_lines(cut, script)]
        empty = [l.id for l, s in zip(cut_lines(cut, script), durs) if s < 0.05]
        if empty:
            # 失敗しても終了コード 0 で空のファイルを書く音声合成がある
            blockers.append(f"声が空（長さ 0 秒）: {'、'.join(empty)}")
        _, end = ed.voice_timing(durs, cfg.speech.lead, cfg.speech.gap)
        facts.append(f"声：{len(durs)} 行、終わりは {end:.1f} 秒（尺 {cut.seconds:g} 秒）")
        if end > cut.seconds + 0.05:
            blockers.append(f"声が尺に収まらない（声の終わり {end:.1f} 秒、尺 {cut.seconds:g} 秒）。絵コンテの尺を直す")
        if self.media.video:
            length = ed.duration(d / "clip.mp4")
            facts.append(f"動画：{length:.1f} 秒")
            if length < cut.seconds - 0.5:
                blockers.append(f"動画が尺より短い（動画 {length:.1f} 秒、尺 {cut.seconds:g} 秒）")

        critique = Critique()
        if "visual" not in cfg.critics:
            facts.append("絵の批評：設定で外している")
        elif cfg.image.backend == "slate":
            facts.append("絵の批評：仮の絵（slate）なので省いた")
        else:
            names = p.characters()
            sheets = [c for c in cut.characters if p.sheet_path(c).exists()]
            critique = self._call("critic_visual", "critic_visual",
                                  ctx.visual_context(p, cut, script, [names[c].name for c in sheets]), schema=Critique,
                                  images=[d / "frame.png", *[p.sheet_path(c) for c in sheets]])
            blockers += [f"[絵] {i.problem}" for i in critique.issues if i.severity == "重大"]
        minor = sum(1 for i in critique.issues if i.severity == "軽微")

        L = [f"# {cut.id} テイク {n} の点検", "", "- 判定：" + (f"重大な指摘 {len(blockers)} 件" if blockers else "重大な指摘なし"), ""]
        if blockers:
            L += ["## 重大", ""] + [f"- {x}" for x in blockers] + [""]
        L += ["## 機械検査", ""] + [f"- {x}" for x in facts] + ["", "## 絵の批評", "", critique.summary or "なし", ""]
        L += [f"- **{i.severity}** {i.problem}" + (f" → {i.suggestion}" if i.suggestion else "") for i in critique.issues]
        p.write(d / "review.md", "\n".join(L) + "\n")
        return {"blockers": blockers, "minor": minor}

    def accept(self, cut_id: str, force: bool = False, reason: str = "") -> int:
        p = self.project
        cut, script = self._gate_shoot(cut_id)
        n = self.fresh_take(cut, script)
        if n is None:
            raise HarnessError(f"{cut_id} には、今の絵コンテで作ったテイクがない。`animator shoot {cut_id}` で作る")
        blockers = p.take_meta(cut_id, n).get("blockers") or []
        if blockers and not force:
            raise HarnessError(
                f"{cut_id} のテイク {n} には重大な指摘が残っている\n" + "\n".join(f"  - {x}" for x in blockers)
                + f"\n作り直すなら `animator shoot {cut_id} --redo`、"
                  f"承知のうえで採用するなら `animator accept {cut_id} --force --reason \"...\"`")
        if blockers and not reason:
            raise HarnessError("--force で採用するときは --reason で理由を残す")
        ledger = p.ledger()
        ledger.adopted[cut_id] = Adopted(take=n, card_hash=self.card_hash(cut, script), forced=bool(blockers),
                                         reason=reason, at=now())
        p.save_ledger(ledger)
        return n

    # ---------- 編集 ----------

    def _edit_record(self, ep: int) -> Path:
        return self.project.episode_path(ep).with_name(f"EP{ep:02d}_edit.yaml")

    def edit_is_current(self, ep: int) -> bool:
        """今の採用テイクでつないだ動画があるか。"""
        p = self.project
        rec_path = self._edit_record(ep)
        if not (rec_path.exists() and p.episode_path(ep).exists() and p.board_path(ep).exists()):
            return False
        script, board, adopted = p.script(ep), p.board(ep), p.ledger().adopted
        if not all(self.is_accepted(c, script) for c in board.cuts):
            return False
        rec = yaml.safe_load(rec_path.read_text(encoding="utf-8")) or {}
        return rec.get("takes") == {c.id: adopted[c.id].take for c in board.cuts}

    def edit(self, ep: int) -> dict:
        p = self.project
        if not p.board_path(ep).exists():
            raise HarnessError(f"第{ep}話の絵コンテがない")
        board = p.board(ep)
        _, script = self._gate_shoot(board.cuts[0].id) if board.cuts else (None, p.script(ep))
        pending = [c.id for c in board.cuts if not self.is_accepted(c, script)]
        if pending:
            raise HarnessError(f"まだ採用されていないカットがある: {'、'.join(pending[:8])}"
                               + (f" ほか {len(pending) - 8}" if len(pending) > 8 else ""))
        cfg, adopted = p.config, p.ledger().adopted
        out = p.episode_path(ep)
        work = out.parent / ".work" / f"EP{ep:02d}"
        shutil.rmtree(work, ignore_errors=True)
        t, parts, subs, rows = 0.0, [], [], []
        for c in board.cuts:
            d = p.take_dir(c.id, adopted[c.id].take)
            clip = d / "clip.mp4"
            seg = ed.Segment(cut_id=c.id, seconds=c.seconds, frame=d / "frame.png",
                             clip=clip if clip.exists() else None,
                             voices=[(d / f"{l.id}.wav", l.text) for l in cut_lines(c, script)])
            seconds, cut_subs = ed.render_segment(seg, work / f"{c.id}.mp4", width=cfg.format.width,
                                                  height=cfg.format.height, fps=cfg.format.fps,
                                                  lead=cfg.speech.lead, gap=cfg.speech.gap)
            subs += [(t + a, t + b, text) for a, b, text in cut_subs]
            rows.append({"cut": c.id, "take": adopted[c.id].take, "start": round(t, 3), "seconds": round(seconds, 3),
                         "extended": seconds > c.seconds + 0.01})
            parts.append(work / f"{c.id}.mp4")
            t += seconds
        ed.concat(parts, out)
        shutil.rmtree(out.parent / ".work", ignore_errors=True)
        p.write(out.with_suffix(".srt"), ed.srt(subs))
        p.save_yaml(self._edit_record(ep), {"episode": ep, "seconds": round(ed.duration(out), 3),
                                            "planned": round(sum(c.seconds for c in board.cuts), 3),
                                            "takes": {r["cut"]: r["take"] for r in rows}, "cuts": rows})
        return {"path": out, "seconds": round(t, 1), "extended": [r["cut"] for r in rows if r["extended"]]}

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
        if any(not p.sheet_path(c).exists() for c in p.characters()):
            return "cast", "", "人物の設定画を作る"
        if p.approval_state("cast") != "承認済み":
            return "human", "approve cast", "設定画（assets/characters/）を確かめ、cast.yaml に声を割り当てて承認する"
        done = p.ledger().episodes_done
        for e in p.series().episodes:
            ep = e.num
            if ep in done and p.approval_state(f"episode:{ep}") == "承認済み":
                continue
            if not p.script_path(ep).exists():
                return "script", str(ep), f"第{ep}話の脚本を作る"
            if p.approval_state(f"script:{ep}") != "承認済み":
                return "human", f"approve script:{ep}", f"第{ep}話の脚本（scripts/）と点検を確かめ、直して承認する"
            if not p.board_path(ep).exists():
                return "board", str(ep), f"第{ep}話の絵コンテを作る"
            if p.approval_state(f"board:{ep}") != "承認済み":
                return "human", f"approve board:{ep}", f"第{ep}話の絵コンテ（boards/）を確かめ、直して承認する"
            script = p.script(ep)
            for c in p.board(ep).cuts:
                if self.is_accepted(c, script):
                    continue
                if self.fresh_take(c, script) is None:
                    return "shoot", c.id, f"{c.id} の素材を作る"
                return "accept", c.id, f"{c.id} のテイクを確かめ、採用するか作り直す"
            if not self.edit_is_current(ep):
                return "edit", str(ep), f"第{ep}話を編集する"
            return "human", f"approve episode:{ep}", f"第{ep}話の動画（episodes/）を通して見て、承認する"
        return "done", "", "全話ができた。`animator export` で書き出す"

    def export(self) -> list[Path]:
        p = self.project
        title = p.plan().title or "anime"
        out = []
        for ep in sorted(p.ledger().episodes_done):
            if p.approval_state(f"episode:{ep}") != "承認済み":
                continue
            for src in (p.episode_path(ep), p.episode_path(ep).with_suffix(".srt")):
                dst = p.root / "export" / f"{title}_第{ep}話{src.suffix}"
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(src, dst)
                out.append(dst)
        if not out:
            raise HarnessError("承認した話がまだない")
        return out
