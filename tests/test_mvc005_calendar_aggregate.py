"""MVC-005 calendar aggregation readiness tests.

Synthetic fixtures only for classification, causality, and Q5 eligibility.
No historical condition labels, frequencies, or Q1–Q5 results.
Rules: .cursor/rules/chronosentiment-core.mdc
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.mvc005.calendar_aggregate import (  # noqa: E402
    MINUTE_MS,
    avpt_from_aggregated,
    build_slot_ledger,
    calendar_bucket_open_ms,
    imbalance_from_aggregated,
    ledger_by_open,
    next_scheduled_open_ms,
    resolve_next_interval,
)
from research.mvc005.synthetic_eligibility import (  # noqa: E402
    classify_completed_bar,
    origin_uses_only_completed_bar,
    q5_lookup,
)


def _ms(iso: str) -> int:
    return int(pd.Timestamp(iso, tz="UTC").timestamp() * 1000)


def _minutes(start_iso: str, n: int, **overrides) -> pd.DataFrame:
    start = _ms(start_iso)
    rows = []
    for i in range(n):
        px = 100.0 + i * 0.1
        rows.append(
            {
                "open_time_ms": start + i * MINUTE_MS,
                "open": px,
                "high": px + 0.5,
                "low": px - 0.5,
                "close": px + 0.2,
                "volume": 1.0 + i,
                "n_trades": 2 + i,
                "taker_buy_base": 0.4 + 0.1 * i,
            }
        )
    df = pd.DataFrame(rows)
    for k, v in overrides.items():
        df[k] = v
    return df


def test_complete_15m_and_1h_aggregation_ohlc_and_sums():
    df = _minutes("2024-01-01T00:00:00", 60)
    ledger15, bars15, meta15 = build_slot_ledger(df, "15m")
    assert meta15["n_complete"] == 4
    assert meta15["n_incomplete"] == 0
    assert meta15["n_missing"] == 0
    first = bars15.iloc[0]
    g = df.iloc[:15]
    assert first["open"] == pytest.approx(float(g["open"].iloc[0]))
    assert first["close"] == pytest.approx(float(g["close"].iloc[-1]))
    assert first["high"] == pytest.approx(float(g["high"].max()))
    assert first["low"] == pytest.approx(float(g["low"].min()))
    assert first["volume"] == pytest.approx(float(g["volume"].sum()))
    assert first["n_trades"] == pytest.approx(float(g["n_trades"].sum()))
    assert first["taker_buy_base"] == pytest.approx(float(g["taker_buy_base"].sum()))

    ledger1h, bars1h, meta1h = build_slot_ledger(df, "1h")
    assert meta1h["n_complete"] == 1
    bar = bars1h.iloc[0]
    assert bar["open"] == pytest.approx(float(df["open"].iloc[0]))
    assert bar["close"] == pytest.approx(float(df["close"].iloc[-1]))
    assert bar["high"] == pytest.approx(float(df["high"].max()))
    assert bar["low"] == pytest.approx(float(df["low"].min()))
    assert bar["volume"] == pytest.approx(float(df["volume"].sum()))
    assert len(ledger15) == 4 and len(ledger1h) == 1


def test_missing_minutes_drop_incomplete_bar_and_keep_slot_visible():
    df = _minutes("2024-01-01T00:00:00", 30)
    df = df.drop(index=4).reset_index(drop=True)  # 00:04 missing
    ledger, bars, meta = build_slot_ledger(
        df, "15m", range_start_ms=_ms("2024-01-01T00:00:00"), range_end_ms=_ms("2024-01-01T00:29:00")
    )
    assert meta["n_complete"] == 1
    assert meta["n_incomplete"] == 1
    assert ledger[0].status == "incomplete"
    assert ledger[0].open_time_ms == _ms("2024-01-01T00:00:00")
    assert _ms("2024-01-01T00:04:00") in ledger[0].missing_minute_opens_ms
    assert list(bars["open_time_ms"]) == [_ms("2024-01-01T00:15:00")]
    # later complete bar stays on its calendar open; it is not shifted to 00:00
    assert bars.iloc[0]["open_utc"].startswith("2024-01-01T00:15:00")


def test_eighty_minute_gap_march_2023_slots():
    # 12:00 through 14:59, drop 12:40–13:59 (80 minutes)
    df = _minutes("2023-03-24T12:00:00", 180)
    drop = set(range(_ms("2023-03-24T12:40:00"), _ms("2023-03-24T14:00:00"), MINUTE_MS))
    df = df.loc[~df["open_time_ms"].isin(drop)].reset_index(drop=True)

    ledger15, bars15, meta15 = build_slot_ledger(
        df,
        "15m",
        range_start_ms=_ms("2023-03-24T12:00:00"),
        range_end_ms=_ms("2023-03-24T14:59:00"),
    )
    by15 = {s.open_time_ms: s for s in ledger15}
    incomplete_starts = [
        _ms("2023-03-24T12:30:00"),
        _ms("2023-03-24T12:45:00"),
        _ms("2023-03-24T13:00:00"),
        _ms("2023-03-24T13:15:00"),
        _ms("2023-03-24T13:30:00"),
        _ms("2023-03-24T13:45:00"),
    ]
    assert by15[_ms("2023-03-24T12:00:00")].status == "complete"
    assert by15[_ms("2023-03-24T12:15:00")].status == "complete"
    assert by15[incomplete_starts[0]].status == "incomplete"
    for ts in incomplete_starts[1:]:
        assert by15[ts].status == "missing"
    assert by15[_ms("2023-03-24T14:00:00")].status == "complete"
    assert meta15["n_incomplete"] == 1
    assert meta15["n_missing"] == 5
    assert _ms("2023-03-24T12:30:00") not in set(bars15["open_time_ms"])
    assert _ms("2023-03-24T14:00:00") in set(bars15["open_time_ms"])
    # no shifted 14:00 bar occupying an earlier slot
    assert list(bars15["open_time_ms"]) == [
        _ms("2023-03-24T12:00:00"),
        _ms("2023-03-24T12:15:00"),
        _ms("2023-03-24T14:00:00"),
        _ms("2023-03-24T14:15:00"),
        _ms("2023-03-24T14:30:00"),
        _ms("2023-03-24T14:45:00"),
    ]

    ledger1h, bars1h, meta1h = build_slot_ledger(
        df,
        "1h",
        range_start_ms=_ms("2023-03-24T12:00:00"),
        range_end_ms=_ms("2023-03-24T14:59:00"),
    )
    by1h = {s.open_time_ms: s for s in ledger1h}
    assert by1h[_ms("2023-03-24T12:00:00")].status == "incomplete"
    assert by1h[_ms("2023-03-24T13:00:00")].status == "missing"
    assert by1h[_ms("2023-03-24T14:00:00")].status == "complete"
    assert list(bars1h["open_time_ms"]) == [_ms("2023-03-24T14:00:00")]
    assert meta1h["n_incomplete"] == 1 and meta1h["n_missing"] == 1


def test_duplicates_and_out_of_order_are_order_independent():
    df = _minutes("2024-06-01T10:00:00", 15)
    shuffled = df.sample(frac=1.0, random_state=7).reset_index(drop=True)
    _, bars_a, _ = build_slot_ledger(df, "15m")
    _, bars_b, _ = build_slot_ledger(shuffled, "15m")
    pd.testing.assert_frame_equal(bars_a.reset_index(drop=True), bars_b.reset_index(drop=True))

    dup = pd.concat([df, df.iloc[[3]]], ignore_index=True)
    ledger, bars, meta = build_slot_ledger(dup, "15m")
    assert meta["n_duplicate_rows"] == 1
    assert ledger[0].status == "incomplete"
    assert _ms("2024-06-01T10:03:00") in ledger[0].duplicate_minute_opens_ms
    assert bars.empty


def test_utc_hour_day_and_month_boundaries():
    # 23:45–00:14 spans UTC day boundary; two complete 15m bars, not one mixed bar
    df = pd.concat(
        [
            _minutes("2024-02-29T23:45:00", 15),
            _minutes("2024-03-01T00:00:00", 15),
        ],
        ignore_index=True,
    )
    ledger, bars, meta = build_slot_ledger(
        df,
        "15m",
        range_start_ms=_ms("2024-02-29T23:45:00"),
        range_end_ms=_ms("2024-03-01T00:14:00"),
    )
    assert meta["n_complete"] == 2
    assert list(bars["open_time_ms"]) == [
        _ms("2024-02-29T23:45:00"),
        _ms("2024-03-01T00:00:00"),
    ]
    assert bars.iloc[0]["close"] == pytest.approx(float(df.iloc[14]["close"]))
    assert bars.iloc[1]["open"] == pytest.approx(float(df.iloc[15]["open"]))

    # hour boundary: 12:45 then 13:00
    dfh = _minutes("2025-01-01T12:45:00", 30)
    _, barsh, metah = build_slot_ledger(dfh, "15m")
    assert metah["n_complete"] == 2
    assert list(barsh["open_time_ms"]) == [
        _ms("2025-01-01T12:45:00"),
        _ms("2025-01-01T13:00:00"),
    ]
    assert calendar_bucket_open_ms(_ms("2025-01-01T12:59:00"), "1h") == _ms("2025-01-01T12:00:00")
    assert calendar_bucket_open_ms(_ms("2025-01-01T13:00:00"), "1h") == _ms("2025-01-01T13:00:00")

    # archive-month boundary: last 15m of March and first of April stay separate
    dfm = pd.concat(
        [
            _minutes("2023-03-31T23:45:00", 15),
            _minutes("2023-04-01T00:00:00", 15),
        ],
        ignore_index=True,
    )
    _, barsm, metam = build_slot_ledger(
        dfm,
        "15m",
        range_start_ms=_ms("2023-03-31T23:45:00"),
        range_end_ms=_ms("2023-04-01T00:14:00"),
    )
    assert metam["n_complete"] == 2
    assert list(barsm["open_time_ms"]) == [
        _ms("2023-03-31T23:45:00"),
        _ms("2023-04-01T00:00:00"),
    ]


def test_imbalance_from_aggregated_volumes_not_mean_of_minute_ratios():
    vols = [10.0] * 14 + [100.0]
    tbuy = [10.0, 0.0] * 7 + [10.0]
    df = _minutes("2024-01-01T00:00:00", 15)
    df["volume"] = vols
    df["taker_buy_base"] = tbuy
    df["n_trades"] = list(range(5, 20))
    _, bars, _ = build_slot_ledger(df, "15m")
    volume = float(sum(vols))
    taker = float(sum(tbuy))
    i_agg = imbalance_from_aggregated(volume, taker)
    minute_i = []
    for v, b in zip(vols, tbuy):
        minute_i.append(imbalance_from_aggregated(v, b))
    i_mean = float(np.mean(minute_i))
    assert bars.iloc[0]["I"] == pytest.approx(i_agg)
    assert abs(i_agg - i_mean) > 1e-9
    avpt = avpt_from_aggregated(volume, float(sum(range(5, 20))))
    mean_avpt = float(np.mean(np.array(vols) / np.array(list(range(5, 20)), dtype=float)))
    assert bars.iloc[0]["avpt"] == pytest.approx(avpt)
    assert abs(avpt - mean_avpt) > 1e-12


def test_no_artificial_or_shifted_bars_across_gap():
    df = _minutes("2023-03-24T12:00:00", 180)
    drop = set(range(_ms("2023-03-24T12:40:00"), _ms("2023-03-24T14:00:00"), MINUTE_MS))
    df = df.loc[~df["open_time_ms"].isin(drop)].reset_index(drop=True)
    _, bars, _ = build_slot_ledger(
        df,
        "15m",
        range_start_ms=_ms("2023-03-24T12:00:00"),
        range_end_ms=_ms("2023-03-24T14:59:00"),
    )
    opens = list(bars["open_time_ms"])
    assert opens[:3] == [
        _ms("2023-03-24T12:00:00"),
        _ms("2023-03-24T12:15:00"),
        _ms("2023-03-24T14:00:00"),
    ]
    # consecutive complete rows are 105 minutes apart, not 15
    assert opens[2] - opens[1] == 105 * MINUTE_MS
    # 14:00 bar uses 14:00–14:14 minutes, not a shifted window starting at 12:40
    bar_1400 = bars.loc[bars["open_time_ms"] == _ms("2023-03-24T14:00:00")].iloc[0]
    src = df.loc[
        (df["open_time_ms"] >= _ms("2023-03-24T14:00:00"))
        & (df["open_time_ms"] < _ms("2023-03-24T14:15:00"))
    ]
    assert bar_1400["open"] == pytest.approx(float(src["open"].iloc[0]))
    assert bar_1400["close"] == pytest.approx(float(src["close"].iloc[-1]))


def test_immediate_next_interval_lookup_across_gap():
    df = _minutes("2023-03-24T12:00:00", 180)
    drop = set(range(_ms("2023-03-24T12:40:00"), _ms("2023-03-24T14:00:00"), MINUTE_MS))
    df = df.loc[~df["open_time_ms"].isin(drop)].reset_index(drop=True)
    ledger, bars, _ = build_slot_ledger(
        df,
        "15m",
        range_start_ms=_ms("2023-03-24T12:00:00"),
        range_end_ms=_ms("2023-03-24T14:59:00"),
    )
    lmap = ledger_by_open(ledger)
    origin = _ms("2023-03-24T12:15:00")
    nxt = resolve_next_interval(lmap, origin, "15m")
    assert nxt["next_open_time_ms"] == _ms("2023-03-24T12:30:00")
    assert nxt["available"] is False
    assert nxt["status"] == "incomplete"
    # next dataframe row after 12:15 is 14:00; that must not be used as t+1
    opens = list(bars["open_time_ms"])
    assert opens[opens.index(origin) + 1] == _ms("2023-03-24T14:00:00")
    assert next_scheduled_open_ms(origin, "15m") != opens[opens.index(origin) + 1]

    origin_1200 = _ms("2023-03-24T12:00:00")
    nxt_ok = resolve_next_interval(lmap, origin_1200, "15m")
    assert nxt_ok["available"] is True
    assert nxt_ok["next_open_time_ms"] == _ms("2023-03-24T12:15:00")

    ledger1h, _, _ = build_slot_ledger(
        df,
        "1h",
        range_start_ms=_ms("2023-03-24T12:00:00"),
        range_end_ms=_ms("2023-03-24T14:59:00"),
    )
    # 12:00 1h is incomplete, so its scheduled next 13:00 is missing → unavailable
    nxt_h = resolve_next_interval(ledger_by_open(ledger1h), _ms("2023-03-24T12:00:00"), "1h")
    assert nxt_h["available"] is False
    assert nxt_h["next_open_time_ms"] == _ms("2023-03-24T13:00:00")
    nxt_ok_h = resolve_next_interval(ledger_by_open(ledger1h), _ms("2023-03-24T13:00:00"), "1h")
    # 13:00 itself is missing; lookup still uses the scheduled next slot 14:00, which is complete
    assert nxt_ok_h["next_open_time_ms"] == _ms("2023-03-24T14:00:00")
    assert nxt_ok_h["available"] is True


def _bar(open_, close, volume, taker, open_time_ms=0) -> pd.Series:
    return pd.Series(
        {
            "open_time_ms": open_time_ms,
            "open": open_,
            "close": close,
            "high": max(open_, close) + 0.1,
            "low": min(open_, close) - 0.1,
            "volume": volume,
            "taker_buy_base": taker,
            "n_trades": 10,
        }
    )


def test_synthetic_classification_cases():
    assert classify_completed_bar(_bar(100, 101, 10, 8))["condition"] == "G+B"
    assert classify_completed_bar(_bar(100, 101, 10, 2))["condition"] == "G+S"
    assert classify_completed_bar(_bar(101, 100, 10, 2))["condition"] == "R+S"
    assert classify_completed_bar(_bar(101, 100, 10, 8))["condition"] == "R+B"
    doji = classify_completed_bar(_bar(100, 100, 10, 8))
    assert doji["direction"] == "doji" and doji["condition"] is None
    balanced = classify_completed_bar(_bar(100, 101, 10, 5))
    assert balanced["flow"] == "balanced" and balanced["I"] == pytest.approx(0.0)
    assert balanced["condition"] is None
    invalid = classify_completed_bar(_bar(100, 101, 0, 0))
    assert invalid["flow"] == "invalid" and invalid["condition"] is None
    over = classify_completed_bar(_bar(100, 101, 10, 11))
    assert over["flow"] == "invalid"


def test_synthetic_causality_ignores_next_bar():
    origin = _bar(100, 101, 10, 2)  # G+S
    next_a = _bar(101, 102, 10, 9)
    next_b = _bar(50, 10, 99, 1)
    a = origin_uses_only_completed_bar(origin, next_a)
    b = origin_uses_only_completed_bar(origin, next_b)
    assert a == b
    assert a["condition"] == "G+S"


def test_synthetic_q5_green_next_bar_i_zero_and_gap():
    # Build origin 12:00 complete green sell, next 12:15 green with I=0
    df = _minutes("2023-03-24T12:00:00", 30)
    # force origin 12:00–12:14 green sell-dominant
    df.loc[:14, "open"] = 100.0
    df.loc[:14, "close"] = 101.0
    df.loc[:14, "high"] = 101.5
    df.loc[:14, "low"] = 99.5
    df.loc[:14, "volume"] = 10.0
    df.loc[:14, "taker_buy_base"] = 2.0
    df.loc[:14, "n_trades"] = 4
    # next bar green, equal buy/sell → I=0
    df.loc[15:, "open"] = 101.0
    df.loc[15:, "close"] = 102.0
    df.loc[15:, "high"] = 102.5
    df.loc[15:, "low"] = 100.5
    df.loc[15:, "volume"] = 8.0
    df.loc[15:, "taker_buy_base"] = 4.0
    df.loc[15:, "n_trades"] = 3
    ledger, bars, _ = build_slot_ledger(df, "15m")
    origin = classify_completed_bar(bars.iloc[0])
    assert origin["condition"] == "G+S"
    q5 = q5_lookup(ledger_by_open(ledger), bars, int(bars.iloc[0]["open_time_ms"]), "15m")
    assert q5["next"]["available"] is True
    assert q5["next_classification"]["direction"] == "green"
    assert q5["next_classification"]["I"] == pytest.approx(0.0)
    assert q5["condition_eligible"] is False
    assert q5["candle_direction_eligible"] is True

    # gap: origin 12:15, next 12:30 incomplete → both Q5 outcomes unavailable
    df_gap = _minutes("2023-03-24T12:00:00", 180)
    drop = set(range(_ms("2023-03-24T12:40:00"), _ms("2023-03-24T14:00:00"), MINUTE_MS))
    df_gap = df_gap.loc[~df_gap["open_time_ms"].isin(drop)].reset_index(drop=True)
    ledger_g, bars_g, _ = build_slot_ledger(
        df_gap,
        "15m",
        range_start_ms=_ms("2023-03-24T12:00:00"),
        range_end_ms=_ms("2023-03-24T14:59:00"),
    )
    q5_gap = q5_lookup(
        ledger_by_open(ledger_g), bars_g, _ms("2023-03-24T12:15:00"), "15m"
    )
    assert q5_gap["next"]["next_open_time_ms"] == _ms("2023-03-24T12:30:00")
    assert q5_gap["next"]["available"] is False
    assert q5_gap["condition_eligible"] is False
    assert q5_gap["candle_direction_eligible"] is False
