"""Agent Box の中で動く、エージェント側の中継の起動部分。

中継は管理者の権限で動き、Claude Code は権限を持たない利用者で動きます。
エージェントが、記録簿と眠る判定を書き換えられないようにするためです。

環境変数 (box_setup.py が作るファイルから読み込まれる):
  AGENTBOX_SESSION       セッションの名前
  AGENTBOX_QUEUE_NAME    指示の待ち行列の名前
  AGENTBOX_OUTBOX_URL    答えの待ち行列

環境変数 (NixOS の設定で決まる):
  AGENTBOX_STATE_DIR       記録簿を置く場所 (既定 /var/lib/agentbox)
  AGENTBOX_AGENT_HOME      Claude Code を動かす利用者のホーム (既定 /home/agent)
  AGENTBOX_CLAUDE_COMMAND  Claude Code を起動するコマンド。JSON の配列 (既定 ["claude"])
  AGENTBOX_IDLE_SECONDS    眠るまでの待機時間 (既定 900)
"""

import json
import os
import sys
import time
from pathlib import Path

import boto3

from .agent import Agent
from .aws import Ec2Self, SqsInstructionReceiver, SqsOutbox, imds
from .claude_runner import ClaudeRunner
from .journal import FileJournal


class _Clock:
    def now(self) -> float:
        return time.monotonic()


def main() -> int:
    state_dir = Path(os.environ.get("AGENTBOX_STATE_DIR", "/var/lib/agentbox"))
    agent_home = Path(os.environ.get("AGENTBOX_AGENT_HOME", "/home/agent"))
    command = json.loads(os.environ.get("AGENTBOX_CLAUDE_COMMAND", '["claude"]'))
    idle_seconds = float(os.environ.get("AGENTBOX_IDLE_SECONDS", "900"))
    session = os.environ["AGENTBOX_SESSION"]

    sqs = boto3.client("sqs")
    ec2 = boto3.client("ec2")
    queue_url = sqs.get_queue_url(QueueName=os.environ["AGENTBOX_QUEUE_NAME"])["QueueUrl"]
    this_instance = Ec2Self(ec2, imds("meta-data/instance-id"))

    runner = ClaudeRunner(
        session,
        workspace=agent_home / "workspace",
        config_dir=agent_home / ".claude",
        command=command,
        env={**os.environ, "HOME": str(agent_home)},
    )
    agent = Agent(
        receiver=SqsInstructionReceiver(sqs, queue_url),
        journal=FileJournal(state_dir / "journal.jsonl"),
        runner=runner,
        outbox=SqsOutbox(sqs, os.environ["AGENTBOX_OUTBOX_URL"], session),
        status=this_instance,
        power=this_instance,
        clock=_Clock(),
        idle_seconds=idle_seconds,
    )
    try:
        while agent.step():
            pass
    finally:
        runner.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
