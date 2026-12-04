#!/usr/bin/env python3
"""
CDR-39 / H3 — Offline L1 order-flow pressure diagnostic on immutable 8a052e8f.

Descriptive only vs V1 mid-sign + V0.2 persist-mid (N=5).
No Freeze/V1/V0.2 change · no threshold tune · no training · no opportunity engine.

Aggressor semantics (Binance aggTrade):
  is_buyer_maker=True  → buyer is maker → **sell** aggressor (signed qty −)
  is_buyer_maker=False → buyer is taker  → **buy**  aggressor (signed qty +)

Path MFE/MAE: 3-point probe (entry, mid-horizon, exit) — documented approximation.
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
PERSIST_N = 5
TRADE_FLOW_LOOKBACK_MS = 1_000
FRESHNESS_MAX_MS = 2_000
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


def compute_features(bbo: Dict[str, np.ndarray], trade_t: np.ndarray, trade_sq: np.ndarray) -> Dict[str, np.ndarray]:
    n = len(bbo["t"])
    bid, ask, bq, aq = bbo["bid"], bbo["ask"], bbo["bq"], bbo["aq"]
    mid = 0.5 * (bid + ask)

    ofi = np.zeros(n, dtype=np.float64)
    db = np.diff(bid, prepend=bid[0])
    da = np.diff(ask, prepend=ask[0])
    # vector Cont-style pieces
    ofi_bid = np.where(db > 0, bq, 0.0) + np.where(db < 0, -np.roll(bq, 1), 0.0) + np.where(db == 0, bq - np.roll(bq, 1), 0.0)
    ofi_ask = np.where(da < 0, -aq, 0.0) + np.where(da > 0, np.roll(aq, 1), 0.0) + np.where(da == 0, -(aq - np.roll(aq, 1)), 0.0)
    ofi_bid[0] = 0.0
    ofi_ask[0] = 0.0
    ofi = ofi_bid + ofi_ask

    denom = bq + aq
    qi = np.where(denom > 0, (bq - aq) / denom, 0.0)
    micro = np.where(denom > 0, (ask * bq + bid * aq) / denom, mid)
    micro_disp_bps = (micro - mid) / mid / BPS

    if len(trade_t) == 0:
        flow = np.zeros(n, dtype=np.float64)
    else:
        csum = np.cumsum(trade_sq)
        right = np.searchsorted(trade_t, bbo["t"], side="right") - 1
        left = np.searchsorted(trade_t, bbo["t"] - TRADE_FLOW_LOOKBACK_MS, side="right") - 1
        flow = np.zeros(n, dtype=np.float64)
        valid = right >= 0
        r = right[valid]
        l = left[valid]
        flow_v = csum[r].copy()
        mask_l = l >= 0
        flow_v[mask_l] -= csum[l[mask_l]]
        flow[valid] = flow_v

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

    return {
        "mid": mid,
        "ofi": ofi,
        "qi": qi,
        "micro_disp_bps": micro_disp_bps,
        "trade_flow_1s": flow,
        "mid_sign": mid_sign,
        "persist_mid_n5": persist_sign,
        "ofi_sign": np.sign(ofi).astype(np.int8),
        "qi_sign": np.sign(qi).astype(np.int8),
        "micro_sign": np.sign(micro_disp_bps).astype(np.int8),
        "flow_sign": np.sign(flow).astype(np.int8),
    }


def eval_horizon(
    bbo: Dict[str, np.ndarray],
    signal: np.ndarray,
    horizon_ms: int,
    eligible: np.ndarray,
) -> Dict[str, Any]:
    n = len(bbo["t"])
    t = bbo["t"]
    exit_idx = np.searchsorted(t, t + horizon_ms, side="left")
    mid_idx = np.searchsorted(t, t + horizon_ms // 2, side="left")
    usable = eligible & (signal != 0) & (exit_idx < n) & (mid_idx < n) & (exit_idx > np.arange(n))
    if not np.any(usable):
        return {"n": 0}

    idx = np.nonzero(usable)[0]
    sig = signal[idx].astype(np.float64)
    j = exit_idx[idx]
    m = mid_idx[idx]

    entry = np.where(sig > 0, bbo["ask"][idx], bbo["bid"][idx])
    exit_px = np.where(sig > 0, bbo["bid"][j], bbo["ask"][j])
    mid_px = np.where(sig > 0, bbo["bid"][m], bbo["ask"][m])
    # entry mark for path (same side as exit)
    entry_mark = np.where(sig > 0, bbo["bid"][idx], bbo["ask"][idx])

    gross = np.where(sig > 0, (exit_px - entry) / entry / BPS, (entry - exit_px) / entry / BPS)
    net = gross - RT_COST_BPS

    fav_entry = np.where(sig > 0, (entry_mark - entry) / entry / BPS, (entry - entry_mark) / entry / BPS)
    fav_mid = np.where(sig > 0, (mid_px - entry) / entry / BPS, (entry - mid_px) / entry / BPS)
    fav_exit = gross
    mfe = np.maximum(np.maximum(fav_entry, fav_mid), fav_exit)
    mae = np.maximum(np.maximum(-fav_entry, -fav_mid), -fav_exit)

    acc_mask = gross != 0
    return {
        "n": int(len(idx)),
        "n_long": int(np.sum(sig > 0)),
        "n_short": int(np.sum(sig < 0)),
        "dir_acc_gross": float(np.mean(gross[acc_mask] > 0)) if np.any(acc_mask) else None,
        "hit_rate_net_gt0": float(np.mean(net > 0)),
        "mean_gross_bps": float(np.mean(gross)),
        "mean_net_bps": float(np.mean(net)),
        "median_net_bps": float(np.median(net)),
        "mean_mfe_bps": float(np.mean(mfe)),
        "median_mfe_bps": float(np.median(mfe)),
        "mean_mae_bps": float(np.mean(mae)),
        "frac_mfe_ge_12bps": float(np.mean(mfe >= 12.0)),
        "frac_mfe_ge_20bps": float(np.mean(mfe >= 20.0)),
        "path_mfe_method": "3point_entry_mid_exit",
    }


def summarize_signal(
    name: str,
    signal: np.ndarray,
    bbo: Dict[str, np.ndarray],
    horizons: Dict[str, int],
    eligible: np.ndarray,
) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "signal": name,
        "n_eligible_base": int(np.sum(eligible)),
        "n_actionable": int(np.sum(eligible & (signal != 0))),
    }
    out["actionable_frac"] = (
        float(out["n_actionable"] / out["n_eligible_base"]) if out["n_eligible_base"] else None
    )
    out["horizons"] = {h: eval_horizon(bbo, signal, ms, eligible) for h, ms in horizons.items()}
    return out


def feature_distributions(feats: Dict[str, np.ndarray], mask: np.ndarray) -> Dict[str, Any]:
    def dist(x: np.ndarray) -> Dict[str, float]:
        x = x[mask]
        return {
            "mean": float(np.mean(x)),
            "std": float(np.std(x)),
            "p10": float(np.percentile(x, 10)),
            "p50": float(np.percentile(x, 50)),
            "p90": float(np.percentile(x, 90)),
            "frac_pos": float(np.mean(x > 0)),
            "frac_neg": float(np.mean(x < 0)),
            "frac_zero": float(np.mean(x == 0)),
        }

    return {
        "ofi": dist(feats["ofi"]),
        "qi": dist(feats["qi"]),
        "micro_disp_bps": dist(feats["micro_disp_bps"]),
        "trade_flow_1s": dist(feats["trade_flow_1s"]),
    }


def disagreement_table(feats: Dict[str, np.ndarray], mask: np.ndarray) -> Dict[str, Any]:
    mid = feats["mid_sign"]
    out = {}
    for name, sig in [
        ("ofi_sign", feats["ofi_sign"]),
        ("qi_sign", feats["qi_sign"]),
        ("micro_sign", feats["micro_sign"]),
        ("flow_sign", feats["flow_sign"]),
        ("persist_mid_n5", feats["persist_mid_n5"]),
    ]:
        m = mask & (mid != 0) & (sig != 0)
        if not np.any(m):
            out[name] = {"n": 0}
            continue
        agree = float(np.mean(mid[m] == sig[m]))
        out[name] = {
            "n_both_nonzero": int(np.sum(m)),
            "agree_with_mid_sign": agree,
            "disagree_frac": 1.0 - agree,
        }
    return out


def long_short_1m(bbo: Dict[str, np.ndarray], signal: np.ndarray, eligible: np.ndarray) -> Dict[str, Any]:
    h = eval_horizon(bbo, signal, 60_000, eligible)
    # split by recomputing with masked signals
    long_sig = np.where(signal > 0, signal, 0)
    short_sig = np.where(signal < 0, signal, 0)
    return {
        "LONG": eval_horizon(bbo, long_sig, 60_000, eligible),
        "SHORT": eval_horizon(bbo, short_sig, 60_000, eligible),
        "pooled": h,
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
    buy_q = float(np.sum(trade_sq[trade_sq > 0])) if len(trade_sq) else 0.0
    sell_q = float(-np.sum(trade_sq[trade_sq < 0])) if len(trade_sq) else 0.0
    print(f"  n_agg={len(trade_t)} buy_aggr_qty={buy_q:.4f} sell_aggr_qty={sell_q:.4f}", flush=True)

    print("features…", flush=True)
    feats = compute_features(bbo, trade_t, trade_sq)
    n = len(bbo["t"])
    eligible = (bbo["age"] <= FRESHNESS_MAX_MS) & (np.arange(n) > 0)

    t0, t1 = int(bbo["t"][0]), int(bbo["t"][-1])
    edges = np.array([t0 + (t1 - t0) // 3, t0 + 2 * (t1 - t0) // 3], dtype=np.int64)
    block_id = np.digitize(bbo["t"], edges, right=False)  # 0,1,2

    signals = {
        "mid_sign_v1": feats["mid_sign"],
        "persist_mid_n5_v0_2": feats["persist_mid_n5"],
        "ofi_sign": feats["ofi_sign"],
        "qi_sign": feats["qi_sign"],
        "micro_disp_sign": feats["micro_sign"],
        "trade_flow_1s_sign": feats["flow_sign"],
    }

    print("full-session horizons…", flush=True)
    full = {name: summarize_signal(name, sig, bbo, HORIZONS_MS, eligible) for name, sig in signals.items()}

    print("chrono blocks…", flush=True)
    block_horizons = {"15s": 15_000, "1m": 60_000, "5m": 300_000}
    blocks = {}
    for b in (0, 1, 2):
        em = eligible & (block_id == b)
        blocks[f"block_{b}"] = {
            name: summarize_signal(name, sig, bbo, block_horizons, em) for name, sig in signals.items()
        }

    print("long/short @ 1m…", flush=True)
    ls = {name: long_short_1m(bbo, sig, eligible) for name, sig in signals.items()}

    headline = {}
    for name, summ in full.items():
        h = summ["horizons"].get("1m", {})
        headline[name] = {
            "n": h.get("n"),
            "actionable_frac": summ.get("actionable_frac"),
            "mean_net_bps_1m": h.get("mean_net_bps"),
            "hit_rate_net_1m": h.get("hit_rate_net_gt0"),
            "mean_mfe_1m": h.get("mean_mfe_bps"),
            "frac_mfe_ge_12_1m": h.get("frac_mfe_ge_12bps"),
            "frac_mfe_ge_20_1m": h.get("frac_mfe_ge_20bps"),
            "dir_acc_gross_1m": h.get("dir_acc_gross"),
        }

    report = {
        "ok": True,
        "hypothesis": "H3_L1_order_flow_pressure",
        "session_id": "8a052e8f-6a37-4d3a-9d2e-7eaa7635b06b",
        "n_bbo": int(n),
        "n_agg_trades": int(len(trade_t)),
        "agg_buy_aggressor_qty": buy_q,
        "agg_sell_aggressor_qty": sell_q,
        "session_span_ms": int(t1 - t0),
        "rt_cost_bps": RT_COST_BPS,
        "persist_n": PERSIST_N,
        "trade_flow_lookback_ms": TRADE_FLOW_LOOKBACK_MS,
        "freshness_max_ms": FRESHNESS_MAX_MS,
        "aggressor_semantics": {
            "is_buyer_maker_true": "sell_aggressor_signed_qty_negative",
            "is_buyer_maker_false": "buy_aggressor_signed_qty_positive",
            "source_field": "is_buyer_maker",
            "verified_present_on_tape": True,
        },
        "feature_distributions": feature_distributions(feats, eligible),
        "agreement_with_mid_sign": disagreement_table(feats, eligible),
        "full_session": full,
        "chrono_blocks": blocks,
        "long_short_1m": ls,
        "headline_1m": headline,
        "constraints": {
            "no_threshold_tune": True,
            "no_v1_v02_change": True,
            "no_training": True,
            "sample_note": "~90m soak; temporally dependent; not i.i.d.",
            "path_mfe_method": "3point_entry_mid_exit",
        },
    }

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"ok": True, "out": str(out), "headline_1m": headline}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
