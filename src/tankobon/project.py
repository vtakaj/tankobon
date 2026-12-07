"""1作品ぶんの作業フォルダ（project）の読み書き、設定、承認の記録。"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import TypeVar

import yaml
from pydantic import BaseModel, Field, ValidationError

from .models import (
    Character,
    Ledger,
    M,
    Name,
    Place,
    Plan,
    Script,
    Series,
    SourceIndex,
)

T = TypeVar("T", bound=BaseModel)
CONFIG_NAME = "tankobon.yaml"
PARA_LINE = re.compile(r"^\[(C\d{3}-P\d{3})\] (.*)$")
_LOG_LOCK = threading.Lock()


class HarnessError(Exception):
    """工程の決まりに反した操作。メッセージをそのまま利用者に見せる。"""


class PageCfg(M):
    width: int = 1600
    height: int = 2400
    margin: int = Field(90, description="紙の端から版面までの余白（px）")
    gutter_h: int = Field(30, description="左右に並ぶコマの間（px）。段の間より狭くする")
    gutter_v: int = Field(56, description="段と段の間（px）")
    frame: int = Field(5, description="コマの枠線の太さ（px）")
    font: str = Field("", description="文字のフォントのファイル。空なら、機械にある日本語のフォントを探す")
    font_size: int = 34
    column_chars: int = Field(8, description="吹き出しの1列の字数")
    mono: bool = Field(True, description="絵を白黒にしてから載せる。色が付いて返ってきた絵を、そのまま使わない")
    avoid_art: bool = Field(True, description="吹き出しを、絵の空いたところ（顔や手のないところ）へ寄せる")


class NameCfg(M):
    min_ratio: float = Field(0.75, description="ページ数が、1話のページ数のこの割合より少ないと差し戻す")
    max_ratio: float = 1.25
    max_komas: int = Field(8, description="1ページのコマ数の上限")
    max_rows: int = 4
    max_row_komas: int = 3
    max_balloon_chars: int = Field(30, description="吹き出し1つの字数の上限")
    max_koma_balloons: int = 3
    max_koma_chars: int = 60
    max_balloon_area: float = Field(0.4, description="コマの面積のうち、吹き出しが占めてよい割合")
    max_narration_ratio: float = Field(0.3, description="文字のうち、ナレーションとモノローグが占める割合の目安")


class MediaCfg(M):
    backend: str
    model: str = ""
    command: str = Field("", description="backend が command のときに実行するコマンド")
    unit_cost: float = Field(0.0, description="画像1枚あたりの額")


class BudgetCfg(M):
    max_cost: float = Field(0.0, description="絵づくりに使ってよい合計。0 なら上限なし")
    max_takes_per_koma: int = 3


class Config(M):
    language: str = "ja"
    backend: str = Field("auto", description="auto / anthropic / claude-cli / fake")
    models: dict[str, str] = Field(default_factory=lambda: {"default": "claude-opus-5-5"})
    effort: dict[str, str] = Field(default_factory=lambda: {"default": "high", "digest": "medium"})
    page: PageCfg = PageCfg()
    name: NameCfg = NameCfg()
    image: MediaCfg = MediaCfg(backend="slate")
    budget: BudgetCfg = BudgetCfg()
    critics: list[str] = Field(default_factory=lambda: ["fidelity", "editor", "visual"])
    refusal_fallback: bool = True

    def model_for(self, role: str) -> str:
        return self.models.get(role) or self.models.get("default", "claude-opus-5-5")

    def effort_for(self, role: str) -> str:
        return self.effort.get(role) or self.effort.get("default", "high")


class _Dumper(yaml.SafeDumper):
    pass


def _str_representer(dumper: yaml.SafeDumper, data: str):
    style = "|" if "\n" in data else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", data, style=style)


_Dumper.add_representer(str, _str_representer)


def dump_yaml(data) -> str:
    if isinstance(data, BaseModel):
        data = data.model_dump()
    return yaml.dump(data, Dumper=_Dumper, allow_unicode=True, sort_keys=False, width=1000)


def load_yaml(path: Path, model: type[T]) -> T:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return model.model_validate(raw)
    except FileNotFoundError:
        raise HarnessError(f"ファイルがない: {path}") from None
    except yaml.YAMLError as e:
        raise HarnessError(f"YAML として読めない: {path}\n{e}") from None
    except ValidationError as e:
        lines = [f"  - {'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in e.errors()]
        raise HarnessError(f"形式が違う: {path}\n" + "\n".join(lines)) from None


def find_root(start: Path | None = None) -> Path:
    p = (start or Path.cwd()).resolve()
    for d in [p, *p.parents]:
        if (d / CONFIG_NAME).exists():
            return d
    raise HarnessError(f"{CONFIG_NAME} が見つからない。作品のフォルダの中で実行するか、tankobon new で作る")


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Project:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.meta = self.root / ".tankobon"
        self.config = load_yaml(self.root / CONFIG_NAME, Config)

    # ---- パス ----
    @property
    def plan_path(self) -> Path: return self.root / "plan.yaml"
    @property
    def look_path(self) -> Path: return self.root / "look.md"
    @property
    def epub_path(self) -> Path: return self.root / "source" / "original.epub"
    @property
    def index_path(self) -> Path: return self.root / "source" / "index.yaml"
    @property
    def chapters_dir(self) -> Path: return self.root / "source" / "chapters"
    @property
    def digests_dir(self) -> Path: return self.root / "source" / "digests"
    @property
    def bible_dir(self) -> Path: return self.root / "bible"
    @property
    def ledger_path(self) -> Path: return self.root / "ledger.yaml"
    @property
    def cover_path(self) -> Path: return self.root / "cover.png"

    def script_path(self, ep: int) -> Path: return self.root / "scripts" / f"EP{ep:02d}.yaml"
    def name_path(self, ep: int) -> Path: return self.root / "names" / f"EP{ep:02d}.yaml"
    def sheet_path(self, char_id: str) -> Path: return self.root / "assets" / "characters" / char_id / "sheet.png"
    def take_dir(self, koma_id: str, n: int) -> Path: return self.root / "takes" / koma_id / f"take{n}"
    def pages_dir(self, ep: int) -> Path: return self.root / "pages" / f"EP{ep:02d}"
    def page_path(self, ep: int, num: int) -> Path: return self.pages_dir(ep) / f"p{num:03d}.png"

    # ---- 読み込み ----
    def plan(self) -> Plan:
        return load_yaml(self.plan_path, Plan)

    def look(self) -> str:
        return self.look_path.read_text(encoding="utf-8") if self.look_path.exists() else ""

    def index(self) -> SourceIndex:
        return load_yaml(self.index_path, SourceIndex)

    def has_source(self) -> bool:
        return self.index_path.exists()

    def chapter_text(self, chapter_id: str) -> str:
        p = self.chapters_dir / f"{chapter_id}.md"
        if not p.exists():
            raise HarnessError(f"章のファイルがない: {p}")
        return p.read_text(encoding="utf-8")

    def paragraphs(self, chapters: list[str] | None = None) -> dict[str, str]:
        """段落 ID → 本文。chapters を渡すと、その章だけ。"""
        ids = chapters if chapters is not None else [c.id for c in self.index().chapters]
        out: dict[str, str] = {}
        for cid in ids:
            for line in self.chapter_text(cid).splitlines():
                m = PARA_LINE.match(line)
                if m:
                    out[m.group(1)] = m.group(2)
        return out

    def episode_paragraphs(self, ep) -> dict[str, str]:
        """話に割り当てた範囲の段落。章を途中で分けた話は、その範囲だけ。"""
        return {i: t for i, t in self.paragraphs(ep.chapters).items() if ep.covers(i)}

    def episode_text(self, ep) -> str:
        """話に割り当てた範囲の原作。モデルに渡す。範囲の外の段落は入れない。"""
        out = []
        for cid in ep.chapters:
            lines = []
            for line in self.chapter_text(cid).splitlines():
                m = PARA_LINE.match(line)
                if not m or ep.covers(m.group(1)):
                    lines.append(line)
            out.append("\n".join(lines).strip())
        return "\n\n".join(out)

    def characters(self) -> dict[str, Character]:
        out = {}
        for p in sorted((self.bible_dir / "characters").glob("*.yaml")):
            c = load_yaml(p, Character)
            out[c.id] = c
        return out

    def places(self) -> dict[str, Place]:
        out = {}
        for p in sorted((self.bible_dir / "places").glob("*.yaml")):
            c = load_yaml(p, Place)
            out[c.id] = c
        return out

    def series(self) -> Series:
        return load_yaml(self.bible_dir / "series.yaml", Series)

    def has_bible(self) -> bool:
        return (self.bible_dir / "series.yaml").exists()

    def script(self, ep: int) -> Script:
        return load_yaml(self.script_path(ep), Script)

    def name(self, ep: int) -> Name:
        return load_yaml(self.name_path(ep), Name)

    def ledger(self) -> Ledger:
        return load_yaml(self.ledger_path, Ledger) if self.ledger_path.exists() else Ledger()

    # ---- 書き込み ----
    def write(self, path: Path, text: str) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def save_yaml(self, path: Path, data) -> Path:
        return self.write(path, dump_yaml(data))

    def save_ledger(self, ledger: Ledger) -> None:
        self.save_yaml(self.ledger_path, ledger)

    def spend(self, what: str, cost: float) -> None:
        """使った金額を台帳に足す。絵を1枚作るたびに呼ぶ（途中で失敗しても、使ったぶんは残る）。"""
        if cost <= 0:
            return
        from .models import Spend
        ledger = self.ledger()
        ledger.spends.append(Spend(what=what, cost=round(cost, 4), at=now()))
        self.save_ledger(ledger)

    # ---- 承認 ----
    # 承認は対象ファイルの内容のハッシュで記録する。承認後にファイルを書き換えると
    # ハッシュが合わなくなり、承認は無効になる（凍結の強制）。
    def target_files(self, target: str) -> list[Path]:
        if target == "source":
            return [self.index_path, *sorted(self.chapters_dir.glob("C*.md"))]
        if target == "plan":
            return [self.plan_path, self.look_path]
        if target == "bible":
            return sorted(self.bible_dir.rglob("*.yaml"))
        if target == "sheets":
            return sorted((self.root / "assets" / "characters").glob("*/sheet.png"))
        kind, _, num = target.partition(":")
        if num.isdigit():
            ep = int(num)
            if kind == "script":
                return [self.script_path(ep)]
            if kind == "name":
                return [self.name_path(ep)]
            if kind == "episode":
                return sorted(self.pages_dir(ep).glob("p*.png"))
        raise HarnessError(f"承認の対象が分からない: {target}"
                           "（plan / bible / sheets / script:話数 / name:話数 / episode:話数）")

    def hash_of(self, target: str) -> str:
        files = [p for p in self.target_files(target) if p.exists()]
        if not files:
            raise HarnessError(f"承認する対象のファイルがまだない: {target}")
        h = hashlib.sha256()
        for p in files:
            h.update(str(p.relative_to(self.root)).encode())
            h.update(p.read_bytes())
        return h.hexdigest()

    def _approvals(self) -> dict:
        p = self.meta / "approvals.yaml"
        return (yaml.safe_load(p.read_text(encoding="utf-8")) or {}) if p.exists() else {}

    def approve(self, target: str, **extra) -> None:
        data = self._approvals()
        data[target] = {"hash": self.hash_of(target), "at": now(), **extra}
        self.save_yaml(self.meta / "approvals.yaml", data)

    def approval_state(self, target: str) -> str:
        """未承認 / 承認済み / 変更あり（承認後に書き換えられた）"""
        rec = self._approvals().get(target)
        if not rec:
            return "未承認"
        try:
            return "承認済み" if rec["hash"] == self.hash_of(target) else "変更あり"
        except HarnessError:
            return "未承認"

    def require_approved(self, target: str, label: str) -> None:
        state = self.approval_state(target)
        if state == "未承認":
            raise HarnessError(f"{label}が承認されていない。内容を確かめて `tankobon approve {target}` を実行する")
        if state == "変更あり":
            raise HarnessError(f"{label}が承認のあとに書き換えられている。確かめ直して `tankobon approve {target}` を実行する")

    def require_source(self) -> None:
        """原作は取込のときに凍結する。取込のあとに章のファイルを書き換えると、先へ進めない。"""
        state = self.approval_state("source")
        if state == "未承認":
            raise HarnessError("原作がまだ取り込まれていない。`tankobon ingest` を実行する")
        if state == "変更あり":
            raise HarnessError("原作のテキストが取込のあとに書き換えられている。"
                               "`tankobon ingest --redo` で取り込み直す（原作は書き換えない）")

    # ---- テイク ----
    def take_numbers(self, koma_id: str) -> list[int]:
        d = self.root / "takes" / koma_id
        return sorted(int(p.name.removeprefix("take")) for p in d.glob("take*") if (p / "take.yaml").exists())

    def take_meta(self, koma_id: str, n: int) -> dict:
        p = self.take_dir(koma_id, n) / "take.yaml"
        return (yaml.safe_load(p.read_text(encoding="utf-8")) or {}) if p.exists() else {}

    # ---- 呼び出しの記録 ----
    # モデルに渡した文面と返ってきた文面をすべて残す。あとで「人が決めたこと」と
    # 「AI が作ったこと」を分けて説明できるようにするため。
    def log_call(self, record: dict) -> None:
        calls = self.meta / "calls"
        with _LOG_LOCK:
            calls.mkdir(parents=True, exist_ok=True)
            n = len(list(calls.glob("*.json"))) + 1
            record = {"n": n, "at": now(), **record}
            (calls / f"{n:05d}_{record.get('role', 'call')}.json").write_text(
                json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
