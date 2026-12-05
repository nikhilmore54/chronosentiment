#!/usr/bin/env python3
"""MVC-001 market volatility characterization on BTCUSDT Binance Spot klines.

Descriptive first, then causal-information / simple baselines.
No directional prediction. No ML. No GARCH fit. No Freeze edits.
Rules: .cursor/rules/chronosentiment-core.mdc
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.mvc001.binance_io import gap_mask_from_times  # noqa: E402

LN2 = np.log(2.0)
EWMA_LAMBDA = 0.94
BURNIN_DAYS = 60


def _safe_div(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    out = np.full_like(a, np.nan, dtype=np.float64)
    m = np.isfinite(a) & np.isfinite(b) & (b != 0)
    out[m] = a[m] / b[m]
    return out


def parkison_var(h: np.ndarray, l: np.ndarray) -> np.ndarray:
    return (np.log(_safe_div(h, l)) ** 2) / (4.0 * LN2)


def garman_klass_var(o: np.ndarray, h: np.ndarray, l: np.ndarray, c: np.ndarray) -> np.ndarray:
    # GK classic
    hl = np.log(_safe_div(h, l)) ** 2
    co = np.log(_safe_div(c, o)) ** 2
    return 0.5 * hl - (2.0 * LN2 - 1.0) * co


def prepare_1m(df: pd.DataFrame) -> pd.DataFrame:
    d = df.sort_values("open_time_ms").drop_duplicates("open_time_ms").copy()
    ot = d["open_time_ms"].to_numpy(dtype=np.int64)
    d["gap_after"] = gap_mask_from_times(ot, 60_000)
    c = d["close"].to_numpy(dtype=np.float64)
    # log return; NaN across gaps (preserve gaps — no ffill of price for return)
    lr = np.full(len(d), np.nan, dtype=np.float64)
    prev_ok = ~d["gap_after"].to_numpy()
    # return at i uses close[i-1]→close[i]; invalid if gap_after[i-1]
    valid = np.zeros(len(d), dtype=bool)
    valid[1:] = ~d["gap_after"].to_numpy()[:-1]
    lr[1:] = np.where(valid[1:], np.log(c[1:] / c[:-1]), np.nan)
    # also invalidate if either price non-finite
    bad = ~np.isfinite(c)
    lr[bad] = np.nan
    lr[1:][bad[:-1] | bad[1:]] = np.nan
    d["log_ret"] = lr
    d["rv1"] = lr ** 2
    d["park_var"] = parkison_var(d["high"].to_numpy(float), d["low"].to_numpy(float))
    d["gk_var"] = garman_klass_var(
        d["open"].to_numpy(float),
        d["high"].to_numpy(float),
        d["low"].to_numpy(float),
        d["close"].to_numpy(float),
    )
    d["range_bps"] = (d["high"] - d["low"]) / d["open"] * 1e4
    d["taker_buy_ratio"] = _safe_div(
        d["taker_buy_base"].to_numpy(float), d["volume"].to_numpy(float)
    )
    d["hour"] = d["ts"].dt.hour
    d["dow"] = d["ts"].dt.dayofweek  # Mon=0
    d["is_weekend"] = d["dow"] >= 5
    d["date"] = d["ts"].dt.floor("D")
    return d


def aggregate_horizon(d: pd.DataFrame, n_bars: int, label: str) -> pd.DataFrame:
    """Non-overlapping aggregation of n consecutive 1m bars; drop windows with any gap."""
    n = len(d)
    max_g = n // n_bars
    if max_g == 0:
        return pd.DataFrame()
    sl = slice(0, max_g * n_bars)
    ot = d["open_time_ms"].to_numpy(np.int64)[sl].reshape(max_g, n_bars)
    o = d["open"].to_numpy(float)[sl].reshape(max_g, n_bars)
    h = d["high"].to_numpy(float)[sl].reshape(max_g, n_bars)
    l = d["low"].to_numpy(float)[sl].reshape(max_g, n_bars)
    c = d["close"].to_numpy(float)[sl].reshape(max_g, n_bars)
    vol = d["volume"].to_numpy(float)[sl].reshape(max_g, n_bars)
    ntr = d["n_trades"].to_numpy(np.int64)[sl].reshape(max_g, n_bars)
    tb = d["taker_buy_base"].to_numpy(float)[sl].reshape(max_g, n_bars)
    lr = d["log_ret"].to_numpy(float)[sl].reshape(max_g, n_bars)
    park = d["park_var"].to_numpy(float)[sl].reshape(max_g, n_bars)
    gk = d["gk_var"].to_numpy(float)[sl].reshape(max_g, n_bars)
    gap = d["gap_after"].to_numpy(bool)[sl].reshape(max_g, n_bars)
    hour = d["hour"].to_numpy(np.int64)[sl].reshape(max_g, n_bars)[:, 0]
    dow = d["dow"].to_numpy(np.int64)[sl].reshape(max_g, n_bars)[:, 0]
    is_we = d["is_weekend"].to_numpy(bool)[sl].reshape(max_g, n_bars)[:, 0]
    ts = d["ts"].to_numpy()[sl].reshape(max_g, n_bars)[:, 0]
    date = d["date"].to_numpy()[sl].reshape(max_g, n_bars)[:, 0]

    if n_bars == 1:
        gap_bad = np.zeros(max_g, dtype=bool)
        ret_bad = ~np.isfinite(lr[:, 0])
    else:
        gap_bad = gap[:, :-1].any(axis=1)
        ret_bad = ~np.isfinite(lr).all(axis=1)
    good = ~gap_bad & ~ret_bad

    oo = o[:, 0]
    hh = h.max(axis=1)
    ll = l.min(axis=1)
    cc = c[:, -1]
    rv = np.nansum(lr ** 2, axis=1)
    up = np.nansum(np.where(lr > 0, lr ** 2, 0.0), axis=1)
    dn = np.nansum(np.where(lr < 0, lr ** 2, 0.0), axis=1)
    abs_r = np.abs(lr)
    if n_bars >= 2:
        bpv = (np.pi / 2.0) * np.sum(abs_r[:, 1:] * abs_r[:, :-1], axis=1)
        jump = np.maximum(rv - bpv, 0.0)
    else:
        bpv = np.full(max_g, np.nan)
        jump = np.full(max_g, np.nan)

    out = pd.DataFrame(
        {
            "open_time_ms": ot[:, 0],
            "ts": ts,
            "open": oo,
            "high": hh,
            "low": ll,
            "close": cc,
            "volume": vol.sum(axis=1),
            "n_trades": ntr.sum(axis=1),
            "taker_buy_base": tb.sum(axis=1),
            "rv": rv,
            "rvol": np.sqrt(rv),
            "park": np.nansum(park, axis=1),
            "gk": np.nansum(gk, axis=1),
            "range_bps": np.where(oo > 0, (hh - ll) / oo * 1e4, np.nan),
            "semi_up": np.sqrt(up),
            "semi_dn": np.sqrt(dn),
            "bpv": bpv,
            "jump_var": jump,
            "hour": hour,
            "dow": dow,
            "is_weekend": is_we,
            "date": date,
        }
    )
    out = out.loc[good].reset_index(drop=True)
    out["horizon"] = label
    out["taker_buy_ratio"] = _safe_div(
        out["taker_buy_base"].to_numpy(float), out["volume"].to_numpy(float)
    )
    return out


def dist_summary(x: np.ndarray) -> Dict[str, float]:
    x = x[np.isfinite(x)]
    if len(x) == 0:
        return {"n": 0}
    qs = np.quantile(x, [0.01, 0.05, 0.25, 0.5, 0.75, 0.95, 0.99])
    return {
        "n": int(len(x)),
        "mean": float(np.mean(x)),
        "std": float(np.std(x, ddof=1)) if len(x) > 1 else 0.0,
        "p01": float(qs[0]),
        "p05": float(qs[1]),
        "p25": float(qs[2]),
        "p50": float(qs[3]),
        "p75": float(qs[4]),
        "p95": float(qs[5]),
        "p99": float(qs[6]),
    }


def acf(x: np.ndarray, nlags: int) -> List[float]:
    x = x[np.isfinite(x)]
    x = x - np.mean(x)
    if len(x) < nlags + 5:
        return [float("nan")] * (nlags + 1)
    var = np.dot(x, x)
    out = []
    for lag in range(nlags + 1):
        if lag == 0:
            out.append(1.0)
        else:
            out.append(float(np.dot(x[lag:], x[:-lag]) / var))
    return out


def half_life_from_acf(acf_vals: List[float]) -> Optional[float]:
    # first lag where acf <= 0.5
    for i, a in enumerate(acf_vals):
        if i == 0:
            continue
        if not np.isfinite(a):
            continue
        if a <= 0.5:
            # linear interp between i-1 and i
            a0 = acf_vals[i - 1]
            if a0 == a:
                return float(i)
            return float(i - 1 + (0.5 - a0) / (a - a0))
    return None


def ar1_half_life(x: np.ndarray) -> Optional[float]:
    x = x[np.isfinite(x)]
    if len(x) < 50:
        return None
    y = x[1:]
    z = x[:-1]
    # demean
    y = y - y.mean()
    z = z - z.mean()
    dens = np.dot(z, z)
    if dens <= 0:
        return None
    phi = float(np.dot(z, y) / dens)
    if phi <= 0 or phi >= 1:
        return None
    return float(np.log(0.5) / np.log(phi))


def causal_rolling_quantile_states(rvol: np.ndarray, window: int = 30 * 24 * 4) -> Dict[str, np.ndarray]:
    """Causal terciles / expansion / contraction / shock on a vol series (e.g. 15m rvol).

    window default ≈ 30d of 15m bars. Quantiles use prior window only (shifted).
    """
    s = pd.Series(rvol, dtype=np.float64)
    # rolling on past values: shift(1) so bar i uses i-window…i-1
    roll = s.shift(1).rolling(window, min_periods=max(50, window // 2))
    p20 = roll.quantile(0.20).to_numpy()
    p33 = roll.quantile(0.33).to_numpy()
    p67 = roll.quantile(0.67).to_numpy()
    p80 = roll.quantile(0.80).to_numpy()
    p99 = roll.quantile(0.99).to_numpy()
    n = len(rvol)
    regime = np.full(n, -1, dtype=np.int8)
    v = rvol
    ok = np.isfinite(v) & np.isfinite(p33) & np.isfinite(p67)
    regime[ok & (v <= p33)] = 0
    regime[ok & (v >= p67)] = 2
    regime[ok & (v > p33) & (v < p67)] = 1
    shock = ok & np.isfinite(p99) & (v >= p99)
    expansion = np.zeros(n, dtype=bool)
    contraction = np.zeros(n, dtype=bool)
    # cross and persist ≥2 bars
    for i in range(1, n - 1):
        if not (np.isfinite(p80[i]) and np.isfinite(v[i]) and np.isfinite(v[i - 1]) and np.isfinite(v[i + 1])):
            continue
        if v[i - 1] < p80[i] and v[i] >= p80[i] and v[i + 1] >= p80[i]:
            expansion[i] = True
        if np.isfinite(p20[i]) and v[i - 1] > p20[i] and v[i] <= p20[i] and v[i + 1] <= p20[i]:
            contraction[i] = True
    return {
        "regime": regime,
        "expansion": expansion,
        "contraction": contraction,
        "shock": shock,
        "p20": p20,
        "p33": p33,
        "p67": p67,
        "p80": p80,
        "p99": p99,
    }


def ewma_var(squared: np.ndarray, lam: float = EWMA_LAMBDA) -> np.ndarray:
    """Causal EWMA of squared returns; non-finite inputs carry forward prior state."""
    x = np.asarray(squared, dtype=np.float64)
    out = np.empty_like(x)
    prev = np.nan
    started = False
    # tight loop in numpy iteration is still needed for causal state; use numba-free C-ish via pandas ewm on filled
    filled = np.where(np.isfinite(x), x, np.nan)
    # pandas ewm adjust=False is recursive; NaNs break it — forward-fill inputs for state only then restore
    s = pd.Series(filled)
    # seed: first finite
    first = s.first_valid_index()
    if first is None:
        return np.full_like(x, np.nan)
    # replace leading NaN with first value for ewm init, then compute
    s2 = s.copy()
    s2.iloc[: first + 1] = s2.iloc[first]
    s2 = s2.ffill()
    e = np.array(s2.ewm(alpha=1.0 - lam, adjust=False).mean().to_numpy(), dtype=np.float64, copy=True)
    # before first observation → NaN
    if first > 0:
        e[:first] = np.nan
    return e


def qlike(y: np.ndarray, f: np.ndarray) -> float:
    """QLIKE on variance level; y,f > 0."""
    m = np.isfinite(y) & np.isfinite(f) & (y > 0) & (f > 0)
    if m.sum() == 0:
        return float("nan")
    yy = y[m]
    ff = f[m]
    return float(np.mean(np.log(ff) + yy / ff))


def spearman(a: np.ndarray, b: np.ndarray) -> float:
    m = np.isfinite(a) & np.isfinite(b)
    if m.sum() < 30:
        return float("nan")
    ra = pd.Series(a[m]).rank().to_numpy()
    rb = pd.Series(b[m]).rank().to_numpy()
    return float(np.corrcoef(ra, rb)[0, 1])


def block_bootstrap_mean_ci(x: np.ndarray, block: int, n_boot: int = 500, seed: int = 42) -> Dict[str, float]:
    x = x[np.isfinite(x)]
    if len(x) < block * 2:
        return {"mean": float(np.mean(x)) if len(x) else float("nan"), "ci95_lo": float("nan"), "ci95_hi": float("nan")}
    rng = np.random.default_rng(seed)
    n = len(x)
    n_blocks = int(np.ceil(n / block))
    means = []
    for _ in range(n_boot):
        starts = rng.integers(0, n - block + 1, size=n_blocks)
        samp = np.concatenate([x[s : s + block] for s in starts])[:n]
        means.append(float(np.mean(samp)))
    return {
        "mean": float(np.mean(x)),
        "ci95_lo": float(np.percentile(means, 2.5)),
        "ci95_hi": float(np.percentile(means, 97.5)),
        "block": block,
        "n_boot": n_boot,
    }


def lead_lag_corr(x: np.ndarray, y: np.ndarray, max_lag: int) -> Dict[str, float]:
    """corr(x_{t-k}, y_t) for k=-max..+max; positive k => x leads y."""
    out = {}
    for k in range(-max_lag, max_lag + 1):
        if k < 0:
            a, b = x[-k:], y[:k]
        elif k > 0:
            a, b = x[:-k], y[k:]
        else:
            a, b = x, y
        m = np.isfinite(a) & np.isfinite(b)
        if m.sum() < 100:
            out[str(k)] = float("nan")
        else:
            out[str(k)] = float(np.corrcoef(a[m], b[m])[0, 1])
    return out


def _causal_hour_seasonal(y: np.ndarray, hours: np.ndarray, min_obs: int = 5) -> np.ndarray:
    """Expanding mean of y by UTC hour using only prior observations."""
    n = len(y)
    seasonal = np.full(n, np.nan)
    hour_sum = np.zeros(24)
    hour_cnt = np.zeros(24)
    for i in range(n):
        h = int(hours[i])
        if hour_cnt[h] >= min_obs:
            seasonal[i] = hour_sum[h] / hour_cnt[h]
        if np.isfinite(y[i]):
            hour_sum[h] += y[i]
            hour_cnt[h] += 1
    return seasonal


def _pi50_cover_expanding(y: np.ndarray, f: np.ndarray, burn: int) -> float:
    """Causal 50% PI cover using expanding median absolute residual (vectorized)."""
    abs_e = np.abs(y - f)
    m = np.isfinite(abs_e)
    # expanding median via pandas (causal: shift so band at i uses residuals < i)
    band = pd.Series(np.where(m, abs_e, np.nan)).expanding(min_periods=50).median().shift(1).to_numpy()
    idx = np.arange(len(y))
    use = (idx >= burn) & m & np.isfinite(band)
    if use.sum() == 0:
        return float("nan")
    return float(np.mean(abs_e[use] <= band[use]))


def walk_forward_eval(horizons: Dict[str, pd.DataFrame], d1m: pd.DataFrame) -> Dict[str, Any]:
    """Simple baselines for next-horizon rvol; chronological; non-overlapping primary.

    Full baseline suite on 5m/15m/1h. 1m gets persist+EWMA only (disk/CPU).
    """
    rv1 = d1m["rv1"].to_numpy(float)
    ewma_v = ewma_var(rv1, EWMA_LAMBDA)
    d1m = d1m.copy()
    d1m["ewma_var"] = ewma_v
    d1m["roll15"] = d1m["rv1"].rolling(15, min_periods=10).sum()
    d1m["roll60"] = d1m["rv1"].rolling(60, min_periods=40).sum()
    d1m["roll240"] = d1m["rv1"].rolling(240, min_periods=160).sum()
    m1 = (
        d1m[["open_time_ms", "ewma_var", "roll15", "roll60", "roll240"]]
        .rename(columns={"open_time_ms": "end_ms"})
        .sort_values("end_ms")
    )

    results: Dict[str, Any] = {
        "lambda": EWMA_LAMBDA,
        "note": "1m: persist+EWMA only; 5m/15m/1h: full baselines including HAR-lite (daily refit)",
        "horizons": {},
    }
    for hname, bars in [("1m", 1), ("5m", 5), ("15m", 15), ("1h", 60)]:
        print(f"  walk-forward {hname}…", flush=True)
        hdf = horizons[hname]
        n = len(hdf)
        y = hdf["rvol"].to_numpy(float)
        y_var = hdf["rv"].to_numpy(float)
        y_range = hdf["range_bps"].to_numpy(float)
        ot = hdf["open_time_ms"].to_numpy(np.int64)
        end_ms = ot + bars * 60_000 - 60_000
        merged = pd.merge_asof(
            pd.DataFrame({"end_ms": end_ms}).sort_values("end_ms"),
            m1,
            on="end_ms",
            direction="backward",
        )
        ewma_h = np.sqrt(np.maximum(merged["ewma_var"].to_numpy(float) * bars, 0))
        roll_col = {1: "roll15", 5: "roll15", 15: "roll15", 60: "roll60"}[bars]
        roll_bars = {"roll15": 15, "roll60": 60}[roll_col]
        roll_h = np.sqrt(np.maximum(merged[roll_col].to_numpy(float) * (bars / roll_bars), 0))
        seasonal = _causal_hour_seasonal(y, hdf["hour"].to_numpy(int))
        bars_per_day = {1: 1440, 5: 288, 15: 96, 60: 24}[bars]
        burn = BURNIN_DAYS * bars_per_day
        preds: Dict[str, np.ndarray] = {
            "persist": y.copy(),  # last realized → next
            "rolling": roll_h,
            "ewma": ewma_h,
            "seasonal": seasonal,
            "ewma_seasonal": np.where(
                np.isfinite(ewma_h) & np.isfinite(seasonal), 0.5 * ewma_h + 0.5 * seasonal, np.nan
            ),
        }

        # HAR-lite only on coarser horizons
        if hname != "1m":
            har_pred = np.full(n, np.nan)
            eps = 1e-12
            persist_lag = np.roll(y, 1)
            persist_lag[0] = np.nan
            day_rv = pd.Series(y).rolling(bars_per_day, min_periods=max(5, bars_per_day // 2)).mean().to_numpy()
            day_codes = pd.to_datetime(hdf["date"], utc=True).dt.tz_convert("UTC").dt.normalize()
            day_codes = day_codes.astype("int64").to_numpy()
            unique_days = pd.unique(day_codes)
            # precompute first/last index per day
            day_first: Dict[Any, int] = {}
            day_last: Dict[Any, int] = {}
            for i, d in enumerate(day_codes):
                if d not in day_first:
                    day_first[d] = i
                day_last[d] = i
            for day in unique_days:
                end_prev = day_first[day]
                if end_prev < burn + 100:
                    continue
                idx = np.arange(burn, end_prev)
                if len(idx) > 15000:
                    idx = idx[-15000:]
                if len(idx) < 100:
                    continue
                yy = np.log(y[idx] + eps)
                X = np.column_stack(
                    [
                        np.ones(len(idx)),
                        np.log(persist_lag[idx] + eps),
                        np.log(day_rv[idx] + eps),
                        np.log(np.where(np.isfinite(seasonal[idx]), seasonal[idx], np.nan) + eps),
                    ]
                )
                mfit = np.all(np.isfinite(X), axis=1) & np.isfinite(yy)
                if mfit.sum() < 100:
                    continue
                try:
                    beta, *_ = np.linalg.lstsq(X[mfit], yy[mfit], rcond=None)
                except np.linalg.LinAlgError:
                    continue
                day_idx = np.arange(day_first[day], day_last[day] + 1)
                Xd = np.column_stack(
                    [
                        np.ones(len(day_idx)),
                        np.log(persist_lag[day_idx] + eps),
                        np.log(day_rv[day_idx] + eps),
                        np.log(np.where(np.isfinite(seasonal[day_idx]), seasonal[day_idx], np.nan) + eps),
                    ]
                )
                ok = np.all(np.isfinite(Xd), axis=1)
                har_pred[day_idx[ok]] = np.exp(Xd[ok] @ beta)
            preds["har_lite"] = har_pred

        y_next = np.roll(y, -1)
        y_next[-1] = np.nan
        yvar_next = np.roll(y_var, -1)
        yvar_next[-1] = np.nan
        yrange_next = np.roll(y_range, -1)
        yrange_next[-1] = np.nan

        regime = causal_rolling_quantile_states(
            y, window=max(100, 30 * bars_per_day)
        )["regime"]

        h_res: Dict[str, Any] = {"n": n, "burnin_bars": burn, "baselines": {}}
        for bname, f_use in preds.items():
            m = (np.arange(n) >= burn) & np.isfinite(y_next) & np.isfinite(f_use)
            yt = y_next[m]
            ft = f_use[m]
            rmse = float(np.sqrt(np.mean((yt - ft) ** 2))) if m.sum() else float("nan")
            mae = float(np.mean(np.abs(yt - ft))) if m.sum() else float("nan")
            ql = qlike(yvar_next[m], ft ** 2)
            sp = spearman(ft, yt)
            cover_rate = _pi50_cover_expanding(y_next, f_use, burn)
            se = (yt - ft) ** 2
            boot = block_bootstrap_mean_ci(se, block=max(24, bars_per_day), n_boot=300)
            by_reg: Dict[str, Any] = {}
            for rcode, rname in [(0, "quiet"), (1, "normal"), (2, "active")]:
                idx = np.where(m & (regime == rcode))[0]
                if len(idx) < 30:
                    by_reg[rname] = {"n": int(len(idx))}
                    continue
                by_reg[rname] = {
                    "n": int(len(idx)),
                    "rmse": float(np.sqrt(np.mean((y_next[idx] - f_use[idx]) ** 2))),
                    "spearman": spearman(f_use[idx], y_next[idx]),
                    "qlike": qlike(yvar_next[idx], f_use[idx] ** 2),
                }
            h_res["baselines"][bname] = {
                "n": int(m.sum()),
                "rmse_rvol": rmse,
                "mae_rvol": mae,
                "qlike": ql,
                "spearman_rvol": sp,
                "spearman_range_bps": spearman(f_use[m], yrange_next[m]),
                "pi50_cover_expanding": cover_rate,
                "mse_block_bootstrap": boot,
                "by_regime": by_reg,
            }
        mid = n // 2
        for bname in preds:
            fu = preds[bname]
            parts = {}
            for pname, sl in [("first_half", slice(burn, mid)), ("second_half", slice(mid, n - 1))]:
                idx = np.arange(sl.start, sl.stop)
                idx = idx[np.isfinite(y_next[idx]) & np.isfinite(fu[idx])]
                parts[pname] = {
                    "n": int(len(idx)),
                    "spearman_rvol": spearman(fu[idx], y_next[idx]) if len(idx) else float("nan"),
                    "qlike": qlike(yvar_next[idx], fu[idx] ** 2) if len(idx) else float("nan"),
                }
            h_res["baselines"][bname]["subperiods"] = parts
        results["horizons"][hname] = h_res
    return results


def event_stats(mask: np.ndarray, rvol: np.ndarray, volume: np.ndarray, hour: np.ndarray) -> Dict[str, Any]:
    idx = np.where(mask)[0]
    if len(idx) == 0:
        return {"n": 0}
    # duration of True runs
    durs = []
    i = 0
    n = len(mask)
    while i < n:
        if mask[i]:
            j = i
            while j < n and mask[j]:
                j += 1
            durs.append(j - i)
            i = j
        else:
            i += 1
    # what precedes: mean rvol / volume over prior 4 bars
    prev_r = []
    prev_v = []
    prev_h = []
    for k in idx:
        if k >= 4:
            prev_r.append(float(np.nanmean(rvol[k - 4 : k])))
            prev_v.append(float(np.nanmean(volume[k - 4 : k])))
            prev_h.append(int(hour[k]))
    return {
        "n_events": int(len(idx)),
        "n_runs": int(len(durs)),
        "duration_mean": float(np.mean(durs)) if durs else float("nan"),
        "duration_p50": float(np.median(durs)) if durs else float("nan"),
        "prior_4bar_rvol_mean": float(np.mean(prev_r)) if prev_r else float("nan"),
        "prior_4bar_volume_mean": float(np.mean(prev_v)) if prev_v else float("nan"),
        "hour_mode": int(pd.Series(prev_h).mode().iloc[0]) if prev_h else None,
        "hour_hist": {str(h): int(c) for h, c in pd.Series(prev_h).value_counts().head(8).items()} if prev_h else {},
    }


def make_charts(out_dir: Path, horizons: Dict[str, pd.DataFrame], acf15: List[float], hour_profile: pd.Series) -> List[str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    # 1) dist of 15m rvol
    fig, ax = plt.subplots(figsize=(7, 4))
    x = horizons["15m"]["rvol"].to_numpy(float)
    x = x[np.isfinite(x)]
    ax.hist(x, bins=80, color="#2f4f4f", alpha=0.85)
    ax.set_title("BTCUSDT 15m realized volatility distribution")
    ax.set_xlabel("rvol (log-return units)")
    ax.set_ylabel("count")
    p = out_dir / "rvol_15m_hist.png"
    fig.tight_layout()
    fig.savefig(p, dpi=120)
    plt.close(fig)
    paths.append(str(p))

    # 2) ACF
    fig, ax = plt.subplots(figsize=(7, 4))
    ax.bar(range(len(acf15)), acf15, color="#34568B")
    ax.axhline(0.5, color="#c44", ls="--", lw=1, label="0.5")
    ax.set_title("ACF of 15m realized volatility")
    ax.set_xlabel("lag (15m bars)")
    ax.set_ylabel("acf")
    ax.legend()
    p = out_dir / "acf_15m_rvol.png"
    fig.tight_layout()
    fig.savefig(p, dpi=120)
    plt.close(fig)
    paths.append(str(p))

    # 3) hour profile
    fig, ax = plt.subplots(figsize=(7, 4))
    hour_profile.plot(kind="bar", ax=ax, color="#6B4226")
    ax.set_title("Mean 15m rvol by UTC hour (descriptive)")
    ax.set_xlabel("UTC hour")
    ax.set_ylabel("mean rvol")
    p = out_dir / "intraday_hour_rvol.png"
    fig.tight_layout()
    fig.savefig(p, dpi=120)
    plt.close(fig)
    paths.append(str(p))

    # 4) scaling
    fig, ax = plt.subplots(figsize=(7, 4))
    means = []
    hs = []
    for name, minutes in [("1m", 1), ("5m", 5), ("15m", 15), ("1h", 60), ("1d", 1440)]:
        if name not in horizons:
            continue
        m = float(np.nanmean(horizons[name]["rvol"]))
        means.append(m)
        hs.append(minutes)
    ax.plot(hs, means, "o-", color="#1b4332")
    # sqrt scaling ref from 1m
    if means:
        ref = means[0] * np.sqrt(np.array(hs) / hs[0])
        ax.plot(hs, ref, "--", color="#888", label="√Δt from 1m mean")
    ax.set_xscale("log")
    ax.set_title("Mean realized vol vs horizon (scaling)")
    ax.set_xlabel("horizon minutes")
    ax.set_ylabel("mean rvol")
    ax.legend()
    p = out_dir / "vol_scaling.png"
    fig.tight_layout()
    fig.savefig(p, dpi=120)
    plt.close(fig)
    paths.append(str(p))
    return paths


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data-dir", default="/tmp/mvc001_binance_data")
    ap.add_argument("--start-ym", default="2024-11")
    ap.add_argument("--end-ym", default="2026-10")
    ap.add_argument("--symbol", default="BTCUSDT")
    ap.add_argument("--out-dir", default=str(ROOT / "research/mvc001/results"))
    ap.add_argument("--chart-dir", default=str(ROOT / "research/mvc001/charts"))
    args = ap.parse_args()

    data_dir = Path(args.data_dir)
    out_dir = Path(args.out_dir)
    chart_dir = Path(args.chart_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    p1m = data_dir / "parquet" / f"{args.symbol}_1m_{args.start_ym}_{args.end_ym}.parquet"
    p1d = data_dir / "parquet" / f"{args.symbol}_1d_{args.start_ym}_{args.end_ym}.parquet"
    print(f"Loading {p1m}", flush=True)
    d1m = prepare_1m(pd.read_parquet(p1m))
    d1d_raw = pd.read_parquet(p1d).sort_values("open_time_ms")
    # daily from native 1d
    d1d = d1d_raw.copy()
    c = d1d["close"].to_numpy(float)
    lr = np.full(len(d1d), np.nan)
    lr[1:] = np.log(c[1:] / c[:-1])
    d1d["log_ret"] = lr
    d1d["rv"] = lr ** 2
    d1d["rvol"] = np.sqrt(d1d["rv"])
    d1d["park"] = parkison_var(d1d["high"].to_numpy(float), d1d["low"].to_numpy(float))
    d1d["gk"] = garman_klass_var(
        d1d["open"].to_numpy(float),
        d1d["high"].to_numpy(float),
        d1d["low"].to_numpy(float),
        d1d["close"].to_numpy(float),
    )
    d1d["range_bps"] = (d1d["high"] - d1d["low"]) / d1d["open"] * 1e4
    d1d["semi_up"] = np.where(lr > 0, np.abs(lr), 0.0)
    d1d["semi_dn"] = np.where(lr < 0, np.abs(lr), 0.0)
    d1d["horizon"] = "1d"
    d1d["volume"] = d1d["volume"].astype(float)
    d1d["n_trades"] = d1d["n_trades"].astype(int)
    d1d["taker_buy_ratio"] = _safe_div(d1d["taker_buy_base"].to_numpy(float), d1d["volume"].to_numpy(float))
    d1d["hour"] = 0
    d1d["dow"] = pd.to_datetime(d1d["ts"], utc=True).dt.dayofweek
    d1d["is_weekend"] = d1d["dow"] >= 5
    d1d["bpv"] = np.nan
    d1d["jump_var"] = np.nan

    print("Aggregating horizons…", flush=True)
    horizons: Dict[str, pd.DataFrame] = {
        "1m": aggregate_horizon(d1m, 1, "1m"),
        "5m": aggregate_horizon(d1m, 5, "5m"),
        "15m": aggregate_horizon(d1m, 15, "15m"),
        "1h": aggregate_horizon(d1m, 60, "1h"),
        "1d": d1d.rename(columns={"ts": "ts"}).assign(
            semi_up=np.sqrt(np.where(lr > 0, lr ** 2, 0.0)),
            semi_dn=np.sqrt(np.where(lr < 0, lr ** 2, 0.0)),
        ),
    }
    # fix 1d columns for consistency
    horizons["1d"] = horizons["1d"][
        [
            c
            for c in [
                "open_time_ms",
                "ts",
                "open",
                "high",
                "low",
                "close",
                "volume",
                "n_trades",
                "taker_buy_base",
                "rv",
                "rvol",
                "park",
                "gk",
                "range_bps",
                "semi_up",
                "semi_dn",
                "bpv",
                "jump_var",
                "hour",
                "dow",
                "is_weekend",
                "horizon",
                "taker_buy_ratio",
            ]
            if c in horizons["1d"].columns
        ]
    ].copy()

    report: Dict[str, Any] = {
        "window": {
            "start_ym": args.start_ym,
            "end_ym": args.end_ym,
            "symbol": args.symbol,
            "n_1m": int(len(d1m)),
            "n_1d": int(len(d1d)),
            "ts_min": str(d1m["ts"].iloc[0]),
            "ts_max": str(d1m["ts"].iloc[-1]),
            "n_gap_steps_1m": int(d1m["gap_after"].sum()),
        },
        "area1_distributions_scaling": {},
        "area2_clustering": {},
        "area3_expansion_contraction_shock": {},
        "area4_asymmetry_jumps": {},
        "area5_calendar": {},
        "area6_volume_leadlag": {},
        "area7_regimes": {},
        "area8_causal_information": {},
    }

    # Area 1
    for name, hdf in horizons.items():
        report["area1_distributions_scaling"][name] = {
            "rvol": dist_summary(hdf["rvol"].to_numpy(float)),
            "park_sqrt": dist_summary(np.sqrt(np.maximum(hdf["park"].to_numpy(float), 0))),
            "gk_sqrt": dist_summary(np.sqrt(np.maximum(hdf["gk"].to_numpy(float), 0))),
            "range_bps": dist_summary(hdf["range_bps"].to_numpy(float)),
            "corr_rvol_park": spearman(hdf["rvol"].to_numpy(float), np.sqrt(np.maximum(hdf["park"].to_numpy(float), 0))),
            "corr_rvol_gk": spearman(hdf["rvol"].to_numpy(float), np.sqrt(np.maximum(hdf["gk"].to_numpy(float), 0))),
        }
    # scaling ratios mean_rvol / sqrt(minutes)
    scale = {}
    for name, minutes in [("1m", 1), ("5m", 5), ("15m", 15), ("1h", 60), ("1d", 1440)]:
        m = float(np.nanmean(horizons[name]["rvol"]))
        scale[name] = {"mean_rvol": m, "mean_rvol_per_sqrt_min": m / np.sqrt(minutes)}
    report["area1_distributions_scaling"]["scaling"] = scale

    # Area 2 — use 15m rvol
    r15 = horizons["15m"]["rvol"].to_numpy(float)
    acf15 = acf(r15, 96)  # ~1 day of 15m lags
    hl_acf = half_life_from_acf(acf15)
    hl_ar = ar1_half_life(r15)
    report["area2_clustering"] = {
        "series": "15m_rvol",
        "acf_lags_selected": {str(i): acf15[i] for i in [1, 2, 4, 8, 16, 32, 48, 96] if i < len(acf15)},
        "half_life_acf_cross_0.5_bars": hl_acf,
        "half_life_acf_hours": float(hl_acf * 0.25) if hl_acf is not None else None,
        "half_life_ar1_bars": hl_ar,
        "half_life_ar1_hours": float(hl_ar * 0.25) if hl_ar is not None else None,
        "acf_1h": {k: acf(horizons["1h"]["rvol"].to_numpy(float), 48)[i] for i, k in [(1, "1"), (4, "4"), (24, "24")]},
        "acf_1d_lag1": acf(horizons["1d"]["rvol"].to_numpy(float), 10)[1],
    }

    # Area 3
    states = causal_rolling_quantile_states(r15, window=30 * 96)
    vol15 = horizons["15m"]["volume"].to_numpy(float)
    hour15 = horizons["15m"]["hour"].to_numpy(int)
    report["area3_expansion_contraction_shock"] = {
        "definitions": {
            "window": "prior 30d of 15m bars (causal quantiles)",
            "quiet_normal_active": "≤P33 / mid / ≥P67",
            "expansion": "cross above trailing P80 and hold ≥2 bars",
            "contraction": "cross below trailing P20 and hold ≥2 bars",
            "shock": "rvol ≥ trailing P99",
        },
        "expansion": event_stats(states["expansion"], r15, vol15, hour15),
        "contraction": event_stats(states["contraction"], r15, vol15, hour15),
        "shock": event_stats(states["shock"], r15, vol15, hour15),
        "regime_counts": {
            "burnin_or_na": int(np.sum(states["regime"] < 0)),
            "quiet": int(np.sum(states["regime"] == 0)),
            "normal": int(np.sum(states["regime"] == 1)),
            "active": int(np.sum(states["regime"] == 2)),
        },
    }

    # Area 4
    for name in ("5m", "15m", "1h"):
        hdf = horizons[name]
        su = hdf["semi_up"].to_numpy(float)
        sd = hdf["semi_dn"].to_numpy(float)
        jv = hdf["jump_var"].to_numpy(float)
        rv = hdf["rv"].to_numpy(float)
        jump_share = _safe_div(jv, rv)
        report["area4_asymmetry_jumps"][name] = {
            "mean_semi_up": float(np.nanmean(su)),
            "mean_semi_dn": float(np.nanmean(sd)),
            "semi_dn_over_up": float(np.nanmean(sd) / np.nanmean(su)) if np.nanmean(su) > 0 else None,
            "mean_jump_share_of_rv": float(np.nanmean(jump_share)),
            "p_jump_share_gt_0.3": float(np.nanmean(jump_share > 0.3)),
            "p_jump_share_gt_0.5": float(np.nanmean(jump_share > 0.5)),
            "jump_share_dist": dist_summary(jump_share),
        }

    # Area 5
    h15 = horizons["15m"]
    hour_profile = h15.groupby("hour")["rvol"].mean()
    dow_profile = h15.groupby("dow")["rvol"].mean()
    we = h15.groupby("is_weekend")["rvol"].mean()
    # day-to-day: corr of daily rvol lag1
    report["area5_calendar"] = {
        "mean_rvol_by_utc_hour": {str(int(k)): float(v) for k, v in hour_profile.items()},
        "mean_rvol_by_dow": {str(int(k)): float(v) for k, v in dow_profile.items()},
        "weekend_vs_weekday_mean_rvol": {
            "weekend": float(we.get(True, np.nan)),
            "weekday": float(we.get(False, np.nan)),
            "ratio_we_wd": float(we.get(True, np.nan) / we.get(False, np.nan))
            if we.get(False, np.nan) not in (0, np.nan)
            else None,
        },
        "daily_rvol_lag1_acf": float(acf(horizons["1d"]["rvol"].to_numpy(float), 5)[1]),
        "daily_rvol_lag5_acf": float(acf(horizons["1d"]["rvol"].to_numpy(float), 5)[5]),
    }

    # Area 6 lead/lag volume vs next rvol on 15m
    v = h15["volume"].to_numpy(float)
    nt = h15["n_trades"].to_numpy(float)
    tbr = h15["taker_buy_ratio"].to_numpy(float)
    # contemporaneous
    report["area6_volume_leadlag"] = {
        "note": "Liquidity proxies from klines only; not exact liquidity / no BBO.",
        "contemporaneous_spearman": {
            "volume_vs_rvol": spearman(v, r15),
            "n_trades_vs_rvol": spearman(nt, r15),
            "taker_buy_ratio_vs_rvol": spearman(tbr, r15),
        },
        "lead_lag_corr_volume_vs_rvol": lead_lag_corr(v, r15, max_lag=8),
        "lead_lag_corr_n_trades_vs_rvol": lead_lag_corr(nt, r15, max_lag=8),
        "interpretation_rule": "Positive lag k in corr(x_{t-k}, y_t) means x leads y by k bars.",
    }

    # Area 7 regimes summary
    reg = states["regime"]
    reg_summary = {}
    for code, name in [(0, "quiet"), (1, "normal"), (2, "active")]:
        m = reg == code
        reg_summary[name] = {
            "n": int(m.sum()),
            "mean_rvol": float(np.nanmean(r15[m])) if m.any() else None,
            "mean_volume": float(np.nanmean(v[m])) if m.any() else None,
            "mean_n_trades": float(np.nanmean(nt[m])) if m.any() else None,
            "mean_range_bps": float(np.nanmean(h15["range_bps"].to_numpy(float)[m])) if m.any() else None,
            "mean_jump_share": float(np.nanmean(_safe_div(h15["jump_var"].to_numpy(float), h15["rv"].to_numpy(float))[m]))
            if m.any()
            else None,
        }
    report["area7_regimes"] = {
        "definition": "Causal trailing-30d terciles of 15m rvol",
        "summary": reg_summary,
        "transition_matrix_counts": {},
    }
    # transitions
    trans = np.zeros((3, 3), dtype=int)
    for i in range(1, len(reg)):
        a, b = int(reg[i - 1]), int(reg[i])
        if a >= 0 and b >= 0:
            trans[a, b] += 1
    report["area7_regimes"]["transition_matrix_counts"] = {
        "quiet": {"quiet": int(trans[0, 0]), "normal": int(trans[0, 1]), "active": int(trans[0, 2])},
        "normal": {"quiet": int(trans[1, 0]), "normal": int(trans[1, 1]), "active": int(trans[1, 2])},
        "active": {"quiet": int(trans[2, 0]), "normal": int(trans[2, 1]), "active": int(trans[2, 2])},
    }

    # Area 8
    print("Walk-forward causal baselines…", flush=True)
    report["area8_causal_information"] = walk_forward_eval(horizons, d1m)
    report["area8_causal_information"]["overlap_handling"] = {
        "primary": "non-overlapping horizon bars (stride=horizon)",
        "secondary_uncertainty": "block bootstrap on MSE with block≈1 trading-day of bars",
    }

    # Charts
    print("Charts…", flush=True)
    chart_paths = make_charts(chart_dir, horizons, acf15, hour_profile)
    report["charts"] = chart_paths

    # Compact CSVs
    dist_rows = []
    for name, block in report["area1_distributions_scaling"].items():
        if name == "scaling":
            continue
        row = {"horizon": name}
        row.update({f"rvol_{k}": v for k, v in block["rvol"].items()})
        dist_rows.append(row)
    pd.DataFrame(dist_rows).to_csv(out_dir / "vol_distributions.csv", index=False)

    # baseline score table
    score_rows = []
    for hname, hblock in report["area8_causal_information"]["horizons"].items():
        for bname, b in hblock["baselines"].items():
            score_rows.append(
                {
                    "horizon": hname,
                    "baseline": bname,
                    "n": b.get("n"),
                    "rmse_rvol": b.get("rmse_rvol"),
                    "qlike": b.get("qlike"),
                    "spearman_rvol": b.get("spearman_rvol"),
                    "spearman_range_bps": b.get("spearman_range_bps"),
                    "pi50_cover": b.get("pi50_cover_expanding"),
                }
            )
    pd.DataFrame(score_rows).to_csv(out_dir / "baseline_scores.csv", index=False)

    # Save full JSON (may be large but compact enough)
    out_json = out_dir / "characterization_report.json"
    out_json.write_text(json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8")
    print(f"Wrote {out_json}", flush=True)
    print(f"Charts: {chart_paths}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
