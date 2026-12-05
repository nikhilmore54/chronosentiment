"""Binance Vision archive I/O for MVC-001.

Reuses CDR-43 patterns: sha256 CHECKSUM verify, per-value timestamp unit
detection (ms → µs on Spot from 2025-01-01), gap preservation (no ffill).
"""

from __future__ import annotations

import hashlib
import io
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd

BASE_URL = "https://data.binance.vision/data/spot/monthly/klines"
DAILY_URL = "https://data.binance.vision/data/spot/daily/klines"
DAILY_AGG_URL = "https://data.binance.vision/data/spot/daily/aggTrades"

KLINE_COLS = [
    "open_time",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "close_time",
    "quote_volume",
    "n_trades",
    "taker_buy_base",
    "taker_buy_quote",
    "ignore",
]


def to_ms(ts: int) -> int:
    """Spot archives moved from ms to microseconds in 2025 — detect per value."""
    if ts >= 10**15:
        return ts // 1000
    if ts >= 10**12:
        return ts
    if ts >= 10**9:
        return ts * 1000
    raise ValueError(f"unrecognized timestamp magnitude: {ts}")


def unit_label(ts: int) -> str:
    if ts >= 10**15:
        return "microseconds"
    if ts >= 10**12:
        return "milliseconds"
    if ts >= 10**9:
        return "seconds"
    return "unknown"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_checksum(zip_path: Path) -> Dict[str, Any]:
    csum_path = Path(str(zip_path) + ".CHECKSUM")
    if not csum_path.exists():
        return {"ok": False, "error": "missing_checksum_file", "path": str(zip_path)}
    expected = csum_path.read_text(encoding="utf-8").split()[0].strip()
    actual = sha256_file(zip_path)
    return {
        "ok": expected == actual,
        "path": str(zip_path),
        "expected_sha256": expected,
        "actual_sha256": actual,
    }


def month_range(start_ym: str, end_ym: str) -> List[str]:
    """Inclusive YYYY-MM range."""
    y, m = map(int, start_ym.split("-"))
    ye, me = map(int, end_ym.split("-"))
    out: List[str] = []
    while (y, m) <= (ye, me):
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m > 12:
            m = 1
            y += 1
    return out


def monthly_urls(symbol: str, interval: str, ym: str) -> Tuple[str, str]:
    name = f"{symbol}-{interval}-{ym}.zip"
    base = f"{BASE_URL}/{symbol}/{interval}/{name}"
    return base, base + ".CHECKSUM"


def daily_urls(symbol: str, interval: str, day: str) -> Tuple[str, str]:
    name = f"{symbol}-{interval}-{day}.zip"
    base = f"{DAILY_URL}/{symbol}/{interval}/{name}"
    return base, base + ".CHECKSUM"


def load_klines_zip(path: Path, expected_step_ms: Optional[int] = None) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    with zipfile.ZipFile(path) as z:
        name = z.namelist()[0]
        raw = z.read(name)
    # Header optional
    text = raw.decode("utf-8", errors="replace")
    first = text.splitlines()[0].split(",")[0] if text else ""
    has_header = not first.lstrip("-").isdigit()
    df = pd.read_csv(
        io.BytesIO(raw),
        header=0 if has_header else None,
        names=KLINE_COLS,
    )
    for c in ("open", "high", "low", "close", "volume", "quote_volume", "taker_buy_base", "taker_buy_quote"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df["n_trades"] = pd.to_numeric(df["n_trades"], errors="coerce").fillna(0).astype(np.int64)
    ots_raw = df["open_time"].astype(np.int64).to_numpy()
    unit = unit_label(int(ots_raw[0])) if len(ots_raw) else "unknown"
    ot_ms = np.asarray([to_ms(int(x)) for x in ots_raw], dtype=np.int64)
    ct_raw = df["close_time"].astype(np.int64).to_numpy()
    ct_ms = np.asarray([to_ms(int(x)) for x in ct_raw], dtype=np.int64)
    df = df.copy()
    df["open_time_ms"] = ot_ms
    df["close_time_ms"] = ct_ms
    df["open_time_raw_unit"] = unit
    df["ts"] = pd.to_datetime(ot_ms, unit="ms", utc=True)

    n = len(df)
    diffs = np.diff(ot_ms) if n > 1 else np.asarray([], dtype=np.int64)
    mono = bool(np.all(diffs > 0)) if len(diffs) else True
    dup = int(n - len(np.unique(ot_ms)))
    oo = df["open"].to_numpy()
    hh = df["high"].to_numpy()
    ll = df["low"].to_numpy()
    cc = df["close"].to_numpy()
    ohlc_ok = bool(
        np.all(
            np.isfinite(oo)
            & np.isfinite(hh)
            & np.isfinite(ll)
            & np.isfinite(cc)
            & (hh >= oo)
            & (hh >= cc)
            & (hh >= ll)
            & (ll <= oo)
            & (ll <= cc)
            & (oo > 0)
            & (cc > 0)
        )
    )
    gap_steps = 0
    if expected_step_ms is not None and len(diffs):
        gap_steps = int(np.sum(diffs != expected_step_ms))
    integrity = {
        "n_rows": int(n),
        "raw_ts_unit": unit,
        "monotonic_open_time": mono,
        "n_duplicates": dup,
        "n_non_step_gaps": gap_steps,
        "expected_step_ms": expected_step_ms,
        "ohlc_sanity_ok": ohlc_ok,
        "preserve_gaps_no_ffill": True,
        "open_time_ms_min": int(ot_ms[0]) if n else None,
        "open_time_ms_max": int(ot_ms[-1]) if n else None,
    }
    return df, integrity


def gap_mask_from_times(ot_ms: np.ndarray, step_ms: int) -> np.ndarray:
    """True on bar i if the step from i to i+1 is not exactly step_ms (gap after i)."""
    n = len(ot_ms)
    gap_after = np.zeros(n, dtype=bool)
    if n < 2:
        return gap_after
    diffs = np.diff(ot_ms)
    gap_after[:-1] = diffs != step_ms
    return gap_after
