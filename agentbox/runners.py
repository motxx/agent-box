"""環境変数から、エージェントを動かす部分を選びます。"""

import json
from pathlib import Path
from typing import Mapping

from .claude_runner import ClaudeRunner
from .codex_runner import CodexRunner

THREAD_FILE = "codex-thread"


def make_runner(
    environ: Mapping[str, str], session: str, agent_home: Path, state_dir: Path
) -> ClaudeRunner | CodexRunner:
    kind = environ.get("AGENTBOX_RUNNER", "claude")
    env = {**environ, "HOME": str(agent_home)}
    workspace = agent_home / "workspace"
    if kind == "claude":
        return ClaudeRunner(
            session,
            workspace=workspace,
            config_dir=agent_home / ".claude",
            command=json.loads(environ.get("AGENTBOX_CLAUDE_COMMAND", '["claude"]')),
            env=env,
        )
    if kind == "codex":
        return CodexRunner(
            workspace=workspace,
            codex_home=agent_home / ".codex",
            # 会話の識別子は、エージェントが書き換えられない場所に置く。
            thread_file=state_dir / THREAD_FILE,
            command=json.loads(environ.get("AGENTBOX_CODEX_COMMAND", '["codex"]')),
            env=env,
        )
    raise ValueError(f"unknown AGENTBOX_RUNNER: {kind!r}")
