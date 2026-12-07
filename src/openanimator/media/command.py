"""外のコマンドに素材を作らせるバックエンド。

画像、声、動画の生成サービスは種類が多く、入れ替わりも早い。OpenAnimator は
サービスごとの呼び出しを抱え込まず、「入力のファイルを受け取り、決まった場所に
出力のファイルを書くコマンド」を呼ぶ。コマンドは利用者が用意する。

animator.yaml の command に書けるもの：

  {prompt_file}  文面を書いたファイル（画像、動画）
  {text_file}    読ませる文を書いたファイル（声）
  {out}          出力を書く場所（画像は PNG、声は WAV、動画は MP4）
  {refs}         人物の設定画のパス（カンマ区切り。画像）
  {frame}        始まりの絵（動画）
  {voice}        声の名前（声）
  {seconds} {width} {height} {fps} {model}
"""
from __future__ import annotations

import shlex
import subprocess
import tempfile
from pathlib import Path

from .base import MediaError


class CommandBackend:
    name = "command"

    def __init__(self, kind: str, command: str, model: str = "", timeout: int = 1800):
        if not command.strip():
            raise MediaError(f"animator.yaml の {kind}.command が空。backend を command にするなら、実行するコマンドを書く")
        self.kind, self.command, self.model, self.timeout = kind, command, model, timeout

    def _run(self, out: Path, **values) -> None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.unlink(missing_ok=True)
        fill = {"out": str(out), "model": self.model, **{k: str(v) for k, v in values.items()}}
        try:
            # 値はコマンドを単語に分けたあとで埋める。文面にシェルの記号があっても解釈されない
            cmd = [part.format(**fill) for part in shlex.split(self.command)]
        except (KeyError, IndexError, ValueError) as e:
            raise MediaError(f"{self.kind}.command の書き方が違う: {e}") from None
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=self.timeout)
        except FileNotFoundError:
            raise MediaError(f"{self.kind}.command のコマンドが見つからない: {cmd[0]}") from None
        except subprocess.TimeoutExpired:
            raise MediaError(f"{self.kind}.command が {self.timeout} 秒で終わらなかった") from None
        if proc.returncode != 0:
            raise MediaError(f"{self.kind}.command が失敗した（終了コード {proc.returncode}）: "
                             f"{(proc.stderr or proc.stdout).strip()[-500:]}")
        if not out.exists() or out.stat().st_size == 0:
            raise MediaError(f"{self.kind}.command は終わったが、出力がない: {out}")

    def _with_file(self, key: str, text: str, out: Path, **values) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / f"{key}.txt"
            f.write_text(text, encoding="utf-8")
            self._run(out, **{key: f}, **values)

    def image(self, *, prompt: str, refs: list[Path], out: Path, width: int, height: int) -> None:
        self._with_file("prompt_file", prompt, out, refs=",".join(str(r) for r in refs), width=width, height=height)

    def speak(self, *, text: str, voice: str, out: Path) -> None:
        self._with_file("text_file", text, out, voice=voice)

    def clip(self, *, prompt: str, frame: Path, seconds: float, out: Path,
             width: int, height: int, fps: int) -> None:
        self._with_file("prompt_file", prompt, out, frame=frame, seconds=f"{seconds:g}",
                        width=width, height=height, fps=fps)
