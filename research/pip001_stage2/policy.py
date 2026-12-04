"""Frozen V1 numeric + version bundle for PIP-001 Label Spec Freeze."""

from __future__ import annotations

from dataclasses import dataclass

FREEZE_POLICY_VERSION = "pip001_label_spec_freeze_v1.0.0-20261204"
PROPOSAL_POLICY_VERSION = "pip001_proposal_v0.1.0"
PROPOSAL_PERSIST_MID_VERSION = "pip001_proposal_v0.2.0-candidate_persist_mid"
OPPORTUNITY_POLICY_VERSION = "pip001_opportunity_v0.1.0"
SCORER_VERSION = "pip001_scorer_d5_5plus1_v0.1.0"
FILL_ASSUMPTION_VERSION = "pip001_fill_l1_touch_v0.1.0"
EVENT_ORDERING_VERSION = "pip001_event_order_v0.1.1"

# Candidate defaults (proposal-side only; Freeze barriers unchanged)
PERSIST_MID_DEFAULT_N = 5
PERSIST_MID_DEFAULT_MIN_EXCURSION_BPS = 0.0

BPS = 1e-4


@dataclass(frozen=True)
class V1Policy:
    """Immutable V1 opportunity management + cost + fill assumptions (D2).

    Proposal selector knobs (`persist_n`, `min_mid_excursion_bps`) default to V1
    one-step mid-sign (persist_n=1). Candidate persist_mid overrides proposal
    version + knobs only — never Freeze target/stop/trail/expiry/costs.
    """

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

    # Proposal-side only (V1: persist_n=1 == naive mid-sign)
    persist_n: int = 1
    min_mid_excursion_bps: float = 0.0

    freeze_policy_version: str = FREEZE_POLICY_VERSION
    proposal_policy_version: str = PROPOSAL_POLICY_VERSION
    opportunity_policy_version: str = OPPORTUNITY_POLICY_VERSION
    scorer_version: str = SCORER_VERSION
    fill_assumption_version: str = FILL_ASSUMPTION_VERSION
    event_ordering_version: str = EVENT_ORDERING_VERSION

    def version_bundle(self, dataset_slice_hash: str | None = None) -> dict[str, str | None]:
        # V1 digest surface: same keys as Freeze runs when proposal is v0.1.0.
        out: dict[str, str | None] = {
            "freeze_policy_version": self.freeze_policy_version,
            "proposal_policy_version": self.proposal_policy_version,
            "opportunity_policy_version": self.opportunity_policy_version,
            "scorer_version": self.scorer_version,
            "fill_assumption_version": self.fill_assumption_version,
            "event_ordering_version": self.event_ordering_version,
            "dataset_slice_hash": dataset_slice_hash,
        }
        if self.proposal_policy_version != PROPOSAL_POLICY_VERSION:
            out["proposal_persist_n"] = str(self.persist_n)
            out["proposal_min_mid_excursion_bps"] = str(self.min_mid_excursion_bps)
        return out


def persist_mid_candidate_policy(
    *,
    persist_n: int = PERSIST_MID_DEFAULT_N,
    min_mid_excursion_bps: float = PERSIST_MID_DEFAULT_MIN_EXCURSION_BPS,
) -> V1Policy:
    """Freeze barriers + scorer unchanged; proposal selector = persist_mid candidate."""
    if persist_n < 1:
        raise ValueError("persist_n must be >= 1")
    if min_mid_excursion_bps < 0:
        raise ValueError("min_mid_excursion_bps must be >= 0")
    return V1Policy(
        proposal_policy_version=PROPOSAL_PERSIST_MID_VERSION,
        persist_n=int(persist_n),
        min_mid_excursion_bps=float(min_mid_excursion_bps),
    )
