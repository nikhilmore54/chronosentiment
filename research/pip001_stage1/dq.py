"""Stage 1 DQ / capture-health report over durable journals."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from research.pip001_stage1.journal import iter_jsonl
from research.pip001_stage1.replay import assert_replay_deterministic


def latest_matching(out_dir: Path, pattern: str) -> Optional[Path]:
    files = sorted(out_dir.glob(pattern), key=lambda p: p.stat().st_mtime)
    return files[-1] if files else None


def report_capture_dir(out_dir: Path) -> Dict[str, Any]:
    out_dir = Path(out_dir)
    bt = latest_matching(out_dir, "*_bookTicker_*.jsonl")
    if bt is None:
        return {"error": "no_bookTicker_journal", "out_dir": str(out_dir)}
    rows: List[Dict[str, Any]] = list(iter_jsonl(bt))
    n = len(rows)
    us = [r.get("update_id") for r in rows]
    dups = sum(1 for i in range(1, len(us)) if us[i] is not None and us[i] == us[i - 1])
    reorder = sum(1 for i in range(1, len(us)) if us[i] is not None and us[i - 1] is not None and us[i] < us[i - 1])
    gaps = [
        us[i] - us[i - 1] - 1
        for i in range(1, len(us))
        if isinstance(us[i], int) and isinstance(us[i - 1], int) and us[i] > us[i - 1] + 1
    ]
    mono = [r.get("mono_ns") for r in rows]
    mono_ok = all(
        isinstance(mono[i], int) and isinstance(mono[i - 1], int) and mono[i] >= mono[i - 1]
        for i in range(1, len(mono))
    ) if n > 1 else True
    recv = [r.get("receive_utc_ms") for r in rows]
    recv_back = sum(
        1
        for i in range(1, len(recv))
        if isinstance(recv[i], int) and isinstance(recv[i - 1], int) and recv[i] < recv[i - 1]
    )
    flagged = sum(1 for r in rows if r.get("dq_flags"))
    crossed = sum(1 for r in rows if "CROSSED_BOOK" in (r.get("dq_flags") or []))
    fabricated = sum(1 for r in rows if r.get("exchange_event_ts") not in (None, "", 0))
    event_types = {}
    epochs = set()
    epoch_transitions: List[Dict[str, Any]] = []
    for i, r in enumerate(rows):
        et = r.get("event_type") or "MISSING"
        event_types[et] = event_types.get(et, 0) + 1
        if r.get("connection_epoch") is not None:
            epochs.add(r.get("connection_epoch"))
        if i > 0:
            prev = rows[i - 1]
            pe, ce = prev.get("connection_epoch"), r.get("connection_epoch")
            if pe is not None and ce is not None and pe != ce:
                recv_gap = None
                if isinstance(r.get("receive_utc_ms"), int) and isinstance(prev.get("receive_utc_ms"), int):
                    recv_gap = r["receive_utc_ms"] - prev["receive_utc_ms"]
                epoch_transitions.append(
                    {
                        "at_row_index": i,
                        "from_epoch": pe,
                        "to_epoch": ce,
                        "recv_utc_gap_ms": recv_gap,
                        "prev_update_id": prev.get("update_id"),
                        "next_update_id": r.get("update_id"),
                        "fabricated_continuity": False,
                        "note": "interruption_boundary_not_market_data_continuity",
                    }
                )
    replay = assert_replay_deterministic(bt)
    health = latest_matching(out_dir, "*_capture_health_*.jsonl")
    health_rows = list(iter_jsonl(health)) if health else []
    health_events = [r.get("event") for r in health_rows]
    reconnect_health = [
        {
            "event": r.get("event"),
            "connection_epoch": r.get("connection_epoch"),
            "receive_utc_ms": r.get("receive_utc_ms"),
            "reason": r.get("reason"),
            "error": r.get("error"),
            "fabricated_continuity": r.get("fabricated_continuity"),
            "n_bookTicker": r.get("n_bookTicker"),
            "n_reconnect": r.get("n_reconnect"),
        }
        for r in health_rows
        if r.get("event")
        in (
            "forced_reconnect_requested",
            "disconnect_or_error",
            "connected",
        )
    ]
    agg = latest_matching(out_dir, "*_aggTrade_*.jsonl")
    return {
        "bookTicker_file": str(bt),
        "n_bookTicker": n,
        "event_type_counts": event_types,
        "connection_epochs_in_bookTicker": sorted(epochs),
        "n_connection_epochs": len(epochs),
        "epoch_transitions": epoch_transitions,
        "reconnect_interruption_explicit": bool(epoch_transitions)
        or any(
            e in health_events
            for e in ("forced_reconnect_requested", "disconnect_or_error")
        ),
        "dup_u": dups,
        "reorder_u": reorder,
        "u_numerical_gaps": len(gaps),
        "u_gap_size_p50": sorted(gaps)[len(gaps) // 2] if gaps else 0,
        "u_gap_size_max": max(gaps) if gaps else 0,
        "u_gap_policy": "diagnostic_only_not_auto_lost_message",
        "mono_nondecreasing": mono_ok,
        "recv_utc_backward_steps": recv_back,
        "rows_with_dq_flags": flagged,
        "crossed_book_flags": crossed,
        "fabricated_exchange_event_ts_count": fabricated,
        "n_aggTrade": sum(1 for _ in iter_jsonl(agg)) if agg else 0,
        "health_events": health_events,
        "reconnect_health": reconnect_health,
        "replay": replay,
        "criteria_hints": {
            "clock_integrity": mono_ok and recv_back == 0,
            "no_fabricated_exchange_ts": fabricated == 0,
            "replay_deterministic": bool(replay.get("deterministic")),
            "event_type_stamped": event_types.get("BOOKTICKER_BBO_UPDATE", 0) == n,
            "reconnect_boundary_recorded": bool(epoch_transitions)
            or any(
                e in health_events
                for e in ("forced_reconnect_requested", "disconnect_or_error")
            ),
        },
    }


def main(argv: Optional[list] = None) -> None:
    import argparse

    p = argparse.ArgumentParser(description="PIP-001 Stage 1 DQ report")
    p.add_argument("--out-dir", type=Path, required=True)
    p.add_argument("--json-out", type=Path, default=None)
    args = p.parse_args(argv)
    rep = report_capture_dir(args.out_dir)
    text = json.dumps(rep, indent=2)
    print(text)
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
