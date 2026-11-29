"""管理、見回り、エージェントを、でたらめな順番と故障のもとで一緒に動かします。

モデル検査で確かめた性質を、実装に対して確かめます。

- 指示が失われない。
- 同じ指示が、新しい指示として2回渡されない。
- すべての指示が、いずれ完了する。
- いずれ停止し、停止したままになる。
- 削除の後に、Agent Box、待ち行列、管理の記録、削除の前の指示が残らない。
- 削除の後の指示は、同じ名前の新しいセッションで完了する。
"""

import os
import random
import unittest

from agentbox import control
from agentbox.agent import Agent
from agentbox.ports import BoxStatus, EventKind, InboxEvent
from tests.fakes import Crash, FakeRunner, Faults, World

S = "s1"
IDLE = 3
RUNS = int(os.environ.get("AGENTBOX_SYSTEM_RUNS", "3000"))


def simulate(seed: int) -> None:
    rng = random.Random(seed)
    instructions = rng.randint(1, 4)
    faults = Faults(rng, budget=rng.randint(0, 4), rate=0.05)
    world = World(faults, queue_dedup=rng.random() < 0.5)

    steps = rng.randint(20, 200)
    delete_at = rng.randrange(steps) if rng.random() < 0.5 else None

    inbox: list[InboxEvent] = []
    agent: Agent | None = None
    sent = 0
    discarded = 0  # 削除の件より前に入れた指示の数
    answers_before_deletion = 0

    def step(action: str) -> None:
        nonlocal agent, sent, discarded, answers_before_deletion
        world.time += 1
        if action == "user" and sent < instructions:
            sent += 1
            inbox.append(InboxEvent(EventKind.INSTRUCTION, S, f"e{sent}", f"text {sent}"))
        elif action == "patrol":
            if not any(event.kind is EventKind.TICK for event in inbox):
                inbox.append(InboxEvent(EventKind.TICK, S))
        elif action == "control" and inbox:
            try:
                control.handle(inbox[0], world, world, world)
                inbox.pop(0)
            except (Crash, control.Deferred):
                pass  # 同じ件が、もう一度届く
        elif action == "delete":
            discarded = sent
            inbox.append(InboxEvent(EventKind.DELETE, S))
        elif action == "gone" and world.status is BoxStatus.TERMINATING:
            world.finish_termination()
            agent = None
            answers_before_deletion = len(world.outbox)
        elif action == "agent" and (
            world.status is BoxStatus.RUNNING
            # 終了の途中でも、動いていたエージェントは動き続ける。
            or (world.status is BoxStatus.TERMINATING and agent is not None)
        ):
            if agent is None:
                agent = Agent(
                    world, world, FakeRunner(world, rng.randint(1, 4)),
                    world, world, world, world, IDLE,
                )
            try:
                if not agent.step():
                    agent = None
            except Crash:
                agent = None  # プロセスが落ちた。次の回で起動し直す
        elif action == "halt" and world.status is BoxStatus.STOPPING:
            world.status = BoxStatus.STOPPED

    actions = ["user", "patrol", "control", "agent", "agent", "halt", "gone"]
    for index in range(steps):
        step("delete" if index == delete_at else rng.choice(actions))

    # 故障を止め、残りの指示を入れて、落ち着くまで動かす。
    faults.budget = 0
    while sent < instructions:
        step("user")
    for _ in range(400):
        for action in ("patrol", "control", "control", "agent", "halt", "gone"):
            step(action)

    context = f"seed={seed}"
    assert inbox == [], context
    if delete_at is not None:
        assert world.terminates <= 1, context
    if discarded == instructions:
        assert S not in world.records, f"{context}: 記録が残った"
        assert world.queue == [], f"{context}: 待ち行列が残った"
        assert world.status is BoxStatus.NONE, f"{context}: Agent Box が残った {world.status}"
        _assert_stays_asleep(world, step, context)
        return

    # 削除の後の指示は、新しいセッションで、番号が1から始まる。
    fresh = [seq for seq, recovered in world.transcript if not recovered]
    delivered = {seq for seq, _ in world.transcript}
    expected = set(range(1, instructions - discarded + 1))
    answers = world.outbox[answers_before_deletion:]

    assert world.records[S].last_sent == len(expected), context
    assert not world.records[S].deleting, context
    assert delivered == expected, f"{context}: 失われた指示がある {expected - delivered}"
    assert len(fresh) == len(set(fresh)), f"{context}: 新しい指示として2回渡された {fresh}"
    assert all(world.journal[seq].done for seq in expected), f"{context}: 完了していない"
    assert {s for c in answers for s in c.seqs} == expected, f"{context}: 答えがない"
    by_seq = {seq: world.journal[seq].event_id for seq in expected}
    assert by_seq == {n: f"e{discarded + n}" for n in expected}, f"{context}: 番号と指示の対応が崩れた"
    # 待ち行列の重複排除が効かなかった場合、処理済みの指示の写しが残ることがある。
    # 次に起きたときに捨てられるので、害はない。未処理の指示が残っていないことを確かめる。
    assert all(world.journal[i.seq].done for _, i in world.queue), f"{context}: 未処理が残った"
    assert world.queue_dedup is False or world.queue == [], context
    assert world.status is BoxStatus.STOPPED, f"{context}: 停止していない {world.status}"
    assert (world.tag_recv, world.tag_busy) == (len(expected), False), context
    _assert_stays_asleep(world, step, context)


def _assert_stays_asleep(world: World, step, context: str) -> None:
    before = (world.status, world.creates, world.starts)
    for _ in range(20):
        step("patrol")
        step("control")
    assert (world.status, world.creates, world.starts) == before, context


class SystemTest(unittest.TestCase):
    def test_random_schedules_with_faults(self):
        for seed in range(RUNS):
            simulate(seed)


if __name__ == "__main__":
    unittest.main()
