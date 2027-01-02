"""MVC-005 Stage 2 descriptive helpers.

Locked before scoring. No predictive fit, no threshold search.
Rules: .cursor/rules/chronosentiment-core.mdc
Predeclaration: research/mvc005/MVC005_PREDECLARATION_2026-12-05.md
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from research.mvc005.calendar_aggregate import horizon_step_ms
from research.mvc005.synthetic_eligibility import candle_direction, classify_completed_bar
from research.mvc005.synthetic_methodology import BOOT_B, BOOT_SEED

Q_GRID = (0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95)
CONDITIONS = ("G+S", "R+B", "G+B", "R+S")
HEADLINE = ("G+S", "R+B")
MATCHING_AGREEMENT = {"G+S": "G+B", "R+B": "R+S"}


def dist_summary(values: np.ndarray, n_min: int) -> Dict[str, Any]:
    v = np.asarray(values, dtype=float)
    finite = v[np.isfinite(v)]
    n = int(len(finite))
    out: Dict[str, Any] = {
        "n": n,
        "thin": n < n_min,
        "mean": None,
        "median": None,
        "quantiles": {},
    }
    if n == 0:
        return out
    out["mean"] = float(np.mean(finite))
    out["median"] = float(np.median(finite))
    qs = np.quantile(finite, list(Q_GRID))
    out["quantiles"] = {str(q): float(x) for q, x in zip(Q_GRID, qs)}
    return out


def bowley_skew(values: np.ndarray) -> Optional[float]:
    v = np.asarray(values, dtype=float)
    finite = v[np.isfinite(v)]
    if len(finite) == 0:
        return None
    q25, q50, q75 = np.quantile(finite, [0.25, 0.50, 0.75])
    if q75 == q25:
        return None
    return float((q75 + q25 - 2.0 * q50) / (q75 - q25))


def day_start_ms(open_time_ms: int) -> int:
    ts = pd.Timestamp(int(open_time_ms), unit="ms", tz="UTC").floor("D")
    return int(ts.timestamp() * 1000)


def day_refit_tail_thresholds(
    z_r: np.ndarray,
    outcome_open_ms: np.ndarray,
    origin_open_ms: np.ndarray,
    min_obs: int,
) -> Dict[str, np.ndarray]:
    """Prior-only expanding P95/P05, frozen at each UTC day start.

    A z^r observation is available only when its outcome bar has opened,
    and only if that outcome open is strictly before the origin day's UTC start.
    Same-day outcomes do not update that day's threshold.
    """
    z_r = np.asarray(z_r, dtype=float)
    outcome_open_ms = np.asarray(outcome_open_ms, dtype=np.int64)
    origin_open_ms = np.asarray(origin_open_ms, dtype=np.int64)
    n = len(origin_open_ms)
    p95_abs = np.full(n, np.nan)
    p95 = np.full(n, np.nan)
    p05 = np.full(n, np.nan)
    order = np.argsort(outcome_open_ms, kind="mergesort")
    hist: List[float] = []
    cursor = 0
    cached_day = None
    cached = (np.nan, np.nan, np.nan)
    for i in range(n):
        day0 = day_start_ms(int(origin_open_ms[i]))
        if day0 != cached_day:
            while cursor < len(order) and int(outcome_open_ms[order[cursor]]) < day0:
                val = float(z_r[order[cursor]])
                if np.isfinite(val):
                    hist.append(val)
                cursor += 1
            if len(hist) >= min_obs:
                arr = np.asarray(hist, dtype=float)
                cached = (
                    float(np.quantile(np.abs(arr), 0.95)),
                    float(np.quantile(arr, 0.95)),
                    float(np.quantile(arr, 0.05)),
                )
            else:
                cached = (np.nan, np.nan, np.nan)
            cached_day = day0
        p95_abs[i], p95[i], p05[i] = cached
    return {"p95_abs": p95_abs, "p95": p95, "p05": p05}


def next_bar_outcomes(
    origin_open: float,
    origin_close: float,
    next_open: float,
    next_high: float,
    next_low: float,
    next_close: float,
    next_rvol: float,
    sigma: float,
    rho: float,
) -> Dict[str, float]:
    """Stage 2 outcomes on the immediate next bar. Origin classification is not an input."""
    del origin_open, origin_close
    out = {
        "r": np.nan,
        "r_up": np.nan,
        "r_down": np.nan,
        "rng": np.nan,
        "rvol": np.nan,
        "z_rho": np.nan,
        "z_sigma": np.nan,
        "z_r": np.nan,
        "z_up": np.nan,
        "z_down": np.nan,
    }
    if np.isfinite(next_open) and next_open > 0 and np.isfinite(next_close) and next_close > 0:
        r = float(np.log(next_close / next_open))
        out["r"] = r
        out["r_up"] = float(max(r, 0.0))
        out["r_down"] = float(max(-r, 0.0))
    if np.isfinite(next_open) and next_open > 0 and np.isfinite(next_high) and np.isfinite(next_low):
        out["rng"] = float((next_high - next_low) / next_open * 1e4)
    if np.isfinite(next_rvol):
        out["rvol"] = float(next_rvol)
    if np.isfinite(rho) and rho > 0 and np.isfinite(out["rng"]):
        out["z_rho"] = float(out["rng"] / rho)
    if np.isfinite(sigma) and sigma > 0:
        if np.isfinite(out["rvol"]):
            out["z_sigma"] = float(out["rvol"] / sigma)
        if np.isfinite(out["r"]):
            out["z_r"] = float(out["r"] / sigma)
            out["z_up"] = float(out["r_up"] / sigma)
            out["z_down"] = float(out["r_down"] / sigma)
    return out


def q5_next_eligibility(next_bar: Optional[pd.Series], next_available: bool) -> Dict[str, Any]:
    if not next_available or next_bar is None:
        return {
            "condition_eligible": False,
            "direction_eligible": False,
            "next_condition": None,
            "next_direction": None,
            "exclusion_condition": "missing_or_incomplete",
            "exclusion_direction": "missing_or_incomplete",
        }
    clf = classify_completed_bar(next_bar)
    direction = candle_direction(float(next_bar["open"]), float(next_bar["close"]))
    cond_ok = bool(clf["eligible_four_condition"])
    dir_ok = direction in {"green", "red"}
    cond_excl = None
    if not cond_ok:
        if direction == "doji":
            cond_excl = "doji"
        elif direction == "invalid_candle":
            cond_excl = "invalid_candle"
        elif clf["flow"] == "balanced":
            cond_excl = "balanced_flow"
        elif clf["flow"] == "invalid":
            cond_excl = "invalid_flow"
        else:
            cond_excl = "ineligible"
    dir_excl = None
    if not dir_ok:
        dir_excl = "doji" if direction == "doji" else "invalid_ohlc"
    return {
        "condition_eligible": cond_ok,
        "direction_eligible": dir_ok,
        "next_condition": clf["condition"],
        "next_direction": direction,
        "exclusion_condition": cond_excl,
        "exclusion_direction": dir_excl,
    }


def condition_run_lengths(
    opens: Sequence[int],
    conditions: Sequence[Optional[str]],
    eligible: Sequence[bool],
    horizon: str,
) -> Dict[str, List[int]]:
    """Runs end when the immediately next scheduled interval is missing or changes condition."""
    step = horizon_step_ms(horizon)
    opens = [int(x) for x in opens]
    runs: Dict[str, List[int]] = {c: [] for c in CONDITIONS}
    n = len(opens)
    i = 0
    while i < n:
        if not bool(eligible[i]) or conditions[i] not in CONDITIONS:
            i += 1
            continue
        cond = conditions[i]
        length = 1
        j = i
        while (
            j + 1 < n
            and opens[j + 1] == opens[j] + step
            and bool(eligible[j + 1])
            and conditions[j + 1] == cond
        ):
            length += 1
            j += 1
        runs[str(cond)].append(length)
        i = j + 1
    return runs


def day_block_bootstrap_median(
    values: np.ndarray,
    days: np.ndarray,
    mask: np.ndarray,
    n_boot: int = BOOT_B,
    seed: int = BOOT_SEED,
) -> Dict[str, Any]:
    values = np.asarray(values, dtype=float)
    days = np.asarray(days)
    mask = np.asarray(mask, dtype=bool) & np.isfinite(values)
    point_vals = values[mask]
    point = float(np.median(point_vals)) if len(point_vals) else float("nan")
    uniq = list(pd.unique(days[mask])) if np.any(mask) else []
    groups = [values[mask & (days == d)] for d in uniq]
    rng = np.random.default_rng(seed)
    stats: List[float] = []
    nd = len(groups)
    for _ in range(int(n_boot)):
        if nd == 0:
            break
        idx = rng.integers(0, nd, size=nd)
        sample = np.concatenate([groups[i] for i in idx])
        stats.append(float(np.median(sample)) if len(sample) else float("nan"))
    finite = np.asarray([s for s in stats if np.isfinite(s)], dtype=float)
    lo = hi = float("nan")
    if len(finite):
        lo, hi = np.quantile(finite, [0.05, 0.95])
    return {
        "point": point,
        "n": int(len(point_vals)),
        "B": int(n_boot),
        "seed": int(seed),
        "block": "utc_calendar_day",
        "ci90_lo": float(lo),
        "ci90_hi": float(hi),
        "n_replicates": len(stats),
    }


def day_block_bootstrap_rate(
    numer: np.ndarray,
    denom: np.ndarray,
    days: np.ndarray,
    n_boot: int = BOOT_B,
    seed: int = BOOT_SEED,
) -> Dict[str, Any]:
    numer = np.asarray(numer, dtype=bool)
    denom = np.asarray(denom, dtype=bool)
    days = np.asarray(days)
    point_d = int(denom.sum())
    point = float(numer[denom].sum() / point_d) if point_d else float("nan")
    uniq = list(pd.unique(days))
    groups = [(numer[days == d], denom[days == d]) for d in uniq]
    rng = np.random.default_rng(seed)
    stats: List[float] = []
    nd = len(groups)
    for _ in range(int(n_boot)):
        if nd == 0:
            break
        idx = rng.integers(0, nd, size=nd)
        num = 0
        den = 0
        for i in idx:
            n_i, d_i = groups[i]
            num += int(n_i[d_i].sum())
            den += int(d_i.sum())
        stats.append(float(num / den) if den else float("nan"))
    finite = np.asarray([s for s in stats if np.isfinite(s)], dtype=float)
    lo = hi = float("nan")
    if len(finite):
        lo, hi = np.quantile(finite, [0.05, 0.95])
    return {
        "point": point,
        "n_denom": point_d,
        "B": int(n_boot),
        "seed": int(seed),
        "block": "utc_calendar_day",
        "ci90_lo": float(lo),
        "ci90_hi": float(hi),
        "n_replicates": len(stats),
    }


def sign_of(value: Optional[float]) -> Optional[int]:
    if value is None or not np.isfinite(value) or value == 0:
        return 0 if value == 0 else None
    return 1 if value > 0 else -1


def median_contrast(a: np.ndarray, b: np.ndarray) -> Optional[float]:
    a = np.asarray(a, dtype=float)
    b = np.asarray(b, dtype=float)
    a = a[np.isfinite(a)]
    b = b[np.isfinite(b)]
    if len(a) == 0 or len(b) == 0:
        return None
    return float(np.median(a) - np.median(b))
