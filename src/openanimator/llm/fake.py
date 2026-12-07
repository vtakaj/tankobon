"""テスト用の偽バックエンド。役割ごとに決まった返答を返し、受け取った文面を記録する。"""
from __future__ import annotations

import json
from collections import defaultdict

from .base import Refused, Reply


class FakeBackend:
    name = "fake"

    def __init__(self):
        self.queues: dict[str, list] = defaultdict(list)
        self.calls: list[dict] = []

    def queue(self, role: str, *replies) -> None:
        """role への返答を順に積む。最後の1つは使い切っても繰り返し返す。"""
        self.queues[role].extend(replies)

    def complete(self, *, role: str, model: str, effort: str, system: str, user: str,
                 schema: dict | None = None, max_tokens: int = 32000, web: bool = False,
                 images: list | None = None) -> Reply:
        self.calls.append({"role": role, "model": model, "system": system, "user": user, "schema": schema,
                           "images": [str(i) for i in images or []]})
        q = self.queues.get(role)
        if not q:
            # 何も積まれていなければ、スキーマがあれば空の指摘、なければ短い文を返す
            reply = {"issues": [], "summary": "問題なし"} if schema else "（偽の返答）"
        else:
            reply = q.pop(0) if len(q) > 1 else q[0]
        if isinstance(reply, Refused):
            raise reply
        if callable(reply):
            reply = reply(user)
        text = reply if isinstance(reply, str) else json.dumps(
            reply.model_dump() if hasattr(reply, "model_dump") else reply, ensure_ascii=False)
        return Reply(text=text, model="fake", usage={})
