# MVC-001 Phase B — Volatility Forecast Validation

**As of:** 2026-12-05 Asia/Calcutta  
**Rules:** `.cursor/rules/chronosentiment-core.mdc`  
**Predeclaration (locked before results):** `docs/CHRONOSENTIMENT_MVC001_PHASE_B_PREDECLARATION_2026-12-05.md` · repo `research/mvc001/phase_b/MVC001_PHASE_B_PREDECLARATION_2026-12-05.md`  
**Scope:** forecast **volatility magnitude** and **high–low range magnitude** only — not direction.  
**Frozen baselines:** EWMA λ=**0.94** (primary); causal UTC-hour seasonality (secondary); last-horizon **persistence** (benchmark). λ grid {0.90, 0.94, 0.97} reported side-by-side — **no selection on confirmatory data**.

---

## Windows (exploratory vs confirmatory)

| Label | Window (UTC) | Role |
| --- | --- | --- |
| **EXPLORATORY** | 2024-11-01 … 2026-10-31 | Phase A window (λ=0.94 chosen after seeing it) — reproduce only |
| **CONFIRMATORY-FORWARD** | 2026-11-01 … 2026-12-04 | Latest complete days after Phase A (34d); warm-start EWMA state from exploratory end |
| **CONFIRMATORY-BACKWARD** | 2023-11-01 … 2024-10-31 | Independent 12m before Phase A; cold start + 60d burn-in |

**Verification:** all monthly (backward) and daily (forward) zips matched `.CHECKSUM` sha256; 0 gaps/duplicates on loaded 1m; OHLC OK; timestamp units ms (2023–2024) / µs (2026 forward). Raw archives not committed.

**Evaluation:** non-overlapping horizon bars (primary); block bootstrap on MSE (block ≈ 1 day of bars); causal PIs from expanding standardized-residual quantiles `(y−f)/f` (P25–P75 → 50% band; P05–P95 → 90% band).

---

## Direct answers

### 1) How reliably can we forecast volatility magnitude?

**Reliably at 5m–1h; weakly at 1m.** Frozen EWMA(λ=0.94) ranks next realized vol well and beats persistence on QLIKE / log-MSE in every population at **15m** (primary).

| Population | 15m EWMA Spearman | 15m persist Spearman | EWMA QLIKE | Persist QLIKE | 50% PI cover | 90% PI cover |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| EXPLORATORY | **0.794** | 0.755 | **−11.51** | +217.8† | 0.47 | 0.88 |
| CONFIRMATORY-FORWARD | **0.771** | 0.726 | **−10.65** | −10.34 | 0.49 | 0.89 |
| CONFIRMATORY-BACKWARD | **0.787** | 0.754 | **−11.15** | +120.4† | 0.50 | 0.90 |

† Persistence QLIKE blows up when a near-zero last bar is used as a variance forecast — EWMA’s smoothing is the practical advantage, not only rank correlation.

**Confirmatory claim:** skill **replicates** forward (~1 month) and backward (12 months) without retuning.

### 2) How reliably can we forecast future range?

**Yes, at similar horizons**, via EWMA vol × causal expanding median(range/rvol) mapping (declared in protocol; not a new feature family).

| Population | 15m EWMA-mapped Spearman | Persist Spearman | Δ log-MSE vs persist |
| --- | ---: | ---: | ---: |
| EXPLORATORY | **0.744** | 0.680 | improves |
| CONFIRMATORY-FORWARD | **0.720** | 0.662 | improves |
| CONFIRMATORY-BACKWARD | **0.727** | 0.669 | improves |

50%/90% PI covers for range are similar to vol (~0.47–0.50 / ~0.88–0.90). Range is slightly harder than rvol in rank terms but still clearly forecastable vs persistence.

### 3) At which horizons is the forecast useful?

| Horizon | Role | Verdict |
| --- | --- | --- |
| **15m** | Primary | **Useful** — strongest EWMA edge vs persistence; confirmatory Spearman ~0.77–0.79 (rvol) |
| **5m** | Secondary | **Useful** — confirmatory Spearman ~0.72 (rvol), ~0.74 (range) |
| **1h** | Secondary | **Useful for ranking**, but **persistence nearly ties EWMA** on confirmatory (Spearman ~0.76–0.77 both); EWMA still preferred for PI stability / QLIKE |
| **1m** | Diagnostic | **Weak** — Spearman ~0.44–0.46; noise-dominated; not an operational magnitude horizon |

### 4) Under which conditions does quality improve or deteriorate?

- **Active regime (causal trailing tercile):** highest Spearman (often ~0.70+); absolute errors larger (higher vol).  
- **Quiet / normal:** lower rank skill (esp. short confirmatory-forward quiet n small); EWMA still beats wild persistence on QLIKE.  
- **Weekend vs weekday:** weekend Spearman often **higher** (less microstructure noise) though levels are lower.  
- **UTC hour:** skill present across hour blocks; seasonality alone is weak (15m Spearman ~0.30–0.40) — useful as conditioner, not standalone.  
- **Chronological halves:** exploratory and both confirmatory populations keep Spearman in a tight band (no collapse in the second half).

### 5) Does the baseline remain calibrated over time?

**Mostly yes.** Expanding residual-quantile PIs stay near nominal: ~47–50% cover for 50% bands and ~88–90% for 90% bands across exploratory and both confirmatory windows. Slight under-cover on 50% bands is consistent (bands a bit narrow). Chronological halves and month slices do not show a structural break that would invalidate λ=0.94.

**λ sensitivity (side-by-side, no selection):** on 15m rvol, {0.90, 0.94, 0.97} Spearmans are close; 0.97 slightly higher on exploratory/forward, 0.94≈0.97 on backward. Differences are small; **frozen 0.94 remains an honest primary** and was **not** re-chosen on confirmatory data.

---

## Headline numbers (15m primary, EWMA λ=0.94)

**EXPLORATORY (not for confirmation):** rvol Spearman 0.794; range 0.744; PI50/90 ≈ 0.47/0.88.

**CONFIRMATORY-FORWARD:** rvol Spearman **0.771**; range **0.720**; beats persist on log-MSE; PI50/90 ≈ 0.49/0.89.

**CONFIRMATORY-BACKWARD:** rvol Spearman **0.787**; range **0.727**; same qualitative ranking; PI50/90 ≈ 0.50/0.90.

---

## Honest limitations

- Candles only — no historical BBO, executable bid/ask returns, or exact intra-candle event order.  
- Range mapping uses a causal range/vol ratio, not a microstructure liquidity model.  
- Forward confirmatory is **34 days** (short); backward 12m carries more weight for replication.  
- Overlapping-horizon dependence handled by non-overlapping primary scores + day-block bootstrap — not a full HAC estimator.  
- No direction, GARCH, HAR, ML, opportunity engine, or Freeze/CDR changes.

---

## Artifacts

| Item | Path |
| --- | --- |
| Predeclaration | `research/mvc001/phase_b/MVC001_PHASE_B_PREDECLARATION_2026-12-05.md` |
| Script | `scripts/mvc001_phase_b_forecast_validate.py` |
| Scores CSV | `research/mvc001/phase_b/results/phase_b_scores.csv` |
| Full JSON | `research/mvc001/phase_b/results/phase_b_report.json` |
| Charts | `research/mvc001/phase_b/charts/*.png` |

---

## Bottom line

Phase B **confirms** Phase A’s exploratory claim: a frozen EWMA(λ=0.94), optionally lightly conditioned by causal hour seasonality, forecasts **near-term volatility and range magnitude** with durable rank skill at **5m–15m** (and usable 1h ranking), remains approximately **PI-calibrated**, and **replicates** on both a forward post-sample month and an independent prior year — without directional claims or parameter fishing on confirmation data.
