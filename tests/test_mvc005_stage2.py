"""Synthetic fixtures for MVC-005 Stage 2 helpers.

No historical archive scoring.
Rules: .cursor/rules/chronosentiment-core.mdc
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.mvc005.calendar_aggregate import MINUTE_MS, build_slot_ledger, ledger_by_open  # noqa: E402
from research.mvc005.stage2_stats import (  # noqa: E402
    bowley_skew,
    condition_run_lengths,
    day_block_bootstrap_median,
    day_refit_tail_thresholds,
    next_bar_outcomes,
    q5_next_eligibility,
)
from research.mvc005.synthetic_eligibility import origin_uses_only_completed_bar, q5_lookup  # noqa: E402


def _bar(open_, close, volume=10.0, taker=6.0, high=None, low=None):
    return pd.Series(
        {
            "open": open_,
            "high": high if high is not None else max(open_, close) + 1.0,
            "low": low if low is not None else min(open_, close) - 1.0,
            "close": close,
            "volume": volume,
            "n_trades": 4.0,
            "taker_buy_base": taker,
        }
    )


def test_origin_classification_ignores_next_bar_outcomes():
    origin = _bar(100.0, 101.0, taker=4.0)  # green, sell
    nxt = _bar(101.0, 90.0, taker=9.0)
    clf = origin_uses_only_completed_bar(origin, nxt)
    assert clf["condition"] == "G+S"


def test_next_bar_return_uses_next_open_close_only():
    out = next_bar_outcomes(100.0, 110.0, 200.0, 210.0, 190.0, 220.0, 0.02, 0.01, 50.0)
    assert abs(out["r"] - np.log(220.0 / 200.0)) < 1e-12
    assert abs(out["rng"] - ((210.0 - 190.0) / 200.0 * 1e4)) < 1e-12
    assert abs(out["z_r"] - out["r"] / 0.01) < 1e-12
    assert abs(out["z_rho"] - out["rng"] / 50.0) < 1e-12
    unscored = next_bar_outcomes(100.0, 110.0, 200.0, 210.0, 190.0, 220.0, 0.02, 0.0, 50.0)
    assert not np.isfinite(unscored["z_r"])
    assert np.isfinite(unscored["z_rho"])


def test_tail_threshold_is_prior_only_and_day_refit():
    # 40 prior outcomes before day 2, then a huge same-day outcome that must not move day-2 thresholds.
    day1 = int(pd.Timestamp("2024-01-01T00:00:00Z").timestamp() * 1000)
    day2 = int(pd.Timestamp("2024-01-02T00:00:00Z").timestamp() * 1000)
    z = []
    outcome_opens = []
    origin_opens = []
    for i in range(40):
        origin_opens.append(day1 + i * 15 * MINUTE_MS)
        outcome_opens.append(day1 + (i + 1) * 15 * MINUTE_MS)
        z.append(0.1 * (i + 1))
    # origin on day 2
    origin_opens.append(day2)
    outcome_opens.append(day2 + 15 * MINUTE_MS)
    z.append(1000.0)
    thr = day_refit_tail_thresholds(np.array(z), np.array(outcome_opens), np.array(origin_opens), min_obs=30)
    assert np.isfinite(thr["p95"][-1])
    assert thr["p95"][-1] < 10.0
    # first origins on day 1 have no prior completed history before day 1
    assert not np.isfinite(thr["p95"][0])


def test_q5_green_balanced_flow_is_direction_eligible_only():
    nxt = _bar(100.0, 101.0, volume=10.0, taker=5.0)  # green, I=0
    elig = q5_next_eligibility(nxt, True)
    assert elig["condition_eligible"] is False
    assert elig["exclusion_condition"] == "balanced_flow"
    assert elig["direction_eligible"] is True
    assert elig["next_direction"] == "green"


def test_q5_does_not_skip_missing_scheduled_interval():
    rows = []
    start = int(pd.Timestamp("2024-01-01T00:00:00Z").timestamp() * 1000)
    # two complete 15m bars, then a gap, then a later complete bar
    for slot, nmin in ((0, 15), (1, 15), (3, 15)):
        for m in range(nmin):
            t = start + (slot * 15 + m) * MINUTE_MS
            rows.append(
                {
                    "open_time_ms": t,
                    "open": 100.0,
                    "high": 101.0,
                    "low": 99.0,
                    "close": 100.5,
                    "volume": 1.0,
                    "n_trades": 2,
                    "taker_buy_base": 0.6,
                }
            )
    df = pd.DataFrame(rows)
    ledger, complete, _ = build_slot_ledger(df, "15m", range_start_ms=start, range_end_ms=start + 4 * 15 * MINUTE_MS - MINUTE_MS)
    lookup = q5_lookup(ledger_by_open(ledger), complete, start + 15 * MINUTE_MS, "15m")
    assert lookup["next"]["available"] is False
    assert lookup["condition_eligible"] is False
    assert lookup["candle_direction_eligible"] is False
    assert lookup["next"]["next_open_time_ms"] == start + 30 * MINUTE_MS


def test_run_length_ends_on_gap_or_condition_change():
    step = 15 * MINUTE_MS
    opens = [0, step, 2 * step, 4 * step, 5 * step]
    conditions = ["G+S", "G+S", "R+B", "G+S", "G+S"]
    eligible = [True, True, True, True, True]
    runs = condition_run_lengths(opens, conditions, eligible, "15m")
    assert runs["G+S"] == [2, 2]
    assert runs["R+B"] == [1]


def test_bowley_and_day_block_median_seed():
    vals = np.array([1.0, 2.0, 3.0, 4.0, 100.0])
    skew = bowley_skew(vals)
    assert skew is not None
    days = np.array([1, 1, 2, 2, 3])
    mask = np.ones(5, dtype=bool)
    a = day_block_bootstrap_median(vals, days, mask, n_boot=20, seed=42)
    b = day_block_bootstrap_median(vals, days, mask, n_boot=20, seed=42)
    assert a["point"] == b["point"]
    assert a["ci90_lo"] == b["ci90_lo"]
    assert a["block"] == "utc_calendar_day"
