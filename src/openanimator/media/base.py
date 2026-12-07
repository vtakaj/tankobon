from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


class MediaError(Exception):
    """素材づくりの失敗。"""


class ImageBackend(Protocol):
    name: str

    def image(self, *, prompt: str, refs: list[Path], out: Path, width: int, height: int) -> None:
        """prompt の絵を out（PNG）に書く。refs は人物の設定画。"""
        ...


class VoiceBackend(Protocol):
    name: str

    def speak(self, *, text: str, voice: str, out: Path) -> None:
        """text を voice の声で読み、out（WAV）に書く。"""
        ...


class VideoBackend(Protocol):
    name: str

    def clip(self, *, prompt: str, frame: Path, seconds: float, out: Path,
             width: int, height: int, fps: int) -> None:
        """frame の絵を始まりにした seconds 秒の動画を、out（MP4）に書く。"""
        ...


@dataclass
class Media:
    image: ImageBackend
    voice: VoiceBackend
    video: VideoBackend | None  # None なら動画を作らず、止め絵のまま編集する
