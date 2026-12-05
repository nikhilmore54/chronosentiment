#!/usr/bin/env python3
"""Minimal volatility-intelligence research output (descriptive only).

Packages frozen MVC-001 Phase B magnitude + MVC-002 transition/reliability layers
into a compact per-origin 15m table. No new thresholds/models/direction/triggers.
Rules: .cursor/rules/chronosentiment-core.mdc
"""

from __future__ import annotations

import argparse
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

STATE_NAMES = {0: "quiet", 1: "normal", 2: "active"}
TOL = 1e-6


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _expanding_leave_hazard(state: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Causal expanding P(leave | current state) and current run length."""
    n = len(state)
    hazard = np.full(n, np.nan)
    run_len = np.zeros(n, dtype=int)
    stay = np.zeros(3)
    leave = np.zeros(3)
    cur_s = -1
    cur_len = 0
    for i in range(n):
        s = int(state[i])
        if s < 0:
            cur_s = -1
            cur_len = 0
            continue
        if s == cur_s:
            cur_len += 1
        else:
            if cur_s >= 0 and i > 0:
                leave[cur_s] += 1.0
            cur_s = s
            cur_len = 1
            if i > 0 and int(state[i - 1]) == s:
                pass
            elif i > 0 and int(state[i - 1]) >= 0 and int(state[i - 1]) != s:
                # transition already counted as leave of previous when we left it
                pass
        run_len[i] = cur_len
        # before observing whether we stay at next step, hazard uses prior counts
        tot = stay[s] + leave[s]
        if tot >= 30:
            hazard[i] = leave[s] / tot
        # update stay/leave using step i-1 -> i when both valid (for next origins)
        if i > 0:
            a = int(state[i - 1])
            b = int(state[i])
            if a >= 0 and b >= 0:
                if a == b:
                    stay[a] += 1.0
                else:
                    leave[a] += 1.0
    return hazard, run_len


def _pi_bands(y: np.ndarray, f: np.ndarray) -> Dict[str, np.ndarray]:
    y_next = np.roll(y, -1)
    y_next[-1] = np.nan
    e_std = (y_next - f) / np.where(f > 0, f, np.nan)
    q25 = pd.Series(e_std).expanding(min_periods=50).quantile(0.25).shift(1).to_numpy()
    q75 = pd.Series(e_std).expanding(min_periods=50).quantile(0.75).shift(1).to_numpy()
    q05 = pd.Series(e_std).expanding(min_periods=50).quantile(0.05).shift(1).to_numpy()
    q95 = pd.Series(e_std).expanding(min_periods=50).quantile(0.95).shift(1).to_numpy()
    return {
        "y_next": y_next,
        "pi50_lo": f * (1.0 + q25),
        "pi50_hi": f * (1.0 + q75),
        "pi90_lo": f * (1.0 + q05),
        "pi90_hi": f * (1.0 + q95),
    }


def build_population(
    label: str,
    d1m: pd.DataFrame,
    mvc002,
    phase_b,
    warm: Optional[Dict[str, float]] = None,
) -> Tuple[pd.DataFrame, Dict[str, Any], Dict[str, float]]:
    bars = 15
    bars_per_day = 96
    # EWMA on 1m (Phase B / MVC-002)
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

    hdf = mvc002.aggregate_horizon(d, bars, "15m")
    # ensure range_bps present (mvc002 aggregate may omit — rebuild via phase_b if needed)
    if "range_bps" not in hdf.columns:
        hdf = phase_b.aggregate_horizon(d, bars, "15m")
        # attach ewma via merge_asof path below using d

    n = len(hdf)
    burn = min(60 * bars_per_day, max(0, n // 5))
    if label.startswith("confirmatory-forward"):
        burn = min(burn, max(2 * bars_per_day, n // 10))

    rvol = hdf["rvol"].to_numpy(float)
    y_range = hdf["range_bps"].to_numpy(float)
    hours = hdf["hour"].to_numpy(int)
    is_we = hdf["is_weekend"].to_numpy(bool)
    window = 30 * bars_per_day
    p33, p67, p80, p99 = mvc002.causal_quantiles(rvol, window)
    state = mvc002.assign_states(rvol, p33, p67)
    persist_block = mvc002.dwell_and_transitions(state)
    leave_haz, run_len = _expanding_leave_hazard(state)

    # events
    rvol_next = np.roll(rvol, -1)
    rvol_next[-1] = np.nan
    ratio = rvol_next / np.where(rvol > 0, rvol, np.nan)
    expansion = ((ratio >= 1.5) & (rvol_next >= p67) & np.isfinite(ratio)).astype(float)
    contraction = ((ratio <= 1.0 / 1.5) & (rvol_next <= p33) & np.isfinite(ratio)).astype(float)
    shock = ((rvol_next >= p99) & np.isfinite(rvol_next) & np.isfinite(p99)).astype(float)
    expansion[-1] = contraction[-1] = shock[-1] = np.nan

    m1 = d[["open_time_ms", "ewma_fast", "ewma_slow"]].rename(columns={"open_time_ms": "end_ms"}).sort_values("end_ms")
    end_ms = hdf["open_time_ms"].to_numpy(np.int64) + bars * 60_000 - 60_000
    merged = pd.merge_asof(pd.DataFrame({"end_ms": end_ms}).sort_values("end_ms"), m1, on="end_ms", direction="backward")
    ewma_h = np.sqrt(np.maximum(merged["ewma_fast"].to_numpy(float) * bars, 0))
    ewma_ratio = np.log(
        np.maximum(merged["ewma_fast"].to_numpy(float), 1e-18)
        / np.maximum(merged["ewma_slow"].to_numpy(float), 1e-18)
    )
    # range mapped
    rng_ratio = y_range / np.where(rvol > 0, rvol, np.nan)
    ratio_med = pd.Series(rng_ratio).expanding(min_periods=50).median().shift(1).to_numpy()
    ewma_range = ewma_h * ratio_med

    pi_vol = _pi_bands(rvol, ewma_h)
    pi_rng = _pi_bands(y_range, ewma_range)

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

    # probabilities
    probs: Dict[str, Dict[str, np.ndarray]] = {}
    for ename, y in (("expansion", expansion), ("contraction", contraction), ("shock", shock)):
        probs[ename] = {
            "base_rate": mvc002.expanding_freq_pred(y),
            "state_conditional": mvc002.expanding_group_freq(y, state, 3, min_obs=30),
            "hour_conditional": mvc002.expanding_group_freq(y, hours, 24, min_obs=20),
            "logit": mvc002.walk_forward_logit(X, y, day_codes, burn),
        }

    # reliability: EWMA failure flag (MVC-002 def)
    abs_log_err = np.abs(np.log(pi_vol["y_next"] / np.where(ewma_h > 0, ewma_h, np.nan)))
    err_thr = pd.Series(abs_log_err).expanding(min_periods=50).quantile(0.80).shift(1).to_numpy()
    fail = (abs_log_err >= err_thr) & np.isfinite(abs_log_err) & np.isfinite(err_thr)
    state_change = np.zeros(n, dtype=bool)
    state_change[1:] = (state[1:] >= 0) & (state[:-1] >= 0) & (state[1:] != state[:-1])
    near_trans = (
        state_change
        | np.roll(state_change, 1)
        | np.roll(state_change, -1)
        | np.roll(state_change, 2)
        | np.roll(state_change, -2)
    )
    after_p99 = (rvol >= p99) & np.isfinite(p99)
    hour_block = (hours // 4) * 4

    # per-origin table
    rows = pd.DataFrame(
        {
            "population": label,
            "origin_open_time_utc": pd.to_datetime(hdf["open_time_ms"], unit="ms", utc=True),
            "open_time_ms": hdf["open_time_ms"].to_numpy(np.int64),
            "hour_utc": hours,
            "is_weekend": is_we,
            "rvol_t": rvol,
            "range_bps_t": y_range,
            # magnitude
            "ewma094_rvol_forecast": ewma_h,
            "ewma094_rvol_pi50_lo": pi_vol["pi50_lo"],
            "ewma094_rvol_pi50_hi": pi_vol["pi50_hi"],
            "ewma094_rvol_pi90_lo": pi_vol["pi90_lo"],
            "ewma094_rvol_pi90_hi": pi_vol["pi90_hi"],
            "ewma094_range_bps_forecast": ewma_range,
            "ewma094_range_pi50_lo": pi_rng["pi50_lo"],
            "ewma094_range_pi50_hi": pi_rng["pi50_hi"],
            "ewma094_range_pi90_lo": pi_rng["pi90_lo"],
            "ewma094_range_pi90_hi": pi_rng["pi90_hi"],
            # state / persistence
            "state": [STATE_NAMES.get(int(s), "na") for s in state],
            "state_run_length_bars": run_len,
            "state_leave_hazard_expanding": leave_haz,
            # transition probs
            "p_expansion_logit": probs["expansion"]["logit"],
            "p_expansion_state_cond": probs["expansion"]["state_conditional"],
            "p_expansion_hour_cond": probs["expansion"]["hour_conditional"],
            "p_expansion_base": probs["expansion"]["base_rate"],
            "p_contraction_logit": probs["contraction"]["logit"],
            "p_contraction_state_cond": probs["contraction"]["state_conditional"],
            "p_contraction_hour_cond": probs["contraction"]["hour_conditional"],
            "p_contraction_base": probs["contraction"]["base_rate"],
            "p_shock_logit": probs["shock"]["logit"],
            "p_shock_state_cond": probs["shock"]["state_conditional"],
            "p_shock_hour_cond": probs["shock"]["hour_conditional"],
            "p_shock_base": probs["shock"]["base_rate"],
            # reliability flags (validated contexts only)
            "flag_near_state_transition": near_trans,
            "flag_rvol_ge_trailing_p99": after_p99,
            "flag_weekend": is_we,
            "hour_block_utc": hour_block,
            "flag_ewma_calib_error_top_quintile": fail,
            # realized next (for consistency only; research replay)
            "rvol_next": pi_vol["y_next"],
            "range_bps_next": pi_rng["y_next"],
            "y_expansion": expansion,
            "y_contraction": contraction,
            "y_shock": shock,
            "burnin_bars": burn,
            "post_burn": np.arange(n) >= burn,
        }
    )

    # consistency aggregates
    cons: Dict[str, Any] = {
        "population": label,
        "n_rows": int(n),
        "burnin_bars": int(burn),
        "state_persistence_population": persist_block,
        "phase_b_rvol_ewma094": phase_b.score_forecasts(
            rvol, ewma_h, hdf["rv"].to_numpy(float) if "rv" in hdf.columns else rvol ** 2,
            burn, bars_per_day, state, hours, is_we, hdf["month"].to_numpy(),
        ),
        "phase_b_range_ewma_mapped": phase_b.score_forecasts(
            y_range, ewma_range, None, burn, bars_per_day, state, hours, is_we, hdf["month"].to_numpy(),
        ),
        "mvc002_events": {},
    }
    for ename, y in (("expansion", expansion), ("contraction", contraction), ("shock", shock)):
        cons["mvc002_events"][ename] = {
            m: mvc002.score_event(y, probs[ename][m], burn, bars_per_day, m)
            for m in ("logit", "state_conditional", "hour_conditional", "base_rate")
        }
    return rows, cons, terminal


def _close(a: Any, b: Any, tol: float = TOL) -> bool:
    if a is None or b is None:
        return a == b
    try:
        fa, fb = float(a), float(b)
    except (TypeError, ValueError):
        return a == b
    if not np.isfinite(fa) and not np.isfinite(fb):
        return True
    return abs(fa - fb) <= max(tol, 1e-9 * max(1.0, abs(fb)))


def compare_published(cons: Dict[str, Any], phase_b_pub: Dict, mvc002_pub: Dict) -> Dict[str, Any]:
    label = cons["population"]
    out: Dict[str, Any] = {"population": label, "checks": [], "ok": True}
    # Phase B
    if label in phase_b_pub.get("populations", {}):
        pub = phase_b_pub["populations"][label]["horizons"]["15m"]["targets"]["rvol"]["ewma_0.94"]
        got = cons["phase_b_rvol_ewma094"]
        for k in ("n", "qlike", "mse_log", "spearman", "pi50_cover", "pi90_cover"):
            ok = _close(got.get(k), pub.get(k), tol=5e-6 if k != "n" else 0)
            out["checks"].append({"layer": "phase_b_rvol", "metric": k, "published": pub.get(k), "got": got.get(k), "match": ok})
            out["ok"] &= ok
        pub_r = phase_b_pub["populations"][label]["horizons"]["15m"]["targets"]["range_bps"]["ewma_mapped"]
        got_r = cons["phase_b_range_ewma_mapped"]
        for k in ("n", "spearman", "pi50_cover", "pi90_cover"):
            ok = _close(got_r.get(k), pub_r.get(k), tol=5e-6 if k != "n" else 0)
            out["checks"].append({"layer": "phase_b_range", "metric": k, "published": pub_r.get(k), "got": got_r.get(k), "match": ok})
            out["ok"] &= ok
    # MVC-002
    if label in mvc002_pub.get("populations", {}):
        pub_h = mvc002_pub["populations"][label]["horizons"]["15m"]
        for ename in ("expansion", "contraction", "shock"):
            for m in ("logit", "state_conditional", "base_rate"):
                pub = pub_h["event_forecasts"][ename][m]
                got = cons["mvc002_events"][ename][m]
                for k in ("n", "auc", "brier", "brier_skill_vs_base"):
                    if k not in pub:
                        continue
                    ok = _close(got.get(k), pub.get(k), tol=5e-6 if k != "n" else 0)
                    out["checks"].append(
                        {"layer": f"mvc002_{ename}_{m}", "metric": k, "published": pub.get(k), "got": got.get(k), "match": ok}
                    )
                    out["ok"] &= ok
        for st in ("quiet", "normal", "active"):
            pub_hazd = pub_h["state_persistence"]["hazard_leave"][st]
            got_hazd = cons["state_persistence_population"]["hazard_leave"][st]
            ok = _close(got_hazd, pub_hazd, tol=1e-9)
            out["checks"].append({"layer": "mvc002_hazard", "metric": st, "published": pub_hazd, "got": got_hazd, "match": ok})
            out["ok"] &= ok
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data-dir", default="/tmp/mvc001_binance_data")
    ap.add_argument("--out-dir", default=str(ROOT / "research/vol_intelligence/results"))
    ap.add_argument("--sample-rows", type=int, default=200, help="sample rows per population in CSV")
    args = ap.parse_args()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    data_dir = Path(args.data_dir)

    mvc002 = _load(ROOT / "scripts/mvc002_vol_state_transitions.py", "mvc002_mod")
    phase_b = _load(ROOT / "scripts/mvc001_phase_b_forecast_validate.py", "phase_b_mod")

    phase_b_pub = json.loads((ROOT / "research/mvc001/phase_b/results/phase_b_report.json").read_text())
    mvc002_pub = json.loads((ROOT / "research/mvc002/results/mvc002_report.json").read_text())

    windows = [
        ("exploratory", data_dir / "parquet" / "BTCUSDT_1m_2024-11_2026-10.parquet", False),
        ("confirmatory-forward", data_dir / "parquet" / "BTCUSDT_1m_daily_2026-11-01_2026-12-04.parquet", True),
        ("confirmatory-backward", data_dir / "parquet" / "BTCUSDT_1m_2023-11_2024-10.parquet", False),
    ]

    schema = {
        "description": "Minimal volatility-intelligence per-origin research schema (15m)",
        "parts": {
            "expected_magnitude": [
                "ewma094_rvol_forecast", "ewma094_rvol_pi50_*", "ewma094_rvol_pi90_*",
                "ewma094_range_bps_forecast", "ewma094_range_pi50_*", "ewma094_range_pi90_*",
            ],
            "transition_risk": [
                "state", "state_run_length_bars", "state_leave_hazard_expanding",
                "p_{expansion,contraction,shock}_{logit,state_cond,hour_cond,base}",
            ],
            "forecast_reliability": [
                "flag_near_state_transition", "flag_rvol_ge_trailing_p99", "flag_weekend",
                "hour_block_utc", "flag_ewma_calib_error_top_quintile",
            ],
        },
        "exclusions": ["direction", "triggers", "new_thresholds", "GARCH/ML", "opportunity_engine"],
    }
    (out_dir / "schema.json").write_text(json.dumps(schema, indent=2) + "\n")

    all_samples = []
    consistency = []
    warm = None
    for label, pq, use_warm in windows:
        print(f"=== {label} ===", flush=True)
        d1m = mvc002.prepare_1m(pd.read_parquet(pq))
        rows, cons, terminal = build_population(label, d1m, mvc002, phase_b, warm=warm if use_warm else None)
        if label == "exploratory":
            warm = terminal
        # full parquet
        pq_out = out_dir / f"vol_intel_{label.replace('-', '_')}.parquet"
        rows.to_parquet(pq_out, index=False)
        # sample CSV (post-burn tail)
        sample = rows.loc[rows["post_burn"]].tail(args.sample_rows)
        sample_path = out_dir / f"vol_intel_{label.replace('-', '_')}_sample.csv"
        sample.to_csv(sample_path, index=False)
        all_samples.append(sample)
        cmp = compare_published(cons, phase_b_pub, mvc002_pub)
        consistency.append(cmp)
        print(f"  consistency_ok={cmp['ok']} rows={len(rows)} -> {pq_out.name}", flush=True)
        fails = [c for c in cmp["checks"] if not c["match"]]
        if fails:
            print("  FAIL examples:", fails[:5], flush=True)

    pd.concat(all_samples, ignore_index=True).to_csv(out_dir / "vol_intel_samples_combined.csv", index=False)
    report = {
        "design": "research/vol_intelligence/VOL_INTELLIGENCE_MINIMAL_OUTPUT_DESIGN_2026-12-05.md",
        "schema": str(out_dir / "schema.json"),
        "consistency": consistency,
        "all_ok": all(c["ok"] for c in consistency),
    }
    (out_dir / "consistency_report.json").write_text(json.dumps(report, indent=2, default=str) + "\n")
    print("ALL_OK" if report["all_ok"] else "CONSISTENCY_MISMATCH", flush=True)
    return 0 if report["all_ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
