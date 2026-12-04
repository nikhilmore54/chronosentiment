"""
PIP-001 tick-level forecast ledger (Prediction Contract §1a).

Append-only, immutable records — distinct from the opportunity outcome ledger.
Never pool forecast-hit diagnostics into opportunity HIT/MISS denominators.

V1 historical labels (8a052e8f Freeze runs) did not emit this ledger; absence is a
known limitation — do not retrospectively fabricate from episodes.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Set

from research.pip001_stage1.journal import DurableJsonlJournal, count_jsonl, iter_jsonl

FORECAST_LEDGER_VERSION = "pip001_forecast_ledger_v0.1.0"
LABEL_CONTRACT_VERSION = "pip001_prediction_contract_v0.2.1"
FEATURE_VERSION = "pip001_features_mid_sign_v0.1.0"
PREDICTION_VERSION = "pip001_proposal_v0.1.0"  # V1 naive mid-sign output


class ForecastActionability(str, Enum):
    """Partition of eligible (valid) BBO ticks for reconciliation."""

    NON_ACTIONABLE = "NON_ACTIONABLE"
    ACTIONABLE_PROPOSAL = "ACTIONABLE_PROPOSAL"  # mid-sign arm; awaiting subsequent entry
    ENTRY_INSUFF_LIQ = "ENTRY_INSUFF_LIQ"
    ENTRY_FILLED = "ENTRY_FILLED"
    ENTRY_STALE_SKIP = "ENTRY_STALE_SKIP"  # freshness fail on try_open; no OID
    ACTIVE_ASSOCIATED = "ACTIVE_ASSOCIATED"  # live opp; forecast/update, no terminal
    ACTIVE_INVALIDATION = "ACTIVE_INVALIDATION"
    BARRIER_TERMINAL = "BARRIER_TERMINAL"  # target/stop/trail/expiry/DQ close


@dataclass(frozen=True)
class ForecastRecord:
    forecast_id: str
    session_id: Optional[str]
    event_index: int
    receive_utc_ms: int
    quote_age_ms: int
    mid: float
    bid: float
    ask: float
    prev_mid: Optional[float]
    forecast_direction: Optional[str]  # LONG | SHORT | None
    forecast_confidence: Optional[float]
    actionability: str
    actionability_reason: str
    opportunity_id: Optional[str]
    proposal_policy_version: str
    freeze_policy_version: str
    label_contract_version: str
    feature_version: str
    prediction_version: str
    forecast_ledger_version: str
    dataset_slice_hash: Optional[str]
    notes: Dict[str, Any] = field(default_factory=dict)

    def to_row(self) -> Dict[str, Any]:
        row = asdict(self)
        row["ledger_kind"] = "forecast"
        return row


def mid_sign_direction(prev_mid: Optional[float], mid: float) -> Optional[str]:
    if prev_mid is None:
        return None
    if mid > prev_mid:
        return "LONG"
    if mid < prev_mid:
        return "SHORT"
    return None


def make_forecast_record(
    *,
    forecast_seq: int,
    session_id: Optional[str],
    event_index: int,
    receive_utc_ms: int,
    quote_age_ms: int,
    mid: float,
    bid: float,
    ask: float,
    prev_mid: Optional[float],
    actionability: ForecastActionability,
    actionability_reason: str,
    opportunity_id: Optional[str],
    freeze_policy_version: str,
    proposal_policy_version: str,
    dataset_slice_hash: Optional[str],
    notes: Optional[Dict[str, Any]] = None,
    forecast_direction: Optional[str] = None,
    forecast_confidence: Optional[float] = None,
) -> ForecastRecord:
    direction = forecast_direction if forecast_direction is not None else mid_sign_direction(prev_mid, mid)
    if forecast_confidence is None:
        forecast_confidence = 1.0 if direction is not None else None
    return ForecastRecord(
        forecast_id=f"fcst-{forecast_seq:08d}",
        session_id=session_id,
        event_index=event_index,
        receive_utc_ms=receive_utc_ms,
        quote_age_ms=quote_age_ms,
        mid=mid,
        bid=bid,
        ask=ask,
        prev_mid=prev_mid,
        forecast_direction=direction,
        forecast_confidence=forecast_confidence,
        actionability=actionability.value,
        actionability_reason=actionability_reason,
        opportunity_id=opportunity_id,
        proposal_policy_version=proposal_policy_version,
        freeze_policy_version=freeze_policy_version,
        label_contract_version=LABEL_CONTRACT_VERSION,
        feature_version=FEATURE_VERSION,
        prediction_version=proposal_policy_version or PREDICTION_VERSION,
        forecast_ledger_version=FORECAST_LEDGER_VERSION,
        dataset_slice_hash=dataset_slice_hash,
        notes=dict(notes or {}),
    )


@dataclass
class ForecastReconcileReport:
    ok: bool
    n_eligible_bbo: int
    n_forecast_records: int
    by_actionability: Dict[str, int]
    n_non_actionable: int
    n_actionable_proposals: int
    n_entry_attempts: int  # insuff + filled + stale
    n_entry_insuff_liq: int
    n_entry_filled: int
    n_opened_or_completed_linkable: int  # records with opportunity_id
    duplicate_forecast_ids: List[str]
    duplicate_event_indices: List[int]
    missing_event_indices: List[int]
    errors: List[str]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def reconcile_forecast_ledger(
    forecasts: Sequence[ForecastRecord],
    *,
    n_eligible_bbo: int,
    n_non_actionable_counter: Optional[int] = None,
    n_rejects_insuff_liq: Optional[int] = None,
    n_episodes_with_oid: Optional[int] = None,
) -> ForecastReconcileReport:
    errors: List[str] = []
    ids = [f.forecast_id for f in forecasts]
    events = [f.event_index for f in forecasts]
    id_counts = Counter(ids)
    ev_counts = Counter(events)
    dup_ids = sorted([k for k, v in id_counts.items() if v > 1])
    dup_ev = sorted([k for k, v in ev_counts.items() if v > 1])
    if dup_ids:
        errors.append(f"duplicate_forecast_ids:{len(dup_ids)}")
    if dup_ev:
        errors.append(f"duplicate_event_indices:{len(dup_ev)}")

    by_a = Counter(f.actionability for f in forecasts)
    n_rec = len(forecasts)
    if n_rec != n_eligible_bbo:
        errors.append(f"eligible_bbo_vs_forecasts:{n_eligible_bbo}!={n_rec}")

    n_na = by_a.get(ForecastActionability.NON_ACTIONABLE.value, 0)
    n_prop = by_a.get(ForecastActionability.ACTIONABLE_PROPOSAL.value, 0)
    n_insuff = by_a.get(ForecastActionability.ENTRY_INSUFF_LIQ.value, 0)
    n_filled = by_a.get(ForecastActionability.ENTRY_FILLED.value, 0)
    n_stale = by_a.get(ForecastActionability.ENTRY_STALE_SKIP.value, 0)
    n_entry = n_insuff + n_filled + n_stale
    n_with_oid = sum(1 for f in forecasts if f.opportunity_id)

    if n_non_actionable_counter is not None and n_na != n_non_actionable_counter:
        errors.append(f"non_actionable_counter:{n_non_actionable_counter}!=ledger:{n_na}")
    if n_rejects_insuff_liq is not None and n_insuff != n_rejects_insuff_liq:
        errors.append(f"insuff_liq_counter:{n_rejects_insuff_liq}!=ledger:{n_insuff}")
    if n_episodes_with_oid is not None and n_with_oid < n_episodes_with_oid:
        # OID may appear on multiple active ticks; episode count is lower bound on distinct OIDs.
        distinct = {f.opportunity_id for f in forecasts if f.opportunity_id}
        if len(distinct) != n_episodes_with_oid:
            errors.append(f"distinct_oids:{len(distinct)}!=episodes:{n_episodes_with_oid}")

    # Sequential forecast_id / monotonic event_index expected for single-stream V1.
    missing: List[int] = []
    if forecasts:
        sorted_ev = sorted(events)
        expected = list(range(sorted_ev[0], sorted_ev[-1] + 1))
        # event_index equals raw_index among valid BBOs only — gaps from invalid rows OK.
        # Check forecast_id sequence instead.
        for i, f in enumerate(forecasts):
            want = f"fcst-{i + 1:08d}"
            if f.forecast_id != want:
                errors.append(f"forecast_id_seq_break_at:{i}:{f.forecast_id}!={want}")
                break

    return ForecastReconcileReport(
        ok=not errors and not dup_ids and not dup_ev,
        n_eligible_bbo=n_eligible_bbo,
        n_forecast_records=n_rec,
        by_actionability=dict(sorted(by_a.items())),
        n_non_actionable=n_na,
        n_actionable_proposals=n_prop,
        n_entry_attempts=n_entry,
        n_entry_insuff_liq=n_insuff,
        n_entry_filled=n_filled,
        n_opened_or_completed_linkable=n_with_oid,
        duplicate_forecast_ids=dup_ids,
        duplicate_event_indices=dup_ev,
        missing_event_indices=missing,
        errors=errors,
    )


def forecast_ledger_digest(forecasts: Sequence[ForecastRecord]) -> str:
    payload = [f.to_row() for f in forecasts]
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


class ForecastLedgerWriter:
    """Append-only durable forecast journal with duplicate guards."""

    def __init__(self, path: Path, *, fsync_every: int = 1):
        self.path = Path(path)
        self._seen_ids: Set[str] = set()
        self._seen_events: Set[int] = set()
        if self.path.is_file():
            for row in iter_jsonl(self.path):
                fid = row.get("forecast_id")
                ev = row.get("event_index")
                if isinstance(fid, str):
                    self._seen_ids.add(fid)
                if isinstance(ev, int):
                    self._seen_events.add(ev)
        self._journal = DurableJsonlJournal(self.path, fsync_every=fsync_every)

    def append(self, record: ForecastRecord) -> None:
        if record.forecast_id in self._seen_ids:
            raise ValueError(f"duplicate forecast_id: {record.forecast_id}")
        if record.event_index in self._seen_events:
            raise ValueError(f"duplicate event_index: {record.event_index}")
        self._journal.append(record.to_row())
        self._seen_ids.add(record.forecast_id)
        self._seen_events.add(record.event_index)

    def close(self) -> None:
        self._journal.close()

    def __enter__(self) -> "ForecastLedgerWriter":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    @property
    def n_written_this_session(self) -> int:
        return self._journal.n_written


def load_forecast_ledger(path: Path) -> List[ForecastRecord]:
    out: List[ForecastRecord] = []
    for row in iter_jsonl(path):
        notes = row.get("notes") or {}
        out.append(
            ForecastRecord(
                forecast_id=str(row["forecast_id"]),
                session_id=row.get("session_id"),
                event_index=int(row["event_index"]),
                receive_utc_ms=int(row["receive_utc_ms"]),
                quote_age_ms=int(row.get("quote_age_ms", 0)),
                mid=float(row["mid"]),
                bid=float(row["bid"]),
                ask=float(row["ask"]),
                prev_mid=row.get("prev_mid"),
                forecast_direction=row.get("forecast_direction"),
                forecast_confidence=row.get("forecast_confidence"),
                actionability=str(row["actionability"]),
                actionability_reason=str(row["actionability_reason"]),
                opportunity_id=row.get("opportunity_id"),
                proposal_policy_version=str(row["proposal_policy_version"]),
                freeze_policy_version=str(row["freeze_policy_version"]),
                label_contract_version=str(row["label_contract_version"]),
                feature_version=str(row["feature_version"]),
                prediction_version=str(row["prediction_version"]),
                forecast_ledger_version=str(row["forecast_ledger_version"]),
                dataset_slice_hash=row.get("dataset_slice_hash"),
                notes=dict(notes),
            )
        )
    return out


def write_forecast_ledger_jsonl(path: Path, forecasts: Iterable[ForecastRecord], *, fsync_every: int = 1) -> int:
    path = Path(path)
    if path.exists():
        path.unlink()
    n = 0
    with ForecastLedgerWriter(path, fsync_every=fsync_every) as w:
        for rec in forecasts:
            w.append(rec)
            n += 1
    return n


def assert_no_fabricated_v1_ledger(*, historical_v1_had_forecast_ledger: bool = False) -> None:
    """Guard: never claim a fabricated retrospective V1 forecast ledger exists."""
    if historical_v1_had_forecast_ledger:
        raise AssertionError("V1 Freeze label runs did not retain a tick forecast ledger")


__all__ = [
    "FORECAST_LEDGER_VERSION",
    "LABEL_CONTRACT_VERSION",
    "FEATURE_VERSION",
    "PREDICTION_VERSION",
    "ForecastActionability",
    "ForecastRecord",
    "ForecastReconcileReport",
    "ForecastLedgerWriter",
    "make_forecast_record",
    "mid_sign_direction",
    "reconcile_forecast_ledger",
    "forecast_ledger_digest",
    "load_forecast_ledger",
    "write_forecast_ledger_jsonl",
    "assert_no_fabricated_v1_ledger",
    "count_jsonl",
    "iter_jsonl",
]
