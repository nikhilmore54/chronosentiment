"""PIP-001 Stage 1 unit tests — normalization, DQ, durable journal, replay."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from research.pip001_stage1.events import (
    EVENT_BOOKTICKER_BBO_UPDATE,
    UpdateIdDiagnostics,
    normalize_book_ticker,
    validate_bbo,
)
from research.pip001_stage1.journal import DurableJsonlJournal, count_jsonl, iter_jsonl
from research.pip001_stage1.replay import assert_replay_deterministic, normalized_fingerprint, replay_raw_journal


def _raw_bt(u: int, bid: str, ask: str, bq: str = "1.0", aq: str = "2.0") -> str:
    data = {"u": u, "s": "BTCUSDT", "b": bid, "B": bq, "a": ask, "A": aq}
    return json.dumps({"stream": "btcusdt@bookTicker", "data": data}, separators=(",", ":"))


class TestBboValidation(unittest.TestCase):
    def test_ok(self):
        ok, flags = validate_bbo("100", "100.1", "1", "1")
        self.assertTrue(ok)
        self.assertEqual(flags, [])

    def test_crossed_retained_flag(self):
        ok, flags = validate_bbo("101", "100", "1", "1")
        self.assertFalse(ok)
        self.assertIn("CROSSED_BOOK", flags)

    def test_qty_only_still_valid_prices(self):
        # quantity-only BBO change still a valid book for validation
        ok, flags = validate_bbo("100", "100.1", "5", "0.5")
        self.assertTrue(ok)


class TestNormalize(unittest.TestCase):
    def test_bookticker_event_type_and_no_fabricated_ts(self):
        raw = _raw_bt(10, "100", "100.1", "3", "4")  # qty change possible
        row = normalize_book_ticker(
            raw,
            session_id="s1",
            receive_utc_ms=1_700_000_000_000,
            mono_ns=100,
            mono_ns_since_session=50,
        )
        assert row is not None
        self.assertEqual(row["event_type"], EVENT_BOOKTICKER_BBO_UPDATE)
        self.assertIsNone(row["exchange_event_ts"])
        self.assertEqual(row["update_id"], 10)
        self.assertEqual(row["bid_qty"], "3")
        self.assertIn("raw", row)

    def test_combined_stream_unwrap(self):
        raw = _raw_bt(11, "99", "99.5")
        row = normalize_book_ticker(raw, session_id="s", receive_utc_ms=1, mono_ns=1, mono_ns_since_session=0)
        assert row is not None
        self.assertEqual(row["symbol"], "BTCUSDT")


class TestUpdateIdDiagnostics(unittest.TestCase):
    def test_dup_reorder_gap_not_lost_claim(self):
        d = UpdateIdDiagnostics()
        self.assertFalse(d.observe(1)["numerical_gap"])
        g = d.observe(5)
        self.assertTrue(g["numerical_gap"])
        self.assertTrue(g["gap_not_lost_message"])
        self.assertEqual(g["gap_size"], 3)
        self.assertTrue(d.observe(5)["dup"])
        self.assertTrue(d.observe(4)["reorder"])


class TestJournalAndReplay(unittest.TestCase):
    def test_persist_across_reopen_and_deterministic_replay(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "bt.jsonl"
            rows = []
            with DurableJsonlJournal(path, fsync_every=1) as j:
                for i, (bid, bq) in enumerate([("100", "1"), ("100", "2"), ("100.2", "2")]):
                    # includes quantity-only change (100,1)->(100,2)
                    raw = _raw_bt(100 + i, bid, "100.5", bq, "3")
                    row = normalize_book_ticker(
                        raw,
                        session_id="sess",
                        receive_utc_ms=1_000 + i,
                        mono_ns=10_000 + i,
                        mono_ns_since_session=i,
                    )
                    assert row is not None
                    j.append(row)
                    rows.append(row)
            self.assertEqual(count_jsonl(path), 3)
            # simulate process restart: reopen append-only journal, prior lines intact
            with DurableJsonlJournal(path, fsync_every=1) as j2:
                raw = _raw_bt(200, "101", "101.5")
                row = normalize_book_ticker(
                    raw, session_id="sess2", receive_utc_ms=2_000, mono_ns=20_000, mono_ns_since_session=0
                )
                assert row is not None
                j2.append(row)
            self.assertEqual(count_jsonl(path), 4)
            # no fabricated continuity: session_id of last row differs; gap in u left as-is
            all_rows = list(iter_jsonl(path))
            self.assertEqual(all_rows[-1]["session_id"], "sess2")
            self.assertEqual(all_rows[0]["session_id"], "sess")
            rep = assert_replay_deterministic(path)
            self.assertTrue(rep["deterministic"])
            self.assertEqual(rep["n"], 4)
            a = replay_raw_journal(path)
            b = replay_raw_journal(path)
            self.assertEqual(normalized_fingerprint(a), normalized_fingerprint(b))
            self.assertEqual(a[1]["bid_qty"], "2")  # qty-only BBO update preserved


if __name__ == "__main__":
    unittest.main()
