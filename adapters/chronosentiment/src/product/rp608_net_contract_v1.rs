//! RP-608-COST-CONTRACT-V1 — accounting-only 5+1 net identity (D5 GO).
//!
//! Anuj D5 GO (~06:31 IST Wed Asia/Calcutta 2026-12-02):
//!   Fees     = (N_entry + N_exit) × 5 / 10_000
//!   Slippage = (N_entry + N_exit) × 1 / 10_000   // assumed modelling allowance
//!   Other    = 0
//!   Net      = Gross − Fees − Slippage − Other
//!
//! Invariant: |Net − (G − F − S − O)| < 0.02 → else DATA_MEASUREMENT.
//! Journals immutable — this module never rewrites historical JSONL.
//! Must stay byte-for-byte semantic-identical to `scripts/rp608_net_contract_v1.py`.
//! Aligned with `.cursor/rules/chronosentiment-core.mdc` §3b/§3c.

use serde::{Deserialize, Serialize};

pub const COST_CONTRACT_ID: &str = "RP-608-COST-CONTRACT-V1";
pub const FEE_BPS_PER_LEG: f64 = 5.0;
pub const SLIPPAGE_BPS_PER_LEG: f64 = 1.0;
pub const OTHER_USDT: f64 = 0.0;
pub const NET_INVARIANT_TOL_USDT: f64 = 0.02;
pub const DATA_MEASUREMENT: &str = "DATA_MEASUREMENT";
pub const DATA_VALID: &str = "VALID";

/// Round half-away-from-zero to `dp` decimals (matches Python contract helper).
pub fn round_dp(x: f64, dp: i32) -> f64 {
    if x.is_nan() {
        return x;
    }
    let factor = 10f64.powi(dp);
    let scaled = x * factor;
    let rounded = if scaled >= 0.0 {
        (scaled + 0.5).floor()
    } else {
        (scaled - 0.5).ceil()
    };
    rounded / factor
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct NetContractV1 {
    pub cost_contract_id: String,
    pub fee_bps_per_leg: f64,
    pub slippage_bps_per_leg: f64,
    pub entry_notional_usdt: f64,
    pub exit_notional_usdt: f64,
    pub gross_pnl_usdt: f64,
    pub fees_usdt: f64,
    pub slippage_usdt: f64,
    pub other_usdt: f64,
    pub friction_usdt: f64,
    pub net_pnl_usdt: f64,
    pub net_identity_residual_usdt: f64,
    pub invariant_ok: bool,
    pub data_quality_status: String,
}

/// Compute Fees / Slip / Other / Net under the locked 5+1 contract.
pub fn compute_net_contract_v1(
    gross_pnl: f64,
    entry_notional: f64,
    exit_notional: f64,
) -> NetContractV1 {
    compute_net_contract_v1_with(
        gross_pnl,
        entry_notional,
        exit_notional,
        FEE_BPS_PER_LEG,
        SLIPPAGE_BPS_PER_LEG,
        OTHER_USDT,
        NET_INVARIANT_TOL_USDT,
    )
}

pub fn compute_net_contract_v1_with(
    gross_pnl: f64,
    entry_notional: f64,
    exit_notional: f64,
    fee_bps_per_leg: f64,
    slippage_bps_per_leg: f64,
    other_usdt: f64,
    tol_usdt: f64,
) -> NetContractV1 {
    let turnover = entry_notional + exit_notional;
    let fees_raw = turnover * (fee_bps_per_leg / 10000.0);
    let slip_raw = turnover * (slippage_bps_per_leg / 10000.0);

    let fees = round_dp(fees_raw, 4);
    let slip = round_dp(slip_raw, 4);
    let other_r = round_dp(other_usdt, 4);
    let gross = round_dp(gross_pnl, 2);
    let friction = round_dp(fees + slip + other_r, 4);
    let net = round_dp(gross - fees - slip - other_r, 2);

    let expected = gross - fees - slip - other_r;
    let residual = (net - expected).abs();
    let invariant_ok = residual < tol_usdt;

    NetContractV1 {
        cost_contract_id: COST_CONTRACT_ID.to_string(),
        fee_bps_per_leg,
        slippage_bps_per_leg,
        entry_notional_usdt: round_dp(entry_notional, 4),
        exit_notional_usdt: round_dp(exit_notional, 4),
        gross_pnl_usdt: gross,
        fees_usdt: fees,
        slippage_usdt: slip,
        other_usdt: other_r,
        friction_usdt: friction,
        net_pnl_usdt: net,
        net_identity_residual_usdt: round_dp(residual, 6),
        invariant_ok,
        data_quality_status: if invariant_ok {
            DATA_VALID.to_string()
        } else {
            DATA_MEASUREMENT.to_string()
        },
    }
}

/// Validate stamped G/F/S/O/N without recomputing fee rates.
pub fn validate_net_identity(
    gross_pnl_usdt: f64,
    fees_usdt: f64,
    slippage_usdt: f64,
    other_usdt: f64,
    net_pnl_usdt: f64,
) -> (bool, f64) {
    let expected = gross_pnl_usdt - fees_usdt - slippage_usdt - other_usdt;
    let residual = (net_pnl_usdt - expected).abs();
    (residual < NET_INVARIANT_TOL_USDT, residual)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn five_plus_one_parity_happy_path() {
        // Ne=1000, Nx=1000 → fees=1.0, slip=0.2, friction=1.2
        let c = compute_net_contract_v1(2.40, 1000.0, 1000.0);
        assert!((c.fees_usdt - 1.0).abs() < 1e-12);
        assert!((c.slippage_usdt - 0.2).abs() < 1e-12);
        assert!((c.other_usdt - 0.0).abs() < 1e-12);
        assert!((c.friction_usdt - 1.2).abs() < 1e-12);
        assert!((c.net_pnl_usdt - 1.2).abs() < 1e-12);
        assert!(c.invariant_ok);
        assert_eq!(c.data_quality_status, DATA_VALID);
        assert_eq!(c.cost_contract_id, COST_CONTRACT_ID);
    }

    #[test]
    fn rounding_stable_on_asymmetric_exit_notional() {
        // exit notional slightly off entry
        let c = compute_net_contract_v1(-3.45678, 1000.0, 1005.5);
        let expected = c.gross_pnl_usdt - c.fees_usdt - c.slippage_usdt - c.other_usdt;
        assert!((c.net_pnl_usdt - expected).abs() < NET_INVARIANT_TOL_USDT);
        assert!(c.invariant_ok);
        // Fee = 2005.5 * 5/10000 = 1.00275 → 1.0028; slip = 0.20055 → 0.2006
        assert!((c.fees_usdt - 1.0028).abs() < 1e-9);
        assert!((c.slippage_usdt - 0.2006).abs() < 1e-9);
    }

    #[test]
    fn measurement_failure_when_stamped_net_breaks_identity() {
        let (ok, residual) = validate_net_identity(1.2, 1.0, 0.2, 0.0, -1.2);
        assert!(!ok);
        assert!(residual > NET_INVARIANT_TOL_USDT);
    }

    #[test]
    fn legacy_double_friction_residual_detected() {
        // D1 pattern: stamped friction ~1.20 but net ≈ gross − 2.40
        let gross = 1.2;
        let fees = 1.0;
        let slip = 0.2;
        let net = gross - 2.4; // double-applied all-in
        let (ok, residual) = validate_net_identity(gross, fees, slip, 0.0, net);
        assert!(!ok);
        assert!((residual - 1.2).abs() < 1e-9);
    }
}
