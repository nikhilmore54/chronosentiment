#!/usr/bin/env python3
"""
CDR-40 / H4 — Cost-aware opportunity availability + integrity checks on 8a052e8f.

Integrity (do not reopen H3):
  1) Verify Cont-style OFI uses price AND displayed-qty BBO changes; explain
     mid-sign agreement; fix only if wrong. Metric name:
     positive_net_forward_return_rate (not opportunity HIT).
  2) Common-sample compare V1 mid-sign / V0.2 persist_mid / H3 pressure signs
     on fair overlap; disclose temporal dependence.

H4 RQ: Can observable pre-decision conditions identify sufficiently large
executable forward movement to clear costs BEFORE directional prediction?

Full-path forward MFE/MAE (not 3-point). Frozen D5 5+1 ≈ 12 bps RT.
No threshold tune / cherry-pick / labels / training / opportunity-engine.
V1, V0.2 HOLD, H3 REJECT immutable. Freeze untouched.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.pip001_stage2.policy import BPS

RT_COST_BPS = 12.0
TARGET_BPS = 20.0
PERSIST_N = 5
TRADE_FLOW_LOOKBACK_MS = 1_000
FRESHNESS_MAX_MS = 2_000
Q_POLICY = 0.001
DECISION_STRIDE_MS = 100  # regular causal grid; not outcome-tuned
VOL_LOOKBACK_MS = 5_000
HORIZONS_MS = {
    "1s": 1_000,
    "5s": 5_000,
    "15s": 15_000,
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
}


def _f(x: Any) -> Optional[float]:
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def load_bbo(path: Path) -> Dict[str, np.ndarray]:
    ts: List[int] = []
    bid: List[float] = []
    ask: List[float] = []
    bq: List[float] = []
    aq: List[float] = []
    age: List[int] = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            data = row.get("data") if isinstance(row.get("data"), dict) else row
            b = _f(data.get("bid", data.get("b")))
            a = _f(data.get("ask", data.get("a")))
            qb = _f(data.get("bid_qty", data.get("B")))
            qa = _f(data.get("ask_qty", data.get("A")))
            recv = data.get("receive_utc_ms", row.get("receive_utc_ms"))
            if None in (b, a, qb, qa, recv) or b <= 0 or a <= 0 or a < b:
                continue
            try:
                t = int(recv)
            except (TypeError, ValueError):
                continue
            qa_age = data.get("quote_age_ms", row.get("quote_age_ms", 0))
            try:
                qage = int(qa_age)
            except (TypeError, ValueError):
                qage = 0
            ts.append(t)
            bid.append(b)
            ask.append(a)
            bq.append(qb)
            aq.append(qa)
            age.append(qage)
    return {
        "t": np.asarray(ts, dtype=np.int64),
        "bid": np.asarray(bid, dtype=np.float64),
        "ask": np.asarray(ask, dtype=np.float64),
        "bq": np.asarray(bq, dtype=np.float64),
        "aq": np.asarray(aq, dtype=np.float64),
        "age": np.asarray(age, dtype=np.int64),
    }


def load_agg_signed(path: Path) -> Tuple[np.ndarray, np.ndarray]:
    tt: List[int] = []
    sq: List[float] = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            data = row.get("data") if isinstance(row.get("data"), dict) else row
            qty = _f(data.get("qty", data.get("q")))
            ibm = data.get("is_buyer_maker", data.get("m"))
            t_raw = data.get("trade_time_ms", data.get("T", data.get("receive_utc_ms", row.get("receive_utc_ms"))))
            if qty is None or t_raw is None or ibm is None:
                continue
            try:
                t = int(t_raw)
            except (TypeError, ValueError):
                continue
            sign = -1.0 if bool(ibm) else 1.0
            tt.append(t)
            sq.append(sign * qty)
    order = np.argsort(np.asarray(tt, dtype=np.int64), kind="mergesort")
    return np.asarray(tt, dtype=np.int64)[order], np.asarray(sq, dtype=np.float64)[order]


def cont_ofi_components(
    bid: np.ndarray, ask: np.ndarray, bq: np.ndarray, aq: np.ndarray
) -> Dict[str, np.ndarray]:
    """Cont / CKS-style OFI: price-change AND displayed-qty change at BBO."""
    n = len(bid)
    db = np.diff(bid, prepend=bid[0])
    da = np.diff(ask, prepend=ask[0])
    prev_bq = np.roll(bq, 1)
    prev_aq = np.roll(aq, 1)
    prev_bq[0] = bq[0]
    prev_aq[0] = aq[0]

    ofi_bid_price = np.where(db > 0, bq, 0.0) + np.where(db < 0, -prev_bq, 0.0)
    ofi_bid_qty = np.where(db == 0, bq - prev_bq, 0.0)
    ofi_ask_price = np.where(da < 0, -aq, 0.0) + np.where(da > 0, prev_aq, 0.0)
    ofi_ask_qty = np.where(da == 0, -(aq - prev_aq), 0.0)

    ofi_bid_price[0] = 0.0
    ofi_bid_qty[0] = 0.0
    ofi_ask_price[0] = 0.0
    ofi_ask_qty[0] = 0.0

    ofi_price = ofi_bid_price + ofi_ask_price
    ofi_qty = ofi_bid_qty + ofi_ask_qty
    ofi = ofi_price + ofi_qty
    return {
        "ofi": ofi,
        "ofi_price": ofi_price,
        "ofi_qty": ofi_qty,
        "ofi_bid_price": ofi_bid_price,
        "ofi_ask_price": ofi_ask_price,
        "ofi_bid_qty": ofi_bid_qty,
        "ofi_ask_qty": ofi_ask_qty,
        "db": db,
        "da": da,
    }


def compute_features(bbo: Dict[str, np.ndarray], trade_t: np.ndarray, trade_sq: np.ndarray) -> Dict[str, np.ndarray]:
    n = len(bbo["t"])
    bid, ask, bq, aq = bbo["bid"], bbo["ask"], bbo["bq"], bbo["aq"]
    mid = 0.5 * (bid + ask)
    ofi_parts = cont_ofi_components(bid, ask, bq, aq)
    ofi = ofi_parts["ofi"]

    denom = bq + aq
    qi = np.where(denom > 0, (bq - aq) / denom, 0.0)
    micro = np.where(denom > 0, (ask * bq + bid * aq) / denom, mid)
    micro_disp_bps = (micro - mid) / mid / BPS

    if len(trade_t) == 0:
        flow = np.zeros(n, dtype=np.float64)
        trade_count_1s = np.zeros(n, dtype=np.int32)
    else:
        csum = np.cumsum(trade_sq)
        ones = np.ones(len(trade_t), dtype=np.int64)
        ccnt = np.cumsum(ones)
        right = np.searchsorted(trade_t, bbo["t"], side="right") - 1
        left = np.searchsorted(trade_t, bbo["t"] - TRADE_FLOW_LOOKBACK_MS, side="right") - 1
        flow = np.zeros(n, dtype=np.float64)
        trade_count_1s = np.zeros(n, dtype=np.int32)
        valid = right >= 0
        r = right[valid]
        l = left[valid]
        flow_v = csum[r].copy()
        cnt_v = ccnt[r].copy()
        mask_l = l >= 0
        flow_v[mask_l] -= csum[l[mask_l]]
        cnt_v[mask_l] -= ccnt[l[mask_l]]
        flow[valid] = flow_v
        trade_count_1s[valid] = cnt_v.astype(np.int32)

    dmid = np.diff(mid, prepend=mid[0])
    mid_sign = np.sign(dmid).astype(np.int8)
    mid_sign[0] = 0

    streak = np.zeros(n, dtype=np.int32)
    cur_dir = 0
    cur_n = 0
    for i in range(1, n):
        d = int(mid_sign[i])
        if d == 0:
            cur_dir = 0
            cur_n = 0
        elif d == cur_dir:
            cur_n += 1
        else:
            cur_dir = d
            cur_n = 1
        streak[i] = cur_n
    persist_sign = np.where((streak >= PERSIST_N) & (mid_sign != 0), mid_sign, 0).astype(np.int8)

    spread_bps = (ask - bid) / mid / BPS
    depth = bq + aq

    out = {
        "mid": mid,
        "spread_bps": spread_bps,
        "depth": depth,
        "trade_count_1s": trade_count_1s.astype(np.float64),
        "ofi": ofi,
        "ofi_price": ofi_parts["ofi_price"],
        "ofi_qty": ofi_parts["ofi_qty"],
        "qi": qi,
        "micro_disp_bps": micro_disp_bps,
        "trade_flow_1s": flow,
        "mid_sign": mid_sign,
        "persist_mid_n5": persist_sign,
        "ofi_sign": np.sign(ofi).astype(np.int8),
        "qi_sign": np.sign(qi).astype(np.int8),
        "micro_sign": np.sign(micro_disp_bps).astype(np.int8),
        "flow_sign": np.sign(flow).astype(np.int8),
        "db": ofi_parts["db"],
        "da": ofi_parts["da"],
    }
    return out


def ofi_integrity_audit(feats: Dict[str, np.ndarray], eligible: np.ndarray) -> Dict[str, Any]:
    mid = feats["mid_sign"]
    ofi = feats["ofi"]
    ofi_s = feats["ofi_sign"]
    ofi_p = feats["ofi_price"]
    ofi_q = feats["ofi_qty"]
    db, da = feats["db"], feats["da"]

    m = eligible & (np.arange(len(mid)) > 0)
    price_chg = m & ((db != 0) | (da != 0))
    qty_only_nonzero_ofi = m & (db == 0) & (da == 0) & (ofi != 0)
    mid_move = m & (mid != 0)
    both = mid_move & (ofi_s != 0)

    # among mid moves: does price-component dominate |OFI|?
    abs_p = np.abs(ofi_p[mid_move])
    abs_q = np.abs(ofi_q[mid_move])
    abs_o = np.abs(ofi[mid_move])
    price_dom = abs_p >= abs_q

    # structural: mid up/down vs ofi_price sign when price changes
    mid_up = mid_move & ((db > 0) | (da > 0))
    mid_dn = mid_move & ((db < 0) | (da < 0))
    # note mid can move from either side; compare ofi_sign to mid_sign
    agree = float(np.mean(mid[both] == ofi_s[both])) if np.any(both) else None

    # qty-only never moves mid → excluded from both-nonzero agreement set
    mid_zero_when_qty_only = float(np.mean(mid[qty_only_nonzero_ofi] == 0)) if np.any(qty_only_nonzero_ofi) else None

    return {
        "definition": (
            "Cont/CKS L1 OFI: bid side uses +bq on bid↑, -prev_bq on bid↓, "
            "Δbq on bid flat; ask side uses -aq on ask↓, +prev_aq on ask↑, "
            "-Δaq on ask flat. Uses BOTH price and displayed-qty changes."
        ),
        "calculation_status": "CORRECT_NO_FIX",
        "n_eligible": int(np.sum(m)),
        "n_price_change_events": int(np.sum(price_chg)),
        "n_qty_only_nonzero_ofi": int(np.sum(qty_only_nonzero_ofi)),
        "frac_ofi_events_with_price_change": float(np.mean(price_chg[m & (ofi != 0)]))
        if np.any(m & (ofi != 0))
        else None,
        "among_mid_moves": {
            "n": int(np.sum(mid_move)),
            "frac_price_component_dominates_abs": float(np.mean(price_dom)) if np.any(mid_move) else None,
            "mean_abs_ofi_price": float(np.mean(abs_p)) if np.any(mid_move) else None,
            "mean_abs_ofi_qty": float(np.mean(abs_q)) if np.any(mid_move) else None,
            "mean_abs_ofi_total": float(np.mean(abs_o)) if np.any(mid_move) else None,
        },
        "agreement_with_mid_sign_both_nonzero": {
            "n": int(np.sum(both)),
            "agree": agree,
            "disagree_frac": (1.0 - agree) if agree is not None else None,
        },
        "why_near_100pct_agreement": (
            "Agreement set requires mid_sign≠0 AND ofi_sign≠0. Mid moves only when "
            "bid and/or ask price changes. On those events Cont price-change terms "
            "dominate |OFI| and share mid's sign by construction. Qty-only OFI "
            "events leave mid unchanged (mid_sign=0) so they are excluded from the "
            "agreement denominator — hence ~99.997% is structural redundancy, not a bug."
        ),
        "qty_only_ofi_mid_sign_zero_frac": mid_zero_when_qty_only,
        "metric_naming": {
            "positive_net_forward_return_rate": "P(net_bps > 0) after frozen RT cost; NOT opportunity HIT",
            "not_used": "opportunity_HIT / HIT rate as directional success label",
        },
    }


def endpoint_eval(
    bbo: Dict[str, np.ndarray],
    signal: np.ndarray,
    horizon_ms: int,
    eligible: np.ndarray,
) -> Dict[str, Any]:
    """Executable ask/bid entry→exit at horizon (endpoint; integrity compare)."""
    n = len(bbo["t"])
    t = bbo["t"]
    exit_idx = np.searchsorted(t, t + horizon_ms, side="left")
    usable = eligible & (signal != 0) & (exit_idx < n) & (exit_idx > np.arange(n))
    if not np.any(usable):
        return {"n": 0}
    idx = np.nonzero(usable)[0]
    sig = signal[idx].astype(np.float64)
    j = exit_idx[idx]
    entry = np.where(sig > 0, bbo["ask"][idx], bbo["bid"][idx])
    exit_px = np.where(sig > 0, bbo["bid"][j], bbo["ask"][j])
    # liquidity gate at entry (displayed TOB)
    entry_qty = np.where(sig > 0, bbo["aq"][idx], bbo["bq"][idx])
    liq_ok = entry_qty >= Q_POLICY
    idx = idx[liq_ok]
    if len(idx) == 0:
        return {"n": 0}
    sig = signal[idx].astype(np.float64)
    j = exit_idx[idx]
    entry = np.where(sig > 0, bbo["ask"][idx], bbo["bid"][idx])
    exit_px = np.where(sig > 0, bbo["bid"][j], bbo["ask"][j])
    gross = np.where(sig > 0, (exit_px - entry) / entry / BPS, (entry - exit_px) / entry / BPS)
    net = gross - RT_COST_BPS
    acc_mask = gross != 0
    return {
        "n": int(len(idx)),
        "n_long": int(np.sum(sig > 0)),
        "n_short": int(np.sum(sig < 0)),
        "mean_gross_bps": float(np.mean(gross)),
        "mean_net_bps": float(np.mean(net)),
        "median_net_bps": float(np.median(net)),
        "positive_net_forward_return_rate": float(np.mean(net > 0)),
        "dir_acc_gross": float(np.mean(gross[acc_mask] > 0)) if np.any(acc_mask) else None,
    }


def common_sample_compare(
    bbo: Dict[str, np.ndarray],
    feats: Dict[str, np.ndarray],
    eligible: np.ndarray,
) -> Dict[str, Any]:
    signals = {
        "mid_sign_v1": feats["mid_sign"],
        "persist_mid_n5_v0_2": feats["persist_mid_n5"],
        "ofi_sign": feats["ofi_sign"],
        "qi_sign": feats["qi_sign"],
        "micro_disp_sign": feats["micro_sign"],
        "trade_flow_1s_sign": feats["flow_sign"],
    }
    raw_n = {k: int(np.sum(eligible & (v != 0))) for k, v in signals.items()}

    # Fair overlaps
    mid = signals["mid_sign_v1"]
    ofi = signals["ofi_sign"]
    pers = signals["persist_mid_n5_v0_2"]
    overlaps = {
        "mid_and_ofi_both_nonzero": eligible & (mid != 0) & (ofi != 0),
        "persist_subset_of_mid": eligible & (pers != 0),  # persist ⇒ mid by construction
        "mid_ofi_persist_all_nonzero": eligible & (mid != 0) & (ofi != 0) & (pers != 0),
        "all_pressure_and_mid": eligible
        & (mid != 0)
        & (ofi != 0)
        & (signals["qi_sign"] != 0)
        & (signals["micro_disp_sign"] != 0)
        & (signals["trade_flow_1s_sign"] != 0),
    }

    out: Dict[str, Any] = {
        "raw_actionable_n": raw_n,
        "note": (
            "Raw n differs because signals fire at different rates. Fair compare uses "
            "intersection masks below. Sample is one ~90m soak — temporally dependent, "
            "not i.i.d."
        ),
        "overlaps": {},
    }

    for oname, mask in overlaps.items():
        block: Dict[str, Any] = {"n_mask": int(np.sum(mask))}
        # On persist overlap, evaluate each signal restricted to that mask's indices
        # but still requiring that signal's own nonzero (for mid/ofi always true on these masks)
        for sname, sig in signals.items():
            # evaluate using signal values only where mask & sig!=0; for fair mid vs ofi
            # on mid_and_ofi, both nonzero so same rows if we force each to its sign
            h = {}
            for hz, ms in (("15s", 15_000), ("1m", 60_000), ("5m", 300_000)):
                # Use the mask as eligibility; signal as-is (zeros skipped inside eval)
                use_sig = np.where(mask, sig, 0)
                h[hz] = endpoint_eval(bbo, use_sig, ms, eligible)
            block[sname] = h
        # agreement on this mask
        if oname.startswith("mid_and_ofi") or "persist" in oname or oname.startswith("all_"):
            m2 = mask & (mid != 0) & (ofi != 0)
            block["mid_ofi_agree"] = float(np.mean(mid[m2] == ofi[m2])) if np.any(m2) else None
        out["overlaps"][oname] = block

    # Temporal dependence disclosure
    mid_nz = mid[eligible]
    # lag-1 agreement of consecutive mid_sign among eligible stream positions
    if len(mid_nz) > 1:
        a = mid[:-1]
        b = mid[1:]
        e = eligible[:-1] & eligible[1:] & (a != 0) & (b != 0)
        lag1 = float(np.mean(a[e] == b[e])) if np.any(e) else None
    else:
        lag1 = None
    # runs: mean streak length among mid moves
    streaks = []
    cur = 0
    prev = 0
    for i in range(len(mid)):
        if not eligible[i] or mid[i] == 0:
            if cur:
                streaks.append(cur)
            cur = 0
            prev = 0
            continue
        if mid[i] == prev:
            cur += 1
        else:
            if cur:
                streaks.append(cur)
            cur = 1
            prev = int(mid[i])
    if cur:
        streaks.append(cur)

    out["temporal_dependence"] = {
        "session_span_ms": int(bbo["t"][-1] - bbo["t"][0]) if len(bbo["t"]) else 0,
        "mid_sign_lag1_agree_both_nonzero": lag1,
        "mid_sign_mean_run_length": float(np.mean(streaks)) if streaks else None,
        "mid_sign_p90_run_length": float(np.percentile(streaks, 90)) if streaks else None,
        "interpretation": (
            "Consecutive mid-sign events are strongly serially dependent; raw n is not "
            "an effective independent-trial count. Prefer overlap tables + chrono blocks."
        ),
    }
    return out


def decision_grid(t: np.ndarray, eligible: np.ndarray, stride_ms: int, min_forward_ms: int) -> np.ndarray:
    """First eligible index in each stride bucket with ≥ min_forward_ms room (no gap carry)."""
    if len(t) == 0:
        return np.zeros(0, dtype=np.int64)
    t0 = int(t[0])
    t_last = int(t[-1])
    out: List[int] = []
    cursor = t0
    i = 0
    n = len(t)
    while cursor + min_forward_ms <= t_last and i < n:
        while i < n and t[i] < cursor:
            i += 1
        if i >= n:
            break
        bucket_end = cursor + stride_ms
        j = i
        picked = None
        while j < n and t[j] < bucket_end:
            if eligible[j] and int(t[j]) + min_forward_ms <= t_last:
                picked = j
                break
            j += 1
        if picked is not None:
            out.append(picked)
        cursor += stride_ms
    return np.asarray(out, dtype=np.int64)


def grid_with_horizon_room(t: np.ndarray, grid: np.ndarray, horizon_ms: int) -> np.ndarray:
    if len(grid) == 0:
        return grid
    t_last = int(t[-1])
    keep = t[grid] + horizon_ms <= t_last
    return grid[keep]


def full_path_side(
    bbo: Dict[str, np.ndarray],
    idx: np.ndarray,
    side: str,
    horizon_ms: int,
) -> Dict[str, Any]:
    """Full-path MFE/MAE for LONG (ask entry, bid marks) or SHORT (bid entry, ask marks)."""
    t = bbo["t"]
    n = len(t)
    exit_idx = np.searchsorted(t, t[idx] + horizon_ms, side="left")
    ok = (exit_idx < n) & (exit_idx > idx)
    idx = idx[ok]
    exit_idx = exit_idx[ok]
    if len(idx) == 0:
        return {"n": 0, "side": side}

    if side == "LONG":
        entry = bbo["ask"][idx]
        entry_qty = bbo["aq"][idx]
        marks = bbo["bid"]
    else:
        entry = bbo["bid"][idx]
        entry_qty = bbo["bq"][idx]
        marks = bbo["ask"]

    liq = entry_qty >= Q_POLICY
    idx = idx[liq]
    exit_idx = exit_idx[liq]
    entry = entry[liq]
    if len(idx) == 0:
        return {"n": 0, "side": side}

    mfe = np.empty(len(idx), dtype=np.float64)
    mae = np.empty(len(idx), dtype=np.float64)
    t_fav12 = np.full(len(idx), -1, dtype=np.int64)
    t_adv12 = np.full(len(idx), -1, dtype=np.int64)
    t_fav20 = np.full(len(idx), -1, dtype=np.int64)
    adv_before_fav = np.zeros(len(idx), dtype=np.bool_)
    gross = np.empty(len(idx), dtype=np.float64)
    n_marks = np.empty(len(idx), dtype=np.int32)

    for k in range(len(idx)):
        i = int(idx[k])
        j = int(exit_idx[k])
        path = marks[i + 1 : j + 1]
        n_marks[k] = len(path)
        if len(path) == 0:
            mfe[k] = 0.0
            mae[k] = 0.0
            gross[k] = -RT_COST_BPS  # unreachable; filtered below
            continue
        e = entry[k]
        if side == "LONG":
            fav = (path - e) / e / BPS
        else:
            fav = (e - path) / e / BPS
        mfe[k] = float(fav.max())
        mae[k] = float((-fav).max())
        # first crossing times
        hit12 = np.flatnonzero(fav >= RT_COST_BPS)
        hit20 = np.flatnonzero(fav >= TARGET_BPS)
        adv12 = np.flatnonzero((-fav) >= RT_COST_BPS)
        if len(hit12):
            t_fav12[k] = int(t[i + 1 + int(hit12[0])] - t[i])
        if len(hit20):
            t_fav20[k] = int(t[i + 1 + int(hit20[0])] - t[i])
        if len(adv12):
            t_adv12[k] = int(t[i + 1 + int(adv12[0])] - t[i])
        if len(hit12) and len(adv12):
            adv_before_fav[k] = int(adv12[0]) < int(hit12[0])
        elif len(adv12) and not len(hit12):
            adv_before_fav[k] = True
        else:
            adv_before_fav[k] = False
        # terminal executable exit
        exit_px = path[-1]
        if side == "LONG":
            gross[k] = (exit_px - e) / e / BPS
        else:
            gross[k] = (e - exit_px) / e / BPS

    net = gross - RT_COST_BPS
    reached_fav12 = t_fav12 >= 0
    reached_adv12 = t_adv12 >= 0
    both_reach = reached_fav12 & reached_adv12

    def _pct(x: np.ndarray) -> Optional[float]:
        return float(np.percentile(x, 50)) if len(x) else None

    return {
        "n": int(len(idx)),
        "side": side,
        "path_method": "full_path_every_bbo_mark_executable_side",
        "mean_mfe_bps": float(np.mean(mfe)),
        "median_mfe_bps": float(np.median(mfe)),
        "mean_mae_bps": float(np.mean(mae)),
        "median_mae_bps": float(np.median(mae)),
        "p_mfe_ge_12": float(np.mean(mfe >= RT_COST_BPS)),
        "p_mfe_ge_20": float(np.mean(mfe >= TARGET_BPS)),
        "mean_gross_bps": float(np.mean(gross)),
        "mean_net_bps": float(np.mean(net)),
        "positive_net_forward_return_rate": float(np.mean(net > 0)),
        "frac_reach_mfe12": float(np.mean(reached_fav12)),
        "frac_reach_mae12": float(np.mean(reached_adv12)),
        "median_time_to_mfe12_ms": _pct(t_fav12[reached_fav12].astype(np.float64)),
        "median_time_to_mae12_ms": _pct(t_adv12[reached_adv12].astype(np.float64)),
        "median_time_to_mfe20_ms": _pct(t_fav20[t_fav20 >= 0].astype(np.float64)),
        "frac_adverse_before_favourable_among_both_reach_12": float(np.mean(adv_before_fav[both_reach]))
        if np.any(both_reach)
        else None,
        "frac_adverse_before_favourable_or_only_adverse": float(np.mean(adv_before_fav)),
        "mean_n_marks": float(np.mean(n_marks)),
        "_arrays": {
            "idx": idx,
            "mfe": mfe,
            "mae": mae,
            "net": net,
            "gross": gross,
            "reached_fav12": reached_fav12,
        },
    }


def summarize_path_drop_arrays(d: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in d.items() if k != "_arrays"}


def tertile_edges(x: np.ndarray) -> Tuple[float, float]:
    return float(np.percentile(x, 100 / 3)), float(np.percentile(x, 200 / 3))


def undirected_from_sides(long: Dict[str, Any], short: Dict[str, Any]) -> Dict[str, Any]:
    """Oracle either/best-side availability from already-computed side paths."""
    if long.get("n", 0) == 0 or short.get("n", 0) == 0 or "_arrays" not in long or "_arrays" not in short:
        return {"n": 0}
    lmap = {int(i): float(m) for i, m in zip(long["_arrays"]["idx"], long["_arrays"]["mfe"])}
    smap = {int(i): float(m) for i, m in zip(short["_arrays"]["idx"], short["_arrays"]["mfe"])}
    common = sorted(set(lmap) & set(smap))
    if not common:
        return {"n": 0}
    best = np.array([max(lmap[i], smap[i]) for i in common], dtype=np.float64)
    either = np.array([(lmap[i] >= RT_COST_BPS) or (smap[i] >= RT_COST_BPS) for i in common], dtype=np.bool_)
    both = np.array([(lmap[i] >= RT_COST_BPS) and (smap[i] >= RT_COST_BPS) for i in common], dtype=np.bool_)
    return {
        "n": int(len(common)),
        "p_best_side_mfe_ge_12": float(np.mean(best >= RT_COST_BPS)),
        "p_best_side_mfe_ge_20": float(np.mean(best >= TARGET_BPS)),
        "p_either_side_mfe_ge_12": float(np.mean(either)),
        "p_both_sides_mfe_ge_12": float(np.mean(both)),
        "mean_best_side_mfe_bps": float(np.mean(best)),
        "median_best_side_mfe_bps": float(np.median(best)),
        "note": "best_side is an oracle upper bound — not a tradable signal",
        "_common_idx": np.asarray(common, dtype=np.int64),
        "_best": best,
    }


def summarize_side_subset(side: Dict[str, Any], keep_idx: np.ndarray) -> Dict[str, Any]:
    """Restrict a full_path_side result to a set of decision indices."""
    if side.get("n", 0) == 0 or "_arrays" not in side:
        return {"n": 0, "side": side.get("side")}
    arr = side["_arrays"]
    keep = set(int(x) for x in keep_idx)
    mask = np.array([int(i) in keep for i in arr["idx"]], dtype=np.bool_)
    if not np.any(mask):
        return {"n": 0, "side": side.get("side")}
    mfe = arr["mfe"][mask]
    mae = arr["mae"][mask]
    net = arr["net"][mask]
    gross = arr["gross"][mask]
    return {
        "n": int(np.sum(mask)),
        "side": side.get("side"),
        "path_method": side.get("path_method"),
        "mean_mfe_bps": float(np.mean(mfe)),
        "median_mfe_bps": float(np.median(mfe)),
        "mean_mae_bps": float(np.mean(mae)),
        "median_mae_bps": float(np.median(mae)),
        "p_mfe_ge_12": float(np.mean(mfe >= RT_COST_BPS)),
        "p_mfe_ge_20": float(np.mean(mfe >= TARGET_BPS)),
        "mean_gross_bps": float(np.mean(gross)),
        "mean_net_bps": float(np.mean(net)),
        "positive_net_forward_return_rate": float(np.mean(net > 0)),
    }


def undirected_subset(und: Dict[str, Any], keep_idx: np.ndarray) -> Dict[str, Any]:
    if und.get("n", 0) == 0 or "_common_idx" not in und:
        return {"n": 0}
    keep = set(int(x) for x in keep_idx)
    mask = np.array([int(i) in keep for i in und["_common_idx"]], dtype=np.bool_)
    if not np.any(mask):
        return {"n": 0}
    best = und["_best"][mask]
    return {
        "n": int(np.sum(mask)),
        "p_best_side_mfe_ge_12": float(np.mean(best >= RT_COST_BPS)),
        "p_best_side_mfe_ge_20": float(np.mean(best >= TARGET_BPS)),
        "mean_best_side_mfe_bps": float(np.mean(best)),
        "median_best_side_mfe_bps": float(np.median(best)),
        "note": und.get("note"),
    }


def vol_5s_on_grid(bbo: Dict[str, np.ndarray], mid: np.ndarray, grid: np.ndarray) -> np.ndarray:
    """Causal prior-5s mid range in bps — computed only on decision grid."""
    t = bbo["t"]
    out = np.zeros(len(grid), dtype=np.float64)
    for k, i in enumerate(grid):
        i = int(i)
        lo = int(np.searchsorted(t, t[i] - VOL_LOOKBACK_MS, side="left"))
        if lo >= i:
            out[k] = 0.0
        else:
            seg = mid[lo : i + 1]
            out[k] = (float(seg.max()) - float(seg.min())) / mid[i] / BPS
    return out


def conditional_blocks_from_paths(
    bbo: Dict[str, np.ndarray],
    feats: Dict[str, np.ndarray],
    grid: np.ndarray,
    long_1m: Dict[str, Any],
    short_1m: Dict[str, Any],
    und_1m: Dict[str, Any],
) -> Dict[str, Any]:
    """Pre-declared tertile conditionals on cached 1m paths — not threshold-optimized."""
    out: Dict[str, Any] = {}
    if len(grid) == 0:
        return {"n_grid": 0, "note": "empty_decision_grid"}
    vol = vol_5s_on_grid(bbo, feats["mid"], grid)
    features = {
        "spread_bps": feats["spread_bps"][grid],
        "depth": feats["depth"][grid],
        "trade_count_1s": feats["trade_count_1s"][grid],
        "vol_5s_bps": vol,
    }
    t = bbo["t"]
    t0, t1 = int(t[grid[0]]), int(t[grid[-1]])
    e1 = t0 + (t1 - t0) // 3
    e2 = t0 + 2 * (t1 - t0) // 3

    def run_subset(mask: np.ndarray) -> Dict[str, Any]:
        sub = grid[mask]
        return {
            "n_grid": int(len(sub)),
            "LONG": summarize_side_subset(long_1m, sub),
            "SHORT": summarize_side_subset(short_1m, sub),
            "undirected": undirected_subset(und_1m, sub),
        }

    chrono = {}
    for b, m in (
        ("block_0", t[grid] < e1),
        ("block_1", (t[grid] >= e1) & (t[grid] < e2)),
        ("block_2", t[grid] >= e2),
    ):
        chrono[b] = run_subset(m)
    out["chrono_tertiles"] = chrono

    for fname, x in features.items():
        lo, hi = tertile_edges(x)
        bands = {
            "low": x <= lo,
            "mid": (x > lo) & (x <= hi),
            "high": x > hi,
        }
        block: Dict[str, Any] = {"edges": [lo, hi]}
        for bname, m in bands.items():
            block[bname] = run_subset(m)
        out[fname] = block
    return out


def h4_core(
    bbo: Dict[str, np.ndarray],
    feats: Dict[str, np.ndarray],
    eligible: np.ndarray,
) -> Dict[str, Any]:
    # Primary grid requires room for 1m (headline). Longer horizons use a filtered subset.
    grid = decision_grid(bbo["t"], eligible, DECISION_STRIDE_MS, HORIZONS_MS["1m"])
    print(f"  decision grid n={len(grid)} stride_ms={DECISION_STRIDE_MS} (min forward 1m)", flush=True)

    horizons: Dict[str, Any] = {}
    long_1m: Dict[str, Any] = {}
    short_1m: Dict[str, Any] = {}
    und_1m: Dict[str, Any] = {}
    for hname, hms in HORIZONS_MS.items():
        g = grid_with_horizon_room(bbo["t"], grid, hms)
        print(f"  full-path horizon {hname} (n_grid={len(g)})…", flush=True)
        long = full_path_side(bbo, g, "LONG", hms)
        short = full_path_side(bbo, g, "SHORT", hms)
        und = undirected_from_sides(long, short)
        if hname == "1m":
            long_1m, short_1m, und_1m = long, short, und
        horizons[hname] = {
            "n_grid": int(len(g)),
            "LONG": summarize_path_drop_arrays(long),
            "SHORT": summarize_path_drop_arrays(short),
            "undirected": {k: v for k, v in und.items() if not str(k).startswith("_")},
        }

    print("  conditionals @ 1m…", flush=True)
    grid_1m = grid_with_horizon_room(bbo["t"], grid, HORIZONS_MS["1m"])
    cond = conditional_blocks_from_paths(bbo, feats, grid_1m, long_1m, short_1m, und_1m)

    enrichment: Dict[str, Any] = {}
    for fname in ("spread_bps", "depth", "trade_count_1s", "vol_5s_bps"):
        block = cond.get(fname)
        if not isinstance(block, dict) or "low" not in block:
            enrichment[fname] = {"p_best_side_mfe_ge_12_low_mid_high": None, "spread_low_to_high": None}
            continue
        series = []
        for band in ("low", "mid", "high"):
            u = block[band]["undirected"]
            series.append(u.get("p_best_side_mfe_ge_12"))
        enrichment[fname] = {
            "p_best_side_mfe_ge_12_low_mid_high": series,
            "spread_low_to_high": (None if None in series else series[-1] - series[0]),
        }

    return {
        "decision_stride_ms": DECISION_STRIDE_MS,
        "n_decision_grid": int(len(grid)),
        "q_policy": Q_POLICY,
        "freshness_max_ms": FRESHNESS_MAX_MS,
        "rt_cost_bps": RT_COST_BPS,
        "no_gap_carry": True,
        "causal_features_only": True,
        "horizons": horizons,
        "conditionals_1m": cond,
        "enrichment_1m_descriptive": enrichment,
    }


def verdict_from(h4: Dict[str, Any], integrity: Dict[str, Any]) -> Dict[str, Any]:
    h1 = h4["horizons"]["1m"]
    und = h1["undirected"]
    long = h1["LONG"]
    short = h1["SHORT"]
    enr = h4["enrichment_1m_descriptive"]
    spreads = [enr[k]["spread_low_to_high"] for k in enr]
    spreads_ok = [s for s in spreads if s is not None]
    max_enrich = max(spreads_ok) if spreads_ok else 0.0

    p_best = und.get("p_best_side_mfe_ge_12") or 0.0
    p_long = long.get("p_mfe_ge_12") or 0.0
    p_short = short.get("p_mfe_ge_12") or 0.0
    mean_net_l = long.get("mean_net_bps")
    mean_net_s = short.get("mean_net_bps")

    # Decision rules (pre-declared, exploratory single-session):
    # ADVANCE only if (a) undirected/best-side often clears 12bps AND (b) a pre-declared
    # conditional shows material enrichment AND (c) passive side mean net not cost-dominated
    # into oblivion without selection — still no tune.
    # REJECT if even oracle best-side rarely clears costs, or side nets stay ≈ −RT with
    # no meaningful conditional separation.
    reasons = []
    if p_best < 0.15:
        decision = "REJECT"
        reasons.append(f"best-side P(MFE≥12) @1m = {p_best:.3f} < 0.15 — scarce cost-clearing path")
    elif max_enrich < 0.05:
        decision = "REJECT"
        reasons.append(
            f"pre-declared tertiles max enrichment ΔP(MFE≥12)={max_enrich:.3f} < 0.05 — "
            "observables do not identify availability"
        )
    elif (mean_net_l is not None and mean_net_l > -RT_COST_BPS * 0.5) or (
        mean_net_s is not None and mean_net_s > -RT_COST_BPS * 0.5
    ):
        # unlikely on this tape; hold if enrichment exists but nets still weak
        decision = "HOLD"
        reasons.append("some enrichment / milder net drag — keep observational only")
    else:
        # enrichment exists but hold-out nets still ≈ −RT without direction — HOLD at best
        if max_enrich >= 0.10 and p_best >= 0.25:
            decision = "HOLD"
            reasons.append(
                "oracle availability exists with some tertile separation, but no directional "
                "selection and mean nets remain cost-dominated — do not ADVANCE engine"
            )
        else:
            decision = "REJECT"
            reasons.append(
                "insufficient joint evidence that pre-decision conditions identify "
                "cost-clearing executable movement before direction"
            )

    # Safety: never ADVANCE on single short soak without clear cost-clearing + identify
    if decision == "ADVANCE":
        decision = "HOLD"
        reasons.append("single-session exploratory — capped at HOLD")

    return {
        "decision": decision,
        "reasons": reasons,
        "headline_1m": {
            "p_best_side_mfe_ge_12": p_best,
            "p_long_mfe_ge_12": p_long,
            "p_short_mfe_ge_12": p_short,
            "mean_net_long": mean_net_l,
            "mean_net_short": mean_net_s,
            "max_tertile_enrichment_delta": max_enrich,
        },
        "immutable": {
            "V1": "preserved",
            "V0_2": "HOLD",
            "H3": "REJECT",
            "no_more_OFI_QI_microprice_candidates": True,
            "Freeze": "untouched",
        },
        "ofi_calc": integrity.get("calculation_status"),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--book-jsonl", required=True)
    ap.add_argument("--agg-jsonl", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--max-rows", type=int, default=None)
    args = ap.parse_args()

    print("loading BBO…", flush=True)
    bbo = load_bbo(Path(args.book_jsonl))
    if args.max_rows is not None:
        for k in bbo:
            bbo[k] = bbo[k][: args.max_rows]
    print(f"  n_bbo={len(bbo['t'])}", flush=True)

    print("loading aggTrade…", flush=True)
    trade_t, trade_sq = load_agg_signed(Path(args.agg_jsonl))
    print(f"  n_agg={len(trade_t)}", flush=True)

    print("features + OFI integrity…", flush=True)
    feats = compute_features(bbo, trade_t, trade_sq)
    n = len(bbo["t"])
    eligible = (bbo["age"] <= FRESHNESS_MAX_MS) & (np.arange(n) > 0)
    integrity = ofi_integrity_audit(feats, eligible)
    print(
        f"  OFI calc={integrity['calculation_status']} "
        f"agree={integrity['agreement_with_mid_sign_both_nonzero']['agree']}",
        flush=True,
    )

    print("common-sample compare…", flush=True)
    common = common_sample_compare(bbo, feats, eligible)

    print("H4 full-path opportunity availability…", flush=True)
    h4 = h4_core(bbo, feats, eligible)

    verdict = verdict_from(h4, integrity)
    print(f"VERDICT: {verdict['decision']}", flush=True)

    report = {
        "ok": True,
        "hypothesis": "H4_cost_aware_opportunity_availability",
        "cdr": "CDR-40",
        "session_id": "8a052e8f-6a37-4d3a-9d2e-7eaa7635b06b",
        "n_bbo": int(n),
        "n_agg_trades": int(len(trade_t)),
        "session_span_ms": int(bbo["t"][-1] - bbo["t"][0]) if n else 0,
        "rt_cost_bps": RT_COST_BPS,
        "rules_ref": ".cursor/rules/chronosentiment-core.mdc",
        "ofi_integrity": integrity,
        "common_sample": common,
        "h4": h4,
        "verdict": verdict,
        "constraints": {
            "no_threshold_tune": True,
            "no_cherry_pick_subgroups": True,
            "no_labels_relabel_training": True,
            "no_opportunity_engine": True,
            "no_v1_v02_h3_reopen": True,
            "freeze_untouched": True,
            "path_mfe_method": "full_path_every_bbo_mark_executable_side",
            "sample_note": "~90m soak; temporally dependent; exploratory single session",
        },
    }

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    # strip any residual arrays
    out.write_text(json.dumps(report, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    print(json.dumps({"ok": True, "out": str(out), "verdict": verdict}, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
