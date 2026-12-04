# PIP-001 Stage 2 — V1 labeler (Label Spec Freeze)

**Freeze policy version:** `pip001_label_spec_freeze_v1.0.0-20261204`  
**Authority:** Anuj FOUNDER GO 2026-12-04 ~09:06 IST (D1A+D2+D3)  
**Rules:** `.cursor/rules/chronosentiment-core.mdc`  
**Does not modify Stage 1 capture.**

## Generate

```bash
python3 scripts/pip001_stage2_label_generate.py \
  --book-jsonl /path/to/btcusdt_bookTicker_<session>.jsonl \
  --out /tmp/pip001_labels_<session>.json \
  --forecast-ledger-out /tmp/pip001_forecasts_<session>.jsonl \
  --session-id <uuid> \
  --slice-kind t2 \
  --boundary closed|snapshot_exception_20261203_124213 \
  --termination TERMINATION_UNVERIFIED   # session B only
```

`--forecast-ledger-out` writes the Prediction Contract §1a **tick forecast ledger**
(append-only JSONL; one record per eligible/valid BBO). It is **not** part of
`outcome_digest`. Historical Freeze V1 runs for `8a052e8f` did **not** retain this
ledger — do not fabricate it from episodes.

## Compare V1 vs persist_mid candidate

Proposal-only candidate (`pip001_proposal_v0.2.0-candidate_persist_mid`); Freeze
barriers/scorer unchanged. Does **not** overwrite V1 baseline labels.

```bash
python3 scripts/pip001_stage2_compare_proposals.py \
  --book-jsonl /path/to/btcusdt_bookTicker_<session>.jsonl \
  --out-dir artifacts/pip001_t2_offline_package/session_<id>/compare_persist_mid \
  --session-id <uuid> \
  --persist-n 5
```

## Repro check

```bash
python3 scripts/pip001_stage2_label_repro_check.py \
  --book-jsonl /path/to/btcusdt_bookTicker_<session>.jsonl
```

## Declared T2 slices

| Session | Boundary |
| --- | --- |
| `85efc001-d0c7-4026-9249-90f6c3d2c94d` | closed |
| `368f8e40-71b3-45d5-9e73-8fbdb0a50a56` | Dec-3 snapshot cutoff · open→`RIGHT_CENSORED` · `TERMINATION_UNVERIFIED` |

Expected host paths (when reachable): `/var/tmp/pip001_stage1_t2_live/…` and snapshot prefix for B.

## Stage offline tapes (immutable bytes)

```bash
python3 scripts/pip001_stage2_stage_offline_tapes.py \
  --source-root /path/to/pip001_stage1_t2_live \
  --out-dir artifacts/pip001_t2_offline_package
```

- A: full retained bookTicker journal  
- B: first **5,231,592,440** bytes only (Dec-3 snapshot cutoff)  
- health/aggTrade → `dq_aids/` only (not L1 substitutes)  
- Package files chmod read-only after SHA-256 verify
