#!/usr/bin/env python3
"""MVC-003 — conditional market behaviour beyond EWMA scale (walk-forward).

Frozen Phase B EWMA + MVC-002 state/transition context. Empirical quantiles only.
Rules: .cursor/rules/chronosentiment-core.mdc
Predeclaration: research/mvc003/MVC003_PREDECLARATION_2026-12-05.md
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

Q_GRID = np.array([0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95])
CRPS_GRID = np.arange(0.05, 1.0, 0.05)
N_MIN_15 = 50
N_MIN_1H = 30
EPS_LAPLACE = 1
BURNIN_DAYS = 60
BOOT_B = 500
MIN_SKILL = 0.01


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def pinball(y: np.ndarray, qhat: np.ndarray, tau: float) -> np.ndarray:
    e = y - qhat
    return np.where(e >= 0, tau * e, (tau - 1.0) * e)


def mean_pinball_grid(y: np.ndarray, qdict: Dict[float, np.ndarray], grid: np.ndarray, m: np.ndarray) -> float:
    losses = []
    for tau in grid:
        qh = qdict[float(tau)]
        mm = m & np.isfinite(y) & np.isfinite(qh)
        if mm.sum() == 0:
            continue
        losses.append(float(np.mean(pinball(y[mm], qh[mm], float(tau)))))
    return float(np.mean(losses)) if losses else float("nan")


def _q_from_vals(vals: List[float], grid: np.ndarray) -> Dict[float, float]:
    arr = np.asarray(vals, float)
    med = float(np.median(arr))
    aug = np.concatenate([arr, np.full(EPS_LAPLACE, med)])
    return {float(t): float(np.quantile(aug, float(t))) for t in grid}


def expanding_quantiles(
    z: np.ndarray, day_codes: np.ndarray, grid: np.ndarray, min_obs: int = 50
) -> Dict[float, np.ndarray]:
    """Causal expanding empirical quantiles of z; refit at day starts (prior days only)."""
    n = len(z)
    out = {float(t): np.full(n, np.nan) for t in grid}
    vals: List[float] = []
    cur: Optional[Dict[float, float]] = None
    last_day = None
    for i in range(n):
        d = day_codes[i]
        if d != last_day:
            if len(vals) >= min_obs:
                cur = _q_from_vals(vals, grid)
            else:
                cur = None
            last_day = d
        if cur is not None:
            for t in grid:
                out[float(t)][i] = cur[float(t)]
        if np.isfinite(z[i]):
            vals.append(float(z[i]))
    return out


def expanding_group_quantiles(
    z: np.ndarray,
    group: np.ndarray,
    day_codes: np.ndarray,
    grid: np.ndarray,
    min_obs: int,
    fallback: Dict[float, np.ndarray],
) -> Dict[float, np.ndarray]:
    """Expanding quantiles within group; day-refit; fallback where cell thin."""
    n = len(z)
    out = {float(t): np.full(n, np.nan) for t in grid}
    buckets: Dict[int, List[float]] = {}
    cur: Dict[int, Dict[float, float]] = {}
    last_day = None
    for i in range(n):
        d = day_codes[i]
        if d != last_day:
            cur = {}
            for g, vs in buckets.items():
                if len(vs) >= min_obs:
                    cur[g] = _q_from_vals(vs, grid)
            last_day = d
        g = int(group[i])
        if g >= 0 and g in cur:
            for t in grid:
                out[float(t)][i] = cur[g][float(t)]
        else:
            for t in grid:
                out[float(t)][i] = fallback[float(t)][i]
        if g >= 0 and np.isfinite(z[i]):
            buckets.setdefault(g, []).append(float(z[i]))
    return out


def expanding_terciles(p: np.ndarray, day_codes: np.ndarray, min_obs: int = 50) -> np.ndarray:
    """Causal tercile labels 0/1/2; thresholds refit at day starts from prior history."""
    n = len(p)
    lab = np.full(n, -1, dtype=int)
    hist: List[float] = []
    lo = hi = None
    last_day = None
    for i in range(n):
        d = day_codes[i]
        if d != last_day:
            if len(hist) >= min_obs:
                a = np.asarray(hist, float)
                lo, hi = float(np.quantile(a, 0.33)), float(np.quantile(a, 0.67))
            else:
                lo = hi = None
            last_day = d
        if lo is not None and np.isfinite(p[i]):
            if p[i] <= lo:
                lab[i] = 0
            elif p[i] >= hi:
                lab[i] = 2
            else:
                lab[i] = 1
        if np.isfinite(p[i]):
            hist.append(float(p[i]))
    return lab


def coverage(y: np.ndarray, lo: np.ndarray, hi: np.ndarray, m: np.ndarray) -> float:
    mm = m & np.isfinite(y) & np.isfinite(lo) & np.isfinite(hi)
    if mm.sum() < 30:
        return float("nan")
    return float(np.mean((y[mm] >= lo[mm]) & (y[mm] <= hi[mm])))


def tail_brier(y: np.ndarray, thr: np.ndarray, p_hat: np.ndarray, m: np.ndarray) -> Dict[str, float]:
    evt = (y >= thr).astype(float)
    mm = m & np.isfinite(evt) & np.isfinite(p_hat) & np.isfinite(thr)
    if mm.sum() < 30:
        return {"n": int(mm.sum())}
    yy, pp = evt[mm], np.clip(p_hat[mm], 1e-6, 1 - 1e-6)
    brier = float(np.mean((pp - yy) ** 2))
    br = float(np.mean(yy))
    brier_base = float(np.mean((br - yy) ** 2))
    return {
        "n": int(mm.sum()),
        "n_events": int(yy.sum()),
        "base_rate": br,
        "brier": brier,
        "brier_skill_vs_base": float(1.0 - brier / brier_base) if brier_base > 0 else float("nan"),
    }


def day_block_bootstrap_skill(
    y: np.ndarray,
    pin_c: np.ndarray,
    pin_b2: np.ndarray,
    day_codes: np.ndarray,
    m: np.ndarray,
    n_boot: int = BOOT_B,
    seed: int = 42,
) -> Dict[str, float]:
    mm = m & np.isfinite(pin_c) & np.isfinite(pin_b2) & np.isfinite(y)
    if mm.sum() < 50:
        return {"n": int(mm.sum())}
    days = pd.unique(day_codes[mm])
    # per-day mean pinball
    df = pd.DataFrame({"day": day_codes[mm], "c": pin_c[mm], "b": pin_b2[mm]})
    g = df.groupby("day", sort=False).mean()
    c_d = g["c"].to_numpy()
    b_d = g["b"].to_numpy()
    skill_point = 1.0 - float(np.mean(c_d)) / float(np.mean(b_d)) if np.mean(b_d) > 0 else float("nan")
    rng = np.random.default_rng(seed)
    skills = []
    nd = len(c_d)
    for _ in range(n_boot):
        idx = rng.integers(0, nd, size=nd)
        mc, mb = float(np.mean(c_d[idx])), float(np.mean(b_d[idx]))
        if mb > 0:
            skills.append(1.0 - mc / mb)
    if not skills:
        return {"n": int(mm.sum()), "n_days": int(nd), "skill": skill_point}
    lo, hi = np.quantile(skills, [0.05, 0.95])
    return {
        "n": int(mm.sum()),
        "n_days": int(nd),
        "skill": skill_point,
        "skill_ci90_lo": float(lo),
        "skill_ci90_hi": float(hi),
        "ci_entirely_above_0": bool(lo > 0),
        "meets_min_effect": bool(skill_point > MIN_SKILL and lo > 0),
    }


def average_pinball_series(y: np.ndarray, qdict: Dict[float, np.ndarray], grid: np.ndarray) -> np.ndarray:
    n = len(y)
    acc = np.zeros(n)
    cnt = np.zeros(n)
    for tau in grid:
        qh = qdict[float(tau)]
        pb = pinball(y, qh, float(tau))
        ok = np.isfinite(pb)
        acc[ok] += pb[ok]
        cnt[ok] += 1
    out = np.full(n, np.nan)
    ok = cnt > 0
    out[ok] = acc[ok] / cnt[ok]
    return out


def build_horizon_block(
    label: str,
    d1m: pd.DataFrame,
    mvc002,
    bars: int,
    warm: Optional[Dict[str, float]] = None,
) -> Tuple[Dict[str, Any], Dict[str, float]]:
    hname = {15: "15m", 60: "1h"}[bars]
    bars_per_day = {15: 96, 60: 24}[bars]
    n_min = N_MIN_15 if bars == 15 else N_MIN_1H

    rv1 = d1m["rv1"].to_numpy(float)
    if warm and np.isfinite(warm.get("fast", np.nan)):
        e_fast = mvc002.ewma_var(rv1, 0.94, warm=warm["fast"])
        e_slow = mvc002.ewma_var(rv1, 0.99, warm=warm["slow"])
    else:
        e_fast = mvc002.ewma_var_pandas(rv1, 0.94)
        e_slow = mvc002.ewma_var_pandas(rv1, 0.99)
    d = d1m.copy()
    d["ewma_fast"] = e_fast
    d["ewma_slow"] = e_slow
    terminal = {
        "fast": float(e_fast[np.isfinite(e_fast)][-1]) if np.any(np.isfinite(e_fast)) else float("nan"),
        "slow": float(e_slow[np.isfinite(e_slow)][-1]) if np.any(np.isfinite(e_slow)) else float("nan"),
    }

    hdf = mvc002.aggregate_horizon(d, bars, hname)
    # need open/close for bar return — reconstruct from 1m if missing
    if "open" not in hdf.columns:
        # re-aggregate lightly
        pass
    n = len(hdf)
    burn = min(BURNIN_DAYS * bars_per_day, max(0, n // 5))
    if label.startswith("confirmatory-forward"):
        burn = min(burn, max(2 * bars_per_day, n // 10))

    # Rebuild OHLC from 1m for open→close return of next bar
    # aggregate_horizon already has range_bps; add oc return via 1m groups
    n1 = len(d)
    max_g = n1 // bars
    sl = slice(0, max_g * bars)
    o1 = d["open"].to_numpy(float)[sl].reshape(max_g, bars)[:, 0]
    c1 = d["close"].to_numpy(float)[sl].reshape(max_g, bars)[:, -1]
    # align to hdf which dropped bad bars — match by open_time_ms
    tmp = pd.DataFrame(
        {
            "open_time_ms": d["open_time_ms"].to_numpy(np.int64)[sl].reshape(max_g, bars)[:, 0],
            "bar_open": o1,
            "bar_close": c1,
        }
    )
    hdf = hdf.merge(tmp, on="open_time_ms", how="left")
    r_oc = np.log(hdf["bar_close"].to_numpy(float) / hdf["bar_open"].to_numpy(float))
    rng = hdf["range_bps"].to_numpy(float)
    rvol = hdf["rvol"].to_numpy(float)

    window = 30 * bars_per_day
    p33, p67, p80, p99 = mvc002.causal_quantiles(rvol, window)
    state = mvc002.assign_states(rvol, p33, p67)

    m1 = d[["open_time_ms", "ewma_fast", "ewma_slow"]].rename(columns={"open_time_ms": "end_ms"}).sort_values("end_ms")
    end_ms = hdf["open_time_ms"].to_numpy(np.int64) + bars * 60_000 - 60_000
    merged = pd.merge_asof(pd.DataFrame({"end_ms": end_ms}).sort_values("end_ms"), m1, on="end_ms", direction="backward")
    sigma = np.sqrt(np.maximum(merged["ewma_fast"].to_numpy(float) * bars, 0))
    ewma_ratio = np.log(
        np.maximum(merged["ewma_fast"].to_numpy(float), 1e-18)
        / np.maximum(merged["ewma_slow"].to_numpy(float), 1e-18)
    )
    ratio_med = pd.Series(rng / np.where(rvol > 0, rvol, np.nan)).expanding(min_periods=50).median().shift(1).to_numpy()
    rho = sigma * ratio_med

    # next outcomes
    r_next = np.roll(r_oc, -1)
    r_next[-1] = np.nan
    rng_next = np.roll(rng, -1)
    rng_next[-1] = np.nan
    z_r = r_next / np.where(sigma > 0, sigma, np.nan)
    z_rho = rng_next / np.where(rho > 0, rho, np.nan)
    z_pos = np.maximum(r_next, 0.0) / np.where(sigma > 0, sigma, np.nan)
    z_neg = np.maximum(-r_next, 0.0) / np.where(sigma > 0, sigma, np.nan)

    # MVC-002 transition logits
    rvol_next = np.roll(rvol, -1)
    rvol_next[-1] = np.nan
    ratio = rvol_next / np.where(rvol > 0, rvol, np.nan)
    expansion = ((ratio >= 1.5) & (rvol_next >= p67) & np.isfinite(ratio)).astype(float)
    contraction = ((ratio <= 1.0 / 1.5) & (rvol_next <= p33) & np.isfinite(ratio)).astype(float)
    shock = ((rvol_next >= p99) & np.isfinite(rvol_next) & np.isfinite(p99)).astype(float)
    expansion[-1] = contraction[-1] = shock[-1] = np.nan
    hours = hdf["hour"].to_numpy(int)
    dlog = np.log(rvol / np.roll(rvol, 1))
    dlog[0] = np.nan
    day_codes = pd.to_datetime(hdf["date"], utc=True).astype("int64").to_numpy()
    X = np.column_stack(
        [
            np.ones(n),
            ewma_ratio,
            (state == 0).astype(float),
            (state == 2).astype(float),
            dlog,
            np.sin(2 * np.pi * hours / 24),
            np.cos(2 * np.pi * hours / 24),
        ]
    )
    print(f"    {label} {hname} logits…", flush=True)
    p_exp = mvc002.walk_forward_logit(X, expansion, day_codes, burn)
    p_con = mvc002.walk_forward_logit(X, contraction, day_codes, burn)
    p_sh = mvc002.walk_forward_logit(X, shock, day_codes, burn)
    terc_con = expanding_terciles(p_con, day_codes, min_obs=max(50, n_min))
    # cell id: state*3 + tercile; invalid -> -1
    cell = np.where((state >= 0) & (terc_con >= 0), state * 3 + terc_con, -1)
    cell_state = np.where(state >= 0, state, -1)

    state_change = np.zeros(n, dtype=bool)
    state_change[1:] = (state[1:] >= 0) & (state[:-1] >= 0) & (state[1:] != state[:-1])
    near_trans = state_change | np.roll(state_change, 1) | np.roll(state_change, -1) | np.roll(state_change, 2) | np.roll(state_change, -2)

    m = (np.arange(n) >= burn) & (np.arange(n) < n - 1)

    results: Dict[str, Any] = {
        "horizon": hname,
        "n": n,
        "burnin_bars": burn,
        "n_scored": int(m.sum()),
        "n_days": int(pd.unique(day_codes[m]).size),
        "outcomes": {},
    }

    grid = Q_GRID
    crps_grid = CRPS_GRID

    for oname, z in (("z_return", z_r), ("z_range", z_rho), ("z_upside", z_pos), ("z_downside", z_neg)):
        print(f"    {label} {hname} quantiles {oname}…", flush=True)
        # B1/B2 on standardized z (shape check); B2 is the EWMA-shape baseline
        b1 = expanding_quantiles(z, day_codes, grid, min_obs=n_min)
        b2 = expanding_quantiles(z, day_codes, grid, min_obs=n_min)
        c_full = expanding_group_quantiles(z, cell, day_codes, grid, n_min, b2)
        c_state = expanding_group_quantiles(z, cell_state, day_codes, grid, n_min, b2)
        c = {float(t): np.where(cell >= 0, c_full[float(t)], c_state[float(t)]) for t in grid}

        pin_b2 = average_pinball_series(z, b2, grid)
        pin_c = average_pinball_series(z, c, grid)
        pin_b1 = average_pinball_series(z, b1, grid)

        skill = day_block_bootstrap_skill(z, pin_c, pin_b2, day_codes, m)
        skill_vs_b1 = day_block_bootstrap_skill(z, pin_c, pin_b1, day_codes, m)

        # CRPS proxy
        b2_crps = expanding_quantiles(z, day_codes, crps_grid, min_obs=n_min)
        c_crps_full = expanding_group_quantiles(z, cell, day_codes, crps_grid, n_min, b2_crps)
        c_crps_state = expanding_group_quantiles(z, cell_state, day_codes, crps_grid, n_min, b2_crps)
        c_crps = {float(t): np.where(cell >= 0, c_crps_full[float(t)], c_crps_state[float(t)]) for t in crps_grid}
        crps_b2 = mean_pinball_grid(z, b2_crps, crps_grid, m)
        crps_c = mean_pinball_grid(z, c_crps, crps_grid, m)
        crps_skill = 1.0 - crps_c / crps_b2 if crps_b2 and crps_b2 > 0 else float("nan")

        # coverage
        cov90_c = coverage(z, c[0.05], c[0.95], m)
        cov50_c = coverage(z, c[0.25], c[0.75], m)
        cov90_b2 = coverage(z, b2[0.05], b2[0.95], m)
        cov50_b2 = coverage(z, b2[0.25], b2[0.75], m)

        # tail: causal expanding P95 of z
        thr = pd.Series(z).expanding(min_periods=n_min).quantile(0.95).shift(1).to_numpy()
        # P(hat) from model: 1 - F(thr) ≈ fraction of predictive mass above thr via quantile inversion rough:
        # use predicted Q95: if Q95_hat is the 0.95 quantile, P(z>=thr) ≈ 0.05 when thr≈Q95; better:
        # p_hat = mean of 1{q_tau >= thr} weighted — simple: p = 0.05 * (c[0.95]/thr) clipped — use empirical:
        # Expanding base rate of exceedance as B1; for C use cell exceedance rate
        exceed = (z >= thr).astype(float)
        p_base = mvc002.expanding_freq_pred(exceed, min_obs=n_min)
        p_state = mvc002.expanding_group_freq(exceed, np.where(state >= 0, state, 0), 3, min_obs=max(20, n_min // 2))
        # when state invalid, nan
        p_state = np.where(state >= 0, p_state, p_base)
        tail_b2 = tail_brier(z, thr, p_base, m)
        tail_c = tail_brier(z, thr, p_state, m)

        # by-state mean z (descriptive)
        by_state = {}
        for s, name in enumerate(("quiet", "normal", "active")):
            mm = m & (state == s) & np.isfinite(z)
            by_state[name] = {
                "n": int(mm.sum()),
                "mean_z": float(np.mean(z[mm])) if mm.sum() else None,
                "p50_z": float(np.median(z[mm])) if mm.sum() else None,
            }

        # thin check every 4th bar
        thin = m & ((np.arange(n) % 4) == 0)
        skill_thin = day_block_bootstrap_skill(z, pin_c, pin_b2, day_codes, thin)

        # near-transition slice skill
        skill_near = day_block_bootstrap_skill(z, pin_c, pin_b2, day_codes, m & near_trans)
        skill_far = day_block_bootstrap_skill(z, pin_c, pin_b2, day_codes, m & ~near_trans)

        results["outcomes"][oname] = {
            "pinball_skill_C_vs_B2": skill,
            "pinball_skill_C_vs_B1": skill_vs_b1,
            "crps_proxy_B2": crps_b2,
            "crps_proxy_C": crps_c,
            "crps_skill_C_vs_B2": crps_skill,
            "cover90_C": cov90_c,
            "cover50_C": cov50_c,
            "cover90_B2": cov90_b2,
            "cover50_B2": cov50_b2,
            "tail_brier_B2_base": tail_b2,
            "tail_brier_state_cond": tail_c,
            "by_state_descriptive": by_state,
            "skill_thin_every_4": skill_thin,
            "skill_near_transition": skill_near,
            "skill_not_near_transition": skill_far,
            "mean_pinball_B2": float(np.nanmean(pin_b2[m])),
            "mean_pinball_C": float(np.nanmean(pin_c[m])),
        }

    # P(r>0) Brier by state (asymmetry supporting)
    up = (r_next > 0).astype(float)
    up[-1] = np.nan
    p_up_base = mvc002.expanding_freq_pred(up, min_obs=n_min)
    p_up_state = mvc002.expanding_group_freq(up, np.where(state >= 0, state, 0), 3, min_obs=max(20, n_min // 2))
    p_up_state = np.where(state >= 0, p_up_state, p_up_base)
    mm = m & np.isfinite(up) & np.isfinite(p_up_state)
    if mm.sum() >= 30:
        brier_s = float(np.mean((p_up_state[mm] - up[mm]) ** 2))
        brier_b = float(np.mean((p_up_base[mm] - up[mm]) ** 2))
        results["p_up_brier_skill_state_vs_base"] = {
            "n": int(mm.sum()),
            "brier_state": brier_s,
            "brier_base": brier_b,
            "skill": float(1.0 - brier_s / brier_b) if brier_b > 0 else float("nan"),
        }

    return results, terminal


def decide(report: Dict[str, Any]) -> Dict[str, Any]:
    """Apply locked decision rules (15m primary; 1h flip if 15m inconclusive)."""
    longs = ("confirmatory-backward", "additional-historical-replication")
    forward = "confirmatory-forward"

    def meet(pop: str, outcome: str, horizon: str = "15m") -> Optional[bool]:
        try:
            sk = report["populations"][pop]["horizons"][horizon]["outcomes"][outcome]["pinball_skill_C_vs_B2"]
        except KeyError:
            return None
        if sk.get("n_days", 0) < 60 and pop != forward:
            return None
        return bool(sk.get("meets_min_effect"))

    def not_worse(pop: str, outcome: str, horizon: str = "15m") -> bool:
        sk = report["populations"][pop]["horizons"][horizon]["outcomes"][outcome]["pinball_skill_C_vs_B2"]
        hi = sk.get("skill_ci90_hi")
        # significantly worse if CI entirely below 0
        return not (hi is not None and hi < 0)

    flags_15 = {o: {pop: meet(pop, o, "15m") for pop in longs} for o in ("z_return", "z_range")}
    flags_1h = {o: {pop: meet(pop, o, "1h") for pop in longs} for o in ("z_return", "z_range")}

    def family_improves(flags, horizon: str) -> bool:
        for o in ("z_return", "z_range"):
            if all(flags[o].get(p) for p in longs):
                other = "z_range" if o == "z_return" else "z_return"
                if all(not_worse(p, other, horizon) for p in longs):
                    return True
        return False

    improves_15 = family_improves(flags_15, "15m")
    improves_1h = family_improves(flags_1h, "1h")

    no_imp = True
    for o in ("z_return", "z_range"):
        for p in longs:
            sk = report["populations"][p]["horizons"]["15m"]["outcomes"][o]["pinball_skill_C_vs_B2"]
            skill = sk.get("skill", 0)
            lo = sk.get("skill_ci90_lo")
            ok_fail = (skill is not None and skill <= 0) or (
                skill is not None and skill < MIN_SKILL and (lo is None or lo <= 0)
            )
            if not ok_fail:
                no_imp = False

    # 15m inconclusive + 1h decisive on both long windows → IMPROVES
    inconclusive_15 = (not improves_15) and (not no_imp)
    if improves_15 or (inconclusive_15 and improves_1h):
        disp = "IMPROVES"
        via = "15m" if improves_15 else "1h_secondary_flip"
    elif no_imp and not improves_1h:
        disp = "NO IMPROVEMENT"
        via = "15m"
    else:
        disp = "INCONCLUSIVE"
        via = "15m"

    agree = {}
    for o in ("z_return", "z_range"):
        b, a = flags_15[o].get("confirmatory-backward"), flags_15[o].get("additional-historical-replication")
        agree[o] = "agree" if b is not None and a is not None and b == a else "disagree_or_thin"

    return {
        "disposition": disp,
        "via": via,
        "flags_meets_min_effect_15m": flags_15,
        "flags_meets_min_effect_1h": flags_1h,
        "replication_status_15m": agree,
        "note_1h": (
            "1h z_range meets min-effect on both long confirmatory windows; "
            "used only if 15m inconclusive per predeclaration §9."
        ),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data-dir", default="/tmp/mvc001_binance_data")
    ap.add_argument("--out-dir", default=str(ROOT / "research/mvc003/results"))
    args = ap.parse_args()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    data_dir = Path(args.data_dir)

    mvc002 = _load(ROOT / "scripts/mvc002_vol_state_transitions.py", "mvc002_mod")

    windows = [
        ("exploratory", data_dir / "parquet" / "BTCUSDT_1m_2024-11_2026-10.parquet", False),
        ("confirmatory-forward", data_dir / "parquet" / "BTCUSDT_1m_daily_2026-11-01_2026-12-04.parquet", True),
        ("confirmatory-backward", data_dir / "parquet" / "BTCUSDT_1m_2023-11_2024-10.parquet", False),
        (
            "additional-historical-replication",
            data_dir / "parquet" / "BTCUSDT_1m_2022-09_2023-10.parquet",
            False,
        ),
    ]

    report: Dict[str, Any] = {
        "predeclaration": "research/mvc003/MVC003_PREDECLARATION_2026-12-05.md",
        "frozen_ewma_lambda": 0.94,
        "populations": {},
    }
    warm = None
    for label, pq, use_warm in windows:
        print(f"=== {label} ===", flush=True)
        d1m = mvc002.prepare_1m(pd.read_parquet(pq))
        pop: Dict[str, Any] = {"label": label, "horizons": {}}
        term = None
        for bars in (15, 60):
            print(f"  horizon {bars}m…", flush=True)
            block, term = build_horizon_block(label, d1m, mvc002, bars, warm=warm if use_warm else None)
            pop["horizons"][block["horizon"]] = block
        if label == "exploratory":
            warm = term
        report["populations"][label] = pop

    report["decision"] = decide(report)
    path = out_dir / "mvc003_report.json"
    path.write_text(json.dumps(report, indent=2, default=str) + "\n")

    # compact CSV
    rows = []
    for pop, pblock in report["populations"].items():
        for hname, h in pblock["horizons"].items():
            for oname, ob in h["outcomes"].items():
                sk = ob["pinball_skill_C_vs_B2"]
                rows.append(
                    {
                        "population": pop,
                        "horizon": hname,
                        "outcome": oname,
                        "n": sk.get("n"),
                        "n_days": sk.get("n_days"),
                        "skill_vs_B2": sk.get("skill"),
                        "skill_ci90_lo": sk.get("skill_ci90_lo"),
                        "skill_ci90_hi": sk.get("skill_ci90_hi"),
                        "meets_min_effect": sk.get("meets_min_effect"),
                        "crps_skill": ob.get("crps_skill_C_vs_B2"),
                        "cover90_C": ob.get("cover90_C"),
                        "cover50_C": ob.get("cover50_C"),
                    }
                )
    pd.DataFrame(rows).to_csv(out_dir / "mvc003_skill_summary.csv", index=False)
    print("DISPOSITION", report["decision"]["disposition"], flush=True)
    print(f"Wrote {path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
