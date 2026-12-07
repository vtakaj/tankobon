"""外のサービスを呼ばないバックエンド。金がかからない。

- slate：カットの情報を文字で描いた仮の絵。絵コンテ動画（V コン）用
- silence：行の長さぶんの無音。尺の確認用
- say：macOS の say コマンドの声。仮の声
"""
from __future__ import annotations

import re
import shutil
import subprocess
import textwrap
import wave
from pathlib import Path

from .base import MediaError

FONTS = (
    "/System/Library/Fonts/ヒラギノ角ゴシック W3.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/ipafont-gothic/ipag.ttf",
    "C:/Windows/Fonts/meiryo.ttc",
)


def _font(size: int):
    from PIL import ImageFont
    for path in FONTS:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default()


class SlateImage:
    name = "slate"

    def image(self, *, prompt: str, refs: list[Path], out: Path, width: int, height: int) -> None:
        from PIL import Image, ImageDraw
        # 文面のうち、カットの情報（最後の <カット> か <人物> の中身）だけを描く
        m = re.findall(r"<(カット|人物)>\n(.*?)\n</\1>", prompt, re.S)
        body = m[-1][1] if m else prompt
        img = Image.new("RGB", (width, height), (28, 30, 36))
        draw = ImageDraw.Draw(img)
        size = max(14, height // 26)
        font = _font(size)
        margin, y = width // 20, height // 14
        draw.rectangle([margin // 2, margin // 2, width - margin // 2, height - margin // 2], outline=(110, 114, 126), width=2)
        per_line = max(10, (width - margin * 2) // size)
        for raw in body.splitlines():
            for line in textwrap.wrap(raw, per_line) or [""]:
                if y > height - margin - size:
                    break
                draw.text((margin, y), line, font=font, fill=(232, 232, 226))
                y += int(size * 1.5)
        out.parent.mkdir(parents=True, exist_ok=True)
        img.save(out, "PNG")


class SilenceVoice:
    name = "silence"

    def __init__(self, chars_per_sec: float = 6.0):
        self.cps = chars_per_sec

    def speak(self, *, text: str, voice: str, out: Path) -> None:
        rate = 24000
        seconds = max(0.2, len(re.sub(r"\s", "", text)) / self.cps)
        out.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(out), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(b"\x00\x00" * int(rate * seconds))


class SayVoice:
    name = "say"

    def speak(self, *, text: str, voice: str, out: Path) -> None:
        if not shutil.which("say"):
            raise MediaError("say コマンドがない（macOS だけで使える）。animator.yaml の voice.backend を変える")
        out.parent.mkdir(parents=True, exist_ok=True)
        cmd = ["say", "-o", str(out), "--data-format=LEI16@24000"]
        if voice:
            cmd += ["-v", voice]
        proc = subprocess.run([*cmd, "--", text], capture_output=True, text=True)
        if proc.returncode != 0 or not out.exists():
            raise MediaError(f"say コマンドが失敗した: {proc.stderr.strip()[:300]}")
