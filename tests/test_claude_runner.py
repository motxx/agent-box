import sys
import tempfile
import time
import unittest
from pathlib import Path

from agentbox.claude_runner import RECOVERY_NOTICE, ClaudeRunner, RunnerDied
from agentbox.ports import Instruction

STUB = (sys.executable, str(Path(__file__).with_name("stub_claude.py")))


def wait_for(runner, count=1, timeout=10):
    completions = []
    deadline = time.time() + timeout
    while len(completions) < count:
        if time.time() > deadline:
            raise AssertionError("応答が届かなかった")
        completions.extend(runner.poll())
        time.sleep(0.02)
    return completions


class ClaudeRunnerTest(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.root = Path(self._dir.name)

    def runner(self):
        runner = ClaudeRunner(
            "s1", self.root / "workspace", self.root / "claude", command=STUB, extra_args=()
        )
        self.addCleanup(runner.close)
        return runner

    def test_completion_reports_which_instruction_was_answered(self):
        runner = self.runner()
        runner.submit(Instruction(7, "e7", "hello"), recovered=False)
        (completion,) = wait_for(runner)
        self.assertEqual(completion.seqs, (7,))
        self.assertEqual(completion.answer, "echo[1]: hello")
        self.assertFalse(completion.is_error)

    def test_completion_carries_only_the_counts_of_the_usage(self):
        runner = self.runner()
        runner.submit(Instruction(1, "e1", "hello"), recovered=False)
        (completion,) = wait_for(runner)
        self.assertEqual(
            dict(completion.usage),
            {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 0, "num_turns": 2},
        )

    def test_error_result_is_reported_as_error(self):
        runner = self.runner()
        runner.submit(Instruction(1, "e1", "FAIL"), recovered=False)
        self.assertTrue(wait_for(runner)[0].is_error)

    def test_restart_resumes_the_same_conversation(self):
        first = self.runner()
        first.submit(Instruction(1, "e1", "one"), recovered=False)
        wait_for(first)
        first.close()
        second = self.runner()
        second.submit(Instruction(2, "e2", "two"), recovered=False)
        self.assertEqual(wait_for(second)[0].answer, "echo[2]: two")

    def test_recovered_instruction_carries_a_notice(self):
        runner = self.runner()
        runner.submit(Instruction(1, "e1", "one"), recovered=True)
        self.assertEqual(wait_for(runner)[0].answer, "echo[1]: " + RECOVERY_NOTICE + "one")

    def test_process_exit_is_raised(self):
        runner = self.runner()
        runner.submit(Instruction(1, "e1", "EXIT"), recovered=False)
        with self.assertRaises(RunnerDied):
            wait_for(runner)


if __name__ == "__main__":
    unittest.main()
