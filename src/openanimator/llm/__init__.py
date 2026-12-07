"""モデル呼び出し。バックエンドを差し替えられる。"""
from __future__ import annotations

import os
import shutil

from .base import Backend, LLMError, Refused
from .fake import FakeBackend

__all__ = ["Backend", "LLMError", "Refused", "FakeBackend", "make_backend"]


def make_backend(name: str, *, refusal_fallback: bool = True) -> Backend:
    """設定の backend からバックエンドを作る。

    auto は、API の認証情報があれば anthropic、なければ claude CLI を選ぶ。
    """
    if name == "auto":
        if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
            name = "anthropic"
        elif shutil.which("claude"):
            name = "claude-cli"
        else:
            raise LLMError("モデルを呼ぶ手段がない。ANTHROPIC_API_KEY を設定するか、Claude Code（claude コマンド）を入れる")
    if name == "anthropic":
        from .anthropic_backend import AnthropicBackend
        return AnthropicBackend(refusal_fallback=refusal_fallback)
    if name == "claude-cli":
        from .claude_cli import ClaudeCliBackend
        return ClaudeCliBackend()
    if name == "fake":
        return FakeBackend()
    raise LLMError(f"backend の指定が分からない: {name}（auto / anthropic / claude-cli / fake）")
