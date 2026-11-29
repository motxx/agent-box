"""Codex を、指示1件ごとにプロセスを起動する形式で動かします。

1つのセッションにつき、1つの会話を使います。会話の識別子は Codex が発行するので、
最初の応答で受け取ってファイルに残し、2件目以降と再起動後は、その会話を再開します。
"""

import json
import os
import queue
import re
import subprocess
import threading
from collections import deque
from pathlib import Path
from typing import Mapping, Sequence

from .claude_runner import RECOVERY_NOTICE, RunnerDied
from .ports import Completion, Instruction

_USAGE_FIELDS = (
    "input_tokens",
    "cached_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
)


def usage_of(event: dict) -> tuple[tuple[str, int], ...]:
    usage = event.get("usage")
    if not isinstance(usage, dict):
        return ()
    return tuple(
        (name, usage[name]) for name in _USAGE_FIELDS
        if isinstance(usage.get(name), int)
        and not isinstance(usage[name], bool)
        and usage[name] >= 0
    )


# 識別子は Codex の出力から来て、管理者の権限で引数とファイルの検索に使う。
_THREAD = re.compile(r"[0-9A-Za-z][0-9A-Za-z-]{0,99}")


class _Turn:
    """指示1件分のプロセス。"""

    def __init__(self, seq: int, process: subprocess.Popen, text: str) -> None:
        self.seq = seq
        self.process = process
        self.events: queue.Queue = queue.Queue()
        self.answer = ""
        self.completion: Completion | None = None
        threading.Thread(target=self._run, args=(text,), daemon=True).start()

    def _run(self, text: str) -> None:
        assert self.process.stdin is not None and self.process.stdout is not None
        try:
            self.process.stdin.write(text)
            self.process.stdin.close()
        except OSError:
            pass  # プロセスが先に終了した。出力の終わりで分かる
        for line in self.process.stdout:
            try:
                self.events.put(json.loads(line))
            except ValueError:
                continue
        self.process.stdout.close()
        self.process.wait()
        self.events.put(None)


class CodexRunner:
    def __init__(
        self,
        workspace: str | os.PathLike,
        codex_home: str | os.PathLike,
        thread_file: str | os.PathLike,
        command: Sequence[str] = ("codex",),
        # Agent Box 自体が隔離環境なので、Codex のサンドボックスは使わない。
        # サンドボックスは通信も止めるため、プロキシ経由の作業ができなくなる。
        extra_args: Sequence[str] = ("--dangerously-bypass-approvals-and-sandbox",),
        env: Mapping[str, str] | None = None,
    ) -> None:
        self._workspace = Path(workspace)
        self._codex_home = Path(codex_home)
        self._thread_file = Path(thread_file)
        self._command = tuple(command)
        self._extra_args = tuple(extra_args)
        self._env = dict(os.environ if env is None else env)
        self._env["CODEX_HOME"] = str(self._codex_home)
        self._waiting: deque[tuple[int, str]] = deque()
        self._turn: _Turn | None = None

        self._workspace.mkdir(parents=True, exist_ok=True)
        self._thread = self._saved_thread()

    def _saved_thread(self) -> str:
        """再開できる会話の識別子。会話の記録がなければ、空。"""
        try:
            thread = self._thread_file.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return ""
        if not _THREAD.fullmatch(thread):
            return ""
        has_history = any(self._codex_home.glob(f"sessions/**/rollout-*-{thread}.jsonl"))
        return thread if has_history else ""

    def _save_thread(self, thread: str) -> None:
        if not _THREAD.fullmatch(thread) or thread == self._thread:
            return
        temporary = self._thread_file.with_name(self._thread_file.name + ".tmp")
        temporary.write_text(thread + "\n", encoding="utf-8")
        os.replace(temporary, self._thread_file)
        self._thread = thread

    def _start(self, seq: int, text: str) -> None:
        # 指示は標準入力で渡す。引数にすると、"-" で始まる指示がオプションとして読まれる。
        options = ["--json", "--skip-git-repo-check", *self._extra_args]
        arguments = (
            ["exec", "resume", *options, self._thread, "-"]
            if self._thread
            else ["exec", *options, "-"]
        )
        try:
            process = subprocess.Popen(
                [*self._command, *arguments],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                cwd=self._workspace,
                env=self._env,
                text=True,
                encoding="utf-8",
            )
        except OSError as error:
            raise RunnerDied(str(error)) from error
        self._turn = _Turn(seq, process, text)

    def _start_next(self) -> None:
        if self._turn is None and self._waiting:
            self._start(*self._waiting.popleft())

    def submit(self, instruction: Instruction, recovered: bool) -> None:
        text = (RECOVERY_NOTICE if recovered else "") + instruction.text
        self._waiting.append((instruction.seq, text))
        self._start_next()

    def poll(self) -> list[Completion]:
        completions: list[Completion] = []
        while True:
            self._start_next()
            completion = self._finished() if self._turn else None
            if completion is None:
                return completions
            completions.append(completion)

    def _finished(self) -> Completion | None:
        """進行中の指示の完了。プロセスが終わるまでは None。"""
        turn = self._turn
        assert turn is not None
        while True:
            try:
                event = turn.events.get_nowait()
            except queue.Empty:
                return None
            if event is None:
                break
            kind = event.get("type")
            if kind == "thread.started":
                self._save_thread(str(event.get("thread_id") or ""))
            elif kind == "item.completed":
                item = event.get("item") or {}
                if item.get("type") == "agent_message":
                    turn.answer = str(item.get("text") or "")
            elif kind == "turn.completed":
                turn.completion = Completion((turn.seq,), turn.answer, False, usage_of(event))
            elif kind == "turn.failed":
                message = str((event.get("error") or {}).get("message") or "")
                turn.completion = Completion((turn.seq,), message, True)
        self._turn = None
        if turn.completion is None:
            raise RunnerDied(f"exit code {turn.process.returncode}")
        return turn.completion

    def close(self) -> None:
        turn = self._turn
        if turn is None:
            return
        turn.process.terminate()
        try:
            turn.process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            turn.process.kill()
            turn.process.wait()
