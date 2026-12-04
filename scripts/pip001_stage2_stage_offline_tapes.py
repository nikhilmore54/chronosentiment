#!/usr/bin/env python3
"""
Stage immutable PIP-001 T2 bookTicker JSONL tapes for offline V1 labeling.

Freeze: pip001_label_spec_freeze_v1.0.0-20261204
Rules: .cursor/rules/chronosentiment-core.mdc

Hard constraints:
  - Stage bookTicker bytes ONLY as L1 input (preserve order; no reconstruct from
    coverage/behavioural/summary JSON).
  - 85efc001: full retained journal.
  - 368f8e40: exact Dec-3 snapshot prefix at recorded immutable byte cutoff.
  - health + aggTrade staged separately as DQ aids — never L1 substitutes.
  - Offline package made read-only after verify.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

FREEZE_POLICY_VERSION = "pip001_label_spec_freeze_v1.0.0-20261204"

# Declared T2 slices (Freeze AUTHORIZED)
SESSION_A = "85efc001-d0c7-4026-9249-90f6c3d2c94d"
SESSION_B = "368f8e40-71b3-45d5-9e73-8fbdb0a50a56"

# Recorded immutable snapshot cutoff for B (from t2_snapshot_368f8e40_20261203_124213_manifest.json)
B_SNAPSHOT_ID = "368f8e40_20261203_124213"
B_BOOK_BYTE_CUTOFF = 5_231_592_440
B_EXPECTED_BOOK_LINES_PREFIX = 7_441_040
B_CUTOFF_IST = "2026-12-03 12:42:13"

# Authoritative immutable journal line counts (coverage closeout; progress counters are NOT SoT)
A_EXPECTED_BOOK_LINES = 3_174_703
A_EXPECTED_AGG_LINES = 184_509
# Progress-counter truncation that caused the published discrepancy (last health progress)
A_PROGRESS_COUNTER_BOOK = 3_170_000
A_PROGRESS_COUNTER_AGG = 184_169

DEFAULT_SOURCE_ROOTS = [
    Path("/var/tmp/pip001_stage1_t2_live"),
    Path("/tmp/pip001_stage1_t2_live"),
    Path.home() / "pip001_stage1_t2_live",
    Path.home() / "ChronoSentiment_MEGA_FINAL" / "data" / "pip001_stage1_t2_live",
    Path.home() / "ChronoSentiment_MEGA_FINAL" / "artifacts" / "pip001_stage1_t2_live",
]


@dataclass
class FileFingerprint:
    role: str  # bookTicker | aggTrade | health
    source_path: str
    staged_path: str
    sha256: str
    byte_size: int
    line_count: int
    first_receive_utc_ms: Optional[int]
    last_receive_utc_ms: Optional[int]
    first_line_preview: Optional[str]
    last_line_preview: Optional[str]
    session_id: str
    verified_vs_source: bool
    notes: dict[str, Any]


def _sha256_file(path: Path, *, max_bytes: Optional[int] = None) -> tuple[str, int]:
    h = hashlib.sha256()
    total = 0
    with path.open("rb") as fh:
        while True:
            to_read = 1024 * 1024
            if max_bytes is not None:
                remaining = max_bytes - total
                if remaining <= 0:
                    break
                to_read = min(to_read, remaining)
            chunk = fh.read(to_read)
            if not chunk:
                break
            h.update(chunk)
            total += len(chunk)
    return h.hexdigest(), total


def _line_stats(path: Path, *, max_bytes: Optional[int] = None) -> tuple[int, Optional[int], Optional[int], Optional[str], Optional[str]]:
    n = 0
    first_ts = last_ts = None
    first_line = last_line = None
    with path.open("rb") as fh:
        data = fh.read() if max_bytes is None else fh.read(max_bytes)
    # Preserve incomplete final line only if file ends without newline and we took full file
    text = data.decode("utf-8", errors="replace")
    # Split keeping logic: count complete lines; if truncated mid-line at byte cap, drop partial
    if max_bytes is not None and len(data) == max_bytes and not data.endswith(b"\n"):
        # drop incomplete trailing line at prefix boundary
        text = text.rsplit("\n", 1)[0] + ("\n" if "\n" in text else "")
    for line in text.splitlines():
        if not line.strip():
            continue
        n += 1
        if first_line is None:
            first_line = line[:240]
        last_line = line[:240]
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        ts = obj.get("receive_utc_ms")
        if ts is None and isinstance(obj.get("data"), dict):
            ts = obj["data"].get("receive_utc_ms")
        if isinstance(ts, (int, float)):
            ts_i = int(ts)
            if first_ts is None:
                first_ts = ts_i
            last_ts = ts_i
    return n, first_ts, last_ts, first_line, last_line


def _chmod_readonly(path: Path) -> None:
    mode = stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH
    os.chmod(path, mode)


def _find_source(name_substr: str, roots: list[Path]) -> Optional[Path]:
    for root in roots:
        if not root.is_dir():
            continue
        # direct
        for p in root.glob(f"*{name_substr}*"):
            if p.is_file():
                return p
        # snapshot subdir
        snap = root / "snapshots" / B_SNAPSHOT_ID
        if snap.is_dir():
            for p in snap.glob(f"*{name_substr}*"):
                if p.is_file():
                    return p
        # recursive shallow
        for p in root.rglob(f"*{name_substr}*"):
            if not p.is_file():
                continue
            if name_substr[:8] not in p.name:
                continue
            if any(tok in p.name for tok in ("bookTicker", "aggTrade", "capture_health", "health")):
                return p
    return None


def _copy_prefix(src: Path, dst: Path, n_bytes: Optional[int]) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if n_bytes is None:
        shutil.copyfile(src, dst)
        return
    with src.open("rb") as inf, dst.open("wb") as out:
        remaining = n_bytes
        while remaining > 0:
            chunk = inf.read(min(1024 * 1024, remaining))
            if not chunk:
                break
            out.write(chunk)
            remaining -= len(chunk)
    if dst.stat().st_size != n_bytes:
        raise RuntimeError(
            f"prefix copy size mismatch: got {dst.stat().st_size} want {n_bytes} from {src}"
        )


def stage_file(
    *,
    role: str,
    src: Path,
    dst: Path,
    session_id: str,
    max_bytes: Optional[int] = None,
    expected_lines: Optional[int] = None,
) -> FileFingerprint:
    _copy_prefix(src, dst, max_bytes)
    sha_src, src_hashed = _sha256_file(src, max_bytes=max_bytes)
    sha_dst, dst_size = _sha256_file(dst)
    if sha_src != sha_dst or (max_bytes is not None and dst_size != max_bytes):
        raise RuntimeError(f"staged bytes != source prefix for {src} → {dst}")
    lines, first_ts, last_ts, first_line, last_line = _line_stats(dst)
    notes: dict[str, Any] = {}
    if expected_lines is not None and lines != expected_lines:
        notes["line_count_mismatch"] = {
            "expected": expected_lines,
            "observed": lines,
            "delta": lines - expected_lines,
        }
    _chmod_readonly(dst)
    return FileFingerprint(
        role=role,
        source_path=str(src.resolve()),
        staged_path=str(dst.resolve()),
        sha256=sha_dst,
        byte_size=dst_size,
        line_count=lines,
        first_receive_utc_ms=first_ts,
        last_receive_utc_ms=last_ts,
        first_line_preview=first_line,
        last_line_preview=last_line,
        session_id=session_id,
        verified_vs_source=True,
        notes=notes,
    )


def discover_paths(roots: list[Path]) -> dict[str, Any]:
    tried = [str(r) for r in roots]
    a_book = _find_source(f"bookTicker_{SESSION_A}", roots) or _find_source(f"bookTicker_85efc001", roots)
    a_agg = _find_source(f"aggTrade_{SESSION_A}", roots) or _find_source(f"aggTrade_85efc001", roots)
    a_health = _find_source(f"capture_health_{SESSION_A}", roots) or _find_source(f"health_85efc001", roots)
    # B: prefer snapshot directory copies
    b_roots = []
    for r in roots:
        b_roots.append(r / "snapshots" / B_SNAPSHOT_ID)
        b_roots.append(r)
    b_book = _find_source(f"bookTicker_{SESSION_B}", b_roots) or _find_source(f"bookTicker_368f8e40", b_roots)
    b_agg = _find_source(f"aggTrade_{SESSION_B}", b_roots) or _find_source(f"aggTrade_368f8e40", b_roots)
    b_health = _find_source(f"capture_health_{SESSION_B}", b_roots) or _find_source(f"health_368f8e40", b_roots)
    return {
        "tried_roots": tried,
        "session_a": {"bookTicker": a_book, "aggTrade": a_agg, "health": a_health},
        "session_b": {"bookTicker": b_book, "aggTrade": b_agg, "health": b_health},
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--out-dir",
        default=str(Path.home() / "ChronoSentiment_MEGA_FINAL" / "artifacts" / "pip001_t2_offline_package"),
        help="Offline package root (made read-only per file)",
    )
    ap.add_argument("--source-root", action="append", default=[], help="Extra source root(s) to search")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    roots = [Path(p) for p in args.source_root] + list(DEFAULT_SOURCE_ROOTS)
    # de-dupe preserving order
    seen = set()
    uniq_roots: list[Path] = []
    for r in roots:
        key = str(r)
        if key not in seen:
            seen.add(key)
            uniq_roots.append(r)

    found = discover_paths(uniq_roots)
    out = Path(args.out_dir)
    package = {
        "kind": "PIP001_T2_OFFLINE_TAPE_PACKAGE",
        "freeze_policy_version": FREEZE_POLICY_VERSION,
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "rules_ref": ".cursor/rules/chronosentiment-core.mdc",
        "governance": {
            "no_reconstruct_from_coverage_json": True,
            "health_agg_not_l1_substitutes": True,
            "session_b_snapshot_byte_cutoff": B_BOOK_BYTE_CUTOFF,
            "session_b_cutoff_ist": B_CUTOFF_IST,
            "session_b_termination": "TERMINATION_UNVERIFIED",
            "open_at_boundary": "RIGHT_CENSORED",
        },
        "paths_tried": found["tried_roots"],
        "discrepancy_85efc001": {
            "authoritative": "immutable_journal_line_count",
            "immutable_bookTicker_lines": A_EXPECTED_BOOK_LINES,
            "immutable_aggTrade_lines": A_EXPECTED_AGG_LINES,
            "progress_counter_bookTicker": A_PROGRESS_COUNTER_BOOK,
            "progress_counter_aggTrade": A_PROGRESS_COUNTER_AGG,
            "delta_book": A_EXPECTED_BOOK_LINES - A_PROGRESS_COUNTER_BOOK,
            "delta_agg": A_EXPECTED_AGG_LINES - A_PROGRESS_COUNTER_AGG,
            "resolution": (
                "Prior published 3,170,000 / 184,169 were last-health progress counters "
                "(truncated after 18:43:30.587 IST). Authoritative counts are full JSONL "
                "line counts 3,174,703 / 184,509. Do not replace immutable closeout with progress."
            ),
        },
        "sessions": {},
        "blocker": None,
        "ok": False,
    }

    missing = []
    a = found["session_a"]
    b = found["session_b"]
    if a["bookTicker"] is None:
        missing.append(f"A bookTicker for {SESSION_A}")
    if b["bookTicker"] is None:
        missing.append(f"B bookTicker snapshot prefix for {SESSION_B} ({B_SNAPSHOT_ID})")

    if missing:
        package["blocker"] = {
            "status": "TAPES_UNAVAILABLE",
            "missing": missing,
            "place_exactly": {
                "session_a_bookTicker": f"<reachable>/btcusdt_bookTicker_{SESSION_A}.jsonl",
                "session_a_aggTrade_dq_aid": f"<reachable>/btcusdt_aggTrade_{SESSION_A}.jsonl",
                "session_a_health_dq_aid": f"<reachable>/btcusdt_capture_health_{SESSION_A}.jsonl",
                "session_b_snapshot_dir": f"<reachable>/snapshots/{B_SNAPSHOT_ID}/",
                "session_b_bookTicker_full_or_prefix": (
                    f"btcusdt_bookTicker_{SESSION_B}.jsonl "
                    f"(stage first {B_BOOK_BYTE_CUTOFF} bytes = recorded immutable cutoff)"
                ),
                "or_pass": f"--source-root /path/to/pip001_stage1_t2_live",
            },
            "d1a": "No indefinite VM recovery for 368f8e40 termination; offline copy placement only.",
            "roots_missing": [str(r) for r in uniq_roots if not r.exists()],
            "roots_exist_empty_or_without_tapes": [str(r) for r in uniq_roots if r.exists()],
        }
        print(json.dumps(package, indent=2, default=str))
        out.mkdir(parents=True, exist_ok=True)
        man = out / "OFFLINE_TAPE_PACKAGE_MANIFEST.json"
        man.write_text(json.dumps(package, indent=2, default=str) + "\n", encoding="utf-8")
        print(f"Wrote blocker manifest: {man}", file=sys.stderr)
        return 2

    if args.dry_run:
        package["dry_run"] = True
        package["found"] = {k: {rk: str(rv) if rv else None for rk, rv in v.items()} for k, v in (("session_a", a), ("session_b", b))}
        print(json.dumps(package, indent=2))
        return 0

    out.mkdir(parents=True, exist_ok=True)
    a_dir = out / "session_a_85efc001" / "l1_bookTicker"
    a_dq = out / "session_a_85efc001" / "dq_aids"
    b_dir = out / "session_b_368f8e40_snapshot_20261203_124213" / "l1_bookTicker"
    b_dq = out / "session_b_368f8e40_snapshot_20261203_124213" / "dq_aids"
    a_dir.mkdir(parents=True, exist_ok=True)
    a_dq.mkdir(parents=True, exist_ok=True)
    b_dir.mkdir(parents=True, exist_ok=True)
    b_dq.mkdir(parents=True, exist_ok=True)

    fps: list[FileFingerprint] = []
    fps.append(
        stage_file(
            role="bookTicker",
            src=Path(a["bookTicker"]),
            dst=a_dir / f"btcusdt_bookTicker_{SESSION_A}.jsonl",
            session_id=SESSION_A,
            expected_lines=A_EXPECTED_BOOK_LINES,
        )
    )
    if a["aggTrade"]:
        fps.append(
            stage_file(
                role="aggTrade",
                src=Path(a["aggTrade"]),
                dst=a_dq / f"btcusdt_aggTrade_{SESSION_A}.jsonl",
                session_id=SESSION_A,
                expected_lines=A_EXPECTED_AGG_LINES,
            )
        )
    if a["health"]:
        fps.append(
            stage_file(
                role="health",
                src=Path(a["health"]),
                dst=a_dq / f"btcusdt_capture_health_{SESSION_A}.jsonl",
                session_id=SESSION_A,
            )
        )

    # B: enforce exact byte cutoff on bookTicker
    fps.append(
        stage_file(
            role="bookTicker",
            src=Path(b["bookTicker"]),
            dst=b_dir / f"btcusdt_bookTicker_{SESSION_B}.prefix_{B_BOOK_BYTE_CUTOFF}.jsonl",
            session_id=SESSION_B,
            max_bytes=B_BOOK_BYTE_CUTOFF,
            expected_lines=B_EXPECTED_BOOK_LINES_PREFIX,
        )
    )
    if b["aggTrade"]:
        # Manifest copied_bytes aggTrade == full prefix at snapshot; stage as DQ aid only
        fps.append(
            stage_file(
                role="aggTrade",
                src=Path(b["aggTrade"]),
                dst=b_dq / f"btcusdt_aggTrade_{SESSION_B}.jsonl",
                session_id=SESSION_B,
                max_bytes=303_758_078,
            )
        )
    if b["health"]:
        fps.append(
            stage_file(
                role="health",
                src=Path(b["health"]),
                dst=b_dq / f"btcusdt_capture_health_{SESSION_B}.jsonl",
                session_id=SESSION_B,
                max_bytes=480_968,
            )
        )

    package["sessions"] = {
        "85efc001": {
            "session_id": SESSION_A,
            "boundary": "closed_soak_uncertain_absent_session_stop",
            "files": [asdict(f) for f in fps if f.session_id == SESSION_A],
        },
        "368f8e40": {
            "session_id": SESSION_B,
            "boundary": f"snapshot_exception_{B_SNAPSHOT_ID}",
            "termination": "TERMINATION_UNVERIFIED",
            "byte_cutoff_bookTicker": B_BOOK_BYTE_CUTOFF,
            "cutoff_ist": B_CUTOFF_IST,
            "files": [asdict(f) for f in fps if f.session_id == SESSION_B],
        },
    }
    # dataset_slice_hash over L1 bookTicker only
    h = hashlib.sha256()
    for f in fps:
        if f.role != "bookTicker":
            continue
        h.update(f.staged_path.encode())
        h.update(b"\0")
        h.update(bytes.fromhex(f.sha256))
    package["dataset_slice_hash"] = h.hexdigest()
    package["ok"] = True
    package["l1_inputs_readonly"] = True
    man = out / "OFFLINE_TAPE_PACKAGE_MANIFEST.json"
    man.write_text(json.dumps(package, indent=2) + "\n", encoding="utf-8")
    _chmod_readonly(man)
    print(json.dumps({"ok": True, "manifest": str(man), "dataset_slice_hash": package["dataset_slice_hash"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
