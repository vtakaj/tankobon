"""Anthropic API（公式 SDK）を使うバックエンド。"""
from __future__ import annotations

import base64
import mimetypes
from pathlib import Path

import anthropic

from .base import LLMError, Refused, Reply

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicBackend:
    name = "anthropic"

    def __init__(self, refusal_fallback: bool = True):
        self.client = anthropic.Anthropic()
        self.refusal_fallback = refusal_fallback

    def complete(self, *, role: str, model: str, effort: str, system: str, user: str,
                 schema: dict | None = None, max_tokens: int = 32000, web: bool = False,
                 images: list | None = None) -> Reply:
        output_config: dict = {"effort": effort}
        if schema:
            output_config["format"] = {"type": "json_schema", "schema": schema}
        params: dict = dict(
            model=model,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": _content(user, images)}],
            output_config=output_config,
            # 資料は呼び出しごとに同じ並びで先頭に置くので、キャッシュが効く
            cache_control={"type": "ephemeral"},
        )
        if web:
            params["tools"] = [{"type": "web_search_20260209", "name": "web_search", "max_uses": 8}]
        try:
            # 長い出力でも時間切れにならないよう、常にストリーミングで受ける
            if self.refusal_fallback:
                # 内容の判定で断られたとき、API 側で別のモデルに回してもらう
                stream_ctx = self.client.beta.messages.stream(
                    **params, betas=[FALLBACK_BETA], fallbacks="default")
            else:
                stream_ctx = self.client.messages.stream(**params)
            with stream_ctx as stream:
                msg = stream.get_final_message()
        except anthropic.AuthenticationError as e:
            raise LLMError("API の認証に失敗した。ANTHROPIC_API_KEY を確かめる") from e
        except anthropic.NotFoundError as e:
            raise LLMError(f"モデル {model} が見つからない。animator.yaml の models を確かめる") from e
        except anthropic.BadRequestError as e:
            raise LLMError(f"API がリクエストを受け付けなかった: {e.message}") from e
        except anthropic.RateLimitError as e:
            raise LLMError("API の利用上限に達した。時間をおいて同じコマンドをやり直す") from e
        except anthropic.APIStatusError as e:
            raise LLMError(f"API のエラー（{e.status_code}）: {e.message}") from e
        except anthropic.APIConnectionError as e:
            raise LLMError("API に接続できなかった。ネットワークを確かめる") from e

        if msg.stop_reason == "refusal":
            detail = getattr(msg, "stop_details", None)
            why = getattr(detail, "explanation", None) or getattr(detail, "category", None) or ""
            raise Refused(f"モデルが断った {why}".strip())
        if msg.stop_reason == "max_tokens":
            raise LLMError("出力が上限で切れた。話を短く分けるか、max_tokens を上げる")
        text = "".join(b.text for b in msg.content if b.type == "text")
        usage = msg.usage.to_dict() if msg.usage else {}
        return Reply(text=text, model=msg.model, usage=usage)


def _content(user: str, images: list | None):
    """画像があれば、画像を先、文面を最後に並べる。"""
    if not images:
        return user
    blocks: list[dict] = []
    for i, path in enumerate(images, 1):
        path = Path(path)
        media = mimetypes.guess_type(path.name)[0] or "image/png"
        data = base64.standard_b64encode(path.read_bytes()).decode()
        blocks.append({"type": "text", "text": f"画像{i}"})
        blocks.append({"type": "image", "source": {"type": "base64", "media_type": media, "data": data}})
    blocks.append({"type": "text", "text": user})
    return blocks
