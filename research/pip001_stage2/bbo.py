"""BBO event normalization for PIP-001 Stage 2 labeling."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional


@dataclass(frozen=True)
class BboEvent:
    receive_utc_ms: int
    mono_ns: Optional[int]
    bid: float
    ask: float
    bid_qty: float
    ask_qty: float
    u: Optional[int]
    valid: bool
    flags: tuple[str, ...]
    quote_age_ms: int  # age of quote vs receive; 0 if exchange ts absent
    raw_index: int

    @property
    def mid(self) -> float:
        return 0.5 * (self.bid + self.ask)


def _f(x: Any) -> Optional[float]:
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def normalize_row(row: Mapping[str, Any], *, raw_index: int) -> Optional[BboEvent]:
    """
    Accept Stage-1 normalized journals or raw bookTicker-shaped rows.

    Stage-1 style keys: bid/ask/bid_qty/ask_qty/receive_utc_ms[/mono_ns]/u]
    Raw style keys: b/a/B/A + local_wallclock_utc_ms|receive_utc_ms + u
    Nested: data.{b,a,B,A,u}
    """
    data = row
    if isinstance(row.get("data"), dict) and ("b" in row["data"] or "bid" in row["data"]):
        data = row["data"]

    bid = _f(data.get("bid", data.get("b")))
    ask = _f(data.get("ask", data.get("a")))
    bq = _f(data.get("bid_qty", data.get("B")))
    aq = _f(data.get("ask_qty", data.get("A")))

    recv = data.get("receive_utc_ms", row.get("receive_utc_ms"))
    if recv is None:
        recv = data.get("local_wallclock_utc_ms", row.get("local_wallclock_utc_ms"))
    if recv is None:
        recv = data.get("recv_utc_ms", row.get("recv_utc_ms"))
    try:
        receive_utc_ms = int(recv)
    except (TypeError, ValueError):
        return None

    mono_raw = data.get("mono_ns", row.get("mono_ns"))
    try:
        mono_ns = int(mono_raw) if mono_raw is not None else None
    except (TypeError, ValueError):
        mono_ns = None

    u_raw = data.get("u", row.get("u"))
    try:
        u = int(u_raw) if u_raw is not None else None
    except (TypeError, ValueError):
        u = None

    if bid is None or ask is None or bq is None or aq is None:
        return None

    flags: list[str] = []
    valid = True
    if bid <= 0 or ask <= 0:
        flags.append("NON_POSITIVE_PRICE")
        valid = False
    if bq < 0 or aq < 0:
        flags.append("NEGATIVE_QTY")
        valid = False
    if bid > ask:
        flags.append("CROSSED_BOOK")
        valid = False
    elif bid == ask:
        flags.append("LOCKED_BOOK")

    # Exchange event ts absent on Spot bookTicker — age defaults to 0 (receive = quote time).
    quote_age_ms = int(data.get("quote_age_ms", row.get("quote_age_ms", 0)) or 0)

    return BboEvent(
        receive_utc_ms=receive_utc_ms,
        mono_ns=mono_ns,
        bid=bid,
        ask=ask,
        bid_qty=bq,
        ask_qty=aq,
        u=u,
        valid=valid,
        flags=tuple(flags),
        quote_age_ms=quote_age_ms,
        raw_index=raw_index,
    )
