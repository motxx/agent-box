import tempfile
import unittest
from pathlib import Path

from agentbox.journal import FileJournal
from agentbox.ports import Instruction, JournalEntry


class FileJournalTest(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.path = Path(self._dir.name) / "state" / "journal.jsonl"

    def test_empty(self):
        self.assertEqual(FileJournal(self.path).entries(), [])

    def test_entries_survive_reopening(self):
        journal = FileJournal(self.path)
        journal.record_received(Instruction(1, "e1", "一つ目"))
        journal.record_received(Instruction(2, "e2", "二つ目"))
        journal.record_done([1])
        self.assertEqual(
            FileJournal(self.path).entries(),
            [JournalEntry(1, "e1", "一つ目", True), JournalEntry(2, "e2", "二つ目", False)],
        )

    def test_half_written_last_line_is_ignored_and_later_writes_still_work(self):
        journal = FileJournal(self.path)
        journal.record_received(Instruction(1, "e1", "a"))
        with open(self.path, "a", encoding="utf-8") as file:
            file.write('{"type": "done", "se')  # 書いている途中で落ちた
        journal = FileJournal(self.path)
        self.assertEqual(journal.entries(), [JournalEntry(1, "e1", "a", False)])
        journal.record_done([1])
        self.assertEqual(FileJournal(self.path).entries(), [JournalEntry(1, "e1", "a", True)])


if __name__ == "__main__":
    unittest.main()
