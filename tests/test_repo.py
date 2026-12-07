"""リポジトリそのものの決まりを機械で確かめる。

作品のデータではなく、コードと文書の食い違いを見る。設計の約束を文章だけにせず、破ると落ちるテストにする。
"""
from __future__ import annotations

import ast
import re
import subprocess
import zipfile
from pathlib import Path

import pytest
import yaml
from conftest import make_epub

from tankobon import epub
from tankobon.cli import build_parser
from tankobon.epub import EpubError, read_epub
from tankobon.models import Character, Place
from tankobon.project import Config

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "tankobon"

# 下の層は、上の層を読み込まない。数字が小さいほど下
LAYERS = {"models": 0, "project": 1, "epub": 2, "llm": 2, "media": 2, "layout": 3, "epubout": 3, "figure": 3,
          "checks": 4, "context": 5, "pipeline": 6, "cli": 7}


def internal_imports(path: Path) -> set[str]:
    """このファイルが読み込む、パッケージの中のモジュール（いちばん上の名前）。"""
    depth = len(path.relative_to(SRC).parts)  # 直下のファイルは 1、llm/ の中は 2
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.level == depth:  # パッケージの直下から読んでいる
            found |= {node.module.split(".")[0]} if node.module else {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("tankobon."):
            found.add(node.module.split(".")[1])
    return found


def top(path: Path) -> str:
    return path.relative_to(SRC).parts[0].removesuffix(".py")


def test_layers_only_import_downward():
    for path in SRC.rglob("*.py"):
        me = top(path)
        if me == "__init__":
            continue
        for dep in internal_imports(path) - {me}:
            assert LAYERS[dep] < LAYERS[me], f"{path.relative_to(ROOT)} が上の層の {dep} を読み込んでいる"


def test_backends_are_replaceable_and_checks_never_call_a_model():
    for path in SRC.rglob("*.py"):
        deps = internal_imports(path) - {top(path)}
        if top(path) in ("llm", "media"):       # 差し替える部品は、ハーネスの中身を知らない
            assert not deps, f"{path.relative_to(ROOT)} が {deps} を読み込んでいる"
        if top(path) in ("checks", "layout", "figure", "context", "epubout", "epub"):  # 機械の検査と組版は、モデルを呼ばない
            assert "llm" not in deps, f"{path.relative_to(ROOT)} が llm を読み込んでいる"


def test_config_template_matches_the_model():
    data = yaml.safe_load((SRC / "templates/project/tankobon.yaml").read_text(encoding="utf-8"))
    assert Config.model_validate(data) == Config()  # ひな形の値と、コードの初期値が同じ


def test_every_prompt_file_is_used():
    source = (SRC / "pipeline.py").read_text(encoding="utf-8")
    for path in (SRC / "prompts/ja").glob("*.md"):
        used = f'"{path.stem}"' in source or path.stem.removeprefix("critic_") in Config().critics  # 批評は名前を組み立てて呼ぶ
        assert used, f"prompts/ja/{path.name} を使っている工程がない"
        assert "\n---\n" in path.read_text(encoding="utf-8") or path.stem in ("koma", "sheet"), path.name


def test_readme_names_only_real_commands():
    commands = set(next(a for a in build_parser()._actions if a.dest == "cmd").choices)
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    used = set(re.findall(r"tankobon (?:tankobon )?([a-z]+)\b", readme)) - {"tankobon"}
    assert used <= commands, f"README にあるがコマンドにない: {used - commands}"
    missing = {c for c in commands if not re.search(rf"`{c}\b", readme) and f"tankobon {c}" not in readme}
    assert not missing, f"README に出てこないコマンド: {missing}"


def tracked() -> list[str]:
    try:
        out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("git の管理下にない")
    return [f for f in out.split("\n") if f and (ROOT / f).is_file()]


def test_no_epub_or_secret_is_tracked():
    bad = [f for f in tracked() if f.endswith(".epub") or Path(f).name.startswith(".env")]
    assert not bad, f"リポジトリに入れてはいけないファイル: {bad}"


def test_workflows_pin_actions_and_limit_permissions():
    for path in (ROOT / ".github/workflows").glob("*.yml"):
        text = path.read_text(encoding="utf-8")
        assert yaml.safe_load(text)["permissions"] == {"contents": "read"}, path.name
        for ref in re.findall(r"uses:\s*(\S+)", text):
            assert re.search(r"@[0-9a-f]{40}$", ref), f"{path.name}: {ref} をコミットの SHA で固定する"


def test_workflows_have_no_path_filter_and_report_the_required_check():
    """必須チェックに経路フィルターを付けると、飛ばした PR にチェックが報告されず、マージできなくなる。"""
    wf = yaml.safe_load((ROOT / ".github/workflows/check.yml").read_text(encoding="utf-8"))
    on = wf.get("on") or wf.get(True)  # YAML は on を真偽値として読む
    for event in ("push", "pull_request"):
        assert not {"paths", "paths-ignore"} & set(on[event] or {}), event
    assert "check" in wf["jobs"]  # main のルールセットが必須にしているチェックの名前


def test_nothing_personal_is_distributed():
    for f in tracked():
        path = ROOT / f
        if path.suffix in (".png", ".jpg", ".lock") or f == "tests/test_repo.py":
            continue
        text = path.read_text(encoding="utf-8")
        for bad in ("/Users/", "/home/", "~/vtakaj"):
            assert bad not in text, f"{f} に、作者の環境に固有のパス（{bad}）がある"


def test_hooks_and_scripts_are_executable():
    for f in ("scripts/check", "scripts/check-identity", "scripts/stop-hook", "hooks/pre-commit"):
        assert (ROOT / f).stat().st_mode & 0o111, f


def test_identity_check_accepts_only_noreply(tmp_path):
    """公開リポジトリの履歴に、noreply ではないアドレスを入れない。"""
    def run(email):
        env = {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_AUTHOR_NAME": "t", "GIT_COMMITTER_NAME": "t", "GIT_AUTHOR_EMAIL": email, "GIT_COMMITTER_EMAIL": email}
        return subprocess.run([str(ROOT / "scripts/check-identity")], cwd=tmp_path, env=env, capture_output=True, text=True)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    assert run("123+someone@users.noreply.github.com").returncode == 0
    r = run("someone@example.co.jp")
    assert r.returncode == 1 and "@example.co.jp" in r.stderr
    assert "someone@" not in r.stderr  # アドレスそのものは出さない（CI のログに残さない）


# ---------- 信用できない入力 ----------

@pytest.mark.parametrize("bad", ["../x", "a/b", "", "Mio", ".hidden", "a" * 33, "澪"])
def test_ids_that_become_file_names_are_restricted(bad):
    for model in (Character, Place):
        with pytest.raises(ValueError, match="ID は"):
            model(id=bad, name="x")
    assert Character(id="mio_2", name="x").id == "mio_2"


def test_oversized_epub_member_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(epub, "MAX_MEMBER", 100)
    with pytest.raises(EpubError, match="大きすぎる"):
        read_epub(make_epub(tmp_path / "big.epub"))
    monkeypatch.setattr(epub, "MAX_MEMBER", 10**7)
    monkeypatch.setattr(epub, "MAX_TOTAL", 100)
    with pytest.raises(EpubError, match="epub が大きすぎる"):
        read_epub(make_epub(tmp_path / "big2.epub"))


def test_export_file_name_cannot_leave_the_export_folder(named):
    h, p = named, named.project
    for k, _ in h.komas(1):
        h.draw(k.id)
        h.accept(k.id)
    h.bind(1)
    h.approve("episode:1")
    plan = p.plan_path.read_text(encoding="utf-8").replace('title: "岬の灯台"', 'title: "../../岬/灯台"')
    p.plan_path.write_text(plan, encoding="utf-8")
    h.approve("plan")
    for target in ("bible", "sheets", "script:1", "name:1", "episode:1"):
        if p.approval_state(target) != "承認済み":
            h.approve(target)
    out = h.export()["path"]
    assert out.parent == p.root / "export" and out.name == "_.._岬_灯台.epub"
    with zipfile.ZipFile(out) as z:
        assert "../../岬/灯台" in z.read("OEBPS/content.opf").decode()  # 題名そのものは変えない
