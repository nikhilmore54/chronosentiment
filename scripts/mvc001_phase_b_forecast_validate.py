#!/usr/bin/env python3
"""MVC-001 Phase B — volatility / range magnitude forecast validation.

Frozen baselines: EWMA λ=0.94 (primary), causal hour seasonality, persistence.
Exploratory vs confirmatory windows per predeclaration (committed first).
No direction. No GARCH/HAR/ML. Rules: .cursor/rules/chronosentiment-core.mdc
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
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

from research.mvc001.binance_io import (  # noqa: E402
    daily_urls,
    gap_mask_from_times,
    load_klines_zip,
    month_range,
    monthly_urls,
    verify_checksum,
)

EWMA_LAMBDAS = (0.90, 0.94, 0.97)
PRIMARY_LAMBDA = 0.94
BURNIN_DAYS = 60
STEP_1M = 60_000


def _fetch(url: str, dest: Path, timeout: int = 120) -> Dict[str, Any]:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 0:
        return {"ok": True, "cached": True, "bytes": dest.stat().st_size}
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "ChronoSentiment-MVC001-B/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read()
        dest.write_bytes(data)
        return {"ok": True, "cached": False, "bytes": len(data)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e), "url": url}


def download_monthly(symbol: str, interval: str, start_ym: str, end_ym: str, data_dir: Path) -> Dict[str, Any]:
    out: Dict[str, Any] = {"ok": True, "months": {}, "checksum_failures": [], "missing": []}
    frames = []
    for ym in month_range(start_ym, end_ym):
        zurl, curl = monthly_urls(symbol, interval, ym)
        zpath = data_dir / "monthly" / interval / f"{symbol}-{interval}-{ym}.zip"
        cpath = Path(str(zpath) + ".CHECKSUM")
        zr, cr = _fetch(zurl, zpath), _fetch(curl, cpath)
        if not zr.get("ok") or not cr.get("ok"):
            out["missing"].append(ym)
            out["ok"] = False
            continue
        v = verify_checksum(zpath)
        if not v["ok"]:
            out["checksum_failures"].append(str(zpath))
            out["ok"] = False
            continue
        df, integ = load_klines_zip(zpath, expected_step_ms=STEP_1M if interval == "1m" else 86_400_000)
        out["months"][ym] = {"checksum_ok": True, "integrity": integ, "raw_ts_unit": integ["raw_ts_unit"]}
        frames.append(df)
        print(f"OK monthly {interval} {ym} n={integ['n_rows']} unit={integ['raw_ts_unit']}", flush=True)
    if frames:
        all_df = pd.concat(frames, ignore_index=True).sort_values("open_time_ms").drop_duplicates("open_time_ms")
        pq = data_dir / "parquet" / f"{symbol}_{interval}_{start_ym}_{end_ym}.parquet"
        pq.parent.mkdir(parents=True, exist_ok=True)
        keep = [
            "open_time_ms",
            "close_time_ms",
            "ts",
            "open",
            "high",
            "low",
            "close",
            "volume",
            "n_trades",
            "taker_buy_base",
            "open_time_raw_unit",
        ]
        all_df[keep].to_parquet(pq, index=False)
        out["parquet"] = str(pq)
        out["n_rows"] = int(len(all_df))
        out["units"] = sorted(set(all_df["open_time_raw_unit"].astype(str)))
    return out


def download_daily_range(symbol: str, interval: str, start_day: str, end_day: str, data_dir: Path) -> Dict[str, Any]:
    out: Dict[str, Any] = {"ok": True, "days": {}, "checksum_failures": [], "missing": []}
    frames = []
    d0 = datetime.strptime(start_day, "%Y-%m-%d").date()
    d1 = datetime.strptime(end_day, "%Y-%m-%d").date()
    d = d0
    while d <= d1:
        day = d.isoformat()
        zurl, curl = daily_urls(symbol, interval, day)
        zpath = data_dir / "daily" / interval / f"{symbol}-{interval}-{day}.zip"
        cpath = Path(str(zpath) + ".CHECKSUM")
        zr, cr = _fetch(zurl, zpath), _fetch(curl, cpath)
        if not zr.get("ok") or not cr.get("ok"):
            out["missing"].append(day)
            out["ok"] = False
            d += timedelta(days=1)
            continue
        v = verify_checksum(zpath)
        if not v["ok"]:
            out["checksum_failures"].append(str(zpath))
            out["ok"] = False
            d += timedelta(days=1)
            continue
        df, integ = load_klines_zip(zpath, expected_step_ms=STEP_1M)
        out["days"][day] = {"checksum_ok": True, "integrity": integ, "raw_ts_unit": integ["raw_ts_unit"]}
        frames.append(df)
        print(f"OK daily {interval} {day} n={integ['n_rows']} unit={integ['raw_ts_unit']}", flush=True)
        d += timedelta(days=1)
    if frames:
        all_df = pd.concat(frames, ignore_index=True).sort_values("open_time_ms").drop_duplicates("open_time_ms")
        pq = data_dir / "parquet" / f"{symbol}_{interval}_daily_{start_day}_{end_day}.parquet"
        pq.parent.mkdir(parents=True, exist_ok=True)
        keep = [
            "open_time_ms",
            "close_time_ms",
            "ts",
            "open",
            "high",
            "low",
            "close",
            "volume",
            "n_trades",
            "taker_buy_base",
            "open_time_raw_unit",
        ]
        all_df[keep].to_parquet(pq, index=False)
        out["parquet"] = str(pq)
        out["n_rows"] = int(len(all_df))
        out["units"] = sorted(set(all_df["open_time_raw_unit"].astype(str)))
    return out


def prepare_1m(df: pd.DataFrame) -> pd.DataFrame:
    d = df.sort_values("open_time_ms").drop_duplicates("open_time_ms").copy()
    ot = d["open_time_ms"].to_numpy(np.int64)
    d["gap_after"] = gap_mask_from_times(ot, STEP_1M)
    c = d["close"].to_numpy(float)
    lr = np.full(len(d), np.nan)
    valid = np.zeros(len(d), dtype=bool)
    valid[1:] = ~d["gap_after"].to_numpy()[:-1]
    lr[1:] = np.where(valid[1:], np.log(c[1:] / c[:-1]), np.nan)
    bad = ~np.isfinite(c)
    lr[bad] = np.nan
    lr[1:][bad[:-1] | bad[1:]] = np.nan
    d["log_ret"] = lr
    d["rv1"] = lr ** 2
    d["hour"] = d["ts"].dt.hour
    d["dow"] = d["ts"].dt.dayofweek
    d["is_weekend"] = d["dow"] >= 5
    d["date"] = d["ts"].dt.floor("D")
    d["month"] = d["ts"].dt.to_period("M").astype(str)
    return d


def ewma_var(squared: np.ndarray, lam: float) -> np.ndarray:
    s = pd.Series(np.asarray(squared, dtype=np.float64))
    first = s.first_valid_index()
    if first is None:
        return np.full(len(s), np.nan)
    s2 = s.copy()
    s2.iloc[: first + 1] = s2.iloc[first]
    s2 = s2.ffill()
    e = np.array(s2.ewm(alpha=1.0 - lam, adjust=False).mean().to_numpy(), dtype=np.float64, copy=True)
    if first > 0:
        e[:first] = np.nan
    return e


def aggregate_horizon(d: pd.DataFrame, n_bars: int, label: str) -> pd.DataFrame:
    n = len(d)
    max_g = n // n_bars
    if max_g == 0:
        return pd.DataFrame()
    sl = slice(0, max_g * n_bars)
    o = d["open"].to_numpy(float)[sl].reshape(max_g, n_bars)
    h = d["high"].to_numpy(float)[sl].reshape(max_g, n_bars)
    l = d["low"].to_numpy(float)[sl].reshape(max_g, n_bars)
    c = d["close"].to_numpy(float)[sl].reshape(max_g, n_bars)
    lr = d["log_ret"].to_numpy(float)[sl].reshape(max_g, n_bars)
    gap = d["gap_after"].to_numpy(bool)[sl].reshape(max_g, n_bars)
    ot = d["open_time_ms"].to_numpy(np.int64)[sl].reshape(max_g, n_bars)[:, 0]
    ts = d["ts"].to_numpy()[sl].reshape(max_g, n_bars)[:, 0]
    hour = d["hour"].to_numpy(np.int64)[sl].reshape(max_g, n_bars)[:, 0]
    dow = d["dow"].to_numpy(np.int64)[sl].reshape(max_g, n_bars)[:, 0]
    is_we = d["is_weekend"].to_numpy(bool)[sl].reshape(max_g, n_bars)[:, 0]
    month = d["month"].to_numpy()[sl].reshape(max_g, n_bars)[:, 0]
    if n_bars == 1:
        good = np.isfinite(lr[:, 0])
    else:
        good = (~gap[:, :-1].any(axis=1)) & np.isfinite(lr).all(axis=1)
    oo, hh, ll = o[:, 0], h.max(axis=1), l.min(axis=1)
    rv = np.nansum(lr ** 2, axis=1)
    out = pd.DataFrame(
        {
            "open_time_ms": ot,
            "ts": ts,
            "rvol": np.sqrt(rv),
            "rv": rv,
            "range_bps": np.where(oo > 0, (hh - ll) / oo * 1e4, np.nan),
            "hour": hour,
            "dow": dow,
            "is_weekend": is_we,
            "month": month,
        }
    )
    out = out.loc[good].reset_index(drop=True)
    out["horizon"] = label
    return out


def causal_hour_seasonal(y: np.ndarray, hours: np.ndarray, min_obs: int = 5) -> np.ndarray:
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


def causal_regime(rvol: np.ndarray, window: int) -> np.ndarray:
    s = pd.Series(rvol, dtype=float)
    roll = s.shift(1).rolling(window, min_periods=max(50, window // 2))
    p33 = roll.quantile(0.33).to_numpy()
    p67 = roll.quantile(0.67).to_numpy()
    regime = np.full(len(rvol), -1, dtype=np.int8)
    v = rvol
    ok = np.isfinite(v) & np.isfinite(p33) & np.isfinite(p67)
    regime[ok & (v <= p33)] = 0
    regime[ok & (v >= p67)] = 2
    regime[ok & (v > p33) & (v < p67)] = 1
    return regime


def qlike(y_var: np.ndarray, f_var: np.ndarray) -> float:
    m = np.isfinite(y_var) & np.isfinite(f_var) & (y_var > 0) & (f_var > 0)
    if m.sum() == 0:
        return float("nan")
    return float(np.mean(np.log(f_var[m]) + y_var[m] / f_var[m]))


def spearman(a: np.ndarray, b: np.ndarray) -> float:
    m = np.isfinite(a) & np.isfinite(b)
    if m.sum() < 30:
        return float("nan")
    ra = pd.Series(a[m]).rank().to_numpy()
    rb = pd.Series(b[m]).rank().to_numpy()
    return float(np.corrcoef(ra, rb)[0, 1])


def block_bootstrap_mean_ci(x: np.ndarray, block: int, n_boot: int = 300, seed: int = 42) -> Dict[str, float]:
    x = x[np.isfinite(x)]
    if len(x) < max(2 * block, 20):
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


def score_forecasts(
    y: np.ndarray,
    f: np.ndarray,
    y_var: Optional[np.ndarray],
    burn: int,
    bars_per_day: int,
    regime: np.ndarray,
    hours: np.ndarray,
    is_weekend: np.ndarray,
    months: np.ndarray,
) -> Dict[str, Any]:
    y_next = np.roll(y, -1)
    y_next[-1] = np.nan
    if y_var is not None:
        yvar_next = np.roll(y_var, -1)
        yvar_next[-1] = np.nan
    else:
        yvar_next = y_next ** 2

    n = len(y)
    m = (np.arange(n) >= burn) & np.isfinite(y_next) & np.isfinite(f) & (f > 0) & (y_next > 0)
    yt, ft = y_next[m], f[m]
    log_yt, log_ft = np.log(yt), np.log(ft)
    mse_log = float(np.mean((log_yt - log_ft) ** 2))
    mae_log = float(np.mean(np.abs(log_yt - log_ft)))
    rmse = float(np.sqrt(np.mean((yt - ft) ** 2)))
    ql = qlike(yvar_next[m], ft ** 2)
    sp = spearman(ft, yt)

    # Causal PI from trailing standardized residual quantiles
    # e_std = (y - f) / f ; bands from expanding prior quantiles of e_std
    e_std = (y_next - f) / f
    q50 = pd.Series(e_std).expanding(min_periods=50).quantile(0.5).shift(1).to_numpy()
    q05 = pd.Series(e_std).expanding(min_periods=50).quantile(0.05).shift(1).to_numpy()
    q95 = pd.Series(e_std).expanding(min_periods=50).quantile(0.95).shift(1).to_numpy()
    # 50% band ≈ between q25-q75 of e_std; use median abs for 50% and q05/q95 for 90%
    q25 = pd.Series(e_std).expanding(min_periods=50).quantile(0.25).shift(1).to_numpy()
    q75 = pd.Series(e_std).expanding(min_periods=50).quantile(0.75).shift(1).to_numpy()
    use_pi = m & np.isfinite(q25) & np.isfinite(q75) & np.isfinite(q05) & np.isfinite(q95)
    lo50 = f[use_pi] * (1.0 + q25[use_pi])
    hi50 = f[use_pi] * (1.0 + q75[use_pi])
    lo90 = f[use_pi] * (1.0 + q05[use_pi])
    hi90 = f[use_pi] * (1.0 + q95[use_pi])
    y_pi = y_next[use_pi]
    cover50 = float(np.mean((y_pi >= lo50) & (y_pi <= hi50))) if use_pi.sum() else float("nan")
    cover90 = float(np.mean((y_pi >= lo90) & (y_pi <= hi90))) if use_pi.sum() else float("nan")
    width50 = float(np.median((hi50 - lo50) / f[use_pi])) if use_pi.sum() else float("nan")
    width90 = float(np.median((hi90 - lo90) / f[use_pi])) if use_pi.sum() else float("nan")

    se = (yt - ft) ** 2
    boot = block_bootstrap_mean_ci(se, block=max(24, bars_per_day), n_boot=300)

    by_reg: Dict[str, Any] = {}
    for code, name in [(0, "quiet"), (1, "normal"), (2, "active")]:
        idx = np.where(m & (regime == code))[0]
        if len(idx) < 30:
            by_reg[name] = {"n": int(len(idx))}
            continue
        by_reg[name] = {
            "n": int(len(idx)),
            "qlike": qlike(yvar_next[idx], f[idx] ** 2),
            "mse_log": float(np.mean((np.log(y_next[idx]) - np.log(f[idx])) ** 2)),
            "spearman": spearman(f[idx], y_next[idx]),
        }

    # hour buckets (group into 6 blocks of 4h for compactness)
    by_hour_block: Dict[str, Any] = {}
    for b0 in range(0, 24, 4):
        idx = np.where(m & (hours >= b0) & (hours < b0 + 4))[0]
        key = f"{b0:02d}-{b0+3:02d}UTC"
        if len(idx) < 30:
            by_hour_block[key] = {"n": int(len(idx))}
            continue
        by_hour_block[key] = {
            "n": int(len(idx)),
            "qlike": qlike(yvar_next[idx], f[idx] ** 2),
            "spearman": spearman(f[idx], y_next[idx]),
        }

    by_we: Dict[str, Any] = {}
    for flag, name in [(False, "weekday"), (True, "weekend")]:
        idx = np.where(m & (is_weekend == flag))[0]
        if len(idx) < 30:
            by_we[name] = {"n": int(len(idx))}
            continue
        by_we[name] = {
            "n": int(len(idx)),
            "qlike": qlike(yvar_next[idx], f[idx] ** 2),
            "spearman": spearman(f[idx], y_next[idx]),
        }

    # chronological halves + by month
    idx_all = np.where(m)[0]
    mid = len(idx_all) // 2
    halves = {}
    for name, sl in [("first_half", idx_all[:mid]), ("second_half", idx_all[mid:])]:
        if len(sl) < 30:
            halves[name] = {"n": int(len(sl))}
            continue
        halves[name] = {
            "n": int(len(sl)),
            "qlike": qlike(yvar_next[sl], f[sl] ** 2),
            "spearman": spearman(f[sl], y_next[sl]),
            "mse_log": float(np.mean((np.log(y_next[sl]) - np.log(f[sl])) ** 2)),
        }

    month_scores = {}
    for mo in sorted(set(months[m].tolist())):
        idx = np.where(m & (months == mo))[0]
        if len(idx) < 30:
            continue
        month_scores[str(mo)] = {
            "n": int(len(idx)),
            "qlike": qlike(yvar_next[idx], f[idx] ** 2),
            "spearman": spearman(f[idx], y_next[idx]),
        }

    return {
        "n": int(m.sum()),
        "qlike": ql,
        "mse_log": mse_log,
        "mae_log": mae_log,
        "rmse": rmse,
        "spearman": sp,
        "pi50_cover": cover50,
        "pi90_cover": cover90,
        "pi50_median_rel_width": width50,
        "pi90_median_rel_width": width90,
        "mse_block_bootstrap": boot,
        "by_regime": by_reg,
        "by_hour_block": by_hour_block,
        "by_weekday_weekend": by_we,
        "chronological_halves": halves,
        "by_month": month_scores,
    }


def evaluate_population(
    label: str,
    d1m: pd.DataFrame,
    warm_ewma: Optional[Dict[float, float]] = None,
) -> Tuple[Dict[str, Any], Optional[Dict[float, float]]]:
    """Return scores + terminal EWMA state for warm-start."""
    print(f"=== evaluate {label} n_1m={len(d1m)} ===", flush=True)
    # EWMA on full 1m series (optionally seed)
    ewma_map: Dict[float, np.ndarray] = {}
    terminal: Dict[float, float] = {}
    for lam in EWMA_LAMBDAS:
        rv1 = d1m["rv1"].to_numpy(float).copy()
        if warm_ewma is not None and lam in warm_ewma and np.isfinite(warm_ewma[lam]):
            # seed first finite with warm state by prepending a synthetic obs then drop
            # simpler: run ewma then blend first value
            e = ewma_var(rv1, lam)
            # replace burn-in start: set first finite ewma to warm
            fi = int(np.where(np.isfinite(e))[0][0]) if np.any(np.isfinite(e)) else None
            if fi is not None:
                # re-run from warm seed
                out = np.full_like(rv1, np.nan)
                prev = float(warm_ewma[lam])
                started = True
                for i, x in enumerate(rv1):
                    if not np.isfinite(x):
                        out[i] = prev
                        continue
                    prev = lam * prev + (1.0 - lam) * x
                    out[i] = prev
                e = out
        else:
            e = ewma_var(rv1, lam)
        ewma_map[lam] = e
        fin = e[np.isfinite(e)]
        terminal[lam] = float(fin[-1]) if len(fin) else float("nan")

    d1m = d1m.copy()
    for lam in EWMA_LAMBDAS:
        d1m[f"ewma_{lam}"] = ewma_map[lam]

    horizons = {
        "1m": (1, aggregate_horizon(d1m, 1, "1m")),
        "5m": (5, aggregate_horizon(d1m, 5, "5m")),
        "15m": (15, aggregate_horizon(d1m, 15, "15m")),
        "1h": (60, aggregate_horizon(d1m, 60, "1h")),
    }
    result: Dict[str, Any] = {"label": label, "n_1m": int(len(d1m)), "horizons": {}}
    m1 = d1m[["open_time_ms"] + [f"ewma_{lam}" for lam in EWMA_LAMBDAS]].rename(columns={"open_time_ms": "end_ms"})
    m1 = m1.sort_values("end_ms")

    for hname, (bars, hdf) in horizons.items():
        if hdf.empty:
            continue
        print(f"  {label} {hname}…", flush=True)
        n = len(hdf)
        bars_per_day = {1: 1440, 5: 288, 15: 96, 60: 24}[bars]
        burn = min(BURNIN_DAYS * bars_per_day, max(0, n // 5))
        # For short confirmatory-forward (~34d), use smaller burn if needed but keep causal
        if label.startswith("confirmatory-forward"):
            burn = min(burn, max(2 * bars_per_day, n // 10))  # ~2–3 days warm if warm-started
        ot = hdf["open_time_ms"].to_numpy(np.int64)
        end_ms = ot + bars * STEP_1M - STEP_1M
        merged = pd.merge_asof(pd.DataFrame({"end_ms": end_ms}).sort_values("end_ms"), m1, on="end_ms", direction="backward")

        y_vol = hdf["rvol"].to_numpy(float)
        y_var = hdf["rv"].to_numpy(float)
        y_range = hdf["range_bps"].to_numpy(float)
        hours = hdf["hour"].to_numpy(int)
        is_we = hdf["is_weekend"].to_numpy(bool)
        months = hdf["month"].to_numpy()
        regime = causal_regime(y_vol, window=max(100, 30 * bars_per_day))

        seas_vol = causal_hour_seasonal(y_vol, hours)
        seas_rng = causal_hour_seasonal(y_range, hours)
        persist_vol = y_vol.copy()  # last realized → next
        persist_rng = y_range.copy()

        h_block: Dict[str, Any] = {"n": n, "burnin_bars": burn, "targets": {"rvol": {}, "range_bps": {}}}

        # Build forecasts for rvol
        for lam in EWMA_LAMBDAS:
            ewma_h = np.sqrt(np.maximum(merged[f"ewma_{lam}"].to_numpy(float) * bars, 0))
            h_block["targets"]["rvol"][f"ewma_{lam}"] = score_forecasts(
                y_vol, ewma_h, y_var, burn, bars_per_day, regime, hours, is_we, months
            )
            if lam == PRIMARY_LAMBDA:
                combo = np.where(np.isfinite(ewma_h) & np.isfinite(seas_vol), 0.5 * ewma_h + 0.5 * seas_vol, ewma_h)
                h_block["targets"]["rvol"]["ewma_seasonal"] = score_forecasts(
                    y_vol, combo, y_var, burn, bars_per_day, regime, hours, is_we, months
                )
                h_block["targets"]["rvol"]["seasonal"] = score_forecasts(
                    y_vol, seas_vol, y_var, burn, bars_per_day, regime, hours, is_we, months
                )
                h_block["targets"]["rvol"]["persist"] = score_forecasts(
                    y_vol, persist_vol, y_var, burn, bars_per_day, regime, hours, is_we, months
                )
                # skill vs persist
                p = h_block["targets"]["rvol"]["persist"]
                e = h_block["targets"]["rvol"][f"ewma_{lam}"]
                h_block["targets"]["rvol"]["skill_ewma_vs_persist"] = {
                    "delta_qlike": (p["qlike"] - e["qlike"]) if np.isfinite(p["qlike"]) and np.isfinite(e["qlike"]) else None,
                    "delta_mse_log": (p["mse_log"] - e["mse_log"]) if np.isfinite(p.get("mse_log", np.nan)) else None,
                    "spearman_ewma": e["spearman"],
                    "spearman_persist": p["spearman"],
                }

        # Range forecasts: use same EWMA vol scaled by historical range/vol ratio? Predeclaration:
        # persistence of range + seasonal range + map EWMA vol via causal expanding median(range/rvol)
        ratio = y_range / np.where(y_vol > 0, y_vol, np.nan)
        # causal expanding median ratio
        ratio_med = pd.Series(ratio).expanding(min_periods=50).median().shift(1).to_numpy()
        ewma_vol_primary = np.sqrt(np.maximum(merged[f"ewma_{PRIMARY_LAMBDA}"].to_numpy(float) * bars, 0))
        ewma_range = ewma_vol_primary * ratio_med
        combo_rng = np.where(
            np.isfinite(ewma_range) & np.isfinite(seas_rng), 0.5 * ewma_range + 0.5 * seas_rng, ewma_range
        )
        h_block["targets"]["range_bps"]["ewma_mapped"] = score_forecasts(
            y_range, ewma_range, None, burn, bars_per_day, regime, hours, is_we, months
        )
        h_block["targets"]["range_bps"]["ewma_seasonal"] = score_forecasts(
            y_range, combo_rng, None, burn, bars_per_day, regime, hours, is_we, months
        )
        h_block["targets"]["range_bps"]["seasonal"] = score_forecasts(
            y_range, seas_rng, None, burn, bars_per_day, regime, hours, is_we, months
        )
        h_block["targets"]["range_bps"]["persist"] = score_forecasts(
            y_range, persist_rng, None, burn, bars_per_day, regime, hours, is_we, months
        )
        # λ sensitivity for range via same mapping
        for lam in EWMA_LAMBDAS:
            if lam == PRIMARY_LAMBDA:
                continue
            ev = np.sqrt(np.maximum(merged[f"ewma_{lam}"].to_numpy(float) * bars, 0))
            h_block["targets"]["range_bps"][f"ewma_mapped_{lam}"] = score_forecasts(
                y_range, ev * ratio_med, None, burn, bars_per_day, regime, hours, is_we, months
            )
        p = h_block["targets"]["range_bps"]["persist"]
        e = h_block["targets"]["range_bps"]["ewma_mapped"]
        h_block["targets"]["range_bps"]["skill_ewma_vs_persist"] = {
            "delta_qlike": (p["qlike"] - e["qlike"]) if np.isfinite(p["qlike"]) and np.isfinite(e["qlike"]) else None,
            "delta_mse_log": (p["mse_log"] - e["mse_log"]) if np.isfinite(p.get("mse_log", np.nan)) else None,
            "spearman_ewma": e["spearman"],
            "spearman_persist": p["spearman"],
        }
        result["horizons"][hname] = h_block

    return result, terminal


def make_charts(out_dir: Path, report: Dict[str, Any]) -> List[str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    # Spearman by population for 15m rvol EWMA
    pops = []
    sp = []
    for key in ("exploratory", "confirmatory-forward", "confirmatory-backward"):
        block = report["populations"].get(key)
        if not block:
            continue
        s = block["horizons"]["15m"]["targets"]["rvol"]["ewma_0.94"]["spearman"]
        pops.append(key.replace("confirmatory-", "conf-"))
        sp.append(s)
    fig, ax = plt.subplots(figsize=(7, 4))
    ax.bar(pops, sp, color="#2f4f4f")
    ax.set_ylim(0, 1)
    ax.set_title("15m next-rvol Spearman — EWMA λ=0.94")
    ax.set_ylabel("Spearman")
    p = out_dir / "phase_b_15m_spearman_by_population.png"
    fig.tight_layout()
    fig.savefig(p, dpi=120)
    plt.close(fig)
    paths.append(str(p))

    # λ sensitivity exploratory 15m
    lams = []
    vals = []
    expl = report["populations"]["exploratory"]["horizons"]["15m"]["targets"]["rvol"]
    for lam in EWMA_LAMBDAS:
        lams.append(str(lam))
        vals.append(expl[f"ewma_{lam}"]["spearman"])
    fig, ax = plt.subplots(figsize=(6, 4))
    ax.bar(lams, vals, color="#34568B")
    ax.set_title("EXPLORATORY 15m rvol Spearman by λ (no selection)")
    ax.set_xlabel("λ")
    p = out_dir / "phase_b_lambda_sensitivity_exploratory.png"
    fig.tight_layout()
    fig.savefig(p, dpi=120)
    plt.close(fig)
    paths.append(str(p))
    return paths


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data-dir", default="/tmp/mvc001_binance_data")
    ap.add_argument("--symbol", default="BTCUSDT")
    ap.add_argument("--out-dir", default=str(ROOT / "research/mvc001/phase_b/results"))
    ap.add_argument("--chart-dir", default=str(ROOT / "research/mvc001/phase_b/charts"))
    ap.add_argument("--skip-download", action="store_true")
    args = ap.parse_args()
    data_dir = Path(args.data_dir)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    verification: Dict[str, Any] = {"source": "https://data.binance.vision", "ok": True}

    if not args.skip_download:
        print("=== download confirmatory-backward monthly 2023-11..2024-10 ===", flush=True)
        verification["confirmatory_backward"] = download_monthly(
            args.symbol, "1m", "2023-11", "2024-10", data_dir
        )
        print("=== download confirmatory-forward daily 2026-11-01..2026-12-04 ===", flush=True)
        verification["confirmatory_forward"] = download_daily_range(
            args.symbol, "1m", "2026-11-01", "2026-12-04", data_dir
        )
        verification["ok"] = bool(verification["confirmatory_backward"].get("ok")) and bool(
            verification["confirmatory_forward"].get("ok")
        )
        # exploratory already on disk from Phase A
        verification["exploratory"] = {
            "parquet": str(data_dir / "parquet" / f"{args.symbol}_1m_2024-11_2026-10.parquet"),
            "note": "Phase A archive; not re-downloaded",
        }

    # Load populations
    expl_path = data_dir / "parquet" / f"{args.symbol}_1m_2024-11_2026-10.parquet"
    back_path = data_dir / "parquet" / f"{args.symbol}_1m_2023-11_2024-10.parquet"
    fwd_path = data_dir / "parquet" / f"{args.symbol}_1m_daily_2026-11-01_2026-12-04.parquet"

    d_expl = prepare_1m(pd.read_parquet(expl_path))
    d_back = prepare_1m(pd.read_parquet(back_path))
    d_fwd = prepare_1m(pd.read_parquet(fwd_path))

    report: Dict[str, Any] = {
        "predeclaration": "research/mvc001/phase_b/MVC001_PHASE_B_PREDECLARATION_2026-12-05.md",
        "frozen_baselines": {
            "primary_ewma_lambda": PRIMARY_LAMBDA,
            "lambda_sensitivity_grid": list(EWMA_LAMBDAS),
            "seasonal": "causal_utc_hour_expanding",
            "benchmark": "persistence_last_horizon",
        },
        "windows": {
            "exploratory": "2024-11-01..2026-10-31",
            "confirmatory-forward": "2026-11-01..2026-12-04",
            "confirmatory-backward": "2023-11-01..2024-10-31",
        },
        "overlap_handling": {
            "primary": "non-overlapping horizon bars",
            "uncertainty": "block bootstrap on MSE, block≈1 day of bars",
        },
        "verification": verification,
        "populations": {},
    }

    expl_res, terminal = evaluate_population("exploratory", d_expl, warm_ewma=None)
    report["populations"]["exploratory"] = expl_res

    fwd_res, _ = evaluate_population("confirmatory-forward", d_fwd, warm_ewma=terminal)
    report["populations"]["confirmatory-forward"] = fwd_res

    back_res, _ = evaluate_population("confirmatory-backward", d_back, warm_ewma=None)
    report["populations"]["confirmatory-backward"] = back_res

    # Compact CSV
    rows = []
    for pop, pblock in report["populations"].items():
        for hname, hblock in pblock["horizons"].items():
            for target, tblock in hblock["targets"].items():
                for model, scores in tblock.items():
                    if not isinstance(scores, dict) or "n" not in scores:
                        continue
                    rows.append(
                        {
                            "population": pop,
                            "horizon": hname,
                            "target": target,
                            "model": model,
                            "n": scores.get("n"),
                            "qlike": scores.get("qlike"),
                            "mse_log": scores.get("mse_log"),
                            "mae_log": scores.get("mae_log"),
                            "spearman": scores.get("spearman"),
                            "pi50_cover": scores.get("pi50_cover"),
                            "pi90_cover": scores.get("pi90_cover"),
                            "pi50_rel_width": scores.get("pi50_median_rel_width"),
                            "pi90_rel_width": scores.get("pi90_median_rel_width"),
                        }
                    )
    pd.DataFrame(rows).to_csv(out_dir / "phase_b_scores.csv", index=False)

    charts = make_charts(Path(args.chart_dir), report)
    report["charts"] = charts

    out_json = out_dir / "phase_b_report.json"
    # strip by_month detail from JSON if huge — keep it, should be fine
    out_json.write_text(json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8")
    Path(out_dir / "data_verification_phase_b.json").write_text(
        json.dumps(verification, indent=2, default=str) + "\n", encoding="utf-8"
    )
    print(f"Wrote {out_json}", flush=True)
    return 0 if verification.get("ok", True) else 2


if __name__ == "__main__":
    raise SystemExit(main())
