"""Claude Code を、対話を続ける形式で動かします。

1つのセッションにつき、1つの会話を使います。プロセスを起動し直したときは、
同じ会話を続きから再開します。
"""

import json
import os
import queue
import subprocess
import threading
import uuid
from pathlib import Path
from typing import Mapping, Sequence

from .ports import Completion, Instruction

RECOVERY_NOTICE = (
    "[Notice from Agent Box] The agent process restarted while the instruction below "
    "was being handled. Check the conversation history first. If you have not started "
    "it, do it now. If you were in the middle, continue from where you stopped. If you "
    "already finished it, report the result again.\n\nInstruction:\n"
)

_NAMESPACE = uuid.UUID("6f1f6b0e-6a4e-4d43-9d0a-5a1d3f1f2c11")


# 応答の完了の知らせから、使用量として読む項目。数だけを読む。
_USAGE_FIELDS = (
    "input_tokens",
    "output_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
)


def usage_of(event: dict) -> tuple[tuple[str, int], ...]:
    usage = event.get("usage")
    sources = [(name, usage.get(name)) for name in _USAGE_FIELDS] if isinstance(usage, dict) else []
    sources.append(("num_turns", event.get("num_turns")))
    return tuple(
        (name, value) for name, value in sources
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0
    )


class RunnerDied(Exception):
    """Claude Code のプロセスが終了した。"""


def conversation_id(session: str) -> str:
    """セッションの名前から、会話の識別子を決める。同じ名前なら、いつも同じ値になる。"""
    return str(uuid.uuid5(_NAMESPACE, session))


class ClaudeRunner:
    def __init__(
        self,
        session: str,
        workspace: str | os.PathLike,
        config_dir: str | os.PathLike,
        command: Sequence[str] = ("claude",),
        extra_args: Sequence[str] = ("--permission-mode", "bypassPermissions"),
        env: Mapping[str, str] | None = None,
    ) -> None:
        self._conversation = conversation_id(session)
        self._uuid_to_seq: dict[str, int] = {}
        self._events: queue.Queue = queue.Queue()

        Path(workspace).mkdir(parents=True, exist_ok=True)
        process_env = dict(os.environ if env is None else env)
        process_env["CLAUDE_CONFIG_DIR"] = str(config_dir)

        # 会話の記録があれば、続きから再開する。なければ、新しく始める。
        has_history = any(Path(config_dir).glob(f"projects/*/{self._conversation}.jsonl"))
        session_args = (
            ["--resume", self._conversation]
            if has_history
            else ["--session-id", self._conversation]
        )
        self._process = subprocess.Popen(
            [
                *command, "-p",
                "--input-format", "stream-json",
                "--output-format", "stream-json",
                "--verbose",
                *session_args,
                *extra_args,
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            cwd=workspace,
            env=process_env,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self._process.stdout is not None
        for line in self._process.stdout:
            try:
                self._events.put(json.loads(line))
            except ValueError:
                continue
        self._events.put(None)  # プロセスの出力が終わった

    def submit(self, instruction: Instruction, recovered: bool) -> None:
        message_id = str(uuid.uuid4())
        text = (RECOVERY_NOTICE if recovered else "") + instruction.text
        message = {
            "type": "user",
            "uuid": message_id,
            "message": {"role": "user", "content": [{"type": "text", "text": text}]},
        }
        self._uuid_to_seq[message_id] = instruction.seq
        try:
            assert self._process.stdin is not None
            self._process.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
            self._process.stdin.flush()
        except (BrokenPipeError, OSError) as error:
            raise RunnerDied(str(error)) from error

    def poll(self) -> list[Completion]:
        completions: list[Completion] = []
        while True:
            try:
                event = self._events.get_nowait()
            except queue.Empty:
                return completions
            if event is None:
                raise RunnerDied(f"exit code {self._process.poll()}")
            if event.get("type") != "result":
                continue
            seqs = tuple(
                sorted(
                    self._uuid_to_seq.pop(message_id)
                    for message_id in event.get("user_message_uuids") or []
                    if message_id in self._uuid_to_seq
                )
            )
            if seqs:
                completions.append(
                    Completion(
                        seqs,
                        event.get("result") or "",
                        bool(event.get("is_error")),
                        usage_of(event),
                    )
                )

    def close(self) -> None:
        try:
            if self._process.stdin:
                self._process.stdin.close()
        except OSError:
            pass
        try:
            self._process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()
        if self._process.stdout:
            self._process.stdout.close()
