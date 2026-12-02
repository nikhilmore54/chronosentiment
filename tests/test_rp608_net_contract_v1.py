#!/usr/bin/env python3
"""D5 GO — RP-608-COST-CONTRACT-V1 parity / rounding / measurement tests.

Accounting-only 5+1. Journals immutable. Aligned with
`.cursor/rules/chronosentiment-core.mdc` §3b/§3c.
"""

from __future__ import annotations

import unittest

from scripts.rp608_net_contract_v1 import (
    COST_CONTRACT_ID,
    DATA_MEASUREMENT,
    DATA_VALID,
    FEE_BPS_PER_LEG,
    NET_INVARIANT_TOL_USDT,
    SLIPPAGE_BPS_PER_LEG,
    compute_net_contract_v1,
    is_measurement_failure,
    recompute_from_outcome,
    stamp_close_accounting,
    unqualified_closed_outcomes,
    validate_net_identity,
)


class TestNetContractV1Parity(unittest.TestCase):
    def test_constants_locked(self):
        self.assertEqual(FEE_BPS_PER_LEG, 5.0)
        self.assertEqual(SLIPPAGE_BPS_PER_LEG, 1.0)
        self.assertEqual(COST_CONTRACT_ID, "RP-608-COST-CONTRACT-V1")
        self.assertEqual(NET_INVARIANT_TOL_USDT, 0.02)

    def test_happy_path_five_plus_one(self):
        # Ne=Nx=1000 → fees=1.0, slip=0.2, friction=1.2
        c = compute_net_contract_v1(2.40, 1000.0, 1000.0)
        self.assertAlmostEqual(c["fees_usdt"], 1.0, places=6)
        self.assertAlmostEqual(c["slippage_usdt"], 0.2, places=6)
        self.assertAlmostEqual(c["other_usdt"], 0.0, places=6)
        self.assertAlmostEqual(c["friction_usdt"], 1.2, places=6)
        self.assertAlmostEqual(c["net_pnl_usdt"], 1.2, places=6)
        self.assertTrue(c["invariant_ok"])
        self.assertEqual(c["data_quality_status"], DATA_VALID)
        # Identity: Net == G − F − S − O
        expected = (
            c["gross_pnl_usdt"]
            - c["fees_usdt"]
            - c["slippage_usdt"]
            - c["other_usdt"]
        )
        self.assertLess(abs(c["net_pnl_usdt"] - expected), 0.02)

    def test_rust_parity_vectors(self):
        """Vectors mirrored in adapters/.../rp608_net_contract_v1.rs tests."""
        cases = [
            (2.40, 1000.0, 1000.0, 1.0, 0.2, 1.2),
            (-3.45678, 1000.0, 1005.5, 1.0028, 0.2006, None),
            (0.0, 1000.0, 1000.0, 1.0, 0.2, -1.2),
            (1.2, 1000.0, 1000.0, 1.0, 0.2, 0.0),
        ]
        for gross, ne, nx, fees, slip, net in cases:
            with self.subTest(gross=gross, ne=ne, nx=nx):
                c = compute_net_contract_v1(gross, ne, nx)
                self.assertAlmostEqual(c["fees_usdt"], fees, places=6)
                self.assertAlmostEqual(c["slippage_usdt"], slip, places=6)
                if net is not None:
                    self.assertAlmostEqual(c["net_pnl_usdt"], net, places=6)
                self.assertTrue(c["invariant_ok"])


class TestNetContractV1Rounding(unittest.TestCase):
    def test_asymmetric_exit_notional_rounding(self):
        c = compute_net_contract_v1(-3.45678, 1000.0, 1005.5)
        # 2005.5 * 5/10000 = 1.00275 → 1.0028; *1/10000 = 0.20055 → 0.2006
        self.assertAlmostEqual(c["fees_usdt"], 1.0028, places=6)
        self.assertAlmostEqual(c["slippage_usdt"], 0.2006, places=6)
        self.assertEqual(c["gross_pnl_usdt"], -3.46)
        expected = c["gross_pnl_usdt"] - c["fees_usdt"] - c["slippage_usdt"] - c["other_usdt"]
        self.assertLess(abs(c["net_pnl_usdt"] - expected), 0.02)
        self.assertTrue(c["invariant_ok"])

    def test_stamp_close_accounting_fields(self):
        plan = {
            "simulated_notional_usdt": 1000.0,
            "simulated_quantity": 0.01,
            "exit_price": 100000.0,
            "direction": "SHORT",
        }
        acct = stamp_close_accounting(plan, 2.40)
        self.assertEqual(plan["cost_contract_id"], COST_CONTRACT_ID)
        self.assertEqual(plan["data_quality_status"], DATA_VALID)
        self.assertIn("fees_usdt", plan)
        self.assertIn("slippage_usdt", plan)
        self.assertIn("other_usdt", plan)
        self.assertAlmostEqual(plan["net_pnl_usdt"], acct["net_pnl_usdt"], places=6)


class TestNetContractV1MeasurementFailures(unittest.TestCase):
    def test_validate_detects_double_friction_d1_pattern(self):
        # Stamped fees+slip = 1.2 but net = gross − 2.4 (legacy Rust bug)
        ok, residual = validate_net_identity(
            gross_pnl_usdt=1.2,
            fees_usdt=1.0,
            slippage_usdt=0.2,
            other_usdt=0.0,
            net_pnl_usdt=-1.2,
        )
        self.assertFalse(ok)
        self.assertAlmostEqual(residual, 1.2, places=6)

    def test_is_measurement_failure_on_status(self):
        self.assertTrue(
            is_measurement_failure({"data_quality_status": DATA_MEASUREMENT, "net_pnl_usdt": 0})
        )
        self.assertFalse(
            is_measurement_failure(
                {
                    "data_quality_status": DATA_VALID,
                    "gross_pnl_usdt": 1.2,
                    "fees_usdt": 1.0,
                    "slippage_usdt": 0.2,
                    "other_usdt": 0.0,
                    "net_pnl_usdt": 0.0,
                }
            )
        )

    def test_unqualified_excludes_measurement(self):
        rows = [
            {
                "data_quality_status": DATA_VALID,
                "gross_pnl_usdt": 1.2,
                "fees_usdt": 1.0,
                "slippage_usdt": 0.2,
                "other_usdt": 0.0,
                "net_pnl_usdt": 0.0,
            },
            {
                "data_quality_status": DATA_MEASUREMENT,
                "gross_pnl_usdt": 1.2,
                "fees_usdt": 1.0,
                "slippage_usdt": 0.2,
                "other_usdt": 0.0,
                "net_pnl_usdt": -1.2,
            },
        ]
        clean = unqualified_closed_outcomes(rows)
        self.assertEqual(len(clean), 1)
        self.assertEqual(clean[0]["data_quality_status"], DATA_VALID)

    def test_recompute_offline_does_not_mutate_row(self):
        row = {
            "entry_price": 100000.0,
            "exit_price": 99900.0,
            "simulated_quantity": 0.01,
            "simulated_notional_usdt": 1000.0,
            "direction": "SHORT",
            "net_pnl_usdt": -99.0,  # bogus historical stamp left alone
        }
        before = dict(row)
        acct = recompute_from_outcome(row)
        self.assertIsNotNone(acct)
        self.assertEqual(row, before)  # journals immutable
        self.assertTrue(acct["invariant_ok"])
        # SHORT: gross = (100000-99900)*0.01 = 1.0
        self.assertAlmostEqual(acct["gross_pnl_usdt"], 1.0, places=6)


if __name__ == "__main__":
    unittest.main()
