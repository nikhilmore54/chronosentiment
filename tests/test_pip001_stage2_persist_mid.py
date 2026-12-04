"""Tests for pip001_proposal_v0.2.0-candidate_persist_mid (proposal-side only)."""

from __future__ import annotations

from research.pip001_stage2.forecast_ledger import ForecastActionability
from research.pip001_stage2.labeler import label_bbo_stream
from research.pip001_stage2.policy import (
    FREEZE_POLICY_VERSION,
    PROPOSAL_PERSIST_MID_VERSION,
    PROPOSAL_POLICY_VERSION,
    V1Policy,
    persist_mid_candidate_policy,
)
from research.pip001_stage2.proposal import PersistMidTracker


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


def test_v1_digest_unchanged_with_persist_tracker_path():
    rows = [_row(i, 100 + i * 0.01, 100.1 + i * 0.01) for i in range(30)]
    a = label_bbo_stream(rows, dataset_slice_hash="x")
    b = label_bbo_stream(rows, dataset_slice_hash="x", policy=V1Policy())
    assert a.outcome_digest() == b.outcome_digest()
    assert a.versions["proposal_policy_version"] == PROPOSAL_POLICY_VERSION
    assert "proposal_persist_n" not in a.versions


def test_persist_mid_requires_n_consecutive_before_arm():
    # Monotone up: V1 arms on first up tick; persist_n=3 arms on 3rd consecutive up.
    rows = [_row(i, 100 + i * 0.01, 100.1 + i * 0.01) for i in range(6)]
    v1 = label_bbo_stream(rows, policy=V1Policy())
    cand = label_bbo_stream(rows, policy=persist_mid_candidate_policy(persist_n=3))
    v1_props = [f for f in v1.forecasts if f.actionability == ForecastActionability.ACTIONABLE_PROPOSAL.value]
    c_props = [f for f in cand.forecasts if f.actionability == ForecastActionability.ACTIONABLE_PROPOSAL.value]
    assert len(v1_props) >= 1
    assert len(c_props) >= 1
    assert c_props[0].event_index > v1_props[0].event_index
    assert cand.versions["proposal_policy_version"] == PROPOSAL_PERSIST_MID_VERSION
    assert cand.versions["freeze_policy_version"] == FREEZE_POLICY_VERSION
    assert cand.versions["proposal_persist_n"] == "3"


def test_persist_mid_resets_on_flip():
    tr = PersistMidTracker(persist_n=3)
    assert not tr.observe(100.0, 100.1).arm  # LONG 1
    assert not tr.observe(100.1, 100.2).arm  # LONG 2
    d = tr.observe(100.2, 100.0)  # flip SHORT — streak resets to 1
    assert not d.arm
    assert d.streak == 1
    assert d.direction == "SHORT"


def test_persist_mid_reduces_flip_churn_vs_v1():
    # Alternating mids: V1 invalidates constantly; persist_n=5 rarely arms.
    rows = []
    for i in range(40):
        if i % 2 == 0:
            rows.append(_row(i, 100.00, 100.10))
        else:
            rows.append(_row(i, 100.05, 100.15))
    v1 = label_bbo_stream(rows, policy=V1Policy())
    cand = label_bbo_stream(rows, policy=persist_mid_candidate_policy(persist_n=5))
    v1_inv = sum(1 for e in v1.episodes if e.reason == "INVALIDATION")
    c_inv = sum(1 for e in cand.episodes if e.reason == "INVALIDATION")
    c_props = sum(
        1 for f in cand.forecasts if f.actionability == ForecastActionability.ACTIONABLE_PROPOSAL.value
    )
    assert v1_inv > c_inv
    assert c_props == 0  # never 5 consecutive same-sign on pure alternation
    assert cand.reconcile_forecasts().ok
    assert cand.n_valid_bbo == len(cand.forecasts)


def test_freeze_barriers_identical_on_candidate_policy():
    p = persist_mid_candidate_policy(persist_n=5)
    v = V1Policy()
    assert p.target_bps == v.target_bps
    assert p.stop_bps == v.stop_bps
    assert p.trail_activate_bps == v.trail_activate_bps
    assert p.trail_distance_bps == v.trail_distance_bps
    assert p.expiry_ms == v.expiry_ms
    assert p.fee_bps_per_leg == v.fee_bps_per_leg
    assert p.slip_bps_per_leg == v.slip_bps_per_leg
    assert p.freeze_policy_version == FREEZE_POLICY_VERSION
