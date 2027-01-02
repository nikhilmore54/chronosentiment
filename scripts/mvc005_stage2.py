#!/usr/bin/env python3
"""MVC-005 Stage 2 / Q2–Q5 descriptive characterization.

Starts from the Q1 scored-origin rules. No predictive models, no Q1 rewrite.
Rules: .cursor/rules/chronosentiment-core.mdc
Predeclaration: research/mvc005/MVC005_PREDECLARATION_2026-12-05.md
"""

from __future__ import annotations

import importlib.util
import json
import platform
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.mvc005.calendar_aggregate import (  # noqa: E402
    MINUTE_MS,
    build_slot_ledger,
    horizon_step_ms,
    ledger_by_open,
    resolve_next_interval,
    utc_iso,
)
from research.mvc005.stage2_stats import (  # noqa: E402
    CONDITIONS,
    HEADLINE,
    MATCHING_AGREEMENT,
    bowley_skew,
    condition_run_lengths,
    day_block_bootstrap_median,
    day_block_bootstrap_rate,
    day_refit_tail_thresholds,
    dist_summary,
    median_contrast,
    next_bar_outcomes,
    q5_next_eligibility,
    sign_of,
)
from research.mvc005.synthetic_eligibility import classify_completed_bar  # noqa: E402
from research.mvc005.synthetic_methodology import (  # noqa: E402
    activity_baselines,
    expanding_terciles,
    n_min_for_horizon,
    utc_day_codes,
)

Q1_COMMIT = "95521ce0028b4354f822efa10fa90b44d372b09e"
RESULTS = ROOT / "research/mvc005/results"
STATE_NAMES = {0: "quiet", 1: "normal", 2: "active", -1: "unavailable"}
TERCILE_NAMES = {-1: "unavailable", 0: "low", 1: "mid", 2: "high"}


def _load_q1():
    path = ROOT / "scripts/mvc005_q1_stage1.py"
    spec = importlib.util.spec_from_file_location("mvc005_q1_stage1", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def json_default(obj: Any) -> Any:
    if isinstance(obj, (np.floating,)):
        return float(obj)
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    raise TypeError(type(obj))


def _finite_median(values: np.ndarray) -> Optional[float]:
    v = np.asarray(values, dtype=float)
    v = v[np.isfinite(v)]
    if len(v) == 0:
        return None
    return float(np.median(v))


def characterize_stage2(q1, window: str, horizon: str, df_1m: pd.DataFrame, mvc002) -> Dict[str, Any]:
    spec = q1.WINDOWS[window]
    lo = q1.ms(spec["lo"])
    hi = q1.ms(spec["hi"])
    load_start = q1.ms(spec["load_start"])
    load_end = q1.ms(spec["load_end"])
    bars_per_day = 96 if horizon == "15m" else 24
    n_min = n_min_for_horizon(horizon)
    bars_n = 15 if horizon == "15m" else 60
    step = horizon_step_ms(horizon)

    d1 = q1.minute_log_returns(df_1m)
    ewma = mvc002.ewma_var_pandas(d1["rv1"].to_numpy(float), 0.94)
    ewma_by_open = dict(zip(d1["open_time_ms"].to_numpy(np.int64), ewma))
    lr_by_open = dict(zip(d1["open_time_ms"].to_numpy(np.int64), d1["log_ret"].to_numpy(float)))

    ledger, complete, meta = build_slot_ledger(df_1m, horizon, range_start_ms=load_start, range_end_ms=load_end)
    lmap = ledger_by_open(ledger)
    complete = complete.sort_values("open_time_ms", kind="mergesort").reset_index(drop=True)
    n = len(complete)
    opens = complete["open_time_ms"].to_numpy(np.int64)
    index_by_open = {int(opens[i]): i for i in range(n)}

    rvol = np.full(n, np.nan)
    range_bps = np.full(n, np.nan)
    sigma = np.full(n, np.nan)
    for i, open_ms in enumerate(opens):
        mins = [int(open_ms + k * MINUTE_MS) for k in range(bars_n)]
        sq = []
        ok = True
        for m in mins:
            val = lr_by_open.get(m, np.nan)
            if not np.isfinite(val):
                ok = False
                break
            sq.append(val * val)
        if ok:
            rvol[i] = float(np.sqrt(np.sum(sq)))
        o = float(complete.at[i, "open"])
        h = float(complete.at[i, "high"])
        low = float(complete.at[i, "low"])
        if np.isfinite(o) and o > 0 and np.isfinite(h) and np.isfinite(low):
            range_bps[i] = (h - low) / o * 1e4
        last_minute = int(open_ms + (bars_n - 1) * MINUTE_MS)
        ev = ewma_by_open.get(last_minute, np.nan)
        if np.isfinite(ev):
            sigma[i] = float(np.sqrt(max(ev * bars_n, 0.0)))

    window_bars = 30 * bars_per_day
    p33, p67, _, _ = mvc002.causal_quantiles(rvol, window_bars)
    state = mvc002.assign_states(rvol, p33, p67)
    ratio = range_bps / np.where(rvol > 0, rvol, np.nan)
    ratio_med = pd.Series(ratio).expanding(min_periods=50).median().shift(1).to_numpy()
    rho = sigma * ratio_med
    days = utc_day_codes(opens)
    act = activity_baselines(complete["volume"].to_numpy(float), complete["n_trades"].to_numpy(float), days, n_min)
    terc_vol, _, _ = expanding_terciles(act["R_vol"], days, n_min)
    terc_n, _, _ = expanding_terciles(act["R_n"], days, n_min)
    terc_avpt, _, _ = expanding_terciles(act["R_avpt"], days, n_min)

    burn = min(60 * bars_per_day, max(0, n // 5))
    if spec["forward_burn"]:
        burn = min(burn, max(2 * bars_per_day, n // 10))

    # Full-series next-bar z^r history for prior-only tail thresholds.
    z_hist = np.full(n, np.nan)
    outcome_open = np.full(n, np.int64(2**62))
    next_idx = np.full(n, -1, dtype=int)
    for i in range(n):
        nxt = resolve_next_interval(lmap, int(opens[i]), horizon)
        if not nxt["available"]:
            continue
        j = index_by_open.get(int(nxt["next_open_time_ms"]))
        if j is None:
            continue
        next_idx[i] = j
        out = next_bar_outcomes(
            float(complete.at[i, "open"]),
            float(complete.at[i, "close"]),
            float(complete.at[j, "open"]),
            float(complete.at[j, "high"]),
            float(complete.at[j, "low"]),
            float(complete.at[j, "close"]),
            float(rvol[j]),
            float(sigma[i]),
            float(rho[i]),
        )
        z_hist[i] = out["z_r"]
        outcome_open[i] = int(opens[j])
    thresholds = day_refit_tail_thresholds(z_hist, outcome_open, opens, n_min)

    rows = []
    n_scored_20221031 = 0
    for i in range(n):
        if i < burn:
            continue
        open_ms = int(opens[i])
        if not (lo <= open_ms < hi):
            continue
        nxt = resolve_next_interval(lmap, open_ms, horizon)
        if not nxt["available"] or next_idx[i] < 0:
            continue
        j = int(next_idx[i])
        bar = complete.iloc[i]
        nxt_bar = complete.iloc[j]
        clf = classify_completed_bar(bar)
        q5 = q5_next_eligibility(nxt_bar, True)
        outcomes = next_bar_outcomes(
            float(bar["open"]),
            float(bar["close"]),
            float(nxt_bar["open"]),
            float(nxt_bar["high"]),
            float(nxt_bar["low"]),
            float(nxt_bar["close"]),
            float(rvol[j]),
            float(sigma[i]),
            float(rho[i]),
        )
        day = str(pd.Timestamp(open_ms, unit="ms", tz="UTC").date())
        if day == "2022-10-31":
            n_scored_20221031 += 1
        origin_dir = clf["direction"]
        persist = None
        reverse = None
        if clf["eligible_four_condition"] and q5["direction_eligible"] and origin_dir in {"green", "red"}:
            persist = q5["next_direction"] == origin_dir
            reverse = q5["next_direction"] != origin_dir
        z = outcomes["z_r"]
        rows.append(
            {
                "i": i,
                "open_time_ms": open_ms,
                "day": day,
                "hour": int(pd.Timestamp(open_ms, unit="ms", tz="UTC").hour),
                "condition": clf["condition"],
                "eligible": bool(clf["eligible_four_condition"]),
                "direction": origin_dir,
                "state": STATE_NAMES.get(int(state[i]), "unavailable"),
                "terc_vol": int(terc_vol[i]),
                "terc_n": int(terc_n[i]),
                "terc_avpt": int(terc_avpt[i]),
                "unscored_rho": not np.isfinite(outcomes["z_rho"]),
                "unscored_sigma": not np.isfinite(outcomes["z_sigma"]),
                "unscored_return": not np.isfinite(outcomes["z_r"]),
                "p95_abs": float(thresholds["p95_abs"][i]) if np.isfinite(thresholds["p95_abs"][i]) else np.nan,
                "p95": float(thresholds["p95"][i]) if np.isfinite(thresholds["p95"][i]) else np.nan,
                "p05": float(thresholds["p05"][i]) if np.isfinite(thresholds["p05"][i]) else np.nan,
                "tail_abs": bool(np.isfinite(z) and np.isfinite(thresholds["p95_abs"][i]) and abs(z) >= thresholds["p95_abs"][i]),
                "tail_up": bool(np.isfinite(z) and np.isfinite(thresholds["p95"][i]) and z >= thresholds["p95"][i]),
                "tail_down": bool(np.isfinite(z) and np.isfinite(thresholds["p05"][i]) and z <= thresholds["p05"][i]),
                "tail_scored": bool(np.isfinite(z) and np.isfinite(thresholds["p95_abs"][i])),
                "q5_condition_eligible": bool(clf["eligible_four_condition"] and q5["condition_eligible"]),
                "q5_direction_eligible": bool(clf["eligible_four_condition"] and q5["direction_eligible"]),
                "next_condition": q5["next_condition"],
                "condition_excl": None if (clf["eligible_four_condition"] and q5["condition_eligible"]) else (
                    "origin_not_four_condition" if not clf["eligible_four_condition"] else q5["exclusion_condition"]
                ),
                "direction_excl": None if (clf["eligible_four_condition"] and q5["direction_eligible"]) else (
                    "origin_not_four_condition" if not clf["eligible_four_condition"] else q5["exclusion_direction"]
                ),
                "persist": persist,
                "reverse": reverse,
                "condition_repeat": bool(clf["eligible_four_condition"] and q5["condition_eligible"] and q5["next_condition"] == clf["condition"]),
                **outcomes,
            }
        )

    scored = pd.DataFrame(rows)
    n_scored = int(len(scored))
    outside = 0
    if n_scored:
        outside = int((~((scored["open_time_ms"] >= lo) & (scored["open_time_ms"] < hi))).sum())
    unique_days = int(scored["day"].nunique()) if n_scored else 0
    if outside or n_scored_20221031:
        raise SystemExit(f"window audit failed for {window} {horizon}")

    q1_path = RESULTS / f"q1_{window}_{horizon}.json"
    q1_block = json.loads(q1_path.read_text(encoding="utf-8"))
    if int(q1_block["audit"]["n_scored"]) != n_scored:
        raise SystemExit(f"Stage 2 scored count {n_scored} != Q1 {q1_block['audit']['n_scored']} for {window} {horizon}")

    def cond_mask(frame: pd.DataFrame, cond: str) -> pd.Series:
        return frame["eligible"] & (frame["condition"] == cond)

    def q2_block(frame: pd.DataFrame) -> Dict[str, Any]:
        out = {}
        for cond in CONDITIONS:
            sub = frame.loc[cond_mask(frame, cond)]
            out[cond] = {
                "n_eligible_origins": int(len(sub)),
                "thin": int(len(sub)) < n_min,
                "z_rho": dist_summary(sub["z_rho"].to_numpy(float), n_min),
                "z_sigma": dist_summary(sub["z_sigma"].to_numpy(float), n_min),
                "supporting_raw_rng": dist_summary(sub["rng"].to_numpy(float), n_min),
                "supporting_raw_rvol": dist_summary(sub["rvol"].to_numpy(float), n_min),
                "unscored_z_rho": int(sub["unscored_rho"].sum()) if len(sub) else 0,
                "unscored_z_sigma": int(sub["unscored_sigma"].sum()) if len(sub) else 0,
            }
        disagree = frame.loc[frame["eligible"] & frame["condition"].isin(["G+S", "R+B"])]
        agree = frame.loc[frame["eligible"] & frame["condition"].isin(["G+B", "R+S"])]
        out["supporting_disagreement_minus_agreement"] = {
            "median_z_rho": median_contrast(disagree["z_rho"].to_numpy(float), agree["z_rho"].to_numpy(float)),
            "median_z_sigma": median_contrast(disagree["z_sigma"].to_numpy(float), agree["z_sigma"].to_numpy(float)),
        }
        return out

    def q3_block(frame: pd.DataFrame) -> Dict[str, Any]:
        out = {}
        groups = {c: frame.loc[cond_mask(frame, c)] for c in CONDITIONS}
        groups["supporting_disagreement"] = frame.loc[frame["eligible"] & frame["condition"].isin(["G+S", "R+B"])]
        groups["supporting_agreement"] = frame.loc[frame["eligible"] & frame["condition"].isin(["G+B", "R+S"])]
        for name, sub in groups.items():
            zr = sub["z_r"].to_numpy(float) if len(sub) else np.array([])
            finite = zr[np.isfinite(zr)]
            out[name] = {
                "z_r": dist_summary(zr, n_min),
                "z_up": dist_summary(sub["z_up"].to_numpy(float) if len(sub) else np.array([]), n_min),
                "z_down": dist_summary(sub["z_down"].to_numpy(float) if len(sub) else np.array([]), n_min),
                "bowley_skew_z_r": bowley_skew(zr),
                "p_z_r_gt_0": float(np.mean(finite > 0)) if len(finite) else None,
                "mean_z_up": float(np.mean(sub["z_up"].to_numpy(float)[np.isfinite(sub["z_up"].to_numpy(float))])) if len(sub) and np.isfinite(sub["z_up"].to_numpy(float)).any() else None,
                "mean_z_down": float(np.mean(sub["z_down"].to_numpy(float)[np.isfinite(sub["z_down"].to_numpy(float))])) if len(sub) and np.isfinite(sub["z_down"].to_numpy(float)).any() else None,
            }
        return out

    def q4_block(frame: pd.DataFrame) -> Dict[str, Any]:
        out = {}
        groups = {c: frame.loc[cond_mask(frame, c)] for c in CONDITIONS}
        groups["supporting_disagreement"] = frame.loc[frame["eligible"] & frame["condition"].isin(["G+S", "R+B"])]
        groups["supporting_agreement"] = frame.loc[frame["eligible"] & frame["condition"].isin(["G+B", "R+S"])]
        for name, sub in groups.items():
            scored_tail = sub.loc[sub["tail_scored"]] if len(sub) else sub
            n_tail = int(len(scored_tail))
            out[name] = {
                "n_tail_scored": n_tail,
                "thin": n_tail < n_min,
                "n_threshold_unavailable": int((~sub["tail_scored"]).sum()) if len(sub) else 0,
                "p_abs": float(scored_tail["tail_abs"].mean()) if n_tail else None,
                "p_up": float(scored_tail["tail_up"].mean()) if n_tail else None,
                "p_down": float(scored_tail["tail_down"].mean()) if n_tail else None,
            }
        return out

    def q5_block(frame: pd.DataFrame) -> Dict[str, Any]:
        out: Dict[str, Any] = {"by_condition": {}, "exclusions": {}}
        eligible_origins = frame.loc[frame["eligible"]] if len(frame) else frame
        cond_excl = eligible_origins.loc[~eligible_origins["q5_condition_eligible"], "condition_excl"] if len(eligible_origins) else pd.Series(dtype=object)
        dir_excl = eligible_origins.loc[~eligible_origins["q5_direction_eligible"], "direction_excl"] if len(eligible_origins) else pd.Series(dtype=object)
        out["exclusions"] = {
            "condition_transition": {str(k): int(v) for k, v in cond_excl.value_counts().items()},
            "candle_direction": {str(k): int(v) for k, v in dir_excl.value_counts().items()},
            "note": "Exclusions are outcome-specific. Flow-neutral or invalid flow does not exclude a valid green or red candle from direction rates.",
        }
        matrix = {c: {d: 0 for d in CONDITIONS} for c in CONDITIONS}
        for cond in CONDITIONS:
            sub = frame.loc[cond_mask(frame, cond)]
            cond_el = sub.loc[sub["q5_condition_eligible"]] if len(sub) else sub
            dir_el = sub.loc[sub["q5_direction_eligible"]] if len(sub) else sub
            for dest, cnt in (cond_el["next_condition"].value_counts().items() if len(cond_el) else []):
                if dest in matrix[cond]:
                    matrix[cond][str(dest)] = int(cnt)
            n_dir = int(len(dir_el))
            n_cond = int(len(cond_el))
            out["by_condition"][cond] = {
                "n_origins": int(len(sub)),
                "condition_transition_n": n_cond,
                "condition_transition_thin": n_cond < n_min,
                "direction_n": n_dir,
                "direction_thin": n_dir < n_min,
                "condition_repeat_share": float(cond_el["condition_repeat"].mean()) if n_cond else None,
                "candle_persistence": float(dir_el["persist"].mean()) if n_dir else None,
                "candle_reversal": float(dir_el["reverse"].mean()) if n_dir else None,
            }
        trans = {}
        for cond in CONDITIONS:
            denom = sum(matrix[cond].values())
            trans[cond] = {
                "counts": matrix[cond],
                "probabilities": {d: (matrix[cond][d] / denom if denom else None) for d in CONDITIONS},
                "n": denom,
                "thin": denom < n_min,
            }
        out["transition_matrix"] = trans
        for pool, members in (("supporting_disagreement", ("G+S", "R+B")), ("supporting_agreement", ("G+B", "R+S"))):
            sub = frame.loc[frame["eligible"] & frame["condition"].isin(members)]
            dir_el = sub.loc[sub["q5_direction_eligible"]] if len(sub) else sub
            cond_el = sub.loc[sub["q5_condition_eligible"]] if len(sub) else sub
            out[pool] = {
                "direction_n": int(len(dir_el)),
                "candle_persistence": float(dir_el["persist"].mean()) if len(dir_el) else None,
                "candle_reversal": float(dir_el["reverse"].mean()) if len(dir_el) else None,
                "condition_repeat_share": float(cond_el["condition_repeat"].mean()) if len(cond_el) else None,
            }
        return out

    def slice_map(frame: pd.DataFrame, key: str, labels: List[Any]) -> Dict[str, Any]:
        out = {}
        for lab in labels:
            sub = frame.loc[frame[key] == lab] if len(frame) else frame
            block = q5_block(sub)
            out[str(lab)] = {
                "q2": q2_block(sub),
                "q5_direction": {
                    c: {
                        "direction_n": block["by_condition"][c]["direction_n"],
                        "direction_thin": block["by_condition"][c]["direction_thin"],
                        "candle_persistence": block["by_condition"][c]["candle_persistence"],
                        "candle_reversal": block["by_condition"][c]["candle_reversal"],
                    }
                    for c in CONDITIONS
                },
            }
        return out

    # Run lengths on post-burn window complete bars, including the last bar that is not a scored origin.
    run_opens = []
    run_cond = []
    run_elig = []
    for i in range(n):
        if i < burn:
            continue
        open_ms = int(opens[i])
        if not (lo <= open_ms < hi):
            continue
        clf = classify_completed_bar(complete.iloc[i])
        run_opens.append(open_ms)
        run_cond.append(clf["condition"])
        run_elig.append(bool(clf["eligible_four_condition"]))
    runs = condition_run_lengths(run_opens, run_cond, run_elig, horizon)
    run_summary = {
        c: {
            "n_runs": len(runs[c]),
            "mean": float(np.mean(runs[c])) if runs[c] else None,
            "median": float(np.median(runs[c])) if runs[c] else None,
            "thin": len(runs[c]) < n_min,
        }
        for c in CONDITIONS
    }

    days_scored = scored["day"].map(lambda d: int(pd.Timestamp(d, tz="UTC").timestamp())).to_numpy() if n_scored else np.array([])
    bootstrap = {}
    if n_scored:
        for cond in HEADLINE:
            mask = cond_mask(scored, cond).to_numpy(bool)
            bootstrap[cond] = {
                "median_z_rho": day_block_bootstrap_median(scored["z_rho"].to_numpy(float), days_scored, mask),
                "median_z_sigma": day_block_bootstrap_median(scored["z_sigma"].to_numpy(float), days_scored, mask),
                "median_z_r": day_block_bootstrap_median(scored["z_r"].to_numpy(float), days_scored, mask),
                "candle_persistence": day_block_bootstrap_rate(
                    scored["persist"].fillna(False).to_numpy(bool),
                    scored["q5_direction_eligible"].to_numpy(bool) & mask,
                    days_scored,
                ),
                "candle_reversal": day_block_bootstrap_rate(
                    scored["reverse"].fillna(False).to_numpy(bool),
                    scored["q5_direction_eligible"].to_numpy(bool) & mask,
                    days_scored,
                ),
                "condition_repeat": day_block_bootstrap_rate(
                    scored["condition_repeat"].to_numpy(bool),
                    scored["q5_condition_eligible"].to_numpy(bool) & mask,
                    days_scored,
                ),
            }

    thin_check = None
    if unique_days >= 60 and n_scored:
        sub = scored.iloc[::4]
        thin_check = {"rule": "every 4th scored origin in time order", "n": int(len(sub)), "signs": {}}
        for cond in HEADLINE:
            match = MATCHING_AGREEMENT[cond]
            full_zrho = median_contrast(
                scored.loc[cond_mask(scored, cond), "z_rho"].to_numpy(float),
                scored.loc[cond_mask(scored, match), "z_rho"].to_numpy(float),
            )
            thin_zrho = median_contrast(
                sub.loc[cond_mask(sub, cond), "z_rho"].to_numpy(float),
                sub.loc[cond_mask(sub, match), "z_rho"].to_numpy(float),
            )
            full_zsig = median_contrast(
                scored.loc[cond_mask(scored, cond), "z_sigma"].to_numpy(float),
                scored.loc[cond_mask(scored, match), "z_sigma"].to_numpy(float),
            )
            thin_zsig = median_contrast(
                sub.loc[cond_mask(sub, cond), "z_sigma"].to_numpy(float),
                sub.loc[cond_mask(sub, match), "z_sigma"].to_numpy(float),
            )
            full_p = q5_block(scored)["by_condition"]
            thin_p = q5_block(sub)["by_condition"]
            full_pers = None if full_p[cond]["candle_persistence"] is None or full_p[match]["candle_persistence"] is None else full_p[cond]["candle_persistence"] - full_p[match]["candle_persistence"]
            thin_pers = None if thin_p[cond]["candle_persistence"] is None or thin_p[match]["candle_persistence"] is None else thin_p[cond]["candle_persistence"] - thin_p[match]["candle_persistence"]
            thin_check["signs"][cond] = {
                "median_z_rho": {"full": sign_of(full_zrho), "every_4th": sign_of(thin_zrho), "agree": sign_of(full_zrho) == sign_of(thin_zrho)},
                "median_z_sigma": {"full": sign_of(full_zsig), "every_4th": sign_of(thin_zsig), "agree": sign_of(full_zsig) == sign_of(thin_zsig)},
                "candle_persistence": {"full": sign_of(full_pers), "every_4th": sign_of(thin_pers), "agree": sign_of(full_pers) == sign_of(thin_pers)},
            }
        full_q2 = q2_block(scored)["supporting_disagreement_minus_agreement"]
        thin_q2 = q2_block(sub)["supporting_disagreement_minus_agreement"]
        full_q5 = q5_block(scored)
        thin_q5 = q5_block(sub)
        full_pool_p = None if full_q5["supporting_disagreement"]["candle_persistence"] is None or full_q5["supporting_agreement"]["candle_persistence"] is None else full_q5["supporting_disagreement"]["candle_persistence"] - full_q5["supporting_agreement"]["candle_persistence"]
        thin_pool_p = None if thin_q5["supporting_disagreement"]["candle_persistence"] is None or thin_q5["supporting_agreement"]["candle_persistence"] is None else thin_q5["supporting_disagreement"]["candle_persistence"] - thin_q5["supporting_agreement"]["candle_persistence"]
        thin_check["supporting_pooled"] = {
            "median_z_rho": {"full": sign_of(full_q2["median_z_rho"]), "every_4th": sign_of(thin_q2["median_z_rho"]), "agree": sign_of(full_q2["median_z_rho"]) == sign_of(thin_q2["median_z_rho"])},
            "median_z_sigma": {"full": sign_of(full_q2["median_z_sigma"]), "every_4th": sign_of(thin_q2["median_z_sigma"]), "agree": sign_of(full_q2["median_z_sigma"]) == sign_of(thin_q2["median_z_sigma"])},
            "candle_persistence": {"full": sign_of(full_pool_p), "every_4th": sign_of(thin_pool_p), "agree": sign_of(full_pool_p) == sign_of(thin_pool_p)},
        }

    tercile_slices = {}
    for col, key in (("terc_vol", "by_R_vol_tercile"), ("terc_n", "supporting_by_R_n_tercile"), ("terc_avpt", "supporting_by_R_avpt_tercile")):
        tercile_slices[key] = slice_map(scored, col, [-1, 0, 1, 2])
        # rename keys
        tercile_slices[key] = {TERCILE_NAMES[int(k)]: v for k, v in tercile_slices[key].items()}

    return {
        "window": window,
        "horizon": horizon,
        "role": "previously examined; not an untouched holdout",
        "n_min": n_min,
        "audit": {
            "n_scored": n_scored,
            "n_eligible": int(scored["eligible"].sum()) if n_scored else 0,
            "unique_scored_days": unique_days,
            "n_origins_outside_declared_lo_hi": outside,
            "n_scored_2022_10_31": n_scored_20221031,
            "matches_q1_n_scored": True,
            "first_scored_open_utc": utc_iso(int(scored["open_time_ms"].iloc[0])) if n_scored else None,
            "last_scored_open_utc": utc_iso(int(scored["open_time_ms"].iloc[-1])) if n_scored else None,
            "thin_window": unique_days < 60,
            "label": "INCONCLUSIVE / thin" if unique_days < 60 else "DESCRIBED",
            "ledger": {
                "n_expected_slots": meta["n_expected_slots"],
                "n_complete": meta["n_complete"],
                "n_incomplete": meta["n_incomplete"],
                "n_missing": meta["n_missing"],
            },
        },
        "q2": q2_block(scored) if n_scored else {},
        "q3": q3_block(scored) if n_scored else {},
        "q4": q4_block(scored) if n_scored else {},
        "q5": q5_block(scored) if n_scored else {},
        "q5_run_length": run_summary,
        "by_utc_hour": slice_map(scored, "hour", list(range(24))) if n_scored else {},
        "by_volatility_state": slice_map(scored, "state", ["quiet", "normal", "active", "unavailable"]) if n_scored else {},
        **tercile_slices,
        "bootstrap": bootstrap,
        "thin_every_4th_bar": thin_check,
        "hard_stop": {
            "predictive_model_fit": False,
            "trading_signal": False,
            "gate5_advancement": False,
            "mvc006_combined": False,
        },
    }


def windows_label(horizon: str, stage2: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    hist_w = "previously-examined-historical"
    back_w = "previously-examined-backward"
    q1_h = json.loads((RESULTS / f"q1_{hist_w}_{horizon}.json").read_text(encoding="utf-8"))
    q1_b = json.loads((RESULTS / f"q1_{back_w}_{horizon}.json").read_text(encoding="utf-8"))
    s_h = stage2[f"{hist_w}__{horizon}"]
    s_b = stage2[f"{back_w}__{horizon}"]

    def ranking(block):
        shares = block["overall"]["shares"]
        return sorted(CONDITIONS, key=lambda c: (-shares[c], c))

    rank_ok = ranking(q1_h) == ranking(q1_b)
    share_checks = {}
    share_ok = True
    for cond in HEADLINE:
        h_share = q1_h["overall"]["shares"][cond]
        b_share = q1_b["overall"]["shares"][cond]
        h_ci = q1_h["bootstrap"][cond]
        b_ci = q1_b["bootstrap"][cond]
        overlap = not (h_ci["ci90_hi"] < b_ci["ci90_lo"] or b_ci["ci90_hi"] < h_ci["ci90_lo"])
        close = abs(h_share - b_share) <= 0.02
        ok = overlap or close
        share_ok = share_ok and ok
        share_checks[cond] = {"hist": h_share, "back": b_share, "overlap_ci": overlap, "abs_diff_le_0_02": close, "ok": ok}

    def contrast_signs(block):
        signs = {}
        for cond in HEADLINE:
            match = MATCHING_AGREEMENT[cond]
            signs[cond] = {
                "median_z_rho": sign_of(median_contrast_from_summary(block, cond, match, "z_rho")),
                "median_z_sigma": sign_of(median_contrast_from_summary(block, cond, match, "z_sigma")),
                "candle_persistence": sign_of(
                    None
                    if block["q5"]["by_condition"][cond]["candle_persistence"] is None or block["q5"]["by_condition"][match]["candle_persistence"] is None
                    else block["q5"]["by_condition"][cond]["candle_persistence"] - block["q5"]["by_condition"][match]["candle_persistence"]
                ),
            }
        return signs

    def median_contrast_from_summary(block, cond, match, field):
        a = block["q2"][cond][field]["median"]
        b = block["q2"][match][field]["median"]
        if a is None or b is None:
            return None
        return float(a - b)

    signs_h = contrast_signs(s_h)
    signs_b = contrast_signs(s_b)
    sign_ok = True
    sign_detail = {}
    undefined = False
    for cond in HEADLINE:
        sign_detail[cond] = {}
        for metric in ("median_z_rho", "median_z_sigma", "candle_persistence"):
            hs = signs_h[cond][metric]
            bs = signs_b[cond][metric]
            if hs is None or bs is None:
                undefined = True
                same = False
            else:
                same = hs == bs
            sign_ok = sign_ok and same
            sign_detail[cond][metric] = {"historical": hs, "backward": bs, "same_sign": same}

    parts = {"ranking": rank_ok, "shares": share_ok, "stage2_signs": sign_ok}
    n_ok = sum(1 for v in parts.values() if v)
    if unique_thin(s_h) or unique_thin(s_b) or undefined:
        label = "INCONCLUSIVE / thin"
    elif n_ok == 3:
        label = "WINDOWS-AGREE"
    elif n_ok == 0:
        label = "WINDOWS-DISAGREE"
    else:
        label = "WINDOWS-MIXED"
    return {
        "horizon": horizon,
        "label": label,
        "forward_decides_label": False,
        "parts": parts,
        "ranking_historical": ranking(q1_h),
        "ranking_backward": ranking(q1_b),
        "share_checks": share_checks,
        "stage2_signs": sign_detail,
        "note": "Compares previously examined historical and backward windows only. Not an untouched-holdout confirmation.",
    }


def unique_thin(block: Dict[str, Any]) -> bool:
    return bool(block["audit"]["thin_window"])


def main() -> None:
    q1 = _load_q1()
    verification = q1.verify_inputs()
    mvc002 = q1._load_mvc002()
    RESULTS.mkdir(parents=True, exist_ok=True)
    tables = {}
    audits = []
    for window, path in q1.PARQUET.items():
        print(f"load {window}", flush=True)
        df = pd.read_parquet(path)
        spec = q1.WINDOWS[window]
        lo_load = q1.ms(spec["load_start"])
        hi_load = q1.ms(spec["load_end"])
        df = df.loc[(df["open_time_ms"] >= lo_load) & (df["open_time_ms"] <= hi_load)].copy()
        for horizon in ("15m", "1h"):
            print(f"Stage2 {window} {horizon}", flush=True)
            block = characterize_stage2(q1, window, horizon, df, mvc002)
            tables[f"{window}__{horizon}"] = block
            audits.append({"window": window, "horizon": horizon, **block["audit"]})
            out_path = RESULTS / f"stage2_{window}_{horizon}.json"
            out_path.write_text(json.dumps(block, indent=2, default=json_default) + "\n", encoding="utf-8")

    labels = {horizon: windows_label(horizon, tables) for horizon in ("15m", "1h")}
    (RESULTS / "stage2_windows_label.json").write_text(json.dumps(labels, indent=2, default=json_default) + "\n", encoding="utf-8")

    import subprocess

    manifest = {
        "stage": "MVC-005 Stage 2 Q2-Q5 only",
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "q1_commit": Q1_COMMIT,
        "git_head_at_start": Q1_COMMIT,
        "git_head": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "predeclaration_sha256": verification["predeclaration_sha256"],
        "implementation_note": "research/mvc005/STAGE2_IMPLEMENTATION_NOTE_2027-01-02.md",
        "environment": {
            "python": sys.version,
            "platform": platform.platform(),
            "numpy": np.__version__,
            "pandas": pd.__version__,
        },
        "config": {
            "horizons": ["15m", "1h"],
            "ewma_lambda": 0.94,
            "bootstrap": {"block": "utc_calendar_day", "B": 500, "seed": 42, "interval": "90%"},
            "n_min": {"15m": 50, "1h": 30},
            "aggregation": "research/mvc005/calendar_aggregate.py",
        },
        "gap_2023_03_24": "preserved; not repaired",
        "windows_pooled": False,
        "horizons_pooled": False,
        "input_verification": {
            "ok": verification["ok"],
            "n_archives_checked": verification["n_archives_checked"],
            "n_parquet_checked": verification["n_parquet_checked"],
            "parquet": verification["parquet"],
            "archives": verification["archives"],
        },
        "audits": audits,
        "windows_labels": labels,
        "q1_results_rewritten": False,
        "predictive_model_fit": False,
        "result_files": sorted(p.name for p in RESULTS.glob("stage2_*.json")),
        "result_sha256": {p.name: q1.sha256_file(p) for p in sorted(RESULTS.glob("stage2_*.json"))},
    }
    try:
        import pyarrow
        manifest["environment"]["pyarrow"] = pyarrow.__version__
    except Exception:
        manifest["environment"]["pyarrow"] = None
    (RESULTS / "stage2_execution_manifest.json").write_text(json.dumps(manifest, indent=2, default=json_default) + "\n", encoding="utf-8")
    print("Stage 2 complete", flush=True)


if __name__ == "__main__":
    main()
