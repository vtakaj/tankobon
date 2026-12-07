"""絵づくり。バックエンドを差し替えられる。"""
from __future__ import annotations

from .base import ImageBackend, MediaError
from .command import CommandBackend
from .local import SlateImage

__all__ = ["MediaError", "ImageBackend", "make_image_backend"]


def make_image_backend(config) -> ImageBackend:
    """tankobon.yaml の image からバックエンドを作る。"""
    img = config.image
    if img.backend == "slate":
        return SlateImage(config.page.font)
    if img.backend == "command":
        return CommandBackend(img.command, img.model)
    raise MediaError(f"image.backend の指定が分からない: {img.backend}（slate / command）")
