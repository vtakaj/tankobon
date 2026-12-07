"""編集。採用したテイクを ffmpeg でつなぎ、1話の動画と字幕を作る。モデルは呼ばない。"""
from __future__ import annotations

import shutil
import subprocess
import wave
from dataclasses import dataclass
from pathlib import Path

from .project import HarnessError


@dataclass
class Segment:
    cut_id: str
    seconds: float
    frame: Path
    clip: Path | None
    voices: list[tuple[Path, str]]  # (音声ファイル, 字幕の文)


def duration(path: Path) -> float:
    """音声や動画の長さ（秒）。WAV は自前で読み、それ以外は ffprobe に聞く。"""
    if path.suffix.lower() == ".wav":
        try:
            with wave.open(str(path), "rb") as w:
                return w.getnframes() / float(w.getframerate())
        except (wave.Error, EOFError):
            pass  # 拡張形式の WAV などは ffprobe に任せる
    if not shutil.which("ffprobe"):
        raise HarnessError("ffprobe がない。ffmpeg を入れる")
    proc = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                           "-of", "default=nw=1:nk=1", str(path)], capture_output=True, text=True)
    try:
        return float(proc.stdout.strip())
    except ValueError:
        raise HarnessError(f"長さを読めない: {path}\n{proc.stderr.strip()[:300]}") from None


def voice_timing(durations: list[float], lead: float, gap: float) -> tuple[list[float], float]:
    """行ごとの始まりの時刻と、声が終わる時刻。"""
    starts, t = [], lead
    for d in durations:
        starts.append(t)
        t += d + gap
    return starts, (t - gap if durations else 0.0)


def _ffmpeg(args: list[str]) -> None:
    if not shutil.which("ffmpeg"):
        raise HarnessError("ffmpeg がない。編集には ffmpeg が要る")
    proc = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], capture_output=True, text=True)
    if proc.returncode != 0:
        raise HarnessError(f"ffmpeg が失敗した: {proc.stderr.strip()[-800:]}")


def render_segment(seg: Segment, out: Path, *, width: int, height: int, fps: int,
                   lead: float, gap: float) -> tuple[float, list[tuple[float, float, str]]]:
    """1カットぶんの動画を作る。返すのは (実際の尺, [(始まり, 終わり, 字幕)])。

    声が尺より長いときは、声が切れないよう尺のほうを延ばす。
    """
    durs = [duration(v) for v, _ in seg.voices]
    starts, end = voice_timing(durs, lead, gap)
    seconds = max(seg.seconds, end)
    args: list[str] = []
    if seg.clip:
        args += ["-stream_loop", "-1", "-t", f"{seconds:.3f}", "-i", str(seg.clip)]
    else:
        args += ["-loop", "1", "-framerate", str(fps), "-t", f"{seconds:.3f}", "-i", str(seg.frame)]
    video = (f"[0:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
             f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps},format=yuv420p[v]")
    if seg.voices:
        for v, _ in seg.voices:
            args += ["-i", str(v)]
        parts = [f"[{i}:a]aresample=48000,adelay={int(s * 1000)}:all=1[a{i}]" for i, s in enumerate(starts, 1)]
        mix = "".join(f"[a{i}]" for i in range(1, len(starts) + 1))
        audio = ";".join(parts) + f";{mix}amix=inputs={len(starts)}:normalize=0,apad[a]"
    else:
        args += ["-f", "lavfi", "-t", f"{seconds:.3f}", "-i", "anullsrc=r=48000:cl=stereo"]
        audio = "[1:a]anull[a]"
    out.parent.mkdir(parents=True, exist_ok=True)
    _ffmpeg([*args, "-filter_complex", f"{video};{audio}", "-map", "[v]", "-map", "[a]", "-t", f"{seconds:.3f}",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-c:a", "aac", "-ar", "48000", "-ac", "2",
             str(out)])
    subs = [(s, s + d, text) for s, d, (_, text) in zip(starts, durs, seg.voices)]
    return seconds, subs


def concat(parts: list[Path], out: Path) -> None:
    listing = out.with_suffix(".txt")
    listing.write_text("".join(f"file '{p.as_posix()}'\n" for p in parts), encoding="utf-8")
    _ffmpeg(["-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(out)])
    listing.unlink()


def _stamp(t: float) -> str:
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def srt(subs: list[tuple[float, float, str]]) -> str:
    return "\n".join(f"{i}\n{_stamp(a)} --> {_stamp(b)}\n{text}\n" for i, (a, b, text) in enumerate(subs, 1))
