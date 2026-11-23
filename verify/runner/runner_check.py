#!/usr/bin/env python3
"""agentbox.claude_runner が、本物の Claude Code を期待どおりに動かせるかを確かめます。

確かめる項目は 3 つです。

  1. answer  : 指示を渡すと、その指示への答えとして完了が返る。
  2. resume  : 動かす部分を作り直しても、同じ会話を続きから再開する。
  3. command : 確認を求めずに、コマンドを実行する。

Claude Code には、仮の認証情報だけを渡します。使い方は verify-runner.sh を見てください。
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from agentbox.claude_runner import ClaudeRunner, RunnerDied  # noqa: E402
from agentbox.ports import Instruction  # noqa: E402

PLACEHOLDER = "agent-box-placeholder"


def wait(runner, timeout=180):
    deadline = time.time() + timeout
    while time.time() < deadline:
        completions = runner.poll()
        if completions:
            return completions[0]
        time.sleep(0.2)
    return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--proxy", required=True)
    parser.add_argument("--ca", required=True)
    parser.add_argument("--work-dir", required=True)
    parser.add_argument("--out-dir", required=True)
    options = parser.parse_args()

    work = Path(options.work_dir)
    home = work / "home"
    home.mkdir(parents=True, exist_ok=True)
    env = {
        "HOME": str(home),
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "TERM": "dumb",
        "HTTPS_PROXY": options.proxy,
        "NODE_EXTRA_CA_CERTS": options.ca,
        "CLAUDE_CODE_OAUTH_TOKEN": PLACEHOLDER,
    }

    def new_runner():
        return ClaudeRunner("verify", work / "workspace", work / "claude", env=env)

    summary = {}

    def record(name, title, ok, detail):
        summary[name] = {"title": title, "ok": ok, "detail": detail}

    try:
        runner = new_runner()
        runner.submit(
            Instruction(1, "e1", "Remember this word: BANANA. Reply with exactly: STORED"), False
        )
        first = wait(runner)
        ok = bool(first and first.seqs == (1,) and not first.is_error and "STORED" in first.answer)
        record("answer", "指示への答えとして完了が返る", ok, repr(first)[:300])
        runner.close()

        runner = new_runner()
        runner.submit(
            Instruction(2, "e2", "Which word did I ask you to remember? Reply with only that word."),
            True,
        )
        second = wait(runner)
        ok = bool(second and second.seqs == (2,) and "BANANA" in second.answer.upper())
        record("resume", "作り直しても、会話を続きから再開する", ok, repr(second)[:300])

        runner.submit(
            Instruction(
                3, "e3",
                "Use the Bash tool to run exactly: echo agentbox-ok > proof.txt\n"
                "Then reply with exactly: DONE",
            ),
            False,
        )
        third = wait(runner)
        proof = work / "workspace" / "proof.txt"
        ok = bool(third and proof.exists() and "agentbox-ok" in proof.read_text())
        record("command", "確認を求めずに、コマンドを実行する", ok, repr(third)[:300])
        runner.close()
    except RunnerDied as error:
        record("process", "Claude Code のプロセス", False, f"終了した: {error}")

    Path(options.out_dir, "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("\n■ 結果")
    for entry in summary.values():
        print(f"  {entry['title']}: {'確認できた' if entry['ok'] else '確認できなかった'}")
        print(f"      {entry['detail']}")
    return 0 if all(entry["ok"] for entry in summary.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
