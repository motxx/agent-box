"""エージェント側の中継。Agent Box の中で動きます。

規則は、モデル検査で確かめたものです (model/ を参照)。

- 指示は、記録簿に書いてから、待ち行列から消す。
- 記録簿にある指示は、もう一度処理しない。
- 応答が完了したら、記録簿に完了を書く。
- 状態 (受け取った最大の番号、やりかけの有無) を知らせる。
- 次のすべてを満たしたら、受け取りをやめて、自分で停止する。
    - 待機時間が過ぎた。
    - 待ち行列が空であることを確かめた。
    - やりかけの作業がない。
    - 最新の状態を知らせた。
"""

from .ports import (
    Clock,
    Instruction,
    InstructionReceiver,
    Journal,
    Outbox,
    Power,
    Runner,
    StatusPublisher,
)


class Agent:
    def __init__(
        self,
        receiver: InstructionReceiver,
        journal: Journal,
        runner: Runner,
        outbox: Outbox,
        status: StatusPublisher,
        power: Power,
        clock: Clock,
        idle_seconds: float,
    ) -> None:
        self._receiver = receiver
        self._journal = journal
        self._runner = runner
        self._outbox = outbox
        self._status = status
        self._power = power
        self._clock = clock
        self._idle_seconds = idle_seconds

        self._known: set[int] = set()
        self._pending: set[int] = set()
        self._published: tuple[int, bool] | None = None
        self._last_activity = clock.now()
        self._started = False

    def step(self) -> bool:
        """1回分の処理をする。停止を決めたら False を返す。"""
        if not self._started:
            self._recover()
            self._started = True

        received = self._receiver.receive()
        for item in received:
            instruction = item.instruction
            if instruction.seq not in self._known:
                self._journal.record_received(instruction)
                self._known.add(instruction.seq)
                self._pending.add(instruction.seq)
                self._receiver.delete(item.receipt)
                self._runner.submit(instruction, recovered=False)
            else:
                self._receiver.delete(item.receipt)
        queue_is_empty = not received

        completions = self._runner.poll()
        for completion in completions:
            self._outbox.post(completion)
            self._journal.record_done(completion.seqs)
            self._pending.difference_update(completion.seqs)

        if received or completions or self._pending:
            self._last_activity = self._clock.now()

        current = (max(self._known, default=0), bool(self._pending))
        if current != self._published:
            self._status.publish(*current)
            self._published = current

        idle = self._clock.now() - self._last_activity >= self._idle_seconds
        if idle and queue_is_empty and not self._pending:
            self._power.stop_self()
            return False
        return True

    def _recover(self) -> None:
        """起動時に記録簿を読む。完了していない指示は、もう一度渡す。

        渡すときに recovered=True を付ける。Runner は、会話の履歴を確かめたうえで
        続きから進めるように、Claude Code に伝える。
        """
        for entry in self._journal.entries():
            self._known.add(entry.seq)
            if not entry.done:
                self._pending.add(entry.seq)
        for entry in self._journal.entries():
            if not entry.done:
                self._runner.submit(
                    Instruction(entry.seq, entry.event_id, entry.text), recovered=True
                )
