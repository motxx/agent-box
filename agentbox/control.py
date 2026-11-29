"""管理。受信箱の1件を処理します。

規則は、モデル検査で確かめたものです (model/ を参照)。

- 受信箱は、セッションごとに1件ずつ、順番に処理される。
- 途中で失敗したら、同じ件を最初からやり直す。
- 指示には通し番号を付けて送る。送った後に、番号と識別子を記録する。
- 記録済みの識別子の件は、送信と記録を飛ばす。
- 受け取られていない指示があるか、やりかけの作業があれば、起こす。
- 停止はしない。眠るのはエージェント自身。
"""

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


def handle(
    event: InboxEvent,
    store: SessionStore,
    sender: InstructionSender,
    compute: Compute,
) -> None:
    record = store.get(event.session)

    if event.kind is EventKind.INSTRUCTION and record.last_sent_id != event.event_id:
        seq = record.last_sent + 1
        sender.send(event.session, Instruction(seq, event.event_id, event.text))
        # 定型は、セッションの最初の指示で決まる。その後の指示では、変えない。
        preset = record.preset if record.last_sent else event.preset
        record = SessionRecord(last_sent=seq, last_sent_id=event.event_id, preset=preset)
        store.put(event.session, record)

    _wake_if_needed(event.session, record, compute)


def _wake_if_needed(session: str, record: SessionRecord, compute: Compute) -> None:
    box = compute.describe(session)
    if not (record.last_sent > box.recv or box.busy):
        return
    if box.status is BoxStatus.NONE:
        compute.create(session, record.preset)
    elif box.status is BoxStatus.STOPPED:
        compute.start(session)
    # 起動中、稼働中は何もしない。停止の途中は、次の見回りで起こす。
