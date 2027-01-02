"""MVC-005 Packet 2: synthetic-fixture validation of remaining locked methodology.

No historical condition labels, frequencies, activity characterization,
Stage 1, Stage 2, or archive scoring.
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

from research.mvc005.calendar_aggregate import MINUTE_MS, build_slot_ledger, ledger_by_open  # noqa: E402
from research.mvc005.synthetic_eligibility import (  # noqa: E402
    classify_completed_bar,
    q5_lookup,
)
from research.mvc005.synthetic_methodology import (  # noqa: E402
    BOOT_B,
    BOOT_SEED,
    DECLARED_WINDOWS,
    N_MIN_15M,
    N_MIN_1H,
    activity_baselines,
    clip_origins_to_window,
    day_block_bootstrap_mean_ci,
    expanding_median_baseline,
    expanding_terciles,
    n_min_for_horizon,
    utc_day_codes,
)


def _ms(iso: str) -> int:
    return int(pd.Timestamp(iso, tz="UTC").timestamp() * 1000)


def _bar(open_, close, volume, taker, open_time_ms=0) -> pd.Series:
    return pd.Series(
        {
            "open_time_ms": open_time_ms,
            "open": open_,
            "close": close,
            "high": max(float(open_) if np.isfinite(open_) else 1.0, float(close) if np.isfinite(close) else 1.0) + 0.1,
            "low": min(float(open_) if np.isfinite(open_) else 1.0, float(close) if np.isfinite(close) else 1.0) - 0.1,
            "volume": volume,
            "taker_buy_base": taker,
            "n_trades": 10,
        }
    )


def test_qc_invalid_volume_section_3b_cases():
    """Every predeclared §3b invalid-volume / invalid-flow condition stays out of the four conditions."""

    def _assert_invalid(volume, taker, label):
        out = classify_completed_bar(_bar(100.0, 101.0, volume, taker))
        assert out["flow"] == "invalid", label
        assert out["condition"] is None, label
        assert out["eligible_four_condition"] is False, label
        assert not np.isfinite(out["I"]), label

    _assert_invalid(None, 5.0, "missing volume")
    _assert_invalid(np.nan, 5.0, "non-finite volume nan")
    _assert_invalid(np.inf, 5.0, "non-finite volume inf")
    _assert_invalid(10.0, None, "missing taker_buy_base")
    _assert_invalid(10.0, np.nan, "non-finite taker_buy_base nan")
    _assert_invalid(10.0, np.inf, "non-finite taker_buy_base inf")
    _assert_invalid(10.0, -1.0, "negative taker_buy_base")
    _assert_invalid(0.0, 0.0, "zero volume")
    _assert_invalid(-4.0, 0.0, "negative volume")
    _assert_invalid(10.0, 11.0, "taker_buy_base greater than volume")


def test_qc_invalid_candle_stays_out_of_four_conditions():
    missing_open = classify_completed_bar(_bar(np.nan, 101.0, 10.0, 8.0))
    assert missing_open["direction"] == "invalid_candle"
    assert missing_open["condition"] is None
    assert missing_open["eligible_four_condition"] is False
    nonfinite_close = classify_completed_bar(_bar(100.0, np.inf, 10.0, 8.0))
    assert nonfinite_close["direction"] == "invalid_candle"
    assert nonfinite_close["condition"] is None


def test_activity_prior_only_expanding_median_and_utc_day_refit():
    # Two UTC days, three bars on day 1 and two on day 2.
    opens = [
        _ms("2024-11-01T00:00:00Z"),
        _ms("2024-11-01T00:15:00Z"),
        _ms("2024-11-01T00:30:00Z"),
        _ms("2024-11-02T00:00:00Z"),
        _ms("2024-11-02T00:15:00Z"),
    ]
    days = utc_day_codes(opens)
    x = np.array([10.0, 20.0, 30.0, 100.0, 200.0])
    base = expanding_median_baseline(x, days, min_obs=2)
    # First day: fewer than min_obs prior observations at day start → unavailable all day.
    assert np.isnan(base[0]) and np.isnan(base[1]) and np.isnan(base[2])
    # Day 2 freezes median of strictly earlier-day observations [10, 20, 30] = 20.
    assert base[3] == pytest.approx(20.0)
    assert base[4] == pytest.approx(20.0)
    # Same-day later value 100 must not update the day-2 baseline.
    assert base[4] != pytest.approx(np.median([10.0, 20.0, 30.0, 100.0]))
    # Current bar is not in its own baseline: first bar of day 1 cannot use 10.
    assert np.isnan(base[0])


def test_activity_nmin_constants_and_unavailable_below_minimum():
    assert n_min_for_horizon("15m") == N_MIN_15M == 50
    assert n_min_for_horizon("1h") == N_MIN_1H == 30
    # 49 prior observations on a new day: still unavailable for 15m n_min.
    day1 = [_ms("2024-11-01T00:00:00Z") + i * 15 * MINUTE_MS for i in range(49)]
    day2 = [_ms("2024-11-02T00:00:00Z")]
    opens = day1 + day2
    x = np.arange(1.0, 51.0)
    base = expanding_median_baseline(x, utc_day_codes(opens), min_obs=N_MIN_15M)
    assert np.isnan(base[-1])
    # 50 prior observations: available.
    day1_ok = [_ms("2024-11-01T00:00:00Z") + i * 15 * MINUTE_MS for i in range(50)]
    opens_ok = day1_ok + day2
    x_ok = np.arange(1.0, 52.0)
    base_ok = expanding_median_baseline(x_ok, utc_day_codes(opens_ok), min_obs=N_MIN_15M)
    assert base_ok[-1] == pytest.approx(float(np.median(np.arange(1.0, 51.0))))
    # 1h: 24 bars per UTC day, so n_min=30 cannot be reached from a single prior day.
    # After one prior day (24 < 30) the next day's baseline is unavailable.
    # After two prior days (48 >= 30) the following day's baseline is the median of those 48.
    h1_day1 = [_ms("2024-11-01T00:00:00Z") + i * 60 * MINUTE_MS for i in range(24)]
    h1_day2_first = [_ms("2024-11-02T00:00:00Z")]
    x_day1 = np.arange(1.0, 25.0)
    assert np.isnan(
        expanding_median_baseline(
            np.concatenate([x_day1, np.array([99.0])]),
            utc_day_codes(h1_day1 + h1_day2_first),
            min_obs=N_MIN_1H,
        )[-1]
    )
    h1_two_days = h1_day1 + [_ms("2024-11-02T00:00:00Z") + i * 60 * MINUTE_MS for i in range(24)]
    h1_day3_first = [_ms("2024-11-03T00:00:00Z")]
    x_two = np.arange(1.0, 49.0)
    base_h = expanding_median_baseline(
        np.concatenate([x_two, np.array([99.0])]),
        utc_day_codes(h1_two_days + h1_day3_first),
        min_obs=N_MIN_1H,
    )
    assert base_h[-1] == pytest.approx(float(np.median(x_two)))


def test_activity_relative_ratios_and_avpt_prior_filter():
    opens = [_ms("2024-11-01T00:00:00Z") + i * 15 * MINUTE_MS for i in range(3)]
    opens += [_ms("2024-11-02T00:00:00Z"), _ms("2024-11-02T00:15:00Z")]
    days = utc_day_codes(opens)
    volume = np.array([10.0, 20.0, 30.0, 40.0, 0.0])
    n_trades = np.array([2.0, 0.0, 5.0, 8.0, 1.0])
    out = activity_baselines(volume, n_trades, days, min_obs=2)
    # Day 2 V_bar is the median of day-1 finite volumes.
    assert out["V_bar"][3] == pytest.approx(float(np.median([10.0, 20.0, 30.0])))
    assert out["R_vol"][3] == pytest.approx(40.0 / out["V_bar"][3])
    assert np.isnan(out["R_vol"][4])  # volume <= 0 is invalid; no epsilon
    # A_bar uses only prior bars with n_trades > 0 and finite avpt.
    # Day-1 avpt values: 5.0, unavailable (n_trades=0), 6.0.
    assert np.isnan(out["avpt"][1])
    assert out["A_bar"][3] == pytest.approx(float(np.median([5.0, 6.0])))
    assert out["R_avpt"][3] == pytest.approx((40.0 / 8.0) / out["A_bar"][3])


def test_activity_n_bar_and_r_n_hand_values():
    # Day-1 n_trades 4, 6, 10 → median 6. Day-2 first bar n_trades 12 → R_n = 2.
    opens = [_ms("2024-11-01T00:00:00Z") + i * 15 * MINUTE_MS for i in range(3)]
    opens += [_ms("2024-11-02T00:00:00Z"), _ms("2024-11-02T00:15:00Z")]
    days = utc_day_codes(opens)
    volume = np.array([8.0, 12.0, 20.0, 24.0, 10.0])
    n_trades = np.array([4.0, 6.0, 10.0, 12.0, 0.0])
    out = activity_baselines(volume, n_trades, days, min_obs=3)
    assert out["N_bar"][3] == pytest.approx(6.0)
    assert out["N_bar"][4] == pytest.approx(6.0)  # same-day later bar does not refit
    assert out["R_n"][3] == pytest.approx(12.0 / 6.0)
    assert np.isnan(out["R_n"][4])  # n_trades <= 0 → invalid; no epsilon
    # Current bar is not in its own baseline.
    assert np.isnan(out["N_bar"][0])


def test_activity_terciles_prior_only_p33_p67_and_min_obs():
    # Construct prior values so P33/P67 are known, then check day-refit freeze.
    day1_vals = np.array([1.0, 2.0, 3.0, 4.0, 5.0, 6.0], dtype=float)
    opens = [_ms("2024-11-01T00:00:00Z") + i * 15 * MINUTE_MS for i in range(len(day1_vals))]
    day2_vals = np.array([1.0, 3.5, 6.0], dtype=float)
    opens += [_ms("2024-11-02T00:00:00Z") + i * 15 * MINUTE_MS for i in range(len(day2_vals))]
    values = np.concatenate([day1_vals, day2_vals])
    days = utc_day_codes(opens)
    lab, p33, p67 = expanding_terciles(values, days, min_obs=6)
    # Day 1 starts with zero prior observations → unavailable.
    assert np.all(lab[:6] == -1)
    assert np.all(~np.isfinite(p33[:6]))
    expected_p33 = float(np.quantile(day1_vals, 0.33))
    expected_p67 = float(np.quantile(day1_vals, 0.67))
    assert p33[6] == pytest.approx(expected_p33)
    assert p67[6] == pytest.approx(expected_p67)
    # Frozen for the rest of day 2: later same-day values do not move thresholds.
    assert p33[7] == pytest.approx(expected_p33)
    assert p67[8] == pytest.approx(expected_p67)
    assert lab[6] == 0  # 1.0 <= P33
    assert lab[7] == 1
    assert lab[8] == 2  # 6.0 >= P67
    # Below min_obs on a later day remains unavailable.
    lab_thin, _, _ = expanding_terciles(values, days, min_obs=7)
    assert np.all(lab_thin[6:] == -1)


def test_q5_four_condition_eligibility_and_direction_independent_of_flow():
    df_src_start = "2024-11-01T12:00:00Z"
    # origin + next: four-condition next bar is eligible for both transitions.
    def _ledger_pair(next_open, next_close, next_vol, next_taker):
        start = _ms(df_src_start)
        rows = []
        for i in range(30):
            rows.append(
                {
                    "open_time_ms": start + i * MINUTE_MS,
                    "open": 100.0,
                    "high": 101.5,
                    "low": 99.5,
                    "close": 101.0,
                    "volume": 10.0,
                    "taker_buy_base": 2.0,
                    "n_trades": 4,
                }
            )
        df = pd.DataFrame(rows)
        df.loc[15:, "open"] = next_open
        df.loc[15:, "close"] = next_close
        df.loc[15:, "high"] = max(next_open, next_close) + 0.5
        df.loc[15:, "low"] = min(next_open, next_close) - 0.5
        df.loc[15:, "volume"] = next_vol
        df.loc[15:, "taker_buy_base"] = next_taker
        ledger, bars, _ = build_slot_ledger(df, "15m")
        return q5_lookup(ledger_by_open(ledger), bars, int(bars.iloc[0]["open_time_ms"]), "15m")

    gb = _ledger_pair(101.0, 102.0, 10.0, 8.0)  # G+B
    assert gb["next_classification"]["condition"] == "G+B"
    assert gb["condition_eligible"] is True
    assert gb["candle_direction_eligible"] is True

    gs = _ledger_pair(101.0, 102.0, 10.0, 2.0)  # G+S
    assert gs["next_classification"]["condition"] == "G+S"
    assert gs["condition_eligible"] is True

    rs = _ledger_pair(102.0, 101.0, 10.0, 2.0)  # R+S
    assert rs["next_classification"]["condition"] == "R+S"
    assert rs["condition_eligible"] is True

    rb = _ledger_pair(102.0, 101.0, 10.0, 8.0)  # R+B
    assert rb["next_classification"]["condition"] == "R+B"
    assert rb["condition_eligible"] is True

    # Doji next bar: excluded from both transition denominators.
    doji = _ledger_pair(101.0, 101.0, 10.0, 8.0)
    assert doji["next_classification"]["direction"] == "doji"
    assert doji["condition_eligible"] is False
    assert doji["candle_direction_eligible"] is False

    # Green next bar with invalid volume: condition ineligible, direction eligible.
    invalid_flow = _ledger_pair(101.0, 102.0, 0.0, 0.0)
    assert invalid_flow["next_classification"]["direction"] == "green"
    assert invalid_flow["next_classification"]["flow"] == "invalid"
    assert invalid_flow["condition_eligible"] is False
    assert invalid_flow["candle_direction_eligible"] is True


def test_window_clip_half_open_boundaries_and_zero_outside_origins():
    lo, hi = DECLARED_WINDOWS["previously-examined-historical"]
    origins = [
        _ms("2022-10-31T23:45:00Z"),  # burn day, forbidden scored origin
        _ms("2022-11-01T00:00:00Z"),  # lo inclusive
        _ms("2022-11-01T00:15:00Z"),
        _ms("2023-10-31T23:45:00Z"),  # last origin whose t+1 is at hi for 15m
        _ms("2023-11-01T00:00:00Z"),  # hi exclusive
    ]
    clipped = clip_origins_to_window(origins, lo, hi)
    assert clipped["inside_mask"].tolist() == [False, True, True, True, False]
    assert clipped["n_inside"] == 3
    assert clipped["lo_inclusive"] is True
    assert clipped["hi_exclusive"] is True
    # After applying the clip, remaining origins have zero out-of-window members.
    kept = [o for o, m in zip(origins, clipped["inside_mask"]) if m]
    reclip = clip_origins_to_window(kept, lo, hi)
    assert reclip["n_outside"] == 0
    assert _ms("2022-10-31T23:45:00Z") not in kept
    assert _ms("2023-11-01T00:00:00Z") not in kept

    # Every declared window is half-open on the same synthetic boundary pattern.
    for name, (wlo, whi) in DECLARED_WINDOWS.items():
        sample = [_ms(wlo) - MINUTE_MS, _ms(wlo), _ms(whi) - MINUTE_MS, _ms(whi)]
        c = clip_origins_to_window(sample, wlo, whi)
        assert c["inside_mask"].tolist() == [False, True, True, False], name
        kept_w = [o for o, m in zip(sample, c["inside_mask"]) if m]
        assert clip_origins_to_window(kept_w, wlo, whi)["n_outside"] == 0


def _independent_day_block_means(values, days, n_boot, seed):
    values = np.asarray(values, dtype=float)
    days = np.asarray(days)
    uniq = list(pd.unique(days))
    groups = [values[days == d] for d in uniq]
    rng = np.random.default_rng(seed)
    stats = []
    nd = len(groups)
    for _ in range(n_boot):
        idx = rng.integers(0, nd, size=nd)
        sample = np.concatenate([groups[i] for i in idx])
        stats.append(float(np.mean(sample)))
    return stats


def _independent_bar_block_means(values, n_boot, seed):
    values = np.asarray(values, dtype=float)
    rng = np.random.default_rng(seed)
    stats = []
    n = len(values)
    for _ in range(n_boot):
        idx = rng.integers(0, n, size=n)
        stats.append(float(np.mean(values[idx])))
    return stats


def test_bootstrap_seed_42_500_day_blocks_90_percent():
    assert BOOT_B == 500
    assert BOOT_SEED == 42
    # Unequal UTC-day blocks. Day sums/sizes: 3/3, 0/2, 2/1. Total origins = 6.
    # A bar-level resample of these six values always has length 6, so every mean is k/6.
    # A day-block resample can change the pooled length, so some means are not k/6
    # (for example two copies of the size-3 day plus the size-2 day → mean 0.75).
    values = np.array([1.0, 1.0, 1.0, 0.0, 0.0, 2.0])
    days = utc_day_codes(
        [
            _ms("2024-11-01T00:00:00Z"),
            _ms("2024-11-01T00:15:00Z"),
            _ms("2024-11-01T00:30:00Z"),
            _ms("2024-11-02T00:00:00Z"),
            _ms("2024-11-02T00:15:00Z"),
            _ms("2024-11-03T00:00:00Z"),
        ]
    )
    a = day_block_bootstrap_mean_ci(values, days)
    b = day_block_bootstrap_mean_ci(values, days)
    assert a["n_boot"] == 500
    assert a["n_replicates"] == 500
    assert a["seed"] == 42
    assert a["block"] == "utc_calendar_day"
    assert a["ci_quantiles"] == (0.05, 0.95)
    assert a["replicates"] == b["replicates"]
    assert a["ci90_lo"] == pytest.approx(b["ci90_lo"])
    assert a["ci90_hi"] == pytest.approx(b["ci90_hi"])
    expected_lo, expected_hi = np.quantile(np.asarray(a["replicates"]), [0.05, 0.95])
    assert a["ci90_lo"] == pytest.approx(float(expected_lo))
    assert a["ci90_hi"] == pytest.approx(float(expected_hi))
    other = day_block_bootstrap_mean_ci(values, days, seed=43)
    assert other["replicates"] != a["replicates"]

    day_ref = _independent_day_block_means(values, days, n_boot=500, seed=42)
    bar_ref = _independent_bar_block_means(values, n_boot=500, seed=42)
    assert a["replicates"] == day_ref
    assert a["replicates"] != bar_ref
    # At least one replicate mean is impossible for a length-6 bar resample of this fixture.
    assert any(abs(stat * 6 - round(stat * 6)) > 1e-9 for stat in a["replicates"])
    assert all(abs(stat * 6 - round(stat * 6)) < 1e-9 for stat in bar_ref)
