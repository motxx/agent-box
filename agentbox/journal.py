"""エージェントの記録簿。1行に1件を追記するファイルです。

書くたびにディスクまで書き出します。Agent Box の停止と起動をまたいで残ります。
"""

import json
import os
from pathlib import Path
from typing import Sequence

from .ports import Instruction, JournalEntry


class FileJournal:
    def __init__(self, path: str | os.PathLike) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)

    def entries(self) -> list[JournalEntry]:
        received: dict[int, JournalEntry] = {}
        done: set[int] = set()
        if self._path.exists():
            for line in self._path.read_text(encoding="utf-8").splitlines():
                try:
                    item = json.loads(line)
                except ValueError:
                    continue  # 書いている途中で落ちた行。書き終えていないので、無かったものとする
                if item["type"] == "received":
                    received[item["seq"]] = JournalEntry(
                        item["seq"], item["event_id"], item["text"], done=False
                    )
                elif item["type"] == "done":
                    done.update(item["seqs"])
        return [
            JournalEntry(e.seq, e.event_id, e.text, done=e.seq in done)
            for e in (received[seq] for seq in sorted(received))
        ]

    def record_received(self, instruction: Instruction) -> None:
        self._append(
            {
                "type": "received",
                "seq": instruction.seq,
                "event_id": instruction.event_id,
                "text": instruction.text,
            }
        )

    def record_done(self, seqs: Sequence[int]) -> None:
        self._append({"type": "done", "seqs": list(seqs)})

    def _append(self, item: dict) -> None:
        line = json.dumps(item, ensure_ascii=False) + "\n"
        with open(self._path, "a+b") as file:
            # 前回、行の途中で落ちていた場合は、改行を補ってから書く。
            file.seek(0, os.SEEK_END)
            if file.tell() > 0:
                file.seek(-1, os.SEEK_END)
                if file.read(1) != b"\n":
                    file.write(b"\n")
            file.write(line.encode("utf-8"))
            file.flush()
            os.fsync(file.fileno())
