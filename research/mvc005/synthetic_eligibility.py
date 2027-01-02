"""Synthetic-fixture eligibility helpers for MVC-005 readiness tests.

These functions classify completed synthetic bars only. They must not be
applied to historical research windows in this readiness task.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

import numpy as np
import pandas as pd

from research.mvc005.calendar_aggregate import (
    complete_bar_at,
    imbalance_from_aggregated,
    resolve_next_interval,
)


def candle_direction(open_: float, close: float) -> str:
    if not (np.isfinite(open_) and np.isfinite(close)):
        return "invalid_candle"
    if close > open_:
        return "green"
    if close < open_:
        return "red"
    return "doji"


def flow_label(volume: float, taker_buy_base: float) -> Dict[str, Any]:
    i_val = imbalance_from_aggregated(volume, taker_buy_base)
    if not np.isfinite(i_val):
        return {"flow": "invalid", "I": i_val}
    if i_val > 0:
        return {"flow": "buy", "I": i_val}
    if i_val < 0:
        return {"flow": "sell", "I": i_val}
    return {"flow": "balanced", "I": i_val}


def classify_completed_bar(bar: pd.Series) -> Dict[str, Any]:
    direction = candle_direction(float(bar["open"]), float(bar["close"]))
    flow = flow_label(float(bar["volume"]), float(bar["taker_buy_base"]))
    condition = None
    if direction in {"green", "red"} and flow["flow"] in {"buy", "sell"}:
        condition = {
            ("green", "buy"): "G+B",
            ("green", "sell"): "G+S",
            ("red", "sell"): "R+S",
            ("red", "buy"): "R+B",
        }[(direction, flow["flow"])]
    return {
        "direction": direction,
        "flow": flow["flow"],
        "I": flow["I"],
        "condition": condition,
        "eligible_four_condition": condition is not None,
    }


def origin_uses_only_completed_bar(origin: pd.Series, next_bar: Optional[pd.Series]) -> Dict[str, Any]:
    """Classify origin from origin fields only. next_bar is ignored on purpose."""
    del next_bar
    return classify_completed_bar(origin)


def q5_condition_transition_eligible(next_bar: Optional[pd.Series], next_available: bool) -> bool:
    if not next_available or next_bar is None:
        return False
    return bool(classify_completed_bar(next_bar)["eligible_four_condition"])


def q5_candle_direction_eligible(next_bar: Optional[pd.Series], next_available: bool) -> bool:
    if not next_available or next_bar is None:
        return False
    direction = candle_direction(float(next_bar["open"]), float(next_bar["close"]))
    return direction in {"green", "red"}


def q5_lookup(
    ledger_map,
    complete: pd.DataFrame,
    origin_open_ms: int,
    horizon: str,
) -> Dict[str, Any]:
    nxt = resolve_next_interval(ledger_map, origin_open_ms, horizon)
    next_bar = complete_bar_at(complete, nxt["next_open_time_ms"]) if nxt["available"] else None
    # If the scheduled interval is incomplete/missing, complete table has no row.
    available = bool(nxt["available"] and next_bar is not None)
    return {
        "next": nxt,
        "next_bar_present": next_bar is not None,
        "condition_eligible": q5_condition_transition_eligible(next_bar, available),
        "candle_direction_eligible": q5_candle_direction_eligible(next_bar, available),
        "next_classification": classify_completed_bar(next_bar) if next_bar is not None else None,
    }
