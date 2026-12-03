"""PIP-001 Stage 2 — corrected live T2 monitoring / atomic journal snapshot.

Coverage Plan v0.1.1 clocks:
- mono_ns → durations (connected, interruption gaps)
- receive_utc_ms → calendar alignment (Asia/Calcutta)

Does not interrupt capture. Writes a fixed-prefix snapshot (byte offsets) for
offline analysis while leaving active journals untouched.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

IST = timezone(timedelta(hours=5, minutes=30))

_CAPTURE_PATTERN = "[p]ython3 scripts/pip001_stage1_capture.py"


def _ist(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).astimezone(IST).strftime(
        "%Y-%m-%d %H:%M:%S"
    )


def find_capture_processes() -> List[Dict[str, Any]]:
    """Self-excluding pgrep; verify PID + cmdline."""
    try:
        out = subprocess.check_output(["pgrep", "-af", _CAPTURE_PATTERN], text=True)
    except subprocess.CalledProcessError:
        return []
    procs = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if not parts:
            continue
        try:
            pid = int(parts[0])
        except ValueError:
            continue
        cmdline = parts[1] if len(parts) > 1 else ""
        # Reject accidental shell wrappers that are not the capture module
        if "pip001_stage1_capture.py" not in cmdline:
            continue
        procs.append({"pid": pid, "cmdline": cmdline})
    return procs


def _copy_prefix(src: Path, dst: Path, n_bytes: int) -> int:
    dst.parent.mkdir(parents=True, exist_ok=True)
    copied = 0
    with src.open("rb") as fi, dst.open("wb") as fo:
        remaining = n_bytes
        while remaining > 0:
            chunk = fi.read(min(8 * 1024 * 1024, remaining))
            if not chunk:
                break
            fo.write(chunk)
            remaining -= len(chunk)
            copied += len(chunk)
    return copied


@dataclass
class AtomicSnapshot:
    manifest: Dict[str, Any]
    snapshot_dir: Path


def take_atomic_snapshot(
    *,
    out_dir: Path,
    session_id: str,
    symbol: str = "btcusdt",
    snapshot_root: Optional[Path] = None,
) -> AtomicSnapshot:
    """Record one consistent cutoff: sizes first, then copy fixed prefixes."""
    out_dir = Path(out_dir)
    symbol = symbol.lower()
    book = out_dir / f"{symbol}_bookTicker_{session_id}.jsonl"
    trade = out_dir / f"{symbol}_aggTrade_{session_id}.jsonl"
    health = out_dir / f"{symbol}_capture_health_{session_id}.jsonl"
    for p in (book, health):
        if not p.exists():
            raise FileNotFoundError(p)

    # Snapshot cutoff (analyzer wall + monotonic) — explicit live endpoint
    cutoff_utc_ms = int(time.time() * 1000)
    cutoff_mono_ns = time.monotonic_ns()

    procs = find_capture_processes()
    # Stat journals as close together as possible
    sizes = {
        "bookTicker": book.stat().st_size if book.exists() else 0,
        "aggTrade": trade.stat().st_size if trade.exists() else 0,
        "health": health.stat().st_size if health.exists() else 0,
    }
    # Re-stat quickly to detect growth during the operation
    sizes_recheck = {
        "bookTicker": book.stat().st_size if book.exists() else 0,
        "aggTrade": trade.stat().st_size if trade.exists() else 0,
        "health": health.stat().st_size if health.exists() else 0,
    }

    stamp = datetime.now(tz=IST).strftime("%Y%m%d_%H%M%S")
    snap_root = Path(snapshot_root or (out_dir / "snapshots"))
    snap_dir = snap_root / f"{session_id[:8]}_{stamp}"
    snap_dir.mkdir(parents=True, exist_ok=False)

    copied = {
        "bookTicker": _copy_prefix(book, snap_dir / book.name, sizes["bookTicker"]),
        "aggTrade": _copy_prefix(trade, snap_dir / trade.name, sizes["aggTrade"])
        if trade.exists()
        else 0,
        "health": _copy_prefix(health, snap_dir / health.name, sizes["health"]),
    }

    # Parse health prefix for counters (separate event types)
    health_events = []
    with (snap_dir / health.name).open() as f:
        for line in f:
            line = line.strip()
            if line:
                health_events.append(json.loads(line))

    n_disconnect = sum(1 for e in health_events if e.get("event") == "disconnect_or_error")
    n_forced = sum(1 for e in health_events if e.get("event") == "forced_reconnect_requested")
    n_connected = sum(1 for e in health_events if e.get("event") == "connected")
    epochs = sorted(
        {
            int(e.get("connection_epoch") or 0)
            for e in health_events
            if e.get("event") == "connected"
        }
    )
    session_start = next((e for e in health_events if e.get("event") == "session_start"), None)
    session_stop = next((e for e in health_events if e.get("event") == "session_stop"), None)

    # Pair disconnect → next connected with mono + utc gaps
    disconnects = [e for e in health_events if e.get("event") == "disconnect_or_error"]
    connected = [e for e in health_events if e.get("event") == "connected"]
    paired_gaps = []
    for d in disconnects:
        d_utc = int(d["receive_utc_ms"])
        d_mono = int(d.get("mono_ns") or 0)
        nxt = next((c for c in connected if int(c["receive_utc_ms"]) > d_utc), None)
        if not nxt:
            paired_gaps.append(
                {
                    "disconnect_ist": _ist(d_utc),
                    "reconnect": None,
                    "gap_utc_ms": None,
                    "gap_mono_ms": None,
                    "status": "unpaired",
                    "error": (d.get("error") or "")[:200],
                }
            )
            continue
        n_utc = int(nxt["receive_utc_ms"])
        n_mono = int(nxt.get("mono_ns") or 0)
        paired_gaps.append(
            {
                "disconnect_ist": _ist(d_utc),
                "reconnect_ist": _ist(n_utc),
                "gap_utc_ms": n_utc - d_utc,
                "gap_mono_ms": (n_mono - d_mono) / 1_000_000.0 if d_mono and n_mono else None,
                "from_epoch": d.get("connection_epoch"),
                "to_epoch": nxt.get("connection_epoch"),
                "status": "paired",
                "error": (d.get("error") or "")[:200],
            }
        )

    # Connected duration via mono segments
    segments_mono_ms = 0.0
    cur = None
    ordered = sorted(
        [e for e in health_events if e.get("event") in ("connected", "disconnect_or_error")],
        key=lambda e: int(e.get("mono_ns") or e["receive_utc_ms"]),
    )
    for e in ordered:
        if e["event"] == "connected":
            cur = int(e.get("mono_ns") or 0)
        elif e["event"] == "disconnect_or_error" and cur is not None:
            end_m = int(e.get("mono_ns") or 0)
            if end_m >= cur:
                segments_mono_ms += (end_m - cur) / 1_000_000.0
            cur = None
    # Open trailing segment → snapshot cutoff mono is analyzer-local; use last health mono
    last_health_mono = None
    if health_events:
        last_health_mono = int(health_events[-1].get("mono_ns") or 0)
    if cur is not None and last_health_mono and last_health_mono >= cur:
        segments_mono_ms += (last_health_mono - cur) / 1_000_000.0

    start_utc = int(session_start["receive_utc_ms"]) if session_start else None
    start_mono = int(session_start.get("mono_ns") or 0) if session_start else None
    # Calendar span to cutoff (UTC); duration authority is mono when available
    wall_utc_ms = (cutoff_utc_ms - start_utc) if start_utc else None
    wall_mono_ms = (
        (last_health_mono - start_mono) / 1_000_000.0
        if start_mono and last_health_mono and last_health_mono >= start_mono
        else None
    )

    # Count complete JSONL lines in book prefix (not relying on live race)
    n_bt = 0
    with (snap_dir / book.name).open("rb") as f:
        for _ in f:
            n_bt += 1
    n_tr = 0
    tp = snap_dir / trade.name
    if tp.exists():
        with tp.open("rb") as f:
            for _ in f:
                n_tr += 1

    endpoint = {
        "kind": "live_snapshot_cutoff" if procs else (
            "session_stop" if session_stop else "uncertain_no_session_stop"
        ),
        "cutoff_utc_ms": cutoff_utc_ms,
        "cutoff_utc_ist": _ist(cutoff_utc_ms),
        "cutoff_analyzer_mono_ns": cutoff_mono_ns,
        "last_health_mono_ns": last_health_mono,
        "session_stop_present": session_stop is not None,
        "note": (
            "Active session: observation window ends at explicit snapshot cutoff. "
            "Closed sessions require recorded session_stop; otherwise endpoint is uncertain."
        ),
    }

    manifest = {
        "kind": "PIP001_STAGE2_T2_LIVE_SNAPSHOT",
        "plan_ref": "CHRONOSENTIMENT_PIP001_STAGE2_T2_COVERAGE_PLAN_v0.1.1",
        "rules_ref": ".cursor/rules/chronosentiment-core.mdc",
        "session_id": session_id,
        "symbol": symbol,
        "source_out_dir": str(out_dir),
        "snapshot_dir": str(snap_dir),
        "active_files_untouched": True,
        "process": {
            "pattern": _CAPTURE_PATTERN,
            "matches": procs,
            "n_matches": len(procs),
            "alive": len(procs) > 0,
        },
        "byte_offsets": sizes,
        "byte_offsets_recheck": sizes_recheck,
        "bytes_grew_during_snapshot": sizes != sizes_recheck,
        "copied_bytes": copied,
        "endpoint": endpoint,
        "counters": {
            "n_disconnect_or_error": n_disconnect,
            "n_forced_reconnect_requested": n_forced,
            "n_connected": n_connected,
            "n_connection_epochs": len(epochs),
            "epochs": epochs,
            "n_bookTicker_lines_in_prefix": n_bt,
            "n_aggTrade_lines_in_prefix": n_tr,
        },
        "clocks": {
            "session_start_ist": _ist(start_utc) if start_utc else None,
            "wall_calendar_utc_ms_to_cutoff": wall_utc_ms,
            "observation_mono_ms_to_last_health": wall_mono_ms,
            "connected_mono_ms": segments_mono_ms,
            "connected_over_observation_mono": (
                (segments_mono_ms / wall_mono_ms) if wall_mono_ms else None
            ),
            "mono_over_calendar": (
                (wall_mono_ms / wall_utc_ms) if wall_mono_ms and wall_utc_ms else None
            ),
            "note": (
                "Coverage denominator uses calendar UTC so sparse/pause gaps stay visible. "
                "mono_ns is authoritative for short transport-gap durations. "
                "Material mono<<UTC may indicate host suspend/pause."
            ),
        },
        "transport_gaps_paired": paired_gaps,
        "descriptive_avg_bbo_per_min": (
            (n_bt / (wall_mono_ms / 60_000.0)) if wall_mono_ms and wall_mono_ms > 0 else None
        ),
        "descriptive_avg_note": (
            "Session-wide average only — not activity uniformity or market diversity."
        ),
        "freeze_status": "PENDING",
        "generated_ist": datetime.now(tz=IST).strftime("%Y-%m-%d %H:%M:%S"),
    }
    (snap_dir / "snapshot_manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )
    return AtomicSnapshot(manifest=manifest, snapshot_dir=snap_dir)


def run_cli(argv: Optional[List[str]] = None) -> int:
    import argparse

    p = argparse.ArgumentParser(description="PIP-001 corrected live T2 snapshot (non-interruptive)")
    p.add_argument("--out-dir", type=Path, required=True)
    p.add_argument("--session-id", required=True)
    p.add_argument("--symbol", default="btcusdt")
    p.add_argument("--snapshot-root", type=Path, default=None)
    args = p.parse_args(argv)
    snap = take_atomic_snapshot(
        out_dir=args.out_dir,
        session_id=args.session_id,
        symbol=args.symbol,
        snapshot_root=args.snapshot_root,
    )
    print(json.dumps(snap.manifest, indent=2))
    return 0
