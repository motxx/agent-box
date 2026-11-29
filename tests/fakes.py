"""メモリー上の代用品。狙った位置で故障を起こせます。"""

import itertools
import random

from agentbox.ports import (
    BoxState,
    BoxStatus,
    Completion,
    Instruction,
    JournalEntry,
    Received,
    SessionRecord,
)


class Crash(Exception):
    """処理の途中で、部品が落ちたことを表す。"""


class Faults:
    """外部とのやり取りの直前か直後に、故障を起こす。"""

    def __init__(self, rng: random.Random | None = None, budget: int = 0, rate: float = 0.0):
        self._rng = rng
        self.budget = budget
        self._rate = rate
        self.crash_at: tuple[str, int] | None = None  # (名前, 何回目) を指定して落とす
        self._counts: dict[str, int] = {}

    def point(self, name: str) -> None:
        count = self._counts.get(name, 0) + 1
        self._counts[name] = count
        if self.crash_at == (name, count):
            self.crash_at = None
            raise Crash(name)
        if self._rng and self.budget > 0 and self._rng.random() < self._rate:
            self.budget -= 1
            raise Crash(name)


class World:
    """1つのセッションを取り巻く外部の状態。部品が落ちても残るもの。"""

    def __init__(self, faults: Faults | None = None, queue_dedup: bool = True):
        self.faults = faults or Faults()
        self.queue_dedup = queue_dedup
        self.time = 0.0

        self.records: dict[str, SessionRecord] = {}
        self.queue: list[tuple[str, Instruction]] = []
        self._queue_seen: set[str] = set()
        self._receipts = itertools.count(1)

        self.status = BoxStatus.NONE
        self.tag_recv = 0
        self.tag_busy = False
        self.creates = 0
        self.starts = 0
        self.stops = 0

        self.journal: dict[int, JournalEntry] = {}
        self.transcript: list[tuple[int, bool]] = []  # Claude Code に渡した (番号, 復旧か)
        self.outbox: list[Completion] = []

    # --- 管理が使うもの ---

    def get(self, session: str) -> SessionRecord:
        return self.records.get(session, SessionRecord())

    def put(self, session: str, record: SessionRecord) -> None:
        self.faults.point("store.put:before")
        self.records[session] = record
        self.faults.point("store.put:after")

    def send(self, session: str, instruction: Instruction) -> None:
        self.faults.point("queue.send:before")
        if not (self.queue_dedup and instruction.event_id in self._queue_seen):
            self._queue_seen.add(instruction.event_id)
            self.queue.append((str(next(self._receipts)), instruction))
        self.faults.point("queue.send:after")

    def describe(self, session: str) -> BoxState:
        return BoxState(self.status, self.tag_recv, self.tag_busy)

    def create(self, session: str, preset: str = "") -> None:
        self.faults.point("compute.create:before")
        self.created_with_preset = preset
        assert self.status is BoxStatus.NONE
        self.status = BoxStatus.RUNNING
        self.creates += 1
        self.faults.point("compute.create:after")

    def start(self, session: str) -> None:
        self.faults.point("compute.start:before")
        assert self.status is BoxStatus.STOPPED
        self.status = BoxStatus.RUNNING
        self.starts += 1
        self.faults.point("compute.start:after")

    # --- エージェントが使うもの ---

    def receive(self) -> list[Received]:
        return [Received(instruction, receipt) for receipt, instruction in self.queue[:10]]

    def delete(self, receipt: str) -> None:
        self.faults.point("queue.delete:before")
        self.queue = [item for item in self.queue if item[0] != receipt]
        self.faults.point("queue.delete:after")

    def entries(self) -> list[JournalEntry]:
        return [self.journal[seq] for seq in sorted(self.journal)]

    def record_received(self, instruction: Instruction) -> None:
        self.faults.point("journal.received:before")
        self.journal[instruction.seq] = JournalEntry(
            instruction.seq, instruction.event_id, instruction.text, done=False
        )
        self.faults.point("journal.received:after")

    def record_done(self, seqs) -> None:
        self.faults.point("journal.done:before")
        for seq in seqs:
            entry = self.journal[seq]
            self.journal[seq] = JournalEntry(entry.seq, entry.event_id, entry.text, done=True)
        self.faults.point("journal.done:after")

    def post(self, completion: Completion) -> None:
        self.faults.point("outbox.post:before")
        self.outbox.append(completion)
        self.faults.point("outbox.post:after")

    def publish(self, recv: int, busy: bool) -> None:
        self.faults.point("status.publish:before")
        self.tag_recv, self.tag_busy = recv, busy
        self.faults.point("status.publish:after")

    def stop_self(self) -> None:
        self.faults.point("power.stop:before")
        assert self.status is BoxStatus.RUNNING
        self.status = BoxStatus.STOPPING
        self.stops += 1

    def now(self) -> float:
        return self.time


class FakeRunner:
    """Claude Code の代用品。渡された指示を、poll の何回か後に完了させる。

    プロセスが落ちると、進行中の作業は失われる。渡した履歴 (World.transcript) は残る。
    """

    def __init__(self, world: World, delay: int = 1):
        self._world = world
        self._delay = delay
        self._working: list[list] = []  # [残りの回数, 番号]

    def submit(self, instruction: Instruction, recovered: bool) -> None:
        self._world.faults.point("runner.submit:before")
        self._world.transcript.append((instruction.seq, recovered))
        self._working.append([self._delay, instruction.seq])
        self._world.faults.point("runner.submit:after")

    def poll(self) -> list[Completion]:
        for item in self._working:
            item[0] -= 1
        finished = tuple(seq for remaining, seq in self._working if remaining <= 0)
        if not finished:
            return []
        self._working = [item for item in self._working if item[0] > 0]
        return [Completion(finished, "answer to " + ",".join(map(str, finished)))]
