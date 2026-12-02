"""PIP-001 Stage 1 event normalization and BBO validation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Tuple

EVENT_BOOKTICKER_BBO_UPDATE = "BOOKTICKER_BBO_UPDATE"
EVENT_AGGTRADE = "AGGTRADE"
STREAM_BOOKTICKER = "bookTicker"
STREAM_AGGTRADE = "aggTrade"


@dataclass
class UpdateIdDiagnostics:
    """Track u duplicates / reorder / numerical gaps without claiming lost msgs."""

    last_u: Optional[int] = None
    n_dup: int = 0
    n_reorder: int = 0
    n_numerical_gaps: int = 0
    gap_sizes: List[int] = field(default_factory=list)

    def observe(self, u: Optional[int]) -> Dict[str, Any]:
        note = {
            "dup": False,
            "reorder": False,
            "numerical_gap": False,
            "gap_size": 0,
            "gap_not_lost_message": True,
        }
        if u is None:
            return note
        if self.last_u is not None:
            if u == self.last_u:
                self.n_dup += 1
                note["dup"] = True
            elif u < self.last_u:
                self.n_reorder += 1
                note["reorder"] = True
            elif u > self.last_u + 1:
                gap = u - self.last_u - 1
                self.n_numerical_gaps += 1
                self.gap_sizes.append(gap)
                note["numerical_gap"] = True
                note["gap_size"] = gap
        self.last_u = u
        return note


def validate_bbo(
    bid: str,
    ask: str,
    bid_qty: str,
    ask_qty: str,
) -> Tuple[bool, List[str]]:
    """Return (ok, flags). Anomalies are flagged; caller must retain the event."""
    flags: List[str] = []
    try:
        b = float(bid)
        a = float(ask)
        bq = float(bid_qty)
        aq = float(ask_qty)
    except (TypeError, ValueError):
        return False, ["PARSE_FAIL"]
    if b <= 0 or a <= 0:
        flags.append("NON_POSITIVE_PRICE")
    if bq < 0 or aq < 0:
        flags.append("NEGATIVE_QTY")
    if bq == 0 and aq == 0:
        flags.append("ZERO_BOTH_QTY")
    if b > a:
        flags.append("CROSSED_BOOK")
    elif b == a:
        flags.append("LOCKED_BOOK")
    return (len(flags) == 0), flags


def _unwrap_combined(msg: Mapping[str, Any]) -> Tuple[str, Mapping[str, Any]]:
    if "data" in msg and isinstance(msg["data"], dict):
        return str(msg.get("stream") or ""), msg["data"]
    return "", msg


def normalize_book_ticker(
    raw_message: str,
    *,
    session_id: str,
    receive_utc_ms: int,
    mono_ns: int,
    mono_ns_since_session: int,
    parsed: Optional[Mapping[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Normalize a native Spot @bookTicker update.

    Quantity-only BBO changes are still BOOKTICKER_BBO_UPDATE (Binance publishes
    on best bid/ask price OR quantity change). Never fabricate exchange_event_ts.
    """
    if parsed is None:
        import json

        try:
            parsed = json.loads(raw_message)
        except json.JSONDecodeError:
            return None
    stream, data = _unwrap_combined(parsed)
    if not (("bookTicker" in stream) or ("b" in data and "a" in data and "u" in data)):
        return None
    bid = str(data.get("b", ""))
    ask = str(data.get("a", ""))
    bid_qty = str(data.get("B", ""))
    ask_qty = str(data.get("A", ""))
    ok, flags = validate_bbo(bid, ask, bid_qty, ask_qty)
    try:
        u = int(data["u"]) if data.get("u") is not None else None
    except (TypeError, ValueError):
        u = None
        flags = list(flags) + ["BAD_UPDATE_ID"]
        ok = False
    return {
        "stream": STREAM_BOOKTICKER,
        "event_type": EVENT_BOOKTICKER_BBO_UPDATE,
        "session_id": session_id,
        "receive_utc_ms": int(receive_utc_ms),
        "mono_ns": int(mono_ns),
        "mono_ns_since_session": int(mono_ns_since_session),
        "update_id": u,
        "symbol": str(data.get("s") or "BTCUSDT"),
        "bid": bid,
        "bid_qty": bid_qty,
        "ask": ask,
        "ask_qty": ask_qty,
        "bbo_ok": ok,
        "dq_flags": flags,
        "exchange_event_ts": None,  # documented Spot bookTicker has no E/T — do not fabricate
        "raw": raw_message,
    }


def normalize_agg_trade(
    raw_message: str,
    *,
    session_id: str,
    receive_utc_ms: int,
    mono_ns: int,
    parsed: Optional[Mapping[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Complementary aggTrade row — separate stream; does not trigger forecasts."""
    if parsed is None:
        import json

        try:
            parsed = json.loads(raw_message)
        except json.JSONDecodeError:
            return None
    stream, data = _unwrap_combined(parsed)
    if not (("aggTrade" in stream) or data.get("e") == "aggTrade"):
        return None
    return {
        "stream": STREAM_AGGTRADE,
        "event_type": EVENT_AGGTRADE,
        "session_id": session_id,
        "receive_utc_ms": int(receive_utc_ms),
        "mono_ns": int(mono_ns),
        "symbol": str(data.get("s") or "BTCUSDT"),
        "agg_trade_id": data.get("a"),
        "price": str(data.get("p", "")),
        "qty": str(data.get("q", "")),
        "trade_time_ms": data.get("T"),
        "event_time_ms": data.get("E"),
        "is_buyer_maker": data.get("m"),
        "raw": raw_message,
    }
