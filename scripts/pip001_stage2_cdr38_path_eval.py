#!/usr/bin/env python3
"""
CDR-38 path evaluation: V1 vs persist_mid on immutable 8a052e8f.

Uses existing compare episode JSONs (does not overwrite authorized V1 labels).
Streams BBO once to compute MFE/MAE + barrier-touch reachability while held.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.pip001_stage2.bbo import normalize_row
from research.pip001_stage2.policy import BPS, V1Policy

TARGET_BPS = 20.0
STOP_BPS = 30.0


@dataclass
class PathState:
    opportunity_id: str
    direction: str
    entry_px: float
    entry_utc_ms: int
    exit_utc_ms: Optional[int]
    outcome: str
    reason: Optional[str]
    gross: Optional[float]
    net: Optional[float]
    fees: Optional[float]
    slip: Optional[float]
    mfe_bps: float = 0.0
    mae_bps: float = 0.0
    touched_target: bool = False
    touched_stop: bool = False
    n_marks: int = 0


def _mark(direction: str, bid: float, ask: float) -> float:
    return bid if direction == "LONG" else ask


def _fav_bps(direction: str, entry_px: float, mark: float) -> float:
    if direction == "LONG":
        return (mark - entry_px) / entry_px / BPS
    return (entry_px - mark) / entry_px / BPS


def _adv_bps(direction: str, entry_px: float, mark: float) -> float:
    return -_fav_bps(direction, entry_px, mark)


def _levels(direction: str, entry_px: float) -> Tuple[float, float]:
    if direction == "LONG":
        return entry_px * (1.0 + TARGET_BPS * BPS), entry_px * (1.0 - STOP_BPS * BPS)
    return entry_px * (1.0 - TARGET_BPS * BPS), entry_px * (1.0 + STOP_BPS * BPS)


def load_filled_paths(labels_path: Path) -> List[PathState]:
    payload = json.loads(labels_path.read_text(encoding="utf-8"))
    out: List[PathState] = []
    for e in payload["episodes"]:
        if e.get("entry_px") is None or e.get("entry_utc_ms") is None:
            continue  # INSUFF / never filled
        out.append(
            PathState(
                opportunity_id=e["opportunity_id"],
                direction=e["direction"],
                entry_px=float(e["entry_px"]),
                entry_utc_ms=int(e["entry_utc_ms"]),
                exit_utc_ms=int(e["exit_utc_ms"]) if e.get("exit_utc_ms") is not None else None,
                outcome=e["outcome"],
                reason=e.get("reason"),
                gross=e.get("gross"),
                net=e.get("net"),
                fees=e.get("fees"),
                slip=e.get("slip"),
            )
        )
    return out


def annotate_paths(book_jsonl: Path, paths: List[PathState]) -> None:
    """Single-pass BBO walk; mutate paths with MFE/MAE/touches."""
    by_entry: Dict[int, List[PathState]] = defaultdict(list)
    for p in paths:
        by_entry[p.entry_utc_ms].append(p)
    active: List[PathState] = []
    # sort exits for closed episodes
    open_ids = {p.opportunity_id for p in paths}

    with book_jsonl.open("r", encoding="utf-8") as fh:
        for i, line in enumerate(fh):
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            ev = normalize_row(row, raw_index=i)
            if ev is None or not ev.valid:
                continue
            t = ev.receive_utc_ms
            # activate entries at this timestamp
            for p in by_entry.get(t, []):
                active.append(p)
            still: List[PathState] = []
            for p in active:
                if p.exit_utc_ms is not None and t > p.exit_utc_ms:
                    continue  # closed on prior event; marks on exit event still counted when t==exit
                if p.exit_utc_ms is not None and t < p.entry_utc_ms:
                    still.append(p)
                    continue
                if t < p.entry_utc_ms:
                    still.append(p)
                    continue
                # include exit event (t == exit_utc_ms)
                if p.exit_utc_ms is not None and t > p.exit_utc_ms:
                    continue
                mark = _mark(p.direction, ev.bid, ev.ask)
                fav = _fav_bps(p.direction, p.entry_px, mark)
                adv = _adv_bps(p.direction, p.entry_px, mark)
                if fav > p.mfe_bps:
                    p.mfe_bps = fav
                if adv > p.mae_bps:
                    p.mae_bps = adv
                tgt, stp = _levels(p.direction, p.entry_px)
                if p.direction == "LONG":
                    if mark >= tgt:
                        p.touched_target = True
                    if mark <= stp:
                        p.touched_stop = True
                else:
                    if mark <= tgt:
                        p.touched_target = True
                    if mark >= stp:
                        p.touched_stop = True
                p.n_marks += 1
                if p.exit_utc_ms is None or t < p.exit_utc_ms:
                    still.append(p)
                # at exit timestamp: counted mark then drop
            active = still


def _pct(xs: List[float], p: float) -> Optional[float]:
    if not xs:
        return None
    ys = sorted(xs)
    if len(ys) == 1:
        return ys[0]
    k = (len(ys) - 1) * p
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return ys[int(k)]
    return ys[f] * (c - k) + ys[c] * (k - f)


def summarize_side(paths: List[PathState], side: Optional[str] = None) -> Dict[str, Any]:
    subset = [p for p in paths if side is None or p.direction == side]
    completed = [p for p in subset if p.outcome in ("HIT", "MISS")]
    nets = [float(p.net) for p in completed if p.net is not None]
    grosses = [float(p.gross) for p in completed if p.gross is not None]
    mfes = [p.mfe_bps for p in subset]
    maes = [p.mae_bps for p in subset]
    holds = []
    for p in subset:
        if p.exit_utc_ms is not None:
            holds.append(float(p.exit_utc_ms - p.entry_utc_ms))
    reasons = Counter(p.reason for p in subset if p.reason)
    outcomes = Counter(p.outcome for p in subset)
    return {
        "n_filled": len(subset),
        "n_completed_hit_miss": len(completed),
        "outcomes": dict(outcomes),
        "reasons": dict(reasons),
        "hit": outcomes.get("HIT", 0),
        "miss": outcomes.get("MISS", 0),
        "mean_net": statistics.fmean(nets) if nets else None,
        "sum_net": sum(nets) if nets else 0.0,
        "mean_gross": statistics.fmean(grosses) if grosses else None,
        "sum_gross": sum(grosses) if grosses else 0.0,
        "mfe_bps_mean": statistics.fmean(mfes) if mfes else None,
        "mfe_bps_p50": _pct(mfes, 0.5),
        "mfe_bps_p90": _pct(mfes, 0.9),
        "mae_bps_mean": statistics.fmean(maes) if maes else None,
        "mae_bps_p50": _pct(maes, 0.5),
        "mae_bps_p90": _pct(maes, 0.9),
        "frac_mfe_ge_20bps": (sum(1 for x in mfes if x >= 20.0) / len(mfes)) if mfes else None,
        "frac_mfe_ge_12bps": (sum(1 for x in mfes if x >= 12.0) / len(mfes)) if mfes else None,
        "frac_touched_target": (sum(1 for p in subset if p.touched_target) / len(subset)) if subset else None,
        "frac_touched_stop": (sum(1 for p in subset if p.touched_stop) / len(subset)) if subset else None,
        "n_touched_target": sum(1 for p in subset if p.touched_target),
        "n_touched_stop": sum(1 for p in subset if p.touched_stop),
        "hold_ms_p50": _pct(holds, 0.5),
        "hold_ms_p90": _pct(holds, 0.9),
    }


def summarize_labels_meta(labels_path: Path) -> Dict[str, Any]:
    payload = json.loads(labels_path.read_text(encoding="utf-8"))
    eps = payload["episodes"]
    outcomes = Counter(e["outcome"] for e in eps)
    reasons = Counter(e.get("reason") for e in eps if e.get("reason"))
    dirs = Counter(e["direction"] for e in eps if e.get("entry_px") is not None)
    return {
        "n_episodes": len(eps),
        "n_valid_bbo": payload.get("n_valid_bbo"),
        "n_forecasts": payload.get("n_forecasts"),
        "n_non_actionable": payload.get("n_non_actionable"),
        "n_rejects_insuff_liq": payload.get("n_rejects_insuff_liq"),
        "outcomes_all_episodes": dict(outcomes),
        "reasons": dict(reasons),
        "filled_direction_counts": dict(dirs),
        "proposal_policy_version": (payload.get("versions") or {}).get("proposal_policy_version"),
        "freeze_policy_version": (payload.get("versions") or {}).get("freeze_policy_version"),
        "outcome_digest": payload.get("outcome_digest"),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--book-jsonl", required=True)
    ap.add_argument("--v1-labels", required=True)
    ap.add_argument("--persist-labels", required=True)
    ap.add_argument("--forecast-summary", default=None, help="Optional compare_summary.json for ledger verify")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    book = Path(args.book_jsonl)
    v1_labels = Path(args.v1_labels)
    pm_labels = Path(args.persist_labels)
    for p in (book, v1_labels, pm_labels):
        if not p.is_file():
            print(f"ERROR: missing {p}", file=sys.stderr)
            return 2

    ledger_verify = None
    if args.forecast_summary:
        fs = json.loads(Path(args.forecast_summary).read_text())
        ledger_verify = {
            "source": str(args.forecast_summary),
            "ok": all(s.get("forecast_reconcile_ok") for s in fs.get("summaries", [])),
            "summaries": [
                {
                    "label": s["label"],
                    "n_valid_bbo": s["n_valid_bbo"],
                    "n_forecast_records": s["n_forecast_records"],
                    "forecast_reconcile_ok": s["forecast_reconcile_ok"],
                    "forecast_classes": s["forecast_classes"],
                }
                for s in fs.get("summaries", [])
            ],
            "v1_forecast_fabrication": False,
            "note": "Tick forecast ledgers from compare copies only; authorized Freeze V1 package has no fabricated retrospective ledger.",
        }

    v1_paths = load_filled_paths(v1_labels)
    pm_paths = load_filled_paths(pm_labels)
    # Annotate both in one BBO pass via combined active sets — two sequential passes is simpler/safer.
    print("annotating V1 paths…", flush=True)
    annotate_paths(book, v1_paths)
    print("annotating persist_mid paths…", flush=True)
    annotate_paths(book, pm_paths)

    report = {
        "ok": True,
        "session": "8a052e8f-6a37-4d3a-9d2e-7eaa7635b06b",
        "freeze_policy_version": "pip001_label_spec_freeze_v1.0.0-20261204",
        "candidate_proposal_version": "pip001_proposal_v0.2.0-candidate_persist_mid",
        "sample_note": "~90m replacement soak; temporally dependent episodes; not i.i.d.",
        "ledger_verify": ledger_verify,
        "v1": {
            "meta": summarize_labels_meta(v1_labels),
            "all_filled": summarize_side(v1_paths),
            "long": summarize_side(v1_paths, "LONG"),
            "short": summarize_side(v1_paths, "SHORT"),
        },
        "persist_mid": {
            "meta": summarize_labels_meta(pm_labels),
            "all_filled": summarize_side(pm_paths),
            "long": summarize_side(pm_paths, "LONG"),
            "short": summarize_side(pm_paths, "SHORT"),
        },
    }

    # Deltas / research question
    a = report["v1"]["all_filled"]
    b = report["persist_mid"]["all_filled"]
    report["delta_persist_minus_v1"] = {
        "mean_net": (None if a["mean_net"] is None or b["mean_net"] is None else b["mean_net"] - a["mean_net"]),
        "sum_net": b["sum_net"] - a["sum_net"],
        "mfe_bps_mean": (
            None if a["mfe_bps_mean"] is None or b["mfe_bps_mean"] is None else b["mfe_bps_mean"] - a["mfe_bps_mean"]
        ),
        "mfe_bps_p50": (
            None if a["mfe_bps_p50"] is None or b["mfe_bps_p50"] is None else b["mfe_bps_p50"] - a["mfe_bps_p50"]
        ),
        "frac_mfe_ge_12bps": (
            None
            if a["frac_mfe_ge_12bps"] is None or b["frac_mfe_ge_12bps"] is None
            else b["frac_mfe_ge_12bps"] - a["frac_mfe_ge_12bps"]
        ),
        "frac_touched_target": (
            None
            if a["frac_touched_target"] is None or b["frac_touched_target"] is None
            else b["frac_touched_target"] - a["frac_touched_target"]
        ),
        "n_filled": b["n_filled"] - a["n_filled"],
        "n_invalidation": b["reasons"].get("INVALIDATION", 0) - a["reasons"].get("INVALIDATION", 0),
    }

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"ok": True, "out": str(out), "delta": report["delta_persist_minus_v1"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
