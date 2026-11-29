"""管理。受信箱の1件を処理します。

規則は、モデル検査で確かめたものです (model/ を参照)。

- 受信箱は、セッションごとに1件ずつ、順番に処理される。
- 途中で失敗したら、同じ件を最初からやり直す。
- 指示には通し番号を付けて送る。送った後に、番号と識別子を記録する。
- 記録済みの識別子の件は、送信と記録を飛ばす。
- 受け取られていない指示があるか、やりかけの作業があれば、起こす。
- 停止はしない。眠るのはエージェント自身。
- 削除では、最初に、記録に削除中の印を書く。
- 印がある間は、どの件でも、起こさずに削除を進める。Agent Box を終了させ、
  消えたことを確かめてから、待ち行列を消し、最後に記録を消す。
- 印がある間に届いた指示は、受信箱に残す。
"""

from dataclasses import replace

from .ports import (
    BoxStatus,
    Compute,
    EventKind,
    InboxEvent,
    Instruction,
    InstructionSender,
    SessionRecord,
    SessionStore,
)


class Deferred(Exception):
    """この件を、受信箱に残す。セッションの削除が終わった後に、もう一度届く。"""


def handle(
    event: InboxEvent,
    store: SessionStore,
    sender: InstructionSender,
    compute: Compute,
) -> None:
    record = store.get(event.session)

    if event.kind is EventKind.DELETE and not record.deleting:
        record = replace(record, deleting=True)
        store.put(event.session, record)

    if record.deleting:
        _continue_deletion(event.session, store, sender, compute)
        if event.kind is EventKind.INSTRUCTION:
            # 消した直後の待ち行列は、同じ名前ですぐには作れない。削除が済んでいても、次の配送に回す。
            raise Deferred(event.session)
        return

    if event.kind is EventKind.INSTRUCTION and record.last_sent_id != event.event_id:
        seq = record.last_sent + 1
        sender.send(event.session, Instruction(seq, event.event_id, event.text))
        # 定型は、セッションの最初の指示で決まる。その後の指示では、変えない。
        first = record.last_sent == 0
        record = SessionRecord(
            last_sent=seq,
            last_sent_id=event.event_id,
            preset=event.preset if first else record.preset,
            first_id=event.event_id if first else record.first_id,
        )
        store.put(event.session, record)

    _wake_if_needed(event.session, record, compute)


def _continue_deletion(
    session: str, store: SessionStore, sender: InstructionSender, compute: Compute
) -> None:
    status = compute.describe(session).status
    if status is BoxStatus.NONE:
        sender.drop(session)
        store.remove(session)
    elif status is not BoxStatus.TERMINATING:
        compute.terminate(session)
    # 終了の途中のエージェントは、まだ待ち行列から受け取れる。消えるまで待ち、続きは次の件で進める。


def _wake_if_needed(session: str, record: SessionRecord, compute: Compute) -> None:
    box = compute.describe(session)
    if not (record.last_sent > box.recv or box.busy):
        return
    if box.status is BoxStatus.NONE:
        compute.create(session, record.preset, record.first_id)
    elif box.status is BoxStatus.STOPPED:
        compute.start(session)
    # 起動中、稼働中は何もしない。停止の途中は、次の見回りで起こす。
