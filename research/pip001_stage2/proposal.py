"""
PIP-001 proposal selectors.

V1 (`pip001_proposal_v0.1.0`): naive one-step mid-sign (persist_n=1).
Candidate (`pip001_proposal_v0.2.0-candidate_persist_mid`): require N consecutive
same-sign mid updates (+ optional min mid excursion) before arming.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .policy import BPS


@dataclass(frozen=True)
class ProposalDecision:
    arm: bool
    direction: Optional[str]  # "LONG" | "SHORT"
    reason: str
    streak: int
    excursion_bps: float


@dataclass
class PersistMidTracker:
    """Stateful mid-sign persistence gate (proposal-side only)."""

    persist_n: int = 1
    min_mid_excursion_bps: float = 0.0
    streak_dir: Optional[str] = None
    streak_n: int = 0
    streak_anchor_mid: Optional[float] = None

    def reset(self) -> None:
        self.streak_dir = None
        self.streak_n = 0
        self.streak_anchor_mid = None

    def observe(self, prev_mid: Optional[float], mid: float) -> ProposalDecision:
        if prev_mid is None:
            self.reset()
            return ProposalDecision(False, None, "no_prev_mid", 0, 0.0)
        if mid > prev_mid:
            direction = "LONG"
        elif mid < prev_mid:
            direction = "SHORT"
        else:
            self.reset()
            return ProposalDecision(False, None, "flat_mid", 0, 0.0)

        if self.streak_dir == direction:
            self.streak_n += 1
        else:
            self.streak_dir = direction
            self.streak_n = 1
            # Anchor at mid before this signed move so excursion spans the streak.
            self.streak_anchor_mid = prev_mid

        anchor = self.streak_anchor_mid if self.streak_anchor_mid is not None else prev_mid
        excursion_bps = abs(mid - anchor) / anchor / BPS if anchor > 0 else 0.0
        if self.streak_n >= self.persist_n and excursion_bps + 1e-12 >= self.min_mid_excursion_bps:
            return ProposalDecision(
                True,
                direction,
                f"persist_arm_n{self.persist_n}",
                self.streak_n,
                excursion_bps,
            )
        return ProposalDecision(
            False,
            direction,
            f"persist_streak_{self.streak_n}_of_{self.persist_n}",
            self.streak_n,
            excursion_bps,
        )
