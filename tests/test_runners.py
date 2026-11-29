import sys
import tempfile
import time
import unittest
from pathlib import Path

from agentbox.claude_runner import ClaudeRunner
from agentbox.codex_runner import CodexRunner
from agentbox.ports import Instruction
from agentbox.runners import make_runner

TESTS = Path(__file__).parent


def command(stub: str) -> str:
    return f'["{sys.executable}", "{TESTS / stub}"]'


class MakeRunnerTest(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.home = Path(self._dir.name) / "home"
        self.state = Path(self._dir.name) / "state"
        self.state.mkdir()

    def make(self, **environ):
        runner = make_runner(environ, "s1", self.home, self.state)
        self.addCleanup(runner.close)
        return runner

    def test_claude_is_the_default(self):
        runner = self.make(AGENTBOX_CLAUDE_COMMAND=command("stub_claude.py"))
        self.assertIsInstance(runner, ClaudeRunner)

    def test_codex_keeps_its_thread_in_the_state_directory(self):
        runner = self.make(
            AGENTBOX_RUNNER="codex", AGENTBOX_CODEX_COMMAND=command("stub_codex.py")
        )
        self.assertIsInstance(runner, CodexRunner)
        runner.submit(Instruction(1, "e1", "one"), recovered=False)
        deadline = time.time() + 10
        while not runner.poll():
            self.assertLess(time.time(), deadline)
            time.sleep(0.02)
        self.assertTrue((self.state / "codex-thread").read_text().strip())
        self.assertTrue(any((self.home / ".codex").glob("sessions/**/rollout-*.jsonl")))

    def test_unknown_runner_is_refused(self):
        with self.assertRaises(ValueError):
            make_runner({"AGENTBOX_RUNNER": "gemini"}, "s1", self.home, self.state)


if __name__ == "__main__":
    unittest.main()
