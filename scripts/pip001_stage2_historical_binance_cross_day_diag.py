#!/usr/bin/env python3
"""
PIP-001 historical cross-day diagnostic on Binance public BTCUSDT spot data.

Candle/trade analogue of CDR-39..42 H4 availability + H5 first-passage selection.
NOT an exact BBO/OFI reproduction. No bid/ask reconstruction. No new indicators.
Frozen references: 12 bps hurdle, 1m/5m/15m, materiality 0.58, complete-forward-only.

Rules: .cursor/rules/chronosentiment-core.mdc
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.pip001_stage2.policy import BPS

RT_COST_BPS = 12.0
MATERIALITY = 0.58
PERSIST_N = 5
DECISION_STRIDE_S = 60
HORIZONS_S = {"1m": 60, "5m": 300, "15m": 900}
HORIZON_ROLES = {"1m": "primary", "5m": "secondary", "15m": "exploratory"}

OUTCOME_NEITHER = 0
OUTCOME_LONG_FIRST = 1
OUTCOME_SHORT_FIRST = 2
OUTCOME_BOTH_TIE = 3
OUTCOME_AMBIGUOUS = 4

OUTCOME_NAMES = {
    OUTCOME_NEITHER: "neither",
    OUTCOME_LONG_FIRST: "long_first",
    OUTCOME_SHORT_FIRST: "short_first",
    OUTCOME_BOTH_TIE: "both_tie",
    OUTCOME_AMBIGUOUS: "ambiguous_same_candle",
}


def _to_ms(ts: int) -> int:
    """Spot archives moved from ms to microseconds in 2025 — detect per value."""
    # 13 digits ~ ms; 16 digits ~ us. Use magnitude, not calendar assumption.
    if ts >= 10**15:  # microseconds
        return ts // 1000
    if ts >= 10**12:  # milliseconds
        return ts
    if ts >= 10**9:  # seconds
        return ts * 1000
    raise ValueError(f"unrecognized timestamp magnitude: {ts}")


def _unit_label(ts: int) -> str:
    if ts >= 10**15:
        return "microseconds"
    if ts >= 10**12:
        return "milliseconds"
    if ts >= 10**9:
        return "seconds"
    return "unknown"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_checksum(zip_path: Path) -> Dict[str, Any]:
    csum_path = Path(str(zip_path) + ".CHECKSUM")
    if not csum_path.exists():
        return {"ok": False, "error": "missing_checksum_file", "path": str(zip_path)}
    expected = csum_path.read_text(encoding="utf-8").split()[0].strip()
    actual = sha256_file(zip_path)
    return {
        "ok": expected == actual,
        "path": str(zip_path),
        "expected_sha256": expected,
        "actual_sha256": actual,
    }


@dataclass
class KlinesDay:
    day: str
    open_time_ms: np.ndarray  # int64, ms
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray
    raw_ts_unit: str
    integrity: Dict[str, Any]


@dataclass
class AggDay:
    day: str
    agg_id: np.ndarray
    price: np.ndarray
    qty: np.ndarray
    time_ms: np.ndarray
    is_buyer_maker: np.ndarray  # bool
    signed_qty: np.ndarray
    raw_ts_unit: str
    integrity: Dict[str, Any]


def load_klines_zip(path: Path, day: str) -> KlinesDay:
    with zipfile.ZipFile(path) as z:
        name = z.namelist()[0]
        raw = z.open(name).read().decode("utf-8", errors="replace")
    lines = [ln for ln in raw.splitlines() if ln.strip()]
    start = 0
    if lines and not lines[0].split(",")[0].lstrip("-").isdigit():
        start = 1
    ots_raw: List[int] = []
    o: List[float] = []
    h: List[float] = []
    l: List[float] = []
    c: List[float] = []
    v: List[float] = []
    for ln in lines[start:]:
        p = ln.split(",")
        ots_raw.append(int(p[0]))
        o.append(float(p[1]))
        h.append(float(p[2]))
        l.append(float(p[3]))
        c.append(float(p[4]))
        v.append(float(p[5]))
    ots_raw_a = np.asarray(ots_raw, dtype=np.int64)
    unit = _unit_label(int(ots_raw_a[0])) if len(ots_raw_a) else "unknown"
    ot_ms = np.asarray([_to_ms(int(x)) for x in ots_raw_a], dtype=np.int64)
    oo = np.asarray(o, dtype=np.float64)
    hh = np.asarray(h, dtype=np.float64)
    ll = np.asarray(l, dtype=np.float64)
    cc = np.asarray(c, dtype=np.float64)
    vv = np.asarray(v, dtype=np.float64)

    n = len(ot_ms)
    expected = 86400
    diffs = np.diff(ot_ms) if n > 1 else np.asarray([], dtype=np.int64)
    gap_idx = np.flatnonzero(diffs != 1000) if len(diffs) else np.asarray([], dtype=np.int64)
    # missing seconds vs full UTC day
    day_start = int(
        datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000
    )
    expected_grid = day_start + np.arange(expected, dtype=np.int64) * 1000
    present = set(int(x) for x in ot_ms)
    missing = [int(x) for x in expected_grid if int(x) not in present]
    dup = int(n - len(np.unique(ot_ms)))
    mono = bool(np.all(diffs > 0)) if len(diffs) else True
    ohlc_ok = bool(np.all((hh >= oo) & (hh >= cc) & (hh >= ll) & (ll <= oo) & (ll <= cc) & (oo > 0) & (cc > 0)))
    integrity = {
        "n_rows": n,
        "expected_seconds": expected,
        "raw_ts_unit": unit,
        "monotonic_open_time": mono,
        "n_non_1s_steps": int(len(gap_idx)),
        "n_duplicates": dup,
        "n_missing_seconds": len(missing),
        "missing_seconds_sample_ms": missing[:20],
        "gap_step_ms_sample": [int(diffs[i]) for i in gap_idx[:20]],
        "ohlc_sanity_ok": ohlc_ok,
        "preserve_gaps_no_ffill": True,
    }
    # Build gap mask on the observed series: True where next second is missing/jump
    gap_after = np.zeros(n, dtype=np.bool_)
    if len(gap_idx):
        gap_after[gap_idx] = True
    integrity["gap_after"] = gap_after  # kept until day processing strips it
    return KlinesDay(day, ot_ms, oo, hh, ll, cc, vv, unit, integrity)


def load_agg_zip(path: Path, day: str) -> AggDay:
    with zipfile.ZipFile(path) as z:
        name = z.namelist()[0]
        raw = z.open(name).read().decode("utf-8", errors="replace")
    lines = [ln for ln in raw.splitlines() if ln.strip()]
    start = 0
    if lines and not lines[0].split(",")[0].lstrip("-").isdigit():
        start = 1
    ids: List[int] = []
    px: List[float] = []
    qty: List[float] = []
    ts: List[int] = []
    ibm: List[bool] = []
    for ln in lines[start:]:
        p = ln.split(",")
        ids.append(int(p[0]))
        px.append(float(p[1]))
        qty.append(float(p[2]))
        ts.append(int(p[5]))
        ibm.append(p[6].strip().lower() in ("true", "1"))
    id_a = np.asarray(ids, dtype=np.int64)
    px_a = np.asarray(px, dtype=np.float64)
    qty_a = np.asarray(qty, dtype=np.float64)
    ts_raw = np.asarray(ts, dtype=np.int64)
    unit = _unit_label(int(ts_raw[0])) if len(ts_raw) else "unknown"
    ts_ms = np.asarray([_to_ms(int(x)) for x in ts_raw], dtype=np.int64)
    ibm_a = np.asarray(ibm, dtype=np.bool_)
    signed = np.where(ibm_a, -qty_a, qty_a)
    # order by agg id then time (stable)
    order = np.lexsort((ts_ms, id_a))
    id_a, px_a, qty_a, ts_ms, ibm_a, signed = (
        id_a[order],
        px_a[order],
        qty_a[order],
        ts_ms[order],
        ibm_a[order],
        signed[order],
    )
    id_diff = np.diff(id_a) if len(id_a) else np.asarray([], dtype=np.int64)
    n_id_gaps = int(np.sum(id_diff != 1)) if len(id_diff) else 0
    n_id_dup = int(len(id_a) - len(np.unique(id_a)))
    time_mono = bool(np.all(np.diff(ts_ms) >= 0)) if len(ts_ms) > 1 else True
    integrity = {
        "n_rows": int(len(id_a)),
        "raw_ts_unit": unit,
        "agg_id_monotonic_unit_steps": n_id_gaps == 0,
        "n_agg_id_nonunit_steps": n_id_gaps,
        "n_agg_id_duplicates": n_id_dup,
        "time_nondecreasing": time_mono,
        "signed_flow_convention": "is_buyer_maker=True → sell aggressor (−qty); False → buy aggressor (+qty)",
    }
    return AggDay(day, id_a, px_a, qty_a, ts_ms, ibm_a, signed, unit, integrity)


def decision_indices(n: int, stride_s: int, horizon_s: int, gap_after: np.ndarray) -> np.ndarray:
    """Completed-candle decisions every stride_s with complete forward window and no gap cross."""
    out: List[int] = []
    # index i is the decision candle (info at close of i); forward uses i+1 .. i+horizon_s
    max_i = n - 1 - horizon_s
    # Need PERSIST_N prior stride returns → earliest index = PERSIST_N * stride_s
    i = PERSIST_N * stride_s
    # Align to stride grid ending on second boundaries (indices 59, 119, ...)
    if i % stride_s != stride_s - 1:
        i = i + (stride_s - 1 - (i % stride_s))
    while i <= max_i:
        if i - stride_s < 0:
            i += stride_s
            continue
        # drop if any gap in [i, i+horizon_s) — forward window must be contiguous
        window_gaps = gap_after[i : i + horizon_s]
        if len(window_gaps) < horizon_s or np.any(window_gaps):
            i += stride_s
            continue
        out.append(i)
        i += stride_s
    return np.asarray(out, dtype=np.int64)


def first_passage_candle(
    high: np.ndarray,
    low: np.ndarray,
    close: np.ndarray,
    entry: float,
    start: int,
    horizon_s: int,
    hurdle_bps: float,
) -> Tuple[int, float, float, float, float, bool]:
    """
    Scan 1s candles after decision (start+1 .. start+horizon_s inclusive end index).
    Returns outcome, mfe_long, mfe_short, gross_long_close, gross_short_close, ambiguous_flag.
    Ambiguous: both +hurdle and -hurdle touched inside the same 1s candle (high/low).
    """
    end = start + horizon_s
    path_h = high[start + 1 : end + 1]
    path_l = low[start + 1 : end + 1]
    path_c = close[start + 1 : end + 1]
    if len(path_c) == 0:
        return OUTCOME_NEITHER, 0.0, 0.0, 0.0, 0.0, False

    fav_l = (path_h - entry) / entry / BPS
    fav_s = (entry - path_l) / entry / BPS
    mfe_l = float(fav_l.max())
    mfe_s = float(fav_s.max())
    gross_l = float((path_c[-1] - entry) / entry / BPS)
    gross_s = float((entry - path_c[-1]) / entry / BPS)

    hit_l = np.flatnonzero(fav_l >= hurdle_bps)
    hit_s = np.flatnonzero(fav_s >= hurdle_bps)
    has_l = len(hit_l) > 0
    has_s = len(hit_s) > 0
    if not has_l and not has_s:
        return OUTCOME_NEITHER, mfe_l, mfe_s, gross_l, gross_s, False
    if has_l and not has_s:
        return OUTCOME_LONG_FIRST, mfe_l, mfe_s, gross_l, gross_s, False
    if has_s and not has_l:
        return OUTCOME_SHORT_FIRST, mfe_l, mfe_s, gross_l, gross_s, False

    tl = int(hit_l[0])
    ts = int(hit_s[0])
    if tl < ts:
        return OUTCOME_LONG_FIRST, mfe_l, mfe_s, gross_l, gross_s, False
    if ts < tl:
        return OUTCOME_SHORT_FIRST, mfe_l, mfe_s, gross_l, gross_s, False
    # same candle index → ambiguous without trade ordering
    return OUTCOME_AMBIGUOUS, mfe_l, mfe_s, gross_l, gross_s, True


def first_passage_trades(
    trade_px: np.ndarray,
    trade_t_ms: np.ndarray,
    entry: float,
    t0_ms: int,
    horizon_ms: int,
    hurdle_bps: float,
) -> Optional[int]:
    """Return LONG_FIRST / SHORT_FIRST / BOTH_TIE / NEITHER using sequential trades; None if no trades."""
    if len(trade_px) == 0:
        return None
    t1 = t0_ms + horizon_ms
    # trades strictly after decision candle open_time+1000ms? decision at close of second t0..t0+999
    # Use trades with time_ms > t0_ms + 999 (after decision second) and <= t0_ms + horizon_ms + 999
    lo = t0_ms + 1000
    hi = t0_ms + horizon_ms + 999
    m = (trade_t_ms >= lo) & (trade_t_ms <= hi)
    if not np.any(m):
        return None
    px = trade_px[m]
    fav_l = (px - entry) / entry / BPS
    fav_s = (entry - px) / entry / BPS
    hit_l = np.flatnonzero(fav_l >= hurdle_bps)
    hit_s = np.flatnonzero(fav_s >= hurdle_bps)
    has_l = len(hit_l) > 0
    has_s = len(hit_s) > 0
    if not has_l and not has_s:
        return OUTCOME_NEITHER
    if has_l and not has_s:
        return OUTCOME_LONG_FIRST
    if has_s and not has_l:
        return OUTCOME_SHORT_FIRST
    tl = int(hit_l[0])
    ts = int(hit_s[0])
    if tl < ts:
        return OUTCOME_LONG_FIRST
    if ts < tl:
        return OUTCOME_SHORT_FIRST
    return OUTCOME_BOTH_TIE


def compute_signals_at_decisions(
    close: np.ndarray,
    idx: np.ndarray,
    stride_s: int,
    agg: Optional[AggDay],
    open_time_ms: np.ndarray,
) -> Dict[str, np.ndarray]:
    """Causal signals at decision indices (completed info only)."""
    n = len(idx)
    prior = np.zeros(n, dtype=np.int8)
    persist = np.zeros(n, dtype=np.int8)
    flow = np.zeros(n, dtype=np.int8)
    flow_raw = np.full(n, np.nan, dtype=np.float64)

    # precompute 60s returns on a stride grid for persist
    # For each decision i, prior return uses close[i] vs close[i-stride]
    for k, i in enumerate(idx):
        i = int(i)
        prev = i - stride_s
        r = (close[i] - close[prev]) / close[prev]
        prior[k] = np.int8(np.sign(r)) if r != 0 else np.int8(0)

        # persist: last PERSIST_N stride returns ending at i
        signs = []
        ok = True
        for j in range(PERSIST_N):
            a = i - (PERSIST_N - 1 - j) * stride_s
            b = a - stride_s
            if b < 0:
                ok = False
                break
            rr = (close[a] - close[b]) / close[b]
            signs.append(int(np.sign(rr)) if rr != 0 else 0)
        if ok and all(s != 0 for s in signs) and len(set(signs)) == 1:
            persist[k] = np.int8(signs[0])

        if agg is not None:
            t_end = int(open_time_ms[i]) + 999  # end of decision second
            t_start = t_end - stride_s * 1000 + 1
            m = (agg.time_ms >= t_start) & (agg.time_ms <= t_end)
            if np.any(m):
                s = float(np.sum(agg.signed_qty[m]))
                flow_raw[k] = s
                flow[k] = np.int8(np.sign(s)) if s != 0 else np.int8(0)

    return {
        "prior_return_sign": prior,
        "persist_return_n5_sign": persist,
        "signed_taker_flow_1m_sign": flow,
        "signed_taker_flow_1m_raw": flow_raw,
    }


def evaluate_day(
    kl: KlinesDay,
    agg: Optional[AggDay],
    horizon_s: int,
) -> Dict[str, Any]:
    gap_after = kl.integrity["gap_after"]
    idx = decision_indices(len(kl.close), DECISION_STRIDE_S, horizon_s, gap_after)
    if len(idx) == 0:
        return {"n": 0, "day": kl.day}

    sigs = compute_signals_at_decisions(kl.close, idx, DECISION_STRIDE_S, agg, kl.open_time_ms)

    n = len(idx)
    outcome_excl = np.empty(n, dtype=np.int8)  # ambiguous → neither for accuracy excl
    outcome_adv = np.empty(n, dtype=np.int8)  # adverse-first
    outcome_raw = np.empty(n, dtype=np.int8)
    mfe_l = np.empty(n, dtype=np.float64)
    mfe_s = np.empty(n, dtype=np.float64)
    gross_l = np.empty(n, dtype=np.float64)
    gross_s = np.empty(n, dtype=np.float64)
    ambiguous = np.zeros(n, dtype=np.bool_)
    trade_resolved = np.zeros(n, dtype=np.bool_)
    trade_outcome = np.full(n, -1, dtype=np.int8)

    for k, i in enumerate(idx):
        i = int(i)
        entry = float(kl.close[i])
        oc, ml, ms, gl, gs, amb = first_passage_candle(
            kl.high, kl.low, kl.close, entry, i, horizon_s, RT_COST_BPS
        )
        outcome_raw[k] = oc
        mfe_l[k] = ml
        mfe_s[k] = ms
        gross_l[k] = gl
        gross_s[k] = gs
        ambiguous[k] = amb

        # trade-ordered resolution when available
        if agg is not None and amb:
            toc = first_passage_trades(
                agg.price,
                agg.time_ms,
                entry,
                int(kl.open_time_ms[i]),
                horizon_s * 1000,
                RT_COST_BPS,
            )
            if toc is not None:
                trade_resolved[k] = True
                trade_outcome[k] = toc

        # excluded treatment: ambiguous (unresolved) → neither
        if amb and not (agg is not None and trade_resolved[k]):
            outcome_excl[k] = OUTCOME_NEITHER
        elif amb and trade_resolved[k]:
            outcome_excl[k] = trade_outcome[k]
        else:
            outcome_excl[k] = oc if oc != OUTCOME_AMBIGUOUS else OUTCOME_NEITHER

        # adverse-first: if ambiguous unresolved, treat as wrong-side / adverse to signal later;
        # store as BOTH potential — for outcome class use a dedicated adverse marker via
        # flipping to the opposite of whatever sign we'll evaluate; here store SHORT_FIRST
        # as placeholder and apply per-signal in selector. Better: keep AMBIGUOUS and handle in selector.
        outcome_adv[k] = oc  # keep AMBIGUOUS for per-signal adverse-first

    either = (mfe_l >= RT_COST_BPS) | (mfe_s >= RT_COST_BPS)
    both = (mfe_l >= RT_COST_BPS) & (mfe_s >= RT_COST_BPS)

    def _counts(outc: np.ndarray) -> Dict[str, Any]:
        counts = {OUTCOME_NAMES[c]: int(np.sum(outc == c)) for c in OUTCOME_NAMES}
        # for excl array, AMBIGUOUS should be ~0
        fracs = {k: (v / n if n else None) for k, v in counts.items()}
        return {"counts": counts, "fracs": fracs}

    def selector(sign: np.ndarray, treatment: str) -> Dict[str, Any]:
        actionable = sign != 0
        if treatment == "exclude_ambiguous":
            outc = outcome_excl
            # winners exclude neither/tie/ambiguous
            winner_l = outc == OUTCOME_LONG_FIRST
            winner_s = outc == OUTCOME_SHORT_FIRST
        else:
            # adverse-first: for ambiguous unresolved, count as incorrect (force wrong side)
            outc = outcome_raw.copy()
            winner_l = np.zeros(n, dtype=np.bool_)
            winner_s = np.zeros(n, dtype=np.bool_)
            for k in range(n):
                oc = int(outcome_raw[k])
                if oc == OUTCOME_LONG_FIRST:
                    winner_l[k] = True
                elif oc == OUTCOME_SHORT_FIRST:
                    winner_s[k] = True
                elif oc == OUTCOME_AMBIGUOUS:
                    if trade_resolved[k]:
                        toc = int(trade_outcome[k])
                        if toc == OUTCOME_LONG_FIRST:
                            winner_l[k] = True
                        elif toc == OUTCOME_SHORT_FIRST:
                            winner_s[k] = True
                        # tie → no winner
                    else:
                        # adverse-first: assign winner opposite to predicted sign when actionable
                        if actionable[k]:
                            if sign[k] > 0:
                                winner_s[k] = True  # adverse to long prediction
                            else:
                                winner_l[k] = True
                        # if no sign, leave neither
                # neither / tie: no winner
        has_winner = winner_l | winner_s
        m = actionable & has_winner
        n_win = int(np.sum(m))
        if n_win:
            correct = ((sign[m] > 0) & winner_l[m]) | ((sign[m] < 0) & winner_s[m])
            acc = float(np.mean(correct))
        else:
            acc = None
        # gross followed (close endpoint)
        m_act = actionable
        taken_gross = np.where(sign[m_act] > 0, gross_l[m_act], gross_s[m_act]) if np.any(m_act) else np.array([])
        return {
            "treatment": treatment,
            "n_actionable": int(np.sum(actionable)),
            "coverage": float(np.mean(actionable)),
            "n_with_clear_winner": n_win,
            "directional_selection_accuracy": acc,
            "mean_gross_bps_followed": float(np.mean(taken_gross)) if len(taken_gross) else None,
            "frac_gross_gt_12": float(np.mean(taken_gross > RT_COST_BPS)) if len(taken_gross) else None,
            "frac_gross_gt_0": float(np.mean(taken_gross > 0)) if len(taken_gross) else None,
        }

    selectors = {}
    for sname in ("prior_return_sign", "persist_return_n5_sign", "signed_taker_flow_1m_sign"):
        if sname == "signed_taker_flow_1m_sign" and agg is None:
            selectors[sname] = {
                "exclude_ambiguous": {"note": "aggTrades_not_in_subset"},
                "adverse_first": {"note": "aggTrades_not_in_subset"},
            }
            continue
        selectors[sname] = {
            "exclude_ambiguous": selector(sigs[sname], "exclude_ambiguous"),
            "adverse_first": selector(sigs[sname], "adverse_first"),
        }

    # L/S asymmetry among ordered winners (exclude treatment)
    w = (outcome_excl == OUTCOME_LONG_FIRST) | (outcome_excl == OUTCOME_SHORT_FIRST)
    frac_long_first = (
        float(np.sum(outcome_excl == OUTCOME_LONG_FIRST) / np.sum(w)) if np.any(w) else None
    )

    return {
        "n": n,
        "day": kl.day,
        "decision_stride_s": DECISION_STRIDE_S,
        "horizon_s": horizon_s,
        "availability": {
            "p_mfe_ge_12_long": float(np.mean(mfe_l >= RT_COST_BPS)),
            "p_mfe_ge_12_short": float(np.mean(mfe_s >= RT_COST_BPS)),
            "p_either_side_mfe_ge_12": float(np.mean(either)),
            "p_both_sides_mfe_ge_12": float(np.mean(both)),
            "mean_mfe_long_bps": float(np.mean(mfe_l)),
            "mean_mfe_short_bps": float(np.mean(mfe_s)),
            "mean_gross_long_bps": float(np.mean(gross_l)),
            "mean_gross_short_bps": float(np.mean(gross_s)),
            "note": "gross price path from 1s OHLC; NOT executable D5 net (no historical bid/ask)",
        },
        "ambiguous": {
            "n_ambiguous_same_candle": int(np.sum(ambiguous)),
            "frac_ambiguous": float(np.mean(ambiguous)),
            "n_trade_resolved": int(np.sum(trade_resolved)),
            "n_unresolved_ambiguous": int(np.sum(ambiguous & ~trade_resolved)),
        },
        "outcome_exclude_ambiguous": _counts(outcome_excl),
        "outcome_raw_with_ambiguous": _counts(outcome_raw),
        "frac_long_first_among_ordered_winners_excl": frac_long_first,
        "selectors": selectors,
        "signal_coverage": {
            "prior_return_sign": float(np.mean(sigs["prior_return_sign"] != 0)),
            "persist_return_n5_sign": float(np.mean(sigs["persist_return_n5_sign"] != 0)),
            "signed_taker_flow_1m_sign": (
                float(np.mean(sigs["signed_taker_flow_1m_sign"] != 0)) if agg is not None else None
            ),
        },
    }


def day_bootstrap_ci(values: List[float], n_boot: int = 2000, seed: int = 42) -> Dict[str, Any]:
    x = np.asarray([v for v in values if v is not None], dtype=np.float64)
    if len(x) == 0:
        return {"n_days": 0}
    rng = np.random.default_rng(seed)
    means = np.empty(n_boot, dtype=np.float64)
    for b in range(n_boot):
        samp = rng.choice(x, size=len(x), replace=True)
        means[b] = float(np.mean(samp))
    return {
        "n_days": int(len(x)),
        "mean": float(np.mean(x)),
        "std": float(np.std(x, ddof=1)) if len(x) > 1 else 0.0,
        "ci95": [float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))],
        "method": "day_level_bootstrap_means",
        "n_boot": n_boot,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--predeclaration",
        default=str(ROOT / "research/pip001_stage2/results/historical_binance_cross_day_predeclaration.json"),
    )
    ap.add_argument("--data-dir", default="/tmp/pip001_binance_data")
    ap.add_argument(
        "--out-json",
        default=str(ROOT / "research/pip001_stage2/results/historical_binance_cross_day_report.json"),
    )
    ap.add_argument(
        "--out-csv",
        default=str(ROOT / "research/pip001_stage2/results/historical_binance_cross_day_per_day.csv"),
    )
    args = ap.parse_args()

    decl = json.loads(Path(args.predeclaration).read_text(encoding="utf-8"))
    data_dir = Path(args.data_dir)
    assert decl.get("predeclared_before_results") is True

    archive_verification: Dict[str, Any] = {
        "klines_1s": {},
        "aggTrades": {},
        "checksum_failures": [],
        "source": "https://data.binance.vision",
    }

    klines: Dict[str, KlinesDay] = {}
    for day in decl["klines_days"]:
        zp = data_dir / "klines_1s" / f"BTCUSDT-1s-{day}.zip"
        v = verify_checksum(zp)
        archive_verification["klines_1s"][day] = {"checksum": v}
        if not v["ok"]:
            archive_verification["checksum_failures"].append(str(zp))
            print(f"CHECKSUM FAIL {zp}", flush=True)
            continue
        print(f"loading klines {day}…", flush=True)
        kl = load_klines_zip(zp, day)
        # strip heavy array from integrity for JSON later
        gap = kl.integrity.get("gap_after")
        meta = {k: val for k, val in kl.integrity.items() if k != "gap_after"}
        archive_verification["klines_1s"][day]["integrity"] = meta
        archive_verification["klines_1s"][day]["raw_ts_unit"] = kl.raw_ts_unit
        kl.integrity["gap_after"] = gap
        klines[day] = kl

    aggs: Dict[str, AggDay] = {}
    for day in decl["agg_days"]:
        zp = data_dir / "aggTrades" / f"BTCUSDT-aggTrades-{day}.zip"
        v = verify_checksum(zp)
        archive_verification["aggTrades"][day] = {"checksum": v}
        if not v["ok"]:
            archive_verification["checksum_failures"].append(str(zp))
            continue
        print(f"loading aggTrades {day}…", flush=True)
        ag = load_agg_zip(zp, day)
        archive_verification["aggTrades"][day]["integrity"] = ag.integrity
        archive_verification["aggTrades"][day]["raw_ts_unit"] = ag.raw_ts_unit
        aggs[day] = ag

    if archive_verification["checksum_failures"]:
        print("Aborting: checksum failures", flush=True)
        Path(args.out_json).write_text(
            json.dumps({"ok": False, "archive_verification": archive_verification}, indent=2) + "\n"
        )
        return 2

    # Per-day evaluation
    per_day: Dict[str, Any] = {}
    for day in decl["klines_days"]:
        if day not in klines:
            continue
        print(f"eval {day}…", flush=True)
        day_block: Dict[str, Any] = {
            "meta": decl["day_meta"][day],
            "horizons": {},
        }
        agg = aggs.get(day)
        for hname, hs in HORIZONS_S.items():
            day_block["horizons"][hname] = evaluate_day(klines[day], agg, hs)
        per_day[day] = day_block

    # Aggregate summaries (secondary) — clearly labelled; headline remains per-day
    def collect(hname: str, path: Tuple[str, ...]) -> List[float]:
        out = []
        for day, block in per_day.items():
            cur: Any = block["horizons"][hname]
            for p in path:
                if not isinstance(cur, dict) or p not in cur:
                    cur = None
                    break
                cur = cur[p]
            if isinstance(cur, (int, float)):
                out.append(float(cur))
        return out

    summary: Dict[str, Any] = {
        "label": "SECONDARY_POOLED_SUMMARY_ONLY_NOT_HEADLINE",
        "overlap_policy": (
            f"decision_stride_s={DECISION_STRIDE_S}: non-overlapping for 1m primary; "
            "5m/15m windows still overlap across decisions — uncertainty via day-level bootstrap CIs, "
            "not raw decision-count i.i.d. tests."
        ),
        "reference_context_only": {
            "h4_either_availability_1m": "0.713 (8a) / 0.760 (c0)",
            "h5_best_dense_selection_acc_1m": "~0.518",
            "materiality_threshold": MATERIALITY,
            "note": "BBO executable reference — this study is candle/trade gross analogue",
        },
        "by_horizon": {},
    }

    MIN_N_WIN = 100  # same predeclared min_n gate spirit as H5

    for hname in HORIZONS_S:
        either = collect(hname, ("availability", "p_either_side_mfe_ge_12"))
        prior_acc_excl = collect(
            hname, ("selectors", "prior_return_sign", "exclude_ambiguous", "directional_selection_accuracy")
        )
        prior_acc_adv = collect(
            hname, ("selectors", "prior_return_sign", "adverse_first", "directional_selection_accuracy")
        )
        persist_acc = collect(
            hname, ("selectors", "persist_return_n5_sign", "exclude_ambiguous", "directional_selection_accuracy")
        )
        flow_acc = collect(
            hname, ("selectors", "signed_taker_flow_1m_sign", "exclude_ambiguous", "directional_selection_accuracy")
        )
        amb = collect(hname, ("ambiguous", "frac_ambiguous"))
        long_frac = collect(hname, ("frac_long_first_among_ordered_winners_excl",))

        # n_win pairs for weighting / min-n gate (prior_return, exclude_ambiguous)
        pairs = []
        for day in per_day:
            sel = (
                per_day[day]["horizons"][hname]
                .get("selectors", {})
                .get("prior_return_sign", {})
                .get("exclude_ambiguous", {})
            )
            acc = sel.get("directional_selection_accuracy")
            nw = sel.get("n_with_clear_winner") or 0
            if acc is not None:
                pairs.append((day, float(acc), int(nw)))
        accs = np.asarray([p[1] for p in pairs], dtype=np.float64)
        nws = np.asarray([p[2] for p in pairs], dtype=np.float64)
        gated = [(a, nw) for a, nw in zip(accs, nws) if nw >= MIN_N_WIN]
        n_days_ge_material = sum(1 for a in prior_acc_excl if a is not None and a >= MATERIALITY)
        n_days_ge_material_gated = sum(1 for a, nw in gated if a >= MATERIALITY)
        n_win_weighted = float(np.average(accs, weights=nws)) if len(accs) and np.sum(nws) > 0 else None
        gated_mean = float(np.mean([a for a, _ in gated])) if gated else None

        summary["by_horizon"][hname] = {
            "role": HORIZON_ROLES[hname],
            "availability_either_day_bootstrap": day_bootstrap_ci(either),
            "prior_return_acc_exclude_ambiguous_day_bootstrap": day_bootstrap_ci(prior_acc_excl),
            "prior_return_acc_adverse_first_day_bootstrap": day_bootstrap_ci(prior_acc_adv),
            "prior_return_acc_n_win_weighted": n_win_weighted,
            "prior_return_acc_min_n_win_gated": {
                "min_n_win": MIN_N_WIN,
                "n_days": len(gated),
                "mean_acc": gated_mean,
                "n_days_ge_0_58": n_days_ge_material_gated,
                "note": "H5-style min_n gate; sparse-opportunity days excluded from materiality claims",
            },
            "persist_n5_acc_exclude_ambiguous_day_bootstrap": day_bootstrap_ci(persist_acc),
            "flow_acc_exclude_ambiguous_day_bootstrap_agg_subset": day_bootstrap_ci(flow_acc),
            "frac_ambiguous_day_bootstrap": day_bootstrap_ci(amb),
            "frac_long_first_among_winners_day_bootstrap": day_bootstrap_ci(
                [x for x in long_frac if x is not None]
            ),
            "n_days_prior_acc_ge_0_58_exclude_ambiguous": n_days_ge_material,
            "n_days_with_prior_acc": len(prior_acc_excl),
            "per_day_prior_acc_exclude_ambiguous": {
                day: per_day[day]["horizons"][hname]["selectors"]["prior_return_sign"]["exclude_ambiguous"].get(
                    "directional_selection_accuracy"
                )
                for day in per_day
            },
            "per_day_prior_n_win": {
                day: per_day[day]["horizons"][hname]["selectors"]["prior_return_sign"]["exclude_ambiguous"].get(
                    "n_with_clear_winner"
                )
                for day in per_day
            },
            "per_day_either_availability": {
                day: per_day[day]["horizons"][hname]["availability"]["p_either_side_mfe_ge_12"]
                for day in per_day
            },
        }

    # Vol tercile views (day-level; raw continuous + day-relative)
    ranges = {d: decl["day_meta"][d]["range_bps"] for d in per_day}
    range_vals = np.asarray(list(ranges.values()), dtype=np.float64)
    raw_cont = {
        "daily_range_bps": {
            "mean": float(np.mean(range_vals)),
            "std": float(np.std(range_vals, ddof=1)),
            "p10": float(np.percentile(range_vals, 10)),
            "p50": float(np.percentile(range_vals, 50)),
            "p90": float(np.percentile(range_vals, 90)),
            "min": float(np.min(range_vals)),
            "max": float(np.max(range_vals)),
        }
    }
    # day-relative terciles among selected days
    e1, e2 = np.percentile(range_vals, [100 / 3, 200 / 3])
    by_rel: Dict[str, List[str]] = {"low": [], "mid": [], "high": []}
    for d, rv in ranges.items():
        if rv <= e1:
            by_rel["low"].append(d)
        elif rv <= e2:
            by_rel["mid"].append(d)
        else:
            by_rel["high"].append(d)

    # universe terciles from predeclaration
    by_univ: Dict[str, List[str]] = {"T0": [], "T1": [], "T2": []}
    for d in per_day:
        t = decl["day_meta"][d]["tercile"]
        by_univ[f"T{t}"].append(d)

    def tercile_block(days: List[str]) -> Dict[str, Any]:
        if not days:
            return {"n_days": 0}
        either = [
            per_day[d]["horizons"]["1m"]["availability"]["p_either_side_mfe_ge_12"] for d in days
        ]
        acc = [
            per_day[d]["horizons"]["1m"]["selectors"]["prior_return_sign"]["exclude_ambiguous"].get(
                "directional_selection_accuracy"
            )
            for d in days
        ]
        acc_f = [a for a in acc if a is not None]
        return {
            "n_days": len(days),
            "days": sorted(days),
            "availability_either_1m": day_bootstrap_ci(either),
            "prior_acc_excl_1m": day_bootstrap_ci(acc_f),
            "n_days_acc_ge_0_58": sum(1 for a in acc_f if a >= MATERIALITY),
        }

    vol_views = {
        "raw_continuous_selected_days": raw_cont,
        "day_relative_terciles_among_selected": {
            "edges_range_bps": [float(e1), float(e2)],
            "bands": {k: tercile_block(v) for k, v in by_rel.items()},
        },
        "universe_terciles_from_predeclaration": {
            "edges_range_bps": decl["tercile_edges_range_bps"],
            "bands": {k: tercile_block(v) for k, v in by_univ.items()},
        },
    }

    # Headline conclusion (predeclared decision rule):
    # Prefer n_win-weighted + min_n-gated views (sparse-opportunity days inflate unweighted means).
    # REPRODUCES near-chance if weighted/gated mean prior_acc @1m is in [0.47, 0.55]
    # and gated days clearing 0.58 are a minority; CONTRADICTED if gated mean ≥ 0.58
    # or ≥ half of gated days clear materiality; else INCONCLUSIVE.
    h1 = summary["by_horizon"]["1m"]
    prior_ci = h1["prior_return_acc_exclude_ambiguous_day_bootstrap"]
    avail_ci = h1["availability_either_day_bootstrap"]
    n_mat = h1["n_days_prior_acc_ge_0_58_exclude_ambiguous"]
    n_acc_days = h1["n_days_with_prior_acc"]
    mean_acc_unweighted = prior_ci.get("mean")
    mean_acc = h1.get("prior_return_acc_n_win_weighted")
    gated = h1["prior_return_acc_min_n_win_gated"]
    gated_mean = gated.get("mean_acc")
    n_mat_gated = gated.get("n_days_ge_0_58") or 0
    n_gated = gated.get("n_days") or 0
    mean_av = avail_ci.get("mean")
    primary_acc = gated_mean if gated_mean is not None else mean_acc

    if primary_acc is None or n_acc_days < 10:
        conclusion = "INCONCLUSIVE"
        conclusion_reason = "insufficient per-day accuracy sample"
    elif (gated_mean is not None and gated_mean >= MATERIALITY) or (
        n_gated > 0 and n_mat_gated >= max(2, (n_gated + 1) // 2)
    ):
        conclusion = "CONTRADICTED"
        conclusion_reason = (
            f"min_n-gated mean acc={gated_mean} or {n_mat_gated}/{n_gated} gated days ≥ {MATERIALITY} "
            "— near-chance finding does not persist at candle/trade resolution"
        )
    elif primary_acc is not None and 0.47 <= primary_acc <= 0.55:
        conclusion = "REPRODUCES near-chance"
        conclusion_reason = (
            f"n_win-weighted prior-return selection acc={mean_acc:.3f}; "
            f"min_n≥{MIN_N_WIN} gated mean={gated_mean:.3f} ({n_mat_gated}/{n_gated} days ≥ {MATERIALITY}); "
            f"unweighted day-mean={mean_acc_unweighted:.3f} (inflated by sparse days); "
            f"either-side availability day-mean={mean_av:.3f} (candle construct; BBO refs 0.713–0.760)"
        )
    else:
        conclusion = "INCONCLUSIVE"
        conclusion_reason = (
            f"primary acc={primary_acc} outside near-chance band [0.47,0.55] and below materiality gate"
        )

    # Strip gap_after arrays from integrity in archive_verification (already stripped)
    # Clean per_day for JSON (already JSON-safe)

    report = {
        "ok": True,
        "cdr": "CDR-43",
        "title": "PIP-001 historical cross-day Binance public candle/trade diagnostic",
        "as_of": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "rules_ref": ".cursor/rules/chronosentiment-core.mdc",
        "immutable_priors": {
            "H3": "REJECT",
            "H4": "HOLD",
            "H5": "REJECT",
            "Freeze": "untouched",
            "no_new_indicators": True,
            "no_threshold_tune": True,
            "no_training": True,
            "no_opportunity_engine": True,
        },
        "predeclaration": decl,
        "archive_verification_summary": {
            "n_klines_days_verified": len(archive_verification["klines_1s"]),
            "n_agg_days_verified": len(archive_verification["aggTrades"]),
            "checksum_failures": archive_verification["checksum_failures"],
            "ts_units_observed_klines": sorted(
                {
                    archive_verification["klines_1s"][d].get("raw_ts_unit")
                    for d in archive_verification["klines_1s"]
                }
            ),
            "ts_units_observed_agg": sorted(
                {
                    archive_verification["aggTrades"][d].get("raw_ts_unit")
                    for d in archive_verification["aggTrades"]
                }
            ),
            "per_file": archive_verification,
        },
        "definitions": {
            "hurdle_bps": RT_COST_BPS,
            "materiality_threshold": MATERIALITY,
            "decision_stride_s": DECISION_STRIDE_S,
            "horizons_s": HORIZONS_S,
            "path": "1s OHLC close entry; high/low first-passage; close endpoint gross",
            "no_bid_ask_reconstruction": True,
            "gross_not_D5_net": True,
        },
        "per_day": per_day,
        "vol_condition_views": vol_views,
        "secondary_pooled_summary": summary,
        "conclusion": {
            "verdict": conclusion,
            "reason": conclusion_reason,
            "headline_1m": {
                "prior_acc_n_win_weighted": mean_acc,
                "prior_acc_min_n_win_gated_mean": gated_mean,
                "prior_acc_unweighted_day_mean": mean_acc_unweighted,
                "ci95_day_bootstrap_unweighted": prior_ci.get("ci95"),
                "n_days_ge_materiality_unweighted": n_mat,
                "n_days_ge_materiality_min_n_gated": n_mat_gated,
                "n_days_min_n_gated": n_gated,
                "n_days": n_acc_days,
                "min_n_win": MIN_N_WIN,
                "mean_either_availability": mean_av,
                "availability_ci95": avail_ci.get("ci95"),
            },
        },
        "limitations": [
            "Candle/trade diagnostic — not exact BBO executable replication; no historical bid/ask.",
            "Gross price returns vs 12 bps RT cost hurdle as reference only; not D5 net.",
            "Same-candle high/low threshold ties require aggTrades for ordering; unresolved counted explicitly.",
            "Overlapping 5m/15m horizons; primary 1m uses non-overlapping 60s decisions; CIs are day-level bootstrap.",
            "AggTrades evaluated on stratified 12-day subset only.",
            "H3/H4/H5 findings remain immutable references — no new specification programme.",
        ],
    }

    out_json = Path(args.out_json)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(report, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")

    # Compact per-day CSV
    out_csv = Path(args.out_csv)
    with out_csv.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(
            [
                "day",
                "tercile",
                "range_bps",
                "ret_bps",
                "n_1m",
                "p_either_1m",
                "p_long_1m",
                "p_short_1m",
                "frac_ambiguous_1m",
                "prior_n_win_1m",
                "prior_acc_excl_1m",
                "prior_acc_adv_1m",
                "persist_acc_excl_1m",
                "persist_n_win_1m",
                "flow_acc_excl_1m",
                "flow_n_win_1m",
                "prior_mean_gross_excl_1m",
                "frac_long_first_1m",
                "p_either_5m",
                "prior_acc_excl_5m",
                "p_either_15m",
                "prior_acc_excl_15m",
            ]
        )
        for day in sorted(per_day):
            meta = per_day[day]["meta"]
            h1b = per_day[day]["horizons"]["1m"]
            h5b = per_day[day]["horizons"]["5m"]
            h15 = per_day[day]["horizons"]["15m"]

            def _sel(block, sig, treat, key):
                try:
                    return block["selectors"][sig][treat].get(key)
                except Exception:
                    return None

            w.writerow(
                [
                    day,
                    meta["tercile"],
                    f"{meta['range_bps']:.4f}",
                    f"{meta['ret_bps']:.4f}",
                    h1b.get("n"),
                    h1b["availability"]["p_either_side_mfe_ge_12"],
                    h1b["availability"]["p_mfe_ge_12_long"],
                    h1b["availability"]["p_mfe_ge_12_short"],
                    h1b["ambiguous"]["frac_ambiguous"],
                    _sel(h1b, "prior_return_sign", "exclude_ambiguous", "n_with_clear_winner"),
                    _sel(h1b, "prior_return_sign", "exclude_ambiguous", "directional_selection_accuracy"),
                    _sel(h1b, "prior_return_sign", "adverse_first", "directional_selection_accuracy"),
                    _sel(h1b, "persist_return_n5_sign", "exclude_ambiguous", "directional_selection_accuracy"),
                    _sel(h1b, "persist_return_n5_sign", "exclude_ambiguous", "n_with_clear_winner"),
                    _sel(h1b, "signed_taker_flow_1m_sign", "exclude_ambiguous", "directional_selection_accuracy"),
                    _sel(h1b, "signed_taker_flow_1m_sign", "exclude_ambiguous", "n_with_clear_winner"),
                    _sel(h1b, "prior_return_sign", "exclude_ambiguous", "mean_gross_bps_followed"),
                    h1b.get("frac_long_first_among_ordered_winners_excl"),
                    h5b["availability"]["p_either_side_mfe_ge_12"],
                    _sel(h5b, "prior_return_sign", "exclude_ambiguous", "directional_selection_accuracy"),
                    h15["availability"]["p_either_side_mfe_ge_12"],
                    _sel(h15, "prior_return_sign", "exclude_ambiguous", "directional_selection_accuracy"),
                ]
            )

    print(
        json.dumps(
            {
                "ok": True,
                "out_json": str(out_json),
                "out_csv": str(out_csv),
                "conclusion": report["conclusion"],
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
