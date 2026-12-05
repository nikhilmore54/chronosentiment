#!/usr/bin/env python3
"""Download + verify Binance Vision monthly/daily klines for MVC-001.

Never commits raw archives. Writes compact verification JSON under research/mvc001/results/.
Rules: .cursor/rules/chronosentiment-core.mdc
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.mvc001.binance_io import (  # noqa: E402
    daily_urls,
    load_klines_zip,
    month_range,
    monthly_urls,
    verify_checksum,
)

STEP_MS = {"1m": 60_000, "1d": 86_400_000, "1s": 1_000, "5m": 300_000, "15m": 900_000, "1h": 3_600_000}


def _fetch(url: str, dest: Path, timeout: int = 120) -> Dict[str, Any]:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 0:
        return {"ok": True, "cached": True, "path": str(dest), "bytes": dest.stat().st_size}
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "ChronoSentiment-MVC001/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read()
        dest.write_bytes(data)
        return {"ok": True, "cached": False, "path": str(dest), "bytes": len(data), "http_status": getattr(resp, "status", 200)}
    except urllib.error.HTTPError as e:
        return {"ok": False, "error": f"HTTP {e.code}", "url": url}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e), "url": url}


def download_monthly(
    symbol: str,
    interval: str,
    start_ym: str,
    end_ym: str,
    data_dir: Path,
) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "symbol": symbol,
        "interval": interval,
        "start_ym": start_ym,
        "end_ym": end_ym,
        "months": {},
        "checksum_failures": [],
        "missing": [],
        "ok": True,
    }
    step = STEP_MS.get(interval)
    frames = []
    for ym in month_range(start_ym, end_ym):
        zip_url, csum_url = monthly_urls(symbol, interval, ym)
        zpath = data_dir / "monthly" / interval / f"{symbol}-{interval}-{ym}.zip"
        cpath = Path(str(zpath) + ".CHECKSUM")
        zr = _fetch(zip_url, zpath)
        cr = _fetch(csum_url, cpath)
        entry: Dict[str, Any] = {"zip": zr, "checksum_fetch": cr}
        if not zr.get("ok"):
            out["missing"].append(ym)
            out["ok"] = False
            out["months"][ym] = entry
            continue
        if not cr.get("ok"):
            entry["checksum"] = {"ok": False, "error": "checksum_fetch_failed"}
            out["checksum_failures"].append(str(zpath))
            out["ok"] = False
            out["months"][ym] = entry
            continue
        v = verify_checksum(zpath)
        entry["checksum"] = v
        if not v["ok"]:
            out["checksum_failures"].append(str(zpath))
            out["ok"] = False
            out["months"][ym] = entry
            print(f"CHECKSUM FAIL {zpath}", flush=True)
            continue
        df, integrity = load_klines_zip(zpath, expected_step_ms=step)
        entry["integrity"] = integrity
        entry["raw_ts_unit"] = integrity["raw_ts_unit"]
        out["months"][ym] = entry
        frames.append(df)
        print(
            f"OK {interval} {ym}: n={integrity['n_rows']} unit={integrity['raw_ts_unit']} "
            f"gaps={integrity['n_non_step_gaps']} ohlc={integrity['ohlc_sanity_ok']}",
            flush=True,
        )
    if frames:
        import pandas as pd

        all_df = pd.concat(frames, ignore_index=True)
        all_df = all_df.sort_values("open_time_ms").drop_duplicates("open_time_ms", keep="first")
        parquet = data_dir / "parquet" / f"{symbol}_{interval}_{start_ym}_{end_ym}.parquet"
        parquet.parent.mkdir(parents=True, exist_ok=True)
        keep = [
            "open_time_ms",
            "close_time_ms",
            "ts",
            "open",
            "high",
            "low",
            "close",
            "volume",
            "quote_volume",
            "n_trades",
            "taker_buy_base",
            "taker_buy_quote",
            "open_time_raw_unit",
        ]
        all_df[keep].to_parquet(parquet, index=False)
        out["parquet"] = str(parquet)
        out["n_rows_total"] = int(len(all_df))
        out["ts_min"] = str(all_df["ts"].iloc[0])
        out["ts_max"] = str(all_df["ts"].iloc[-1])
        units = sorted(set(all_df["open_time_raw_unit"].astype(str).unique()))
        out["timestamp_units_observed"] = units
    return out


def download_daily_days(
    symbol: str,
    interval: str,
    days: List[str],
    data_dir: Path,
) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "symbol": symbol,
        "interval": interval,
        "days": {},
        "checksum_failures": [],
        "missing": [],
        "ok": True,
    }
    step = STEP_MS.get(interval)
    for day in days:
        zip_url, csum_url = daily_urls(symbol, interval, day)
        zpath = data_dir / "daily" / interval / f"{symbol}-{interval}-{day}.zip"
        cpath = Path(str(zpath) + ".CHECKSUM")
        zr = _fetch(zip_url, zpath)
        cr = _fetch(csum_url, cpath)
        entry: Dict[str, Any] = {"zip": zr, "checksum_fetch": cr}
        if not zr.get("ok") or not cr.get("ok"):
            out["missing"].append(day)
            out["ok"] = False
            out["days"][day] = entry
            continue
        v = verify_checksum(zpath)
        entry["checksum"] = v
        if not v["ok"]:
            out["checksum_failures"].append(str(zpath))
            out["ok"] = False
            out["days"][day] = entry
            continue
        df, integrity = load_klines_zip(zpath, expected_step_ms=step)
        entry["integrity"] = integrity
        entry["raw_ts_unit"] = integrity["raw_ts_unit"]
        out["days"][day] = entry
        print(f"OK daily {interval} {day}: n={integrity['n_rows']} unit={integrity['raw_ts_unit']}", flush=True)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--symbol", default="BTCUSDT")
    ap.add_argument("--start-ym", default="2024-11")
    ap.add_argument("--end-ym", default="2026-10")
    ap.add_argument("--data-dir", default="/tmp/mvc001_binance_data")
    ap.add_argument(
        "--out-json",
        default=str(ROOT / "research/mvc001/results/data_verification.json"),
    )
    ap.add_argument("--intervals", default="1d,1m", help="Comma monthly intervals")
    ap.add_argument("--extra-1s-days", default="", help="Comma YYYY-MM-DD for selective 1s")
    args = ap.parse_args()

    data_dir = Path(args.data_dir)
    report: Dict[str, Any] = {
        "source": "https://data.binance.vision",
        "symbol": args.symbol,
        "window": {"start_ym": args.start_ym, "end_ym": args.end_ym},
        "note": "Latest complete month declared as end_ym; raw archives not committed.",
        "monthly": {},
        "daily_1s": None,
    }
    ok = True
    for interval in [x.strip() for x in args.intervals.split(",") if x.strip()]:
        print(f"=== monthly {interval} {args.start_ym}..{args.end_ym} ===", flush=True)
        block = download_monthly(args.symbol, interval, args.start_ym, args.end_ym, data_dir)
        report["monthly"][interval] = block
        ok = ok and bool(block.get("ok"))

    days = [d.strip() for d in args.extra_1s_days.split(",") if d.strip()]
    if days:
        print(f"=== daily 1s ({len(days)} days) ===", flush=True)
        report["daily_1s"] = download_daily_days(args.symbol, "1s", days, data_dir)
        ok = ok and bool(report["daily_1s"].get("ok"))

    report["ok"] = ok
    out = Path(args.out_json)
    out.parent.mkdir(parents=True, exist_ok=True)
    # Strip heavy nested paths redundancy for compactness: keep integrity + checksum ok
    out.write_text(json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8")
    print(f"Wrote {out} ok={ok}", flush=True)
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
