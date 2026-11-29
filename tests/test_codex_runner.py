import sys
import tempfile
import time
import unittest
from pathlib import Path

from agentbox.claude_runner import RECOVERY_NOTICE, RunnerDied
from agentbox.codex_runner import CodexRunner
from agentbox.ports import Instruction

STUB = (sys.executable, str(Path(__file__).with_name("stub_codex.py")))


def wait_for(runner, count=1, timeout=10):
    completions = []
    deadline = time.time() + timeout
    while len(completions) < count:
        if time.time() > deadline:
            raise AssertionError("応答が届かなかった")
        completions.extend(runner.poll())
        time.sleep(0.02)
    return completions


class CodexRunnerTest(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.root = Path(self._dir.name)

    def runner(self):
        runner = CodexRunner(
            self.root / "workspace",
            self.root / "codex",
            self.root / "codex-thread",
            command=STUB,
            extra_args=(),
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
            {"input_tokens": 10, "cached_input_tokens": 0, "output_tokens": 5},
        )

    def test_failed_turn_is_reported_as_error(self):
        runner = self.runner()
        runner.submit(Instruction(1, "e1", "FAIL"), recovered=False)
        (completion,) = wait_for(runner)
        self.assertTrue(completion.is_error)
        self.assertEqual(completion.answer, "failed[1]: FAIL")

    def test_instruction_starting_with_a_dash_is_not_read_as_an_option(self):
        runner = self.runner()
        runner.submit(Instruction(1, "e1", "--help"), recovered=False)
        self.assertEqual(wait_for(runner)[0].answer, "echo[1]: --help")

    def test_instructions_submitted_while_busy_are_handled_in_order(self):
        runner = self.runner()
        for seq, text in ((1, "one"), (2, "two"), (3, "three")):
            runner.submit(Instruction(seq, f"e{seq}", text), recovered=False)
        completions = wait_for(runner, count=3)
        self.assertEqual([c.seqs for c in completions], [(1,), (2,), (3,)])
        self.assertEqual(
            [c.answer for c in completions],
            ["echo[1]: one", "echo[2]: two", "echo[3]: three"],
        )

    def test_restart_resumes_the_same_conversation(self):
        first = self.runner()
        first.submit(Instruction(1, "e1", "one"), recovered=False)
        wait_for(first)
        first.close()
        second = self.runner()
        second.submit(Instruction(2, "e2", "two"), recovered=False)
        self.assertEqual(wait_for(second)[0].answer, "echo[2]: two")

    def test_restart_after_a_crash_resumes_the_conversation_it_started(self):
        first = self.runner()
        first.submit(Instruction(1, "e1", "EXIT"), recovered=False)
        with self.assertRaises(RunnerDied):
            wait_for(first)
        second = self.runner()
        second.submit(Instruction(1, "e1", "one"), recovered=True)
        self.assertEqual(wait_for(second)[0].answer, "echo[2]: " + RECOVERY_NOTICE + "one")

    def test_saved_thread_without_history_starts_a_new_conversation(self):
        (self.root / "codex-thread").write_text("00000000-0000-0000-0000-000000000000\n")
        runner = self.runner()
        runner.submit(Instruction(1, "e1", "one"), recovered=False)
        self.assertEqual(wait_for(runner)[0].answer, "echo[1]: one")

    def test_saved_thread_that_is_not_an_identifier_is_ignored(self):
        for bad in ("--last", "../../x", "*"):
            (self.root / "codex-thread").write_text(bad + "\n")
            runner = self.runner()
            runner.submit(Instruction(1, "e1", "one"), recovered=False)
            self.assertEqual(wait_for(runner)[0].answer, "echo[1]: one")
            runner.close()

    def test_process_exit_is_raised(self):
        runner = self.runner()
        runner.submit(Instruction(1, "e1", "EXIT"), recovered=False)
        with self.assertRaises(RunnerDied):
            wait_for(runner)

    def test_missing_command_is_raised(self):
        runner = CodexRunner(
            self.root / "workspace",
            self.root / "codex",
            self.root / "codex-thread",
            command=(str(self.root / "no-such-command"),),
        )
        with self.assertRaises(RunnerDied):
            runner.submit(Instruction(1, "e1", "one"), recovered=False)


if __name__ == "__main__":
    unittest.main()
