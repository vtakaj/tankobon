"""素材づくり（画像、声、動画）。バックエンドを差し替えられる。"""
from __future__ import annotations

from .base import ImageBackend, Media, MediaError, VideoBackend, VoiceBackend
from .command import CommandBackend
from .local import SayVoice, SilenceVoice, SlateImage

__all__ = ["Media", "MediaError", "ImageBackend", "VoiceBackend", "VideoBackend", "make_media"]


def make_media(config) -> Media:
    """animator.yaml の image / voice / video からバックエンドを作る。"""
    img, voice, video = config.image, config.voice, config.video
    if img.backend == "slate":
        image = SlateImage()
    elif img.backend == "command":
        image = CommandBackend("image", img.command, img.model)
    else:
        raise MediaError(f"image.backend の指定が分からない: {img.backend}（slate / command）")

    if voice.backend == "silence":
        speaker = SilenceVoice(config.speech.chars_per_sec)
    elif voice.backend == "say":
        speaker = SayVoice()
    elif voice.backend == "command":
        speaker = CommandBackend("voice", voice.command, voice.model)
    else:
        raise MediaError(f"voice.backend の指定が分からない: {voice.backend}（silence / say / command）")

    if video.backend == "none":
        clip = None
    elif video.backend == "command":
        clip = CommandBackend("video", video.command, video.model)
    else:
        raise MediaError(f"video.backend の指定が分からない: {video.backend}（none / command）")
    return Media(image=image, voice=speaker, video=clip)
