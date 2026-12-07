from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from typing import Protocol, TypeVar

from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)


class LLMError(Exception):
    """モデル呼び出しの失敗。"""


class Refused(LLMError):
    """モデルが内容を理由に断った。言い換えて再試行せず、人に知らせる。"""


@dataclass
class Reply:
    text: str
    model: str = ""
    usage: dict = field(default_factory=dict)


class Backend(Protocol):
    name: str

    def complete(self, *, role: str, model: str, effort: str, system: str, user: str,
                 schema: dict | None = None, max_tokens: int = 32000,
                 web: bool = False, images: list | None = None) -> Reply:
        """1回の呼び出し。schema があれば、その JSON Schema に合う JSON を text で返す。

        images は、絵の批評のときに見せる画像ファイルのパス。user の文面の中では
        「画像1」「画像2」と、渡した順の番号で呼ぶ。
        """
        ...


def strict_schema(model: type[BaseModel]) -> dict:
    """pydantic の JSON Schema を、構造化出力が受け付ける形に直す。

    すべてのオブジェクトで additionalProperties を false にし、全プロパティを required にする。
    既定値や字数の制約など、受け付けられないキーは落とす。
    """
    schema = copy.deepcopy(model.model_json_schema())
    drop = {"default", "title", "minLength", "maxLength", "minimum", "maximum", "pattern", "minItems", "maxItems"}

    def walk(node):
        if isinstance(node, dict):
            for k in list(node):
                if k in drop:
                    del node[k]
            if node.get("type") == "object" and "properties" in node:
                node["additionalProperties"] = False
                node["required"] = list(node["properties"])
            for k, v in node.items():
                if k in ("properties", "$defs") and isinstance(v, dict):
                    # ここのキーは項目名や型名（title という名前の項目もある）。消さずに中身だけたどる
                    for sub in v.values():
                        walk(sub)
                else:
                    walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(schema)
    return schema


def extract_json(text: str) -> str:
    """コードフェンスや前置きが付いていても、JSON の本体を取り出す。"""
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else t
        t = t.rsplit("```", 1)[0]
    start, end = t.find("{"), t.rfind("}")
    return t[start:end + 1] if start != -1 and end > start else t


def parse_reply(text: str, model: type[T]) -> T:
    try:
        return model.model_validate(json.loads(extract_json(text)))
    except (json.JSONDecodeError, ValidationError) as e:
        raise LLMError(f"モデルの出力が {model.__name__} の形式に合わない: {e}") from e
