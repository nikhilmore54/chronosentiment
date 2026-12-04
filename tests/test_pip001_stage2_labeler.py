"""Unit tests for PIP-001 Stage 2 V1 labeler (synthetic BBO; no T2 outcome tuning)."""

from __future__ import annotations

import json
from pathlib import Path

from research.pip001_stage2.labeler import label_bbo_stream
from research.pip001_stage2.policy import FREEZE_POLICY_VERSION, V1Policy


def _row(i: int, bid: float, ask: float, bq: float = 1.0, aq: float = 1.0, t0: int = 1_000_000):
    return {
        "u": i,
        "b": f"{bid:.8f}",
        "a": f"{ask:.8f}",
        "B": f"{bq:.8f}",
        "A": f"{aq:.8f}",
        "receive_utc_ms": t0 + i * 100,
        "quote_age_ms": 0,
    }


def test_versions_stamp_freeze_policy():
    rows = [_row(0, 100.0, 100.1), _row(1, 100.05, 100.15), _row(2, 100.2, 100.3)]
    r = label_bbo_stream(rows, dataset_slice_hash="abc")
    assert r.versions["freeze_policy_version"] == FREEZE_POLICY_VERSION
    assert r.versions["opportunity_policy_version"] == "pip001_opportunity_v0.1.0"
    assert r.versions["scorer_version"] == "pip001_scorer_d5_5plus1_v0.1.0"


def test_reproducibility_digest_stable():
    rows = [_row(i, 100 + i * 0.01, 100.1 + i * 0.01) for i in range(30)]
    a = label_bbo_stream(rows, dataset_slice_hash="x")
    b = label_bbo_stream(rows, dataset_slice_hash="x")
    assert a.outcome_digest() == b.outcome_digest()
    assert a.canonical_json() == b.canonical_json()


def test_insufficient_liquidity_not_dq():
    # q_tob < 0.001 → reject
    rows = [
        _row(0, 100.0, 100.1, bq=0.0001, aq=0.0001),
        _row(1, 100.2, 100.3, bq=0.0001, aq=0.0001),
        _row(2, 100.4, 100.5, bq=0.0001, aq=0.0001),
    ]
    r = label_bbo_stream(rows)
    outs = {e.outcome for e in r.episodes}
    assert "INSUFFICIENT_DISPLAYED_LIQUIDITY" in outs
    assert "DATA_QUALITY_DQ" not in outs


def test_right_censored_at_slice_end():
    # Rising mids → LONG pending → entry → still open at end
    rows = [_row(i, 100 + i * 0.001, 100.1 + i * 0.001) for i in range(5)]
    r = label_bbo_stream(rows, right_censor_at_end=True)
    assert any(e.outcome == "RIGHT_CENSORED" for e in r.episodes)


def test_target_hit_long_path():
    # Decision up, entry next, then bid reaches +20bps from entry ask
    rows = [
        _row(0, 100.00, 100.10),
        _row(1, 100.05, 100.15),  # mid up → propose LONG; no entry yet
        _row(2, 100.05, 100.15),  # entry on ask 100.15
    ]
    # Drive bid to target: entry ask 100.15 * 1.0020 ≈ 100.3503
    for i in range(3, 20):
        bid = 100.15 * (1.0 + 0.0020) + 0.01
        ask = bid + 0.1
        rows.append(_row(i, bid, ask))
    r = label_bbo_stream(rows)
    completed = [e for e in r.episodes if e.outcome in ("HIT", "MISS")]
    assert completed, r.episodes
    assert any(e.reason == "TARGET" for e in completed)


def test_fixture_file_repro(tmp_path: Path):
    fixture = Path("fixtures/pip001_stage2/synthetic_bbo_v1.jsonl")
    assert fixture.is_file()
    rows = [json.loads(line) for line in fixture.read_text().splitlines() if line.strip()]
    a = label_bbo_stream(rows, dataset_slice_hash="fixture")
    b = label_bbo_stream(rows, dataset_slice_hash="fixture")
    assert a.outcome_digest() == b.outcome_digest()
    out = tmp_path / "labels.json"
    out.write_text(a.canonical_json())
    assert FREEZE_POLICY_VERSION in out.read_text()
