#!/usr/bin/env python3
"""MVC-002 additional historical replication (2022-11..2023-10).

Frozen MVC-002 method unchanged. Reads existing MVC-002 scores for comparison;
does not modify Phase A/B/MVC-002 artifacts.
Rules: .cursor/rules/chronosentiment-core.mdc
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any, Dict

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.mvc001.binance_io import load_klines_zip, month_range, monthly_urls, verify_checksum  # noqa: E402
import urllib.request


def _load_mvc002():
    path = ROOT / "scripts/mvc002_vol_state_transitions.py"
    spec = importlib.util.spec_from_file_location("mvc002_mod", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _fetch(url: str, dest: Path) -> Dict[str, Any]:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 0:
        return {"ok": True, "cached": True}
    req = urllib.request.Request(url, headers={"User-Agent": "ChronoSentiment-MVC002-repl/1.0"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        dest.write_bytes(resp.read())
    return {"ok": True, "cached": False}


def download_monthly_1m(symbol: str, start_ym: str, end_ym: str, data_dir: Path) -> Dict[str, Any]:
    out: Dict[str, Any] = {"ok": True, "months": {}, "checksum_failures": [], "missing": []}
    frames = []
    for ym in month_range(start_ym, end_ym):
        zurl, curl = monthly_urls(symbol, "1m", ym)
        zpath = data_dir / "monthly" / "1m" / f"{symbol}-1m-{ym}.zip"
        cpath = Path(str(zpath) + ".CHECKSUM")
        try:
            _fetch(zurl, zpath)
            _fetch(curl, cpath)
        except Exception as e:  # noqa: BLE001
            out["missing"].append(ym)
            out["ok"] = False
            out["months"][ym] = {"error": str(e)}
            continue
        v = verify_checksum(zpath)
        if not v["ok"]:
            out["checksum_failures"].append(str(zpath))
            out["ok"] = False
            continue
        df, integ = load_klines_zip(zpath, expected_step_ms=60_000)
        out["months"][ym] = {
            "checksum_ok": True,
            "raw_ts_unit": integ["raw_ts_unit"],
            "n_rows": integ["n_rows"],
            "n_non_step_gaps": integ["n_non_step_gaps"],
            "n_duplicates": integ["n_duplicates"],
            "ohlc_sanity_ok": integ["ohlc_sanity_ok"],
        }
        frames.append(df)
        print(
            f"OK {ym}: n={integ['n_rows']} unit={integ['raw_ts_unit']} "
            f"gaps={integ['n_non_step_gaps']} dups={integ['n_duplicates']} ohlc={integ['ohlc_sanity_ok']}",
            flush=True,
        )
    if frames:
        all_df = pd.concat(frames, ignore_index=True).sort_values("open_time_ms").drop_duplicates("open_time_ms")
        pq = data_dir / "parquet" / f"{symbol}_1m_{start_ym}_{end_ym}.parquet"
        pq.parent.mkdir(parents=True, exist_ok=True)
        keep = [
            "open_time_ms",
            "close_time_ms",
            "ts",
            "open",
            "high",
            "low",
            "close",
            "volume",
            "n_trades",
            "taker_buy_base",
            "open_time_raw_unit",
        ]
        all_df[keep].to_parquet(pq, index=False)
        out["parquet"] = str(pq)
        out["n_rows"] = int(len(all_df))
        out["units"] = sorted(set(all_df["open_time_raw_unit"].astype(str)))
        out["gaps_total"] = int(sum(m.get("n_non_step_gaps", 0) for m in out["months"].values()))
        out["dups_total"] = int(sum(m.get("n_duplicates", 0) for m in out["months"].values()))
        out["ohlc_all_ok"] = all(m.get("ohlc_sanity_ok") for m in out["months"].values() if "ohlc_sanity_ok" in m)
    return out


def _pick(block: Dict[str, Any], event: str, model: str, key: str):
    try:
        return block["horizons"]["15m"]["event_forecasts"][event][model][key]
    except Exception:  # noqa: BLE001
        return None


def _lead(block: Dict[str, Any], event: str, key: str):
    try:
        return block["horizons"]["15m"]["event_forecasts"][event]["lead_analysis"].get(key)
    except Exception:  # noqa: BLE001
        return None


def _fail(block: Dict[str, Any], path: list):
    try:
        cur = block["horizons"]["15m"]["ewma_failure_analysis"]
        for p in path:
            cur = cur[p]
        return cur
    except Exception:  # noqa: BLE001
        return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data-dir", default="/tmp/mvc001_binance_data")
    ap.add_argument("--symbol", default="BTCUSDT")
    ap.add_argument("--out-dir", default=str(ROOT / "research/mvc002/replication/results"))
    ap.add_argument(
        "--existing-mvc002-json",
        default=str(ROOT / "research/mvc002/results/mvc002_report.json"),
    )
    args = ap.parse_args()
    data_dir = Path(args.data_dir)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    mvc002 = _load_mvc002()

    print("=== download 2022-09..2023-10 ===", flush=True)
    verification = download_monthly_1m(args.symbol, "2022-09", "2023-10", data_dir)
    if not verification.get("ok"):
        Path(out_dir / "verification.json").write_text(json.dumps(verification, indent=2) + "\n")
        print("Verification failed", flush=True)
        return 2

    Path(out_dir / "verification.json").write_text(json.dumps(verification, indent=2) + "\n")

    pq = Path(verification["parquet"])
    d = mvc002.prepare_1m(pd.read_parquet(pq))
    # Restrict evaluation narrative to 2022-11..2023-10 but keep 2022-09.. for burn-in inside evaluate
    # evaluate_population uses first 60d as burn — with series starting 2022-09-01, burn ends ~2022-10-31
    repl_res, _ = mvc002.evaluate_population("additional-historical-replication", d)

    existing = json.loads(Path(args.existing_mvc002_json).read_text(encoding="utf-8"))
    pops = {
        "exploratory": existing["populations"]["exploratory"],
        "confirmatory-forward": existing["populations"]["confirmatory-forward"],
        "confirmatory-backward": existing["populations"]["confirmatory-backward"],
        "additional-historical-replication": repl_res,
    }

    # Compact comparison rows
    rows = []
    for pop, block in pops.items():
        h15 = block["horizons"]["15m"]
        for event in ("expansion", "contraction", "shock"):
            for model in ("logit", "state_conditional", "base_rate"):
                sc = h15.get("event_forecasts", {}).get(event, {}).get(model, {})
                if "brier" not in sc:
                    continue
                rows.append(
                    {
                        "population": pop,
                        "event": event,
                        "model": model,
                        "n": sc.get("n"),
                        "n_events": sc.get("n_events"),
                        "base_rate": sc.get("base_rate"),
                        "brier": sc.get("brier"),
                        "brier_skill_vs_base": sc.get("brier_skill_vs_base"),
                        "auc": sc.get("auc"),
                        "average_precision": sc.get("average_precision"),
                        "frac_anticipated_before_high_rvol": _lead(block, event, "frac_anticipated_before_high_rvol")
                        if model == "logit"
                        else None,
                        "frac_flagged_but_rvol_already_high": _lead(block, event, "frac_flagged_but_rvol_already_high")
                        if model == "logit"
                        else None,
                    }
                )
    pd.DataFrame(rows).to_csv(out_dir / "comparison_event_scores.csv", index=False)

    # Persistence comparison
    prow = []
    for pop, block in pops.items():
        sp = block["horizons"]["15m"]["state_persistence"]
        for st in ("quiet", "normal", "active"):
            dw = sp["dwell"][st]
            prow.append(
                {
                    "population": pop,
                    "state": st,
                    "mean_bars": dw.get("mean_bars"),
                    "p50_bars": dw.get("p50_bars"),
                    "hazard_leave": sp["hazard_leave"].get(st),
                    "n_runs": dw.get("n_runs"),
                }
            )
    pd.DataFrame(prow).to_csv(out_dir / "comparison_state_persistence.csv", index=False)

    # EWMA failure comparison
    frows = []
    for pop, block in pops.items():
        fa = block["horizons"]["15m"]["ewma_failure_analysis"]
        frows.append(
            {
                "population": pop,
                "overall_fail_rate": fa.get("overall", {}).get("fail_rate"),
                "near_transition_fail": fa.get("near_transition_±2bars", {}).get("fail_rate"),
                "not_near_transition_fail": fa.get("not_near_transition", {}).get("fail_rate"),
                "p99_fail": fa.get("current_rvol_ge_p99", {}).get("fail_rate"),
                "weekend_fail": fa.get("weekend", {}).get("fail_rate"),
                "weekday_fail": fa.get("weekday", {}).get("fail_rate"),
            }
        )
    pd.DataFrame(frows).to_csv(out_dir / "comparison_ewma_failure.csv", index=False)

    report = {
        "addendum": "research/mvc002/replication/MVC002_ADDITIONAL_HISTORICAL_REPLICATION_ADDENDUM_2026-12-05.md",
        "method": "frozen_mvc002_unchanged",
        "window": {
            "evaluation": "2022-11-01..2023-10-31",
            "burn_in_data": "2022-09-01 onward (60d burn inside evaluate)",
            "label": "additional-historical-replication",
        },
        "verification": verification,
        "population": repl_res,
        "comparison_note": "Existing windows read-only from research/mvc002/results/mvc002_report.json",
    }
    Path(out_dir / "replication_report.json").write_text(json.dumps(report, indent=2, default=str) + "\n")
    print(f"Wrote {out_dir}", flush=True)
    print("event counts", repl_res["horizons"]["15m"]["event_counts"], flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
