"""外のコマンドに絵を作らせるバックエンド。

画像の生成サービスは種類が多く、入れ替わりも早い。tankobon はサービスごとの
呼び出しを抱え込まず、「文面のファイルを受け取り、決まった場所に PNG を書くコマンド」を
呼ぶ。コマンドは利用者が用意する。

tankobon.yaml の image.command に書けるもの：

  {prompt_file}  文面を書いたファイル
  {out}          絵を書く場所（PNG）
  {refs}         人物のキャラクター表のパス（カンマ区切り）
  {width} {height} {model}
"""
from __future__ import annotations

import shlex
import subprocess
import tempfile
from pathlib import Path

from .base import MediaError


class CommandBackend:
    name = "command"

    def __init__(self, command: str, model: str = "", timeout: int = 1800):
        if not command.strip():
            raise MediaError("tankobon.yaml の image.command が空。backend を command にするなら、実行するコマンドを書く")
        self.command, self.model, self.timeout = command, model, timeout

    def image(self, *, prompt: str, refs: list[Path], out: Path, width: int, height: int) -> None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.unlink(missing_ok=True)
        with tempfile.TemporaryDirectory() as tmp:
            prompt_file = Path(tmp) / "prompt.txt"
            prompt_file.write_text(prompt, encoding="utf-8")
            fill = {"prompt_file": str(prompt_file), "out": str(out), "refs": ",".join(str(r) for r in refs),
                    "width": str(width), "height": str(height), "model": self.model}
            try:
                # 値はコマンドを単語に分けたあとで埋める。文面にシェルの記号があっても解釈されない
                cmd = [part.format(**fill) for part in shlex.split(self.command)]
            except (KeyError, IndexError, ValueError) as e:
                raise MediaError(f"image.command の書き方が違う: {e}") from None
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=self.timeout)
            except FileNotFoundError:
                raise MediaError(f"image.command のコマンドが見つからない: {cmd[0]}") from None
            except subprocess.TimeoutExpired:
                raise MediaError(f"image.command が {self.timeout} 秒で終わらなかった") from None
        if proc.returncode != 0:
            raise MediaError(f"image.command が失敗した（終了コード {proc.returncode}）: "
                             f"{(proc.stderr or proc.stdout).strip()[-500:]}")
        if not out.exists() or out.stat().st_size == 0:
            raise MediaError(f"image.command は終わったが、出力がない: {out}")
