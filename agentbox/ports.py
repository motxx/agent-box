"""判断の部分が外部とやり取りするための型。

本番では AWS に触る実装を、テストではメモリー上の代用品を渡します。
"""

from dataclasses import dataclass
from enum import Enum
from typing import Protocol, Sequence


class EventKind(Enum):
    INSTRUCTION = "instruction"  # 利用者の指示
    TICK = "tick"  # 見回り。起こす必要があるかだけを確かめる
    DELETE = "delete"  # セッションの削除


@dataclass(frozen=True)
class InboxEvent:
    """管理の受信箱の1件。"""

    kind: EventKind
    session: str
    event_id: str = ""
    text: str = ""
    preset: str = ""  # 定型。セッションの最初の指示でだけ意味を持つ。空は、既定の定型


@dataclass(frozen=True)
class Instruction:
    """セッションの待ち行列に入る指示。seq はセッションの中での通し番号。"""

    seq: int
    event_id: str
    text: str


@dataclass(frozen=True)
class SessionRecord:
    """管理の記録。最後に送った指示の番号と識別子。定型は、最初の指示で決まり、変わらない。

    first_id は、最初の指示の識別子。同じ名前で作り直したセッションを、前のものと区別する。
    """

    last_sent: int = 0
    last_sent_id: str = ""
    preset: str = ""
    first_id: str = ""
    deleting: bool = False


class BoxStatus(Enum):
    NONE = "none"  # まだ作られていない
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    STOPPED = "stopped"
    TERMINATING = "terminating"  # 終了の途中。エージェントは、まだ動いていることがある


@dataclass(frozen=True)
class BoxState:
    """Agent Box の状態と、エージェントが最後に知らせた内容。"""

    status: BoxStatus = BoxStatus.NONE
    recv: int = 0  # 受け取った指示の最大の番号
    busy: bool = False  # やりかけの作業があるか


class SessionStore(Protocol):
    def get(self, session: str) -> SessionRecord: ...
    def put(self, session: str, record: SessionRecord) -> None: ...
    def remove(self, session: str) -> None: ...


class InstructionSender(Protocol):
    def send(self, session: str, instruction: Instruction) -> None: ...
    def drop(self, session: str) -> None:
        """セッションの待ち行列を、中の指示ごと消す。"""


class Compute(Protocol):
    def describe(self, session: str) -> BoxState: ...
    def create(self, session: str, preset: str, first_id: str) -> None: ...
    def start(self, session: str) -> None: ...
    def terminate(self, session: str) -> None: ...


@dataclass(frozen=True)
class Received:
    """待ち行列から受け取った1件。receipt は、消すときに使う。"""

    instruction: Instruction
    receipt: str


class InstructionReceiver(Protocol):
    def receive(self) -> Sequence[Received]: ...
    def delete(self, receipt: str) -> None: ...


@dataclass(frozen=True)
class JournalEntry:
    seq: int
    event_id: str
    text: str
    done: bool


class Journal(Protocol):
    """エージェントの記録簿。再起動しても残る。"""

    def entries(self) -> Sequence[JournalEntry]: ...
    def record_received(self, instruction: Instruction) -> None: ...
    def record_done(self, seqs: Sequence[int]) -> None: ...


@dataclass(frozen=True)
class Completion:
    """1回の応答の完了。seqs は、その応答が答えた指示の番号。"""

    seqs: tuple[int, ...]
    answer: str
    is_error: bool = False
    usage: tuple[tuple[str, int], ...] = ()  # エージェントが報告した使用量。項目の名前と値


class Runner(Protocol):
    """エージェント (Claude Code や Codex) を動かす部分。"""

    def submit(self, instruction: Instruction, recovered: bool) -> None: ...
    def poll(self) -> Sequence[Completion]: ...


class Outbox(Protocol):
    def post(self, completion: Completion) -> None: ...


class StatusPublisher(Protocol):
    def publish(self, recv: int, busy: bool) -> None: ...


class Power(Protocol):
    def stop_self(self) -> None: ...


class Clock(Protocol):
    def now(self) -> float: ...
