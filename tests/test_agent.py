import unittest

from agentbox.agent import Agent
from agentbox.ports import BoxStatus, Instruction
from tests.fakes import Crash, FakeRunner, World

IDLE = 5


def new_agent(world, delay=1):
    return Agent(world, world, FakeRunner(world, delay), world, world, world, world, IDLE)


def enqueue(world, seq, event_id=None):
    world.queue.append((f"r{len(world.queue)}-{seq}", Instruction(seq, event_id or f"e{seq}", "do")))


def running_world():
    world = World()
    world.status = BoxStatus.RUNNING
    return world


def run_until_stopped(world, agent, limit=100):
    for _ in range(limit):
        world.time += 1
        if not agent.step():
            return
    raise AssertionError("停止しなかった")


class AgentTest(unittest.TestCase):
    def test_processes_an_instruction_then_sleeps(self):
        world = running_world()
        enqueue(world, 1)
        run_until_stopped(world, new_agent(world))
        self.assertEqual(world.transcript, [(1, False)])
        self.assertEqual([c.seqs for c in world.outbox], [(1,)])
        self.assertTrue(world.journal[1].done)
        self.assertEqual(world.queue, [])
        self.assertEqual((world.tag_recv, world.tag_busy), (1, False))
        self.assertEqual(world.status, BoxStatus.STOPPING)

    def test_does_not_sleep_before_the_idle_time(self):
        world = running_world()
        agent = new_agent(world)
        for _ in range(IDLE - 1):
            world.time += 1
            self.assertTrue(agent.step())
        world.time += 1
        self.assertFalse(agent.step())

    def test_does_not_sleep_while_work_is_unfinished(self):
        world = running_world()
        enqueue(world, 1)
        agent = new_agent(world, delay=50)
        for _ in range(30):
            world.time += 1
            self.assertTrue(agent.step())
        self.assertEqual((world.tag_recv, world.tag_busy), (1, True))

    def test_does_not_sleep_while_work_is_unfinished_even_without_idle_time(self):
        world = running_world()
        enqueue(world, 1)
        agent = Agent(world, world, FakeRunner(world, 50), world, world, world, world, 0)
        for _ in range(5):
            self.assertTrue(agent.step())

    def test_does_not_sleep_when_an_instruction_arrives_at_the_last_moment(self):
        world = running_world()
        agent = new_agent(world)
        world.time += IDLE - 1
        self.assertTrue(agent.step())
        enqueue(world, 1)
        world.time += 1
        self.assertTrue(agent.step())
        self.assertEqual(world.transcript, [(1, False)])

    def test_duplicate_instruction_is_not_processed_twice(self):
        world = running_world()
        enqueue(world, 1)
        enqueue(world, 1)
        run_until_stopped(world, new_agent(world))
        self.assertEqual(world.transcript, [(1, False)])
        self.assertEqual(world.queue, [])

    def test_crash_before_delete_does_not_reprocess_as_new(self):
        world = running_world()
        enqueue(world, 1)
        world.faults.crash_at = ("queue.delete:before", 1)
        with self.assertRaises(Crash):
            new_agent(world).step()
        run_until_stopped(world, new_agent(world))
        self.assertEqual(world.transcript, [(1, True)])
        self.assertEqual(world.queue, [])
        self.assertTrue(world.journal[1].done)

    def test_crash_during_work_resumes_as_recovery(self):
        world = running_world()
        enqueue(world, 1)
        first = new_agent(world, delay=50)
        first.step()
        run_until_stopped(world, new_agent(world))
        self.assertEqual(world.transcript, [(1, False), (1, True)])
        self.assertTrue(world.journal[1].done)

    def test_restart_after_completion_does_not_resubmit(self):
        world = running_world()
        enqueue(world, 1)
        run_until_stopped(world, new_agent(world))
        world.status = BoxStatus.RUNNING
        run_until_stopped(world, new_agent(world))
        self.assertEqual(world.transcript, [(1, False)])

    def test_publishes_latest_state_before_stopping(self):
        world = running_world()
        enqueue(world, 1)
        enqueue(world, 2)
        run_until_stopped(world, new_agent(world))
        self.assertEqual((world.tag_recv, world.tag_busy), (2, False))


if __name__ == "__main__":
    unittest.main()
