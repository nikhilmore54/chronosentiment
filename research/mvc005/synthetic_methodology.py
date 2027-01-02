"""Synthetic-fixture helpers for MVC-005 locked methodology.

Used only by readiness tests. Must not be applied to the historical archives
in this packet. No Stage 1 or Stage 2 characterization.
Rules: .cursor/rules/chronosentiment-core.mdc
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

N_MIN_15M = 50
N_MIN_1H = 30
BOOT_B = 500
BOOT_SEED = 42
BOOT_CI = (0.05, 0.95)  # 90% interval

DECLARED_WINDOWS = {
    "previously-examined-2024-11-2026-10": ("2024-11-01T00:00:00+00:00", "2026-11-01T00:00:00+00:00"),
    "previously-examined-forward": ("2026-11-01T00:00:00+00:00", "2026-12-05T00:00:00+00:00"),
    "previously-examined-backward": ("2023-11-01T00:00:00+00:00", "2024-11-01T00:00:00+00:00"),
    "previously-examined-historical": ("2022-11-01T00:00:00+00:00", "2023-11-01T00:00:00+00:00"),
}


def n_min_for_horizon(horizon: str) -> int:
    if horizon == "15m":
        return N_MIN_15M
    if horizon == "1h":
        return N_MIN_1H
    raise ValueError(f"unsupported horizon: {horizon}")


def utc_day_codes(open_time_ms: Sequence[int]) -> np.ndarray:
    ts = pd.to_datetime(np.asarray(open_time_ms, dtype=np.int64), unit="ms", utc=True)
    return ts.floor("D").asi8


def expanding_median_baseline(
    x: np.ndarray,
    day_codes: np.ndarray,
    min_obs: int,
    valid_mask: Optional[np.ndarray] = None,
) -> np.ndarray:
    """Causal expanding median of prior valid x; frozen at each UTC day start."""
    x = np.asarray(x, dtype=float)
    day_codes = np.asarray(day_codes)
    n = len(x)
    if valid_mask is None:
        valid_mask = np.isfinite(x)
    else:
        valid_mask = np.asarray(valid_mask, dtype=bool) & np.isfinite(x)
    out = np.full(n, np.nan)
    hist: List[float] = []
    cur = np.nan
    last_day = None
    for i in range(n):
        d = day_codes[i]
        if d != last_day:
            cur = float(np.median(hist)) if len(hist) >= min_obs else np.nan
            last_day = d
        out[i] = cur
        if valid_mask[i]:
            hist.append(float(x[i]))
    return out


def relative_ratio(raw: np.ndarray, baseline: np.ndarray) -> np.ndarray:
    """raw / baseline with no epsilon. Invalid if raw<=0 or baseline unavailable/<=0."""
    raw = np.asarray(raw, dtype=float)
    baseline = np.asarray(baseline, dtype=float)
    out = np.full(len(raw), np.nan)
    ok = np.isfinite(raw) & np.isfinite(baseline) & (raw > 0) & (baseline > 0)
    out[ok] = raw[ok] / baseline[ok]
    return out


def activity_baselines(
    volume: np.ndarray,
    n_trades: np.ndarray,
    day_codes: np.ndarray,
    min_obs: int,
) -> Dict[str, np.ndarray]:
    volume = np.asarray(volume, dtype=float)
    n_trades = np.asarray(n_trades, dtype=float)
    avpt = np.full(len(volume), np.nan)
    avpt_ok = np.isfinite(volume) & np.isfinite(n_trades) & (n_trades > 0)
    avpt[avpt_ok] = volume[avpt_ok] / n_trades[avpt_ok]
    v_bar = expanding_median_baseline(volume, day_codes, min_obs, valid_mask=np.isfinite(volume))
    n_bar = expanding_median_baseline(n_trades, day_codes, min_obs, valid_mask=np.isfinite(n_trades))
    a_bar = expanding_median_baseline(avpt, day_codes, min_obs, valid_mask=avpt_ok & np.isfinite(avpt))
    return {
        "avpt": avpt,
        "V_bar": v_bar,
        "N_bar": n_bar,
        "A_bar": a_bar,
        "R_vol": relative_ratio(volume, v_bar),
        "R_n": relative_ratio(n_trades, n_bar),
        "R_avpt": relative_ratio(avpt, a_bar),
    }


def expanding_terciles(
    values: np.ndarray,
    day_codes: np.ndarray,
    min_obs: int,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Prior-only P33/P67, day-refit. Labels: 0=low, 1=mid, 2=high, -1=unavailable."""
    values = np.asarray(values, dtype=float)
    day_codes = np.asarray(day_codes)
    n = len(values)
    lab = np.full(n, -1, dtype=int)
    p33 = np.full(n, np.nan)
    p67 = np.full(n, np.nan)
    hist: List[float] = []
    lo = hi = None
    last_day = None
    for i in range(n):
        d = day_codes[i]
        if d != last_day:
            if len(hist) >= min_obs:
                a = np.asarray(hist, dtype=float)
                lo = float(np.quantile(a, 0.33))
                hi = float(np.quantile(a, 0.67))
            else:
                lo = hi = None
            last_day = d
        if lo is not None:
            p33[i] = lo
            p67[i] = hi
            if np.isfinite(values[i]):
                if values[i] <= lo:
                    lab[i] = 0
                elif values[i] >= hi:
                    lab[i] = 2
                else:
                    lab[i] = 1
        if np.isfinite(values[i]):
            hist.append(float(values[i]))
    return lab, p33, p67


def _ms(iso: str) -> int:
    return int(pd.Timestamp(iso).timestamp() * 1000)


def clip_origins_to_window(
    origin_open_ms: Sequence[int],
    lo_iso: str,
    hi_iso: str,
) -> Dict[str, Any]:
    """Half-open clip: lo <= origin_open < hi. Does not score conditions."""
    origins = np.asarray(origin_open_ms, dtype=np.int64)
    lo = _ms(lo_iso)
    hi = _ms(hi_iso)
    inside = (origins >= lo) & (origins < hi)
    outside = origins[~inside]
    return {
        "lo_ms": lo,
        "hi_ms": hi,
        "n_input": int(len(origins)),
        "n_inside": int(inside.sum()),
        "n_outside": int((~inside).sum()),
        "inside_mask": inside,
        "outside_open_ms": outside.tolist(),
        "lo_inclusive": bool(np.any(origins == lo) and np.any(inside & (origins == lo)))
        if np.any(origins == lo)
        else True,
        "hi_exclusive": (not np.any(inside & (origins == hi))) if np.any(origins == hi) else True,
    }


def day_block_bootstrap_mean_ci(
    values: np.ndarray,
    day_codes: np.ndarray,
    n_boot: int = BOOT_B,
    seed: int = BOOT_SEED,
) -> Dict[str, Any]:
    """Day-block bootstrap of the mean. Block = one UTC calendar day of origins."""
    values = np.asarray(values, dtype=float)
    day_codes = np.asarray(day_codes)
    mask = np.isfinite(values)
    values = values[mask]
    day_codes = day_codes[mask]
    days = pd.unique(day_codes)
    groups = [values[day_codes == d] for d in days]
    point = float(np.mean(values)) if len(values) else float("nan")
    rng = np.random.default_rng(seed)
    stats: List[float] = []
    nd = len(groups)
    for _ in range(int(n_boot)):
        if nd == 0:
            break
        idx = rng.integers(0, nd, size=nd)
        sample = np.concatenate([groups[i] for i in idx]) if nd else np.asarray([])
        stats.append(float(np.mean(sample)) if len(sample) else float("nan"))
    if not stats:
        return {
            "n_boot": int(n_boot),
            "seed": int(seed),
            "n_replicates": 0,
            "point": point,
            "ci90_lo": float("nan"),
            "ci90_hi": float("nan"),
            "replicates": [],
        }
    lo, hi = np.quantile(np.asarray(stats, dtype=float), list(BOOT_CI))
    return {
        "n_boot": int(n_boot),
        "seed": int(seed),
        "n_replicates": len(stats),
        "point": point,
        "ci90_lo": float(lo),
        "ci90_hi": float(hi),
        "ci_quantiles": BOOT_CI,
        "replicates": stats,
        "block": "utc_calendar_day",
    }
