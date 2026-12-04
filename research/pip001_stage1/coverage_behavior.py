"""PIP-001 Stage 2 — offline T2 coverage behaviour analysis (SPEC-aligned).

Improves evidence *reporting* under T2 Coverage Plan v0.1.1.
Does NOT change Stage 1 capture, authorize labels/models, or invent regime scores.

Clocks: receive_utc_ms for calendar alignment; mono_ns for durations when present.
Never fabricates exchange_event_ts; never carries observations across transport gaps
as continuous samples.
"""

from __future__ import annotations

import json
import math
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

IST = timezone(timedelta(hours=5, minutes=30))

RESOLUTIONS_SEC = (60, 300, 900, 3600)
RESOLUTION_LABEL = {60: "1m", 300: "5m", 900: "15m", 3600: "60m"}


def _ist(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).astimezone(IST).strftime(
        "%Y-%m-%d %H:%M:%S"
    )


def _safe_float(x: Any) -> Optional[float]:
    if x is None:
        return None
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _pct(xs: Sequence[float], p: float) -> Optional[float]:
    if not xs:
        return None
    ys = sorted(xs)
    if len(ys) == 1:
        return ys[0]
    k = (len(ys) - 1) * (p / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return ys[int(k)]
    return ys[f] * (c - k) + ys[c] * (k - f)


def _tertile_edges(xs: Sequence[float]) -> Optional[Tuple[float, float]]:
    if len(xs) < 3:
        return None
    a = _pct(xs, 33.333)
    b = _pct(xs, 66.667)
    if a is None or b is None:
        return None
    return (a, b)


def _bucket(v: float, edges: Optional[Tuple[float, float]]) -> str:
    if edges is None:
        return "unscored"
    lo, hi = edges
    if v <= lo:
        return "low"
    if v <= hi:
        return "mid"
    return "high"


@dataclass
class MinuteAgg:
    """Non-overlapping 1-minute analytical window (receive-time floor)."""

    minute_utc_ms: int
    n_bbo: int = 0
    n_bbo_ok: int = 0
    n_bbo_dq: int = 0
    first_mid: Optional[float] = None
    last_mid: Optional[float] = None
    min_mid: Optional[float] = None
    max_mid: Optional[float] = None
    # successive mid log-return moments (within minute)
    n_mid_ret: int = 0
    sum_mid_ret: float = 0.0
    sum_mid_ret_sq: float = 0.0
    n_sign_flips: int = 0
    last_ret_sign: int = 0
    sum_spread: float = 0.0
    sum_spread_bps: float = 0.0
    n_spread: int = 0
    min_spread: Optional[float] = None
    max_spread: Optional[float] = None
    # time-weighted spread (piecewise-constant within minute; freshness-capped)
    tw_spread_bps_num: float = 0.0
    tw_spread_denom_ms: float = 0.0
    _tw_last_recv_ms: Optional[int] = None
    _tw_last_spread_bps: Optional[float] = None
    _tw_freshness_ms: int = 2_000
    sum_bid_qty: float = 0.0
    sum_ask_qty: float = 0.0
    n_qty: int = 0
    max_inter_event_ms: int = 0
    n_inter_event_gaps: int = 0
    sum_inter_event_ms: float = 0.0
    # reservoir of gap samples for median (bounded)
    gap_samples_ms: List[int] = field(default_factory=list)
    first_recv_ms: Optional[int] = None
    last_recv_ms: Optional[int] = None
    first_mono_ns: Optional[int] = None
    last_mono_ns: Optional[int] = None
    epochs: set = field(default_factory=set)
    # DQ counters (bookTicker)
    n_dup_u: int = 0
    n_reorder_u: int = 0
    n_u_numerical_gaps: int = 0
    n_crossed: int = 0
    n_locked: int = 0
    # trades
    n_trades: int = 0
    trade_qty: float = 0.0
    buy_qty: float = 0.0  # aggressor buy (is_buyer_maker == False)
    sell_qty: float = 0.0
    # quality
    overlaps_transport_gap: bool = False
    connected_fraction: float = 1.0

    _GAP_RESERVOIR = 64

    def observe_bbo(
        self,
        *,
        mid: float,
        spread: float,
        bid_qty: float,
        ask_qty: float,
        recv_ms: int,
        mono_ns: Optional[int],
        epoch: Optional[int],
        bbo_ok: bool,
        dq_flags: Sequence[str],
        u_diag: Optional[Dict[str, Any]],
        prev_mid: Optional[float],
        prev_recv_ms: Optional[int],
    ) -> Optional[float]:
        self.n_bbo += 1
        flags = list(dq_flags or [])
        if bbo_ok and not flags:
            self.n_bbo_ok += 1
        else:
            self.n_bbo_dq += 1
        if "CROSSED_BOOK" in flags:
            self.n_crossed += 1
        if "LOCKED_BOOK" in flags:
            self.n_locked += 1
        if u_diag:
            if u_diag.get("dup"):
                self.n_dup_u += 1
            if u_diag.get("reorder"):
                self.n_reorder_u += 1
            if u_diag.get("numerical_gap"):
                self.n_u_numerical_gaps += 1
        if epoch is not None:
            self.epochs.add(int(epoch))
        if self.first_recv_ms is None:
            self.first_recv_ms = recv_ms
        self.last_recv_ms = recv_ms
        if mono_ns is not None:
            if self.first_mono_ns is None:
                self.first_mono_ns = int(mono_ns)
            self.last_mono_ns = int(mono_ns)
        if prev_recv_ms is not None:
            gap = recv_ms - prev_recv_ms
            if gap >= 0:
                self.n_inter_event_gaps += 1
                self.sum_inter_event_ms += gap
                if gap > self.max_inter_event_ms:
                    self.max_inter_event_ms = gap
                # bounded reservoir for median
                if len(self.gap_samples_ms) < self._GAP_RESERVOIR:
                    self.gap_samples_ms.append(gap)
                else:
                    # replace periodically to keep spread of samples
                    idx = self.n_inter_event_gaps % self._GAP_RESERVOIR
                    self.gap_samples_ms[idx] = gap

        if self.first_mid is None:
            self.first_mid = mid
        self.last_mid = mid
        self.min_mid = mid if self.min_mid is None else min(self.min_mid, mid)
        self.max_mid = mid if self.max_mid is None else max(self.max_mid, mid)

        if mid > 0 and spread >= 0:
            spread_bps = (spread / mid) * 10_000.0
            self.sum_spread += spread
            self.sum_spread_bps += spread_bps
            self.n_spread += 1
            self.min_spread = spread if self.min_spread is None else min(self.min_spread, spread)
            self.max_spread = spread if self.max_spread is None else max(self.max_spread, spread)
            # Time-weighted: weight prior quote only while within freshness; never
            # invent coverage across long gaps / uncertain intervals.
            if (
                self._tw_last_recv_ms is not None
                and self._tw_last_spread_bps is not None
                and recv_ms > self._tw_last_recv_ms
            ):
                dt = recv_ms - self._tw_last_recv_ms
                if dt <= self._tw_freshness_ms:
                    self.tw_spread_bps_num += self._tw_last_spread_bps * dt
                    self.tw_spread_denom_ms += dt
            self._tw_last_recv_ms = recv_ms
            self._tw_last_spread_bps = spread_bps

        self.sum_bid_qty += bid_qty
        self.sum_ask_qty += ask_qty
        self.n_qty += 1

        if prev_mid is not None and prev_mid > 0 and mid > 0:
            r = math.log(mid / prev_mid)
            self.n_mid_ret += 1
            self.sum_mid_ret += r
            self.sum_mid_ret_sq += r * r
            sgn = 0 if abs(r) < 1e-15 else (1 if r > 0 else -1)
            if sgn != 0 and self.last_ret_sign != 0 and sgn != self.last_ret_sign:
                self.n_sign_flips += 1
            if sgn != 0:
                self.last_ret_sign = sgn
        return mid

    def observe_trade(self, *, qty: float, is_buyer_maker: Optional[bool]) -> None:
        self.n_trades += 1
        self.trade_qty += qty
        if is_buyer_maker is True:
            self.sell_qty += qty  # seller aggression (buyer is maker)
        elif is_buyer_maker is False:
            self.buy_qty += qty

    @property
    def mid_return(self) -> Optional[float]:
        if self.first_mid is None or self.last_mid is None or self.first_mid <= 0:
            return None
        return math.log(self.last_mid / self.first_mid)

    @property
    def price_range_bps(self) -> Optional[float]:
        if None in (self.min_mid, self.max_mid, self.first_mid) or self.first_mid <= 0:
            return None
        return ((self.max_mid - self.min_mid) / self.first_mid) * 10_000.0

    @property
    def realized_var(self) -> Optional[float]:
        if self.n_mid_ret < 2:
            return None
        # population second moment of log-returns
        mean = self.sum_mid_ret / self.n_mid_ret
        return max(0.0, self.sum_mid_ret_sq / self.n_mid_ret - mean * mean)

    @property
    def event_return_std(self) -> Optional[float]:
        """Stdev of successive event-time mid log-returns within the minute.

        Not conventional realized volatility (which accumulates squared returns
        on a fixed sampling grid). Kept distinct per Stage 2 reconciliation.
        """
        rv = self.realized_var
        return None if rv is None else math.sqrt(rv)

    # Back-compat alias — do not treat as conventional RV
    @property
    def realized_vol(self) -> Optional[float]:
        return self.event_return_std

    @property
    def mean_spread(self) -> Optional[float]:
        return None if self.n_spread == 0 else self.sum_spread / self.n_spread

    @property
    def mean_spread_bps(self) -> Optional[float]:
        """Event-weighted mean spread in bps (each BBO print one observation)."""
        return None if self.n_spread == 0 else self.sum_spread_bps / self.n_spread

    @property
    def time_weighted_spread_bps(self) -> Optional[float]:
        """Freshness-capped piecewise-constant time-weighted spread in bps."""
        if self.tw_spread_denom_ms <= 0:
            return None
        return self.tw_spread_bps_num / self.tw_spread_denom_ms

    def finalize_time_weighted_spread(self, minute_end_ms: int) -> None:
        """Extend last fresh quote at most freshness_ms toward minute end — never beyond."""
        if self._tw_last_recv_ms is None or self._tw_last_spread_bps is None:
            return
        horizon = min(minute_end_ms, self._tw_last_recv_ms + self._tw_freshness_ms)
        if horizon > self._tw_last_recv_ms:
            dt = horizon - self._tw_last_recv_ms
            self.tw_spread_bps_num += self._tw_last_spread_bps * dt
            self.tw_spread_denom_ms += dt
            self._tw_last_recv_ms = horizon

    @property
    def mean_bid_qty(self) -> Optional[float]:
        return None if self.n_qty == 0 else self.sum_bid_qty / self.n_qty

    @property
    def mean_ask_qty(self) -> Optional[float]:
        return None if self.n_qty == 0 else self.sum_ask_qty / self.n_qty

    @property
    def qty_imbalance(self) -> Optional[float]:
        if self.n_qty == 0:
            return None
        s = self.sum_bid_qty + self.sum_ask_qty
        if s <= 0:
            return None
        return (self.sum_bid_qty - self.sum_ask_qty) / s

    @property
    def trade_imbalance(self) -> Optional[float]:
        s = self.buy_qty + self.sell_qty
        if s <= 0:
            return None
        return (self.buy_qty - self.sell_qty) / s


def _floor_minute(ms: int) -> int:
    return (ms // 60_000) * 60_000



def _count_jsonl_lines(path: Path) -> int:
    if not path.exists():
        return 0
    n = 0
    with path.open("rb") as f:
        for _ in f:
            n += 1
    return n


def _last_jsonl_record(path: Path) -> Optional[Dict[str, Any]]:
    """Return the last complete JSONL object without loading the full file."""
    if not path.exists() or path.stat().st_size == 0:
        return None
    with path.open("rb") as f:
        f.seek(0, 2)
        pos = f.tell()
        # walk back for last non-empty line
        block = 65536
        buf = b""
        while pos > 0:
            step = min(block, pos)
            pos -= step
            f.seek(pos)
            buf = f.read(step) + buf
            if buf.count(b"\n") >= 2 or pos == 0:
                break
        lines = [ln for ln in buf.splitlines() if ln.strip()]
        if not lines:
            return None
        return json.loads(lines[-1].decode("utf-8", errors="replace"))


def _detect_sigint_evidence(out_dir: Path) -> Optional[Dict[str, Any]]:
    """Best-effort external SIGINT evidence from capture logs (no Stage 1 changes)."""
    for name in ("capture.log", "capture_session2.log"):
        p = out_dir / name
        if not p.exists() or p.stat().st_size == 0:
            continue
        try:
            txt = p.read_text(errors="replace")
        except OSError:
            continue
        if "KeyboardInterrupt" in txt or "SIGINT" in txt:
            return {
                "source": str(p),
                "evidence": "KeyboardInterrupt/SIGINT text present in capture log",
                "precise_wall_timestamp_recorded": False,
                "note": (
                    "SIGINT/process-exit is evidenced, but the log does not record an "
                    "authoritative wall-clock stop timestamp. Exact process-exit time remains uncertain."
                ),
            }
    return None


def load_health(
    path: Path,
    *,
    endpoint_utc_ms: Optional[int] = None,
    endpoint_mono_ns: Optional[int] = None,
    endpoint_kind: Optional[str] = None,
) -> Dict[str, Any]:
    events: List[Dict[str, Any]] = []
    with path.open() as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            events.append(json.loads(line))
    session_start = next(e for e in events if e.get("event") == "session_start")
    session_stop = next((e for e in events if e.get("event") == "session_stop"), None)
    connected = [e for e in events if e.get("event") == "connected"]
    disconnects = [e for e in events if e.get("event") == "disconnect_or_error"]
    forced = [e for e in events if e.get("event") == "forced_reconnect_requested"]
    progress = [e for e in events if e.get("event") == "progress"]
    last_progress = progress[-1] if progress else None

    # Resolve observation endpoint (never silently use last BBO)
    if session_stop is not None:
        end_utc = int(session_stop["receive_utc_ms"])
        end_mono = int(session_stop.get("mono_ns") or 0) or None
        ep_kind = "session_stop"
        ep_status = "recorded"
    elif endpoint_utc_ms is not None:
        end_utc = int(endpoint_utc_ms)
        end_mono = int(endpoint_mono_ns) if endpoint_mono_ns is not None else None
        ep_kind = endpoint_kind or "live_snapshot_cutoff"
        ep_status = (
            "uncertain"
            if (endpoint_kind or "").startswith("uncertain")
            else "snapshot"
        )
    elif last_progress is not None:
        end_utc = int(last_progress["receive_utc_ms"])
        end_mono = int(last_progress.get("mono_ns") or 0) or None
        ep_kind = "uncertain_no_session_stop"
        ep_status = "uncertain"
    else:
        end_utc = int(session_start["receive_utc_ms"])
        end_mono = int(session_start.get("mono_ns") or 0) or None
        ep_kind = "uncertain_no_endpoint"
        ep_status = "uncertain"

    start_utc = int(session_start["receive_utc_ms"])
    start_mono = int(session_start.get("mono_ns") or 0) or None

    # Connected segments — UTC for calendar minute coverage; mono for durations
    segments_utc: List[Tuple[int, int, int]] = []
    segments_mono: List[Tuple[int, int, int]] = []
    cur_utc: Optional[Tuple[int, int]] = None
    cur_mono: Optional[Tuple[int, int]] = None
    ordered = sorted(
        [e for e in events if e.get("event") in ("connected", "disconnect_or_error")],
        key=lambda e: int(e.get("mono_ns") or e["receive_utc_ms"]),
    )
    for e in ordered:
        if e["event"] == "connected":
            cur_utc = (int(e["receive_utc_ms"]), int(e.get("connection_epoch") or 0))
            cur_mono = (int(e.get("mono_ns") or 0), int(e.get("connection_epoch") or 0))
        elif e["event"] == "disconnect_or_error":
            if cur_utc is not None:
                segments_utc.append((cur_utc[0], int(e["receive_utc_ms"]), cur_utc[1]))
                cur_utc = None
            if cur_mono is not None and e.get("mono_ns") is not None:
                segments_mono.append(
                    (cur_mono[0], int(e["mono_ns"]), cur_mono[1])
                )
                cur_mono = None
    if cur_utc is not None and end_utc > cur_utc[0]:
        segments_utc.append((cur_utc[0], end_utc, cur_utc[1]))
    if cur_mono is not None and end_mono is not None and end_mono >= cur_mono[0]:
        segments_mono.append((cur_mono[0], end_mono, cur_mono[1]))

    gaps: List[Dict[str, Any]] = []
    for d in disconnects:
        d_ms = int(d["receive_utc_ms"])
        d_mono = int(d.get("mono_ns") or 0)
        nxt = next((c for c in connected if int(c["receive_utc_ms"]) > d_ms), None)
        if nxt:
            n_ms = int(nxt["receive_utc_ms"])
            n_mono = int(nxt.get("mono_ns") or 0)
            gaps.append(
                {
                    "disconnect_utc_ms": d_ms,
                    "reconnect_utc_ms": n_ms,
                    "gap_utc_ms": n_ms - d_ms,
                    "gap_mono_ms": ((n_mono - d_mono) / 1_000_000.0)
                    if d_mono and n_mono and n_mono >= d_mono
                    else None,
                    # back-compat alias used by minute overlap helpers
                    "gap_ms": n_ms - d_ms,
                    "from_epoch": d.get("connection_epoch"),
                    "to_epoch": nxt.get("connection_epoch"),
                    "error": (d.get("error") or "")[:200],
                    "disconnect_ist": _ist(d_ms),
                    "reconnect_ist": _ist(n_ms),
                }
            )

    connected_mono_ms = sum(
        max(0, (e - s)) / 1_000_000.0 for s, e, _ in segments_mono
    )
    connected_utc_ms = sum(max(0, e - s) for s, e, _ in segments_utc)
    observation_mono_ms = None
    if start_mono and end_mono and end_mono >= start_mono:
        observation_mono_ms = (end_mono - start_mono) / 1_000_000.0
    calendar_wall_utc_ms = end_utc - start_utc
    clock_divergence = None
    if observation_mono_ms is not None and calendar_wall_utc_ms > 0:
        ratio = observation_mono_ms / calendar_wall_utc_ms
        utc_minus_mono = calendar_wall_utc_ms - observation_mono_ms
        if ratio < 0.95 or ratio > 1.05:
            clock_divergence = {
                "label": "STEPWISE_CLOCK_DIVERGENCE",
                "temporal_relationship": "COLOCATED_WITH_ZERO_BBO_INTERVALS",
                "clock_cause": "UNRESOLVED",
                "host_suspend_hypothesis": "HOST_SUSPEND_SUSPECTED",
                "host_suspend_established": False,
                "market_inactivity": "NOT_ESTABLISHED",
                "observability": "UNRESOLVED",
                # back-compat alias — not a causal claim
                "status": "STEPWISE_CLOCK_DIVERGENCE",
                "utc_elapsed_ms": calendar_wall_utc_ms,
                "monotonic_elapsed_ms": observation_mono_ms,
                "utc_minus_monotonic_ms": utc_minus_mono,
                "mono_over_calendar": ratio,
                "auto_classified_as_host_suspend": False,
                "auto_classified_as_outage": False,
                "auto_classified_as_dq": False,
                "alternate_explanations": [
                    "Wall-clock / CLOCK_REALTIME step or guest time sync",
                    "Hypervisor pause that does not accumulate BOOTTIME−MONOTONIC",
                    "Linux host suspend (hypothesis only; constrained if BOOTTIME≈MONOTONIC on same boot)",
                ],
                "corroboration_needed": [
                    "Paired UTC and mono stamps across journals (present)",
                    "CLOCK_BOOTTIME vs CLOCK_MONOTONIC + boot_id (accumulated suspend since boot)",
                    "Host suspend/resume or hypervisor pause records where available",
                    "Wall-clock / NTP step evidence where available",
                    "WebSocket disconnect/reconnect timestamps around the interval",
                ],
                "note": (
                    "Prefer STEPWISE_CLOCK_DIVERGENCE when UTC/mono discontinuities are discrete "
                    "and temporally co-located with zero-BBO intervals. Association ≠ causation; "
                    "clock cause remains UNRESOLVED. "
                    "HOST_SUSPEND_SUSPECTED is a hypothesis only — not established from "
                    "UTC−mono alone. Near-zero CLOCK_BOOTTIME−MONOTONIC on the same boot "
                    "is difficult to reconcile with multi-hour Linux suspend. "
                    "UTC elapsed remains the calendar observation-window denominator. "
                    "Monotonic elapsed is a runtime diagnostic only — not connected time. "
                    "Do not count the full UTC window as confirmed WebSocket-connected. "
                    "No market-inactivity conclusion from zero-BBO receipt alone."
                ),
            }

    return {
        "session_id": session_start["session_id"],
        "session_start_utc_ms": start_utc,
        "session_start_mono_ns": start_mono,
        "session_start_ist": _ist(start_utc),
        "url": session_start.get("url"),
        "n_connected": len(connected),
        "n_disconnect_or_error": len(disconnects),
        "n_forced_reconnect_requested": len(forced),
        "n_connection_epochs": len({int(c.get("connection_epoch") or 0) for c in connected}),
        "epochs": sorted({int(c.get("connection_epoch") or 0) for c in connected}),
        "segments": segments_utc,  # calendar minute coverage
        "segments_mono": segments_mono,
        "gaps": gaps,
        "n_disconnect": len(disconnects),  # alias of n_disconnect_or_error
        "last_progress": last_progress,
        "session_stop": session_stop,
        "endpoint": {
            "kind": ep_kind,
            "status": ep_status,
            "utc_ms": end_utc,
            "mono_ns": end_mono,
            "ist": _ist(end_utc),
            "note": (
                "Do not end the observation window at the last BBO; "
                "use session_stop or an explicit snapshot cutoff."
            ),
        },
        "observation_mono_ms": observation_mono_ms,
        "connected_mono_ms": connected_mono_ms,
        "connected_utc_ms": connected_utc_ms,
        "wall_calendar_utc_ms": calendar_wall_utc_ms,
        "clock_divergence": clock_divergence,
        "events": events,
    }


def _minute_connected_fraction(minute_ms: int, segments: Sequence[Tuple[int, int, int]]) -> float:
    start = minute_ms
    end = minute_ms + 60_000
    covered = 0
    for s, e, _ep in segments:
        a = max(s, start)
        b = min(e, end)
        if b > a:
            covered += b - a
    return covered / 60_000.0


def _minute_overlaps_gap(minute_ms: int, gaps: Sequence[Dict[str, Any]]) -> bool:
    start = minute_ms
    end = minute_ms + 60_000
    for g in gaps:
        gs = int(g["disconnect_utc_ms"])
        ge = int(g["reconnect_utc_ms"])
        if gs < end and ge > start:
            return True
    return False


def _iter_jsonl_bytes(path: Path, max_bytes: Optional[int] = None):
    """Yield JSON objects from a JSONL prefix (complete lines only)."""
    with path.open("rb") as f:
        read = 0
        while True:
            if max_bytes is not None and read >= max_bytes:
                break
            line = f.readline()
            if not line:
                break
            read += len(line)
            if max_bytes is not None and read > max_bytes:
                # incomplete trailing line beyond cutoff — drop
                break
            s = line.decode("utf-8", errors="replace").strip()
            if not s:
                continue
            yield json.loads(s)


def stream_minutes(
    *,
    book_path: Path,
    trade_path: Optional[Path],
    health: Dict[str, Any],
    book_max_bytes: Optional[int] = None,
    trade_max_bytes: Optional[int] = None,
) -> Dict[int, MinuteAgg]:
    minutes: Dict[int, MinuteAgg] = {}
    segments = health["segments"]
    gaps = health["gaps"]
    end_utc = int(health["endpoint"]["utc_ms"])

    def get_m(ms: int) -> MinuteAgg:
        key = _floor_minute(ms)
        m = minutes.get(key)
        if m is None:
            m = MinuteAgg(minute_utc_ms=key)
            m.connected_fraction = _minute_connected_fraction(key, segments)
            m.overlaps_transport_gap = _minute_overlaps_gap(key, gaps)
            minutes[key] = m
        return m

    prev_mid: Optional[float] = None
    prev_recv: Optional[int] = None
    prev_epoch: Optional[int] = None

    for o in _iter_jsonl_bytes(book_path, book_max_bytes):
        recv = int(o["receive_utc_ms"])
        if recv > end_utc:
            break
        epoch = o.get("connection_epoch")
        # Do not treat mid continuity across epoch / transport gap as continuous
        if prev_epoch is not None and epoch is not None and int(epoch) != int(prev_epoch):
            prev_mid = None
            prev_recv = None
        bid = _safe_float(o.get("bid"))
        ask = _safe_float(o.get("ask"))
        bq = _safe_float(o.get("bid_qty")) or 0.0
        aq = _safe_float(o.get("ask_qty")) or 0.0
        if bid is None or ask is None:
            continue
        mid = 0.5 * (bid + ask)
        spread = ask - bid
        m = get_m(recv)
        prev_mid = m.observe_bbo(
            mid=mid,
            spread=spread,
            bid_qty=bq,
            ask_qty=aq,
            recv_ms=recv,
            mono_ns=int(o["mono_ns"]) if o.get("mono_ns") is not None else None,
            epoch=epoch,
            bbo_ok=bool(o.get("bbo_ok", True)),
            dq_flags=o.get("dq_flags") or [],
            u_diag=o.get("u_diag"),
            prev_mid=prev_mid,
            prev_recv_ms=prev_recv,
        )
        prev_recv = recv
        prev_epoch = int(epoch) if epoch is not None else prev_epoch

    if trade_path and trade_path.exists():
        for o in _iter_jsonl_bytes(trade_path, trade_max_bytes):
            recv = int(o["receive_utc_ms"])
            if recv > end_utc:
                break
            qty = _safe_float(o.get("qty")) or 0.0
            m = get_m(recv)
            m.observe_trade(qty=qty, is_buyer_maker=o.get("is_buyer_maker"))

    return minutes


def _fill_planned_minutes(
    minutes: Dict[int, MinuteAgg],
    start_ms: int,
    end_ms: int,
    health: Dict[str, Any],
) -> List[MinuteAgg]:
    """Include zero-event buckets inside the observation window (Coverage Plan §3)."""
    first = _floor_minute(start_ms)
    last = _floor_minute(end_ms)
    out: List[MinuteAgg] = []
    t = first
    while t <= last:
        if t in minutes:
            out.append(minutes[t])
        else:
            m = MinuteAgg(minute_utc_ms=t)
            m.connected_fraction = _minute_connected_fraction(t, health["segments"])
            m.overlaps_transport_gap = _minute_overlaps_gap(t, health["gaps"])
            out.append(m)
        t += 60_000
    return out


@dataclass
class WindowView:
    start_utc_ms: int
    end_utc_ms: int  # exclusive
    resolution_sec: int
    n_child_minutes: int
    n_bbo: int
    n_trades: int
    trade_qty: float
    buy_qty: float
    sell_qty: float
    first_mid: Optional[float]
    last_mid: Optional[float]
    min_mid: Optional[float]
    max_mid: Optional[float]
    mid_return: Optional[float]
    price_range_bps: Optional[float]
    # from child 1m realized vols / returns
    mean_child_event_return_std: Optional[float]
    max_child_event_return_std: Optional[float]
    child_return_sign_flips: int
    mean_spread_bps_event_weighted: Optional[float]
    mean_spread_bps_time_weighted: Optional[float]
    mean_bid_qty: Optional[float]
    mean_ask_qty: Optional[float]
    mean_qty_imbalance: Optional[float]
    trade_imbalance: Optional[float]
    valid_child_minutes: int
    zero_bbo_minutes: int
    gap_qualified_minutes: int
    low_connected_minutes: int
    quality: str  # valid | qualified_gap | sparse | disconnected

    def as_dict(self) -> Dict[str, Any]:
        return {
            "start_utc_ms": self.start_utc_ms,
            "end_utc_ms": self.end_utc_ms,
            "start_ist": _ist(self.start_utc_ms),
            "end_ist": _ist(self.end_utc_ms),
            "resolution": RESOLUTION_LABEL[self.resolution_sec],
            "n_child_minutes": self.n_child_minutes,
            "n_bbo": self.n_bbo,
            "n_trades": self.n_trades,
            "trade_qty": self.trade_qty,
            "buy_qty": self.buy_qty,
            "sell_qty": self.sell_qty,
            "first_mid": self.first_mid,
            "last_mid": self.last_mid,
            "min_mid": self.min_mid,
            "max_mid": self.max_mid,
            "mid_return": self.mid_return,
            "mid_return_bps": None if self.mid_return is None else self.mid_return * 10_000.0,
            "price_range_bps": self.price_range_bps,
            "mean_child_event_return_std": self.mean_child_event_return_std,
            "max_child_event_return_std": self.max_child_event_return_std,
            # deprecated aliases (not conventional realized vol)
            "mean_child_rv": self.mean_child_event_return_std,
            "max_child_rv": self.max_child_event_return_std,
            "child_return_sign_flips": self.child_return_sign_flips,
            "mean_spread_bps_event_weighted": self.mean_spread_bps_event_weighted,
            "mean_spread_bps_time_weighted": self.mean_spread_bps_time_weighted,
            "mean_spread_bps": self.mean_spread_bps_event_weighted,
            "mean_bid_qty": self.mean_bid_qty,
            "mean_ask_qty": self.mean_ask_qty,
            "mean_qty_imbalance": self.mean_qty_imbalance,
            "trade_imbalance": self.trade_imbalance,
            "valid_child_minutes": self.valid_child_minutes,
            "zero_bbo_minutes": self.zero_bbo_minutes,
            "gap_qualified_minutes": self.gap_qualified_minutes,
            "low_connected_minutes": self.low_connected_minutes,
            "quality": self.quality,
        }


def rollup_nonoverlapping(minutes: Sequence[MinuteAgg], resolution_sec: int) -> List[WindowView]:
    """Non-overlapping windows — independent analytical units (not overlapping samples)."""
    if not minutes:
        return []
    step = resolution_sec // 60
    assert resolution_sec % 60 == 0
    out: List[WindowView] = []
    i = 0
    while i < len(minutes):
        chunk = minutes[i : i + step]
        if not chunk:
            break
        # require full window for independence at that scale (partial trailing → qualified)
        partial = len(chunk) < step
        n_bbo = sum(m.n_bbo for m in chunk)
        n_trades = sum(m.n_trades for m in chunk)
        trade_qty = sum(m.trade_qty for m in chunk)
        buy_qty = sum(m.buy_qty for m in chunk)
        sell_qty = sum(m.sell_qty for m in chunk)
        first_mid = next((m.first_mid for m in chunk if m.first_mid is not None), None)
        last_mid = next((m.last_mid for m in reversed(chunk) if m.last_mid is not None), None)
        mins = [m.min_mid for m in chunk if m.min_mid is not None]
        maxs = [m.max_mid for m in chunk if m.max_mid is not None]
        min_mid = min(mins) if mins else None
        max_mid = max(maxs) if maxs else None
        mid_return = None
        if first_mid and last_mid and first_mid > 0:
            mid_return = math.log(last_mid / first_mid)
        price_range_bps = None
        if first_mid and min_mid is not None and max_mid is not None and first_mid > 0:
            price_range_bps = ((max_mid - min_mid) / first_mid) * 10_000.0
        for m in chunk:
            m.finalize_time_weighted_spread(m.minute_utc_ms + 60_000)
        child_rvs = [m.event_return_std for m in chunk if m.event_return_std is not None]
        child_rets = [m.mid_return for m in chunk if m.mid_return is not None]
        flips = 0
        last_s = 0
        for r in child_rets:
            s = 0 if abs(r) < 1e-15 else (1 if r > 0 else -1)
            if s != 0 and last_s != 0 and s != last_s:
                flips += 1
            if s != 0:
                last_s = s
        spreads_ew = [m.mean_spread_bps for m in chunk if m.mean_spread_bps is not None]
        spreads_tw = [m.time_weighted_spread_bps for m in chunk if m.time_weighted_spread_bps is not None]
        bqs = [m.mean_bid_qty for m in chunk if m.mean_bid_qty is not None]
        aqs = [m.mean_ask_qty for m in chunk if m.mean_ask_qty is not None]
        imbs = [m.qty_imbalance for m in chunk if m.qty_imbalance is not None]
        zero_bbo = sum(1 for m in chunk if m.n_bbo == 0)
        gap_q = sum(1 for m in chunk if m.overlaps_transport_gap)
        low_c = sum(1 for m in chunk if m.connected_fraction < 0.99)
        valid = sum(
            1
            for m in chunk
            if m.n_bbo > 0 and not m.overlaps_transport_gap and m.connected_fraction >= 0.99
        )
        if gap_q or low_c:
            quality = "qualified_gap"
        elif n_bbo == 0:
            quality = "disconnected" if any(m.connected_fraction < 0.5 for m in chunk) else "sparse"
        elif partial:
            quality = "partial_trailing"
        else:
            quality = "valid"
        ti = None
        s = buy_qty + sell_qty
        if s > 0:
            ti = (buy_qty - sell_qty) / s
        start = chunk[0].minute_utc_ms
        end = chunk[-1].minute_utc_ms + 60_000
        out.append(
            WindowView(
                start_utc_ms=start,
                end_utc_ms=end,
                resolution_sec=resolution_sec,
                n_child_minutes=len(chunk),
                n_bbo=n_bbo,
                n_trades=n_trades,
                trade_qty=trade_qty,
                buy_qty=buy_qty,
                sell_qty=sell_qty,
                first_mid=first_mid,
                last_mid=last_mid,
                min_mid=min_mid,
                max_mid=max_mid,
                mid_return=mid_return,
                price_range_bps=price_range_bps,
                mean_child_event_return_std=statistics.fmean(child_rvs) if child_rvs else None,
                max_child_event_return_std=max(child_rvs) if child_rvs else None,
                child_return_sign_flips=flips,
                mean_spread_bps_event_weighted=statistics.fmean(spreads_ew) if spreads_ew else None,
                mean_spread_bps_time_weighted=statistics.fmean(spreads_tw) if spreads_tw else None,
                mean_bid_qty=statistics.fmean(bqs) if bqs else None,
                mean_ask_qty=statistics.fmean(aqs) if aqs else None,
                mean_qty_imbalance=statistics.fmean(imbs) if imbs else None,
                trade_imbalance=ti,
                valid_child_minutes=valid,
                zero_bbo_minutes=zero_bbo,
                gap_qualified_minutes=gap_q,
                low_connected_minutes=low_c,
                quality=quality,
            )
        )
        i += step
    return out


def _dist_summary(xs: Sequence[float]) -> Dict[str, Any]:
    if not xs:
        return {"n": 0}
    return {
        "n": len(xs),
        "min": min(xs),
        "p25": _pct(xs, 25),
        "p50": _pct(xs, 50),
        "p75": _pct(xs, 75),
        "max": max(xs),
        "mean": statistics.fmean(xs),
    }


def _direction_label(ret: Optional[float], deadzone: float) -> str:
    if ret is None:
        return "unknown"
    if abs(ret) <= deadzone:
        return "stationary"
    return "up" if ret > 0 else "down"


def analyze_diversity(
    windows: Sequence[WindowView],
    *,
    shared_edges: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Descriptive intra-session diversity from measured distributions (no regime scores).

    Feature definitions (resolution window W among usable windows):
    - mean_child_event_return_std: mean of per-1m event_return_std (NOT conventional RV)
    - mean_spread_bps_event_weighted / time_weighted: see feature_definitions
    - n_trades: count of aggTrade events received in W (activity proxy)
    - mid_return: log(last_mid/first_mid) across W
    - direction: up/down if |mid_return| > deadzone else stationary;
      deadzone = session (or shared) p25 of |mid_return| on usable windows

    Tertiles are computed on usable windows only. Session-internal tertiles are NOT
    cross-session comparable; pass shared_edges for pooled thresholds.
    Transitions count only calendar-adjacent usable pairs (no jumps across sparse/
    gap/uncertain windows).
    """
    # Complete windows only for thresholds/transitions; partial_trailing reported separately.
    usable = [w for w in windows if w.quality == "valid" and w.n_bbo > 0]
    partial = [w for w in windows if w.quality == "partial_trailing" and w.n_bbo > 0]
    rvs = [w.mean_child_event_return_std for w in usable if w.mean_child_event_return_std is not None]
    spreads = [w.mean_spread_bps_event_weighted for w in usable if w.mean_spread_bps_event_weighted is not None]
    acts = [float(w.n_trades) for w in usable]
    rets = [w.mid_return for w in usable if w.mid_return is not None]
    abs_rets = [abs(r) for r in rets]

    if shared_edges:
        deadzone = float(shared_edges.get("deadzone_abs_return") or 0.0)
        rv_e = shared_edges.get("vol_edges")
        sp_e = shared_edges.get("spread_edges")
        ac_e = shared_edges.get("activity_edges")
        edge_basis = shared_edges.get("basis", "shared")
    else:
        deadzone = _pct(abs_rets, 25) or 0.0
        rv_e = _tertile_edges(rvs)
        sp_e = _tertile_edges(spreads)
        ac_e = _tertile_edges(acts)
        edge_basis = "session_internal"

    labels = []
    for w in usable:
        labels.append(
            {
                "start_ist": _ist(w.start_utc_ms),
                "start_utc_ms": w.start_utc_ms,
                "end_utc_ms": w.end_utc_ms,
                "vol_band": _bucket(w.mean_child_event_return_std or 0.0, rv_e) if w.mean_child_event_return_std is not None else "unscored",
                "spread_band": _bucket(w.mean_spread_bps_event_weighted or 0.0, sp_e)
                if w.mean_spread_bps_event_weighted is not None
                else "unscored",
                "activity_band": _bucket(float(w.n_trades), ac_e),
                "direction": _direction_label(w.mid_return, deadzone),
                "sign_flips": w.child_return_sign_flips,
                "quality": w.quality,
                "mean_child_event_return_std": w.mean_child_event_return_std,
                "mean_spread_bps_event_weighted": w.mean_spread_bps_event_weighted,
                "mean_spread_bps_time_weighted": w.mean_spread_bps_time_weighted,
                "n_trades": w.n_trades,
                "mid_return": w.mid_return,
            }
        )

    def transitions(key: str) -> Dict[str, Any]:
        """Count band changes only across calendar-adjacent usable windows."""
        c = Counter()
        n_eligible = 0
        n_excluded_nonadjacent = 0
        for i in range(len(usable) - 1):
            a, b = usable[i], usable[i + 1]
            if b.start_utc_ms != a.end_utc_ms:
                n_excluded_nonadjacent += 1
                continue
            n_eligible += 1
            la, lb = labels[i][key], labels[i + 1][key]
            if la != lb:
                c[f"{la}->{lb}"] += 1
        # run lengths along calendar-adjacent chains only
        runs: List[Tuple[str, int]] = []
        if usable:
            chain_key = labels[0][key]
            n = 1
            for i in range(1, len(usable)):
                if usable[i].start_utc_ms != usable[i - 1].end_utc_ms:
                    runs.append((chain_key, n))
                    chain_key = labels[i][key]
                    n = 1
                    continue
                if labels[i][key] == chain_key:
                    n += 1
                else:
                    runs.append((chain_key, n))
                    chain_key = labels[i][key]
                    n = 1
            runs.append((chain_key, n))
        return {
            "n_eligible_adjacent_pairs": n_eligible,
            "n_excluded_nonadjacent_usable_pairs": n_excluded_nonadjacent,
            "n_transitions": sum(c.values()),
            "transition_rate": (sum(c.values()) / n_eligible) if n_eligible else None,
            "transition_counts": dict(c.most_common(20)),
            "run_length_mean": statistics.fmean([n for _, n in runs]) if runs else None,
            "run_length_max": max((n for _, n in runs), default=None),
            "n_runs": len(runs),
            "state_counts": dict(Counter(x[key] for x in labels)),
            "note": (
                "Transitions counted only when consecutive usable windows are "
                "calendar-adjacent (end_utc_ms of prior == start_utc_ms of next). "
                "Pairs spanning sparse/gap/uncertain intervals are excluded."
            ),
        }

    # Cross-dimension co-occurrence (full occupancy, not top-N only)
    combo = Counter()
    for x in labels:
        combo[(x["vol_band"], x["spread_band"], x["activity_band"], x["direction"])] += 1

    return {
        "resolution": RESOLUTION_LABEL[windows[0].resolution_sec] if windows else None,
        "n_windows_total": len(windows),
        "n_windows_usable": len(usable),
        "feature_definitions": {
            "mean_child_event_return_std": (
                "Mean of per-1m event_return_std; event_return_std = sqrt(population "
                "variance of successive event-time mid log-returns within that minute). "
                "NOT conventional realized volatility (which would use sum of squared "
                "returns on a fixed sampling grid)."
            ),
            "mean_spread_bps_event_weighted": (
                "Mean of per-1m event-weighted mean((ask-bid)/mid*1e4) over received BBO prints."
            ),
            "mean_spread_bps_time_weighted": (
                "Mean of per-1m freshness-capped piecewise-constant time-weighted spread_bps "
                "(carry prior quote at most 2s; never across longer gaps)."
            ),
            "n_trades": "Count of aggTrade receipts in the window (activity proxy).",
            "mid_return": "log(last_mid/first_mid) across the window.",
            "direction": (
                "up/down if |mid_return| > deadzone else stationary; "
                "deadzone = p25 of |mid_return| on the threshold population."
            ),
        },
        "note": (
            "Bands are tertiles of measured values on usable windows — "
            "not bull/bear/sideways regimes and not a diversity score. "
            f"Threshold basis={edge_basis}."
        ),
        "threshold_basis": edge_basis,
        "deadzone_abs_return": deadzone,
        "deadzone_population": (
            "complete valid windows only (quality==valid); "
            + ("shared_edges override" if shared_edges else "session-internal |mid_return| p25")
        ),
        "transition_deadzone_source": (
            "same deadzone_abs_return used for direction labels on complete windows"
        ),
        "tertile_thresholds": {
            "vol_edges_mean_child_event_return_std": {"p33": None if rv_e is None else rv_e[0], "p67": None if rv_e is None else rv_e[1]},
            "spread_edges_mean_spread_bps_event_weighted": {
                "p33": None if sp_e is None else sp_e[0],
                "p67": None if sp_e is None else sp_e[1],
            },
            "activity_edges_n_trades": {
                "p33": None if ac_e is None else ac_e[0],
                "p67": None if ac_e is None else ac_e[1],
            },
            "direction_deadzone_abs_mid_return": deadzone,
        },
        "n_windows_partial_trailing_excluded": len(partial),
        "distributions": {
            "mean_child_event_return_std": _dist_summary(rvs),
            "mean_spread_bps_event_weighted": _dist_summary(spreads),
            "mean_spread_bps_time_weighted": _dist_summary(
                [w.mean_spread_bps_time_weighted for w in usable if w.mean_spread_bps_time_weighted is not None]
            ),
            "n_trades": _dist_summary(acts),
            "mid_return": _dist_summary(rets),
            "price_range_bps": _dist_summary(
                [w.price_range_bps for w in usable if w.price_range_bps is not None]
            ),
        },
        "temporal": {
            "vol_band": transitions("vol_band"),
            "spread_band": transitions("spread_band"),
            "activity_band": transitions("activity_band"),
            "direction": transitions("direction"),
        },
        "combo_occupancy": [
            {
                "vol": a,
                "spread": b,
                "activity": c,
                "direction": d,
                "n": n,
            }
            for (a, b, c, d), n in combo.most_common()
        ],
        "combo_top": [
            {
                "vol": a,
                "spread": b,
                "activity": c,
                "direction": d,
                "n": n,
            }
            for (a, b, c, d), n in combo.most_common(15)
        ],
        "window_labels_sample": labels[:12] + (labels[-6:] if len(labels) > 18 else []),
    }


def nested_stability(minutes: Sequence[MinuteAgg]) -> Dict[str, Any]:
    """Connect 60m view to underlying 5m variation (Coverage Plan multi-scale intent)."""
    w60 = rollup_nonoverlapping(minutes, 3600)
    w5 = rollup_nonoverlapping(minutes, 300)
    nested = []
    for h in w60:
        children = [
            w
            for w in w5
            if w.start_utc_ms >= h.start_utc_ms and w.end_utc_ms <= h.end_utc_ms
        ]
        child_rvs = [c.mean_child_event_return_std for c in children if c.mean_child_event_return_std is not None]
        child_rets = [c.mid_return for c in children if c.mid_return is not None]
        flips = 0
        last = 0
        for r in child_rets:
            s = 0 if abs(r) < 1e-15 else (1 if r > 0 else -1)
            if s and last and s != last:
                flips += 1
            if s:
                last = s
        nested.append(
            {
                "hour_start_ist": _ist(h.start_utc_ms),
                "hour_mid_return_bps": None if h.mid_return is None else h.mid_return * 10_000,
                "hour_range_bps": h.price_range_bps,
                "hour_mean_spread_bps": h.mean_spread_bps_event_weighted,
                "n_5m_children": len(children),
                "child_rv_min": min(child_rvs) if child_rvs else None,
                "child_rv_max": max(child_rvs) if child_rvs else None,
                "child_rv_mean": statistics.fmean(child_rvs) if child_rvs else None,
                "child_direction_flips": flips,
                "child_trade_n_min": min((c.n_trades for c in children), default=None),
                "child_trade_n_max": max((c.n_trades for c in children), default=None),
                "quality": h.quality,
            }
        )
    return {"hours": nested}


def _metric(
    *,
    value: Any,
    status: str,
    unit: Optional[str] = None,
    note: Optional[str] = None,
) -> Dict[str, Any]:
    """status: directly_observed | derived | unavailable | unreliable."""
    return {"value": value, "status": status, "unit": unit, "note": note}


def _gap_stats_from_minutes(chunk: Sequence[MinuteAgg]) -> Dict[str, Any]:
    samples: List[int] = []
    max_gap = 0
    n = 0
    s = 0.0
    for m in chunk:
        n += m.n_inter_event_gaps
        s += m.sum_inter_event_ms
        if m.max_inter_event_ms > max_gap:
            max_gap = m.max_inter_event_ms
        samples.extend(m.gap_samples_ms)
    if n == 0 and not samples:
        return {
            "n_gaps": 0,
            "median_ms": None,
            "mean_ms": None,
            "max_ms": None,
            "status": "unavailable",
            "note": "No intra-window BBO inter-receive gaps (zero or single observation).",
        }
    med = _pct([float(x) for x in samples], 50) if samples else None
    return {
        "n_gaps": n,
        "median_ms": med,
        "mean_ms": (s / n) if n else None,
        "max_ms": max_gap if max_gap > 0 else None,
        "status": "derived",
        "note": "Median from per-minute gap reservoir samples; max is exact within streamed minutes.",
    }


def _profile_chunk(
    chunk: Sequence[MinuteAgg],
    *,
    label: str,
    health: Dict[str, Any],
    continuity_claimed: bool = False,
) -> Dict[str, Any]:
    """Comparable window profile for sparse / neighbour / session context."""
    if not chunk:
        return {
            "label": label,
            "n_minutes": 0,
            "continuity_claimed": False,
            "note": "empty window",
            "measurements": {},
        }
    start_ms = chunk[0].minute_utc_ms
    end_ms = chunk[-1].minute_utc_ms + 60_000
    wall_ms = end_ms - start_ms
    connected_ms = int(round(sum(m.connected_fraction * 60_000 for m in chunk)))
    n_bbo = sum(m.n_bbo for m in chunk)
    n_tr = sum(m.n_trades for m in chunk)
    trade_qty = sum(m.trade_qty for m in chunk)
    buy_qty = sum(m.buy_qty for m in chunk)
    sell_qty = sum(m.sell_qty for m in chunk)
    zero_bbo = sum(1 for m in chunk if m.n_bbo == 0)
    first_mid = next((m.first_mid for m in chunk if m.first_mid is not None), None)
    last_mid = next((m.last_mid for m in reversed(chunk) if m.last_mid is not None), None)
    mins = [m.min_mid for m in chunk if m.min_mid is not None]
    maxs = [m.max_mid for m in chunk if m.max_mid is not None]
    spreads = [m.mean_spread_bps for m in chunk if m.mean_spread_bps is not None]
    rvs = [m.event_return_std for m in chunk if m.event_return_std is not None]
    bqs = [m.mean_bid_qty for m in chunk if m.mean_bid_qty is not None]
    aqs = [m.mean_ask_qty for m in chunk if m.mean_ask_qty is not None]
    imbs = [m.qty_imbalance for m in chunk if m.qty_imbalance is not None]
    mono_first = next((m.first_mono_ns for m in chunk if m.first_mono_ns is not None), None)
    mono_last = next((m.last_mono_ns for m in reversed(chunk) if m.last_mono_ns is not None), None)
    mono_dur_ms = None
    if mono_first is not None and mono_last is not None and mono_last >= mono_first:
        mono_dur_ms = (mono_last - mono_first) / 1_000_000.0

    market_status = "directly_observed" if n_bbo > 0 else "unavailable"
    market_note = None
    if n_bbo == 0:
        market_note = (
            "No BBO observations in window — price/liquidity path unavailable. "
            "Do not forward-fill prior quotes."
        )

    mid_ret = None
    range_bps = None
    if market_status == "directly_observed" and first_mid and last_mid and first_mid > 0:
        mid_ret = math.log(last_mid / first_mid) * 10_000.0
        if mins and maxs:
            range_bps = ((max(maxs) - min(mins)) / first_mid) * 10_000.0

    child_rets = [m.mid_return for m in chunk if m.mid_return is not None]
    flips = 0
    last_s = 0
    for r in child_rets:
        s = 0 if abs(r) < 1e-15 else (1 if r > 0 else -1)
        if s and last_s and s != last_s:
            flips += 1
        if s:
            last_s = s

    ti = None
    if buy_qty + sell_qty > 0:
        ti = (buy_qty - sell_qty) / (buy_qty + sell_qty)

    gaps = _gap_stats_from_minutes(chunk)
    hslice = _health_in_range(health, start_ms, end_ms)
    transport_gaps = hslice.get("overlapping_transport_gaps") or []

    return {
        "label": label,
        "start_utc_ms": start_ms,
        "end_utc_ms": end_ms,
        "start_utc_iso": datetime.fromtimestamp(start_ms / 1000.0, tz=timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
        "end_utc_iso": datetime.fromtimestamp(end_ms / 1000.0, tz=timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
        "start_ist": _ist(start_ms),
        "end_ist": _ist(end_ms),
        "actual_duration_ms": wall_ms,
        "actual_duration_min": wall_ms / 60_000.0,
        "n_minutes": len(chunk),
        "continuity_claimed": continuity_claimed,
        "continuity_note": (
            "Comparison does not imply continuity across interruption or missing-data boundaries."
            if not continuity_claimed
            else "Continuous observation claimed only within this window's observed events."
        ),
        "measurements": {
            "time_boundaries": {
                "start_end_utc": _metric(
                    value={"start": _ist(start_ms), "end": _ist(end_ms), "utc_iso": True},
                    status="directly_observed",
                    note="Calendar via receive_utc_ms; IST for reporting.",
                ),
                "monotonic_duration_ms": _metric(
                    value=mono_dur_ms,
                    status="derived" if mono_dur_ms is not None else "unavailable",
                    unit="ms",
                    note="From first/last mono_ns inside window when present.",
                ),
            },
            "observation_coverage": {
                "wall_ms": _metric(value=wall_ms, status="derived", unit="ms"),
                "connected_ms": _metric(
                    value=connected_ms,
                    status="derived",
                    unit="ms",
                    note="Sum of per-minute connected_fraction × 60s from health segments.",
                ),
                "coverage_ratio": _metric(
                    value=(connected_ms / wall_ms) if wall_ms else None,
                    status="derived",
                ),
            },
            "bbo_activity": {
                "n_updates": _metric(value=n_bbo, status="directly_observed"),
                "events_per_minute": _metric(
                    value=(n_bbo / (wall_ms / 60_000.0)) if wall_ms else None,
                    status="derived",
                    note="Includes zero-event minute buckets in the denominator.",
                ),
                "events_per_hour": _metric(
                    value=(n_bbo / (wall_ms / 3_600_000.0)) if wall_ms else None,
                    status="derived",
                ),
                "zero_bbo_minute_buckets": _metric(
                    value=zero_bbo, status="directly_observed"
                ),
            },
            "trade_activity": {
                "n_aggTrade": _metric(value=n_tr, status="directly_observed"),
                "volume": _metric(value=trade_qty, status="directly_observed", unit="base_qty"),
                "frequency_per_minute": _metric(
                    value=(n_tr / (wall_ms / 60_000.0)) if wall_ms else None,
                    status="derived",
                ),
                "side_imbalance": _metric(
                    value=ti,
                    status="derived" if ti is not None else "unavailable",
                    note="Buyer-aggressor vs seller-aggressor from is_buyer_maker; "
                    "does not prove bookTicker health.",
                ),
            },
            "inter_receive_gaps": _metric(
                value={
                    "n": gaps["n_gaps"],
                    "median_ms": gaps["median_ms"],
                    "mean_ms": gaps["mean_ms"],
                    "max_ms": gaps["max_ms"],
                },
                status=gaps["status"],
                note=gaps["note"],
            ),
            "transport": {
                "mean_connected_fraction": _metric(
                    value=statistics.fmean(m.connected_fraction for m in chunk),
                    status="derived",
                ),
                "epochs": _metric(
                    value=sorted({ep for m in chunk for ep in m.epochs})
                    or hslice.get("epochs_seen"),
                    status="directly_observed",
                ),
                "disconnects_in_window": _metric(
                    value=hslice.get("n_disconnect_events"),
                    status="directly_observed",
                ),
                "reconnects_in_window": _metric(
                    value=hslice.get("n_connected_events"),
                    status="directly_observed",
                ),
                "confirmed_transport_gaps": _metric(
                    value=transport_gaps,
                    status="directly_observed" if transport_gaps else "directly_observed",
                    note="Recorded disconnect→reconnect is a confirmed transport interruption, "
                    "not merely a sparse interval.",
                ),
            },
            "market_behaviour": {
                "mid_return_bps": _metric(
                    value=mid_ret, status=market_status, note=market_note
                ),
                "price_range_bps": _metric(
                    value=range_bps, status=market_status, note=market_note
                ),
                "mean_child_event_return_std": _metric(
                    value=statistics.fmean(rvs) if rvs else None,
                    status="derived" if rvs else "unavailable",
                    note=(market_note or "")
                    + " event_return_std ≠ conventional realized volatility.",
                ),
                # deprecated alias
                "mean_child_realized_vol": _metric(
                    value=statistics.fmean(rvs) if rvs else None,
                    status="derived" if rvs else "unavailable",
                    note="Alias of mean_child_event_return_std — not conventional RV.",
                ),
                "directional_sign_flips": _metric(
                    value=flips if n_bbo > 0 else None,
                    status="derived" if n_bbo > 0 else "unavailable",
                    note=market_note,
                ),
            },
            "liquidity": {
                "mean_spread_bps_event_weighted": _metric(
                    value=statistics.fmean(spreads) if spreads else None,
                    status="derived" if spreads else "unavailable",
                    note=(market_note or "") + " Event-weighted over BBO prints.",
                ),
                "mean_spread_bps": _metric(
                    value=statistics.fmean(spreads) if spreads else None,
                    status="derived" if spreads else "unavailable",
                    note="Alias of event-weighted spread.",
                ),
                "spread_min_max_bps": _metric(
                    value=(
                        {"min": min(spreads), "max": max(spreads)} if spreads else None
                    ),
                    status="derived" if spreads else "unavailable",
                    note=market_note,
                ),
                "mean_bid_qty": _metric(
                    value=statistics.fmean(bqs) if bqs else None,
                    status="derived" if bqs else "unavailable",
                    note=market_note,
                ),
                "mean_ask_qty": _metric(
                    value=statistics.fmean(aqs) if aqs else None,
                    status="derived" if aqs else "unavailable",
                    note=market_note,
                ),
                "qty_imbalance": _metric(
                    value=statistics.fmean(imbs) if imbs else None,
                    status="derived" if imbs else "unavailable",
                    note=market_note,
                ),
            },
            "data_quality": {
                "n_dup_u": _metric(
                    value=sum(m.n_dup_u for m in chunk),
                    status="directly_observed" if n_bbo > 0 else "unavailable",
                    note="Diagnostic only — not automatic lost-message claim.",
                ),
                "n_reorder_u": _metric(
                    value=sum(m.n_reorder_u for m in chunk),
                    status="directly_observed" if n_bbo > 0 else "unavailable",
                ),
                "n_u_numerical_gaps": _metric(
                    value=sum(m.n_u_numerical_gaps for m in chunk),
                    status="directly_observed" if n_bbo > 0 else "unavailable",
                    note="u gaps diagnostic only.",
                ),
                "n_crossed": _metric(
                    value=sum(m.n_crossed for m in chunk),
                    status="directly_observed" if n_bbo > 0 else "unavailable",
                ),
                "n_locked": _metric(
                    value=sum(m.n_locked for m in chunk),
                    status="directly_observed" if n_bbo > 0 else "unavailable",
                ),
                "n_bbo_dq_flagged": _metric(
                    value=sum(m.n_bbo_dq for m in chunk),
                    status="directly_observed" if n_bbo > 0 else "unavailable",
                ),
            },
            "persistence": {
                "health_progress_events": _metric(
                    value=hslice.get("n_progress_events"),
                    status="directly_observed",
                ),
                "progress_bookTicker_counters": _metric(
                    value=hslice.get("progress_n_bookTicker_first_last"),
                    status="directly_observed"
                    if hslice.get("progress_n_bookTicker_first_last")
                    else "unavailable",
                ),
                "progress_aggTrade_counters": _metric(
                    value=hslice.get("progress_n_aggTrade_first_last"),
                    status="directly_observed"
                    if hslice.get("progress_n_aggTrade_first_last")
                    else "unavailable",
                ),
                "note": _metric(
                    value=hslice.get("note"),
                    status="derived",
                ),
            },
        },
    }


def _neighbor_slice(
    minutes: Sequence[MinuteAgg],
    *,
    center_start_idx: int,
    center_end_idx: int,
    side: str,
    width_minutes: int,
    health: Dict[str, Any],
    label: str,
) -> Dict[str, Any]:
    """Before/after comparison window — no continuity across sparse boundary."""
    if side == "before":
        a = max(0, center_start_idx - width_minutes)
        b = center_start_idx
    else:
        a = center_end_idx
        b = min(len(minutes), center_end_idx + width_minutes)
    chunk = minutes[a:b]
    profile = _profile_chunk(
        chunk, label=label, health=health, continuity_claimed=False
    )
    profile["requested_width_minutes"] = width_minutes
    profile["side"] = side
    return profile


def _health_in_range(
    health: Dict[str, Any],
    start_ms: int,
    end_ms: int,
) -> Dict[str, Any]:
    events = [
        e
        for e in health.get("events") or []
        if start_ms <= int(e.get("receive_utc_ms") or 0) <= end_ms
    ]
    gaps = [
        g
        for g in health.get("gaps") or []
        if int(g["disconnect_utc_ms"]) < end_ms and int(g["reconnect_utc_ms"]) > start_ms
    ]
    progress = [e for e in events if e.get("event") == "progress"]
    disconnects = [e for e in events if e.get("event") == "disconnect_or_error"]
    connected = [e for e in events if e.get("event") == "connected"]
    epochs = sorted(
        {
            int(e.get("connection_epoch") or 0)
            for e in events
            if e.get("connection_epoch") is not None
        }
    )
    # Also include epochs from overlapping segments
    for s, e, ep in health.get("segments") or []:
        if s < end_ms and e > start_ms:
            epochs.append(int(ep))
    epochs = sorted(set(epochs))
    return {
        "n_progress_events": len(progress),
        "n_disconnect_events": len(disconnects),
        "n_connected_events": len(connected),
        "epochs_seen": epochs,
        "overlapping_transport_gaps": gaps,
        "progress_n_bookTicker_first_last": (
            [progress[0].get("n_bookTicker"), progress[-1].get("n_bookTicker")]
            if progress
            else None
        ),
        "progress_n_aggTrade_first_last": (
            [progress[0].get("n_aggTrade"), progress[-1].get("n_aggTrade")]
            if progress
            else None
        ),
        "note": (
            "Absence of progress while connected with flat counters is consistent with "
            "no bookTicker batch thresholds being crossed; it is not by itself an outage proof."
        ),
    }


def build_sparse_uncertain_section(
    minutes: Sequence[MinuteAgg],
    *,
    health: Dict[str, Any],
    wall_ms: int,
    book_path: Path,
    trade_path: Optional[Path],
    min_gap_ms: int = 60_000,
) -> Dict[str, Any]:
    """Coverage Plan v0.1.1 §3 — first-class sparse / uncertain interval dossiers."""
    session_profile = _profile_chunk(
        minutes, label="session_wide_context", health=health, continuity_claimed=False
    )
    confirmed_transport = [
        {
            **g,
            "kind": "confirmed_transport_interruption",
            "note": "Recorded disconnect→reconnect — not merely a sparse interval.",
        }
        for g in health.get("gaps") or []
    ]

    intervals: List[Dict[str, Any]] = []
    i = 0
    while i < len(minutes):
        if minutes[i].n_bbo > 0:
            i += 1
            continue
        j = i
        while j < len(minutes) and minutes[j].n_bbo == 0:
            j += 1
        run = minutes[i:j]
        if not run:
            break
        dur_ms = len(run) * 60_000
        if dur_ms < min_gap_ms:
            i = j
            continue

        start_ms = run[0].minute_utc_ms
        end_ms = run[-1].minute_utc_ms + 60_000
        mean_conn = statistics.fmean(m.connected_fraction for m in run)
        transport_overlap = any(m.overlaps_transport_gap for m in run)
        prev = minutes[i - 1] if i > 0 else None
        nxt = minutes[j] if j < len(minutes) else None
        last_bbo_recv = prev.last_recv_ms if prev and prev.last_recv_ms is not None else None
        first_bbo_after = nxt.first_recv_ms if nxt and nxt.first_recv_ms is not None else None
        longest_inter_recv = None
        if last_bbo_recv is not None and first_bbo_after is not None:
            longest_inter_recv = first_bbo_after - last_bbo_recv
        elif last_bbo_recv is not None:
            longest_inter_recv = end_ms - last_bbo_recv

        if transport_overlap and mean_conn < 0.5 and dur_ms < 120_000:
            classification = "transport_interruption_coincident"
            cause_status = "transport_gap_recorded"
        elif mean_conn >= 0.5:
            classification = "uncertain_while_connected"
            cause_status = "cause_unresolved"
        else:
            classification = "low_connectivity_uncertain"
            cause_status = "cause_unresolved"

        sparse_profile = _profile_chunk(
            run, label="sparse_uncertain_interval", health=health, continuity_claimed=False
        )
        # Cross-boundary gap is the material inter-receive gap for zero-BBO runs
        sparse_profile["measurements"]["inter_receive_gaps"] = _metric(
            value={
                "n_intra_window": 0,
                "median_ms": None,
                "mean_ms": None,
                "max_ms": longest_inter_recv,
                "longest_gap_while_connected_ms": longest_inter_recv,
                "longest_gap_start_ist": _ist(last_bbo_recv) if last_bbo_recv else None,
                "longest_gap_end_ist": _ist(first_bbo_after)
                if first_bbo_after
                else _ist(end_ms),
            },
            status="directly_observed" if longest_inter_recv is not None else "unavailable",
            note=(
                "Zero BBO minutes ⇒ no intra-window gaps; the material gap is the "
                "receive-time distance from last pre-interval BBO to first post-interval BBO "
                "(while transport may remain connected)."
            ),
        )
        # Persistence journal facts
        sparse_profile["measurements"]["persistence"]["journal_files"] = _metric(
            value={
                "book_path": str(book_path),
                "trade_path": str(trade_path) if trade_path else None,
                "book_exists": book_path.exists(),
                "trade_exists": bool(trade_path and trade_path.exists()),
                "book_bytes": book_path.stat().st_size if book_path.exists() else None,
                "fsync_policy": "capture-time fsync_every (see Stage 1); offline report does not replay fsync syscalls",
                "persist_errors_in_journals": "unavailable",
            },
            status="directly_observed",
            note="Sparse evidence is absence of bookTicker lines inside the planned window.",
        )

        # Neighbours: matched duration (capped) + fixed 15m + 60m
        matched = min(len(run), 180)  # cap neighbour match at 3h for readability
        neighbours = {
            "context_A_preceding_matched": _neighbor_slice(
                minutes,
                center_start_idx=i,
                center_end_idx=j,
                side="before",
                width_minutes=matched,
                health=health,
                label="Context A — preceding (matched duration, capped)",
            ),
            "context_A_preceding_15m": _neighbor_slice(
                minutes,
                center_start_idx=i,
                center_end_idx=j,
                side="before",
                width_minutes=15,
                health=health,
                label="Context A — preceding 15m",
            ),
            "context_A_preceding_60m": _neighbor_slice(
                minutes,
                center_start_idx=i,
                center_end_idx=j,
                side="before",
                width_minutes=60,
                health=health,
                label="Context A — preceding 60m",
            ),
            "context_B_following_matched": _neighbor_slice(
                minutes,
                center_start_idx=i,
                center_end_idx=j,
                side="after",
                width_minutes=matched,
                health=health,
                label="Context B — following (matched duration, capped)",
            ),
            "context_B_following_15m": _neighbor_slice(
                minutes,
                center_start_idx=i,
                center_end_idx=j,
                side="after",
                width_minutes=15,
                health=health,
                label="Context B — following 15m",
            ),
            "context_B_following_60m": _neighbor_slice(
                minutes,
                center_start_idx=i,
                center_end_idx=j,
                side="after",
                width_minutes=60,
                health=health,
                label="Context B — following 60m",
            ),
            "session_wide": session_profile,
            "continuity_across_boundary": False,
        }

        quote_age = {
            "last_bbo_receive_ist": _ist(last_bbo_recv) if last_bbo_recv else None,
            "last_bbo_mid_at_sparse_onset": {
                "value": prev.last_mid if prev else None,
                "status": "unreliable"
                if prev and prev.last_mid is not None
                else "unavailable",
                "note": (
                    "Prior mid is historical only — not treated as current during the sparse stretch."
                ),
            },
            "age_at_sparse_end_ms": (
                (end_ms - last_bbo_recv) if last_bbo_recv is not None else None
            ),
            "freshness_threshold_established": False,
            "last_quote_assumed_still_valid": False,
        }

        # Independent research findings for THIS interval
        a15 = neighbours["context_A_preceding_15m"]
        b15 = neighbours["context_B_following_15m"]
        a_bbo = ((a15.get("measurements") or {}).get("bbo_activity") or {}).get("events_per_minute", {})
        b_bbo = ((b15.get("measurements") or {}).get("bbo_activity") or {}).get("events_per_minute", {})
        findings = {
            "observed_behavioural_diversity": {
                "status": "present"
                if (
                    (a_bbo.get("value") or 0) > 0
                    or (b_bbo.get("value") or 0) > 0
                    or ((a15.get("measurements") or {}).get("market_behaviour") or {})
                    .get("mid_return_bps", {})
                    .get("status")
                    == "directly_observed"
                )
                else "insufficient_in_neighbours",
                "establishes": (
                    "Measurable differences in price/volatility/liquidity/activity in "
                    "neighbouring Context A/B windows (and/or session-wide valid windows)."
                ),
                "note": "Neighbour diversity does not invent diversity inside the zero-BBO stretch.",
            },
            "observed_zero_bbo_receipt": {
                "status": "present",
                "establishes": (
                    f"No bookTicker records were received during this interval "
                    f"({dur_ms/60000:.1f} min; {100.0 * dur_ms / wall_ms:.1f}% of session wall). "
                    "This is an observation about receipt, not a claim of market inactivity."
                ),
            },
            "observed_sparse_activity": {
                "status": "present_as_receipt_intensity_only",
                "establishes": (
                    f"BBO receipt intensity was zero across the interval "
                    f"({dur_ms/60000:.1f} min). Do not equate with confirmed quiet market "
                    "when observability is unresolved or clock divergence co-locates."
                ),
            },
            "market_inactivity": {
                "status": "not_established",
                "establishes": (
                    "Market inactivity requires corroborating evidence beyond zero BBO "
                    "receipt; not claimed here."
                ),
            },
            "unresolved_observability": {
                "status": "open" if cause_status == "cause_unresolved" else "resolved_transport",
                "establishes": (
                    "Available evidence cannot establish whether missing updates reflect "
                    "market behaviour or unavailable capture infrastructure "
                    "(stream stall, wall-clock step creating unobserved calendar span, "
                    "or host/hypervisor pause). "
                    "aggTrade does not independently prove bookTicker health "
                    "(Coverage Plan corroboration limit)."
                ),
            },
            "coexistence": (
                "These three findings are independent and may coexist; "
                "do not collapse into a single classification."
            ),
        }

        intervals.append(
            {
                "start_utc_ms": start_ms,
                "end_utc_ms": end_ms,
                "start_ist": _ist(start_ms),
                "end_ist": _ist(end_ms),
                "duration_ms": dur_ms,
                "fraction_of_session_wall": (dur_ms / wall_ms) if wall_ms else None,
                "classification": classification,
                "plan_ref": "T2 Coverage Plan v0.1.1 §3 uncertain intervals",
                "dossier": sparse_profile,
                "quote_age": quote_age,
                "neighbour_context": neighbours,
                "interval_research_findings": findings,
                "interpretation": {
                    "observed": (
                        f"Observed zero-BBO receipt for {dur_ms/60000:.1f} min "
                        f"({100.0 * dur_ms / wall_ms:.1f}% of session wall) with unresolved "
                        f"observability; planned window remains in the denominator. "
                        f"Not established as quiet-market behaviour."
                    ),
                    "possible_explanations": [
                        "Relatively unchanged BBO (no native bookTicker updates)",
                        "Low market activity / sparse trading",
                        "Stream-observability issue while socket remained connected",
                        "Wall-clock / REALTIME step creating an unobserved calendar span",
                        "Host/hypervisor pause (HOST_SUSPEND_SUSPECTED hypothesis only)",
                    ],
                    "unresolved_uncertainty": (
                        "Cause not established. Zero-BBO receipt ≠ market inactivity. "
                        "Connected + no BBO ≠ automatic outage. "
                        "Recorded disconnects are confirmed transport interruptions (listed separately). "
                        "No interpolation / no stale-as-current pricing. No bull/bear from update frequency."
                    ),
                    "cause_status": cause_status,
                    "excluded_from_denominator": False,
                    "auto_classified_as_outage": False,
                    "auto_classified_as_dq": False,
                    "interpolated": False,
                    "transport_overlap_flag": transport_overlap,
                    "mean_connected_fraction": mean_conn,
                },
                # Back-compat summary fields used by findings/markdown
                "bbo_activity": {
                    "n_bookTicker": 0,
                    "events_per_minute": 0.0,
                    "longest_inter_receive_gap_ms": longest_inter_recv,
                    "zero_bbo_minute_buckets": len(run),
                },
                "trade_activity_independent": sparse_profile["measurements"]["trade_activity"],
                "transport": {
                    "mean_connected_fraction": mean_conn,
                    "any_transport_gap_overlap": transport_overlap,
                    "health_slice": _health_in_range(health, start_ms, end_ms),
                },
                "neighbouring_periods": {
                    "before_15m": {
                        "n_minutes": a15.get("n_minutes"),
                        "bbo_per_minute": a_bbo.get("value"),
                        "trades_per_minute": (
                            (a15.get("measurements") or {})
                            .get("trade_activity", {})
                            .get("frequency_per_minute", {})
                            .get("value")
                        ),
                        "mid_return_bps": (
                            (a15.get("measurements") or {})
                            .get("market_behaviour", {})
                            .get("mid_return_bps", {})
                            .get("value")
                        ),
                        "mean_spread_bps": (
                            (a15.get("measurements") or {})
                            .get("liquidity", {})
                            .get("mean_spread_bps", {})
                            .get("value")
                        ),
                    },
                    "after_15m": {
                        "n_minutes": b15.get("n_minutes"),
                        "bbo_per_minute": b_bbo.get("value"),
                        "trades_per_minute": (
                            (b15.get("measurements") or {})
                            .get("trade_activity", {})
                            .get("frequency_per_minute", {})
                            .get("value")
                        ),
                        "mid_return_bps": (
                            (b15.get("measurements") or {})
                            .get("market_behaviour", {})
                            .get("mid_return_bps", {})
                            .get("value")
                        ),
                        "mean_spread_bps": (
                            (b15.get("measurements") or {})
                            .get("liquidity", {})
                            .get("mean_spread_bps", {})
                            .get("value")
                        ),
                    },
                },
            }
        )
        i = j

    intervals.sort(key=lambda x: -x["duration_ms"])
    zero_minutes = sum(1 for m in minutes if m.n_bbo == 0)
    sparse_ms = sum(x["duration_ms"] for x in intervals)
    material = [
        {
            "start_ist": x["start_ist"],
            "end_ist": x["end_ist"],
            "duration_min": x["duration_ms"] / 60_000.0,
            "pct_of_session": 100.0 * (x.get("fraction_of_session_wall") or 0),
        }
        for x in intervals
        if (x.get("fraction_of_session_wall") or 0) >= 0.05
    ]

    return {
        "plan_section": "Coverage Plan v0.1.1 §3 — Uncertain intervals / zero-event buckets",
        "rules": {
            "remain_in_denominator": True,
            "auto_outage": False,
            "auto_dq": False,
            "no_interpolation": True,
            "no_stale_as_current": True,
            "freshness_threshold_established": False,
            "session_average_rate_must_not_hide_sparse": True,
            "connected_without_bbo_not_auto_outage": True,
            "recorded_disconnect_is_confirmed_transport_interruption": True,
            "no_regime_from_update_frequency": True,
        },
        "confirmed_transport_interruptions": confirmed_transport,
        "session_wide_context": session_profile,
        "session_activity_distribution": {
            "n_planned_minutes": len(minutes),
            "n_minutes_with_bbo": sum(1 for m in minutes if m.n_bbo > 0),
            "n_zero_bbo_minutes": zero_minutes,
            "zero_bbo_fraction_of_planned": (zero_minutes / len(minutes)) if minutes else None,
            "sparse_uncertain_duration_ms": sparse_ms,
            "sparse_uncertain_fraction_of_wall": (sparse_ms / wall_ms) if wall_ms else None,
            "note": (
                "Full-session event rate averages hide this distribution; "
                "report both the session totals and these sparse stretches. "
                "Zero-BBO percentages are provisional UTC-calendar measurements while "
                "CLOCK_DIVERGENCE is unresolved — not verified elapsed-time fractions."
            ),
            "duration_basis": "utc_calendar_stamped_NOT_verified_elapsed",
        },
        "material_sparse_stretches": material,
        "intervals": intervals,
    }


def research_outcome_triad(report: Dict[str, Any]) -> Dict[str, Any]:
    """Three distinct outcomes — do not collapse into a single completeness claim."""
    sparse = report.get("sparse_and_uncertain") or {}
    intervals = sparse.get("intervals") or []
    top = intervals[0] if intervals else None
    d5 = report.get("diversity_by_resolution", {}).get("5m", {})
    dist = d5.get("distributions", {})
    return {
        "observed_behavioural_diversity": {
            "status": "present" if dist.get("mean_child_event_return_std", {}).get("n", 0) else "insufficient",
            "summary": (
                "Different market conditions were measured on valid analytical windows "
                "(see multi-scale / 5m measured bands). Not a regime taxonomy."
            ),
            "evidence_pointer": "diversity_by_resolution.5m",
        },
        "observed_zero_bbo_receipt": {
            "status": "present" if top else "absent",
            "summary": (
                (
                    f"No bookTicker records received for {top['duration_ms']/60000:.1f} min "
                    f"({100.0 * (top.get('fraction_of_session_wall') or 0):.1f}% of wall) "
                    f"{top['start_ist']} → {top['end_ist']} — receipt observation only; "
                    f"not established as market inactivity."
                )
                if top
                else "No multi-minute zero-BBO stretch exceeding the reporting threshold."
            ),
            "evidence_pointer": "sparse_and_uncertain.intervals",
        },
        "observed_sparse_activity": {
            "status": "present_as_receipt_intensity_only" if top else "absent",
            "summary": (
                (
                    f"Zero BBO receipt intensity over {top['duration_ms']/60000:.1f} min "
                    f"{top['start_ist']} → {top['end_ist']}. "
                    f"Do not interpret as confirmed quiet market under unresolved observability."
                )
                if top
                else "No multi-minute zero-BBO stretch exceeding the reporting threshold."
            ),
            "evidence_pointer": "sparse_and_uncertain.intervals",
        },
        "market_inactivity": {
            "status": "not_established",
            "summary": "Zero-BBO receipt alone does not establish market inactivity.",
            "evidence_pointer": "sparse_and_uncertain.intervals[].interval_research_findings",
        },
        "unresolved_observability": {
            "status": "open" if top and top.get("interpretation", {}).get("cause_status") == "cause_unresolved" else "n/a",
            "summary": (
                "Cannot establish whether missing updates reflect market behaviour or "
                "unavailable capture infrastructure (stream stall, wall-clock step, or "
                "host/hypervisor pause). Journal 'connected' spans are not confirmed "
                "connectivity under CLOCK_DIVERGENCE. aggTrade does not prove bookTicker health."
                if top
                else "No open sparse-cause investigation."
            ),
            "evidence_pointer": "sparse_and_uncertain.intervals[].interpretation",
        },
        "goal": (
            "Reveal where evidence is strong, where receipt is absent, and where we still do not "
            "know enough — not to make the coverage report look complete, and not to confuse "
            "missing observations with observations of a quiet market."
        ),
    }


def coverage_findings(report: Dict[str, Any]) -> List[str]:
    findings: List[str] = []
    health = report["capture_health"]
    v = report["volume"]
    findings.append(
        f"Immutable journal counts: {v.get('n_bookTicker_immutable_journal', v['n_bookTicker']):,} bookTicker and "
        f"{v.get('n_aggTrade_immutable_journal', v['n_aggTrade']):,} aggTrade; "
        f"analysis-window {v.get('n_bookTicker_in_analysis_window', v['n_bookTicker']):,} / "
        f"{v.get('n_aggTrade_in_analysis_window', v['n_aggTrade']):,}. "
        f"UTC-stamped observation window {v['wall_ms']/60000:.1f} min "
        f"(calendar denominator — not verified elapsed under CLOCK_DIVERGENCE)."
    )
    if v.get("monotonic_elapsed_ms") is not None:
        findings.append(
            f"Clocks: UTC elapsed {v.get('utc_elapsed_ms')} ms · "
            f"monotonic elapsed {v.get('monotonic_elapsed_ms')} ms · "
            f"UTC−mono {v.get('utc_minus_monotonic_ms')} ms "
            f"(runtime diagnostic only — not connected time)."
        )
    cd = v.get("clock_divergence")
    if cd:
        findings.append(
            f"Clock interpretation: label={cd.get('label')} · "
            f"host_suspend_hypothesis={cd.get('host_suspend_hypothesis', 'HOST_SUSPEND_SUSPECTED')} "
            f"(established={cd.get('host_suspend_established', False)}) — "
            f"not auto host-suspend, not auto-outage, not auto-DQ; "
            f"divergent calendar spans remain uncertain/unobserved coverage. "
            f"Do not infer suspend from UTC−mono alone; check BOOTTIME−MONOTONIC on same boot."
        )
    cte = v.get("connected_time_estimate") or {}
    findings.append(
        f"Connected-time estimate status={cte.get('status')}: "
        f"health UTC segments {cte.get('health_journal_utc_segment_ms')} ms "
        f"are not confirmed continuous WebSocket connectivity under clock divergence."
    )
    findings.append(
        f"Transport: {health.get('n_disconnect_or_error', health.get('n_disconnect'))} "
        f"disconnect_or_error; epochs {health['epochs']}; "
        f"gaps remain visible and do not fabricate continuity."
    )
    sparse = report.get("sparse_and_uncertain") or {}
    dist = sparse.get("session_activity_distribution") or {}
    if dist:
        findings.append(
            f"Activity distribution: {dist.get('n_minutes_with_bbo')} minutes with BBO / "
            f"{dist.get('n_zero_bbo_minutes')} zero-BBO of {dist.get('n_planned_minutes')} "
            f"planned (zero fraction "
            f"{100.0 * (dist.get('zero_bbo_fraction_of_planned') or 0):.1f}%). "
            f"Sparse stretches remain in the denominator; session-average rate must not hide them."
        )
    intervals = sparse.get("intervals") or []
    if intervals:
        top = intervals[0]
        findings.append(
            f"Longest sparse/uncertain stretch: {top['duration_ms']/60000:.1f} min "
            f"({100.0 * (top.get('fraction_of_session_wall') or 0):.1f}% of wall) "
            f"{top['start_ist']} → {top['end_ist']} · class={top['classification']} · "
            f"cause unresolved — not auto-outage / not auto-DQ / not interpolated."
        )
        before = top.get("neighbouring_periods", {}).get("before_15m", {})
        after = top.get("neighbouring_periods", {}).get("after_15m", {})
        if before.get("n_minutes") and after.get("n_minutes"):
            findings.append(
                f"Neighbour contrast (15m): before BBO/min≈{before.get('bbo_per_minute'):.0f}, "
                f"trades/min≈{before.get('trades_per_minute'):.1f}; "
                f"after BBO/min≈{after.get('bbo_per_minute'):.0f}, "
                f"trades/min≈{after.get('trades_per_minute'):.1f}."
            )
    triad = report.get("research_outcomes") or {}
    if triad:
        findings.append(
            "Research outcomes kept separate: "
            f"behavioural diversity={triad.get('observed_behavioural_diversity', {}).get('status')}; "
            f"zero-BBO receipt={triad.get('observed_zero_bbo_receipt', {}).get('status')}; "
            f"sparse receipt intensity={triad.get('observed_sparse_activity', {}).get('status')}; "
            f"market inactivity={triad.get('market_inactivity', {}).get('status')}; "
            f"unresolved observability={triad.get('unresolved_observability', {}).get('status')}."
        )
    d5 = report["diversity_by_resolution"].get("5m", {})
    ddist = d5.get("distributions", {})
    if ddist.get("mean_child_event_return_std", {}).get("n", 0):
        rv = ddist["mean_child_event_return_std"]
        findings.append(
            f"5m event_return_std (child mean; NOT conventional RV) on complete windows "
            f"spanned {rv['min']:.2e} … {rv['max']:.2e} "
            f"(p50 {rv['p50']:.2e}) — measured spread, not a regime label."
        )
    if ddist.get("mean_spread_bps_event_weighted", {}).get("n", 0):
        sp = ddist["mean_spread_bps_event_weighted"]
        findings.append(
            f"5m mean spread_bps spanned {sp['min']:.4f} … {sp['max']:.4f} (p50 {sp['p50']:.4f})."
        )
    temp = d5.get("temporal", {})
    if temp.get("direction"):
        findings.append(
            f"5m direction runs: {temp['direction']['n_runs']} runs, "
            f"{temp['direction']['n_transitions']} transitions "
            f"(state counts {temp['direction']['state_counts']})."
        )
    q = report["evidence_quality"]
    findings.append(
        f"Evidence quality @1m: {q['n_valid_minutes']} valid, "
        f"{q['n_zero_bbo_minutes']} zero-BBO, "
        f"{q['n_gap_qualified_minutes']} gap-qualified, "
        f"{q['n_low_connected_minutes']} low-connected "
        f"(of {q['n_planned_minutes']} planned minutes)."
    )
    if d5.get("combo_top"):
        topc = d5["combo_top"][0]
        findings.append(
            f"Most common 5m measured combo: vol={topc['vol']}, spread={topc['spread']}, "
            f"activity={topc['activity']}, direction={topc['direction']} (n={topc['n']})."
        )
    findings.append(
        "Freeze remains PENDING. This report does not authorize labels, models, or opportunity scoring."
    )
    return findings


def build_report(
    *,
    out_dir: Path,
    session_id: str,
    symbol: str = "btcusdt",
    endpoint_utc_ms: Optional[int] = None,
    endpoint_mono_ns: Optional[int] = None,
    endpoint_kind: Optional[str] = None,
    book_max_bytes: Optional[int] = None,
    trade_max_bytes: Optional[int] = None,
    health_max_bytes: Optional[int] = None,
    snapshot_manifest: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    book = out_dir / f"{symbol}_bookTicker_{session_id}.jsonl"
    trade = out_dir / f"{symbol}_aggTrade_{session_id}.jsonl"
    health_path = out_dir / f"{symbol}_capture_health_{session_id}.jsonl"
    if not book.exists() or not health_path.exists():
        raise FileNotFoundError(f"missing journals for {session_id} under {out_dir}")

    # Optional health prefix (atomic snapshot)
    health_src = health_path
    tmp_health = None
    if health_max_bytes is not None:
        import tempfile

        tmp_health = tempfile.NamedTemporaryFile(prefix="pip001_health_", suffix=".jsonl", delete=False)
        tmp_health.close()
        with health_path.open("rb") as fi, open(tmp_health.name, "wb") as fo:
            fo.write(fi.read(health_max_bytes))
        health_src = Path(tmp_health.name)

    try:
        health = load_health(
            health_src,
            endpoint_utc_ms=endpoint_utc_ms,
            endpoint_mono_ns=endpoint_mono_ns,
            endpoint_kind=endpoint_kind,
        )
    finally:
        if tmp_health is not None:
            Path(tmp_health.name).unlink(missing_ok=True)

    # Immutable full-journal counts (never silent truncation / progress counters)
    immutable_n_bt = _count_jsonl_lines(book)
    immutable_n_tr = _count_jsonl_lines(trade) if trade.exists() else 0
    last_bbo = _last_jsonl_record(book)
    last_trade = _last_jsonl_record(trade) if trade.exists() else None
    last_bbo_utc = int(last_bbo["receive_utc_ms"]) if last_bbo else None
    last_trade_utc = int(last_trade["receive_utc_ms"]) if last_trade else None
    last_bbo_mono = int(last_bbo["mono_ns"]) if last_bbo and last_bbo.get("mono_ns") is not None else None
    last_health_utc = None
    last_health_mono = None
    if health.get("last_progress"):
        last_health_utc = int(health["last_progress"]["receive_utc_ms"])
        last_health_mono = int(health["last_progress"].get("mono_ns") or 0) or None
    sigint_ev = _detect_sigint_evidence(out_dir)

    endpoint_reconciliation = {
        "session_stop_present": health.get("session_stop") is not None,
        "explicit_endpoint_provided": endpoint_utc_ms is not None,
        "last_health_progress_utc_ms": last_health_utc,
        "last_health_progress_ist": _ist(last_health_utc) if last_health_utc else None,
        "last_bookTicker_utc_ms": last_bbo_utc,
        "last_bookTicker_ist": _ist(last_bbo_utc) if last_bbo_utc else None,
        "last_aggTrade_utc_ms": last_trade_utc,
        "last_aggTrade_ist": _ist(last_trade_utc) if last_trade_utc else None,
        "sigint_or_process_exit_evidence": sigint_ev,
        "note": (
            "Last health progress is not automatically the session endpoint. "
            "Absent session_stop, precise process-exit wall time may be uncertain."
        ),
    }

    # If no session_stop and no explicit snapshot cutoff: do NOT end at last health.
    # Prefer last market receive as analysis upper bound; mark endpoint uncertain.
    if (
        health.get("session_stop") is None
        and endpoint_utc_ms is None
        and health.get("endpoint", {}).get("kind") == "uncertain_no_session_stop"
    ):
        market_candidates = [x for x in (last_bbo_utc, last_trade_utc) if x is not None]
        if market_candidates:
            market_end = max(market_candidates)
            market_mono = last_bbo_mono if last_bbo_utc == market_end else (
                int(last_trade["mono_ns"]) if last_trade and last_trade_utc == market_end and last_trade.get("mono_ns") is not None else None
            )
            # Always reload from the full health journal (small); last health ≠ endpoint.
            health = load_health(
                health_path,
                endpoint_utc_ms=market_end,
                endpoint_mono_ns=market_mono,
                endpoint_kind="uncertain_absent_session_stop_last_market_event",
            )
            endpoint_reconciliation["analysis_endpoint_rule"] = (
                "last_market_event_receive_utc (not last health); precise process-exit uncertain"
            )
            endpoint_reconciliation["analysis_endpoint_utc_ms"] = market_end
            endpoint_reconciliation["analysis_endpoint_ist"] = _ist(market_end)
            endpoint_reconciliation["precise_process_exit_status"] = "uncertain"

    minutes_map = stream_minutes(
        book_path=book,
        trade_path=trade if trade.exists() else None,
        health=health,
        book_max_bytes=book_max_bytes,
        trade_max_bytes=trade_max_bytes,
    )

    # Observation end from resolved endpoint (session_stop, snapshot, or uncertain last market)
    end_ms = int(health["endpoint"]["utc_ms"])
    start_ms = health["session_start_utc_ms"]
    minutes = _fill_planned_minutes(minutes_map, start_ms, end_ms, health)

    # Coverage denominator: calendar UTC session_start → resolved endpoint.
    # Under CLOCK_DIVERGENCE these are UTC-stamped calendar durations — NOT verified elapsed.
    calendar_wall_ms = int(health.get("wall_calendar_utc_ms") or (end_ms - start_ms))
    wall_ms = calendar_wall_ms
    health_segment_utc_ms = int(round(health.get("connected_utc_ms") or 0.0))
    monotonic_runtime_ms = (
        int(round(health["observation_mono_ms"]))
        if health.get("observation_mono_ms") is not None
        else None
    )
    monotonic_segment_ms = int(round(health.get("connected_mono_ms") or 0.0))
    cd0 = health.get("clock_divergence")
    connected_estimate = {
        "health_journal_utc_segment_ms": health_segment_utc_ms,
        "monotonic_runtime_ms": monotonic_runtime_ms,
        "monotonic_health_segment_ms": monotonic_segment_ms,
        "confirmed_connected_ms": None,
        "status": "uncertain_under_clock_divergence" if cd0 else "health_segments_only",
        "journal_reported_connection_vs_verified": (
            "low_connected / connected_fraction come from health-journal segments only — "
            "not independently verified WebSocket connectivity."
        ),
        "note": (
            "Journal-derived connected segments are preserved as a separate measurement "
            "only — NOT proof of actual network/WebSocket connectivity under "
            "CLOCK_DIVERGENCE (a process may resume after host pause or wall-clock step "
            "without having maintained the socket throughout the stamped UTC span). "
            "Monotonic elapsed is not actual connected time. "
            "When clock divergence is present, confirmed_connected_ms remains null."
        ),
    }
    connected_ms = health_segment_utc_ms
    connected_mono_ms = monotonic_segment_ms
    observation_mono_ms = monotonic_runtime_ms
    # Analysis-window event counts (may be subset under byte-cap snapshots)
    n_bt = sum(m.n_bbo for m in minutes)
    n_tr = sum(m.n_trades for m in minutes)

    by_res = {sec: rollup_nonoverlapping(minutes, sec) for sec in RESOLUTIONS_SEC}
    diversity = {RESOLUTION_LABEL[sec]: analyze_diversity(wins) for sec, wins in by_res.items() if sec >= 300}

    # Overlapping diagnostic counters (legacy; may not sum to planned)
    n_valid = sum(
        1
        for m in minutes
        if m.n_bbo > 0 and not m.overlaps_transport_gap and m.connected_fraction >= 0.99
    )
    n_zero = sum(1 for m in minutes if m.n_bbo == 0)
    n_gap = sum(1 for m in minutes if m.overlaps_transport_gap)
    n_low = sum(1 for m in minutes if m.connected_fraction < 0.99)

    # Mutually exclusive 1m partition (sums to planned minutes)
    exclusive = Counter()
    for m in minutes:
        if m.overlaps_transport_gap:
            exclusive["transport_gap_overlap"] += 1
        elif m.connected_fraction < 0.99:
            exclusive["low_connected_no_gap"] += 1
        elif m.n_bbo == 0:
            exclusive["zero_bbo_receipt"] += 1
        else:
            exclusive["valid_bbo"] += 1
    exclusive_sum = sum(exclusive.values())

    # Market behaviour series at 5m (compact)
    series_5m = [w.as_dict() for w in by_res[300]]
    sparse_section = build_sparse_uncertain_section(
        minutes,
        health=health,
        wall_ms=wall_ms,
        book_path=book,
        trade_path=trade if trade.exists() else None,
    )
    # Reconcile zero-BBO minutes inside vs outside named material stretches
    material = sparse_section.get("material_sparse_stretches") or []
    material_ranges: List[Tuple[int, int]] = []
    for stretch in material:
        for iv in sparse_section.get("intervals") or []:
            if iv.get("start_ist") == stretch.get("start_ist") and iv.get("end_ist") == stretch.get(
                "end_ist"
            ):
                material_ranges.append((int(iv["start_utc_ms"]), int(iv["end_utc_ms"])))
                break
    n_zero_in_material = 0
    residual_zero: List[Dict[str, Any]] = []
    for m in minutes:
        if m.n_bbo != 0:
            continue
        in_material = any(a <= m.minute_utc_ms < b for a, b in material_ranges)
        if in_material:
            n_zero_in_material += 1
        else:
            residual_zero.append(
                {
                    "minute_ist": _ist(m.minute_utc_ms),
                    "minute_utc_ms": m.minute_utc_ms,
                    "n_trades": m.n_trades,
                    "connected_fraction": m.connected_fraction,
                    "overlaps_transport_gap": m.overlaps_transport_gap,
                }
            )
    residual_runs: List[Dict[str, Any]] = []
    if residual_zero:
        rs = residual_zero[0]["minute_utc_ms"]
        prev = rs
        n = 1
        trades = residual_zero[0]["n_trades"]
        for row in residual_zero[1:]:
            if row["minute_utc_ms"] == prev + 60_000:
                prev = row["minute_utc_ms"]
                n += 1
                trades += row["n_trades"]
            else:
                residual_runs.append(
                    {
                        "start_ist": _ist(rs),
                        "end_ist": _ist(prev + 60_000),
                        "n_zero_bbo_minutes": n,
                        "n_trades_in_run": trades,
                    }
                )
                rs = prev = row["minute_utc_ms"]
                n = 1
                trades = row["n_trades"]
        residual_runs.append(
            {
                "start_ist": _ist(rs),
                "end_ist": _ist(prev + 60_000),
                "n_zero_bbo_minutes": n,
                "n_trades_in_run": trades,
            }
        )
    sparse_section["zero_bbo_reconciliation"] = {
        "n_zero_bbo_minutes_total": n_zero,
        "n_zero_bbo_in_material_stretches": n_zero_in_material,
        "n_zero_bbo_outside_material_stretches": n_zero - n_zero_in_material,
        "material_stretch_minute_sum": sum(int(s.get("duration_min") or 0) for s in material),
        "residual_runs": residual_runs,
        "note": (
            "Material stretches are named ≥5% wall zero-BBO runs. Residual zero-BBO "
            "minutes outside those stretches are listed as contiguous residual runs."
        ),
    }
    # Back-compat alias for earlier findings pointers
    uncertain = sparse_section.get("intervals") or []

    report: Dict[str, Any] = {
        "kind": "PIP001_STAGE2_T2_COVERAGE_BEHAVIOR_REPORT",
        "plan_ref": "CHRONOSENTIMENT_PIP001_STAGE2_T2_COVERAGE_PLAN_v0.1.1",
        "rules_ref": ".cursor/rules/chronosentiment-core.mdc",
        "session_id": session_id,
        "symbol": symbol.upper(),
        "generated_ist": datetime.now(tz=IST).strftime("%Y-%m-%d %H:%M:%S"),
        "boundaries": {
            "stage1_capture_unchanged": True,
            "labels_models_opportunity_blocked": True,
            "freeze_status": "PENDING",
            "no_regime_taxonomy": True,
            "no_diversity_score": True,
            "overlapping_windows_not_independent_samples": True,
            "exchange_event_ts_fabricated": False,
            "sparse_remain_in_denominator": True,
            "sparse_not_auto_outage_or_dq": True,
            "no_bbo_interpolation": True,
        },
        "capture_health": {
            "session_start_ist": health["session_start_ist"],
            "session_end_ist": health["endpoint"]["ist"],
            "endpoint": health["endpoint"],
            "epochs": health["epochs"],
            "n_disconnect_or_error": health.get("n_disconnect_or_error", health["n_disconnect"]),
            "n_forced_reconnect_requested": health.get("n_forced_reconnect_requested", 0),
            "n_connected": health.get("n_connected"),
            "n_connection_epochs": health.get("n_connection_epochs", len(health["epochs"])),
            "n_disconnect": health["n_disconnect"],
            "gaps": health["gaps"],
            "url": health.get("url"),
        },
        "snapshot": snapshot_manifest,
        "volume": {
            "n_bookTicker_immutable_journal": immutable_n_bt,
            "n_aggTrade_immutable_journal": immutable_n_tr,
            "n_bookTicker_in_analysis_window": n_bt,
            "n_aggTrade_in_analysis_window": n_tr,
            # Primary published counts = immutable journal line counts
            "n_bookTicker": immutable_n_bt,
            "n_aggTrade": immutable_n_tr,
            "count_reconciliation": {
                "immutable_minus_analysis_bookTicker": immutable_n_bt - n_bt,
                "immutable_minus_analysis_aggTrade": immutable_n_tr - n_tr,
                "note": (
                    "Immutable counts are full JSONL line counts. Analysis-window counts "
                    "follow the resolved observation endpoint / optional byte-cap snapshot. "
                    "Do not silently replace immutable closeout counts with progress counters."
                ),
            },
            "wall_ms": wall_ms,
            "wall_ms_basis": "utc_calendar_stamped_session_start_to_endpoint_NOT_verified_elapsed",
            "utc_elapsed_ms": calendar_wall_ms,
            "utc_elapsed_qualification": (
                "UTC-stamped calendar duration — not independently verified physical elapsed "
                "time while CLOCK_DIVERGENCE is unresolved."
            ),
            "monotonic_elapsed_ms": observation_mono_ms,
            "utc_minus_monotonic_ms": (
                (calendar_wall_ms - observation_mono_ms)
                if observation_mono_ms is not None
                else None
            ),
            "calendar_wall_utc_ms": calendar_wall_ms,
            "observation_mono_ms": observation_mono_ms,
            "connected_ms": connected_ms,
            "connected_ms_basis": "health_journal_utc_segments_NOT_confirmed_connected",
            "connected_mono_ms": connected_mono_ms,
            "connected_over_wall": (connected_ms / wall_ms) if wall_ms else None,
            "connected_time_estimate": connected_estimate,
            "clock_divergence": health.get("clock_divergence"),
            "endpoint_reconciliation": endpoint_reconciliation,
            "note": (
                "Event volume ≠ coverage sufficiency. Coverage denominator = UTC calendar "
                "session_start → resolved endpoint (stamped, not verified elapsed under "
                "CLOCK_DIVERGENCE). Monotonic elapsed is diagnostic only. "
                "HOST_SUSPEND_SUSPECTED is hypothesis only. "
                "Session-wide average rate is not diversity."
            ),
        },
        "evidence_quality": {
            "n_planned_minutes": len(minutes),
            "n_valid_minutes": n_valid,
            "n_zero_bbo_minutes": n_zero,
            "n_gap_qualified_minutes": n_gap,
            "n_low_connected_minutes": n_low,
            "overlapping_counter_note": (
                "n_valid / n_zero_bbo / n_gap_qualified / n_low_connected are overlapping "
                "diagnostics and must not be summed to planned minutes."
            ),
            "exclusive_1m_partition": {
                "valid_bbo": exclusive["valid_bbo"],
                "zero_bbo_receipt": exclusive["zero_bbo_receipt"],
                "transport_gap_overlap": exclusive["transport_gap_overlap"],
                "low_connected_no_gap": exclusive["low_connected_no_gap"],
                "sum": exclusive_sum,
                "equals_planned": exclusive_sum == len(minutes),
                "rule": (
                    "Priority: transport_gap_overlap > low_connected_no_gap > "
                    "zero_bbo_receipt > valid_bbo. Mutually exclusive; sums to planned."
                ),
                "low_connected_means": (
                    "Journal-reported connection_fraction < 0.99 from health segments — "
                    "NOT independently verified WebSocket connectivity."
                ),
                "planned_minutes_basis": (
                    "UTC-derived reporting buckets from session_start → resolved endpoint; "
                    "not independently verified elapsed observation minutes while "
                    "CLOCK_DIVERGENCE is unresolved."
                ),
            },
            "duration_basis": "utc_calendar_stamped_NOT_verified_elapsed",
            "valid_window_counts_nonoverlapping": {
                RESOLUTION_LABEL[sec]: {
                    "n_windows": len(wins),
                    "n_valid": sum(1 for w in wins if w.quality == "valid"),
                    "n_qualified_gap": sum(1 for w in wins if w.quality == "qualified_gap"),
                    "n_sparse": sum(1 for w in wins if w.quality == "sparse"),
                    "n_partial_trailing": sum(1 for w in wins if w.quality == "partial_trailing"),
                    "quality_sum_equals_n_windows": len(wins)
                    == sum(
                        1
                        for w in wins
                        if w.quality
                        in ("valid", "qualified_gap", "sparse", "partial_trailing", "disconnected")
                    ),
                }
                for sec, wins in by_res.items()
            },
            "bbo_vs_trade": {
                "minutes_with_bbo": sum(1 for m in minutes if m.n_bbo > 0),
                "minutes_with_trades": sum(1 for m in minutes if m.n_trades > 0),
                "minutes_bbo_without_trades": sum(
                    1 for m in minutes if m.n_bbo > 0 and m.n_trades == 0
                ),
                "minutes_trades_without_bbo": sum(
                    1 for m in minutes if m.n_trades > 0 and m.n_bbo == 0
                ),
            },
        },
        "multi_scale": {
            label: {
                "n_windows": len(by_res[sec]),
                "summary": {
                    "mid_return_bps": _dist_summary(
                        [
                            w.mid_return * 10_000
                            for w in by_res[sec]
                            if w.mid_return is not None and w.quality == "valid"
                        ]
                    ),
                    "price_range_bps": _dist_summary(
                        [
                            w.price_range_bps
                            for w in by_res[sec]
                            if w.price_range_bps is not None and w.quality == "valid"
                        ]
                    ),
                    "mean_child_event_return_std": _dist_summary(
                        [
                            w.mean_child_event_return_std
                            for w in by_res[sec]
                            if w.mean_child_event_return_std is not None and w.quality == "valid"
                        ]
                    ),
                    "mean_spread_bps_event_weighted": _dist_summary(
                        [
                            w.mean_spread_bps_event_weighted
                            for w in by_res[sec]
                            if w.mean_spread_bps_event_weighted is not None and w.quality == "valid"
                        ]
                    ),
                    "mean_spread_bps_time_weighted": _dist_summary(
                        [
                            w.mean_spread_bps_time_weighted
                            for w in by_res[sec]
                            if w.mean_spread_bps_time_weighted is not None and w.quality == "valid"
                        ]
                    ),
                    # back-compat alias → event-weighted
                    "mean_spread_bps": _dist_summary(
                        [
                            w.mean_spread_bps_event_weighted
                            for w in by_res[sec]
                            if w.mean_spread_bps_event_weighted is not None and w.quality == "valid"
                        ]
                    ),
                    "n_trades": _dist_summary(
                        [float(w.n_trades) for w in by_res[sec] if w.quality == "valid"]
                    ),
                },
            }
            for sec, label in RESOLUTION_LABEL.items()
        },
        "series_5m": series_5m,
        "diversity_by_resolution": diversity,
        "nested_60m_vs_5m": nested_stability(minutes),
        "sparse_and_uncertain": sparse_section,
        "uncertain_intervals": uncertain,  # alias of sparse_and_uncertain.intervals
        "answers": {},  # filled below
    }
    report["research_outcomes"] = research_outcome_triad(report)

    # Direct Q&A section
    report["answers"] = {
        "how_much_market_data": report["volume"],
        "what_price_behaviour": report["multi_scale"]["5m"]["summary"],
        "what_liquidity_conditions": {
            "spread_bps_5m_event_weighted": report["multi_scale"]["5m"]["summary"].get(
                "mean_spread_bps_event_weighted",
                report["multi_scale"]["5m"]["summary"].get("mean_spread_bps"),
            ),
            "qty_imbalance_5m": _dist_summary(
                [
                    w.mean_qty_imbalance
                    for w in by_res[300]
                    if w.mean_qty_imbalance is not None and w.quality == "valid"
                ]
            ),
        },
        "how_varied_trading_activity": {
            "n_trades_5m": report["multi_scale"]["5m"]["summary"]["n_trades"],
            "trade_imbalance_5m": _dist_summary(
                [
                    w.trade_imbalance
                    for w in by_res[300]
                    if w.trade_imbalance is not None and w.quality == "valid"
                ]
            ),
            "bbo_vs_trade_minutes": report["evidence_quality"]["bbo_vs_trade"],
        },
        "distinct_behavioural_periods": {
            "5m": diversity.get("5m", {}).get("temporal"),
            "note": "Descriptive band runs from session tertiles — not formal regimes.",
        },
        "how_quickly_conditions_change": {
            "5m_transitions": {
                k: diversity.get("5m", {}).get("temporal", {}).get(k, {}).get("n_transitions")
                for k in ("vol_band", "spread_band", "activity_band", "direction")
            },
            "nested_hour_examples": report["nested_60m_vs_5m"]["hours"][:3],
        },
        "what_not_observed_reliably": {
            "evidence_quality": report["evidence_quality"],
            "sparse_and_uncertain": {
                "distribution": sparse_section.get("session_activity_distribution"),
                "material": sparse_section.get("material_sparse_stretches"),
                "top_intervals": uncertain[:5],
            },
            "research_outcomes": report["research_outcomes"],
        },
        "what_remains_underrepresented": diversity.get("5m", {}).get("combo_top", [])[-5:],
    }
    report["coverage_findings"] = coverage_findings(report)
    return report


def render_markdown(report: Dict[str, Any]) -> str:
    lines: List[str] = []
    sid = report["session_id"]
    lines.append(f"# PIP-001 Stage 2 — T2 coverage behaviour report (`{sid[:8]}`)")
    lines.append("")
    lines.append(f"**Generated:** {report['generated_ist']} Asia/Calcutta  ")
    lines.append(f"**Plan:** {report['plan_ref']} (retained — no new standalone spec)  ")
    lines.append(f"**Rules:** `{report['rules_ref']}`  ")
    lines.append(
        "**Boundaries:** offline descriptive only · Freeze **PENDING** · "
        "no labels/models/opportunity scoring · no bull/bear/sideways · no diversity score"
    )
    lines.append("")
    lines.append("## Capture health & volume")
    v = report["volume"]
    h = report["capture_health"]
    lines.append("")
    lines.append("| Metric | Value |")
    lines.append("| --- | --- |")
    ep = h.get("endpoint") or {}
    lines.append(f"| Session | `{sid}` |")
    lines.append(f"| Window (IST) | {h['session_start_ist']} → {h['session_end_ist']} |")
    lines.append(
        f"| Endpoint | `{ep.get('kind')}` · status={ep.get('status')} "
        f"(not last-BBO; trailing sparse retained) |"
    )
    lines.append(f"| bookTicker / aggTrade | {v['n_bookTicker']:,} / {v['n_aggTrade']:,} |")
    lines.append(
        f"| UTC elapsed (coverage denominator) | {v.get('utc_elapsed_ms', v['wall_ms']):,} ms |"
    )
    lines.append(
        f"| Monotonic elapsed (runtime diagnostic) | {v.get('monotonic_elapsed_ms')} ms |"
    )
    lines.append(
        f"| UTC − monotonic (divergence) | {v.get('utc_minus_monotonic_ms')} ms |"
    )
    cte = v.get("connected_time_estimate") or {}
    lines.append(
        f"| Connected-time estimate | status=`{cte.get('status')}` · "
        f"health UTC segments={cte.get('health_journal_utc_segment_ms')} ms · "
        f"confirmed_connected_ms={cte.get('confirmed_connected_ms')} — {cte.get('note')} |"
    )
    if v.get("clock_divergence"):
        cd = v["clock_divergence"]
        lines.append(
            f"| Clock interpretation | **{cd.get('status')}** / `{cd.get('label')}` · "
            f"auto_suspend={cd.get('auto_classified_as_host_suspend')} · "
            f"auto_outage={cd.get('auto_classified_as_outage')} · "
            f"auto_dq={cd.get('auto_classified_as_dq')} — {cd.get('note')} |"
        )
    lines.append(
        f"| Epochs / connected / disconnect_or_error / forced_reconnect | "
        f"{h['epochs']} / {h.get('n_connected')} / "
        f"{h.get('n_disconnect_or_error', h.get('n_disconnect'))} / "
        f"{h.get('n_forced_reconnect_requested', 0)} |"
    )
    lines.append("")
    if h["gaps"]:
        lines.append("### Transport gaps (visible)")
        lines.append("")
        lines.append("| Disconnect (IST) | Reconnect (IST) | Gap UTC ms | Gap mono ms | Epochs |")
        lines.append("| --- | --- | ---: | ---: | --- |")
        for g in h["gaps"]:
            lines.append(
                f"| {g['disconnect_ist']} | {g['reconnect_ist']} | "
                f"{g.get('gap_utc_ms', g.get('gap_ms'))} | {g.get('gap_mono_ms')} | "
                f"{g.get('from_epoch')}→{g.get('to_epoch')} |"
            )
        lines.append("")
        lines.append(
            "Recorded disconnect→reconnect pairs are **confirmed transport interruptions**, "
            "not merely sparse connected periods."
        )
        lines.append("")
    lines.append("## Evidence quality (analytical windows)")
    q = report["evidence_quality"]
    lines.append("")
    lines.append(
        f"Planned 1m buckets: **{q['n_planned_minutes']}** · "
        f"overlapping diagnostics — valid: **{q['n_valid_minutes']}** · "
        f"zero-BBO: **{q['n_zero_bbo_minutes']}** · gap-qualified: **{q['n_gap_qualified_minutes']}** · "
        f"low-connected: **{q['n_low_connected_minutes']}** "
        f"(do not sum overlapping counters)."
    )
    ex = q.get("exclusive_1m_partition") or {}
    if ex:
        lines.append("")
        lines.append(
            f"Exclusive 1m partition (sums to planned={ex.get('equals_planned')}): "
            f"valid_bbo={ex.get('valid_bbo')} · zero_bbo_receipt={ex.get('zero_bbo_receipt')} · "
            f"transport_gap_overlap={ex.get('transport_gap_overlap')} · "
            f"low_connected_no_gap={ex.get('low_connected_no_gap')} · sum={ex.get('sum')}."
        )
    lines.append("")
    lines.append(
        "Non-overlapping windows only count as independent analytical units; "
        "finer scales nest inside coarser ones and are **not** additional independent samples."
    )
    lines.append("")
    lines.append("| Resolution | Windows | Valid | Gap-qualified | Sparse | Partial |")
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: |")
    for res, row in q["valid_window_counts_nonoverlapping"].items():
        lines.append(
            f"| {res} | {row['n_windows']} | {row['n_valid']} | {row['n_qualified_gap']} | "
            f"{row['n_sparse']} | {row['n_partial_trailing']} |"
        )
    bt = q["bbo_vs_trade"]
    lines.append("")
    lines.append(
        f"BBO vs trade minutes: BBO {bt['minutes_with_bbo']}, trades {bt['minutes_with_trades']}, "
        f"BBO∅trades {bt['minutes_bbo_without_trades']}, trades∅BBO {bt['minutes_trades_without_bbo']}."
    )
    lines.append("")
    lines.append("## Sparse and Uncertain Intervals")
    lines.append("")
    sparse = report.get("sparse_and_uncertain") or {}
    lines.append(
        f"**Plan anchor:** {sparse.get('plan_section', 'Coverage Plan v0.1.1 §3')}. "
        "Sparse observation is real; **cause is not established**. "
        "Session-average event rate must not hide these stretches."
    )
    lines.append("")
    rules = sparse.get("rules") or {}
    lines.append(
        f"Rules: remain_in_denominator={rules.get('remain_in_denominator')} · "
        f"auto_outage={rules.get('auto_outage')} · auto_dq={rules.get('auto_dq')} · "
        f"no_interpolation={rules.get('no_interpolation')} · "
        f"freshness_threshold_established={rules.get('freshness_threshold_established')}."
    )
    lines.append("")
    sad = sparse.get("session_activity_distribution") or {}
    if sad:
        zf = sad.get("zero_bbo_fraction_of_planned")
        sf = sad.get("sparse_uncertain_fraction_of_wall")
        lines.append(
            f"Distribution inside the planned window: "
            f"**{sad.get('n_minutes_with_bbo')}** minutes with BBO · "
            f"**{sad.get('n_zero_bbo_minutes')}** zero-BBO · "
            f"**{sad.get('n_planned_minutes')}** planned "
            f"(zero-BBO fraction {100.0 * zf:.1f}% of planned minutes; "
            f"sparse-uncertain {100.0 * (sf or 0):.1f}% of wall)."
            if zf is not None
            else "Distribution metrics unavailable."
        )
        lines.append("")
    material = sparse.get("material_sparse_stretches") or []
    if material:
        lines.append("### Material sparse stretches (≥5% of session wall)")
        lines.append("")
        lines.append("| Start (IST) | End (IST) | Duration min | % of session |")
        lines.append("| --- | --- | ---: | ---: |")
        for m in material:
            lines.append(
                f"| {m['start_ist']} | {m['end_ist']} | {m['duration_min']:.1f} | "
                f"{m['pct_of_session']:.1f}% |"
            )
        lines.append("")
    zbr = sparse.get("zero_bbo_reconciliation") or {}
    if zbr:
        lines.append("### Zero-BBO bucket reconciliation")
        lines.append("")
        lines.append(
            f"Total zero-BBO minutes: **{zbr.get('n_zero_bbo_minutes_total')}** · "
            f"in material stretches: **{zbr.get('n_zero_bbo_in_material_stretches')}** · "
            f"outside material: **{zbr.get('n_zero_bbo_outside_material_stretches')}**."
        )
        lines.append("")
        residual = zbr.get("residual_runs") or []
        if residual:
            lines.append("| Residual run start (IST) | End (IST) | Zero-BBO min | Trades in run |")
            lines.append("| --- | --- | ---: | ---: |")
            for r in residual:
                lines.append(
                    f"| {r['start_ist']} | {r['end_ist']} | {r['n_zero_bbo_minutes']} | "
                    f"{r['n_trades_in_run']} |"
                )
            lines.append("")
        lines.append(f"_{zbr.get('note')}_")
        lines.append("")
    cti = sparse.get("confirmed_transport_interruptions") or []
    if cti:
        lines.append("### Confirmed transport interruptions (separate from sparse)")
        lines.append("")
        lines.append("| Disconnect (IST) | Reconnect (IST) | Gap ms | Epochs |")
        lines.append("| --- | --- | ---: | --- |")
        for g in cti:
            lines.append(
                f"| {g.get('disconnect_ist')} | {g.get('reconnect_ist')} | "
                f"{g.get('gap_ms')} | {g.get('from_epoch')}→{g.get('to_epoch')} |"
            )
        lines.append("")
        lines.append(
            "These are **confirmed transport interruptions**, not merely sparse connected periods."
        )
        lines.append("")

    def _mv(m: Optional[Dict[str, Any]]) -> str:
        if not m:
            return "—"
        return f"{m.get('value')} · *{m.get('status')}*"

    for idx, u in enumerate((sparse.get("intervals") or [])[:5]):
        lines.append(f"### Interval {idx + 1}: {u['start_ist']} → {u['end_ist']}")
        lines.append("")
        lines.append(
            f"**{u['duration_ms']/60000:.1f} min · "
            f"{100.0 * (u.get('fraction_of_session_wall') or 0):.1f}% of wall · "
            f"`{u.get('classification')}`** — cause unresolved ≠ outage/DQ; "
            "missing evidence ≠ zero market activity."
        )
        lines.append("")
        dos = (u.get("dossier") or {}).get("measurements") or {}
        lines.append("| Category | Measurement | Value (status) |")
        lines.append("| --- | --- | --- |")
        cov = dos.get("observation_coverage") or {}
        lines.append(
            f"| Observation coverage | wall / connected / ratio | "
            f"{_mv(cov.get('wall_ms'))} / {_mv(cov.get('connected_ms'))} / "
            f"{_mv(cov.get('coverage_ratio'))} |"
        )
        bbo = dos.get("bbo_activity") or {}
        lines.append(
            f"| BBO activity | n / epm / eph / zero-min | "
            f"{_mv(bbo.get('n_updates'))} / {_mv(bbo.get('events_per_minute'))} / "
            f"{_mv(bbo.get('events_per_hour'))} / {_mv(bbo.get('zero_bbo_minute_buckets'))} |"
        )
        tr = dos.get("trade_activity") or {}
        lines.append(
            f"| Trade activity | n / qty / epm / imbalance | "
            f"{_mv(tr.get('n_aggTrade'))} / {_mv(tr.get('volume'))} / "
            f"{_mv(tr.get('frequency_per_minute'))} / {_mv(tr.get('side_imbalance'))} |"
        )
        gaps = dos.get("inter_receive_gaps") or {}
        lines.append(f"| Inter-receive gaps | dist | {_mv(gaps)} |")
        tp = dos.get("transport") or {}
        lines.append(
            f"| Transport | conn_frac / epochs / disconnects | "
            f"{_mv(tp.get('mean_connected_fraction'))} / {_mv(tp.get('epochs'))} / "
            f"{_mv(tp.get('disconnects_in_window'))} |"
        )
        mb = dos.get("market_behaviour") or {}
        lines.append(
            f"| Market behaviour | mid_ret_bps / range_bps / RV / flips | "
            f"{_mv(mb.get('mid_return_bps'))} / {_mv(mb.get('price_range_bps'))} / "
            f"{_mv(mb.get('mean_child_realized_vol'))} / "
            f"{_mv(mb.get('directional_sign_flips'))} |"
        )
        liq = dos.get("liquidity") or {}
        lines.append(
            f"| Liquidity | spread_bps / bid_qty / ask_qty / imb | "
            f"{_mv(liq.get('mean_spread_bps'))} / {_mv(liq.get('mean_bid_qty'))} / "
            f"{_mv(liq.get('mean_ask_qty'))} / {_mv(liq.get('qty_imbalance'))} |"
        )
        dq = dos.get("data_quality") or {}
        lines.append(
            f"| Data quality | dup / reorder / u_gap / crossed | "
            f"{_mv(dq.get('n_dup_u'))} / {_mv(dq.get('n_reorder_u'))} / "
            f"{_mv(dq.get('n_u_numerical_gaps'))} / {_mv(dq.get('n_crossed'))} |"
        )
        pers = dos.get("persistence") or {}
        lines.append(
            f"| Persistence | progress events / counters | "
            f"{_mv(pers.get('health_progress_events'))} / "
            f"{_mv(pers.get('progress_bookTicker_counters'))} |"
        )
        qa = u.get("quote_age") or {}
        lines.append(
            f"| Quote age | last BBO / age_ms / assumed valid | "
            f"{qa.get('last_bbo_receive_ist')} / {qa.get('age_at_sparse_end_ms')} / "
            f"{qa.get('last_quote_assumed_still_valid')} "
            f"(prior mid status="
            f"{(qa.get('last_bbo_mid_at_sparse_onset') or {}).get('status')}) |"
        )
        lines.append("")
        lines.append(
            "Neighbour context (no continuity claimed across the sparse boundary):"
        )
        lines.append("")
        nc = u.get("neighbour_context") or {}
        lines.append("| Context | Duration min | BBO/min | Trades/min | Mid ret bps | Spread bps |")
        lines.append("| --- | ---: | ---: | ---: | ---: | ---: |")
        for key, title in (
            ("context_A_preceding_15m", "A preceding 15m"),
            ("context_A_preceding_60m", "A preceding 60m"),
            ("context_A_preceding_matched", "A preceding matched"),
            ("context_B_following_15m", "B following 15m"),
            ("context_B_following_60m", "B following 60m"),
            ("context_B_following_matched", "B following matched"),
        ):
            p = nc.get(key) or {}
            mm = p.get("measurements") or {}
            lines.append(
                f"| {title} | {p.get('actual_duration_min')} | "
                f"{(mm.get('bbo_activity') or {}).get('events_per_minute', {}).get('value')} | "
                f"{(mm.get('trade_activity') or {}).get('frequency_per_minute', {}).get('value')} | "
                f"{(mm.get('market_behaviour') or {}).get('mid_return_bps', {}).get('value')} | "
                f"{(mm.get('liquidity') or {}).get('mean_spread_bps', {}).get('value')} |"
            )
        lines.append("")
        irf = u.get("interval_research_findings") or {}
        lines.append("| Interval finding | Status | Establishes |")
        lines.append("| --- | --- | --- |")
        for key, title in (
            ("observed_behavioural_diversity", "Observed behavioural diversity"),
            ("observed_zero_bbo_receipt", "Observed zero-BBO receipt"),
            ("observed_sparse_activity", "Observed sparse receipt intensity"),
            ("market_inactivity", "Market inactivity"),
            ("unresolved_observability", "Unresolved observability"),
        ):
            block = irf.get(key) or {}
            if not block:
                continue
            lines.append(
                f"| {title} | **{block.get('status')}** | {block.get('establishes')} |"
            )
        lines.append("")
        interp = u.get("interpretation") or {}
        lines.append(f"- Observed: {interp.get('observed')}")
        lines.append(
            f"- Possible explanations: "
            + "; ".join(interp.get("possible_explanations") or [])
        )
        lines.append(f"- Unresolved: {interp.get('unresolved_uncertainty')}")
        lines.append("")
    triad = report.get("research_outcomes") or {}
    if triad:
        lines.append("### Session-level research outcomes (independent; may coexist)")
        lines.append("")
        lines.append("| Outcome | Status | Summary |")
        lines.append("| --- | --- | --- |")
        for key, title in (
            ("observed_behavioural_diversity", "Observed behavioural diversity"),
            ("observed_zero_bbo_receipt", "Observed zero-BBO receipt"),
            ("observed_sparse_activity", "Observed sparse receipt intensity"),
            ("market_inactivity", "Market inactivity"),
            ("unresolved_observability", "Unresolved observability"),
        ):
            block = triad.get(key) or {}
            if not block:
                continue
            lines.append(
                f"| {title} | **{block.get('status')}** | {block.get('summary')} |"
            )
        lines.append("")
        lines.append(f"_{triad.get('goal')}_")
        lines.append("")
    lines.append("## Multi-scale summaries (valid windows)")
    lines.append("")
    for res in ("1m", "5m", "15m", "60m"):
        s = report["multi_scale"][res]["summary"]
        lines.append(f"### {res}")
        lines.append("")
        for name, dist in s.items():
            if dist.get("n", 0) == 0:
                continue
            lines.append(
                f"- **{name}**: n={dist['n']}, min={dist['min']:.6g}, p50={dist['p50']:.6g}, "
                f"p75={dist['p75']:.6g}, max={dist['max']:.6g}"
            )
        lines.append("")
    lines.append("## Nested view — 60m vs underlying 5m")
    lines.append("")
    lines.append(
        "A stable hour can hide volatile five-minute structure. "
        "Child metrics below are descriptive, not independent samples of the hour."
    )
    lines.append("")
    lines.append(
        "| Hour start (IST) | Hour ret bps | Hour range bps | Child RV min/mean/max | "
        "5m dir flips | Trade n min/max | Qual |"
    )
    lines.append("| --- | ---: | ---: | --- | ---: | --- | --- |")
    for row in report["nested_60m_vs_5m"]["hours"]:
        def _fmt(x, nd=4):
            if x is None:
                return "—"
            if isinstance(x, float):
                return f"{x:.{nd}g}"
            return str(x)

        lines.append(
            f"| {row['hour_start_ist']} | {_fmt(row['hour_mid_return_bps'])} | "
            f"{_fmt(row['hour_range_bps'])} | "
            f"{_fmt(row['child_rv_min'], 3)}/{_fmt(row['child_rv_mean'], 3)}/{_fmt(row['child_rv_max'], 3)} | "
            f"{row['child_direction_flips']} | "
            f"{row['child_trade_n_min']}/{row['child_trade_n_max']} | {row['quality']} |"
        )
    lines.append("")
    lines.append("## Intra-session diversity (5m measured bands)")
    lines.append("")
    d5 = report["diversity_by_resolution"].get("5m", {})
    lines.append(d5.get("note", ""))
    lines.append("")
    for key, block in (d5.get("temporal") or {}).items():
        lines.append(
            f"- **{key}**: states {block.get('state_counts')}; "
            f"transitions={block.get('n_transitions')}; runs={block.get('n_runs')}; "
            f"mean run={block.get('run_length_mean')}; max run={block.get('run_length_max')}"
        )
    lines.append("")
    lines.append("### Top measured combos")
    lines.append("")
    lines.append("| Vol | Spread | Activity | Direction | n |")
    lines.append("| --- | --- | --- | --- | ---: |")
    for c in d5.get("combo_top", [])[:10]:
        lines.append(
            f"| {c['vol']} | {c['spread']} | {c['activity']} | {c['direction']} | {c['n']} |"
        )
    lines.append("")
    lines.append("## Coverage findings")
    lines.append("")
    for fnd in report.get("coverage_findings", []):
        lines.append(f"- {fnd}")
    lines.append("")
    lines.append("## JSON artifact")
    lines.append("")
    lines.append("Companion machine-readable report written beside this markdown.")
    lines.append("")
    lines.append("**MATERIAL: Yes** (improved T2 coverage evidence output under v0.1.1).")
    lines.append("")
    return "\n".join(lines)


def run_cli(argv: Optional[Sequence[str]] = None) -> int:
    import argparse

    p = argparse.ArgumentParser(description="PIP-001 T2 coverage behaviour report (offline)")
    p.add_argument("--out-dir", type=Path, required=True)
    p.add_argument("--session-id", required=True)
    p.add_argument("--symbol", default="btcusdt")
    p.add_argument("--report-dir", type=Path, help="Where to write JSON+MD (default: out-dir/reports)")
    p.add_argument(
        "--snapshot-manifest",
        type=Path,
        help="Optional snapshot_manifest.json from live_snapshot (fixed byte prefixes)",
    )
    p.add_argument("--endpoint-utc-ms", type=int, default=None)
    p.add_argument("--endpoint-mono-ns", type=int, default=None)
    p.add_argument("--endpoint-kind", type=str, default=None)
    args = p.parse_args(list(argv) if argv is not None else None)

    snap = None
    book_max = trade_max = health_max = None
    ep_utc = args.endpoint_utc_ms
    ep_mono = args.endpoint_mono_ns
    ep_kind = args.endpoint_kind
    out_dir = args.out_dir
    if args.snapshot_manifest:
        snap = json.loads(Path(args.snapshot_manifest).read_text(encoding="utf-8"))
        out_dir = Path(snap["snapshot_dir"])
        book_max = snap["byte_offsets"]["bookTicker"]
        trade_max = snap["byte_offsets"]["aggTrade"]
        health_max = snap["byte_offsets"]["health"]
        ep = snap.get("endpoint") or {}
        ep_utc = ep.get("cutoff_utc_ms")
        ep_kind = ep.get("kind")
        # Capture-process mono is not the analyzer mono; prefer last health mono in snapshot
        ep_mono = ep.get("last_health_mono_ns")

    report = build_report(
        out_dir=out_dir,
        session_id=args.session_id,
        symbol=args.symbol,
        endpoint_utc_ms=ep_utc,
        endpoint_mono_ns=ep_mono,
        endpoint_kind=ep_kind,
        book_max_bytes=book_max,
        trade_max_bytes=trade_max,
        health_max_bytes=health_max,
        snapshot_manifest=snap,
    )
    report_dir = args.report_dir or (Path(args.out_dir) / "reports")
    report_dir.mkdir(parents=True, exist_ok=True)
    stem = f"t2_coverage_behavior_{args.session_id[:8]}"
    if snap:
        stem += "_snapshot"
    json_path = report_dir / f"{stem}.json"
    md_path = report_dir / f"{stem}.md"
    json_path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    md_path.write_text(render_markdown(report), encoding="utf-8")
    print(json.dumps({"json": str(json_path), "md": str(md_path), "findings": report["coverage_findings"]}, indent=2))
    return 0
