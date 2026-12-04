"""Frozen V1 numeric + version bundle for PIP-001 Label Spec Freeze."""

from __future__ import annotations

from dataclasses import dataclass

FREEZE_POLICY_VERSION = "pip001_label_spec_freeze_v1.0.0-20261204"
PROPOSAL_POLICY_VERSION = "pip001_proposal_v0.1.0"
OPPORTUNITY_POLICY_VERSION = "pip001_opportunity_v0.1.0"
SCORER_VERSION = "pip001_scorer_d5_5plus1_v0.1.0"
FILL_ASSUMPTION_VERSION = "pip001_fill_l1_touch_v0.1.0"
EVENT_ORDERING_VERSION = "pip001_event_order_v0.1.1"

BPS = 1e-4


@dataclass(frozen=True)
class V1Policy:
    """Immutable V1 opportunity management + cost + fill assumptions (D2)."""

    freshness_max_ms: int = 2_000
    q_policy: float = 0.001
    target_bps: float = 20.0
    stop_bps: float = 30.0
    trail_activate_bps: float = 15.0
    trail_distance_bps: float = 10.0
    expiry_ms: int = 900_000
    fee_bps_per_leg: float = 5.0
    slip_bps_per_leg: float = 1.0
    other: float = 0.0
    full_fill_or_reject: bool = True
    stop_before_target_same_event: bool = True

    freeze_policy_version: str = FREEZE_POLICY_VERSION
    proposal_policy_version: str = PROPOSAL_POLICY_VERSION
    opportunity_policy_version: str = OPPORTUNITY_POLICY_VERSION
    scorer_version: str = SCORER_VERSION
    fill_assumption_version: str = FILL_ASSUMPTION_VERSION
    event_ordering_version: str = EVENT_ORDERING_VERSION

    def version_bundle(self, dataset_slice_hash: str | None = None) -> dict[str, str | None]:
        return {
            "freeze_policy_version": self.freeze_policy_version,
            "proposal_policy_version": self.proposal_policy_version,
            "opportunity_policy_version": self.opportunity_policy_version,
            "scorer_version": self.scorer_version,
            "fill_assumption_version": self.fill_assumption_version,
            "event_ordering_version": self.event_ordering_version,
            "dataset_slice_hash": dataset_slice_hash,
        }
