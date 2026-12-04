"""Durable JSONL journal with fsync and restart-safe append."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, Optional, TextIO


class DurableJsonlJournal:
    """Append-only JSONL; flush+fsync per write batch or each record."""

    def __init__(self, path: Path, *, fsync_every: int = 1):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fsync_every = max(1, int(fsync_every))
        self._n_since_sync = 0
        self._fh: TextIO = open(self.path, "a", encoding="utf-8")
        self.n_written = 0
        self.n_persist_fail = 0

    def append(self, row: Dict[str, Any]) -> None:
        try:
            self._fh.write(json.dumps(row, separators=(",", ":"), ensure_ascii=False) + "\n")
            self._n_since_sync += 1
            self.n_written += 1
            if self._n_since_sync >= self.fsync_every:
                self._fh.flush()
                os.fsync(self._fh.fileno())
                self._n_since_sync = 0
        except OSError:
            self.n_persist_fail += 1
            raise

    def close(self) -> None:
        try:
            self._fh.flush()
            os.fsync(self._fh.fileno())
        finally:
            self._fh.close()

    def __enter__(self) -> "DurableJsonlJournal":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()


def iter_jsonl(path: Path) -> Iterator[Dict[str, Any]]:
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            yield json.loads(line)


def count_jsonl(path: Path) -> int:
    n = 0
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                n += 1
    return n
