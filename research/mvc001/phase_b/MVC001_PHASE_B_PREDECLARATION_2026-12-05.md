# MVC-001 Phase B — Volatility Forecast Validation (Predeclaration)

**As of:** 2026-12-05 Asia/Calcutta  
**Rules:** `.cursor/rules/chronosentiment-core.mdc`  
**Status:** LOCKED BEFORE RESULTS  
**Scope:** forecast **volatility magnitude** and **high–low range magnitude** only — not direction.

Phase A (`2024-11…2026-10`) chose λ=0.94 after seeing that window → treat Phase A window as **EXPLORATORY** only. Confirmatory claims require data unused for any choice.

---

## 1. Frozen baselines (no retuning)

| Role | Spec |
| --- | --- |
| Primary | EWMA variance on 1m squared log returns, **λ = 0.94**; horizon forecast = √(EWMA_var × n_bars) |
| Secondary conditioning | Causal UTC hour-of-day mean of the target (expanding, prior-only) — used as a blend `0.5·EWMA + 0.5·seasonal` and reported alone |
| Benchmark | Raw persistence: last completed horizon’s realized vol / range predicts the next |

No GARCH, HAR, ML, or new feature families.

## 2. Horizons and targets

| Horizon | Role |
| --- | --- |
| **15m** | Primary |
| 5m, 1h | Secondary |
| 1m | Diagnostic only |

**Targets (separate):** (1) next-bar realized vol √(Σ r²); (2) next-bar high–low range in bps = (H−L)/O×10⁴.  
Features never include completed-day H/L or any future bar.

## 3. Evaluation protocol

- Chronological walk-forward; burn-in **60 days** of the evaluation population (or available history when attaching confirmatory after exploratory).
- At origin *t*: seasonal estimates, residual quantiles, and regime labels use **only** information before *t*.
- Metrics: **QLIKE** (variance scale); MSE/MAE on **log** target; skill vs persistence benchmark; Spearman secondary; causal PI cover/width from trailing standardized-residual quantiles (declare: expanding |e|/ŷ median and P90 bands built on prior residuals only).
- Slices: causal quiet/normal/active (trailing 30d terciles of 15m rvol); UTC hour; weekday vs weekend; chronological blocks / months.
- Overlap: primary scores on **non-overlapping** horizon bars (stride = horizon); secondary uncertainty = **block bootstrap** on squared error (block ≈ 1 day of bars).
- λ sensitivity: fixed grid **{0.90, 0.94, 0.97}** reported side-by-side — **no selection on confirmatory data**.

## 4. Exploratory vs confirmatory split (declared now)

| Label | Window | Role |
| --- | --- | --- |
| **EXPLORATORY** | `2024-11-01 … 2026-10-31` UTC (Phase A) | Reproduce Phase A skill under this locked protocol; **not** for confirmatory claims |
| **CONFIRMATORY-FORWARD** | Daily 1m archives **`2026-11-01 … 2026-12-04`** UTC (all complete days after Phase A available at predeclaration; 2026-12-05 not yet published) | Primary confirmation; EWMA state may warm-start from end of exploratory series (causal carry) but **no parameter choice** on this window |
| **CONFIRMATORY-BACKWARD** | Monthly 1m **`2023-11-01 … 2024-10-31`** UTC (12 months before Phase A) | Independent replication; cold start with 60d burn-in inside this window |

Every table/figure in the report is labeled **exploratory** or **confirmatory**. Confirmatory prose claims use only confirmatory rows.

## 5. Data / integrity

Binance Vision BTCUSDT spot; sha256 `.CHECKSUM`; per-file timestamp unit (ms vs µs); gaps preserved (no ffill); OHLC sanity. Raw archives not committed.

## 6. Hard limits

No direction, H6, opportunity engine, strategy, Freeze/V1/V0.2/H3–H5/CDR edits. Candles cannot reconstruct BBO / executable bid–ask / intra-candle order.

## 7. Deliverables

Predeclaration (this file) → code under `scripts/mvc001_phase_b_*.py` → compact results `research/mvc001/phase_b/results/` → store report `docs/CHRONOSENTIMENT_MVC001_PHASE_B_VOLATILITY_FORECAST_VALIDATION_2026-12-05.md` → PR stacked on Phase A branch (open, not merged).
