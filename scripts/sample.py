"""偽のモデルと仮の絵で、見本の作品を取込から epub まで通す。

紙面（layout.py）や epub（epubout.py）を直したら、これで作ったページを目で見る。
使い方: uv run python scripts/sample.py [出力先]   既定は out/sample
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

import conftest as c  # noqa: E402

from tankobon.cli import main  # noqa: E402
from tankobon.pipeline import Harness  # noqa: E402
from tankobon.project import Project  # noqa: E402


def build(out: Path) -> Path:
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    root = out / "work"
    main(["new", str(root), "--epub", str(c.make_epub(out / "book.epub"))])
    (root / "plan.yaml").write_text(c.PLAN, encoding="utf-8")
    (root / "look.md").write_text(c.LOOK, encoding="utf-8")
    h = Harness(Project(root), backend=c.fake_backend())
    h.approve("plan"); h.bible(); h.approve("bible"); h.sheets(); h.approve("sheets")
    for ep in (1, 2):
        h.make_script(ep); h.approve(f"script:{ep}"); h.make_name(ep); h.approve(f"name:{ep}")
        for k, _ in h.komas(ep):
            h.draw(k.id); h.accept(k.id)
        h.bind(ep); h.approve(f"episode:{ep}")
    return h.export()["path"]


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "out" / "sample"
    path = build(out.resolve())
    print(f"epub: {path}")
    print(f"ページ: {out / 'work' / 'pages'}")
