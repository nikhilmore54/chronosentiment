#!/usr/bin/env python3
"""RP-608-COST-CONTRACT-V1 — accounting-only 5+1 net identity (D5 GO).

Anuj D5 GO (~06:31 IST Wed Asia/Calcutta 2026-12-02):
  Fees     = (N_entry + N_exit) × 5 / 10_000
  Slippage = (N_entry + N_exit) × 1 / 10_000   # assumed modelling allowance
  Other    = 0
  Net      = Gross − Fees − Slippage − Other

Invariant (every closed outcome):
  |Net − (Gross − Fees − Slippage − Other)| < 0.02
  Fail → data_quality_status=DATA_MEASUREMENT; exclude from unqualified W/L / expectancy.

Journals are immutable: this module never rewrites historical JSONL. Callers may
compute an offline `net_contract_v1` research view separately. Python and Rust
must share identical semantics (see adapters/.../rp608_net_contract_v1.rs).

Aligned with `.cursor/rules/chronosentiment-core.mdc` §3b/§3c.
"""

from __future__ import annotations

from typing import Any, Dict, Mapping, Optional, Tuple

COST_CONTRACT_ID = "RP-608-COST-CONTRACT-V1"
PROTOCOL_ID = COST_CONTRACT_ID

FEE_BPS_PER_LEG = 5.0
SLIPPAGE_BPS_PER_LEG = 1.0  # assumed — not measured exchange slippage
OTHER_USDT = 0.0
NET_INVARIANT_TOL_USDT = 0.02
DATA_MEASUREMENT = "DATA_MEASUREMENT"
DATA_VALID = "VALID"


def _round_dp(x: float, dp: int) -> float:
    """Round half-away-from-zero to ``dp`` decimals (parity with Rust f64::round)."""
    if x != x:  # NaN
        return x
    factor = 10.0**dp
    # Avoid banker's-round divergence vs Rust by using truncate-style half-away.
    scaled = x * factor
    if scaled >= 0.0:
        return float(int(scaled + 0.5)) / factor
    return float(int(scaled - 0.5)) / factor


def compute_net_contract_v1(
    gross_pnl: float,
    entry_notional: float,
    exit_notional: float,
    *,
    fee_bps_per_leg: float = FEE_BPS_PER_LEG,
    slippage_bps_per_leg: float = SLIPPAGE_BPS_PER_LEG,
    other_usdt: float = OTHER_USDT,
    tol_usdt: float = NET_INVARIANT_TOL_USDT,
) -> Dict[str, Any]:
    """Compute Fees / Slip / Other / Net under the locked 5+1 contract.

    Returns stamped (rounded) components plus invariant status. Does not mutate
    any journal.
    """
    ne = float(entry_notional)
    nx = float(exit_notional)
    turnover = ne + nx
    fees_raw = turnover * (float(fee_bps_per_leg) / 10000.0)
    slip_raw = turnover * (float(slippage_bps_per_leg) / 10000.0)
    other = float(other_usdt)

    fees = _round_dp(fees_raw, 4)
    slip = _round_dp(slip_raw, 4)
    other_r = _round_dp(other, 4)
    gross = _round_dp(float(gross_pnl), 2)
    friction = _round_dp(fees + slip + other_r, 4)
    net = _round_dp(gross - fees - slip - other_r, 2)

    expected = gross - fees - slip - other_r
    residual = abs(net - expected)
    invariant_ok = residual < float(tol_usdt)

    return {
        "cost_contract_id": COST_CONTRACT_ID,
        "fee_bps_per_leg": float(fee_bps_per_leg),
        "slippage_bps_per_leg": float(slippage_bps_per_leg),
        "entry_notional_usdt": _round_dp(ne, 4),
        "exit_notional_usdt": _round_dp(nx, 4),
        "gross_pnl_usdt": gross,
        "fees_usdt": fees,
        "slippage_usdt": slip,
        "other_usdt": other_r,
        "friction_usdt": friction,
        "net_pnl_usdt": net,
        "net_identity_residual_usdt": _round_dp(residual, 6),
        "invariant_ok": bool(invariant_ok),
        "data_quality_status": DATA_VALID if invariant_ok else DATA_MEASUREMENT,
    }


def validate_net_identity(
    *,
    gross_pnl_usdt: float,
    fees_usdt: float,
    slippage_usdt: float,
    other_usdt: float,
    net_pnl_usdt: float,
    tol_usdt: float = NET_INVARIANT_TOL_USDT,
) -> Tuple[bool, float]:
    """Return (ok, residual) for stamped G/F/S/O/N without recomputing fees."""
    expected = (
        float(gross_pnl_usdt)
        - float(fees_usdt)
        - float(slippage_usdt)
        - float(other_usdt)
    )
    residual = abs(float(net_pnl_usdt) - expected)
    return residual < float(tol_usdt), residual


def recompute_from_outcome(row: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """Offline research view: recompute contract from a closed outcome row.

    Never writes journals. Returns None if required price/qty fields missing.
    """
    try:
        entry_px = float(row["entry_price"])
        exit_px = float(row["exit_price"])
        qty = float(row["simulated_quantity"])
        direction = str(row.get("direction") or "").upper()
    except (KeyError, TypeError, ValueError):
        return None
    if qty <= 0.0 or entry_px <= 0.0:
        return None
    entry_n = float(row.get("simulated_notional_usdt") or (entry_px * qty))
    exit_n = exit_px * qty
    if direction == "LONG":
        gross = (exit_px - entry_px) * qty
    else:
        gross = (entry_px - exit_px) * qty
    return compute_net_contract_v1(gross, entry_n, exit_n)


def stamp_close_accounting(
    plan: Dict[str, Any],
    gross_pnl: float,
    *,
    entry_notional: Optional[float] = None,
    exit_notional: Optional[float] = None,
) -> Dict[str, Any]:
    """Stamp close accounting fields onto an in-memory plan/outcome dict.

    Forward-looking only — callers must not use this to rewrite historical journals.
    """
    qty = float(plan.get("simulated_quantity") or 0.0)
    exit_px = float(plan.get("exit_price") or 0.0)
    ne = (
        float(entry_notional)
        if entry_notional is not None
        else float(plan.get("simulated_notional_usdt") or 0.0)
    )
    nx = float(exit_notional) if exit_notional is not None else (exit_px * qty)
    acct = compute_net_contract_v1(gross_pnl, ne, nx)
    plan["gross_pnl_usdt"] = acct["gross_pnl_usdt"]
    plan["fees_usdt"] = acct["fees_usdt"]
    plan["slippage_usdt"] = acct["slippage_usdt"]
    plan["other_usdt"] = acct["other_usdt"]
    plan["friction_usdt"] = acct["friction_usdt"]
    plan["net_pnl_usdt"] = acct["net_pnl_usdt"]
    plan["cost_contract_id"] = acct["cost_contract_id"]
    plan["fee_bps_per_leg"] = acct["fee_bps_per_leg"]
    plan["slippage_bps_per_leg"] = acct["slippage_bps_per_leg"]
    plan["net_identity_residual_usdt"] = acct["net_identity_residual_usdt"]
    plan["data_quality_status"] = acct["data_quality_status"]
    return acct


def is_measurement_failure(row: Mapping[str, Any]) -> bool:
    """True when a closed row must be excluded from unqualified W/L / expectancy."""
    status = str(row.get("data_quality_status") or DATA_VALID).strip().upper()
    if status == DATA_MEASUREMENT:
        return True
    # Historical rows may lack fees/slippage stamps; validate when present.
    if row.get("fees_usdt") is None and row.get("slippage_usdt") is None:
        return False
    fees = float(row.get("fees_usdt") or 0.0)
    slip = float(row.get("slippage_usdt") or 0.0)
    other = float(row.get("other_usdt") or 0.0)
    gross = row.get("gross_pnl_usdt")
    net = row.get("net_pnl_usdt")
    if gross is None or net is None:
        return False
    ok, _ = validate_net_identity(
        gross_pnl_usdt=float(gross),
        fees_usdt=fees,
        slippage_usdt=slip,
        other_usdt=other,
        net_pnl_usdt=float(net),
    )
    return not ok


def unqualified_closed_outcomes(rows: list) -> list:
    """Filter to outcomes eligible for unqualified W/L and expectancy."""
    return [r for r in rows if not is_measurement_failure(r)]
