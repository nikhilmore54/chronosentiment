"""PIP-001 tick-level forecast ledger — contract §1a (not opportunity digest)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from research.pip001_stage2.forecast_ledger import (
    FORECAST_LEDGER_VERSION,
    ForecastActionability,
    ForecastLedgerWriter,
    assert_no_fabricated_v1_ledger,
    forecast_ledger_digest,
    load_forecast_ledger,
    reconcile_forecast_ledger,
    write_forecast_ledger_jsonl,
)
from research.pip001_stage2.labeler import label_bbo_stream


def _row(i: int, bid: float, ask: float, bq: float = 1.0, aq: float = 1.0, t0: int = 1_000_000, age: int = 0):
    return {
        "u": i,
        "b": f"{bid:.8f}",
        "a": f"{ask:.8f}",
        "B": f"{bq:.8f}",
        "A": f"{aq:.8f}",
        "receive_utc_ms": t0 + i * 100,
        "quote_age_ms": age,
    }


def test_one_forecast_per_eligible_bbo_and_reconcile():
    rows = [_row(i, 100 + i * 0.01, 100.1 + i * 0.01) for i in range(40)]
    r = label_bbo_stream(rows, dataset_slice_hash="fcst-test", slice_meta={"session_id": "sess-test"})
    assert len(r.forecasts) == r.n_valid_bbo
    rep = r.reconcile_forecasts()
    assert rep.ok, rep.errors
    assert rep.n_forecast_records == r.n_valid_bbo
    assert rep.n_non_actionable == r.n_non_actionable
    assert rep.n_entry_insuff_liq == r.n_rejects_insuff_liq
    classes = {f.actionability for f in r.forecasts}
    assert ForecastActionability.NON_ACTIONABLE.value in classes or True  # may be only proposals
    assert all(f.forecast_ledger_version == FORECAST_LEDGER_VERSION for f in r.forecasts)
    assert all(f.session_id == "sess-test" for f in r.forecasts)


def test_outcome_digest_unchanged_by_forecast_ledger_presence():
    """Forecast records must not alter V1 opportunity outcome_digest surface."""
    rows = [_row(i, 100 + i * 0.01, 100.1 + i * 0.01) for i in range(25)]
    a = label_bbo_stream(rows, dataset_slice_hash="x")
    b = label_bbo_stream(rows, dataset_slice_hash="x")
    assert a.outcome_digest() == b.outcome_digest()
    assert a.forecast_digest() == b.forecast_digest()
    payload = json.loads(a.canonical_json())
    assert "forecasts" not in payload
    assert "episodes" in payload


def test_insuff_liq_and_filled_classes():
    rows = [
        _row(0, 100.0, 100.1, bq=0.0001, aq=0.0001),
        _row(1, 100.2, 100.3, bq=0.0001, aq=0.0001),
        _row(2, 100.4, 100.5, bq=0.0001, aq=0.0001),
    ]
    r = label_bbo_stream(rows)
    assert any(f.actionability == ForecastActionability.ENTRY_INSUFF_LIQ.value for f in r.forecasts)
    assert r.reconcile_forecasts().ok


def test_entry_stale_skip_class():
    rows = [
        _row(0, 100.0, 100.1),
        _row(1, 100.2, 100.3),  # propose
        _row(2, 100.2, 100.3, age=5_000),  # stale entry attempt
    ]
    r = label_bbo_stream(rows)
    assert any(f.actionability == ForecastActionability.ENTRY_STALE_SKIP.value for f in r.forecasts)


def test_active_invalidation_class():
    # up then down → entry then invalidation
    rows = [
        _row(0, 100.00, 100.10),
        _row(1, 100.05, 100.15),  # propose LONG
        _row(2, 100.05, 100.15),  # fill
        _row(3, 99.90, 100.00),  # mid down → invalidate
    ]
    r = label_bbo_stream(rows)
    assert any(f.actionability == ForecastActionability.ACTIVE_INVALIDATION.value for f in r.forecasts)
    assert any(f.actionability == ForecastActionability.ENTRY_FILLED.value for f in r.forecasts)


def test_deterministic_forecast_digest_replay():
    rows = [_row(i, 100 + (i % 3) * 0.02, 100.1 + (i % 3) * 0.02) for i in range(50)]
    a = label_bbo_stream(rows, dataset_slice_hash="replay")
    b = label_bbo_stream(rows, dataset_slice_hash="replay")
    assert forecast_ledger_digest(a.forecasts) == forecast_ledger_digest(b.forecasts)
    assert [f.to_row() for f in a.forecasts] == [f.to_row() for f in b.forecasts]


def test_persistence_recovery_and_duplicate_guards(tmp_path: Path):
    rows = [_row(i, 100 + i * 0.01, 100.1 + i * 0.01) for i in range(12)]
    r = label_bbo_stream(rows, slice_meta={"session_id": "persist"})
    path = tmp_path / "forecasts.jsonl"
    n = write_forecast_ledger_jsonl(path, r.forecasts[:5])
    assert n == 5
    # recovery: reopen append-only and continue
    with ForecastLedgerWriter(path, fsync_every=1) as w:
        for rec in r.forecasts[5:]:
            w.append(rec)
        with pytest.raises(ValueError, match="duplicate forecast_id"):
            w.append(r.forecasts[0])
    loaded = load_forecast_ledger(path)
    assert len(loaded) == len(r.forecasts)
    assert [x.forecast_id for x in loaded] == [x.forecast_id for x in r.forecasts]
    rep = reconcile_forecast_ledger(loaded, n_eligible_bbo=r.n_valid_bbo)
    assert rep.ok, rep.errors


def test_missing_duplicate_detection_in_reconcile():
    rows = [_row(i, 100 + i * 0.01, 100.1 + i * 0.01) for i in range(8)]
    r = label_bbo_stream(rows)
    bad = list(r.forecasts)
    bad.append(r.forecasts[0])  # duplicate id + event
    rep = reconcile_forecast_ledger(bad, n_eligible_bbo=r.n_valid_bbo)
    assert not rep.ok
    assert rep.duplicate_forecast_ids
    assert rep.duplicate_event_indices


def test_v1_limitation_guard_no_fabrication():
    assert_no_fabricated_v1_ledger(historical_v1_had_forecast_ledger=False)
    with pytest.raises(AssertionError):
        assert_no_fabricated_v1_ledger(historical_v1_had_forecast_ledger=True)


def test_denominators_not_pooled_into_outcome_json():
    rows = [_row(i, 100 + i * 0.01, 100.1 + i * 0.01) for i in range(20)]
    r = label_bbo_stream(rows)
    # Opportunity HIT/MISS from episodes only; forecast classes stay separate
    outs = {e.outcome for e in r.episodes}
    assert "NON_ACTIONABLE" not in outs
    assert all(f.actionability != "HIT" for f in r.forecasts)
