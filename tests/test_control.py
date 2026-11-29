import unittest

from agentbox import control
from agentbox.ports import BoxStatus, EventKind, InboxEvent, SessionRecord
from tests.fakes import Crash, World

S = "s1"


def instruction(event_id, text="do it"):
    return InboxEvent(EventKind.INSTRUCTION, S, event_id, text)


def tick():
    return InboxEvent(EventKind.TICK, S)


def run(world, event):
    control.handle(event, world, world, world)


class ControlTest(unittest.TestCase):
    def test_first_instruction_is_numbered_recorded_and_creates_the_box(self):
        world = World()
        run(world, instruction("e1"))
        self.assertEqual([i.seq for _, i in world.queue], [1])
        self.assertEqual(world.records[S], SessionRecord(1, "e1"))
        self.assertEqual(world.creates, 1)

    def test_instructions_get_consecutive_numbers(self):
        world = World()
        run(world, instruction("e1"))
        run(world, instruction("e2"))
        self.assertEqual([(i.seq, i.event_id) for _, i in world.queue], [(1, "e1"), (2, "e2")])

    def test_redelivered_event_is_not_sent_again(self):
        world = World(queue_dedup=False)
        run(world, instruction("e1"))
        run(world, instruction("e1"))
        self.assertEqual(len(world.queue), 1)
        self.assertEqual(world.records[S].last_sent, 1)

    def test_crash_after_send_reuses_the_same_number_on_retry(self):
        world = World(queue_dedup=False)
        world.faults.crash_at = ("queue.send:after", 1)
        with self.assertRaises(Crash):
            run(world, instruction("e1"))
        run(world, instruction("e1"))
        # 待ち行列の重複排除が効かない場合は2件になるが、番号は同じ。
        self.assertEqual([i.seq for _, i in world.queue], [1, 1])
        self.assertEqual(world.records[S], SessionRecord(1, "e1"))

    def test_crash_after_record_still_wakes_on_retry(self):
        world = World()
        world.faults.crash_at = ("store.put:after", 1)
        with self.assertRaises(Crash):
            run(world, instruction("e1"))
        self.assertEqual(world.creates, 0)
        run(world, instruction("e1"))
        self.assertEqual(len(world.queue), 1)
        self.assertEqual(world.creates, 1)

    def test_stopped_box_is_started_when_an_instruction_is_unreceived(self):
        world = World()
        world.status = BoxStatus.STOPPED
        run(world, instruction("e1"))
        self.assertEqual(world.starts, 1)

    def test_tick_starts_a_stopped_box_that_reported_unfinished_work(self):
        world = World()
        world.records[S] = SessionRecord(1, "e1")
        world.status, world.tag_recv, world.tag_busy = BoxStatus.STOPPED, 1, True
        run(world, tick())
        self.assertEqual(world.starts, 1)

    def test_tick_leaves_a_caught_up_box_asleep(self):
        world = World()
        world.records[S] = SessionRecord(1, "e1")
        world.status, world.tag_recv = BoxStatus.STOPPED, 1
        run(world, tick())
        self.assertEqual(world.starts, 0)

    def test_stopping_box_is_left_alone_until_a_later_tick(self):
        world = World()
        world.status = BoxStatus.STOPPING
        run(world, instruction("e1"))
        self.assertEqual((world.creates, world.starts), (0, 0))
        world.status = BoxStatus.STOPPED
        run(world, tick())
        self.assertEqual(world.starts, 1)

    def test_tick_for_unknown_session_does_nothing(self):
        world = World()
        run(world, tick())
        self.assertEqual((world.creates, world.queue), (0, []))


    def test_preset_is_fixed_by_the_first_instruction(self):
        world = World()
        control.handle(InboxEvent(EventKind.INSTRUCTION, S, "e1", "hello", "readonly"), world, world, world)
        self.assertEqual(world.records[S], SessionRecord(1, "e1", "readonly"))
        self.assertEqual(world.created_with_preset, "readonly")

        control.handle(InboxEvent(EventKind.INSTRUCTION, S, "e2", "again", "other"), world, world, world)
        self.assertEqual(world.records[S], SessionRecord(2, "e2", "readonly"))

    def test_box_created_later_by_the_patrol_gets_the_same_preset(self):
        world = World()
        world.records[S] = SessionRecord(1, "e1", "readonly")
        control.handle(tick(), world, world, world)
        self.assertEqual(world.created_with_preset, "readonly")


if __name__ == "__main__":
    unittest.main()
