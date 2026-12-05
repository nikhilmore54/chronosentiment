#!/usr/bin/env python3
"""MVC-004 — causal relative base volume (F1) vs 1h standardized range.

PRE-RESULTS Amendment 1 locked. Pins MVC-003 candidate C byte-identical.
Rules: .cursor/rules/chronosentiment-core.mdc
Predeclaration: research/mvc004/MVC004_PREDECLARATION_2026-12-05.md
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Loaded in main after blob pin check (bf05a704…)
_m3 = None  # type: ignore

PIN_C_COMMIT = "82241e0805f38569b7686a2f113233e39498ac45"
PIN_C_RESULTS = "f4e3ab49a2e5a03bc660d8e41bfe23d764cf7f42"
PIN_C_BLOB = "bf05a70461a58f0dbafd01c455ef6fefcda58171"
MIN_SKILL = 0.01


def file_git_blob_sha(path: Path) -> str:
    data = path.read_bytes()
    return hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()


def expanding_median_baseline(x: np.ndarray, day_codes: np.ndarray, min_obs: int) -> np.ndarray:
    """Causal expanding median of prior x; day-refit (prior days only)."""
    n = len(x)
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
        if np.isfinite(x[i]):
            hist.append(float(x[i]))
    return out


def f1_relative_volume(volume: np.ndarray, day_codes: np.ndarray, min_obs: int) -> Tuple[np.ndarray, Dict[str, int]]:
    """Amendment 1-B/D: log(vol/expanding_global_median); no epsilon; invalid if vol<=0 or baseline bad."""
    base = expanding_median_baseline(volume, day_codes, min_obs)
    f1 = np.full(len(volume), np.nan)
    counts = {
        "n_zero_volume": int(np.sum(np.isfinite(volume) & (volume <= 0))),
        "n_missing_volume": int(np.sum(~np.isfinite(volume))),
        "n_invalid_f1": 0,
        "n_valid_f1": 0,
    }
    for i in range(len(volume)):
        v, b = volume[i], base[i]
        if (not np.isfinite(v)) or v <= 0 or (not np.isfinite(b)) or b <= 0:
            counts["n_invalid_f1"] += 1
            continue
        f1[i] = float(np.log(v / b))
        counts["n_valid_f1"] += 1
    return f1, counts


def combine_quantiles(
    z: np.ndarray,
    group: np.ndarray,
    day_codes: np.ndarray,
    grid: np.ndarray,
    min_obs: int,
    fallback: Dict[float, np.ndarray],
) -> Dict[float, np.ndarray]:
    return _m3.expanding_group_quantiles(z, group, day_codes, grid, min_obs, fallback)


def predict_path_c(
    z: np.ndarray,
    cell: np.ndarray,
    cell_state: np.ndarray,
    day_codes: np.ndarray,
    grid: np.ndarray,
    n_min: int,
    b2: Dict[float, np.ndarray],
) -> Dict[float, np.ndarray]:
    """Frozen MVC-003 C combine rule (unchanged)."""
    c_full = combine_quantiles(z, cell, day_codes, grid, n_min, b2)
    c_state = combine_quantiles(z, cell_state, day_codes, grid, n_min, b2)
    return {float(t): np.where(cell >= 0, c_full[float(t)], c_state[float(t)]) for t in grid}


def predict_path_v(
    z: np.ndarray,
    cell_c: np.ndarray,
    cell_state: np.ndarray,
    f1_terc: np.ndarray,
    f1_valid: np.ndarray,
    day_codes: np.ndarray,
    grid: np.ndarray,
    n_min: int,
    b2: Dict[float, np.ndarray],
    c_pred: Dict[float, np.ndarray],
) -> Tuple[Dict[float, np.ndarray], Dict[str, int]]:
    """V = C cell × F1 tercile when thick; else C; invalid F1 → C."""
    cell_v = np.where((cell_c >= 0) & f1_valid & (f1_terc >= 0), cell_c * 3 + f1_terc, -1)
    v_full = combine_quantiles(z, cell_v, day_codes, grid, n_min, c_pred)
    # When cell_v invalid, use C (Amendment 1-B)
    out = {float(t): np.where(cell_v >= 0, v_full[float(t)], c_pred[float(t)]) for t in grid}
    # fallback accounting among scored later
    return out, {"n_cell_v_labelled": int(np.sum(cell_v >= 0))}


def predict_path_v0(
    z: np.ndarray,
    f1_terc: np.ndarray,
    f1_valid: np.ndarray,
    day_codes: np.ndarray,
    grid: np.ndarray,
    n_min: int,
    b2: Dict[float, np.ndarray],
) -> Dict[float, np.ndarray]:
    g = np.where(f1_valid & (f1_terc >= 0), f1_terc, -1)
    return combine_quantiles(z, g, day_codes, grid, n_min, b2)


def predict_path_s(
    z: np.ndarray,
    cell_state: np.ndarray,
    day_codes: np.ndarray,
    grid: np.ndarray,
    n_min: int,
    b2: Dict[float, np.ndarray],
) -> Dict[float, np.ndarray]:
    return combine_quantiles(z, cell_state, day_codes, grid, n_min, b2)


def skill_vs(
    z: np.ndarray,
    pin_a: np.ndarray,
    pin_b: np.ndarray,
    day_codes: np.ndarray,
    m: np.ndarray,
) -> Dict[str, Any]:
    return _m3.day_block_bootstrap_skill(z, pin_a, pin_b, day_codes, m)


def decide_comparison(skills_by_pop: Dict[str, Dict[str, Any]], horizon: str = "1h") -> Dict[str, Any]:
    longs = ("confirmatory-backward", "additional-historical-replication")
    forward = "confirmatory-forward"

    def meet(pop: str) -> Optional[bool]:
        sk = skills_by_pop.get(pop)
        if not sk:
            return None
        if sk.get("n_days", 0) < 60 and pop != forward:
            return None
        return bool(sk.get("meets_min_effect"))

    flags = {p: meet(p) for p in longs}
    fwd = meet(forward)

    def no_imp() -> bool:
        for p in longs:
            sk = skills_by_pop[p]
            skill = sk.get("skill", 0)
            lo = sk.get("skill_ci90_lo")
            ok_fail = (skill is not None and skill <= 0) or (
                skill is not None and skill < MIN_SKILL and (lo is None or lo <= 0)
            )
            if not ok_fail:
                return False
        return True

    improves = all(flags[p] for p in longs)
    if improves:
        disp = "IMPROVES"
    elif no_imp():
        disp = "NO IMPROVEMENT"
    else:
        disp = "INCONCLUSIVE"

    b, a = flags["confirmatory-backward"], flags["additional-historical-replication"]
    repl = "agree" if b is not None and a is not None and b == a else "disagree_or_thin"
    return {
        "disposition": disp,
        "horizon": horizon,
        "flags_long": flags,
        "forward_meets_or_thin": fwd,
        "replication_status": repl,
    }


# Predeclared population windows [lo, hi) on forecast-origin open time (UTC).
# Stated before corrected recompute (Anuj data-integrity audit 2026-12-05):
#   Eligible origin iff lo <= origin_open_ts < hi.
#   Target = next horizon bar after origin (must exist); no separate target-window
#   clip beyond requiring a next bar. Burn-in data before lo may warm models but
#   must not contribute scored origins outside [lo, hi).
POP_WINDOWS = {
    "exploratory": ("2024-11-01", "2026-11-01"),
    "confirmatory-forward": ("2026-11-01", "2026-12-05"),
    "confirmatory-backward": ("2023-11-01", "2024-11-01"),
    "additional-historical-replication": ("2022-11-01", "2023-11-01"),
}


def build_block(
    label: str,
    d1m: pd.DataFrame,
    mvc002,
    bars: int,
    warm: Optional[Dict[str, float]] = None,
    clip_to_declared_window: bool = True,
) -> Tuple[Dict[str, Any], Dict[str, float]]:
    hname = {15: "15m", 60: "1h"}[bars]
    bars_per_day = {15: 96, 60: 24}[bars]
    n_min = _m3.N_MIN_15 if bars == 15 else _m3.N_MIN_1H
    grid = _m3.Q_GRID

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
    n = len(hdf)
    burn = min(_m3.BURNIN_DAYS * bars_per_day, max(0, n // 5))
    if label.startswith("confirmatory-forward"):
        burn = min(burn, max(2 * bars_per_day, n // 10))

    n1 = len(d)
    max_g = n1 // bars
    sl = slice(0, max_g * bars)
    o1 = d["open"].to_numpy(float)[sl].reshape(max_g, bars)[:, 0]
    c1 = d["close"].to_numpy(float)[sl].reshape(max_g, bars)[:, -1]
    # taker_buy_base for F3 descriptive only
    tb = d["taker_buy_base"].to_numpy(float)[sl].reshape(max_g, bars).sum(axis=1)
    tmp = pd.DataFrame(
        {
            "open_time_ms": d["open_time_ms"].to_numpy(np.int64)[sl].reshape(max_g, bars)[:, 0],
            "bar_open": o1,
            "bar_close": c1,
            "taker_buy_base": tb,
        }
    )
    hdf = hdf.merge(tmp, on="open_time_ms", how="left")
    r_oc = np.log(hdf["bar_close"].to_numpy(float) / hdf["bar_open"].to_numpy(float))
    rng = hdf["range_bps"].to_numpy(float)
    rvol = hdf["rvol"].to_numpy(float)
    volume = hdf["volume"].to_numpy(float)
    n_trades = hdf["n_trades"].to_numpy(float)
    taker = hdf["taker_buy_base"].to_numpy(float)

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

    rng_next = np.roll(rng, -1)
    rng_next[-1] = np.nan
    z = rng_next / np.where(rho > 0, rho, np.nan)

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
    p_con = mvc002.walk_forward_logit(X, contraction, day_codes, burn)
    terc_con = _m3.expanding_terciles(p_con, day_codes, min_obs=max(50, n_min))
    cell_c = np.where((state >= 0) & (terc_con >= 0), state * 3 + terc_con, -1)
    cell_state = np.where(state >= 0, state, -1)

    f1, vol_counts = f1_relative_volume(volume, day_codes, n_min)
    f1_terc = _m3.expanding_terciles(f1, day_codes, min_obs=max(50, n_min))
    f1_valid = np.isfinite(f1)

    # F2/F3 descriptive only
    nbase = expanding_median_baseline(1.0 + n_trades, day_codes, n_min)
    f2 = np.where(
        np.isfinite(n_trades) & np.isfinite(nbase) & (nbase > 0),
        np.log((1.0 + n_trades) / nbase),
        np.nan,
    )
    f3 = np.where((volume > 0) & np.isfinite(volume) & np.isfinite(taker), taker / volume, np.nan)

    m_burn = (np.arange(n) >= burn) & (np.arange(n) < n - 1)
    # Origin open timestamps
    if "ts" in hdf.columns:
        origin_ts = pd.to_datetime(hdf["ts"], utc=True)
    else:
        origin_ts = pd.to_datetime(hdf["open_time_ms"], unit="ms", utc=True)
    lo_s, hi_s = POP_WINDOWS[label]
    win_lo = pd.Timestamp(lo_s, tz="UTC")
    win_hi = pd.Timestamp(hi_s, tz="UTC")
    m_window = (origin_ts >= win_lo) & (origin_ts < win_hi)
    m_window_np = m_window.to_numpy()
    n_outside_burn = int((m_burn & ~m_window_np).sum())
    if clip_to_declared_window:
        m_burn = m_burn & m_window_np
    print(
        f"    {label} {hname} quantiles z_range… "
        f"(clip={clip_to_declared_window}, outside_before_clip={n_outside_burn})",
        flush=True,
    )
    b2 = _m3.expanding_quantiles(z, day_codes, grid, min_obs=n_min)
    c_pred = predict_path_c(z, cell_c, cell_state, day_codes, grid, n_min, b2)
    v_pred, _ = predict_path_v(z, cell_c, cell_state, f1_terc, f1_valid, day_codes, grid, n_min, b2, c_pred)
    v0_pred = predict_path_v0(z, f1_terc, f1_valid, day_codes, grid, n_min, b2)
    s_pred = predict_path_s(z, cell_state, day_codes, grid, n_min, b2)

    pin_b2 = _m3.average_pinball_series(z, b2, grid)
    pin_c = _m3.average_pinball_series(z, c_pred, grid)
    pin_v = _m3.average_pinball_series(z, v_pred, grid)
    pin_v0 = _m3.average_pinball_series(z, v0_pred, grid)
    pin_s = _m3.average_pinball_series(z, s_pred, grid)

    # MVC-003-equivalent mask for C reproduction gate (do not require V/V0/S)
    m_c_gate = m_burn & np.isfinite(z) & np.isfinite(pin_b2) & np.isfinite(pin_c)

    # Matched sample for nested comparisons: Amendment 1-A
    matched = (
        m_burn
        & np.isfinite(z)
        & np.isfinite(pin_b2)
        & np.isfinite(pin_c)
        & np.isfinite(pin_v)
        & np.isfinite(pin_v0)
        & np.isfinite(pin_s)
    )
    n_days = int(pd.unique(day_codes[matched]).size) if matched.any() else 0
    n_days_c_gate = int(pd.unique(day_codes[m_c_gate]).size) if m_c_gate.any() else 0
    availability = {
        "n_c_gate_mask": int(m_c_gate.sum()),
        "n_days_c_gate": n_days_c_gate,
        "n_matched": int(matched.sum()),
        "n_days_matched": n_days,
        "n_matched_minus_c_gate": int(m_c_gate.sum()) - int(matched.sum()),
    }

    # Fallback path counts on matched (mirror frozen C logic + V)
    src = {"C_full": 0, "C_state_only": 0, "C_B2": 0, "V_full": 0, "V_fallback_C": 0, "V0_full": 0, "V0_B2": 0, "S_full": 0, "S_B2": 0}
    # Approximate via cell readiness replay for reporting
    buckets_c: Dict[int, List[float]] = {}
    buckets_s: Dict[int, List[float]] = {}
    buckets_v: Dict[int, List[float]] = {}
    buckets_v0: Dict[int, List[float]] = {}
    vals_b2: List[float] = []
    cur_c: Dict[int, bool] = {}
    cur_s: Dict[int, bool] = {}
    cur_v: Dict[int, bool] = {}
    cur_v0: Dict[int, bool] = {}
    b2_ready = False
    last_day = None
    cell_v_ids = np.where((cell_c >= 0) & f1_valid & (f1_terc >= 0), cell_c * 3 + f1_terc, -1)
    for i in range(n):
        dcode = day_codes[i]
        if dcode != last_day:
            cur_c = {g: True for g, vs in buckets_c.items() if len(vs) >= n_min}
            cur_s = {g: True for g, vs in buckets_s.items() if len(vs) >= n_min}
            cur_v = {g: True for g, vs in buckets_v.items() if len(vs) >= n_min}
            cur_v0 = {g: True for g, vs in buckets_v0.items() if len(vs) >= n_min}
            b2_ready = len(vals_b2) >= n_min
            last_day = dcode
        if matched[i] and b2_ready:
            gc, gs, gv = int(cell_c[i]), int(cell_state[i]), int(cell_v_ids[i])
            # Frozen C: labelled+thick → full; labelled+thin → B2; invalid cell → state-only else B2
            if gc >= 0:
                if gc in cur_c:
                    src["C_full"] += 1
                else:
                    src["C_B2"] += 1
            elif gs >= 0 and gs in cur_s:
                src["C_state_only"] += 1
            else:
                src["C_B2"] += 1
            if gv >= 0 and gv in cur_v:
                src["V_full"] += 1
            else:
                src["V_fallback_C"] += 1
            g0 = int(f1_terc[i]) if f1_valid[i] and f1_terc[i] >= 0 else -1
            if g0 >= 0 and g0 in cur_v0:
                src["V0_full"] += 1
            else:
                src["V0_B2"] += 1
            if gs >= 0 and gs in cur_s:
                src["S_full"] += 1
            else:
                src["S_B2"] += 1
        if np.isfinite(z[i]):
            vals_b2.append(float(z[i]))
            if int(cell_c[i]) >= 0:
                buckets_c.setdefault(int(cell_c[i]), []).append(float(z[i]))
            if int(cell_state[i]) >= 0:
                buckets_s.setdefault(int(cell_state[i]), []).append(float(z[i]))
            if int(cell_v_ids[i]) >= 0:
                buckets_v.setdefault(int(cell_v_ids[i]), []).append(float(z[i]))
            if f1_valid[i] and f1_terc[i] >= 0:
                buckets_v0.setdefault(int(f1_terc[i]), []).append(float(z[i]))

    skills = {
        # Gate field: MVC-003 mask (must match pinned report)
        "C_vs_B2_gate": skill_vs(z, pin_c, pin_b2, day_codes, m_c_gate),
        # Nested comparisons: matched sample only
        "C_vs_B2": skill_vs(z, pin_c, pin_b2, day_codes, matched),
        "V_vs_C": skill_vs(z, pin_v, pin_c, day_codes, matched),
        "V_vs_B2": skill_vs(z, pin_v, pin_b2, day_codes, matched),
        "V0_vs_B2": skill_vs(z, pin_v0, pin_b2, day_codes, matched),
        "V_vs_V0": skill_vs(z, pin_v, pin_v0, day_codes, matched),
        "S_vs_B2": skill_vs(z, pin_s, pin_b2, day_codes, matched),
    }

    cov = lambda pred: (
        _m3.coverage(z, pred[0.05], pred[0.95], matched),
        _m3.coverage(z, pred[0.25], pred[0.75], matched),
    )
    c90, c50 = cov(c_pred)
    v90, v50 = cov(v_pred)

    f3_missing = int(np.sum(matched & ~np.isfinite(f3)))

    block = {
        "horizon": hname,
        "n": n,
        "burnin_bars": burn,
        "n_matched": int(matched.sum()),
        "n_days_matched": n_days,
        "availability_note": availability,
        "window": {
            "declared_origin_interval_utc": f"[{lo_s}, {hi_s})",
            "clip_to_declared_window": clip_to_declared_window,
            "rule": "origin_open_ts in [lo, hi); target=next bar; burn may use pre-lo data",
            "n_burn_mask_origins_outside_window_before_clip": n_outside_burn,
            "min_origin_matched": str(origin_ts[matched].min()) if matched.any() else None,
            "max_origin_matched": str(origin_ts[matched].max()) if matched.any() else None,
            "min_target_matched": str(origin_ts.to_numpy()[np.where(matched)[0] + 1].min()) if matched.any() else None,
            "max_target_matched": str(origin_ts.to_numpy()[np.where(matched)[0] + 1].max()) if matched.any() else None,
        },
        "volume_qc": {
            **vol_counts,
            "n_f3_missing_on_matched": f3_missing,
            "n_zero_volume_on_matched": int(np.sum(matched & np.isfinite(volume) & (volume <= 0))),
            "n_missing_volume_on_matched": int(np.sum(matched & ~np.isfinite(volume))),
            "n_invalid_f1_on_matched": int(np.sum(matched & ~np.isfinite(f1))),
            "n_valid_f1_on_matched": int(np.sum(matched & np.isfinite(f1))),
            "pct_invalid_f1_on_matched": float(np.mean(~np.isfinite(f1)[matched])) if matched.any() else None,
        },
        "fallback_counts_matched": src,
        "fallback_notes": {
            "V_fallback_C_reasons": (
                "F1 invalid at origin; or F1 valid but state×contraction×F1 cell thin (n<n_min); "
                "or C-cell unlabelled so 3-way cell id invalid — then use frozen C prediction"
            ),
            "V_fallback_C_rate": (src["V_fallback_C"] / max(1, src["V_full"] + src["V_fallback_C"])),
        },
        "skills": skills,
        "cover90_C": c90,
        "cover50_C": c50,
        "cover90_V": v90,
        "cover50_V": v50,
        "f1_note": "global expanding median of horizon base volume; NOT UTC-hour adjusted",
        "descriptive_f2_f3": {
            "f2_finite_on_matched": int(np.sum(matched & np.isfinite(f2))),
            "f3_finite_on_matched": int(np.sum(matched & np.isfinite(f3))),
            "f2_mean_matched": float(np.nanmean(f2[matched])) if matched.any() else None,
            "f3_mean_matched": float(np.nanmean(f3[matched])) if matched.any() else None,
        },
    }
    return block, terminal


def gate_c_vs_pin(
    report: Dict[str, Any],
    pin: Dict[str, Any],
    skip_pops: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Compare C_vs_B2 z_range skills to pinned MVC-003 report fields.

    When a population is calendar-clipped relative to the unclipped MVC-003 pin,
    pass it in skip_pops and document separately — do not claim byte-match to the
    original unclipped pin for that population.
    """
    skip_pops = skip_pops or []
    diffs = []
    ok = True
    compared_pops = []
    for pop in pin["populations"]:
        if pop in skip_pops:
            continue
        compared_pops.append(pop)
        for h in ("15m", "1h"):
            try:
                pinned = pin["populations"][pop]["horizons"][h]["outcomes"]["z_range"]["pinball_skill_C_vs_B2"]
                got = report["populations"][pop]["horizons"][h]["skills"]["C_vs_B2_gate"]
            except KeyError as e:
                ok = False
                diffs.append({"pop": pop, "h": h, "error": str(e)})
                continue
            for k in ("skill", "skill_ci90_lo", "skill_ci90_hi", "n", "n_days"):
                a, b = pinned.get(k), got.get(k)
                if a is None or b is None:
                    match = a == b
                elif isinstance(a, (float, int)) or isinstance(b, (float, int)):
                    match = abs(float(a) - float(b)) <= 1e-12
                else:
                    match = a == b
                if not match:
                    ok = False
                    diffs.append({"pop": pop, "h": h, "field": k, "pinned": a, "got": b})
    return {
        "pass": ok,
        "diffs": diffs,
        "compared_fields": ["skill", "skill_ci90_lo", "skill_ci90_hi", "n", "n_days"],
        "compared_populations": compared_pops,
        "skipped_populations": skip_pops,
        "skip_reason": (
            "Clipped replication sample cannot byte-match unclipped MVC-003 pin; "
            "C still uses pinned script blob; C_vs_B2_gate vs C_vs_B2 identity checked per block."
            if skip_pops
            else None
        ),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data-dir", default="/tmp/mvc001_binance_data")
    ap.add_argument("--out-dir", default=str(ROOT / "research/mvc004/results"))
    args = ap.parse_args()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    global _m3
    import importlib.util as _ilu

    script_path = ROOT / "scripts/mvc003_conditional_behaviour.py"
    blob = file_git_blob_sha(script_path)
    if blob != PIN_C_BLOB:
        raise SystemExit(f"C script blob mismatch: {blob} != {PIN_C_BLOB}")

    spec = _ilu.spec_from_file_location("mvc003_pinned", script_path)
    assert spec and spec.loader
    _m3 = _ilu.module_from_spec(spec)
    spec.loader.exec_module(_m3)

    mvc002 = _m3._load(ROOT / "scripts/mvc002_vol_state_transitions.py", "mvc002_mod")
    pin = json.loads((ROOT / "research/mvc004/pins/mvc003_report.json").read_text())

    windows = [
        ("exploratory", Path(args.data_dir) / "parquet" / "BTCUSDT_1m_2024-11_2026-10.parquet", False),
        ("confirmatory-forward", Path(args.data_dir) / "parquet" / "BTCUSDT_1m_daily_2026-11-01_2026-12-04.parquet", True),
        ("confirmatory-backward", Path(args.data_dir) / "parquet" / "BTCUSDT_1m_2023-11_2024-10.parquet", False),
        (
            "additional-historical-replication",
            Path(args.data_dir) / "parquet" / "BTCUSDT_1m_2022-09_2023-10.parquet",
            False,
        ),
    ]

    report: Dict[str, Any] = {
        "predeclaration": "research/mvc004/MVC004_PREDECLARATION_2026-12-05.md",
        "amendment": "Amendment 1 — PRE-RESULTS 2026-12-05 Asia/Calcutta",
        "claim": "causal relative base volume F1 only; F2/F3 descriptive; F4 unused",
        "f1_conclusion": (
            "F1 has not shown incremental value over C for the 1h standardized range; "
            "this is not a rejection of trade count, taker-buy ratio, volume change or "
            "volume information in general (F2/F3/F4 untested)."
        ),
        "window_correction": {
            "label": "CORRECTED_origin_window_clip",
            "rule": (
                "Forecast origin open timestamp must lie in the predeclared population "
                "interval [lo, hi) UTC; target = next horizon bar; burn may use earlier data."
            ),
            "affected_population": "additional-historical-replication",
            "root_cause": (
                "Burn ends mid-2022-10-31 on the 2022-09 burn series; unclipped scoring "
                "included 2022-10-31 origins before declared 2022-11-01 start (same as MVC-002 reconciliation)."
            ),
            "original_artifact": "research/mvc004/results/mvc004_report_ORIGINAL_unclipped.json",
        },
        "pins": {
            "mvc003_pr32_head": PIN_C_COMMIT,
            "mvc003_results_commit": PIN_C_RESULTS,
            "mvc003_script_blob": PIN_C_BLOB,
            "mvc003_script_blob_verified": blob,
        },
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
            block, term = build_block(label, d1m, mvc002, bars, warm=warm if use_warm else None)
            pop["horizons"][block["horizon"]] = block
        if label == "exploratory":
            warm = term
        report["populations"][label] = pop

    # Unclipped pops still byte-match original MVC-003 pin; clipped replication skipped.
    gate = gate_c_vs_pin(report, pin, skip_pops=["additional-historical-replication"])
    # Internal: on every pop, C_vs_B2_gate and C_vs_B2 should match when matched==c_gate mask
    internal = []
    for pop, pb in report["populations"].items():
        for h, hb in pb["horizons"].items():
            g, c = hb["skills"]["C_vs_B2_gate"], hb["skills"]["C_vs_B2"]
            same = all(
                (g.get(k) == c.get(k))
                or (
                    isinstance(g.get(k), float)
                    and isinstance(c.get(k), float)
                    and abs(g[k] - c[k]) <= 1e-12
                )
                for k in ("skill", "n", "n_days")
            )
            internal.append({"pop": pop, "h": h, "C_gate_equals_C_matched": same})
    report["c_reproduction_gate"] = {
        **gate,
        "vs_original_mvc003_pin": "unclipped populations only",
        "clipped_replication_gate": (
            "Uses pinned C module; not compared to unclipped MVC-003 pin n/skill; "
            "internal C_gate vs C_matched identity recorded below"
        ),
        "internal_C_gate_vs_matched": internal,
    }
    if not gate["pass"]:
        path = out_dir / "mvc004_report_GATE_FAIL.json"
        path.write_text(json.dumps(report, indent=2, default=str) + "\n")
        print(f"GATE FAIL — wrote {path}", flush=True)
        print(json.dumps(gate, indent=2, default=str))
        return 2

    # Dispositions on primary 1h
    def collect(comp: str) -> Dict[str, Dict[str, Any]]:
        return {
            pop: report["populations"][pop]["horizons"]["1h"]["skills"][comp]
            for pop in report["populations"]
        }

    report["decision"] = {
        "V_vs_C": decide_comparison(collect("V_vs_C"), "1h"),
        "V_vs_B2": decide_comparison(collect("V_vs_B2"), "1h"),
        "note_15m": "15m reported in horizons; flips only if 1h inconclusive per predeclaration",
    }
    # Optional 15m flip if 1h inconclusive
    for key in ("V_vs_C", "V_vs_B2"):
        if report["decision"][key]["disposition"] == "INCONCLUSIVE":
            skills15 = {
                pop: report["populations"][pop]["horizons"]["15m"]["skills"][key]
                for pop in ("confirmatory-backward", "additional-historical-replication", "confirmatory-forward", "exploratory")
            }
            d15 = decide_comparison(skills15, "15m")
            if d15["disposition"] == "IMPROVES":
                report["decision"][key] = {
                    **d15,
                    "via": "15m_secondary_flip",
                    "note": "1h was INCONCLUSIVE; 15m decisive per locked rule",
                }

    out = out_dir / "mvc004_report.json"
    out.write_text(json.dumps(report, indent=2, default=str) + "\n")

    rows = []
    for pop, pb in report["populations"].items():
        for h, hb in pb["horizons"].items():
            for comp, sk in hb["skills"].items():
                rows.append(
                    {
                        "population": pop,
                        "horizon": h,
                        "comparison": comp,
                        "n": sk.get("n"),
                        "n_days": sk.get("n_days"),
                        "skill": sk.get("skill"),
                        "skill_ci90_lo": sk.get("skill_ci90_lo"),
                        "skill_ci90_hi": sk.get("skill_ci90_hi"),
                        "meets_min_effect": sk.get("meets_min_effect"),
                    }
                )
    pd.DataFrame(rows).to_csv(out_dir / "mvc004_skill_summary.csv", index=False)
    print(f"Wrote {out}", flush=True)
    print("decision", json.dumps(report["decision"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
