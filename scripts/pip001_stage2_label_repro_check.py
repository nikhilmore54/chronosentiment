#!/usr/bin/env python3
"""Reproducibility check: two independent label runs must match outcome_digest."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.pip001_stage2.labeler import hash_slice_bytes, label_bbo_stream
from research.pip001_stage2.policy import V1Policy


def iter_jsonl(path: Path):
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                yield json.loads(line)


def run_once(paths: list[str]):
    rows = []
    for p in paths:
        rows.extend(iter_jsonl(Path(p)))
    slice_hash = hash_slice_bytes(paths)
    return label_bbo_stream(rows, policy=V1Policy(), dataset_slice_hash=slice_hash)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--book-jsonl", action="append", required=True)
    args = ap.parse_args()
    paths = [str(Path(p).resolve()) for p in args.book_jsonl]
    for p in paths:
        if not Path(p).is_file():
            print(f"ERROR: missing tape: {p}", file=sys.stderr)
            return 2
    a = run_once(paths)
    b = run_once(paths)
    ok = a.outcome_digest() == b.outcome_digest() and a.canonical_json() == b.canonical_json()
    print(
        json.dumps(
            {
                "repro_ok": ok,
                "digest_a": a.outcome_digest(),
                "digest_b": b.outcome_digest(),
                "n_episodes": len(a.episodes),
                "dataset_slice_hash": a.dataset_slice_hash,
            },
            indent=2,
        )
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
