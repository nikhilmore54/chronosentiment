# PIP-001 Stage 1 — T2 capture foundation (V1)

**GO:** Stage 1 data infrastructure only (2026-12-02).  
**Not in scope:** forecasting, opportunity engine, labels, trading, T3 purchase, D7/RP-608.

## Event clock (V1)

`BOOKTICKER_BBO_UPDATE` — each distinct native Spot `@bookTicker` change to best bid/ask **price or quantity**.

`aggTrade` = complementary separate stream (does not trigger forecasts).

`update_id` (`u`) gaps are **diagnostic only** — not automatic lost-message claims.

## Commands

```bash
# Capture (requires websockets; paper/data only)
python3 scripts/pip001_stage1_capture.py --out-dir /var/tmp/pip001_t2

# DQ + replay certification report
python3 scripts/pip001_stage1_dq_report.py --out-dir /var/tmp/pip001_t2

# Corrected live snapshot (does not interrupt capture; fixed byte prefixes)
python3 scripts/pip001_stage1_live_snapshot.py \
  --out-dir /var/tmp/pip001_stage1_t2_live \
  --session-id <live-session-uuid>

# Offline T2 coverage behaviour report (Stage 2 evidence; Coverage Plan v0.1.1)
# Descriptive multi-scale analysis only — no labels/models/regime scores.
python3 scripts/pip001_stage1_coverage_behavior_report.py \
  --out-dir /var/tmp/pip001_stage1_t2_live \
  --session-id <closed-session-uuid>

# Same report against a fixed live snapshot prefix:
python3 scripts/pip001_stage1_coverage_behavior_report.py \
  --out-dir /var/tmp/pip001_stage1_t2_live \
  --session-id <live-session-uuid> \
  --snapshot-manifest /path/to/snapshot_manifest.json

# Replay fingerprint
python3 scripts/pip001_stage1_replay.py --journal /path/to/btcusdt_bookTicker_<session>.jsonl
```

## Tests

```bash
python3 -m unittest tests.test_pip001_stage1_events_replay -v
```

## Completion criteria

See store doc `CHRONOSENTIMENT_PIP001_STAGE1_IMPLEMENTATION_GO_2026-12-02.md` and in-repo `STAGE1_TEST_PLAN.md`.
