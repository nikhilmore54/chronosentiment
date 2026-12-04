#!/usr/bin/env python3
"""
Compare V1 proposal vs persist_mid candidate on the same BBO tape.

Does NOT overwrite V1 labels. Writes parallel candidate outputs + summary JSON.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.pip001_stage2.forecast_ledger import write_forecast_ledger_jsonl
from research.pip001_stage2.labeler import LabelRunResult, hash_slice_bytes, label_bbo_stream
from research.pip001_stage2.policy import (
    FREEZE_POLICY_VERSION,
    PROPOSAL_PERSIST_MID_VERSION,
    PROPOSAL_POLICY_VERSION,
    V1Policy,
    persist_mid_candidate_policy,
)


def iter_jsonl(path: Path) -> Iterator[Dict[str, Any]]:
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                yield json.loads(line)


def _hold_ms(episodes: List[Any]) -> List[float]:
    holds: List[float] = []
    for e in episodes:
        if e.entry_utc_ms is not None and e.exit_utc_ms is not None:
            holds.append(float(e.exit_utc_ms - e.entry_utc_ms))
    return holds


def summarize(run: LabelRunResult, *, label: str) -> Dict[str, Any]:
    reasons = Counter(e.reason for e in run.episodes if e.reason)
    outcomes = Counter(e.outcome for e in run.episodes)
    forecast_classes = Counter(f.actionability for f in run.forecasts)
    holds = _hold_ms(run.episodes)
    n_inv = reasons.get("INVALIDATION", 0)
    n_filled = forecast_classes.get("ENTRY_FILLED", 0)
    n_prop = forecast_classes.get("ACTIONABLE_PROPOSAL", 0)
    n_hit = outcomes.get("HIT", 0)
    n_miss = outcomes.get("MISS", 0)
    completed = n_hit + n_miss
    return {
        "label": label,
        "proposal_policy_version": run.versions.get("proposal_policy_version"),
        "freeze_policy_version": run.versions.get("freeze_policy_version"),
        "n_valid_bbo": run.n_valid_bbo,
        "n_forecast_records": len(run.forecasts),
        "n_forecasts_counter": run.n_forecasts,
        "n_non_actionable": run.n_non_actionable,
        "n_episodes": len(run.episodes),
        "n_rejects_insuff_liq": run.n_rejects_insuff_liq,
        "outcomes": dict(outcomes),
        "reasons": dict(reasons),
        "forecast_classes": dict(forecast_classes),
        "n_actionable_proposals": n_prop,
        "n_entry_filled": n_filled,
        "coverage_proposal_per_valid_bbo": (n_prop / run.n_valid_bbo) if run.n_valid_bbo else None,
        "churn_invalidation_per_filled": (n_inv / n_filled) if n_filled else None,
        "invalidation_share_of_completed": (n_inv / completed) if completed else None,
        "hold_ms_p50": statistics.median(holds) if holds else None,
        "hold_ms_p90": statistics.quantiles(holds, n=10)[8] if len(holds) >= 10 else (max(holds) if holds else None),
        "outcome_digest": run.outcome_digest(),
        "forecast_digest": run.forecast_digest(),
        "forecast_reconcile_ok": run.reconcile_forecasts().ok,
    }


def write_labels(path: Path, run: LabelRunResult) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.loads(run.canonical_json())
    payload["outcome_digest"] = run.outcome_digest()
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--book-jsonl", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--session-id", default=None)
    ap.add_argument("--persist-n", type=int, default=5)
    ap.add_argument("--min-mid-excursion-bps", type=float, default=0.0)
    ap.add_argument("--skip-v1", action="store_true", help="Only run candidate (still does not touch V1 files)")
    ap.add_argument("--max-rows", type=int, default=None, help="Optional cap for smoke compare")
    args = ap.parse_args()

    book = Path(args.book_jsonl)
    if not book.is_file():
        print(f"ERROR: missing tape {book}", file=sys.stderr)
        return 2

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    paths = [str(book.resolve())]
    slice_hash = hash_slice_bytes(paths)
    def load_rows() -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for i, row in enumerate(iter_jsonl(book)):
            if args.max_rows is not None and i >= args.max_rows:
                break
            out.append(row)
        return out

    # Dual pass streams from disk independently when max_rows unset would still
    # need two reads; for simplicity load once (tape ~1.6GiB JSONL).
    rows = load_rows()

    slice_meta = {
        "session_id": args.session_id,
        "slice_kind": "t2_compare",
        "freeze_policy_version": FREEZE_POLICY_VERSION,
        "tape_paths": paths,
        "compare": "v1_vs_persist_mid",
        "max_rows": args.max_rows,
    }

    summaries = []
    if not args.skip_v1:
        v1 = label_bbo_stream(
            rows,
            policy=V1Policy(),
            dataset_slice_hash=slice_hash,
            slice_meta={**slice_meta, "proposal_run": PROPOSAL_POLICY_VERSION},
        )
        write_labels(out_dir / "labels_v1_compare_copy.json", v1)
        write_forecast_ledger_jsonl(out_dir / "forecasts_v1_compare_copy.jsonl", v1.forecasts)
        summaries.append(summarize(v1, label="v1"))
        # Never write over frozen V1 baseline paths — this is an explicit compare copy only.

    cand_policy = persist_mid_candidate_policy(
        persist_n=args.persist_n,
        min_mid_excursion_bps=args.min_mid_excursion_bps,
    )
    cand = label_bbo_stream(
        rows,
        policy=cand_policy,
        dataset_slice_hash=slice_hash,
        slice_meta={
            **slice_meta,
            "proposal_run": PROPOSAL_PERSIST_MID_VERSION,
            "persist_n": args.persist_n,
            "min_mid_excursion_bps": args.min_mid_excursion_bps,
        },
    )
    write_labels(out_dir / "labels_persist_mid_candidate.json", cand)
    write_forecast_ledger_jsonl(out_dir / "forecasts_persist_mid_candidate.jsonl", cand.forecasts)
    summaries.append(summarize(cand, label="persist_mid"))

    delta = None
    if len(summaries) == 2:
        a, b = summaries[0], summaries[1]
        delta = {
            "delta_n_episodes": b["n_episodes"] - a["n_episodes"],
            "delta_n_actionable_proposals": b["n_actionable_proposals"] - a["n_actionable_proposals"],
            "delta_n_entry_filled": b["n_entry_filled"] - a["n_entry_filled"],
            "delta_invalidations": b["reasons"].get("INVALIDATION", 0) - a["reasons"].get("INVALIDATION", 0),
            "delta_coverage_proposal_per_valid_bbo": (
                (b["coverage_proposal_per_valid_bbo"] or 0) - (a["coverage_proposal_per_valid_bbo"] or 0)
            ),
            "delta_churn_invalidation_per_filled": (
                (b["churn_invalidation_per_filled"] or 0) - (a["churn_invalidation_per_filled"] or 0)
            ),
            "delta_hold_ms_p50": (
                None
                if a["hold_ms_p50"] is None or b["hold_ms_p50"] is None
                else b["hold_ms_p50"] - a["hold_ms_p50"]
            ),
            "note": "Outcomes temporally dependent; not i.i.d. trial counts.",
        }

    report = {
        "ok": True,
        "dataset_slice_hash": slice_hash,
        "freeze_policy_version": FREEZE_POLICY_VERSION,
        "candidate_proposal_version": PROPOSAL_PERSIST_MID_VERSION,
        "persist_n": args.persist_n,
        "min_mid_excursion_bps": args.min_mid_excursion_bps,
        "n_rows_labeled": len(rows),
        "summaries": summaries,
        "delta_persist_mid_minus_v1": delta,
        "v1_baseline_immutable": True,
    }
    (out_dir / "compare_summary.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
