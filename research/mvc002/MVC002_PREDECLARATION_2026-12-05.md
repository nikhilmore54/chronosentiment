# MVC-002 — Volatility State & Transition Forecasting (Predeclaration)

**As of:** 2026-12-05 Asia/Calcutta  
**Rules:** `.cursor/rules/chronosentiment-core.mdc`  
**Status:** LOCKED BEFORE RESULTS  
**Frozen reference:** EWMA λ=**0.94** on 1m squared log returns (Phase B).  
**Phase B artifacts:** immutable — not altered.

Goal: anticipate **volatility-state changes and shocks**, not direction or profitability.

---

## 1. Windows (same split as Phase B)

| Label | Window (UTC) |
| --- | --- |
| **EXPLORATORY** | 2024-11-01 … 2026-10-31 |
| **CONFIRMATORY-FORWARD** | 2026-11-01 … latest complete day (at this writing: **2026-12-04**; extend if newer days appear before run) |
| **CONFIRMATORY-BACKWARD** | 2023-11-01 … 2024-10-31 |

Any definition/threshold choice: exploratory only → freeze → evaluate unchanged on confirmatory. Label every result.

## 2. Causal states (no full-sample labels)

At each 15m origin *t* (primary; 5m/1h secondary for persistence only):

- Trailing window **W = 30 days** of prior same-horizon rvol (causal; shift-1).
- **Quiet / normal / active** = ≤P33 / (P33,P67) / ≥P67 of that trailing distribution.
- Burn-in: first W bars unlabeled (−1).

## 3. Causal events (future-vs-current vol ratio)

Declared on **next** horizon bar vs current (predict at end of bar *t* for bar *t+1*):

| Event | Definition (locked) |
| --- | --- |
| **Expansion** | `rvol_{t+1} / rvol_t ≥ 1.5` and `rvol_{t+1} ≥` trailing P67 |
| **Contraction** | `rvol_{t+1} / rvol_t ≤ 1/1.5` and `rvol_{t+1} ≤` trailing P33 |
| **Shock** | `rvol_{t+1} ≥` trailing **P99** (causal) |

No threshold search on confirmatory. Ratio 1.5 and P67/P33/P99 fixed here.

## 4. Predictors (transparent, causal only)

Available at *t* (before *t+1*):

1. `log(EWMA_fast / EWMA_slow)` with λ_fast=0.94, λ_slow=0.99 (both on 1m rv²; slow = more persistent)  
2. Current state (quiet/normal/active one-hots)  
3. Causal UTC-hour expansion/contraction/shock empirical frequency (expanding prior-only)  
4. Recent vol change: `log(rvol_t / rvol_{t-1})`  
5. Optional: `log(volume_t)` and `log(1+n_trades_t)` — included only as secondary features; headline models use (1)–(4)

**Baselines:**

- **Base rate:** expanding prior event frequency (global).  
- **State-conditional frequency:** expanding P(event | current state).  
- **Hour-conditional frequency:** expanding P(event | UTC hour).  
- **Simple logistic:** walk-forward expanding MLE on features (1)–(4); refit daily; no regularization search; coefficients re-estimated chronologically only.

## 5. Metrics & uncertainty

Brier + Brier skill vs base rate and vs state-persistence frequency; log loss; AUC; average precision (PR) for rare events; reliability (decile calibration); **lead check:** among true expansions/shocks, fraction where predictor score at *t* exceeds its causal P80 **before** `rvol_t` itself exceeds trailing P80 (anticipation vs coincidence).  
EWMA magnitude **failure analysis:** when |log(y/f)| of Phase-B EWMA is in its top causal quintile — rates by state, hour block, weekend, recent shock (prior bar), and in ±2 bars of transitions.  
Primary: **non-overlapping** bars; rare-event CIs: **day-block bootstrap** on Brier (block = 1 day of bars). Report raw event counts.

## 6. Horizons & hard limits

15m primary for events; 5m/1h for state persistence/transitions. No GARCH/HAR/ML; no direction/H6/opportunity engine; no Freeze/V1/CDR edits; candle-only limitations stated.

## 7. Deliverables

This predeclaration → `scripts/mvc002_*.py` → `research/mvc002/results/*` → store report `docs/CHRONOSENTIMENT_MVC002_VOLATILITY_STATE_TRANSITION_FORECASTING_2026-12-05.md` → PR stacked on Phase B `#26`.
