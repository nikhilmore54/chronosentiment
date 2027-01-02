"""UTC-anchored 15m / 1h aggregation for MVC-005 readiness.

Assigns each 1m candle to its actual UTC calendar bucket. A horizon bar is
complete only when every constituent minute is present exactly once. Missing
and incomplete intervals stay visible in the slot ledger and are dropped from
the complete-bar table. No forward-fill, no synthetic candles, no shifting of
later bars. Output does not depend on input row order.

This module does not classify conditions and does not score research windows.
Rules: .cursor/rules/chronosentiment-core.mdc
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

MINUTE_MS = 60_000
HORIZON_MINUTES = {"15m": 15, "1h": 60}

REQUIRED_1M_COLS = (
    "open_time_ms",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "n_trades",
    "taker_buy_base",
)


def horizon_step_ms(horizon: str) -> int:
    if horizon not in HORIZON_MINUTES:
        raise ValueError(f"unsupported horizon: {horizon}")
    return HORIZON_MINUTES[horizon] * MINUTE_MS


def calendar_bucket_open_ms(open_time_ms: int, horizon: str) -> int:
    """UTC calendar bucket open. Unix epoch is UTC, so integer floor is UTC-anchored."""
    step = horizon_step_ms(horizon)
    return (int(open_time_ms) // step) * step


def next_scheduled_open_ms(origin_open_ms: int, horizon: str) -> int:
    """Exact next scheduled UTC horizon interval. Not the next dataframe row."""
    return int(origin_open_ms) + horizon_step_ms(horizon)


def utc_iso(ms: int) -> str:
    return pd.Timestamp(int(ms), unit="ms", tz="UTC").isoformat()


def imbalance_from_aggregated(volume: float, taker_buy_base: float) -> float:
    """Signed I from aggregated volumes. Never an average of 1m ratios."""
    if not (np.isfinite(volume) and np.isfinite(taker_buy_base)):
        return float("nan")
    if volume <= 0 or taker_buy_base < 0 or taker_buy_base > volume:
        return float("nan")
    v_sell = volume - taker_buy_base
    denom = taker_buy_base + v_sell
    if denom <= 0:
        return float("nan")
    return float((taker_buy_base - v_sell) / denom)


def avpt_from_aggregated(volume: float, n_trades: float) -> float:
    if not (np.isfinite(volume) and np.isfinite(n_trades)) or n_trades <= 0:
        return float("nan")
    return float(volume) / float(n_trades)


@dataclass(frozen=True)
class SlotRecord:
    horizon: str
    open_time_ms: int
    status: str  # complete | incomplete | missing
    n_minutes_present: int
    n_minutes_expected: int
    missing_minute_opens_ms: Tuple[int, ...]
    duplicate_minute_opens_ms: Tuple[int, ...]
    unexpected_minute_opens_ms: Tuple[int, ...]

    def as_dict(self) -> Dict[str, Any]:
        return {
            "horizon": self.horizon,
            "open_time_ms": self.open_time_ms,
            "open_utc": utc_iso(self.open_time_ms),
            "status": self.status,
            "n_minutes_present": self.n_minutes_present,
            "n_minutes_expected": self.n_minutes_expected,
            "missing_minute_opens_utc": [utc_iso(x) for x in self.missing_minute_opens_ms],
            "duplicate_minute_opens_utc": [utc_iso(x) for x in self.duplicate_minute_opens_ms],
            "unexpected_minute_opens_utc": [utc_iso(x) for x in self.unexpected_minute_opens_ms],
        }


def _require_columns(df: pd.DataFrame) -> None:
    missing = [c for c in REQUIRED_1M_COLS if c not in df.columns]
    if missing:
        raise ValueError(f"1m frame missing columns: {missing}")


def prepare_1m_minutes(df: pd.DataFrame) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    """Sort by UTC open time. Do not drop duplicates; completeness fails closed."""
    _require_columns(df)
    d = df.loc[:, list(REQUIRED_1M_COLS)].copy()
    d["open_time_ms"] = pd.to_numeric(d["open_time_ms"], errors="coerce").astype("Int64")
    if d["open_time_ms"].isna().any():
        raise ValueError("non-numeric open_time_ms")
    d["open_time_ms"] = d["open_time_ms"].astype(np.int64)
    for c in ("open", "high", "low", "close", "volume", "taker_buy_base"):
        d[c] = pd.to_numeric(d[c], errors="coerce")
    d["n_trades"] = pd.to_numeric(d["n_trades"], errors="coerce")
    # Deterministic order: timestamp, then original values. Independent of input order.
    d = d.sort_values(
        ["open_time_ms", "open", "high", "low", "close", "volume", "n_trades", "taker_buy_base"],
        kind="mergesort",
    ).reset_index(drop=True)
    n_duplicate_rows = int(d["open_time_ms"].duplicated().sum())
    duplicate_opens = sorted(set(d.loc[d["open_time_ms"].duplicated(keep=False), "open_time_ms"].tolist()))
    not_minute_aligned = int((d["open_time_ms"] % MINUTE_MS != 0).sum())
    meta = {
        "n_rows": int(len(d)),
        "n_duplicate_rows": n_duplicate_rows,
        "duplicate_open_time_ms": duplicate_opens,
        "n_not_minute_aligned": not_minute_aligned,
        "first_open_time_ms": int(d["open_time_ms"].iloc[0]) if len(d) else None,
        "last_open_time_ms": int(d["open_time_ms"].iloc[-1]) if len(d) else None,
    }
    return d, meta


def expected_slot_opens(start_ms: int, end_ms_inclusive: int, horizon: str) -> List[int]:
    step = horizon_step_ms(horizon)
    start = calendar_bucket_open_ms(start_ms, horizon)
    end = calendar_bucket_open_ms(end_ms_inclusive, horizon)
    if end < start:
        return []
    return list(range(start, end + step, step))


def build_slot_ledger(
    df_1m: pd.DataFrame,
    horizon: str,
    range_start_ms: Optional[int] = None,
    range_end_ms: Optional[int] = None,
) -> Tuple[List[SlotRecord], pd.DataFrame, Dict[str, Any]]:
    """Return visible slot ledger, complete bars only, and prep metadata.

    Complete bars are UTC-calendar aggregates. Incomplete and missing slots are
    listed in the ledger and omitted from the complete-bar table.
    """
    d, meta = prepare_1m_minutes(df_1m)
    n_expected = HORIZON_MINUTES[horizon]
    step = horizon_step_ms(horizon)

    if len(d) == 0 and (range_start_ms is None or range_end_ms is None):
        return [], pd.DataFrame(), meta

    start_ms = int(range_start_ms) if range_start_ms is not None else int(d["open_time_ms"].iloc[0])
    end_ms = int(range_end_ms) if range_end_ms is not None else int(d["open_time_ms"].iloc[-1])
    slots = expected_slot_opens(start_ms, end_ms, horizon)

    grouped: Dict[int, pd.DataFrame] = {}
    if len(d):
        buckets = d["open_time_ms"].map(lambda x: calendar_bucket_open_ms(int(x), horizon))
        d = d.assign(_bucket=buckets)
        for bucket, g in d.groupby("_bucket", sort=True):
            grouped[int(bucket)] = g.drop(columns="_bucket")

    ledger: List[SlotRecord] = []
    complete_rows: List[Dict[str, Any]] = []

    for slot in slots:
        expected_minutes = tuple(slot + i * MINUTE_MS for i in range(n_expected))
        g = grouped.get(slot)
        if g is None or len(g) == 0:
            ledger.append(
                SlotRecord(
                    horizon=horizon,
                    open_time_ms=slot,
                    status="missing",
                    n_minutes_present=0,
                    n_minutes_expected=n_expected,
                    missing_minute_opens_ms=expected_minutes,
                    duplicate_minute_opens_ms=(),
                    unexpected_minute_opens_ms=(),
                )
            )
            continue

        counts = g["open_time_ms"].value_counts()
        present_unique = set(int(x) for x in counts.index.tolist())
        duplicate_minutes = tuple(sorted(int(ts) for ts, n in counts.items() if int(n) > 1))
        unexpected = tuple(sorted(ts for ts in present_unique if ts not in expected_minutes))
        missing = tuple(ts for ts in expected_minutes if ts not in present_unique)
        n_present_unique_expected = n_expected - len(missing)
        complete = (
            len(missing) == 0
            and len(duplicate_minutes) == 0
            and len(unexpected) == 0
            and len(g) == n_expected
            and all(int(ts) % MINUTE_MS == 0 for ts in present_unique)
        )
        status = "complete" if complete else "incomplete"
        ledger.append(
            SlotRecord(
                horizon=horizon,
                open_time_ms=slot,
                status=status,
                n_minutes_present=n_present_unique_expected,
                n_minutes_expected=n_expected,
                missing_minute_opens_ms=missing,
                duplicate_minute_opens_ms=duplicate_minutes,
                unexpected_minute_opens_ms=unexpected,
            )
        )
        if not complete:
            continue

        g_sorted = g.sort_values("open_time_ms", kind="mergesort")
        volume = float(g_sorted["volume"].sum())
        n_trades = float(g_sorted["n_trades"].sum())
        taker = float(g_sorted["taker_buy_base"].sum())
        complete_rows.append(
            {
                "horizon": horizon,
                "open_time_ms": slot,
                "open_utc": utc_iso(slot),
                "open": float(g_sorted["open"].iloc[0]),
                "high": float(g_sorted["high"].max()),
                "low": float(g_sorted["low"].min()),
                "close": float(g_sorted["close"].iloc[-1]),
                "volume": volume,
                "n_trades": n_trades,
                "taker_buy_base": taker,
                "avpt": avpt_from_aggregated(volume, n_trades),
                "I": imbalance_from_aggregated(volume, taker),
            }
        )

    complete = pd.DataFrame(complete_rows)
    meta = {
        **meta,
        "horizon": horizon,
        "n_expected_slots": len(slots),
        "n_complete": int(sum(1 for s in ledger if s.status == "complete")),
        "n_incomplete": int(sum(1 for s in ledger if s.status == "incomplete")),
        "n_missing": int(sum(1 for s in ledger if s.status == "missing")),
        "range_start_ms": start_ms,
        "range_end_ms": end_ms,
        "step_ms": step,
    }
    return ledger, complete, meta


def ledger_by_open(ledger: Sequence[SlotRecord]) -> Dict[int, SlotRecord]:
    return {s.open_time_ms: s for s in ledger}


def resolve_next_interval(
    ledger_map: Dict[int, SlotRecord],
    origin_open_ms: int,
    horizon: str,
) -> Dict[str, Any]:
    """Look up the exact next scheduled UTC interval. Missing/incomplete → unavailable."""
    nxt = next_scheduled_open_ms(origin_open_ms, horizon)
    slot = ledger_map.get(nxt)
    if slot is None:
        return {
            "available": False,
            "reason": "next_interval_absent_from_ledger",
            "next_open_time_ms": nxt,
            "next_open_utc": utc_iso(nxt),
            "status": "missing",
        }
    if slot.status != "complete":
        return {
            "available": False,
            "reason": f"next_interval_{slot.status}",
            "next_open_time_ms": nxt,
            "next_open_utc": utc_iso(nxt),
            "status": slot.status,
        }
    return {
        "available": True,
        "reason": "complete",
        "next_open_time_ms": nxt,
        "next_open_utc": utc_iso(nxt),
        "status": "complete",
    }


def complete_bar_at(complete: pd.DataFrame, open_time_ms: int) -> Optional[pd.Series]:
    if complete.empty:
        return None
    hit = complete.loc[complete["open_time_ms"] == int(open_time_ms)]
    if hit.empty:
        return None
    return hit.iloc[0]
