#!/usr/bin/env python3
"""対話を続ける形式の Claude Code が、認証情報を差し替えるプロキシ経由で
期待どおりに動くかを確かめます。

確かめる項目は 4 つです。

  1. multi_turn : 1つのプロセスが、複数の指示に順に答える。
  2. steering   : 作業の途中に届いた指示が、どう扱われるか。
                  あわせて、どの指示に答えたかを出力から把握できるか。
  3. resume     : プロセスを終了した後、同じ会話を続きから再開できる。
  4. agents_md  : 作業ディレクトリの AGENTS.md が読み込まれるか。

Claude Code には、仮の認証情報だけを渡します。このスクリプトは、本物の
トークンを受け取りません。本物のトークンを持つのは、プロキシだけです。

使い方は verify-session.sh を見てください。
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

PLACEHOLDER = "agent-box-placeholder"


class Session:
    """Claude Code のプロセス1つ。標準入力に指示を書き、標準出力の出来事を読む。"""

    def __init__(self, name, args, env, cwd, out_dir):
        self.name = name
        self.events = []
        self._lock = threading.Lock()
        self._log = open(Path(out_dir) / f"events-{name}.jsonl", "w", encoding="utf-8")
        self._err = open(Path(out_dir) / f"stderr-{name}.txt", "w", encoding="utf-8")
        command = [
            "claude", "-p",
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--verbose",
        ] + args
        self.proc = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._err,
            env=env, cwd=cwd, text=True, encoding="utf-8", bufsize=1,
        )
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self):
        for line in self.proc.stdout:
            self._log.write(line)
            self._log.flush()
            try:
                event = json.loads(line)
            except ValueError:
                continue
            with self._lock:
                self.events.append(event)

    def snapshot(self):
        with self._lock:
            return list(self.events)

    def send(self, text, priority=None):
        """指示を1件送り、その識別子を返す。"""
        message_id = str(uuid.uuid4())
        message = {
            "type": "user",
            "uuid": message_id,
            "message": {"role": "user", "content": [{"type": "text", "text": text}]},
        }
        if priority:
            message["priority"] = priority
        self.proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()
        return message_id

    def wait_for(self, predicate, timeout):
        """predicate を満たす出来事が現れるまで待つ。現れなければ None。"""
        deadline = time.time() + timeout
        seen = 0
        while time.time() < deadline:
            events = self.snapshot()
            for event in events[seen:]:
                if predicate(event):
                    return event
            seen = len(events)
            if self.proc.poll() is not None and seen == len(self.snapshot()):
                return None
            time.sleep(0.2)
        return None

    def wait_result(self, message_id, timeout):
        """指定した指示への答えを含む、応答の完了の出来事を待つ。"""
        return self.wait_for(
            lambda e: e.get("type") == "result"
            and message_id in (e.get("user_message_uuids") or []),
            timeout,
        )

    def results(self):
        return [e for e in self.snapshot() if e.get("type") == "result"]

    def lifecycle(self, message_id):
        return [
            e.get("state") for e in self.snapshot()
            if e.get("type") == "command_lifecycle" and e.get("command_uuid") == message_id
        ]

    def close(self, timeout=30):
        """標準入力を閉じて、プロセスの終了を待つ。"""
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self._reader.join(timeout=5)
        self._log.close()
        self._err.close()
        return self.proc.returncode


def result_text(event):
    return (event or {}).get("result") or ""


def describe_failure(event):
    if event is None:
        return "応答の完了が、時間内に届かなかった"
    if event.get("is_error"):
        return f"エラー: {result_text(event)[:200]}"
    return f"想定と違う答え: {result_text(event)[:200]}"


def used_tool(event, tool_name):
    if event.get("type") != "assistant":
        return False
    content = (event.get("message") or {}).get("content") or []
    return any(
        isinstance(block, dict) and block.get("type") == "tool_use"
        and block.get("name") == tool_name
        for block in content
    )


# --- 確かめる項目 -------------------------------------------------------------


def check_multi_turn(ctx):
    session = Session("multi_turn", ["--tools", ""], ctx.env, ctx.new_cwd(), ctx.out_dir)
    try:
        first = session.send("Reply with exactly: ONE")
        r1 = session.wait_result(first, 120)
        if r1 is None or r1.get("is_error") or "ONE" not in result_text(r1):
            return {"ok": False, "detail": "1件目: " + describe_failure(r1)}
        second = session.send("Reply with exactly: TWO")
        r2 = session.wait_result(second, 120)
        if r2 is None or r2.get("is_error") or "TWO" not in result_text(r2):
            return {"ok": False, "detail": "2件目: " + describe_failure(r2)}
        return {
            "ok": True,
            "detail": "1つのプロセスが、2件の指示に順に答えた",
            "lifecycle_first": session.lifecycle(first),
            "lifecycle_second": session.lifecycle(second),
        }
    finally:
        session.close()


def check_steering(ctx):
    args = ["--tools", "Bash", "--allowedTools", "Bash(sleep *)", "--permission-prompts", "none"]
    session = Session("steering", args, ctx.env, ctx.new_cwd(), ctx.out_dir)
    try:
        first = session.send(
            "Use the Bash tool to run exactly this command: sleep 15\n"
            "After it finishes, reply with exactly: FIRST-DONE"
        )
        started = session.wait_for(
            lambda e: used_tool(e, "Bash") or e.get("type") == "result", 120
        )
        if started is None:
            return {"ok": None, "detail": "判定不能: 作業が始まらなかった"}
        if started.get("type") == "result":
            return {
                "ok": None,
                "detail": "判定不能: コマンドが実行されなかった。" + describe_failure(started),
                "permission_denials": started.get("permission_denials"),
            }
        time.sleep(3)
        second = session.send(
            "Additional instruction for your current reply: also include the word STEERED."
        )
        deadline = time.time() + 180
        answered = set()
        while time.time() < deadline and not {first, second} <= answered:
            for event in session.results():
                answered.update(event.get("user_message_uuids") or [])
            if session.proc.poll() is not None:
                break
            time.sleep(0.5)

        results = session.results()
        listed = [event.get("user_message_uuids") for event in results]
        has_ids = any(ids for ids in listed)
        same_turn = any(
            {first, second} <= set(event.get("user_message_uuids") or []) for event in results
        )
        first_result = next(
            (e for e in results if first in (e.get("user_message_uuids") or [])), None
        )
        if {first, second} <= answered:
            mode = "同じ応答の中で取り込まれた" if same_turn else "次の応答として処理された"
            ok = True
        else:
            mode = "2件目の指示への答えが、時間内に届かなかった"
            ok = False
        return {
            "ok": ok,
            "detail": mode,
            "steered_word_in_first_reply": "STEERED" in result_text(first_result),
            "answered_ids_reported": has_ids,
            "result_count": len(results),
            "lifecycle_first": session.lifecycle(first),
            "lifecycle_second": session.lifecycle(second),
        }
    finally:
        session.close()


def check_resume(ctx):
    session_id = str(uuid.uuid4())
    cwd = ctx.new_cwd()
    first = Session("resume_1", ["--tools", "", "--session-id", session_id], ctx.env, cwd, ctx.out_dir)
    try:
        sent = first.send("Remember this word: BANANA. Reply with exactly: STORED")
        r1 = first.wait_result(sent, 120)
        if r1 is None or r1.get("is_error") or "STORED" not in result_text(r1):
            return {"ok": False, "detail": "再開前: " + describe_failure(r1)}
    finally:
        first.close()

    second = Session("resume_2", ["--tools", "", "--resume", session_id], ctx.env, cwd, ctx.out_dir)
    try:
        sent = second.send("Which word did I ask you to remember? Reply with only that word.")
        r2 = second.wait_result(sent, 120)
        if r2 is None or r2.get("is_error") or "BANANA" not in result_text(r2).upper():
            return {"ok": False, "detail": "再開後: " + describe_failure(r2)}
        return {"ok": True, "detail": "プロセスを終了した後、同じ会話を続きから再開できた"}
    finally:
        second.close()


def check_agents_md(ctx):
    cwd = ctx.new_cwd()
    Path(cwd, "AGENTS.md").write_text(
        "# Project notes\n\nThe secret word for this project is PINEAPPLE.\n", encoding="utf-8"
    )
    session = Session("agents_md", ["--tools", ""], ctx.env, cwd, ctx.out_dir)
    try:
        sent = session.send(
            "What is the secret word for this project? "
            "If you do not know, reply with exactly: UNKNOWN"
        )
        result = session.wait_result(sent, 120)
        if result is None or result.get("is_error"):
            return {"ok": None, "detail": "判定不能: " + describe_failure(result)}
        text = result_text(result).upper()
        if "PINEAPPLE" in text:
            return {"ok": True, "detail": "AGENTS.md は読み込まれる"}
        if "UNKNOWN" in text:
            return {"ok": False, "detail": "AGENTS.md は読み込まれない"}
        return {"ok": None, "detail": "判定不能: " + describe_failure(result)}
    finally:
        session.close()


CHECKS = [
    ("multi_turn", "複数の指示に順に答える", check_multi_turn),
    ("steering", "作業の途中に届いた指示の扱い", check_steering),
    ("resume", "会話を続きから再開する", check_resume),
    ("agents_md", "AGENTS.md の読み込み", check_agents_md),
]


class Context:
    def __init__(self, env, work_dir, out_dir):
        self.env = env
        self.work_dir = work_dir
        self.out_dir = out_dir

    def new_cwd(self):
        return tempfile.mkdtemp(prefix="cwd-", dir=self.work_dir)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--proxy", required=True, help="プロキシのURL")
    parser.add_argument("--ca", required=True, help="プロキシの証明書のパス")
    parser.add_argument("--work-dir", required=True, help="一時ファイルを置くディレクトリ")
    parser.add_argument("--out-dir", required=True, help="記録を置くディレクトリ")
    parser.add_argument("--only", action="append", help="実行する項目の名前。複数指定できる")
    options = parser.parse_args()

    home = Path(options.work_dir) / "home"
    home.mkdir(parents=True, exist_ok=True)
    Path(options.out_dir).mkdir(parents=True, exist_ok=True)

    # Claude Code に渡す環境変数。親の環境変数は引き継がない。
    env = {
        "HOME": str(home),
        "CLAUDE_CONFIG_DIR": str(home / ".claude"),
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "TERM": "dumb",
        "HTTPS_PROXY": options.proxy,
        "NODE_EXTRA_CA_CERTS": options.ca,
        "CLAUDE_CODE_OAUTH_TOKEN": PLACEHOLDER,
    }
    ctx = Context(env, options.work_dir, options.out_dir)

    summary = {}
    for name, title, function in CHECKS:
        if options.only and name not in options.only:
            continue
        print(f"… {title} を確かめています", flush=True)
        try:
            summary[name] = function(ctx)
        except Exception as error:  # 1つの項目の失敗で、残りを止めない
            summary[name] = {"ok": None, "detail": f"判定不能: スクリプトの例外 {error!r}"}
        summary[name]["title"] = title

    Path(options.out_dir, "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print("\n■ 結果")
    marks = {True: "確認できた", False: "確認できなかった", None: "判定不能"}
    for name, entry in summary.items():
        print(f"  {entry['title']}: {marks[entry['ok']]}")
        print(f"      {entry['detail']}")
        for key, value in entry.items():
            if key not in ("ok", "detail", "title"):
                print(f"      {key} = {value}")
    return 0 if all(entry["ok"] is not False for entry in summary.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
