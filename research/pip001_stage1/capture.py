"""PIP-001 Stage 1 hardened capture service (paper/data only)."""

from __future__ import annotations

import asyncio
import json
import signal
import time
import traceback
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

from research.pip001_stage1.events import (
    UpdateIdDiagnostics,
    normalize_agg_trade,
    normalize_book_ticker,
)
from research.pip001_stage1.journal import DurableJsonlJournal

DEFAULT_ENDPOINT = "wss://data-stream.binance.vision"
DEFAULT_SYMBOL = "btcusdt"


def utc_ms() -> int:
    return int(time.time() * 1000)


class Pip001Stage1Capture:
    """
    Durable Spot bookTicker (+ optional aggTrade) capture.

    Boundaries: no forecasting, no opportunity engine, no trading, no labels.

    SIGUSR1 (or touch of force_reconnect_path) forces an in-process WebSocket
    close for reconnect drills — process stays up; connection_epoch increments.
    """

    def __init__(
        self,
        out_dir: Path,
        *,
        symbol: str = DEFAULT_SYMBOL,
        endpoint: str = DEFAULT_ENDPOINT,
        include_aggtrade: bool = True,
        fsync_every: int = 1,
        session_id: Optional[str] = None,
    ):
        self.out_dir = Path(out_dir)
        self.symbol = symbol.lower()
        self.endpoint = endpoint.rstrip("/")
        self.include_aggtrade = include_aggtrade
        self.fsync_every = fsync_every
        self.session_id = session_id or str(uuid.uuid4())
        self.u_diag = UpdateIdDiagnostics()
        self.n_bt = 0
        self.n_agg = 0
        self.n_reconnect = 0
        self.connection_epoch = 0
        self._mono0 = time.monotonic_ns()
        self._stop = False
        self._force_reconnect = False
        self._ws = None
        self.force_reconnect_path = self.out_dir / f"{self.symbol}_FORCE_RECONNECT_{self.session_id}"

    def _paths(self) -> Dict[str, Path]:
        sid = self.session_id
        return {
            "bookTicker": self.out_dir / f"{self.symbol}_bookTicker_{sid}.jsonl",
            "aggTrade": self.out_dir / f"{self.symbol}_aggTrade_{sid}.jsonl",
            "health": self.out_dir / f"{self.symbol}_capture_health_{sid}.jsonl",
        }

    def _url(self) -> str:
        streams = [f"{self.symbol}@bookTicker"]
        if self.include_aggtrade:
            streams.append(f"{self.symbol}@aggTrade")
        base = self.endpoint
        if base.endswith("/ws"):
            base = base[: -len("/ws")]
        return f"{base}/stream?streams=" + "/".join(streams)

    def health(self, event: str, health_j: DurableJsonlJournal, **extra: Any) -> None:
        health_j.append(
            {
                "event": event,
                "session_id": self.session_id,
                "connection_epoch": self.connection_epoch,
                "receive_utc_ms": utc_ms(),
                "mono_ns": time.monotonic_ns(),
                "n_bookTicker": self.n_bt,
                "n_aggTrade": self.n_agg,
                "n_dup_u": self.u_diag.n_dup,
                "n_reorder_u": self.u_diag.n_reorder,
                "n_u_numerical_gaps": self.u_diag.n_numerical_gaps,
                "n_reconnect": self.n_reconnect,
                "note_u_gaps": "diagnostic_only_not_auto_lost_message",
                **extra,
            }
        )

    def _arm_force_reconnect_signal(self) -> None:
        def _handler(signum: int, frame: Any) -> None:
            self._force_reconnect = True

        try:
            signal.signal(signal.SIGUSR1, _handler)
        except (ValueError, OSError):
            # Not available on all platforms / non-main threads
            pass

    def _poll_force_reconnect_file(self) -> None:
        if self.force_reconnect_path.exists():
            self._force_reconnect = True
            try:
                self.force_reconnect_path.unlink()
            except OSError:
                pass

    async def run_forever(self) -> None:
        import websockets

        paths = self._paths()
        self.out_dir.mkdir(parents=True, exist_ok=True)
        url = self._url()
        self._arm_force_reconnect_signal()
        with DurableJsonlJournal(paths["health"], fsync_every=1) as health_j, DurableJsonlJournal(
            paths["bookTicker"], fsync_every=self.fsync_every
        ) as bt_j, DurableJsonlJournal(
            paths["aggTrade"], fsync_every=self.fsync_every
        ) as agg_j:
            self.health(
                "session_start",
                health_j,
                url=url,
                include_aggTrade=self.include_aggtrade,
                force_reconnect_path=str(self.force_reconnect_path),
                force_reconnect_signal="SIGUSR1",
            )
            while not self._stop:
                try:
                    async with websockets.connect(url, open_timeout=30, max_size=2**22) as ws:
                        self._ws = ws
                        self.connection_epoch += 1
                        self.health(
                            "connected",
                            health_j,
                            fabricated_continuity=False,
                        )
                        while not self._stop:
                            self._poll_force_reconnect_file()
                            if self._force_reconnect:
                                self._force_reconnect = False
                                self.health(
                                    "forced_reconnect_requested",
                                    health_j,
                                    reason="SIGUSR1_or_force_reconnect_file",
                                    fabricated_continuity=False,
                                )
                                await ws.close(code=4000, reason="pip001_forced_reconnect_drill")
                                self.n_reconnect += 1
                                self.health(
                                    "disconnect_or_error",
                                    health_j,
                                    reason="pip001_forced_reconnect_drill",
                                    close_code=4000,
                                    fabricated_continuity=False,
                                )
                                break
                            try:
                                raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
                            except asyncio.TimeoutError:
                                continue
                            recv_utc = utc_ms()
                            mono = time.monotonic_ns()
                            raw_s = raw if isinstance(raw, str) else raw.decode("utf-8", "replace")
                            try:
                                parsed = json.loads(raw_s)
                            except json.JSONDecodeError as e:
                                self.health("json_decode_fail", health_j, error=str(e), raw_prefix=raw_s[:200])
                                continue
                            bt = normalize_book_ticker(
                                raw_s,
                                session_id=self.session_id,
                                receive_utc_ms=recv_utc,
                                mono_ns=mono,
                                mono_ns_since_session=mono - self._mono0,
                                parsed=parsed,
                            )
                            if bt is not None:
                                u_note = self.u_diag.observe(bt.get("update_id"))
                                bt["u_diag"] = u_note
                                bt["connection_epoch"] = self.connection_epoch
                                bt_j.append(bt)
                                self.n_bt += 1
                                if self.n_bt % 5000 == 0:
                                    self.health("progress", health_j)
                                continue
                            if self.include_aggtrade:
                                ag = normalize_agg_trade(
                                    raw_s,
                                    session_id=self.session_id,
                                    receive_utc_ms=recv_utc,
                                    mono_ns=mono,
                                    parsed=parsed,
                                )
                                if ag is not None:
                                    ag["connection_epoch"] = self.connection_epoch
                                    agg_j.append(ag)
                                    self.n_agg += 1
                                    continue
                            self.health("unknown_message", health_j, raw_prefix=raw_s[:300])
                        self._ws = None
                except Exception as e:
                    self.n_reconnect += 1
                    self.health(
                        "disconnect_or_error",
                        health_j,
                        error=repr(e),
                        traceback=traceback.format_exc()[-800:],
                        fabricated_continuity=False,
                    )
                    await asyncio.sleep(min(30, 2 + self.n_reconnect))

    def request_stop(self) -> None:
        self._stop = True


async def amain(argv: Optional[list] = None) -> None:
    import argparse

    p = argparse.ArgumentParser(description="PIP-001 Stage 1 T2 capture (no trading/labels)")
    p.add_argument("--out-dir", type=Path, required=True)
    p.add_argument("--symbol", default=DEFAULT_SYMBOL)
    p.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    p.add_argument("--no-aggtrade", action="store_true")
    p.add_argument("--fsync-every", type=int, default=1)
    args = p.parse_args(argv)
    cap = Pip001Stage1Capture(
        args.out_dir,
        symbol=args.symbol,
        endpoint=args.endpoint,
        include_aggtrade=not args.no_aggtrade,
        fsync_every=args.fsync_every,
    )
    await cap.run_forever()


def main() -> None:
    asyncio.run(amain())


if __name__ == "__main__":
    main()
