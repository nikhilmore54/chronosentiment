#!/usr/bin/env python3
"""CLI: deterministic replay fingerprint for a bookTicker journal."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.pip001_stage1.replay import assert_replay_deterministic


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--journal", type=Path, required=True)
    args = p.parse_args()
    print(json.dumps(assert_replay_deterministic(args.journal), indent=2))


if __name__ == "__main__":
    main()
