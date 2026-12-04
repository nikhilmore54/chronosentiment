#!/usr/bin/env python3
"""
CDR-41 / H5 — Directional first-passage selection diagnostic on 8a052e8f.

RQ: When future path offers ≥12 bps favourable excursion on ≥1 executable side,
can pre-decision info distinguish which side reaches cost-clearing first?

Offline descriptive only. Frozen D5 5+1 ≈ 12 bps RT.
Full-path executable LONG (ask→bid) / SHORT (bid→ask).
Causal features already in dataset only — no new indicators, no threshold tune,
no eval-based feature selection, no training, no opportunity engine, no Freeze/V1 change.
V1 preserved · V0.2 HOLD · H3 REJECT · H4 HOLD immutable.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.pip001_stage2.policy import BPS

# Reuse H4 loaders / Cont OFI / decision grid / feature construction.
import importlib.util

_H4_PATH = ROOT / "scripts" / "pip001_stage2_h4_opportunity_availability_diag.py"
_spec = importlib.util.spec_from_file_location("pip001_h4_diag", _H4_PATH)
assert _spec and _spec.loader
_h4 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_h4)

DECISION_STRIDE_MS = _h4.DECISION_STRIDE_MS
FRESHNESS_MAX_MS = _h4.FRESHNESS_MAX_MS
HORIZONS_MS = _h4.HORIZONS_MS
PERSIST_N = _h4.PERSIST_N
Q_POLICY = _h4.Q_POLICY
RT_COST_BPS = _h4.RT_COST_BPS
TARGET_BPS = _h4.TARGET_BPS
compute_features = _h4.compute_features
decision_grid = _h4.decision_grid
grid_with_horizon_room = _h4.grid_with_horizon_room
load_agg_signed = _h4.load_agg_signed
load_bbo = _h4.load_bbo
tertile_edges = _h4.tertile_edges
vol_5s_on_grid = _h4.vol_5s_on_grid

OUTCOME_NEITHER = 0
OUTCOME_LONG_FIRST = 1
OUTCOME_SHORT_FIRST = 2
OUTCOME_BOTH_TIE = 3

OUTCOME_NAMES = {
    OUTCOME_NEITHER: "neither",
    OUTCOME_LONG_FIRST: "long_first",
    OUTCOME_SHORT_FIRST: "short_first",
    OUTCOME_BOTH_TIE: "both_tie",
}


def dual_side_first_passage(
    bbo: Dict[str, np.ndarray],
    idx: np.ndarray,
    horizon_ms: int,
) -> Dict[str, Any]:
    """Full-path first-passage to 12bps on LONG and SHORT; retain order + ties."""
    t = bbo["t"]
    n = len(t)
    exit_idx = np.searchsorted(t, t[idx] + horizon_ms, side="left")
    ok = (exit_idx < n) & (exit_idx > idx)
    # liquidity at both entry sides
    liq = (bbo["aq"][idx] >= Q_POLICY) & (bbo["bq"][idx] >= Q_POLICY)
    keep = ok & liq
    idx = idx[keep]
    exit_idx = exit_idx[keep]
    if len(idx) == 0:
        return {"n": 0}

    n_dec = len(idx)
    mfe_l = np.empty(n_dec, dtype=np.float64)
    mae_l = np.empty(n_dec, dtype=np.float64)
    mfe_s = np.empty(n_dec, dtype=np.float64)
    mae_s = np.empty(n_dec, dtype=np.float64)
    t_l12 = np.full(n_dec, -1, dtype=np.int64)
    t_s12 = np.full(n_dec, -1, dtype=np.int64)
    t_l20 = np.full(n_dec, -1, dtype=np.int64)
    t_s20 = np.full(n_dec, -1, dtype=np.int64)
    gross_l = np.empty(n_dec, dtype=np.float64)
    gross_s = np.empty(n_dec, dtype=np.float64)
    outcome = np.empty(n_dec, dtype=np.int8)
    n_marks = np.empty(n_dec, dtype=np.int32)

    bid = bbo["bid"]
    ask = bbo["ask"]

    for k in range(n_dec):
        i = int(idx[k])
        j = int(exit_idx[k])
        # marks after decision (exclusive of decision quote itself for path)
        path_bid = bid[i + 1 : j + 1]
        path_ask = ask[i + 1 : j + 1]
        n_marks[k] = len(path_bid)
        e_l = ask[i]  # LONG enter ask
        e_s = bid[i]  # SHORT enter bid
        if len(path_bid) == 0:
            mfe_l[k] = mae_l[k] = mfe_s[k] = mae_s[k] = 0.0
            gross_l[k] = gross_s[k] = 0.0
            outcome[k] = OUTCOME_NEITHER
            continue

        fav_l = (path_bid - e_l) / e_l / BPS
        fav_s = (e_s - path_ask) / e_s / BPS
        mfe_l[k] = float(fav_l.max())
        mae_l[k] = float((-fav_l).max())
        mfe_s[k] = float(fav_s.max())
        mae_s[k] = float((-fav_s).max())

        hit_l = np.flatnonzero(fav_l >= RT_COST_BPS)
        hit_s = np.flatnonzero(fav_s >= RT_COST_BPS)
        hit_l20 = np.flatnonzero(fav_l >= TARGET_BPS)
        hit_s20 = np.flatnonzero(fav_s >= TARGET_BPS)

        if len(hit_l):
            t_l12[k] = int(t[i + 1 + int(hit_l[0])] - t[i])
        if len(hit_s):
            t_s12[k] = int(t[i + 1 + int(hit_s[0])] - t[i])
        if len(hit_l20):
            t_l20[k] = int(t[i + 1 + int(hit_l20[0])] - t[i])
        if len(hit_s20):
            t_s20[k] = int(t[i + 1 + int(hit_s20[0])] - t[i])

        # terminal executable
        gross_l[k] = (path_bid[-1] - e_l) / e_l / BPS
        gross_s[k] = (e_s - path_ask[-1]) / e_s / BPS

        # first-passage classification (retain order + ties)
        has_l = len(hit_l) > 0
        has_s = len(hit_s) > 0
        if not has_l and not has_s:
            outcome[k] = OUTCOME_NEITHER
        elif has_l and not has_s:
            outcome[k] = OUTCOME_LONG_FIRST
        elif has_s and not has_l:
            outcome[k] = OUTCOME_SHORT_FIRST
        else:
            # both reach — compare first-passage times (ms); equal → tie
            tl = int(hit_l[0])
            ts = int(hit_s[0])
            if tl < ts:
                outcome[k] = OUTCOME_LONG_FIRST
            elif ts < tl:
                outcome[k] = OUTCOME_SHORT_FIRST
            else:
                # same path index → same event time on this discrete BBO stream
                outcome[k] = OUTCOME_BOTH_TIE

    net_l = gross_l - RT_COST_BPS
    net_s = gross_s - RT_COST_BPS
    reached_l = t_l12 >= 0
    reached_s = t_s12 >= 0
    either = reached_l | reached_s
    both = reached_l & reached_s

    def _pct(x: np.ndarray) -> Optional[float]:
        return float(np.percentile(x, 50)) if len(x) else None

    counts = {OUTCOME_NAMES[c]: int(np.sum(outcome == c)) for c in OUTCOME_NAMES}
    fracs = {k: (v / n_dec if n_dec else None) for k, v in counts.items()}

    return {
        "n": int(n_dec),
        "path_method": "full_path_every_bbo_mark_executable_side",
        "outcome_counts": counts,
        "outcome_fracs": fracs,
        "p_either_side_mfe_ge_12": float(np.mean(either)),
        "p_both_sides_mfe_ge_12": float(np.mean(both)),
        "p_neither": fracs["neither"],
        "p_long_first_incl_both_ordered": fracs["long_first"],
        "p_short_first_incl_both_ordered": fracs["short_first"],
        "p_tie_both_same_index": fracs["both_tie"],
        "LONG": {
            "mean_mfe_bps": float(np.mean(mfe_l)),
            "mean_mae_bps": float(np.mean(mae_l)),
            "p_mfe_ge_12": float(np.mean(reached_l)),
            "p_mfe_ge_20": float(np.mean(mfe_l >= TARGET_BPS)),
            "mean_gross_bps": float(np.mean(gross_l)),
            "mean_net_bps": float(np.mean(net_l)),
            "positive_net_forward_return_rate": float(np.mean(net_l > 0)),
            "median_time_to_mfe12_ms": _pct(t_l12[reached_l].astype(np.float64)),
            "median_time_to_mfe20_ms": _pct(t_l20[t_l20 >= 0].astype(np.float64)),
        },
        "SHORT": {
            "mean_mfe_bps": float(np.mean(mfe_s)),
            "mean_mae_bps": float(np.mean(mae_s)),
            "p_mfe_ge_12": float(np.mean(reached_s)),
            "p_mfe_ge_20": float(np.mean(mfe_s >= TARGET_BPS)),
            "mean_gross_bps": float(np.mean(gross_s)),
            "mean_net_bps": float(np.mean(net_s)),
            "positive_net_forward_return_rate": float(np.mean(net_s > 0)),
            "median_time_to_mfe12_ms": _pct(t_s12[reached_s].astype(np.float64)),
            "median_time_to_mfe20_ms": _pct(t_s20[t_s20 >= 0].astype(np.float64)),
        },
        "ls_asymmetry": {
            "delta_p_mfe12_long_minus_short": float(np.mean(reached_l) - np.mean(reached_s)),
            "delta_mean_net_long_minus_short": float(np.mean(net_l) - np.mean(net_s)),
            "delta_mean_mfe_long_minus_short": float(np.mean(mfe_l) - np.mean(mfe_s)),
            "frac_long_first_among_directional": (
                float(np.sum(outcome == OUTCOME_LONG_FIRST) / np.sum(
                    (outcome == OUTCOME_LONG_FIRST) | (outcome == OUTCOME_SHORT_FIRST)
                ))
                if np.any((outcome == OUTCOME_LONG_FIRST) | (outcome == OUTCOME_SHORT_FIRST))
                else None
            ),
        },
        "mean_n_marks": float(np.mean(n_marks)),
        "_arrays": {
            "idx": idx,
            "outcome": outcome,
            "mfe_l": mfe_l,
            "mfe_s": mfe_s,
            "mae_l": mae_l,
            "mae_s": mae_s,
            "net_l": net_l,
            "net_s": net_s,
            "gross_l": gross_l,
            "gross_s": gross_s,
            "t_l12": t_l12,
            "t_s12": t_s12,
            "reached_l": reached_l,
            "reached_s": reached_s,
            "either": either,
        },
    }


def _median(x: np.ndarray) -> Optional[float]:
    return float(np.median(x)) if len(x) else None


def evaluate_sign_selector(
    path: Dict[str, Any],
    sign: np.ndarray,
    name: str,
) -> Dict[str, Any]:
    """
    Map feature sign → predicted first-passage side (+LONG / −SHORT).
    Report on full population and oracle-conditioned (≥1 side ≥12).
    Oracle-conditioned accuracy is DIAGNOSTIC ONLY — not an achievable ex-ante rate.
    """
    if path.get("n", 0) == 0 or "_arrays" not in path:
        return {"n": 0, "signal": name}

    arr = path["_arrays"]
    idx = arr["idx"]
    # align sign to path decision indices
    sig = sign[idx].astype(np.int8)
    outcome = arr["outcome"]
    either = arr["either"]
    net_l = arr["net_l"]
    net_s = arr["net_s"]
    gross_l = arr["gross_l"]
    gross_s = arr["gross_s"]

    actionable = sig != 0
    # directional outcomes where a first-passage winner exists (exclude neither & ties)
    winner_l = outcome == OUTCOME_LONG_FIRST
    winner_s = outcome == OUTCOME_SHORT_FIRST
    has_winner = winner_l | winner_s

    def _block(mask: np.ndarray, label: str) -> Dict[str, Any]:
        m = mask & actionable
        n = int(np.sum(m))
        if n == 0:
            return {"population": label, "n": 0, "coverage": float(np.mean(mask & actionable)) if np.any(mask) else 0.0}

        pred_long = sig[m] > 0
        # among rows with a clear first-passage winner
        m_win = m & has_winner
        n_win = int(np.sum(m_win))
        if n_win:
            correct = ((sig[m_win] > 0) & winner_l[m_win]) | ((sig[m_win] < 0) & winner_s[m_win])
            dir_acc = float(np.mean(correct))
        else:
            dir_acc = None

        # executable net if we take the predicted side at horizon end
        taken_net = np.where(pred_long, net_l[m], net_s[m])
        taken_gross = np.where(pred_long, gross_l[m], gross_s[m])
        # oracle side among either: pick the side that reached first (ties skipped)
        # diagnostic: if either and we pick correctly vs wrong
        return {
            "population": label,
            "n": n,
            "n_with_clear_winner": n_win,
            "coverage_of_population": float(np.mean(actionable[mask])) if np.any(mask) else None,
            "frac_pred_long": float(np.mean(pred_long)),
            "directional_selection_accuracy": dir_acc,
            "note_accuracy": (
                "P(predicted side == first-passage winner | actionable & clear winner). "
                + (
                    "ORACLE-CONDITIONED — diagnostic only; NOT achievable ex-ante."
                    if label.startswith("oracle")
                    else "Full eligible population (includes neither when no winner — those excluded from accuracy denom)."
                )
            ),
            "mean_gross_bps_followed": float(np.mean(taken_gross)),
            "mean_net_bps_followed": float(np.mean(taken_net)),
            "positive_net_forward_return_rate": float(np.mean(taken_net > 0)),
            "median_net_bps_followed": _median(taken_net),
        }

    # full population
    full_mask = np.ones(len(idx), dtype=np.bool_)
    # oracle-conditioned: ≥1 side reaches 12
    oracle_mask = either

    # also: among oracle with clear ordered winner (exclude ties)
    oracle_ordered = either & has_winner

    return {
        "signal": name,
        "n_actionable_full": int(np.sum(actionable)),
        "coverage_full": float(np.mean(actionable)),
        "full_population": _block(full_mask, "full_eligible"),
        "oracle_conditioned_either_ge12": _block(oracle_mask, "oracle_either_ge12_DIAGNOSTIC_ONLY"),
        "oracle_ordered_winner": _block(oracle_ordered, "oracle_ordered_winner_DIAGNOSTIC_ONLY"),
        "agreement_with_mid_sign": None,  # filled by caller when mid available
    }


def feature_association_descriptive(
    path: Dict[str, Any],
    feats_on_grid: Dict[str, np.ndarray],
) -> Dict[str, Any]:
    """
    Pre-declared descriptive association of continuous features with first-passage side.
    Tertile bands only — not threshold-optimized / not used for feature selection.
    """
    if path.get("n", 0) == 0 or "_arrays" not in path:
        return {}
    arr = path["_arrays"]
    outcome = arr["outcome"]
    either = arr["either"]
    winner_l = outcome == OUTCOME_LONG_FIRST
    winner_s = outcome == OUTCOME_SHORT_FIRST
    has_winner = winner_l | winner_s

    out: Dict[str, Any] = {}
    for fname, x in feats_on_grid.items():
        lo, hi = tertile_edges(x)
        bands = {
            "low": x <= lo,
            "mid": (x > lo) & (x <= hi),
            "high": x > hi,
        }
        block: Dict[str, Any] = {"edges": [lo, hi], "bands": {}}
        for bname, m in bands.items():
            m_full = m
            m_or = m & either
            m_win = m & has_winner
            block["bands"][bname] = {
                "n": int(np.sum(m_full)),
                "p_either_ge12": float(np.mean(either[m_full])) if np.any(m_full) else None,
                "p_long_first": float(np.mean(winner_l[m_full])) if np.any(m_full) else None,
                "p_short_first": float(np.mean(winner_s[m_full])) if np.any(m_full) else None,
                "frac_long_first_among_ordered_winners": (
                    float(np.sum(winner_l[m_win]) / np.sum(m_win)) if np.any(m_win) else None
                ),
                "oracle_n": int(np.sum(m_or)),
                "oracle_frac_long_first_among_ordered": (
                    float(np.sum(winner_l[m_or & has_winner]) / np.sum(m_or & has_winner))
                    if np.any(m_or & has_winner)
                    else None
                ),
            }
        # descriptive Δ: high-band frac long-first among winners minus low-band
        hi_f = block["bands"]["high"]["frac_long_first_among_ordered_winners"]
        lo_f = block["bands"]["low"]["frac_long_first_among_ordered_winners"]
        block["delta_frac_long_first_high_minus_low"] = (
            None if hi_f is None or lo_f is None else hi_f - lo_f
        )
        out[fname] = block
    return out


def chrono_blocks(path: Dict[str, Any], t: np.ndarray) -> Dict[str, Any]:
    if path.get("n", 0) == 0 or "_arrays" not in path:
        return {}
    arr = path["_arrays"]
    idx = arr["idx"]
    tg = t[idx]
    t0, t1 = int(tg[0]), int(tg[-1])
    e1 = t0 + (t1 - t0) // 3
    e2 = t0 + 2 * (t1 - t0) // 3
    outcome = arr["outcome"]
    either = arr["either"]
    winner_l = outcome == OUTCOME_LONG_FIRST
    winner_s = outcome == OUTCOME_SHORT_FIRST
    has_winner = winner_l | winner_s
    out = {}
    for name, m in (
        ("block_0", tg < e1),
        ("block_1", (tg >= e1) & (tg < e2)),
        ("block_2", tg >= e2),
    ):
        m_win = m & has_winner
        out[name] = {
            "n": int(np.sum(m)),
            "p_either_ge12": float(np.mean(either[m])) if np.any(m) else None,
            "p_long_first": float(np.mean(winner_l[m])) if np.any(m) else None,
            "p_short_first": float(np.mean(winner_s[m])) if np.any(m) else None,
            "frac_long_first_among_ordered_winners": (
                float(np.sum(winner_l[m_win]) / np.sum(m_win)) if np.any(m_win) else None
            ),
            "mean_net_long": float(np.mean(arr["net_l"][m])) if np.any(m) else None,
            "mean_net_short": float(np.mean(arr["net_s"][m])) if np.any(m) else None,
        }
    return out


def temporal_dependence_disclosure(
    bbo: Dict[str, np.ndarray],
    path: Dict[str, Any],
    mid_sign: np.ndarray,
) -> Dict[str, Any]:
    """Disclose overlapping horizons / serial dependence — raw n ≠ i.i.d. trials."""
    if path.get("n", 0) == 0 or "_arrays" not in path:
        return {}
    arr = path["_arrays"]
    idx = arr["idx"]
    outcome = arr["outcome"]
    # lag-1 outcome agreement on consecutive decision-grid points with clear winners
    if len(idx) < 2:
        return {"n": int(len(idx))}
    o0 = outcome[:-1]
    o1 = outcome[1:]
    w = ((o0 == OUTCOME_LONG_FIRST) | (o0 == OUTCOME_SHORT_FIRST)) & (
        (o1 == OUTCOME_LONG_FIRST) | (o1 == OUTCOME_SHORT_FIRST)
    )
    lag1_outcome = float(np.mean(o0[w] == o1[w])) if np.any(w) else None

    # decision grid spacing
    dt = np.diff(bbo["t"][idx].astype(np.float64))
    mid = mid_sign[idx]
    e = (mid[:-1] != 0) & (mid[1:] != 0)
    lag1_mid = float(np.mean(mid[:-1][e] == mid[1:][e])) if np.any(e) else None

    return {
        "session_span_ms": int(bbo["t"][-1] - bbo["t"][0]) if len(bbo["t"]) else 0,
        "decision_stride_ms": DECISION_STRIDE_MS,
        "n_decisions": int(len(idx)),
        "mean_decision_gap_ms": float(np.mean(dt)) if len(dt) else None,
        "median_decision_gap_ms": float(np.median(dt)) if len(dt) else None,
        "outcome_lag1_agree_both_clear_winners": lag1_outcome,
        "mid_sign_lag1_agree_both_nonzero_on_grid": lag1_mid,
        "overlapping_horizons": (
            "Horizons 1s/5s/15s/1m/5m/15m share the same decision grid filtered only by "
            "forward room; path windows overlap heavily across adjacent decisions and "
            "across nested horizons. Counts are not independent trials."
        ),
        "interpretation": (
            "First-passage labels and mid-sign are serially dependent on the 100ms grid; "
            "prefer chrono blocks + disclosed dependence over raw-n significance claims."
        ),
    }


def common_sample_sign_compare(
    path: Dict[str, Any],
    signs: Dict[str, np.ndarray],
) -> Dict[str, Any]:
    """Fair overlap: rows where mid and each compared sign are both nonzero."""
    if path.get("n", 0) == 0 or "_arrays" not in path:
        return {}
    arr = path["_arrays"]
    idx = arr["idx"]
    mid = signs["last_nonzero_mid_sign"][idx]
    outcome = arr["outcome"]
    either = arr["either"]
    winner_l = outcome == OUTCOME_LONG_FIRST
    winner_s = outcome == OUTCOME_SHORT_FIRST
    has_winner = winner_l | winner_s
    out: Dict[str, Any] = {
        "note": (
            "Fair overlap on decision-grid rows vs last_nonzero_mid_sign; not i.i.d. "
            "Raw event mid_sign is reported separately (sparse on 100ms grid)."
        )
    }

    def _on_mask(sign_vec: np.ndarray, mask: np.ndarray, label: str) -> Dict[str, Any]:
        actionable = mask & (sign_vec != 0)
        n = int(np.sum(actionable))
        m_win = actionable & has_winner
        n_win = int(np.sum(m_win))
        if n_win:
            correct = ((sign_vec[m_win] > 0) & winner_l[m_win]) | (
                (sign_vec[m_win] < 0) & winner_s[m_win]
            )
            acc = float(np.mean(correct))
        else:
            acc = None
        taken_net = (
            np.where(sign_vec[actionable] > 0, arr["net_l"][actionable], arr["net_s"][actionable])
            if n
            else np.array([])
        )
        m_or = actionable & either & has_winner
        if np.any(m_or):
            correct_or = ((sign_vec[m_or] > 0) & winner_l[m_or]) | (
                (sign_vec[m_or] < 0) & winner_s[m_or]
            )
            acc_or = float(np.mean(correct_or))
            taken_net_or = np.where(
                sign_vec[m_or] > 0, arr["net_l"][m_or], arr["net_s"][m_or]
            )
        else:
            acc_or = None
            taken_net_or = np.array([])
        return {
            "signal": label,
            "n_mask": int(np.sum(mask)),
            "n_actionable": n,
            "n_with_clear_winner": n_win,
            "directional_selection_accuracy_full": acc,
            "mean_net_bps_followed_full": float(np.mean(taken_net)) if n else None,
            "oracle_ordered_n": int(np.sum(m_or)),
            "directional_selection_accuracy_oracle_ordered_DIAGNOSTIC_ONLY": acc_or,
            "mean_net_bps_followed_oracle_ordered_DIAGNOSTIC_ONLY": (
                float(np.mean(taken_net_or)) if len(taken_net_or) else None
            ),
        }

    for sname, sig_all in signs.items():
        if sname in ("last_nonzero_mid_sign", "mid_sign_v1_raw_event"):
            continue
        sig = sig_all[idx]
        mask = (mid != 0) & (sig != 0)
        agree = float(np.mean(mid[mask] == sig[mask])) if np.any(mask) else None
        out[f"last_mid_and_{sname}"] = {
            "n_mask": int(np.sum(mask)),
            "sign_agree": agree,
            "last_nonzero_mid_sign": _on_mask(mid, mask, "last_nonzero_mid_sign"),
            sname: _on_mask(sig, mask, sname),
        }
    return out


def summarize_path_public(path: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in path.items() if k != "_arrays"}


def verdict_from(h5: Dict[str, Any]) -> Dict[str, Any]:
    """
    Pre-declared single-session decision rules (exploratory):
    ADVANCE: only if a causal sign clearly separates first-passage side with
             material accuracy AND followed mean net is not cost-dominated —
             then still capped at HOLD on one soak.
    HOLD: modest separation / oracle diagnostic enrichment but nets ≈ −RT or
          single-session only.
    REJECT: no cost-relevant directional first-passage discrimination beyond
            baselines / chance on this tape.
    """
    sel = h5.get("sign_selectors_1m", {})
    # Prefer causal last-nonzero mid-sign (grid-usable); raw event mid_sign is sparse.
    mid = sel.get("last_nonzero_mid_sign") or sel.get("mid_sign_v1_raw_event") or {}
    full = mid.get("full_population", {})
    oracle = mid.get("oracle_ordered_winner", {})
    acc_full = full.get("directional_selection_accuracy")
    acc_or = oracle.get("directional_selection_accuracy")
    net_full = full.get("mean_net_bps_followed")
    net_or = oracle.get("mean_net_bps_followed")
    n_win_full = full.get("n_with_clear_winner") or 0
    n_win_or = oracle.get("n_with_clear_winner") or 0

    MIN_N = 100  # pre-declared: ignore tiny-n flukes (e.g. raw mid_sign on grid)

    def _usable(acc: Optional[float], n_win: int) -> Optional[float]:
        if acc is None or n_win < MIN_N:
            return None
        return acc

    acc_full_u = _usable(acc_full, int(n_win_full))
    acc_or_u = _usable(acc_or, int(n_win_or))

    # best non-mid full accuracy among pressure / persist (min-n gated)
    best_other_acc = None
    best_other_name = None
    best_other_net = None
    best_other_n = None
    for name, block in sel.items():
        if name in ("last_nonzero_mid_sign", "mid_sign_v1_raw_event"):
            continue
        fp = block.get("full_population") or {}
        a = fp.get("directional_selection_accuracy")
        nw = int(fp.get("n_with_clear_winner") or 0)
        nnet = fp.get("mean_net_bps_followed")
        au = _usable(a, nw)
        if au is None:
            continue
        if best_other_acc is None or au > best_other_acc:
            best_other_acc = au
            best_other_name = name
            best_other_net = nnet
            best_other_n = nw

    h1 = h5["horizons"]["1m"]
    p_either = h1.get("p_either_side_mfe_ge_12") or 0.0
    reasons: List[str] = []

    # Chance baseline for binary L/S among ordered winners ≈ 0.5
    CHANCE = 0.50
    MATERIAL = 0.58  # pre-declared modest lift bar (not tuned on eval)
    # Cost-clearing bar for followed mean net (still descriptive, not a tune)
    NET_MILD = -RT_COST_BPS * 0.5  # > −6 bps

    if p_either < 0.15:
        decision = "REJECT"
        reasons.append(f"either-side P(MFE≥12)@1m={p_either:.3f} < 0.15 — scarce opportunity")
    elif (
        acc_full_u is not None
        and acc_full_u >= MATERIAL
        and net_full is not None
        and net_full > NET_MILD
    ):
        decision = "HOLD"  # ADVANCE-class evidence capped on one soak
        reasons.append(
            f"last_nonzero_mid_sign full-pop selection acc={acc_full_u:.3f} (n_win={n_win_full}) "
            f"with milder net={net_full:.2f}; single-session cap → HOLD (not ADVANCE)"
        )
    elif (
        (acc_full_u is not None and acc_full_u >= MATERIAL and net_full is not None and net_full > -RT_COST_BPS + 1.0)
        or (
            best_other_acc is not None
            and best_other_acc >= MATERIAL
            and best_other_net is not None
            and best_other_net > -RT_COST_BPS + 1.0
        )
    ):
        # Material accuracy AND followed net clearly better than −RT (still negative OK for HOLD)
        decision = "HOLD"
        reasons.append(
            "modest first-passage side separation with followed net better than pure −RT drag, "
            "but not a deployable after-cost edge on this soak"
        )
    elif (acc_full_u is not None and acc_full_u >= MATERIAL) or (
        best_other_acc is not None and best_other_acc >= MATERIAL
    ):
        # Accuracy lift exists but nets still ≈ −RT → REJECT directional-selection programme
        decision = "REJECT"
        reasons.append(
            f"some sign accuracy ≥ {MATERIAL} (mid={acc_full_u}, best_other={best_other_name}:{best_other_acc}) "
            "but followed mean nets remain ≈ −RT cost — not cost-relevant directional selection"
        )
        if net_full is not None:
            reasons.append(f"followed mean net (last_nonzero_mid, full)={net_full:.2f} bps")
        if best_other_net is not None:
            reasons.append(f"followed mean net ({best_other_name}, full)={best_other_net:.2f} bps")
    else:
        decision = "REJECT"
        reasons.append(
            "pre-decision signs do not materially distinguish which executable side "
            f"reaches 12bps first beyond ~chance (last_mid full acc={acc_full_u}, "
            f"best other={best_other_name}:{best_other_acc}; "
            f"oracle-ordered last_mid acc={acc_or_u} DIAGNOSTIC ONLY; min_n_win={MIN_N})"
        )
        if net_full is not None:
            reasons.append(f"followed mean net (last_nonzero_mid, full)={net_full:.2f} bps ≈ −RT cost")

    # Never ADVANCE on this single soak
    if decision == "ADVANCE":
        decision = "HOLD"
        reasons.append("single-session exploratory — capped at HOLD")

    # Oracle-conditioned lift alone never rescues REJECT
    if decision == "REJECT" and acc_or_u is not None and acc_or_u >= 0.62 and (
        acc_full_u is None or acc_full_u < MATERIAL
    ):
        reasons.append(
            "oracle-conditioned accuracy must NOT be read as achievable ex-ante rate; "
            "full-population selection remains near chance / cost-dominated → REJECT stands"
        )

    return {
        "decision": decision,
        "reasons": reasons,
        "headline_1m": {
            "p_either_side_mfe_ge_12": p_either,
            "p_both_sides_mfe_ge_12": h1.get("p_both_sides_mfe_ge_12"),
            "outcome_fracs": h1.get("outcome_fracs"),
            "last_nonzero_mid_dir_acc_full": acc_full,
            "last_nonzero_mid_dir_acc_full_min_n_gated": acc_full_u,
            "last_nonzero_mid_n_with_clear_winner_full": n_win_full,
            "last_nonzero_mid_dir_acc_oracle_ordered_DIAGNOSTIC_ONLY": acc_or,
            "last_nonzero_mid_mean_net_followed_full": net_full,
            "last_nonzero_mid_mean_net_followed_oracle_DIAGNOSTIC_ONLY": net_or,
            "best_other_sign": best_other_name,
            "best_other_dir_acc_full": best_other_acc,
            "best_other_n_with_clear_winner": best_other_n,
            "best_other_mean_net_followed_full": best_other_net,
            "chance_baseline": CHANCE,
            "material_acc_bar_predeclared": MATERIAL,
            "min_n_with_clear_winner": MIN_N,
        },
        "immutable": {
            "V1": "preserved",
            "V0_2": "HOLD",
            "H3": "REJECT",
            "H4": "HOLD",
            "no_opportunity_engine": True,
            "no_new_indicators": True,
            "Freeze": "untouched",
        },
    }


def h5_core(
    bbo: Dict[str, np.ndarray],
    feats: Dict[str, np.ndarray],
    eligible: np.ndarray,
) -> Dict[str, Any]:
    grid = decision_grid(bbo["t"], eligible, DECISION_STRIDE_MS, HORIZONS_MS["1m"])
    print(f"  decision grid n={len(grid)} stride_ms={DECISION_STRIDE_MS}", flush=True)

    # Causal carry of last nonzero mid tick-sign onto the decision grid.
    # Raw mid_sign is event-sparse (nonzero only on the BBO that moved mid); without
    # carry, a 100ms grid almost never sees it. last_nonzero_mid_sign is the same
    # mid-sign information in causal state form — not a new tuned indicator.
    mid_s = feats["mid_sign"].astype(np.int8)
    last_mid = np.zeros(len(mid_s), dtype=np.int8)
    cur = 0
    for i in range(len(mid_s)):
        if mid_s[i] != 0:
            cur = int(mid_s[i])
        last_mid[i] = cur

    signs = {
        "mid_sign_v1_raw_event": mid_s,
        "last_nonzero_mid_sign": last_mid,
        "persist_mid_n5_v0_2": feats["persist_mid_n5"],
        "ofi_sign": feats["ofi_sign"],
        "qi_sign": feats["qi_sign"],
        "micro_disp_sign": feats["micro_sign"],
        "trade_flow_1s_sign": feats["flow_sign"],
    }

    horizons: Dict[str, Any] = {}
    paths: Dict[str, Dict[str, Any]] = {}
    for hname, hms in HORIZONS_MS.items():
        g = grid_with_horizon_room(bbo["t"], grid, hms)
        print(f"  dual-side first-passage {hname} (n_grid={len(g)})…", flush=True)
        path = dual_side_first_passage(bbo, g, hms)
        paths[hname] = path
        horizons[hname] = summarize_path_public(path)

    path_1m = paths["1m"]
    print("  sign selectors @ 1m…", flush=True)
    selectors: Dict[str, Any] = {}
    for sname, sig in signs.items():
        selectors[sname] = evaluate_sign_selector(path_1m, sig, sname)
        if sname not in ("mid_sign_v1_raw_event", "last_nonzero_mid_sign") and path_1m.get("n", 0):
            idx = path_1m["_arrays"]["idx"]
            mid = signs["last_nonzero_mid_sign"][idx]
            other = sig[idx]
            both = (mid != 0) & (other != 0)
            selectors[sname]["agreement_with_last_nonzero_mid_sign"] = (
                float(np.mean(mid[both] == other[both])) if np.any(both) else None
            )

    print("  feature tertiles + chrono…", flush=True)
    grid_1m = path_1m["_arrays"]["idx"] if path_1m.get("n", 0) else np.zeros(0, dtype=np.int64)
    vol = vol_5s_on_grid(bbo, feats["mid"], grid_1m) if len(grid_1m) else np.zeros(0)
    cont_feats = {
        "spread_bps": feats["spread_bps"][grid_1m] if len(grid_1m) else np.zeros(0),
        "depth": feats["depth"][grid_1m] if len(grid_1m) else np.zeros(0),
        "trade_count_1s": feats["trade_count_1s"][grid_1m] if len(grid_1m) else np.zeros(0),
        "vol_5s_bps": vol,
        "qi": feats["qi"][grid_1m] if len(grid_1m) else np.zeros(0),
        "micro_disp_bps": feats["micro_disp_bps"][grid_1m] if len(grid_1m) else np.zeros(0),
        "ofi": feats["ofi"][grid_1m] if len(grid_1m) else np.zeros(0),
        "trade_flow_1s": feats["trade_flow_1s"][grid_1m] if len(grid_1m) else np.zeros(0),
    }
    assoc = feature_association_descriptive(path_1m, cont_feats)
    chrono = chrono_blocks(path_1m, bbo["t"])
    temporal = temporal_dependence_disclosure(bbo, path_1m, last_mid)
    common = common_sample_sign_compare(path_1m, signs)

    # Aux horizons: mid/persist/ofi/flow only (same pre-declared signs; no tune)
    selectors_by_h: Dict[str, Any] = {"1m": selectors}
    for hname in ("15s", "5m"):
        path_h = paths[hname]
        sel_h = {}
        for sname, sig in signs.items():
            if sname not in (
                "last_nonzero_mid_sign",
                "persist_mid_n5_v0_2",
                "trade_flow_1s_sign",
                "ofi_sign",
            ):
                continue
            sel_h[sname] = evaluate_sign_selector(path_h, sig, sname)
        selectors_by_h[hname] = sel_h

    # Drop heavy arrays from memory before JSON (already summarized in horizons)
    for p in paths.values():
        p.pop("_arrays", None)

    return {
        "decision_stride_ms": DECISION_STRIDE_MS,
        "n_decision_grid": int(len(grid)),
        "q_policy": Q_POLICY,
        "freshness_max_ms": FRESHNESS_MAX_MS,
        "rt_cost_bps": RT_COST_BPS,
        "no_gap_carry": True,
        "causal_features_only": True,
        "horizons": horizons,
        "sign_selectors_1m": selectors,
        "sign_selectors_aux_horizons": selectors_by_h,
        "feature_tertile_association_1m": assoc,
        "chrono_tertiles_1m": chrono,
        "temporal_dependence": temporal,
        "common_sample_sign_compare_1m": common,
        "persist_n": PERSIST_N,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--book-jsonl", required=True)
    ap.add_argument("--agg-jsonl", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--max-rows", type=int, default=None)
    args = ap.parse_args()

    print("loading BBO…", flush=True)
    bbo = load_bbo(Path(args.book_jsonl))
    if args.max_rows is not None:
        for k in bbo:
            bbo[k] = bbo[k][: args.max_rows]
    print(f"  n_bbo={len(bbo['t'])}", flush=True)

    print("loading aggTrade…", flush=True)
    trade_t, trade_sq = load_agg_signed(Path(args.agg_jsonl))
    print(f"  n_agg={len(trade_t)}", flush=True)

    print("features…", flush=True)
    feats = compute_features(bbo, trade_t, trade_sq)
    n = len(bbo["t"])
    eligible = (bbo["age"] <= FRESHNESS_MAX_MS) & (np.arange(n) > 0)

    print("H5 dual-side first-passage directional selection…", flush=True)
    h5 = h5_core(bbo, feats, eligible)
    verdict = verdict_from(h5)
    print(f"VERDICT: {verdict['decision']}", flush=True)

    report = {
        "ok": True,
        "hypothesis": "H5_directional_first_passage_selection",
        "cdr": "CDR-41",
        "session_id": "8a052e8f-6a37-4d3a-9d2e-7eaa7635b06b",
        "n_bbo": int(n),
        "n_agg_trades": int(len(trade_t)),
        "session_span_ms": int(bbo["t"][-1] - bbo["t"][0]) if n else 0,
        "rt_cost_bps": RT_COST_BPS,
        "rules_ref": ".cursor/rules/chronosentiment-core.mdc",
        "h5": h5,
        "verdict": verdict,
        "constraints": {
            "no_threshold_tune": True,
            "no_eval_based_feature_selection": True,
            "no_new_indicators": True,
            "no_future_leak": True,
            "no_labels_training": True,
            "no_opportunity_engine": True,
            "no_v1_v02_h3_h4_reopen": True,
            "freeze_untouched": True,
            "oracle_conditioned_is_diagnostic_only": True,
            "path_mfe_method": "full_path_every_bbo_mark_executable_side",
            "sample_note": "~90m soak; temporally dependent; overlapping horizons; exploratory single session",
        },
        "priors": {
            "H3": "REJECT (CDR-39 accepted)",
            "H4": "HOLD (CDR-40 accepted)",
            "V0_2": "HOLD",
            "V1": "preserved",
        },
    }

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    print(json.dumps({"ok": True, "out": str(out), "verdict": verdict["decision"], "headline": verdict["headline_1m"]}, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
