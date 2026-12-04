"""
Deterministic PIP-001 V1 opportunity labeler under Label Spec Freeze.

Event order (pip001_event_order_v0.1.1):
  1) validate BBO
  2) evaluate existing opportunity under previously active params
  3) resolve terminal if any
  4) else propose / manage under V1 research proposal
  5) revisions (trail) effective only for subsequent events
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence

from .bbo import BboEvent, normalize_row
from .forecast_ledger import (
    ForecastActionability,
    ForecastRecord,
    forecast_ledger_digest,
    make_forecast_record,
    reconcile_forecast_ledger,
)
from .policy import BPS, V1Policy
from .proposal import PersistMidTracker


class Direction(str, Enum):
    LONG = "LONG"
    SHORT = "SHORT"


class TermReason(str, Enum):
    TARGET = "TARGET"
    INITIAL_STOP = "INITIAL_STOP"
    TRAILING_STOP = "TRAILING_STOP"
    EXPIRY = "EXPIRY"
    INVALIDATION = "INVALIDATION"


class Outcome(str, Enum):
    HIT = "HIT"
    MISS = "MISS"
    DATA_QUALITY_DQ = "DATA_QUALITY_DQ"
    RIGHT_CENSORED = "RIGHT_CENSORED"
    INSUFFICIENT_DISPLAYED_LIQUIDITY = "INSUFFICIENT_DISPLAYED_LIQUIDITY"


@dataclass
class OpportunityState:
    opportunity_id: str
    direction: Direction
    decision_index: int
    decision_utc_ms: int
    entry_index: int
    entry_utc_ms: int
    entry_px: float
    q: float
    target_px: float
    stop_px: float
    trail_active: bool = False
    peak_fav_px: Optional[float] = None
    synthetic_short: bool = False
    gap_through: bool = False


@dataclass
class EpisodeRecord:
    opportunity_id: str
    direction: str
    synthetic_short: bool
    reason: Optional[str]
    outcome: str
    entry_utc_ms: Optional[int]
    exit_utc_ms: Optional[int]
    entry_px: Optional[float]
    exit_px: Optional[float]
    q: Optional[float]
    gross: Optional[float]
    fees: Optional[float]
    slip: Optional[float]
    other: float
    net: Optional[float]
    gap_through: bool
    versions: Dict[str, Optional[str]]
    notes: Dict[str, Any] = field(default_factory=dict)


@dataclass
class LabelRunResult:
    episodes: List[EpisodeRecord]
    n_bbo: int
    n_valid_bbo: int
    n_rejects_insuff_liq: int
    n_forecasts: int
    n_non_actionable: int
    dataset_slice_hash: Optional[str]
    versions: Dict[str, Optional[str]]
    slice_meta: Dict[str, Any]
    # Parallel Prediction-Contract §1a ledger — excluded from outcome_digest / canonical_json
    # so Freeze V1 opportunity hashes remain stable.
    forecasts: List[ForecastRecord] = field(default_factory=list)

    def canonical_json(self) -> str:
        """Opportunity outcome ledger only (V1 digest surface)."""
        payload = {
            "versions": self.versions,
            "dataset_slice_hash": self.dataset_slice_hash,
            "n_bbo": self.n_bbo,
            "n_valid_bbo": self.n_valid_bbo,
            "n_rejects_insuff_liq": self.n_rejects_insuff_liq,
            "n_forecasts": self.n_forecasts,
            "n_non_actionable": self.n_non_actionable,
            "slice_meta": self.slice_meta,
            "episodes": [asdict(e) for e in self.episodes],
        }
        return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)

    def outcome_digest(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()

    def forecast_digest(self) -> str:
        return forecast_ledger_digest(self.forecasts)

    def reconcile_forecasts(self):
        return reconcile_forecast_ledger(
            self.forecasts,
            n_eligible_bbo=self.n_valid_bbo,
            n_non_actionable_counter=self.n_non_actionable,
            n_rejects_insuff_liq=self.n_rejects_insuff_liq,
            n_episodes_with_oid=len(self.episodes),
        )


def _entry_side_px(direction: Direction, ev: BboEvent) -> float:
    return ev.ask if direction is Direction.LONG else ev.bid


def _exit_side_px(direction: Direction, ev: BboEvent) -> float:
    return ev.bid if direction is Direction.LONG else ev.ask


def _entry_side_qty(direction: Direction, ev: BboEvent) -> float:
    return ev.ask_qty if direction is Direction.LONG else ev.bid_qty


def _levels_for(direction: Direction, entry_px: float, policy: V1Policy) -> tuple[float, float]:
    if direction is Direction.LONG:
        target = entry_px * (1.0 + policy.target_bps * BPS)
        stop = entry_px * (1.0 - policy.stop_bps * BPS)
    else:
        target = entry_px * (1.0 - policy.target_bps * BPS)
        stop = entry_px * (1.0 + policy.stop_bps * BPS)
    return target, stop


def _fav_excursion_px(direction: Direction, entry_px: float, mark_px: float) -> float:
    if direction is Direction.LONG:
        return mark_px - entry_px
    return entry_px - mark_px


def _trail_stop_px(direction: Direction, peak_fav_px: float, policy: V1Policy) -> float:
    dist = peak_fav_px * policy.trail_distance_bps * BPS
    if direction is Direction.LONG:
        return peak_fav_px - dist
    return peak_fav_px + dist


def _score_net(
    *,
    direction: Direction,
    entry_px: float,
    exit_px: float,
    q: float,
    policy: V1Policy,
) -> tuple[float, float, float, float]:
    if direction is Direction.LONG:
        gross = (exit_px - entry_px) * q
    else:
        gross = (entry_px - exit_px) * q
    # D5 5+1 on notional legs; Ne=Nx=1
    ne = nx = 1
    notional_e = entry_px * q
    notional_x = exit_px * q
    fees = (ne * notional_e + nx * notional_x) * (policy.fee_bps_per_leg * BPS)
    slip = (ne * notional_e + nx * notional_x) * (policy.slip_bps_per_leg * BPS)
    other = policy.other
    net = gross - fees - slip - other
    return gross, fees, slip, net


def _hit_miss(net: float) -> Outcome:
    return Outcome.HIT if net > 0 else Outcome.MISS


def iter_normalized_bbo(rows: Iterable[Mapping[str, Any]]) -> Iterator[BboEvent]:
    for i, row in enumerate(rows):
        ev = normalize_row(row, raw_index=i)
        if ev is not None:
            yield ev


def hash_slice_bytes(paths: Sequence[str]) -> str:
    h = hashlib.sha256()
    for p in paths:
        h.update(p.encode("utf-8"))
        h.update(b"\0")
        with open(p, "rb") as fh:
            while True:
                chunk = fh.read(1024 * 1024)
                if not chunk:
                    break
                h.update(chunk)
    return h.hexdigest()


def label_bbo_stream(
    rows: Iterable[Mapping[str, Any]],
    *,
    policy: Optional[V1Policy] = None,
    dataset_slice_hash: Optional[str] = None,
    slice_meta: Optional[Mapping[str, Any]] = None,
    right_censor_at_end: bool = True,
) -> LabelRunResult:
    """
    Label a BBO stream under frozen management/scorer policy.

    Proposal defaults to pip001_proposal_v0.1.0 (persist_n=1 naive mid-sign).
    Candidate persist_mid uses proposal_policy_version + persist_n / min excursion
    only — Freeze barriers unchanged. Entry: first subsequent eligible BBO.
    """
    policy = policy or V1Policy()
    versions = policy.version_bundle(dataset_slice_hash)
    episodes: List[EpisodeRecord] = []
    forecasts: List[ForecastRecord] = []
    active: Optional[OpportunityState] = None
    pending_direction: Optional[Direction] = None
    pending_decision_index: Optional[int] = None
    pending_decision_utc: Optional[int] = None
    prev_mid: Optional[float] = None
    proposal = PersistMidTracker(
        persist_n=policy.persist_n,
        min_mid_excursion_bps=policy.min_mid_excursion_bps,
    )
    opp_seq = 0
    forecast_seq = 0
    n_bbo = 0
    n_valid = 0
    n_rejects = 0
    n_forecasts = 0
    n_non_actionable = 0
    session_id = None
    if slice_meta is not None:
        session_id = slice_meta.get("session_id")

    def arm_pending(ev: BboEvent, direction: Direction) -> None:
        nonlocal pending_direction, pending_decision_index, pending_decision_utc
        pending_direction = direction
        pending_decision_index = ev.raw_index
        pending_decision_utc = ev.receive_utc_ms
        proposal.reset()

    def emit_forecast(
        ev: BboEvent,
        *,
        actionability: ForecastActionability,
        actionability_reason: str,
        opportunity_id: Optional[str],
        notes: Optional[Dict[str, Any]] = None,
        mid_before: Optional[float] = None,
    ) -> None:
        nonlocal forecast_seq
        forecast_seq += 1
        forecasts.append(
            make_forecast_record(
                forecast_seq=forecast_seq,
                session_id=session_id if isinstance(session_id, str) else None,
                event_index=ev.raw_index,
                receive_utc_ms=ev.receive_utc_ms,
                quote_age_ms=ev.quote_age_ms,
                mid=ev.mid,
                bid=ev.bid,
                ask=ev.ask,
                prev_mid=mid_before if mid_before is not None else prev_mid,
                actionability=actionability,
                actionability_reason=actionability_reason,
                opportunity_id=opportunity_id,
                freeze_policy_version=policy.freeze_policy_version,
                proposal_policy_version=policy.proposal_policy_version,
                dataset_slice_hash=dataset_slice_hash,
                notes=notes,
            )
        )

    def close_episode(
        state: OpportunityState,
        *,
        reason: Optional[TermReason],
        outcome: Outcome,
        exit_ev: Optional[BboEvent],
        exit_px: Optional[float],
        extra: Optional[Dict[str, Any]] = None,
    ) -> None:
        gross = fees = slip = net = None
        if exit_px is not None and outcome in (Outcome.HIT, Outcome.MISS):
            gross, fees, slip, net = _score_net(
                direction=state.direction,
                entry_px=state.entry_px,
                exit_px=exit_px,
                q=state.q,
                policy=policy,
            )
            # Identity check (measurement fault → DQ)
            if abs(net - (gross - fees - slip - policy.other)) >= 0.02:
                outcome = Outcome.DATA_QUALITY_DQ
                reason = None
        episodes.append(
            EpisodeRecord(
                opportunity_id=state.opportunity_id,
                direction=state.direction.value,
                synthetic_short=state.synthetic_short,
                reason=reason.value if reason else None,
                outcome=outcome.value,
                entry_utc_ms=state.entry_utc_ms,
                exit_utc_ms=exit_ev.receive_utc_ms if exit_ev else None,
                entry_px=state.entry_px,
                exit_px=exit_px,
                q=state.q,
                gross=gross,
                fees=fees,
                slip=slip,
                other=policy.other,
                net=net,
                gap_through=state.gap_through,
                versions=dict(versions),
                notes=extra or {},
            )
        )

    def try_open(ev: BboEvent, direction: Direction, decision_index: int, decision_utc: int) -> str:
        """Return entry status: stale | insuff | filled (V1 episode semantics unchanged)."""
        nonlocal active, n_rejects, opp_seq
        if ev.quote_age_ms > policy.freshness_max_ms:
            return "stale"
        q_tob = _entry_side_qty(direction, ev)
        if policy.full_fill_or_reject and q_tob + 1e-18 < policy.q_policy:
            n_rejects += 1
            opp_seq += 1
            oid = f"opp-{opp_seq:08d}"
            episodes.append(
                EpisodeRecord(
                    opportunity_id=oid,
                    direction=direction.value,
                    synthetic_short=(direction is Direction.SHORT),
                    reason=None,
                    outcome=Outcome.INSUFFICIENT_DISPLAYED_LIQUIDITY.value,
                    entry_utc_ms=None,
                    exit_utc_ms=ev.receive_utc_ms,
                    entry_px=None,
                    exit_px=None,
                    q=None,
                    gross=None,
                    fees=None,
                    slip=None,
                    other=policy.other,
                    net=None,
                    gap_through=False,
                    versions=dict(versions),
                    notes={
                        "q_policy": policy.q_policy,
                        "q_tob": q_tob,
                        "decision_index": decision_index,
                        "entry_attempt_index": ev.raw_index,
                    },
                )
            )
            return "insuff"
        q = min(policy.q_policy, q_tob)
        entry_px = _entry_side_px(direction, ev)
        target, stop = _levels_for(direction, entry_px, policy)
        opp_seq += 1
        active = OpportunityState(
            opportunity_id=f"opp-{opp_seq:08d}",
            direction=direction,
            decision_index=decision_index,
            decision_utc_ms=decision_utc,
            entry_index=ev.raw_index,
            entry_utc_ms=ev.receive_utc_ms,
            entry_px=entry_px,
            q=q,
            target_px=target,
            stop_px=stop,
            peak_fav_px=entry_px,
            synthetic_short=(direction is Direction.SHORT),
        )
        return "filled"

    def evaluate_active(ev: BboEvent) -> bool:
        """Return True if opportunity terminated on this event."""
        nonlocal active
        assert active is not None
        mark = _exit_side_px(active.direction, ev)
        elapsed = ev.receive_utc_ms - active.entry_utc_ms

        # Expiry first if due — requires fresh quote; else DQ (not silent exit).
        if elapsed >= policy.expiry_ms:
            if ev.quote_age_ms > policy.freshness_max_ms:
                close_episode(
                    active,
                    reason=None,
                    outcome=Outcome.DATA_QUALITY_DQ,
                    exit_ev=ev,
                    exit_px=None,
                    extra={"expiry_stale_quote": True},
                )
                active = None
                return True
            gross, fees, slip, net = _score_net(
                direction=active.direction,
                entry_px=active.entry_px,
                exit_px=mark,
                q=active.q,
                policy=policy,
            )
            close_episode(
                active,
                reason=TermReason.EXPIRY,
                outcome=_hit_miss(net),
                exit_ev=ev,
                exit_px=mark,
            )
            active = None
            return True

        # Update peak / trail (revision applies after barrier eval on this event? Spec:
        # evaluate with previously active params; trail tighten becomes effective subsequent.
        # So barrier checks use stop/trail state from *before* this event's peak update.
        stop_px = active.stop_px
        trail_active = active.trail_active
        if trail_active and active.peak_fav_px is not None:
            stop_px = _trail_stop_px(active.direction, active.peak_fav_px, policy)
            # never widen vs initial stop risk
            if active.direction is Direction.LONG:
                stop_px = max(stop_px, active.entry_px * (1.0 - policy.stop_bps * BPS))
            else:
                stop_px = min(stop_px, active.entry_px * (1.0 + policy.stop_bps * BPS))

        hit_target = mark >= active.target_px if active.direction is Direction.LONG else mark <= active.target_px
        hit_stop = mark <= stop_px if active.direction is Direction.LONG else mark >= stop_px

        if hit_target or hit_stop:
            if hit_target and hit_stop and policy.stop_before_target_same_event:
                reason = TermReason.TRAILING_STOP if trail_active else TermReason.INITIAL_STOP
                exit_px = mark
                # gap-through: fill at first observable beyond level (here = mark)
                if active.direction is Direction.LONG and mark < stop_px:
                    active.gap_through = True
                if active.direction is Direction.SHORT and mark > stop_px:
                    active.gap_through = True
            elif hit_stop:
                reason = TermReason.TRAILING_STOP if trail_active else TermReason.INITIAL_STOP
                exit_px = mark
                if active.direction is Direction.LONG and mark < stop_px:
                    active.gap_through = True
                if active.direction is Direction.SHORT and mark > stop_px:
                    active.gap_through = True
            else:
                reason = TermReason.TARGET
                exit_px = mark
                if active.direction is Direction.LONG and mark > active.target_px:
                    active.gap_through = True
                if active.direction is Direction.SHORT and mark < active.target_px:
                    active.gap_through = True
            _, _, _, net = _score_net(
                direction=active.direction,
                entry_px=active.entry_px,
                exit_px=exit_px,
                q=active.q,
                policy=policy,
            )
            close_episode(
                active,
                reason=reason,
                outcome=_hit_miss(net),
                exit_ev=ev,
                exit_px=exit_px,
            )
            active = None
            return True

        # Post-eval revisions: peak + trail activation for *subsequent* events
        fav = _fav_excursion_px(active.direction, active.entry_px, mark)
        if active.peak_fav_px is None:
            active.peak_fav_px = mark
        else:
            if active.direction is Direction.LONG:
                active.peak_fav_px = max(active.peak_fav_px, mark)
            else:
                active.peak_fav_px = min(active.peak_fav_px, mark)
        if (not active.trail_active) and fav >= active.entry_px * policy.trail_activate_bps * BPS:
            # activate uses favorable move in price space: entry * bps
            active.trail_active = True
        if active.trail_active and active.peak_fav_px is not None:
            new_stop = _trail_stop_px(active.direction, active.peak_fav_px, policy)
            init_stop = active.entry_px * (
                (1.0 - policy.stop_bps * BPS)
                if active.direction is Direction.LONG
                else (1.0 + policy.stop_bps * BPS)
            )
            if active.direction is Direction.LONG:
                active.stop_px = max(new_stop, init_stop)
            else:
                active.stop_px = min(new_stop, init_stop)
        return False

    for ev in iter_normalized_bbo(rows):
        n_bbo += 1
        if not ev.valid:
            continue
        n_valid += 1

        # 2–3: manage existing
        if active is not None:
            oid_before = active.opportunity_id
            if evaluate_active(ev):
                emit_forecast(
                    ev,
                    actionability=ForecastActionability.BARRIER_TERMINAL,
                    actionability_reason="barrier_or_expiry_terminal",
                    opportunity_id=oid_before,
                    notes={"path": "evaluate_active"},
                )
                prev_mid = ev.mid
                pending_direction = None
                pending_decision_index = None
                pending_decision_utc = None
                proposal.reset()
                continue

        # Complete pending entry on first subsequent eligible BBO
        if pending_direction is not None and active is None:
            status = try_open(
                ev,
                pending_direction,
                pending_decision_index or ev.raw_index,
                pending_decision_utc or ev.receive_utc_ms,
            )
            if status == "stale":
                emit_forecast(
                    ev,
                    actionability=ForecastActionability.ENTRY_STALE_SKIP,
                    actionability_reason="entry_freshness_exceeded",
                    opportunity_id=None,
                    notes={"pending_direction": pending_direction.value},
                )
            elif status == "insuff":
                emit_forecast(
                    ev,
                    actionability=ForecastActionability.ENTRY_INSUFF_LIQ,
                    actionability_reason="displayed_qty_below_q_policy",
                    opportunity_id=episodes[-1].opportunity_id,
                    notes={"pending_direction": pending_direction.value},
                )
            else:
                emit_forecast(
                    ev,
                    actionability=ForecastActionability.ENTRY_FILLED,
                    actionability_reason="entry_filled_subsequent_bbo",
                    opportunity_id=active.opportunity_id if active is not None else None,
                    notes={"pending_direction": pending_direction.value},
                )
            pending_direction = None
            pending_decision_index = None
            pending_decision_utc = None
            proposal.reset()
            prev_mid = ev.mid
            continue

        # 4: proposal / active manage — n_forecasts semantics preserved
        n_forecasts += 1
        if active is not None:
            invalidated = False
            if prev_mid is not None:
                if ev.mid > prev_mid:
                    new_dir: Optional[Direction] = Direction.LONG
                elif ev.mid < prev_mid:
                    new_dir = Direction.SHORT
                else:
                    new_dir = None
                if new_dir is not None and new_dir != active.direction:
                    oid = active.opportunity_id
                    mark = _exit_side_px(active.direction, ev)
                    _, _, _, net = _score_net(
                        direction=active.direction,
                        entry_px=active.entry_px,
                        exit_px=mark,
                        q=active.q,
                        policy=policy,
                    )
                    close_episode(
                        active,
                        reason=TermReason.INVALIDATION,
                        outcome=_hit_miss(net),
                        exit_ev=ev,
                        exit_px=mark,
                        extra={"invalidation": "direction_change"},
                    )
                    active = None
                    # Re-arm only through proposal gate (persist_n=1 ⇒ V1 same-event arm)
                    decision = proposal.observe(prev_mid, ev.mid)
                    notes = {
                        "new_direction": new_dir.value,
                        "proposal_reason": decision.reason,
                        "streak": decision.streak,
                        "excursion_bps": decision.excursion_bps,
                    }
                    if decision.arm and decision.direction is not None:
                        arm_pending(ev, Direction(decision.direction))
                        notes["armed_pending"] = decision.direction
                    emit_forecast(
                        ev,
                        actionability=ForecastActionability.ACTIVE_INVALIDATION,
                        actionability_reason="direction_change_invalidation",
                        opportunity_id=oid,
                        notes=notes,
                    )
                    invalidated = True
            if not invalidated:
                proposal.reset()
                emit_forecast(
                    ev,
                    actionability=ForecastActionability.ACTIVE_ASSOCIATED,
                    actionability_reason="active_opportunity_update",
                    opportunity_id=active.opportunity_id if active is not None else None,
                )
            prev_mid = ev.mid
            continue

        decision = proposal.observe(prev_mid, ev.mid)
        if decision.arm and decision.direction is not None:
            arm_pending(ev, Direction(decision.direction))
            emit_forecast(
                ev,
                actionability=ForecastActionability.ACTIONABLE_PROPOSAL,
                actionability_reason=decision.reason,
                opportunity_id=None,
                notes={"streak": decision.streak, "excursion_bps": decision.excursion_bps},
            )
        else:
            n_non_actionable += 1
            emit_forecast(
                ev,
                actionability=ForecastActionability.NON_ACTIONABLE,
                actionability_reason=decision.reason,
                opportunity_id=None,
                notes={"streak": decision.streak, "excursion_bps": decision.excursion_bps},
            )
        prev_mid = ev.mid

    if right_censor_at_end and active is not None:
        close_episode(
            active,
            reason=None,
            outcome=Outcome.RIGHT_CENSORED,
            exit_ev=None,
            exit_px=None,
            extra={"boundary": "slice_end", "retained_stop_px": active.stop_px, "trail_active": active.trail_active},
        )
        active = None

    return LabelRunResult(
        episodes=episodes,
        n_bbo=n_bbo,
        n_valid_bbo=n_valid,
        n_rejects_insuff_liq=n_rejects,
        n_forecasts=n_forecasts,
        n_non_actionable=n_non_actionable,
        dataset_slice_hash=dataset_slice_hash,
        versions=versions,  # opportunity digest surface unchanged (no forecast_ledger_version)
        slice_meta=dict(slice_meta or {}),
        forecasts=forecasts,
    )
