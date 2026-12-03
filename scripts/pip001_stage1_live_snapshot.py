#!/usr/bin/env python3
"""CLI: corrected live T2 snapshot (non-interruptive; Coverage Plan v0.1.1 clocks)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.pip001_stage1.live_snapshot import run_cli

if __name__ == "__main__":
    raise SystemExit(run_cli())
