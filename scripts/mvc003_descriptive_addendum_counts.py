#!/usr/bin/env python3
"""MVC-003 DESCRIPTIVE ADDENDUM — fallback-path counts only.

Replays the *frozen* candidate construction in scripts/mvc003_conditional_behaviour.py
to count how often C used full state×contraction-tercile vs state-only vs global B2.
Does not refit scores, does not rewrite mvc003_report.json / mvc003_skill_summary.csv.

Rules: .cursor/rules/chronosentiment-core.mdc
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

mvc003 = importlib.util.spec_from_file_location(
    "mvc003_cb", ROOT / "scripts/mvc003_conditional_behaviour.py"
)
assert mvc003 and mvc003.loader
mod = importlib.util.module_from_spec(mvc003)
mvc003.loader.exec_module(mod)


def classify_sources(
    z: np.ndarray,
    cell: np.ndarray,
    cell_state: np.ndarray,
    day_codes: np.ndarray,
    min_obs: int,
    score_m: np.ndarray,
) -> Dict[str, int]:
    """Mirror frozen expanding_group_quantiles + C combine rule (cell→c_full else c_state; both fall back to B2)."""
    n = len(z)
    buckets_full: Dict[int, List[float]] = {}
    buckets_state: Dict[int, List[float]] = {}
    cur_full: Dict[int, bool] = {}
    cur_state: Dict[int, bool] = {}
    last_day = None
    # B2 readiness (global expanding min_obs)
    vals_b2: List[float] = []
    b2_ready = False

    counts = {
        "n_scored_mask": 0,
        "full_state_x_contraction_tercile": 0,
        "fallback_state_only": 0,
        "fallback_global_B2": 0,
        "unscored_B2_not_ready": 0,
    }

    for i in range(n):
        d = day_codes[i]
        if d != last_day:
            cur_full = {g: True for g, vs in buckets_full.items() if len(vs) >= min_obs}
            cur_state = {g: True for g, vs in buckets_state.items() if len(vs) >= min_obs}
            b2_ready = len(vals_b2) >= min_obs
            last_day = d

        if score_m[i] and np.isfinite(z[i]):
            counts["n_scored_mask"] += 1
            if not b2_ready:
                counts["unscored_B2_not_ready"] += 1
            else:
                g = int(cell[i])
                gs = int(cell_state[i])
                if g >= 0:
                    if g in cur_full:
                        counts["full_state_x_contraction_tercile"] += 1
                    else:
                        # Frozen code: c_full falls back directly to B2 (not state-only).
                        counts["fallback_global_B2"] += 1
                else:
                    if gs >= 0 and gs in cur_state:
                        counts["fallback_state_only"] += 1
                    else:
                        counts["fallback_global_B2"] += 1

        if np.isfinite(z[i]):
            vals_b2.append(float(z[i]))
            g = int(cell[i])
            gs = int(cell_state[i])
            if g >= 0:
                buckets_full.setdefault(g, []).append(float(z[i]))
            if gs >= 0:
                buckets_state.setdefault(gs, []).append(float(z[i]))

    scored = (
        counts["full_state_x_contraction_tercile"]
        + counts["fallback_state_only"]
        + counts["fallback_global_B2"]
    )
    counts["n_with_prediction"] = scored
    if scored:
        counts["pct_full"] = counts["full_state_x_contraction_tercile"] / scored
        counts["pct_state_only"] = counts["fallback_state_only"] / scored
        counts["pct_global_B2"] = counts["fallback_global_B2"] / scored
    return counts


def build_cells_and_count(
    label: str,
    d1m: pd.DataFrame,
    mvc002,
    bars: int,
    warm: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    hname = {15: "15m", 60: "1h"}[bars]
    bars_per_day = {15: 96, 60: 24}[bars]
    n_min = mod.N_MIN_15 if bars == 15 else mod.N_MIN_1H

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
    burn = min(mod.BURNIN_DAYS * bars_per_day, max(0, n // 5))
    if label.startswith("confirmatory-forward"):
        burn = min(burn, max(2 * bars_per_day, n // 10))

    n1 = len(d)
    max_g = n1 // bars
    sl = slice(0, max_g * bars)
    o1 = d["open"].to_numpy(float)[sl].reshape(max_g, bars)[:, 0]
    c1 = d["close"].to_numpy(float)[sl].reshape(max_g, bars)[:, -1]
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

    r_next = np.roll(r_oc, -1)
    r_next[-1] = np.nan
    rng_next = np.roll(rng, -1)
    rng_next[-1] = np.nan
    z_r = r_next / np.where(sigma > 0, sigma, np.nan)
    z_rho = rng_next / np.where(rho > 0, rho, np.nan)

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
    terc_con = mod.expanding_terciles(p_con, day_codes, min_obs=max(50, n_min))
    cell = np.where((state >= 0) & (terc_con >= 0), state * 3 + terc_con, -1)
    cell_state = np.where(state >= 0, state, -1)
    m = (np.arange(n) >= burn) & (np.arange(n) < n - 1)

    # Fallback thickness depends on z history in cells; verify z_return ≈ z_range.
    out = {
        "horizon": hname,
        "n_min": n_min,
        "n_days": int(pd.unique(day_codes[m]).size),
        "n_mask": int(m.sum()),
        "note_frozen_path": (
            "When state×tercile cell is labelled but thin, frozen C falls back to global B2 "
            "directly (not state-only). State-only is used only when the cell id is invalid "
            "(missing state or contraction tercile) but state alone is available and thick."
        ),
        "by_outcome": {},
    }
    for oname, z in (("z_return", z_r), ("z_range", z_rho)):
        c = classify_sources(z, cell, cell_state, day_codes, n_min, m)
        out["by_outcome"][oname] = c
    return out, terminal


def main() -> int:
    data_dir = Path("/tmp/mvc001_binance_data")
    out_path = ROOT / "research/mvc003/results/mvc003_descriptive_addendum_fallback_counts.json"
    mvc002 = mod._load(ROOT / "scripts/mvc002_vol_state_transitions.py", "mvc002_mod")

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
        "label": "MVC-003 DESCRIPTIVE ADDENDUM — candidate C prediction-source counts",
        "frozen_script": "scripts/mvc003_conditional_behaviour.py",
        "does_not_alter": [
            "research/mvc003/results/mvc003_report.json",
            "research/mvc003/results/mvc003_skill_summary.csv",
        ],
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
            block, term = build_cells_and_count(label, d1m, mvc002, bars, warm=warm if use_warm else None)
            pop["horizons"][block["horizon"]] = block
        if label == "exploratory":
            warm = term
        report["populations"][label] = pop

    out_path.write_text(json.dumps(report, indent=2, default=str) + "\n")
    print(f"Wrote {out_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
