#!/usr/bin/env python3
"""MVC-002 additional-replication reconciliations (descriptive; results untouched).

(a) Scored-bar window vs declared 2022-11-01..2023-10-31.
(b) Contraction anticipation while current rvol still ABOVE trailing P33.

Does not modify existing result CSVs/JSONs. Rules: .cursor/rules/chronosentiment-core.mdc
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load_mvc002():
    path = ROOT / "scripts/mvc002_vol_state_transitions.py"
    spec = importlib.util.spec_from_file_location("mvc002_mod", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _horizon_block(mvc002, d1m: pd.DataFrame, warm: Optional[Dict[str, float]] = None):
    """Reproduce 15m feature/event/logit path used by evaluate_population (frozen)."""
    rv1 = d1m["rv1"].to_numpy(float)
    if warm and np.isfinite(warm.get("fast", np.nan)):
        e_fast = mvc002.ewma_var(rv1, mvc002.EWMA_FAST, warm=warm["fast"])
        e_slow = mvc002.ewma_var(rv1, mvc002.EWMA_SLOW, warm=warm["slow"])
    else:
        e_fast = mvc002.ewma_var_pandas(rv1, mvc002.EWMA_FAST)
        e_slow = mvc002.ewma_var_pandas(rv1, mvc002.EWMA_SLOW)
    d1m = d1m.copy()
    d1m["ewma_fast"] = e_fast
    d1m["ewma_slow"] = e_slow
    terminal = {
        "fast": float(e_fast[np.isfinite(e_fast)][-1]) if np.any(np.isfinite(e_fast)) else float("nan"),
        "slow": float(e_slow[np.isfinite(e_slow)][-1]) if np.any(np.isfinite(e_slow)) else float("nan"),
    }
    m1 = d1m[["open_time_ms", "ewma_fast", "ewma_slow"]].rename(columns={"open_time_ms": "end_ms"}).sort_values("end_ms")
    bars = 15
    hdf = mvc002.aggregate_horizon(d1m, bars, "15m")
    n = len(hdf)
    bars_per_day = 96
    window = mvc002.STATE_WINDOW_DAYS * bars_per_day
    burn = min(mvc002.BURNIN_DAYS * bars_per_day, max(0, n // 5))
    rvol = hdf["rvol"].to_numpy(float)
    p33, p67, p80, p99 = mvc002.causal_quantiles(rvol, window)
    state = mvc002.assign_states(rvol, p33, p67)
    rvol_next = np.roll(rvol, -1)
    rvol_next[-1] = np.nan
    ratio = rvol_next / np.where(rvol > 0, rvol, np.nan)
    expansion = ((ratio >= mvc002.RATIO_THR) & (rvol_next >= p67) & np.isfinite(ratio)).astype(float)
    contraction = ((ratio <= 1.0 / mvc002.RATIO_THR) & (rvol_next <= p33) & np.isfinite(ratio)).astype(float)
    shock = ((rvol_next >= p99) & np.isfinite(rvol_next) & np.isfinite(p99)).astype(float)
    expansion[-1] = contraction[-1] = shock[-1] = np.nan
    end_ms = hdf["open_time_ms"].to_numpy(np.int64) + bars * mvc002.STEP_1M - mvc002.STEP_1M
    merged = pd.merge_asof(
        pd.DataFrame({"end_ms": end_ms}).sort_values("end_ms"), m1, on="end_ms", direction="backward"
    )
    ewma_ratio = np.log(
        np.maximum(merged["ewma_fast"].to_numpy(float), 1e-18)
        / np.maximum(merged["ewma_slow"].to_numpy(float), 1e-18)
    )
    dlog = np.log(rvol / np.roll(rvol, 1))
    dlog[0] = np.nan
    hours = hdf["hour"].to_numpy(int)
    day_codes = pd.to_datetime(hdf["date"], utc=True).astype("int64").to_numpy()
    state_q = (state == 0).astype(float)
    state_a = (state == 2).astype(float)
    X = np.column_stack(
        [
            np.ones(n),
            ewma_ratio,
            state_q,
            state_a,
            dlog,
            np.sin(2 * np.pi * hours / 24),
            np.cos(2 * np.pi * hours / 24),
        ]
    )
    return {
        "hdf": hdf,
        "n": n,
        "burn": burn,
        "bars_per_day": bars_per_day,
        "rvol": rvol,
        "p33": p33,
        "p80": p80,
        "state": state,
        "expansion": expansion,
        "contraction": contraction,
        "shock": shock,
        "X": X,
        "day_codes": day_codes,
        "terminal": terminal,
        "open_time_ms": hdf["open_time_ms"].to_numpy(np.int64),
    }


def _ts_utc(ms: int) -> str:
    return pd.to_datetime(ms, unit="ms", utc=True).isoformat()


def reconcile_window(blk: Dict[str, Any]) -> Dict[str, Any]:
    n, burn = blk["n"], blk["burn"]
    # Matches evaluate_population event_counts n_scored: sum(i>=burn)-1
    scored_idx = np.arange(burn, n - 1)  # origins that contribute to n_scored
    ot = blk["open_time_ms"]
    win_lo = pd.Timestamp("2022-11-01", tz="UTC")
    win_hi = pd.Timestamp("2023-10-31 23:59:59.999", tz="UTC")
    # origin open times
    ots = pd.to_datetime(ot[scored_idx], unit="ms", utc=True)
    inside = (ots >= win_lo) & (ots <= win_hi)
    before = ots < win_lo
    after = ots > win_hi
    # also origins whose *next* bar (forward target) crosses beyond window end
    next_ot = ot[scored_idx + 1]
    next_ts = pd.to_datetime(next_ot, unit="ms", utc=True)
    next_beyond = next_ts > win_hi

    declared_max = 365 * 96
    out = {
        "n_15m_bars_total": int(n),
        "burnin_bars": int(burn),
        "burnin_days_nominal": burn / 96.0,
        "n_scored_reported_formula": int(len(scored_idx)),
        "declared_window": "2022-11-01..2023-10-31 UTC",
        "declared_max_15m_bars": declared_max,
        "delta_scored_minus_declared_max": int(len(scored_idx) - declared_max),
        "first_scored_origin_utc": _ts_utc(int(ot[scored_idx[0]])),
        "last_scored_origin_utc": _ts_utc(int(ot[scored_idx[-1]])),
        "first_bar_in_series_utc": _ts_utc(int(ot[0])),
        "last_bar_in_series_utc": _ts_utc(int(ot[-1])),
        "n_scored_origins_before_2022_11_01": int(before.sum()),
        "n_scored_origins_after_2023_10_31": int(after.sum()),
        "n_scored_origins_outside_declared_window": int((~inside).sum()),
        "n_scored_origins_inside_declared_window": int(inside.sum()),
        "n_scored_origins_with_next_bar_beyond_2023_10_31": int(next_beyond.sum()),
        "outside_origin_first_utc": _ts_utc(int(ot[scored_idx[before][0]])) if before.any() else None,
        "outside_origin_last_utc": _ts_utc(int(ot[scored_idx[before][-1]])) if before.any() else None,
        "explanation": (
            "Frozen evaluate_population burns the first 60*96=5760 fifteen-minute bars of the "
            "loaded series (data from 2022-09-01), then scores every subsequent origin except the "
            "terminal bar (no next-bar target). That includes late-October-2022 origins after burn "
            "ends, which sit before the declared evaluation start 2022-11-01. Declared max "
            "365*96=35040 assumes a clean calendar cut; the published n_scored=35127 equals "
            "series_length - burn - 1 and is not calendar-clipped."
        ),
    }
    # first outside examples
    if before.any():
        out["outside_before_sample_utc"] = [_ts_utc(int(x)) for x in ot[scored_idx[before]][:3]]
        out["outside_before_sample_utc_tail"] = [_ts_utc(int(x)) for x in ot[scored_idx[before]][-3:]]
    return out, scored_idx, inside


def headline_restricted(mvc002, blk: Dict[str, Any], scored_idx: np.ndarray, inside: np.ndarray) -> Dict[str, Any]:
    """Descriptive: rescore logit headlines on origins strictly inside declared window."""
    burn = blk["burn"]
    day_codes = blk["day_codes"]
    X = blk["X"]
    out: Dict[str, Any] = {"label": "DESCRIPTIVE_window_restricted", "note": "Does not replace published numbers"}
    for ename in ("expansion", "contraction", "shock"):
        y = blk[ename]
        p_logit = mvc002.walk_forward_logit(X, y, day_codes, burn)
        # mask: scored & inside window & finite
        m = np.zeros(len(y), dtype=bool)
        m[scored_idx[inside]] = True
        m &= np.isfinite(y) & np.isfinite(p_logit)
        # also need comparable full scored set
        m_full = (np.arange(len(y)) >= burn) & (np.arange(len(y)) < len(y) - 1) & np.isfinite(y) & np.isfinite(p_logit)
        sc_full = mvc002.score_event(y, p_logit, burn, blk["bars_per_day"], "logit")
        # custom score on restricted mask
        yy, pp = y[m], p_logit[m]
        if yy.size < 50 or np.unique(yy).size < 2:
            out[ename] = {"n": int(yy.size), "insufficient": True}
            continue
        brier = float(np.mean((pp - yy) ** 2))
        br = float(np.mean(yy))
        brier_base = float(np.mean((br - yy) ** 2)) if yy.size else float("nan")
        bss = 1.0 - brier / brier_base if brier_base > 0 else float("nan")
        # AUC via frozen helper if present
        try:
            auc = float(mvc002.auc_score(yy, pp)) if hasattr(mvc002, "auc_score") else float("nan")
        except Exception:  # noqa: BLE001
            auc = float("nan")
        # reuse score_event's auc by temporarily — implement simple AUC
        if not np.isfinite(auc):
            order = np.argsort(pp)
            ranks = np.empty_like(order, dtype=float)
            ranks[order] = np.arange(1, len(pp) + 1)
            n1 = yy.sum()
            n0 = len(yy) - n1
            auc = float((ranks[yy == 1].sum() - n1 * (n1 + 1) / 2) / (n1 * n0)) if n1 and n0 else float("nan")
        out[ename] = {
            "n": int(len(yy)),
            "n_events": int(yy.sum()),
            "base_rate": br,
            "brier": brier,
            "brier_skill_vs_base": bss,
            "auc": auc,
            "published_full_window_auc": sc_full.get("auc"),
            "published_full_window_bss": sc_full.get("brier_skill_vs_base"),
            "published_full_window_n": sc_full.get("n"),
        }
    return out


def contraction_above_p33(mvc002, blk: Dict[str, Any], label: str) -> Dict[str, Any]:
    """DESCRIPTIVE: among true contractions, fraction flagged (logit≥causal P80) while rvol > trailing P33."""
    burn = blk["burn"]
    n = blk["n"]
    y = blk["contraction"]
    p_logit = mvc002.walk_forward_logit(blk["X"], y, blk["day_codes"], burn)
    score_p80 = pd.Series(p_logit).expanding(min_periods=50).quantile(0.80).shift(1).to_numpy()
    true_idx = np.where((np.arange(n) >= burn) & (y == 1) & np.isfinite(p_logit) & np.isfinite(score_p80) & np.isfinite(blk["p33"]))[0]
    if len(true_idx) == 0:
        return {"population": label, "n_true_events_scored": 0, "evidence_class": "DESCRIPTIVE"}
    flagged = p_logit[true_idx] >= score_p80[true_idx]
    still_above_p33 = blk["rvol"][true_idx] > blk["p33"][true_idx]
    # also keep published P80-lead for reference
    already_high_p80 = blk["rvol"][true_idx] >= blk["p80"][true_idx]
    anticip_not_yet_quiet = flagged & still_above_p33
    anticip_published = flagged & ~already_high_p80
    return {
        "population": label,
        "evidence_class": "DESCRIPTIVE",
        "predeclared": False,
        "definition": (
            "Among true contraction events, fraction where walk-forward logit ≥ causal expanding "
            "P80 of the score AND current rvol is still ABOVE trailing causal P33 (market not yet quiet)."
        ),
        "n_true_events_scored": int(len(true_idx)),
        "frac_flagged_p80": float(np.mean(flagged)),
        "frac_flagged_while_rvol_above_P33": float(np.mean(anticip_not_yet_quiet)),
        "frac_flagged_while_rvol_at_or_below_P33": float(np.mean(flagged & ~still_above_p33)),
        "frac_flagged_and_rvol_above_P33_among_flagged": float(np.mean(still_above_p33[flagged])) if flagged.any() else None,
        "published_frac_anticipated_before_high_rvol_P80": float(np.mean(anticip_published)),
        "note": "Not in MVC-002 predeclaration lead check (that used trailing P80 for expansion/shock). Label DESCRIPTIVE.",
    }


def main() -> int:
    mvc002 = _load_mvc002()
    data_dir = Path("/tmp/mvc001_binance_data")
    out_path = ROOT / "research/mvc002/replication/results/reconciliation_2026-12-05.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    # Replication series
    print("=== replication window block ===", flush=True)
    repl = mvc002.prepare_1m(pd.read_parquet(data_dir / "parquet" / "BTCUSDT_1m_2022-09_2023-10.parquet"))
    blk = _horizon_block(mvc002, repl)
    win_info, scored_idx, inside = reconcile_window(blk)
    print(json.dumps(win_info, indent=2), flush=True)
    print("=== descriptive restricted headlines ===", flush=True)
    restricted = headline_restricted(mvc002, blk, scored_idx, inside)
    print(json.dumps(restricted, indent=2), flush=True)

    # All windows for (b)
    print("=== contraction above-P33 lead (DESCRIPTIVE) ===", flush=True)
    expl = mvc002.prepare_1m(pd.read_parquet(data_dir / "parquet" / "BTCUSDT_1m_2024-11_2026-10.parquet"))
    back = mvc002.prepare_1m(pd.read_parquet(data_dir / "parquet" / "BTCUSDT_1m_2023-11_2024-10.parquet"))
    fwd = mvc002.prepare_1m(pd.read_parquet(data_dir / "parquet" / "BTCUSDT_1m_daily_2026-11-01_2026-12-04.parquet"))
    e_blk = _horizon_block(mvc002, expl)
    term = e_blk["terminal"]
    f_blk = _horizon_block(mvc002, fwd, warm=term)
    # forward uses shorter burn in evaluate_population
    f_blk["burn"] = min(f_blk["burn"], max(2 * f_blk["bars_per_day"], f_blk["n"] // 10))
    b_blk = _horizon_block(mvc002, back)

    p33_leads = {
        "exploratory": contraction_above_p33(mvc002, e_blk, "exploratory"),
        "confirmatory-forward": contraction_above_p33(mvc002, f_blk, "confirmatory-forward"),
        "confirmatory-backward": contraction_above_p33(mvc002, b_blk, "confirmatory-backward"),
        "additional-historical-replication": contraction_above_p33(mvc002, blk, "additional-historical-replication"),
    }
    for k, v in p33_leads.items():
        print(k, v.get("frac_flagged_while_rvol_above_P33"), "n", v.get("n_true_events_scored"), flush=True)

    report = {
        "as_of": "2026-12-05 Asia/Calcutta",
        "rules": ".cursor/rules/chronosentiment-core.mdc",
        "status": "RECONCILIATION_NOTE — existing result files untouched",
        "part_a_scored_bar_window": win_info,
        "part_a_descriptive_restricted_headlines": restricted,
        "part_b_contraction_above_P33": {
            "predeclared": False,
            "evidence_class": "DESCRIPTIVE",
            "predeclaration_lead_check": (
                "MVC-002 §5: among true expansions/shocks, score ≥ causal P80 before rvol_t ≥ trailing P80. "
                "No 'contraction while rvol still above P33' lead metric was predeclared."
            ),
            "by_population": p33_leads,
        },
    }
    out_path.write_text(json.dumps(report, indent=2) + "\n")
    print(f"Wrote {out_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
