"""Claude Code（claude コマンド）の非対話モードを使うバックエンド。

API キーがなくても、Claude Code にログインしていれば使える。ツールはすべて切り、
1回の問い合わせに1回の返答だけを受け取る。絵の批評のときだけ、渡した画像を読む
Read ツールを許す。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from .base import LLMError, Refused, Reply


class ClaudeCliBackend:
    name = "claude-cli"

    def __init__(self, timeout: int = 1800):
        self.timeout = timeout

    def complete(self, *, role: str, model: str, effort: str, system: str, user: str,
                 schema: dict | None = None, max_tokens: int = 32000, web: bool = False,
                 images: list | None = None) -> Reply:
        cmd = ["claude", "-p", "--model", model, "--effort", effort,
               "--output-format", "json", "--no-session-persistence",
               "--strict-mcp-config",  # 利用者の MCP サーバーを読み込ませない
               "--system-prompt", system,
               "--tools", "Read" if images else ""]
        if images:
            cmd += ["--allowedTools", "Read"]
        if schema:
            cmd += ["--json-schema", json.dumps(schema, ensure_ascii=False)]
        # 作業フォルダの CLAUDE.md などを読み込ませないよう、空のフォルダで実行する
        with tempfile.TemporaryDirectory() as cwd:
            if images:
                # 画像は空のフォルダに写し、ファイル名で読ませる。作品フォルダの中は見せない
                names = []
                for i, path in enumerate(images, 1):
                    name = f"image{i}{Path(path).suffix}"
                    shutil.copy(path, Path(cwd) / name)
                    names.append(f"画像{i}：{name}")
                user = ("最初に、次の画像ファイルを Read ツールですべて読んでください。\n"
                        + "\n".join(names) + "\n\n" + user)
            try:
                proc = subprocess.run(cmd, input=user, capture_output=True, text=True,
                                      timeout=self.timeout, cwd=cwd)
            except FileNotFoundError as e:
                raise LLMError("claude コマンドが見つからない") from e
            except subprocess.TimeoutExpired as e:
                raise LLMError(f"claude コマンドが {self.timeout} 秒で終わらなかった") from e
        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError:
            tail = (proc.stderr or proc.stdout or "").strip()[-500:]
            raise LLMError(f"claude コマンドが失敗した（終了コード {proc.returncode}）: {tail}") from None
        if isinstance(data, list):  # 版によってはイベントの配列で返る
            data = next((d for d in reversed(data) if isinstance(d, dict) and d.get("type") == "result"), {})
        if data.get("stop_reason") == "refusal":
            raise Refused("モデルが断った")
        if data.get("is_error"):
            raise LLMError(f"claude コマンドがエラーを返した: {str(data.get('result'))[:500]}")
        structured = data.get("structured_output")
        text = json.dumps(structured, ensure_ascii=False) if structured is not None else (data.get("result") or "")
        if not text.strip():
            raise LLMError("claude コマンドの返答が空だった")
        used = next(iter(data.get("modelUsage") or {}), model)
        return Reply(text=text, model=used, usage=data.get("usage") or {})
