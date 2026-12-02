"""PIP-001 Stage 1 — prospective market-data capture foundation (V1).

Scope: durable Binance Spot BTCUSDT bookTicker (+ complementary aggTrade),
DQ diagnostics, and deterministic raw replay.

NOT in scope: forecasting, opportunity management, labels, trading, D7/RP-608.
"""

__all__ = [
    "EVENT_BOOKTICKER_BBO_UPDATE",
    "normalize_book_ticker",
    "normalize_agg_trade",
    "validate_bbo",
    "UpdateIdDiagnostics",
    "replay_raw_journal",
]

from research.pip001_stage1.events import (
    EVENT_BOOKTICKER_BBO_UPDATE,
    UpdateIdDiagnostics,
    normalize_agg_trade,
    normalize_book_ticker,
    validate_bbo,
)
from research.pip001_stage1.replay import replay_raw_journal
