"""Deterministic replay from captured raw bookTicker journal lines."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from research.pip001_stage1.events import normalize_book_ticker
from research.pip001_stage1.journal import iter_jsonl


def replay_raw_journal(
    path: Path,
    *,
    session_id_override: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Replay captured rows using each row's raw message + recorded receive clocks.

    Produces the same ordered normalized sequence for a given journal file.
    Does not invent missing data across reconnect gaps.
    """
    out: List[Dict[str, Any]] = []
    for row in iter_jsonl(path):
        if row.get("stream") not in (None, "bookTicker") and row.get("event_type") not in (
            None,
            "BOOKTICKER_BBO_UPDATE",
        ):
            # allow pure raw-only fixtures
            if "raw" not in row:
                continue
        raw = row.get("raw")
        if not raw:
            continue
        session_id = session_id_override or str(row.get("session_id") or "replay")
        norm = normalize_book_ticker(
            raw,
            session_id=session_id,
            receive_utc_ms=int(row.get("receive_utc_ms") or 0),
            mono_ns=int(row.get("mono_ns") or 0),
            mono_ns_since_session=int(row.get("mono_ns_since_session") or 0),
        )
        if norm is None:
            continue
        # Preserve original dq observation order; re-normalize from raw only
        out.append(norm)
    return out


def normalized_fingerprint(rows: Sequence[Dict[str, Any]]) -> str:
    """Stable hash over ordered normalized fields (excludes raw blob)."""
    h = hashlib.sha256()
    for r in rows:
        slim = {
            "event_type": r.get("event_type"),
            "update_id": r.get("update_id"),
            "symbol": r.get("symbol"),
            "bid": r.get("bid"),
            "ask": r.get("ask"),
            "bid_qty": r.get("bid_qty"),
            "ask_qty": r.get("ask_qty"),
            "receive_utc_ms": r.get("receive_utc_ms"),
            "mono_ns": r.get("mono_ns"),
            "bbo_ok": r.get("bbo_ok"),
            "dq_flags": r.get("dq_flags"),
            "exchange_event_ts": r.get("exchange_event_ts"),
        }
        h.update(json.dumps(slim, separators=(",", ":"), sort_keys=True).encode())
        h.update(b"\n")
    return h.hexdigest()


def assert_replay_deterministic(path: Path) -> Dict[str, Any]:
    a = replay_raw_journal(path)
    b = replay_raw_journal(path)
    fa, fb = normalized_fingerprint(a), normalized_fingerprint(b)
    return {
        "n": len(a),
        "fingerprint": fa,
        "deterministic": fa == fb and a == b,
    }
