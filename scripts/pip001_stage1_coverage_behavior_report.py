#!/usr/bin/env python3
"""CLI: offline PIP-001 Stage 2 T2 coverage behaviour report (Coverage Plan v0.1.1)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.pip001_stage1.coverage_behavior import run_cli

if __name__ == "__main__":
    raise SystemExit(run_cli())
