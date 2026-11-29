#!/usr/bin/env python3
"""Codex の代用品。テスト用です。

事前確認で確かめた、本物の動作をまねます。
- `exec` は会話を新しく作り、識別子を thread.started で知らせる。
- `exec resume <識別子>` は、会話の記録がないと失敗する。
- 指示は標準入力から読み、1件を処理して終了する。
- 会話の記録は $CODEX_HOME/sessions の下に rollout-<日時>-<識別子>.jsonl として残す。
"""

import json
import os
import sys
import uuid
from pathlib import Path

args = sys.argv[1:]
assert args[0] == "exec" and "--json" in args and args[-1] == "-", args
sessions = Path(os.environ["CODEX_HOME"]) / "sessions" / "2026" / "01" / "01"
sessions.mkdir(parents=True, exist_ok=True)

if args[1] == "resume":
    thread = args[-2]
    history = sessions / f"rollout-2026-01-01T00-00-00-{thread}.jsonl"
    if not history.exists():
        sys.exit(f"Error: thread/resume failed: no rollout found for thread id {thread}")
else:
    thread = str(uuid.uuid4())
    history = sessions / f"rollout-2026-01-01T00-00-00-{thread}.jsonl"


def emit(event: dict) -> None:
    print(json.dumps(event), flush=True)


text = sys.stdin.read()
emit({"type": "thread.started", "thread_id": thread})
with open(history, "a", encoding="utf-8") as file:
    file.write(json.dumps(text) + "\n")
count = len(history.read_text(encoding="utf-8").splitlines())
emit({"type": "turn.started"})
if "EXIT" in text:
    sys.exit(3)
if "FAIL" in text:
    emit({"type": "error", "message": "Reconnecting... 1/5"})
    emit({"type": "turn.failed", "error": {"message": f"failed[{count}]: {text}"}})
    sys.exit(1)
emit({"type": "item.completed", "item": {"id": "item_0", "type": "reasoning", "text": "..."}})
emit({"type": "item.completed", "item": {"id": "item_1", "type": "agent_message", "text": "working"}})
emit(
    {
        "type": "item.completed",
        "item": {"id": "item_2", "type": "agent_message", "text": f"echo[{count}]: {text}"},
    }
)
emit(
    {
        "type": "turn.completed",
        "usage": {
            "input_tokens": 10 * count,
            "cached_input_tokens": 0,
            "output_tokens": 5,
            "reasoning_output_tokens": "many",
        },
    }
)
