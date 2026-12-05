#!/usr/bin/env python3
"""MVC-002 — volatility state & transition forecasting (causal baselines).

Frozen EWMA λ=0.94. States/events per predeclaration. No direction/ML/GARCH.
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

EWMA_FAST = 0.94
EWMA_SLOW = 0.99
RATIO_THR = 1.5
BURNIN_DAYS = 60
STEP_1M = 60_000
STATE_WINDOW_DAYS = 30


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
    d["month"] = d["ts"].dt.tz_convert("UTC").dt.strftime("%Y-%m")
    return d


def ewma_var(squared: np.ndarray, lam: float, warm: Optional[float] = None) -> np.ndarray:
    out = np.full(len(squared), np.nan)
    prev = warm if warm is not None and np.isfinite(warm) else np.nan
    started = warm is not None and np.isfinite(warm)
    for i, x in enumerate(squared):
        if not np.isfinite(x):
            out[i] = prev if started else np.nan
            continue
        if not started:
            prev = x
            started = True
            out[i] = prev
        else:
            prev = lam * prev + (1.0 - lam) * x
            out[i] = prev
    return out


def ewma_var_pandas(squared: np.ndarray, lam: float) -> np.ndarray:
    s = pd.Series(np.asarray(squared, dtype=float))
    first = s.first_valid_index()
    if first is None:
        return np.full(len(s), np.nan)
    s2 = s.copy()
    s2.iloc[: first + 1] = s2.iloc[first]
    s2 = s2.ffill()
    e = np.array(s2.ewm(alpha=1.0 - lam, adjust=False).mean().to_numpy(), dtype=float, copy=True)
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
    lr = d["log_ret"].to_numpy(float)[sl].reshape(max_g, n_bars)
    gap = d["gap_after"].to_numpy(bool)[sl].reshape(max_g, n_bars)
    vol = d["volume"].to_numpy(float)[sl].reshape(max_g, n_bars)
    ntr = d["n_trades"].to_numpy(np.int64)[sl].reshape(max_g, n_bars)
    ot = d["open_time_ms"].to_numpy(np.int64)[sl].reshape(max_g, n_bars)[:, 0]
    ts = d["ts"].to_numpy()[sl].reshape(max_g, n_bars)[:, 0]
    hour = d["hour"].to_numpy(np.int64)[sl].reshape(max_g, n_bars)[:, 0]
    is_we = d["is_weekend"].to_numpy(bool)[sl].reshape(max_g, n_bars)[:, 0]
    month = d["month"].to_numpy()[sl].reshape(max_g, n_bars)[:, 0]
    date = d["date"].to_numpy()[sl].reshape(max_g, n_bars)[:, 0]
    if n_bars == 1:
        good = np.isfinite(lr[:, 0])
    else:
        good = (~gap[:, :-1].any(axis=1)) & np.isfinite(lr).all(axis=1)
    oo = o[:, 0]
    hh, ll = h.max(axis=1), l.min(axis=1)
    rv = np.nansum(lr ** 2, axis=1)
    out = pd.DataFrame(
        {
            "open_time_ms": ot,
            "ts": ts,
            "rvol": np.sqrt(rv),
            "rv": rv,
            "range_bps": np.where(oo > 0, (hh - ll) / oo * 1e4, np.nan),
            "volume": vol.sum(axis=1),
            "n_trades": ntr.sum(axis=1),
            "hour": hour,
            "is_weekend": is_we,
            "month": month,
            "date": date,
        }
    )
    return out.loc[good].reset_index(drop=True).assign(horizon=label)


def causal_quantiles(rvol: np.ndarray, window: int) -> Tuple[np.ndarray, ...]:
    s = pd.Series(rvol, dtype=float)
    roll = s.shift(1).rolling(window, min_periods=max(50, window // 2))
    return (
        roll.quantile(0.33).to_numpy(),
        roll.quantile(0.67).to_numpy(),
        roll.quantile(0.80).to_numpy(),
        roll.quantile(0.99).to_numpy(),
    )


def assign_states(rvol: np.ndarray, p33: np.ndarray, p67: np.ndarray) -> np.ndarray:
    regime = np.full(len(rvol), -1, dtype=np.int8)
    v = rvol
    ok = np.isfinite(v) & np.isfinite(p33) & np.isfinite(p67)
    regime[ok & (v <= p33)] = 0
    regime[ok & (v >= p67)] = 2
    regime[ok & (v > p33) & (v < p67)] = 1
    return regime


def dwell_and_transitions(regime: np.ndarray) -> Dict[str, Any]:
    names = ["quiet", "normal", "active"]
    trans = np.zeros((3, 3), dtype=int)
    dwells: Dict[str, List[int]] = {n: [] for n in names}
    i, n = 0, len(regime)
    while i < n:
        s = int(regime[i])
        if s < 0:
            i += 1
            continue
        j = i
        while j < n and int(regime[j]) == s:
            j += 1
        dwells[names[s]].append(j - i)
        if j < n and int(regime[j]) >= 0:
            trans[s, int(regime[j])] += 1
        # also count every-step transitions
        i = j
    # step transitions (every adjacent pair)
    step = np.zeros((3, 3), dtype=int)
    for k in range(1, n):
        a, b = int(regime[k - 1]), int(regime[k])
        if a >= 0 and b >= 0:
            step[a, b] += 1
    dwell_summ = {}
    for name, ds in dwells.items():
        if not ds:
            dwell_summ[name] = {"n_runs": 0}
            continue
        dwell_summ[name] = {
            "n_runs": int(len(ds)),
            "mean_bars": float(np.mean(ds)),
            "p50_bars": float(np.median(ds)),
            "p90_bars": float(np.percentile(ds, 90)),
        }
    # hazard of leaving = 1 - P(stay)
    hazard = {}
    for s, name in enumerate(names):
        row = step[s].sum()
        hazard[name] = float(1.0 - step[s, s] / row) if row else float("nan")
    return {
        "step_transition_counts": {
            names[i]: {names[j]: int(step[i, j]) for j in range(3)} for i in range(3)
        },
        "run_end_transition_counts": {
            names[i]: {names[j]: int(trans[i, j]) for j in range(3)} for i in range(3)
        },
        "dwell": dwell_summ,
        "hazard_leave": hazard,
    }


def expanding_freq_pred(y: np.ndarray, min_obs: int = 50) -> np.ndarray:
    """P(y=1) from prior observations only."""
    out = np.full(len(y), np.nan)
    s = c = 0.0
    for i, yi in enumerate(y):
        if c >= min_obs:
            out[i] = s / c
        if np.isfinite(yi):
            s += float(yi)
            c += 1.0
    return out


def expanding_group_freq(y: np.ndarray, group: np.ndarray, n_groups: int, min_obs: int = 20) -> np.ndarray:
    out = np.full(len(y), np.nan)
    s = np.zeros(n_groups)
    c = np.zeros(n_groups)
    for i in range(len(y)):
        g = int(group[i])
        if g < 0 or g >= n_groups:
            continue
        if c[g] >= min_obs:
            out[i] = s[g] / c[g]
        if np.isfinite(y[i]):
            s[g] += float(y[i])
            c[g] += 1.0
    return out


def sigmoid(z: np.ndarray) -> np.ndarray:
    z = np.clip(z, -30, 30)
    return 1.0 / (1.0 + np.exp(-z))


def fit_logit(X: np.ndarray, y: np.ndarray, max_iter: int = 25) -> Optional[np.ndarray]:
    """Newton IRLS logistic; returns beta or None."""
    m = np.all(np.isfinite(X), axis=1) & np.isfinite(y)
    X, y = X[m], y[m]
    if len(y) < 200 or y.sum() < 20 or (len(y) - y.sum()) < 20:
        return None
    beta = np.zeros(X.shape[1])
    for _ in range(max_iter):
        p = sigmoid(X @ beta)
        w = p * (1 - p)
        w = np.clip(w, 1e-6, None)
        z = X @ beta + (y - p) / w
        WX = X * w[:, None]
        try:
            beta_new = np.linalg.solve(X.T @ WX, X.T @ (w * z))
        except np.linalg.LinAlgError:
            return beta
        if np.max(np.abs(beta_new - beta)) < 1e-6:
            return beta_new
        beta = beta_new
    return beta


def walk_forward_logit(X: np.ndarray, y: np.ndarray, day_codes: np.ndarray, burn: int) -> np.ndarray:
    pred = np.full(len(y), np.nan)
    unique_days = pd.unique(day_codes)
    day_first: Dict[Any, int] = {}
    for i, d in enumerate(day_codes):
        if d not in day_first:
            day_first[d] = i
    beta = None
    for day in unique_days:
        start = day_first[day]
        if start < burn + 100:
            continue
        # fit on [burn, start)
        idx = np.arange(burn, start)
        if len(idx) > 30000:
            idx = idx[-30000:]
        beta = fit_logit(X[idx], y[idx])
        if beta is None:
            continue
        # apply to this day
        day_idx = np.where(day_codes == day)[0]
        p = sigmoid(X[day_idx] @ beta)
        ok = np.all(np.isfinite(X[day_idx]), axis=1)
        pred[day_idx[ok]] = p[ok]
    return pred


def brier(y: np.ndarray, p: np.ndarray) -> float:
    m = np.isfinite(y) & np.isfinite(p)
    if m.sum() == 0:
        return float("nan")
    return float(np.mean((p[m] - y[m]) ** 2))


def log_loss(y: np.ndarray, p: np.ndarray, eps: float = 1e-6) -> float:
    m = np.isfinite(y) & np.isfinite(p)
    if m.sum() == 0:
        return float("nan")
    pp = np.clip(p[m], eps, 1 - eps)
    yy = y[m]
    return float(-np.mean(yy * np.log(pp) + (1 - yy) * np.log(1 - pp)))


def auc_roc(y: np.ndarray, p: np.ndarray) -> float:
    m = np.isfinite(y) & np.isfinite(p)
    yy, pp = y[m], p[m]
    pos = pp[yy == 1]
    neg = pp[yy == 0]
    if len(pos) < 10 or len(neg) < 10:
        return float("nan")
    # Mann-Whitney
    # P(score_pos > score_neg) + 0.5 ties
    # efficient via ranks
    order = np.argsort(pp)
    ranks = np.empty_like(pp, dtype=float)
    ranks[order] = np.arange(1, len(pp) + 1)
    # average ties
    # simplify without full tie handling: use scipy-free approx
    sum_ranks_pos = 0.0
    # recompute with average ranks for ties
    s = pd.Series(pp)
    ranks = s.rank(method="average").to_numpy()
    sum_ranks_pos = ranks[yy == 1].sum()
    n_pos, n_neg = len(pos), len(neg)
    return float((sum_ranks_pos - n_pos * (n_pos + 1) / 2) / (n_pos * n_neg))


def average_precision(y: np.ndarray, p: np.ndarray) -> float:
    m = np.isfinite(y) & np.isfinite(p)
    yy, pp = y[m].astype(int), p[m]
    if yy.sum() < 5:
        return float("nan")
    order = np.argsort(-pp)
    yy = yy[order]
    tp = np.cumsum(yy)
    fp = np.cumsum(1 - yy)
    precision = tp / np.maximum(tp + fp, 1)
    # AP = sum (R_n - R_{n-1}) P_n over positives
    recall = tp / yy.sum()
    ap = 0.0
    prev_r = 0.0
    for i in range(len(yy)):
        if yy[i] == 1:
            ap += (recall[i] - prev_r) * precision[i]
            prev_r = recall[i]
    return float(ap)


def reliability_deciles(y: np.ndarray, p: np.ndarray) -> List[Dict[str, float]]:
    m = np.isfinite(y) & np.isfinite(p)
    yy, pp = y[m], p[m]
    if len(yy) < 100:
        return []
    qs = np.quantile(pp, np.linspace(0, 1, 11))
    rows = []
    for i in range(10):
        lo, hi = qs[i], qs[i + 1]
        if i < 9:
            sel = (pp >= lo) & (pp < hi)
        else:
            sel = (pp >= lo) & (pp <= hi)
        if sel.sum() < 5:
            continue
        rows.append(
            {
                "decile": i + 1,
                "n": int(sel.sum()),
                "mean_p": float(np.mean(pp[sel])),
                "emp_rate": float(np.mean(yy[sel])),
            }
        )
    return rows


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
    }


def score_event(y: np.ndarray, p: np.ndarray, burn: int, bars_per_day: int, name: str) -> Dict[str, Any]:
    m = (np.arange(len(y)) >= burn) & np.isfinite(y) & np.isfinite(p)
    if m.sum() < 50:
        return {"n": int(m.sum()), "n_events": int(np.nansum(y[m])) if m.any() else 0}
    yy, pp = y[m], p[m]
    br = brier(yy, pp)
    base = float(np.mean(yy))
    brier_base = float(np.mean((base - yy) ** 2))
    skill = 1.0 - br / brier_base if brier_base > 0 else float("nan")
    # per-observation squared error for bootstrap
    se = (pp - yy) ** 2
    return {
        "model": name,
        "n": int(m.sum()),
        "n_events": int(yy.sum()),
        "base_rate": base,
        "brier": br,
        "brier_skill_vs_base": skill,
        "log_loss": log_loss(yy, pp),
        "auc": auc_roc(yy, pp),
        "average_precision": average_precision(yy, pp),
        "reliability_deciles": reliability_deciles(yy, pp),
        "brier_block_bootstrap": block_bootstrap_mean_ci(se, block=max(24, bars_per_day)),
    }


def evaluate_population(label: str, d1m: pd.DataFrame, warm: Optional[Dict[str, float]] = None) -> Tuple[Dict[str, Any], Dict[str, float]]:
    print(f"=== {label} n_1m={len(d1m)} ===", flush=True)
    rv1 = d1m["rv1"].to_numpy(float)
    if warm and np.isfinite(warm.get("fast", np.nan)):
        e_fast = ewma_var(rv1, EWMA_FAST, warm=warm["fast"])
        e_slow = ewma_var(rv1, EWMA_SLOW, warm=warm["slow"])
    else:
        e_fast = ewma_var_pandas(rv1, EWMA_FAST)
        e_slow = ewma_var_pandas(rv1, EWMA_SLOW)
    d1m = d1m.copy()
    d1m["ewma_fast"] = e_fast
    d1m["ewma_slow"] = e_slow
    terminal = {
        "fast": float(e_fast[np.isfinite(e_fast)][-1]) if np.any(np.isfinite(e_fast)) else float("nan"),
        "slow": float(e_slow[np.isfinite(e_slow)][-1]) if np.any(np.isfinite(e_slow)) else float("nan"),
    }

    out: Dict[str, Any] = {"label": label, "n_1m": int(len(d1m)), "horizons": {}}
    m1 = d1m[["open_time_ms", "ewma_fast", "ewma_slow"]].rename(columns={"open_time_ms": "end_ms"}).sort_values("end_ms")

    for hname, bars in [("15m", 15), ("5m", 5), ("1h", 60)]:
        print(f"  {label} {hname}…", flush=True)
        hdf = aggregate_horizon(d1m, bars, hname)
        n = len(hdf)
        bars_per_day = {5: 288, 15: 96, 60: 24}[bars]
        window = STATE_WINDOW_DAYS * bars_per_day
        burn = min(BURNIN_DAYS * bars_per_day, max(0, n // 5))
        if label.startswith("confirmatory-forward"):
            burn = min(burn, max(2 * bars_per_day, n // 10))

        rvol = hdf["rvol"].to_numpy(float)
        p33, p67, p80, p99 = causal_quantiles(rvol, window)
        state = assign_states(rvol, p33, p67)
        persist_block = dwell_and_transitions(state)

        # next-bar targets
        rvol_next = np.roll(rvol, -1)
        rvol_next[-1] = np.nan
        p33_n = p33  # causal trailing at t (same as used for state at t)
        p67_n, p99_n = p67, p99
        ratio = rvol_next / np.where(rvol > 0, rvol, np.nan)
        expansion = ((ratio >= RATIO_THR) & (rvol_next >= p67_n) & np.isfinite(ratio)).astype(float)
        contraction = ((ratio <= 1.0 / RATIO_THR) & (rvol_next <= p33_n) & np.isfinite(ratio)).astype(float)
        shock = ((rvol_next >= p99_n) & np.isfinite(rvol_next) & np.isfinite(p99_n)).astype(float)
        # invalidate last
        expansion[-1] = contraction[-1] = shock[-1] = np.nan

        # align EWMA at bar end
        end_ms = hdf["open_time_ms"].to_numpy(np.int64) + bars * STEP_1M - STEP_1M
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
        is_we = hdf["is_weekend"].to_numpy(bool)

        # EWMA magnitude forecast failure (Phase B style)
        ewma_h = np.sqrt(np.maximum(merged["ewma_fast"].to_numpy(float) * bars, 0))
        abs_log_err = np.abs(np.log(rvol_next / np.where(ewma_h > 0, ewma_h, np.nan)))
        # causal top quintile of |log err|
        err_p80 = pd.Series(abs_log_err).shift(1).rolling(max(100, 30 * bars_per_day), min_periods=50).quantile(0.80).to_numpy()
        # actually failure flag at t for forecast of t+1: use expanding prior P80 of errors
        err_thr = pd.Series(abs_log_err).expanding(min_periods=50).quantile(0.80).shift(1).to_numpy()
        fail = (abs_log_err >= err_thr) & np.isfinite(abs_log_err) & np.isfinite(err_thr)

        h_block: Dict[str, Any] = {
            "n": n,
            "burnin_bars": burn,
            "state_persistence": persist_block if hname in ("15m", "5m", "1h") else None,
            "event_counts": {
                "expansion": int(np.nansum(expansion[burn:-1])),
                "contraction": int(np.nansum(contraction[burn:-1])),
                "shock": int(np.nansum(shock[burn:-1])),
                "n_scored": int(np.sum(np.arange(n) >= burn) - 1),
            },
        }

        # Only full event forecasting on 15m primary; 5m/1h get persistence + light event rates
        if hname != "15m":
            h_block["event_base_rates"] = {
                "expansion": float(np.nanmean(expansion[burn:-1])),
                "contraction": float(np.nanmean(contraction[burn:-1])),
                "shock": float(np.nanmean(shock[burn:-1])),
            }
            out["horizons"][hname] = h_block
            continue

        day_codes = pd.to_datetime(hdf["date"], utc=True).astype("int64").to_numpy()
        # features
        state_q = (state == 0).astype(float)
        state_a = (state == 2).astype(float)
        X = np.column_stack(
            [
                np.ones(n),
                ewma_ratio,
                state_q,
                state_a,
                dlog,
                # hour sin/cos for smooth seasonality without 24 dummies
                np.sin(2 * np.pi * hours / 24),
                np.cos(2 * np.pi * hours / 24),
            ]
        )

        events = {"expansion": expansion, "contraction": contraction, "shock": shock}
        event_models: Dict[str, Any] = {}
        for ename, y in events.items():
            print(f"    events {ename}…", flush=True)
            p_base = expanding_freq_pred(y)
            p_state = expanding_group_freq(y, state, 3, min_obs=30)
            p_hour = expanding_group_freq(y, hours, 24, min_obs=20)
            p_logit = walk_forward_logit(X, y, day_codes, burn)
            models = {
                "base_rate": p_base,
                "state_conditional": p_state,
                "hour_conditional": p_hour,
                "logit": p_logit,
            }
            scored = {}
            for mname, p in models.items():
                sc = score_event(y, p, burn, bars_per_day, mname)
                # skill vs state-conditional
                if mname != "state_conditional" and "brier" in sc and "brier" in score_event(y, p_state, burn, bars_per_day, "tmp"):
                    sc_state = score_event(y, p_state, burn, bars_per_day, "tmp")
                    if sc_state.get("brier", 0) > 0 and np.isfinite(sc.get("brier", np.nan)):
                        sc["brier_skill_vs_state_cond"] = 1.0 - sc["brier"] / sc_state["brier"]
                scored[mname] = sc

            # lead check for expansion/shock: logit score > causal P80 before rvol_t > p80
            p_lead = p_logit
            score_p80 = pd.Series(p_lead).expanding(min_periods=50).quantile(0.80).shift(1).to_numpy()
            true_idx = np.where((np.arange(n) >= burn) & (y == 1) & np.isfinite(p_lead) & np.isfinite(score_p80))[0]
            if len(true_idx):
                flagged = p_lead[true_idx] >= score_p80[true_idx]
                vol_already_high = rvol[true_idx] >= p80[true_idx]
                anticipated = flagged & ~vol_already_high
                coincident = flagged & vol_already_high
                scored["lead_analysis"] = {
                    "n_true_events_scored": int(len(true_idx)),
                    "frac_flagged_p80": float(np.mean(flagged)),
                    "frac_anticipated_before_high_rvol": float(np.mean(anticipated)),
                    "frac_flagged_but_rvol_already_high": float(np.mean(coincident)),
                    "note": "Anticipation = logit ≥ causal P80 while current rvol < trailing P80",
                }
            else:
                scored["lead_analysis"] = {"n_true_events_scored": 0}
            event_models[ename] = scored

        h_block["event_forecasts"] = event_models

        # EWMA failure analysis
        m = (np.arange(n) >= burn) & np.isfinite(fail)
        fail_f = fail.astype(float)
        # transition neighborhood: state change at t or t+1
        state_change = np.zeros(n, dtype=bool)
        state_change[1:] = (state[1:] >= 0) & (state[:-1] >= 0) & (state[1:] != state[:-1])
        near_trans = state_change | np.roll(state_change, 1) | np.roll(state_change, -1) | np.roll(state_change, 2) | np.roll(state_change, -2)
        recent_shock = np.zeros(n, dtype=bool)
        recent_shock[1:] = shock[:-1] == 1  # prior bar was shock outcome... use rvol_t >= p99 as recent
        recent_shock = (rvol >= p99) & np.isfinite(p99)

        def fail_rate(mask: np.ndarray) -> Dict[str, float]:
            mm = m & mask
            if mm.sum() < 30:
                return {"n": int(mm.sum())}
            return {"n": int(mm.sum()), "fail_rate": float(np.mean(fail_f[mm]))}

        h_block["ewma_failure_analysis"] = {
            "definition": "top causal quintile of |log(rvol_next/ewma_forecast)|",
            "overall": fail_rate(np.ones(n, dtype=bool)),
            "by_state": {
                "quiet": fail_rate(state == 0),
                "normal": fail_rate(state == 1),
                "active": fail_rate(state == 2),
            },
            "weekend": fail_rate(is_we),
            "weekday": fail_rate(~is_we),
            "near_transition_±2bars": fail_rate(near_trans),
            "not_near_transition": fail_rate(~near_trans),
            "current_rvol_ge_p99": fail_rate(recent_shock),
            "by_hour_block": {
                f"{b0:02d}-{b0+3:02d}UTC": fail_rate((hours >= b0) & (hours < b0 + 4)) for b0 in range(0, 24, 4)
            },
            "chronological_halves": {
                "first": fail_rate(np.arange(n) < n // 2),
                "second": fail_rate(np.arange(n) >= n // 2),
            },
        }
        out["horizons"][hname] = h_block

    return out, terminal


def make_charts(out_dir: Path, report: Dict[str, Any]) -> List[str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    # AUC by population for expansion logit
    pops, aucs = [], []
    for key in ("exploratory", "confirmatory-forward", "confirmatory-backward"):
        b = report["populations"].get(key, {}).get("horizons", {}).get("15m", {})
        ef = b.get("event_forecasts", {}).get("expansion", {}).get("logit", {})
        if "auc" in ef:
            pops.append(key.replace("confirmatory-", "c-"))
            aucs.append(ef["auc"])
    if pops:
        fig, ax = plt.subplots(figsize=(7, 4))
        ax.bar(pops, aucs, color="#2f4f4f")
        ax.axhline(0.5, color="#888", ls="--")
        ax.set_ylim(0, 1)
        ax.set_title("Expansion event AUC — walk-forward logit (15m)")
        p = out_dir / "mvc002_expansion_auc_by_population.png"
        fig.tight_layout()
        fig.savefig(p, dpi=120)
        plt.close(fig)
        paths.append(str(p))

    # dwell times exploratory
    dwell = report["populations"]["exploratory"]["horizons"]["15m"]["state_persistence"]["dwell"]
    names = ["quiet", "normal", "active"]
    means = [dwell[n].get("mean_bars", np.nan) for n in names]
    fig, ax = plt.subplots(figsize=(6, 4))
    ax.bar(names, means, color="#34568B")
    ax.set_title("EXPLORATORY mean dwell (15m bars)")
    ax.set_ylabel("bars")
    p = out_dir / "mvc002_dwell_exploratory.png"
    fig.tight_layout()
    fig.savefig(p, dpi=120)
    plt.close(fig)
    paths.append(str(p))
    return paths


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data-dir", default="/tmp/mvc001_binance_data")
    ap.add_argument("--symbol", default="BTCUSDT")
    ap.add_argument("--out-dir", default=str(ROOT / "research/mvc002/results"))
    ap.add_argument("--chart-dir", default=str(ROOT / "research/mvc002/charts"))
    args = ap.parse_args()
    data_dir = Path(args.data_dir)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    expl = prepare_1m(pd.read_parquet(data_dir / "parquet" / f"{args.symbol}_1m_2024-11_2026-10.parquet"))
    back = prepare_1m(pd.read_parquet(data_dir / "parquet" / f"{args.symbol}_1m_2023-11_2024-10.parquet"))
    fwd = prepare_1m(pd.read_parquet(data_dir / "parquet" / f"{args.symbol}_1m_daily_2026-11-01_2026-12-04.parquet"))

    report: Dict[str, Any] = {
        "predeclaration": "research/mvc002/MVC002_PREDECLARATION_2026-12-05.md",
        "frozen_ewma_lambda": EWMA_FAST,
        "windows": {
            "exploratory": "2024-11-01..2026-10-31",
            "confirmatory-forward": "2026-11-01..2026-12-04",
            "confirmatory-backward": "2023-11-01..2024-10-31",
        },
        "event_definitions": {
            "expansion": f"rvol_next/rvol >= {RATIO_THR} and rvol_next >= trailing P67",
            "contraction": f"rvol_next/rvol <= {1/RATIO_THR} and rvol_next <= trailing P33",
            "shock": "rvol_next >= trailing P99",
        },
        "overlap_handling": {
            "primary": "non-overlapping horizon bars",
            "uncertainty": "day-block bootstrap on Brier squared errors",
        },
        "populations": {},
    }

    expl_res, terminal = evaluate_population("exploratory", expl)
    report["populations"]["exploratory"] = expl_res
    fwd_res, _ = evaluate_population("confirmatory-forward", fwd, warm=terminal)
    report["populations"]["confirmatory-forward"] = fwd_res
    back_res, _ = evaluate_population("confirmatory-backward", back)
    report["populations"]["confirmatory-backward"] = back_res

    # CSV compact
    rows = []
    for pop, pblock in report["populations"].items():
        h = pblock["horizons"].get("15m", {})
        for ename, emodels in h.get("event_forecasts", {}).items():
            for mname, sc in emodels.items():
                if not isinstance(sc, dict) or "brier" not in sc:
                    continue
                rows.append(
                    {
                        "population": pop,
                        "event": ename,
                        "model": mname,
                        "n": sc.get("n"),
                        "n_events": sc.get("n_events"),
                        "base_rate": sc.get("base_rate"),
                        "brier": sc.get("brier"),
                        "brier_skill_vs_base": sc.get("brier_skill_vs_base"),
                        "brier_skill_vs_state_cond": sc.get("brier_skill_vs_state_cond"),
                        "log_loss": sc.get("log_loss"),
                        "auc": sc.get("auc"),
                        "average_precision": sc.get("average_precision"),
                    }
                )
    pd.DataFrame(rows).to_csv(out_dir / "mvc002_event_scores.csv", index=False)

    # persistence summary csv
    prow = []
    for pop, pblock in report["populations"].items():
        for hname in ("5m", "15m", "1h"):
            sp = pblock["horizons"].get(hname, {}).get("state_persistence")
            if not sp:
                continue
            for st, dw in sp["dwell"].items():
                prow.append(
                    {
                        "population": pop,
                        "horizon": hname,
                        "state": st,
                        **{k: dw.get(k) for k in ("n_runs", "mean_bars", "p50_bars", "p90_bars")},
                        "hazard_leave": sp["hazard_leave"].get(st),
                    }
                )
    pd.DataFrame(prow).to_csv(out_dir / "mvc002_state_persistence.csv", index=False)

    charts = make_charts(Path(args.chart_dir), report)
    report["charts"] = charts
    # slim reliability for JSON size - keep first event logit only full; others already compact
    out_json = out_dir / "mvc002_report.json"
    out_json.write_text(json.dumps(report, indent=2, default=str) + "\n")
    print(f"Wrote {out_json} size={out_json.stat().st_size}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
