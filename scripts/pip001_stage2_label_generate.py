#!/usr/bin/env python3
"""Generate PIP-001 V1 opportunity labels under Label Spec Freeze."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.pip001_stage2.forecast_ledger import FORECAST_LEDGER_VERSION, write_forecast_ledger_jsonl
from research.pip001_stage2.labeler import hash_slice_bytes, label_bbo_stream
from research.pip001_stage2.policy import FREEZE_POLICY_VERSION, V1Policy


def iter_jsonl(path: Path):
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                yield json.loads(line)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--book-jsonl", action="append", required=True, help="BBO JSONL path (repeatable)")
    ap.add_argument("--out", required=True, help="Output labels JSON path")
    ap.add_argument("--session-id", default=None)
    ap.add_argument("--slice-kind", default="t2", choices=["t2", "fixture", "synthetic"])
    ap.add_argument("--boundary", default=None, help="e.g. closed | snapshot_exception_20261203_124213")
    ap.add_argument("--termination", default=None, help="e.g. TERMINATION_UNVERIFIED")
    ap.add_argument("--no-right-censor", action="store_true")
    ap.add_argument(
        "--forecast-ledger-out",
        default=None,
        help="Optional append-only tick forecast JSONL (Prediction Contract §1a; separate from outcome digest)",
    )
    args = ap.parse_args()

    paths = [str(Path(p).resolve()) for p in args.book_jsonl]
    for p in paths:
        if not Path(p).is_file():
            print(f"ERROR: missing tape: {p}", file=sys.stderr)
            return 2

    slice_hash = hash_slice_bytes(paths)
    rows = []
    for p in paths:
        rows.extend(iter_jsonl(Path(p)))

    result = label_bbo_stream(
        rows,
        policy=V1Policy(),
        dataset_slice_hash=slice_hash,
        slice_meta={
            "session_id": args.session_id,
            "slice_kind": args.slice_kind,
            "boundary": args.boundary,
            "termination": args.termination,
            "tape_paths": paths,
            "freeze_policy_version": FREEZE_POLICY_VERSION,
        },
        right_censor_at_end=not args.no_right_censor,
    )

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = json.loads(result.canonical_json())
    payload["outcome_digest"] = result.outcome_digest()
    out.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    forecast_out = None
    forecast_digest = None
    reconcile = result.reconcile_forecasts()
    if args.forecast_ledger_out:
        forecast_out = Path(args.forecast_ledger_out)
        forecast_out.parent.mkdir(parents=True, exist_ok=True)
        write_forecast_ledger_jsonl(forecast_out, result.forecasts)
        forecast_digest = result.forecast_digest()
        if not reconcile.ok:
            print(json.dumps({"ok": False, "reconcile": reconcile.to_dict()}, indent=2), file=sys.stderr)
            return 3

    print(
        json.dumps(
            {
                "ok": True,
                "out": str(out),
                "n_episodes": len(result.episodes),
                "n_rejects_insuff_liq": result.n_rejects_insuff_liq,
                "n_valid_bbo": result.n_valid_bbo,
                "n_forecast_records": len(result.forecasts),
                "forecast_ledger_out": str(forecast_out) if forecast_out else None,
                "forecast_digest": forecast_digest,
                "forecast_ledger_version": FORECAST_LEDGER_VERSION,
                "forecast_reconcile_ok": reconcile.ok,
                "dataset_slice_hash": slice_hash,
                "outcome_digest": result.outcome_digest(),
                "freeze_policy_version": FREEZE_POLICY_VERSION,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
