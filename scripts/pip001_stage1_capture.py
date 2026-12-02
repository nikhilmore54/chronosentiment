#!/usr/bin/env python3
"""CLI entry: PIP-001 Stage 1 T2 capture (paper/data only; no trading/labels)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.pip001_stage1.capture import main

if __name__ == "__main__":
    main()
