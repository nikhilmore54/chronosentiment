# PIP-001 Stage 1 — Test plan (certification)

**No fixed soak duration locked.** Use event-volume gates below; extend capture as needed for reconnect evidence.

## Automated (CI / unittest)

| ID | Criterion | Evidence |
| --- | --- | --- |
| U1 | BBO validate flags crossed/locked/parse | `tests/test_pip001_stage1_events_replay.py` |
| U2 | Normalize stamps `BOOKTICKER_BBO_UPDATE`; `exchange_event_ts is None` | same |
| U3 | Qty-only BBO fields preserved | same |
| U4 | `u` dup/reorder/gap diagnostics; gap ≠ lost claim | same |
| U5 | Durable journal survives reopen append without silent loss of prior lines | same |
| U6 | Deterministic raw replay fingerprint | same |

## Manual / live capture evidence

| ID | Criterion | How |
| --- | --- | --- |
| L1 | Persistence | Kill capture mid-session; confirm journal byte length stable; restart new session — prior file intact |
| L2 | Recovery | Force WS disconnect in-process (SIGUSR1 or FORCE_RECONNECT file); health shows `forced_reconnect_requested` and/or `disconnect_or_error`, then `connected` with new `connection_epoch`; `fabricated_continuity=false`; process PID unchanged |
| L3 | Clocks | DQ report: `mono_nondecreasing` · `recv_utc_backward_steps=0` |
| L4 | Event integrity | Dup/reorder counters; gap counts labeled diagnostic-only |
| L5 | Sanity | Invalid BBO retained with `dq_flags`; crossed flagged |
| L6 | Replay | `pip001_stage1_replay.py` / DQ `replay.deterministic=true` on live journal |

## Suggested minimum live volume before certification recommendation

| Metric | Suggested floor (revise with evidence) |
| --- | --- |
| bookTicker events | ≥ 50 000 |
| At least one reconnect or process restart drill | ≥ 1 documented |
| aggTrade complementary rows | ≥ 1 000 (if enabled) |

## Out of scope for this plan

Forecasting · opportunity management · labels · models · T3 purchase · trading.
