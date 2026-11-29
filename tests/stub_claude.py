#!/usr/bin/env python3
"""Claude Code の代用品。テスト用です。

事前確認で確かめた、本物の動作をまねます。
- --session-id は、会話の記録がすでにあると失敗する。
- --resume は、会話の記録がないと失敗する。
- 標準入力の1行ごとに、答えた指示の識別子を付けた完了の出力を返す。
"""

import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
config = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / "stub"
config.mkdir(parents=True, exist_ok=True)

if "--session-id" in args:
    conversation = args[args.index("--session-id") + 1]
    history = config / f"{conversation}.jsonl"
    if history.exists():
        sys.exit(f"Error: Session ID {conversation} is already in use.")
else:
    conversation = args[args.index("--resume") + 1]
    history = config / f"{conversation}.jsonl"
    if not history.exists():
        sys.exit(f"No conversation found with session ID: {conversation}")

for line in sys.stdin:
    message = json.loads(line)
    text = message["message"]["content"][0]["text"]
    if "EXIT" in text:
        sys.exit(3)
    with open(history, "a", encoding="utf-8") as file:
        file.write(json.dumps(text) + "\n")
    count = len(history.read_text(encoding="utf-8").splitlines())
    print(json.dumps({"type": "assistant", "message": {"content": []}}), flush=True)
    print(
        json.dumps(
            {
                "type": "result",
                "is_error": "FAIL" in text,
                "result": f"echo[{count}]: {text}",
                "user_message_uuids": [message["uuid"]],
                "num_turns": 2,
                "total_cost_usd": 0.01,
                "usage": {
                    "input_tokens": 10 * count,
                    "output_tokens": 5,
                    "cache_read_input_tokens": 0,
                    "cache_creation_input_tokens": "many",
                    "service_tier": "standard",
                },
            }
        ),
        flush=True,
    )
