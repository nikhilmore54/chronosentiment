#!/usr/bin/env python3
"""MVC-005 Stage 1 / Q1 characterization only.

Completed observation candle. No t+1 outcomes, no Q2–Q5, no predictive models.
Calendar-aligned aggregation only. Windows and horizons stay unpooled.
Rules: .cursor/rules/chronosentiment-core.mdc
Predeclaration: research/mvc005/MVC005_PREDECLARATION_2026-12-05.md
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.mvc005.calendar_aggregate import (  # noqa: E402
    MINUTE_MS,
    build_slot_ledger,
    ledger_by_open,
    resolve_next_interval,
    utc_iso,
)
from research.mvc005.synthetic_eligibility import classify_completed_bar  # noqa: E402
from research.mvc005.synthetic_methodology import (  # noqa: E402
    activity_baselines,
    expanding_terciles,
    n_min_for_horizon,
    utc_day_codes,
)

Q_GRID = (0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95)
CONDITIONS = ("G+S", "R+B", "G+B", "R+S")
HEADLINE = ("G+S", "R+B")
ACTIVITY_FIELDS = ("volume", "n_trades", "avpt", "R_vol", "R_n", "R_avpt")
BOOT_B = 500
BOOT_SEED = 42
STATE_NAMES = {0: "quiet", 1: "normal", 2: "active", -1: "unavailable"}
PREDECLARATION = ROOT / "research/mvc005/MVC005_PREDECLARATION_2026-12-05.md"
PREDECLARATION_SHA256 = "e471ac95daf82c82477590eda70570b102470f0cea0d6790b56afb8bdd1d269c"
READINESS_INVENTORY = Path("/tmp/mvc005_readiness/inventory/mvc005_readiness_inventory.json")
RESULTS = ROOT / "research/mvc005/results"

PARQUET = {
    "previously-examined-2024-11-2026-10": Path("/tmp/mvc005_readiness/parquet/BTCUSDT_1m_2024-11_2026-10.parquet"),
    "previously-examined-forward": Path("/tmp/mvc005_readiness/parquet/BTCUSDT_1m_daily_2026-11-01_2026-12-04.parquet"),
    "previously-examined-backward": Path("/tmp/mvc005_readiness/parquet/BTCUSDT_1m_2023-11_2024-10.parquet"),
    "previously-examined-historical": Path("/tmp/mvc005_readiness/parquet/BTCUSDT_1m_2022-09_2023-10.parquet"),
}
PARQUET_SHA256 = {
    "previously-examined-2024-11-2026-10": "e9479e04fdd101f9c79ab1de580806cae784f74ae341497eaa0da62e76a283b2",
    "previously-examined-forward": "7126ba602084e3b17345750d0f18d8e8383792cff2f23666bfe5fd5ce87a6b96",
    "previously-examined-backward": "a5f27bed4435be7c74c2855b7ecb549ae27012cfe58114d11f9bba274c6189d8",
    "previously-examined-historical": "044ee79deaf9361683717128758b1ea51780852698e38b35c3d9f58f6075abb9",
}
WINDOWS = {
    "previously-examined-2024-11-2026-10": {
        "lo": "2024-11-01T00:00:00+00:00",
        "hi": "2026-11-01T00:00:00+00:00",
        "load_start": "2024-11-01T00:00:00+00:00",
        "load_end": "2026-10-31T23:59:00+00:00",
        "forward_burn": False,
    },
    "previously-examined-forward": {
        "lo": "2026-11-01T00:00:00+00:00",
        "hi": "2026-12-05T00:00:00+00:00",
        "load_start": "2026-11-01T00:00:00+00:00",
        "load_end": "2026-12-04T23:59:00+00:00",
        "forward_burn": True,
    },
    "previously-examined-backward": {
        "lo": "2023-11-01T00:00:00+00:00",
        "hi": "2024-11-01T00:00:00+00:00",
        "load_start": "2023-11-01T00:00:00+00:00",
        "load_end": "2024-10-31T23:59:00+00:00",
        "forward_burn": False,
    },
    "previously-examined-historical": {
        "lo": "2022-11-01T00:00:00+00:00",
        "hi": "2023-11-01T00:00:00+00:00",
        "load_start": "2022-09-01T00:00:00+00:00",
        "load_end": "2023-10-31T23:59:00+00:00",
        "forward_burn": False,
    },
}


def _load_mvc002():
    path = ROOT / "scripts/mvc002_vol_state_transitions.py"
    spec = importlib.util.spec_from_file_location("mvc002_vol_state_transitions", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def ms(iso: str) -> int:
    return int(pd.Timestamp(iso).timestamp() * 1000)


def verify_inputs() -> Dict[str, Any]:
    if not READINESS_INVENTORY.is_file():
        raise SystemExit(f"missing readiness inventory: {READINESS_INVENTORY}")
    inv = json.loads(READINESS_INVENTORY.read_text(encoding="utf-8"))
    archive_rows = []
    missing = []
    mismatch = []
    for kind in ("monthly", "daily"):
        for key, rec in inv[kind].items():
            path = Path(rec["path"])
            if not path.is_file():
                missing.append(str(path))
                continue
            actual = sha256_file(path)
            ok = actual == rec["sha256"]
            if not ok:
                mismatch.append({"path": str(path), "expected": rec["sha256"], "actual": actual})
            csum = Path(str(path) + ".CHECKSUM")
            if not csum.is_file():
                missing.append(str(csum))
            else:
                expected_csum = csum.read_text(encoding="utf-8").split()[0].strip()
                if expected_csum != actual:
                    mismatch.append({"path": str(path), "checksum_file": expected_csum, "actual": actual})
            archive_rows.append(
                {
                    "kind": kind,
                    "key": key,
                    "path": str(path),
                    "sha256": actual,
                    "expected_sha256": rec["sha256"],
                    "ok": ok,
                }
            )
    parquet_rows = []
    for name, path in PARQUET.items():
        if not path.is_file():
            missing.append(str(path))
            continue
        actual = sha256_file(path)
        expected = PARQUET_SHA256[name]
        ok = actual == expected
        if not ok:
            mismatch.append({"path": str(path), "expected": expected, "actual": actual})
        parquet_rows.append({"window": name, "path": str(path), "sha256": actual, "expected_sha256": expected, "ok": ok})
    pred_sha = sha256_file(PREDECLARATION)
    if pred_sha != PREDECLARATION_SHA256:
        mismatch.append({"path": str(PREDECLARATION), "expected": PREDECLARATION_SHA256, "actual": pred_sha})
    report = {
        "n_archives_checked": len(archive_rows),
        "n_parquet_checked": len(parquet_rows),
        "missing": missing,
        "mismatch": mismatch,
        "archives": archive_rows,
        "parquet": parquet_rows,
        "predeclaration_sha256": pred_sha,
        "ok": (not missing) and (not mismatch) and len(archive_rows) == 84 and len(parquet_rows) == 4,
    }
    if not report["ok"]:
        raise SystemExit("input verification failed: " + json.dumps({"missing": missing, "mismatch": mismatch}))
    return report


def minute_log_returns(df: pd.DataFrame) -> pd.DataFrame:
    d = df.sort_values("open_time_ms", kind="mergesort").drop_duplicates("open_time_ms", keep=False).copy()
    ot = d["open_time_ms"].to_numpy(np.int64)
    close = d["close"].to_numpy(float)
    lr = np.full(len(d), np.nan)
    if len(d) > 1:
        contiguous = (ot[1:] - ot[:-1]) == MINUTE_MS
        both = np.isfinite(close[1:]) & np.isfinite(close[:-1]) & (close[1:] > 0) & (close[:-1] > 0)
        lr[1:] = np.where(contiguous & both, np.log(close[1:] / close[:-1]), np.nan)
    d["log_ret"] = lr
    d["rv1"] = lr ** 2
    return d


def dist_summary(values: np.ndarray, n_min: int) -> Dict[str, Any]:
    v = np.asarray(values, dtype=float)
    finite = v[np.isfinite(v)]
    n = int(len(finite))
    out: Dict[str, Any] = {"n": n, "thin": n < n_min, "median": None, "quantiles": {}}
    if n == 0:
        return out
    out["median"] = float(np.median(finite))
    qs = np.quantile(finite, list(Q_GRID))
    out["quantiles"] = {str(q): float(x) for q, x in zip(Q_GRID, qs)}
    return out


def activity_block(frame: pd.DataFrame, n_min: int) -> Dict[str, Any]:
    return {field: dist_summary(frame[field].to_numpy(float), n_min) for field in ACTIVITY_FIELDS}


def day_block_share_ci(numer: np.ndarray, denom: np.ndarray, days: np.ndarray) -> Dict[str, Any]:
    numer = np.asarray(numer, dtype=float)
    denom = np.asarray(denom, dtype=bool)
    days = np.asarray(days)
    point_d = int(denom.sum())
    point = float(numer[denom].sum() / point_d) if point_d else float("nan")
    uniq = list(pd.unique(days))
    groups = []
    for d in uniq:
        m = days == d
        groups.append((numer[m], denom[m]))
    rng = np.random.default_rng(BOOT_SEED)
    stats: List[float] = []
    nd = len(groups)
    for _ in range(BOOT_B):
        if nd == 0:
            break
        idx = rng.integers(0, nd, size=nd)
        num = 0.0
        den = 0
        for i in idx:
            n_i, d_i = groups[i]
            num += float(n_i[d_i].sum())
            den += int(d_i.sum())
        stats.append(float(num / den) if den else float("nan"))
    finite = np.asarray([s for s in stats if np.isfinite(s)], dtype=float)
    if len(finite) == 0:
        lo = hi = float("nan")
    else:
        lo, hi = np.quantile(finite, [0.05, 0.95])
    return {
        "point": point,
        "n_denom": point_d,
        "B": BOOT_B,
        "seed": BOOT_SEED,
        "block": "utc_calendar_day",
        "ci90_lo": float(lo),
        "ci90_hi": float(hi),
        "n_replicates": len(stats),
    }


def invalid_flow_flags(volume: float, taker: float) -> Dict[str, bool]:
    vol_missing = not np.isfinite(volume)
    taker_missing = not np.isfinite(taker)
    zero = np.isfinite(volume) and volume == 0.0
    neg_or_nonfinite_vol = (not np.isfinite(volume)) or volume < 0.0
    taker_bad_sign_or_gt = np.isfinite(taker) and (taker < 0.0 or (np.isfinite(volume) and taker > volume))
    invalid = (
        vol_missing
        or taker_missing
        or (np.isfinite(volume) and volume <= 0.0)
        or (np.isfinite(taker) and taker < 0.0)
        or (np.isfinite(volume) and np.isfinite(taker) and taker > volume)
    )
    return {
        "zero_volume": bool(zero),
        "negative_missing_nonfinite_volume": bool(neg_or_nonfinite_vol),
        "missing_nonfinite_taker_buy_base": bool(taker_missing),
        "taker_buy_base_lt_0_or_gt_volume": bool(taker_bad_sign_or_gt),
        "invalid_flow": bool(invalid),
    }


def characterize_window_horizon(
    window: str,
    horizon: str,
    df_1m: pd.DataFrame,
    mvc002,
) -> Dict[str, Any]:
    spec = WINDOWS[window]
    lo = ms(spec["lo"])
    hi = ms(spec["hi"])
    load_start = ms(spec["load_start"])
    load_end = ms(spec["load_end"])
    bars_per_day = 96 if horizon == "15m" else 24
    n_min = n_min_for_horizon(horizon)
    bars_n = 15 if horizon == "15m" else 60

    d1 = minute_log_returns(df_1m)
    ewma = mvc002.ewma_var_pandas(d1["rv1"].to_numpy(float), 0.94)
    ewma_by_open = dict(zip(d1["open_time_ms"].to_numpy(np.int64), ewma))
    lr_by_open = dict(zip(d1["open_time_ms"].to_numpy(np.int64), d1["log_ret"].to_numpy(float)))

    ledger, complete, meta = build_slot_ledger(
        df_1m,
        horizon,
        range_start_ms=load_start,
        range_end_ms=load_end,
    )
    lmap = ledger_by_open(ledger)
    if complete.empty:
        raise RuntimeError(f"no complete bars for {window} {horizon}")
    complete = complete.sort_values("open_time_ms", kind="mergesort").reset_index(drop=True)

    n = len(complete)
    opens = complete["open_time_ms"].to_numpy(np.int64)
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
    act = activity_baselines(
        complete["volume"].to_numpy(float),
        complete["n_trades"].to_numpy(float),
        days,
        n_min,
    )
    terc_vol, _, _ = expanding_terciles(act["R_vol"], days, n_min)
    terc_n, _, _ = expanding_terciles(act["R_n"], days, n_min)
    terc_avpt, _, _ = expanding_terciles(act["R_avpt"], days, n_min)

    burn = min(60 * bars_per_day, max(0, n // 5))
    if spec["forward_burn"]:
        burn = min(burn, max(2 * bars_per_day, n // 10))

    rows = []
    n_burn = 0
    n_outside = 0
    n_missing_t1 = 0
    n_scored_20221031 = 0
    for i in range(n):
        open_ms = int(opens[i])
        if i < burn:
            n_burn += 1
            continue
        in_window = lo <= open_ms < hi
        if not in_window:
            n_outside += 1
            continue
        nxt = resolve_next_interval(lmap, open_ms, horizon)
        # Existence only. Do not read t+1 OHLC, volume, or outcomes.
        if not nxt["available"]:
            n_missing_t1 += 1
            continue
        bar = complete.iloc[i]
        clf = classify_completed_bar(bar)
        flags = invalid_flow_flags(float(bar["volume"]), float(bar["taker_buy_base"]))
        hour = int(pd.Timestamp(open_ms, unit="ms", tz="UTC").hour)
        day = str(pd.Timestamp(open_ms, unit="ms", tz="UTC").date())
        if day == "2022-10-31":
            n_scored_20221031 += 1
        scale_unscored = (not np.isfinite(sigma[i])) or sigma[i] <= 0 or (not np.isfinite(rho[i])) or rho[i] <= 0
        rows.append(
            {
                "open_time_ms": open_ms,
                "day": day,
                "hour": hour,
                "direction": clf["direction"],
                "flow": clf["flow"],
                "condition": clf["condition"],
                "eligible": bool(clf["eligible_four_condition"]),
                "volume": float(bar["volume"]) if np.isfinite(bar["volume"]) else np.nan,
                "n_trades": float(bar["n_trades"]) if np.isfinite(bar["n_trades"]) else np.nan,
                "avpt": float(act["avpt"][i]) if np.isfinite(act["avpt"][i]) else np.nan,
                "R_vol": float(act["R_vol"][i]) if np.isfinite(act["R_vol"][i]) else np.nan,
                "R_n": float(act["R_n"][i]) if np.isfinite(act["R_n"][i]) else np.nan,
                "R_avpt": float(act["R_avpt"][i]) if np.isfinite(act["R_avpt"][i]) else np.nan,
                "invalid_R_vol": not np.isfinite(act["R_vol"][i]),
                "invalid_R_n": not np.isfinite(act["R_n"][i]),
                "invalid_R_avpt": not np.isfinite(act["R_avpt"][i]),
                "terc_vol": int(terc_vol[i]),
                "terc_n": int(terc_n[i]),
                "terc_avpt": int(terc_avpt[i]),
                "state": STATE_NAMES.get(int(state[i]), "unavailable"),
                "doji": clf["direction"] == "doji",
                "invalid_candle": clf["direction"] == "invalid_candle",
                "balanced": clf["flow"] == "balanced",
                "unscored_scale": bool(scale_unscored),
                **flags,
            }
        )

    scored = pd.DataFrame(rows)
    n_scored = int(len(scored))
    outside_after_clip = 0
    if n_scored:
        outside_after_clip = int((~((scored["open_time_ms"] >= lo) & (scored["open_time_ms"] < hi))).sum())
    unique_days = int(scored["day"].nunique()) if n_scored else 0
    eligible = scored.loc[scored["eligible"]].copy() if n_scored else scored
    n_eligible = int(len(eligible))

    def freq_table(frame: pd.DataFrame) -> Dict[str, Any]:
        elig = frame.loc[frame["eligible"]] if len(frame) else frame
        n_el = int(len(elig))
        counts = {c: int((elig["condition"] == c).sum()) if n_el else 0 for c in CONDITIONS}
        shares = {c: (counts[c] / n_el if n_el else None) for c in CONDITIONS}
        disagree = counts["G+S"] + counts["R+B"]
        agree = counts["G+B"] + counts["R+S"]
        return {
            "n_origins": int(len(frame)),
            "n_eligible": n_el,
            "thin_eligible": n_el < n_min,
            "counts": counts,
            "shares": shares,
            "headline": {c: {"count": counts[c], "share": shares[c], "thin": counts[c] < n_min} for c in HEADLINE},
            "supporting_disagreement_share": (disagree / n_el) if n_el else None,
            "supporting_agreement_share": (agree / n_el) if n_el else None,
        }

    def slice_block(frame: pd.DataFrame) -> Dict[str, Any]:
        block = freq_table(frame)
        block["activity_by_condition"] = {}
        for cond in CONDITIONS:
            sub = frame.loc[frame["condition"] == cond] if len(frame) else frame
            block["activity_by_condition"][cond] = {
                "n": int(len(sub)),
                "thin": int(len(sub)) < n_min,
                "activity": activity_block(sub, n_min) if len(sub) else {f: dist_summary(np.array([]), n_min) for f in ACTIVITY_FIELDS},
            }
        return block

    overall = slice_block(scored)
    by_hour = {str(h): slice_block(scored.loc[scored["hour"] == h]) for h in range(24)} if n_scored else {}
    by_state = {}
    if n_scored:
        for name in ("quiet", "normal", "active", "unavailable"):
            by_state[name] = slice_block(scored.loc[scored["state"] == name])

    tercile_names = {-1: "unavailable", 0: "low", 1: "mid", 2: "high"}

    def tercile_freq(col: str) -> Dict[str, Any]:
        out = {}
        if not n_scored:
            return out
        for code, name in tercile_names.items():
            out[name] = freq_table(scored.loc[scored[col] == code])
        return out

    qc = {
        "n_scored_origins": n_scored,
        "doji": int(scored["doji"].sum()) if n_scored else 0,
        "exactly_balanced_flow": int(scored["balanced"].sum()) if n_scored else 0,
        "invalid_candle": int(scored["invalid_candle"].sum()) if n_scored else 0,
        "invalid_flow": int(scored["invalid_flow"].sum()) if n_scored else 0,
        "zero_volume": int(scored["zero_volume"].sum()) if n_scored else 0,
        "negative_missing_nonfinite_volume": int(scored["negative_missing_nonfinite_volume"].sum()) if n_scored else 0,
        "missing_nonfinite_taker_buy_base": int(scored["missing_nonfinite_taker_buy_base"].sum()) if n_scored else 0,
        "taker_buy_base_lt_0_or_gt_volume": int(scored["taker_buy_base_lt_0_or_gt_volume"].sum()) if n_scored else 0,
        "unscored_scale": int(scored["unscored_scale"].sum()) if n_scored else 0,
        "invalid_R_vol": int(scored["invalid_R_vol"].sum()) if n_scored else 0,
        "invalid_R_n": int(scored["invalid_R_n"].sum()) if n_scored else 0,
        "invalid_R_avpt": int(scored["invalid_R_avpt"].sum()) if n_scored else 0,
        "note": "QC rows are preserved separately and are not in the four-condition denominator. Counts may overlap.",
    }

    days_scored = scored["day"].map(lambda d: int(pd.Timestamp(d, tz="UTC").timestamp())).to_numpy() if n_scored else np.array([])
    eligible_mask = scored["eligible"].to_numpy(bool) if n_scored else np.array([], dtype=bool)
    bootstrap = {}
    if n_scored:
        for cond in HEADLINE:
            numer = (scored["condition"] == cond).to_numpy(bool) & eligible_mask
            bootstrap[cond] = day_block_share_ci(numer.astype(float), eligible_mask, days_scored)
        disagree_numer = scored["condition"].isin(["G+S", "R+B"]).to_numpy(bool) & eligible_mask
        bootstrap["supporting_disagreement_share"] = day_block_share_ci(
            disagree_numer.astype(float), eligible_mask, days_scored
        )

    audit = {
        "window": window,
        "horizon": horizon,
        "declared_lo": spec["lo"],
        "declared_hi": spec["hi"],
        "load_start": spec["load_start"],
        "load_end": spec["load_end"],
        "n_complete_bars": n,
        "burn": int(burn),
        "n_burn_complete_bars": n_burn,
        "n_post_burn_outside_window_before_t1": n_outside,
        "n_dropped_missing_or_incomplete_t1": n_missing_t1,
        "n_scored": n_scored,
        "n_eligible": n_eligible,
        "unique_scored_days": unique_days,
        "n_origins_outside_declared_lo_hi": outside_after_clip,
        "n_scored_2022_10_31": n_scored_20221031,
        "first_scored_open_utc": utc_iso(int(scored["open_time_ms"].iloc[0])) if n_scored else None,
        "last_scored_open_utc": utc_iso(int(scored["open_time_ms"].iloc[-1])) if n_scored else None,
        "ledger": {
            "n_expected_slots": meta["n_expected_slots"],
            "n_complete": meta["n_complete"],
            "n_incomplete": meta["n_incomplete"],
            "n_missing": meta["n_missing"],
        },
        "audit_clean": outside_after_clip == 0 and n_scored_20221031 == 0,
        "thin_window": unique_days < 60,
        "label": "INCONCLUSIVE / thin" if unique_days < 60 else ("DESCRIBED" if outside_after_clip == 0 and n_scored_20221031 == 0 else "AUDIT_FAIL"),
        "windows_agree_label": "NOT_APPLIED — Stage 2 contrasts are not authorized in this Q1 run",
    }

    return {
        "window": window,
        "horizon": horizon,
        "role": "previously examined; not an untouched holdout",
        "n_min": n_min,
        "audit": audit,
        "qc": qc,
        "overall": overall,
        "by_utc_hour": by_hour,
        "by_volatility_state": by_state,
        "by_R_vol_tercile": tercile_freq("terc_vol"),
        "supporting_by_R_n_tercile": tercile_freq("terc_n"),
        "supporting_by_R_avpt_tercile": tercile_freq("terc_avpt"),
        "bootstrap": bootstrap,
        "hard_stop": {
            "q2_q5_executed": False,
            "t_plus_1_outcomes_computed": False,
            "t_plus_1_used_only_as_existence_check": True,
        },
    }


def json_default(obj: Any) -> Any:
    if isinstance(obj, (np.floating,)):
        return float(obj)
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    raise TypeError(type(obj))


def main() -> None:
    RESULTS.mkdir(parents=True, exist_ok=True)
    verification = verify_inputs()
    mvc002 = _load_mvc002()
    tables = {}
    audits = []
    for window, path in PARQUET.items():
        print(f"load {window}", flush=True)
        df = pd.read_parquet(path)
        spec = WINDOWS[window]
        lo_load = ms(spec["load_start"])
        hi_load = ms(spec["load_end"])
        df = df.loc[(df["open_time_ms"] >= lo_load) & (df["open_time_ms"] <= hi_load)].copy()
        for horizon in ("15m", "1h"):
            print(f"Q1 {window} {horizon}", flush=True)
            block = characterize_window_horizon(window, horizon, df, mvc002)
            tables[f"{window}__{horizon}"] = block
            audits.append(block["audit"])
            out_path = RESULTS / f"q1_{window}_{horizon}.json"
            out_path.write_text(json.dumps(block, indent=2, default=json_default) + "\n", encoding="utf-8")

    if any(a["n_origins_outside_declared_lo_hi"] != 0 or a["n_scored_2022_10_31"] != 0 for a in audits):
        raise SystemExit("window audit failed")

    manifest = {
        "stage": "MVC-005 Stage 1 Q1 only",
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "git_head": None,
        "predeclaration": str(PREDECLARATION.relative_to(ROOT)),
        "predeclaration_sha256": verification["predeclaration_sha256"],
        "aggregation": "research/mvc005/calendar_aggregate.py calendar buckets; consecutive-row reshape not used",
        "gap_2023_03_24": "preserved; not repaired",
        "gap_2023_03_24_detail": {
            "missing_1m_opens_utc": "2023-03-24T12:40:00+00:00 through 2023-03-24T13:59:00+00:00",
            "n_missing_minutes": 80,
            "repaired": False,
        },
        "runner": "scripts/mvc005_q1_stage1.py",
        "bootstrap": {"block": "utc_calendar_day", "B": BOOT_B, "seed": BOOT_SEED, "interval": "90%"},
        "windows_pooled": False,
        "horizons_pooled": False,
        "q2_q5_executed": False,
        "t_plus_1_outcomes_computed": False,
        "input_verification": {
            "ok": verification["ok"],
            "n_archives_checked": verification["n_archives_checked"],
            "n_parquet_checked": verification["n_parquet_checked"],
            "archives": verification["archives"],
            "parquet": verification["parquet"],
        },
        "audits": audits,
        "exclusions": [
            {
                "window": a["window"],
                "horizon": a["horizon"],
                "burn_complete_bars": a["n_burn_complete_bars"],
                "post_burn_outside_declared_window": a["n_post_burn_outside_window_before_t1"],
                "dropped_missing_or_incomplete_t1": a["n_dropped_missing_or_incomplete_t1"],
                "ledger_incomplete": a["ledger"]["n_incomplete"],
                "ledger_missing": a["ledger"]["n_missing"],
                "qc_excluded_from_four_condition_denominator": {
                    "doji": tables[f"{a['window']}__{a['horizon']}"]["qc"]["doji"],
                    "exactly_balanced_flow": tables[f"{a['window']}__{a['horizon']}"]["qc"]["exactly_balanced_flow"],
                    "invalid_flow": tables[f"{a['window']}__{a['horizon']}"]["qc"]["invalid_flow"],
                    "invalid_candle": tables[f"{a['window']}__{a['horizon']}"]["qc"]["invalid_candle"],
                    "unscored_scale": tables[f"{a['window']}__{a['horizon']}"]["qc"]["unscored_scale"],
                    "note": "QC rows may overlap. Unscored scale is reported and does not by itself drop a four-condition origin from Q1 frequency tables.",
                },
            }
            for a in audits
        ],
        "result_files": sorted(p.name for p in RESULTS.glob("q1_previously-examined-*.json")),
        "result_sha256": {
            p.name: sha256_file(p) for p in sorted(RESULTS.glob("q1_previously-examined-*.json"))
        },
    }
    try:
        import subprocess

        manifest["git_head"] = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    except Exception:
        manifest["git_head"] = None
    (RESULTS / "q1_execution_manifest.json").write_text(
        json.dumps(manifest, indent=2, default=json_default) + "\n", encoding="utf-8"
    )
    (RESULTS / "q1_window_audit.json").write_text(json.dumps(audits, indent=2) + "\n", encoding="utf-8")
    print("Q1 complete", flush=True)


if __name__ == "__main__":
    main()
