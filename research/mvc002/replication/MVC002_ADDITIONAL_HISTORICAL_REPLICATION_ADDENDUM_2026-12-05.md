# MVC-002 — Additional Historical Replication (Addendum)

**As of:** 2026-12-05 Asia/Calcutta  
**Rules:** `.cursor/rules/chronosentiment-core.mdc`  
**Status:** LOCKED BEFORE RESULTS  
**Not** a new predeclaration programme — method is the **frozen MVC-002** protocol.

## New window

| Item | Choice |
| --- | --- |
| Evaluation | **2022-11-01 … 2023-10-31 UTC** (ADDITIONAL HISTORICAL REPLICATION) |
| Burn-in data | **2022-09-01 onward** (covers required 60-day burn-in before evaluation) |
| Label | Results reported **separately** from EXPLORATORY / CONFIRMATORY-FORWARD / CONFIRMATORY-BACKWARD |

## Method (unchanged)

Identical to MVC-002 predeclaration: 15m primary; 30d causal quiet/normal/active (P33/P67); expansion/contraction ratio **1.5** with P67/P33 gates; shock = trailing **P99**; EWMA λ=**0.94** (+ slow 0.99 ratio); walk-forward logit + state/hour conditional + base-rate baselines; Brier / skill / AUC / AP / calibration / lead; day-block bootstrap; gaps preserved, no ffill.

**No** threshold retune, predictor selection, period pooling, or retrospective edit of the MVC-002 predeclaration. Phase A / Phase B / existing MVC-002 artifacts **not modified**.

## Integrity

Binance Vision BTCUSDT spot monthly 1m: sha256 `.CHECKSUM`, timestamp units (expect **ms** in this period), gaps/duplicates/OHLC checks before analysis.
