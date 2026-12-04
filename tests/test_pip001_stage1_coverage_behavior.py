"""Unit tests for offline T2 coverage behaviour analysis (no live capture)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from research.pip001_stage1.coverage_behavior import (
    MinuteAgg,
    build_report,
    build_sparse_uncertain_section,
    rollup_nonoverlapping,
    _fill_planned_minutes,
    load_health,
)
from research.pip001_stage1.live_snapshot import find_capture_processes, host_clock_probe


def _write_jsonl(path: Path, rows):
    with path.open("w") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


class TestRollupIndependence(unittest.TestCase):
    def test_nonoverlapping_5m_count(self):
        minutes = [MinuteAgg(minute_utc_ms=1_700_000_000_000 + i * 60_000) for i in range(12)]
        for i, m in enumerate(minutes):
            m.n_bbo = 10
            m.first_mid = 100.0
            m.last_mid = 100.0 + i * 0.01
            m.min_mid = 100.0
            m.max_mid = 100.1
            m.n_mid_ret = 5
            m.sum_mid_ret = 0.0
            m.sum_mid_ret_sq = 1e-8
        wins = rollup_nonoverlapping(minutes, 300)
        self.assertEqual(len(wins), 3)  # 12 minutes → 2 full +? 12/5 = 2 full + partial
        # 12 // 5 = 2 full windows of 5, then partial of 2
        self.assertEqual(wins[0].n_child_minutes, 5)
        self.assertEqual(wins[1].n_child_minutes, 5)
        self.assertEqual(wins[2].n_child_minutes, 2)
        self.assertEqual(wins[2].quality, "partial_trailing")


class TestZeroEventBuckets(unittest.TestCase):
    def test_planned_minutes_include_zeros(self):
        start = (1_700_000_000_000 // 60_000) * 60_000  # receive-minute aligned
        health = {"segments": [(start, start + 180_000, 1)], "gaps": []}
        minutes_map = {
            start: MinuteAgg(minute_utc_ms=start, n_bbo=3),
            start + 120_000: MinuteAgg(minute_utc_ms=start + 120_000, n_bbo=1),
        }
        filled = _fill_planned_minutes(minutes_map, start, start + 179_000, health)
        self.assertEqual(len(filled), 3)
        self.assertEqual(filled[1].n_bbo, 0)


class TestSparseUncertainSection(unittest.TestCase):
    def test_long_zero_stretch_stays_in_denominator_not_auto_dq(self):
        start = (1_700_000_000_000 // 60_000) * 60_000
        minutes = []
        # 10 active minutes, then 20 zero minutes, then 5 active
        for i in range(35):
            m = MinuteAgg(minute_utc_ms=start + i * 60_000)
            m.connected_fraction = 1.0
            if i < 10 or i >= 30:
                m.n_bbo = 50
                m.first_mid = 100.0
                m.last_mid = 100.1
                m.last_recv_ms = m.minute_utc_ms + 30_000
                m.first_recv_ms = m.minute_utc_ms + 1_000
                m.n_trades = 3
                m.trade_qty = 0.1
            minutes.append(m)
        health = {
            "events": [],
            "gaps": [],
            "segments": [(start, start + 35 * 60_000, 1)],
        }
        section = build_sparse_uncertain_section(
            minutes,
            health=health,
            wall_ms=35 * 60_000,
            book_path=Path("/tmp/does-not-need-to-exist-for-rules"),
            trade_path=None,
        )
        self.assertTrue(section["rules"]["remain_in_denominator"])
        self.assertFalse(section["rules"]["auto_outage"])
        self.assertFalse(section["rules"]["auto_dq"])
        self.assertFalse(section["rules"]["no_interpolation"] is False)
        self.assertGreaterEqual(len(section["intervals"]), 1)
        top = section["intervals"][0]
        self.assertEqual(top["classification"], "uncertain_while_connected")
        self.assertFalse(top["interpretation"]["auto_classified_as_outage"])
        self.assertFalse(top["interpretation"]["auto_classified_as_dq"])
        self.assertFalse(top["interpretation"]["interpolated"])
        self.assertAlmostEqual(top["fraction_of_session_wall"], 20 / 35.0, places=5)
        self.assertEqual(top["bbo_activity"]["n_bookTicker"], 0)
        self.assertIn("before_15m", top["neighbouring_periods"])
        dossier = top["dossier"]["measurements"]
        self.assertEqual(dossier["bbo_activity"]["n_updates"]["status"], "directly_observed")
        self.assertEqual(dossier["market_behaviour"]["mid_return_bps"]["status"], "unavailable")
        self.assertIn("context_A_preceding_15m", top["neighbour_context"])
        self.assertFalse(top["neighbour_context"]["continuity_across_boundary"])
        self.assertEqual(
            top["interval_research_findings"]["observed_zero_bbo_receipt"]["status"], "present"
        )
        self.assertEqual(
            top["interval_research_findings"]["observed_sparse_activity"]["status"],
            "present_as_receipt_intensity_only",
        )
        self.assertEqual(
            top["interval_research_findings"]["market_inactivity"]["status"], "not_established"
        )
        self.assertEqual(top["interval_research_findings"]["unresolved_observability"]["status"], "open")
        self.assertTrue(section["rules"]["connected_without_bbo_not_auto_outage"])
        self.assertTrue(section["rules"]["recorded_disconnect_is_confirmed_transport_interruption"])


class TestPgrepPattern(unittest.TestCase):
    def test_find_capture_processes_returns_list(self):
        # Must not raise; may be empty in CI
        procs = find_capture_processes()
        self.assertIsInstance(procs, list)

    def test_host_clock_probe_fields(self):
        probe = host_clock_probe()
        self.assertIn("analyzer_monotonic_ns", probe)
        self.assertIn("clock_boottime_supported", probe)
        self.assertIn("clock_realtime_ns", probe)
        self.assertIn("time_sync", probe)
        self.assertEqual(
            probe.get("classification", {}).get("clock_behaviour"),
            "STEPWISE_CLOCK_DIVERGENCE",
        )
        self.assertEqual(probe.get("classification", {}).get("clock_cause"), "UNRESOLVED")


class TestBuildReportSynthetic(unittest.TestCase):
    def test_end_to_end_synthetic(self):
        sid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        start = (1_700_000_000_000 // 60_000) * 60_000
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            health = [
                {
                    "event": "session_start",
                    "session_id": sid,
                    "connection_epoch": 0,
                    "receive_utc_ms": start,
                    "mono_ns": 100,
                    "n_bookTicker": 0,
                    "n_aggTrade": 0,
                    "url": "wss://example",
                },
                {
                    "event": "connected",
                    "session_id": sid,
                    "connection_epoch": 1,
                    "receive_utc_ms": start + 100,
                    "mono_ns": 200,
                    "fabricated_continuity": False,
                },
            ]
            books = []
            trades = []
            # 8 minutes of rising then falling mid
            for mi in range(8):
                for t in range(20):
                    recv = start + mi * 60_000 + t * 1000 + 500
                    mid = 100.0 + (0.05 * mi if mi < 4 else 0.05 * (7 - mi))
                    bid = mid - 0.01
                    ask = mid + 0.01
                    books.append(
                        {
                            "stream": "bookTicker",
                            "event_type": "BOOKTICKER_BBO_UPDATE",
                            "session_id": sid,
                            "receive_utc_ms": recv,
                            "mono_ns": 1_000_000_000 + mi * 60_000_000_000 + t * 1_000_000,
                            "bid": f"{bid:.8f}",
                            "ask": f"{ask:.8f}",
                            "bid_qty": "1.0",
                            "ask_qty": "1.2",
                            "bbo_ok": True,
                            "dq_flags": [],
                            "connection_epoch": 1,
                            "exchange_event_ts": None,
                        }
                    )
                trades.append(
                    {
                        "stream": "aggTrade",
                        "event_type": "AGGTRADE",
                        "session_id": sid,
                        "receive_utc_ms": start + mi * 60_000 + 10_000,
                        "mono_ns": 1_000_000_000 + mi * 60_000_000_000 + 10_000_000,
                        "qty": "0.5",
                        "price": "100",
                        "is_buyer_maker": mi % 2 == 0,
                        "connection_epoch": 1,
                    }
                )
            health.append(
                {
                    "event": "progress",
                    "session_id": sid,
                    "connection_epoch": 1,
                    "receive_utc_ms": start + 7 * 60_000 + 50_000,
                    "mono_ns": 1_000_000_000 + 7 * 60_000_000_000 + 50_000_000,
                    "n_bookTicker": len(books),
                    "n_aggTrade": len(trades),
                }
            )
            _write_jsonl(out / f"btcusdt_capture_health_{sid}.jsonl", health)
            _write_jsonl(out / f"btcusdt_bookTicker_{sid}.jsonl", books)
            _write_jsonl(out / f"btcusdt_aggTrade_{sid}.jsonl", trades)
            report = build_report(out_dir=out, session_id=sid)
            self.assertEqual(report["session_id"], sid)
            self.assertTrue(report["boundaries"]["no_diversity_score"])
            self.assertGreater(report["volume"]["n_bookTicker"], 0)
            self.assertEqual(
                report["capture_health"]["endpoint"]["kind"],
                "uncertain_absent_session_stop_last_market_event",
            )
            self.assertEqual(
                report["volume"]["n_bookTicker"],
                report["volume"]["n_bookTicker_immutable_journal"],
            )
            self.assertIn("mean_child_event_return_std", report["diversity_by_resolution"]["5m"]["distributions"])
            self.assertIn(
                "mean_spread_bps_time_weighted",
                report["diversity_by_resolution"]["5m"]["distributions"],
            )
            self.assertIn("coverage_findings", report)
            self.assertIn("5m", report["diversity_by_resolution"])
            h = load_health(out / f"btcusdt_capture_health_{sid}.jsonl")
            self.assertEqual(h["n_disconnect_or_error"], 0)
            self.assertEqual(h["n_forced_reconnect_requested"], 0)


if __name__ == "__main__":
    unittest.main()
