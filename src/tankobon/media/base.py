from __future__ import annotations

from pathlib import Path
from typing import Protocol


class MediaError(Exception):
    """絵づくりの失敗。"""


class ImageBackend(Protocol):
    name: str

    def image(self, *, prompt: str, refs: list[Path], out: Path, width: int, height: int) -> None:
        """prompt の絵を out（PNG）に書く。refs は人物のキャラクター表。"""
        ...
