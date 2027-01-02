#!/usr/bin/env python3
"""MVC-005 calendar aggregation integrity audit.

Reads existing checksum-verified parquet caches. Does not download.
Does not classify historical windows or emit Q1–Q5 results.
Rules: .cursor/rules/chronosentiment-core.mdc
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.mvc005.calendar_aggregate import (  # noqa: E402
    build_slot_ledger,
    ledger_by_open,
    resolve_next_interval,
    utc_iso,
)

WINDOWS = [
    {
        "label": "previously-examined-2024-11-2026-10",
        "parquet": "BTCUSDT_1m_2024-11_2026-10.parquet",
        "load_start": "2024-11-01T00:00:00+00:00",
        "load_end": "2026-10-31T23:59:00+00:00",
        "score_lo": "2024-11-01T00:00:00+00:00",
        "score_hi": "2026-11-01T00:00:00+00:00",
    },
    {
        "label": "previously-examined-forward",
        "parquet": "BTCUSDT_1m_daily_2026-11-01_2026-12-04.parquet",
        "load_start": "2026-11-01T00:00:00+00:00",
        "load_end": "2026-12-04T23:59:00+00:00",
        "score_lo": "2026-11-01T00:00:00+00:00",
        "score_hi": "2026-12-05T00:00:00+00:00",
    },
    {
        "label": "previously-examined-backward",
        "parquet": "BTCUSDT_1m_2023-11_2024-10.parquet",
        "load_start": "2023-11-01T00:00:00+00:00",
        "load_end": "2024-10-31T23:59:00+00:00",
        "score_lo": "2023-11-01T00:00:00+00:00",
        "score_hi": "2024-11-01T00:00:00+00:00",
    },
    {
        "label": "previously-examined-historical",
        "parquet": "BTCUSDT_1m_2022-09_2023-10.parquet",
        "load_start": "2022-09-01T00:00:00+00:00",
        "load_end": "2023-10-31T23:59:00+00:00",
        "score_lo": "2022-11-01T00:00:00+00:00",
        "score_hi": "2023-11-01T00:00:00+00:00",
    },
]


def _ms(iso: str) -> int:
    return int(pd.Timestamp(iso).timestamp() * 1000)


def _affected(ledger) -> List[Dict[str, Any]]:
    out = []
    for slot in ledger:
        if slot.status != "complete":
            out.append(slot.as_dict())
    return out


def audit_window(data_dir: Path, spec: Dict[str, str]) -> Dict[str, Any]:
    pq = data_dir / spec["parquet"]
    if not pq.exists():
        raise FileNotFoundError(f"missing parquet cache: {pq}")
    df = pd.read_parquet(pq)
    start_ms = _ms(spec["load_start"])
    end_ms = _ms(spec["load_end"])
    score_lo = _ms(spec["score_lo"])
    score_hi = _ms(spec["score_hi"])
    horizons = {}
    for horizon in ("15m", "1h"):
        ledger, complete, meta = build_slot_ledger(
            df, horizon, range_start_ms=start_ms, range_end_ms=end_ms
        )
        lmap = ledger_by_open(ledger)
        affected = _affected(ledger)
        complete_opens = complete["open_time_ms"].astype("int64") if len(complete) else pd.Series(dtype="int64")
        outside_load = []
        if len(complete):
            mask = (complete_opens < start_ms) | (complete_opens > end_ms)
            outside_load = [utc_iso(int(x)) for x in complete_opens[mask].tolist()]
        # t+1 availability on complete bars: exact next scheduled slot
        n_next_unavailable = 0
        next_unavailable_examples = []
        for open_ms in complete_opens.tolist():
            nxt = resolve_next_interval(lmap, int(open_ms), horizon)
            if not nxt["available"]:
                n_next_unavailable += 1
                if len(next_unavailable_examples) < 12:
                    next_unavailable_examples.append(
                        {
                            "origin_utc": utc_iso(int(open_ms)),
                            "next_utc": nxt["next_open_utc"],
                            "status": nxt["status"],
                            "reason": nxt["reason"],
                        }
                    )
        burn_20221031 = None
        if spec["label"] == "previously-examined-historical":
            d0 = _ms("2022-10-31T00:00:00+00:00")
            d1 = _ms("2022-11-01T00:00:00+00:00")
            n_burn = int(((complete_opens >= d0) & (complete_opens < d1)).sum()) if len(complete) else 0
            burn_20221031 = {
                "n_complete_bars_on_2022_10_31": n_burn,
                "note": "aggregation presence only; not scored origins",
            }
        horizons[horizon] = {
            "n_expected_slots": meta["n_expected_slots"],
            "n_complete": meta["n_complete"],
            "n_incomplete": meta["n_incomplete"],
            "n_missing": meta["n_missing"],
            "n_duplicate_1m_rows": meta["n_duplicate_rows"],
            "duplicate_open_time_ms": meta["duplicate_open_time_ms"],
            "first_complete_utc": utc_iso(int(complete_opens.iloc[0])) if len(complete) else None,
            "last_complete_utc": utc_iso(int(complete_opens.iloc[-1])) if len(complete) else None,
            "affected_slots": affected,
            "n_complete_opens_outside_load": len(outside_load),
            "complete_opens_outside_load": outside_load,
            "n_complete_origins_with_unavailable_next_interval": n_next_unavailable,
            "next_unavailable_examples": next_unavailable_examples,
            "n_complete_opens_before_score_lo": int((complete_opens < score_lo).sum()) if len(complete) else 0,
            "n_complete_opens_on_or_after_score_hi": int((complete_opens >= score_hi).sum()) if len(complete) else 0,
            "burn_2022_10_31": burn_20221031,
        }
    return {
        "label": spec["label"],
        "parquet": str(pq),
        "n_1m_rows": int(len(df)),
        "load_start": spec["load_start"],
        "load_end": spec["load_end"],
        "score_lo": spec["score_lo"],
        "score_hi": spec["score_hi"],
        "horizons": horizons,
    }


def march_gap_check(hist: Dict[str, Any]) -> Dict[str, Any]:
    h15 = hist["horizons"]["15m"]["affected_slots"]
    h1h = hist["horizons"]["1h"]["affected_slots"]
    want15 = [
        "2023-03-24T12:30:00+00:00",
        "2023-03-24T12:45:00+00:00",
        "2023-03-24T13:00:00+00:00",
        "2023-03-24T13:15:00+00:00",
        "2023-03-24T13:30:00+00:00",
        "2023-03-24T13:45:00+00:00",
    ]
    got15 = [s["open_utc"] for s in h15]
    got1h = [s["open_utc"] for s in h1h]
    return {
        "expected_15m_affected": want15,
        "actual_15m_affected": got15,
        "expected_1h_affected": [
            "2023-03-24T12:00:00+00:00",
            "2023-03-24T13:00:00+00:00",
        ],
        "actual_1h_affected": got1h,
        "first_complete_15m_after_gap": "2023-03-24T14:00:00+00:00",
        "first_complete_1h_after_gap": "2023-03-24T14:00:00+00:00",
        "pass": got15 == want15
        and got1h
        == ["2023-03-24T12:00:00+00:00", "2023-03-24T13:00:00+00:00"],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data-dir", default="/tmp/mvc005_readiness/parquet")
    ap.add_argument("--out-json", default="/tmp/mvc005_readiness/inventory/aggregation_integrity_audit.json")
    args = ap.parse_args()
    data_dir = Path(args.data_dir)
    windows = [audit_window(data_dir, spec) for spec in WINDOWS]
    hist = next(w for w in windows if w["label"] == "previously-examined-historical")
    gap = march_gap_check(hist)
    report = {
        "purpose": "MVC-005 aggregation integrity audit; no characterization",
        "download": False,
        "windows": windows,
        "march_2023_gap": gap,
        "ok": bool(gap["pass"])
        and all(
            h["n_duplicate_1m_rows"] == 0 and h["n_complete_opens_outside_load"] == 0
            for w in windows
            for h in w["horizons"].values()
        ),
    }
    out = Path(args.out_json)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"ok": report["ok"], "out": str(out), "gap_pass": gap["pass"]}, indent=2))
    return 0 if report["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
