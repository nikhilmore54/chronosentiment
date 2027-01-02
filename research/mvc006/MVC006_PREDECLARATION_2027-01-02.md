# MVC-006 — Predictive Forecast-Quality Predeclaration (Draft revision)

**As of:** 2027-01-02 Asia/Calcutta  
**Rules:** `.cursor/rules/chronosentiment-core.mdc` · `.cursor/rules/rp608-ofx.mdc` · `.cursor/rules/rp608-tick-volume-trade-filter.mdc`  
**Status:** DRAFT revision for review on PR #37. Not locked by merge. Not authorized to run.  
**Phase:** Predeclaration only. No fit, download, scoring, trading signal, recommendation integration, or Gate 5.  
**PR:** https://github.com/nikhilmore54/chronosentiment/pull/37  
**Branch:** `cursor/mvc006-predictive-predeclaration-359e`  
**Base tip at first draft:** `governance-hardening` `d2c0bee4920dd8603b3728caf7e7a1d26cc26be6`.  
**Store copy:** `docs/CHRONOSENTIMENT_MVC006_PREDECLARATION_2027-01-02.md`

This revision replaces the first MVC-006 draft. Anuj closed MVC-005 as **descriptive only**: no stable cross-window behavioural edge. G+S and R+B remain descriptive conditions. They may enter MVC-006 as **predeclared candidate features**. They are **not** proven predictive features.

**Candidate-set lock:** the features below are fixed in this document **before** any MVC-006 fit. MVC-005 results **must not** drop, merge, reweight, or retune them after they have been seen.

---

## Research question

On chronological walk-forward evaluation, does a **market-only baseline augmented with the predeclared candidate features** improve **forecast quality** versus the **same market-only baseline**, separately at **15m** and **1h**?

Forecast quality means calibrated probabilities, quantile / distributional accuracy, forecast error, and transition-probability accuracy. It does **not** mean a trading signal, recommendation, or after-cost edge.

MVC-005 recorded descriptive differences in G+S and R+B. That is **not** evidence of a stable subsequent-behaviour edge, and it is **not** a licence to treat those labels as proven predictors.

---

## 0. What this draft does not do

- No model fit, scoring run, or results artifact.
- No data download, gap repair, or cache rebuild.
- No feature search, lag search, threshold search, or post-result retune.
- No trading signal, recommendation integration, or transaction-cost evaluation.
- No Gate 5 advancement.
- No merge of PR #37, #38, or #39.
- No spec programme. One predeclaration. Stop.

---

## 1. Frozen inputs (reproduce, do not retune)

| Input | Lock | Source |
| --- | --- | --- |
| Venue / symbol | Binance Vision BTCUSDT Spot 1m klines | MVC-001 pipeline |
| Magnitude scale | EWMA variance λ=**0.94**; `σ̂_t`; `ρ̂_t` = `σ̂_t` × causal expanding median of `range_bps / rvol` | MVC-001 Phase B; MVC-003 §4 |
| Volatility state | quiet / normal / active = trailing 30d P33/P67 | MVC-002 |
| Shape references **B2** / **C** | frozen MVC-003 empirical-quantile constructs | MVC-003 |
| F1 | already tested; **not reopened** | MVC-004 |
| Price–flow labels | aggregated `I`; green/red/doji; G+B / G+S / R+S / R+B; QC rows | MVC-005 §2a–§3g |
| Quote fields | forbidden in four-window tables | MVC-004 / MVC-005 |
| Origin clip | scored origin open in `[lo, hi)`; 2022-10-31 leak forbidden | MVC-005 §1a |
| Quantile grid | `Q = {0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95}` | MVC-003 / MVC-005 |
| Aggregation | UTC calendar-complete 15m/1h bars; `t+1` = exact next scheduled interval; `I` from aggregated volumes | tip `research/mvc005/calendar_aggregate.py` |

Immutable: Freeze v1.0.0, labeler, CDR/PIP-001, MVC-001–004 artifacts, MVC-005 predeclaration. **Not modified.**

`I` is executed taker-volume imbalance on aggregated klines. It is **not** baseline OF ±0.30. Disagreement is **not** absorption.

---

## 2. Windows (separate; already examined; exploratory only)

All four MVC-005 windows have already been examined. They may support **exploratory development only**. They **cannot confirm** the MVC-006 predictive hypotheses. Prospective validation needs **genuinely future unseen observations** after this predeclaration is locked. Those future dates are **not** added here.

| Label | Declared half-open window (UTC) | MVC-006 role |
| --- | --- | --- |
| **PREVIOUSLY EXAMINED — 2024-11…2026-10** | `[2024-11-01, 2026-11-01)` | Exploratory development only |
| **PREVIOUSLY EXAMINED — FORWARD** | `[2026-11-01, 2026-12-05)` | Exploratory; thin. End date stays locked. Later complete days are **not** appended as confirmation |
| **PREVIOUSLY EXAMINED — BACKWARD** | `[2023-11-01, 2024-11-01)` | Exploratory long window. **Not** a confirmatory holdout |
| **PREVIOUSLY EXAMINED — HISTORICAL** | `[2022-11-01, 2023-11-01)` | Burn from **2022-09-01** only. **Not** independent confirmation |

Keep every table **separate** by window and by horizon. **Never pool.**

Scored-origin clip, burn-in, and thin-window rule (`unique scored days < 60` → INCONCLUSIVE / thin) follow MVC-005 §1a–§1c.

**What an authorized exploratory run could claim:** walk-forward forecast-quality comparison on previously examined windows, labelled exploratory.

**What it cannot claim:** confirmation of the predictive hypotheses; untouched holdout; independent replication of unseen data.

---

## 3. Horizons

- **15m** and **1h** are both scored.
- Results stay **separate**. Neither horizon is pooled into the other.
- **1m** is the aggregation source only.
- Non-overlapping completed calendar bars. Gaps preserved. No forward-fill.
- If the exact next scheduled interval is missing or incomplete, that origin is unscored for next-bar targets. Do not skip to a later bar.

A primary-horizon flip rule is **not** used. Each horizon stands on its own go/no-go table (§8).

---

## 4. Prediction targets (locked definitions)

All targets are next-bar objects predicted at the **end of completed origin bar `t`**. Information from `t+1` never enters the forecast.

Let `r_{t+1} = log(close_{t+1} / open_{t+1})`.  
Let `z^r_{t+1} = r_{t+1} / σ̂_t`, `z^ρ_{t+1} = rng_{t+1} / ρ̂_t`, `z^σ_{t+1} = rvol_{t+1} / σ̂_t`, with MVC-005 outcome definitions.  
If `σ̂_t` or `ρ̂_t` is ≤ 0 or non-finite, standardized targets are unscored.

| ID | Target | Forecast object | Quality reading |
| --- | --- | --- | --- |
| **T1 Direction** | Next-bar positive return | Calibrated probability `p̂_t = P(r_{t+1} > 0 \| information at t)` | Probability calibration and Brier / log-loss. **Not** a trading side. Doji / `r_{t+1} = 0` is its own outcome class and is **excluded** from the T1 binary denominator; count it |
| **T2 Range** | Next-bar standardized range `z^ρ_{t+1}` | Predictive quantiles on `Q` and the implied distribution | Pinball / CRPS-proxy accuracy and quantile calibration |
| **T3 Volatility** | Next-bar realized vol `rvol_{t+1}` | Point forecast `σ̂` from the frozen EWMA construct, optionally residual-adjusted only by the predeclared arms below | Forecast error (QLIKE, MAE on log rvol) and interval calibration |
| **T4 Tails** | Upside and downside tail events | Calibrated `P(z^r_{t+1} ≥` causal expanding P95 of prior `z^r`)` and `P(z^r_{t+1} ≤` causal expanding P05 of prior `z^r`)` | Probability calibration and event detection (Brier, reliability, average precision). Thresholds are **prior-only**, day-refit |
| **T5 Persistence / reversal** | Condition persistence; candle-direction persistence; candle-direction reversal | Transition probabilities with MVC-005 Q5 eligibility | Transition-probability accuracy (Brier / log-loss vs realized transitions) |

T1 is a **forecast-quality** probability. It is **not** an UP/DOWN order, not a recommendation, and not a Gate 5 input.

T5 uses `t+1` only as the realized transition. Eligibility follows MVC-005 Q5: condition transitions require `t+1` in {G+B, G+S, R+S, R+B}; candle-direction persistence/reversal requires a valid green or red `t+1`. Headline rows remain **G+S** and **R+B**, reported separately. G+B and R+S stay in the tables.

These are OHLCV candle outcomes. They are **not** executable bid/ask range.

---

## 5. Causal information and locked candidate set

Every forecast uses **prior-only** information available at the end of completed bar `t`.

### 5a. Market-only baseline features (locked)

Available at `t`, no price–flow candidate labels:

1. Frozen EWMA `σ̂_t` and `ρ̂_t`.
2. Completed-bar realized vol `rvol_t` and range `rng_t`.
3. MVC-002 volatility state at `t`.
4. Completed origin candle direction ∈ {green, red}. Doji origins are QC, not forced into green/red.
5. UTC hour of the origin open, `{0,…,23}`, as a predeclared seasonal covariate only.

Hour is **not** searched for a best bucket.

### 5b. Predeclared candidate features (locked; not proven)

Added **only** in the augmented arm, on the completed origin bar:

| ID | Candidate | Definition |
| --- | --- | --- |
| **K1** | **G+S** | green and `I < 0` |
| **K2** | **R+B** | red and `I > 0` |
| **K3** | **G+B** | green and `I > 0` (complete four-condition encoding) |
| **K4** | **R+S** | red and `I < 0` (complete four-condition encoding) |

K1 and K2 are the headline candidates. K3 and K4 stay in the encoding so agreement is not silently pooled into a residual class. Doji, `I = 0`, invalid flow, and invalid candles are **not** candidates; they fall back to the market-only forecast and are counted.

**Not in the candidate set:** continuous `I`, `|I|` bands, F1 reopen, F2, F3, F4, quote fields, extra lags, activity-tercile winners, hour winners. MVC-005 descriptives **must not** add or remove any Ki.

### 5c. Causality (hard)

- No completed-day high/low; no CDR-43 full-day terciles as same-day inputs.
- No `t+1` OHLC, volume, trade count, or taker-buy in the origin features.
- Expanding frequencies, quantiles, residual scales, and tail thresholds use **strictly prior** scored history, day-refit at UTC day start.
- No retune of EWMA λ, MVC-002 states, or MVC-005 label rules.

---

## 6. Two arms (simple baselines before any richer model)

Walk-forward, chronological, expanding after burn. At origin `t`, both arms use **prior** post-burn observations only.

| Arm | Information | Role |
| --- | --- | --- |
| **M — market-only** | §5a only | Baseline |
| **A — augmented** | §5a **plus** locked candidates K1–K4 | Same baseline, augmented |

Estimators are **empirical and walk-forward**, not a model search:

- **T1 / T4 / T5 probabilities:** expanding prior frequency in the arm’s conditioning cell; Laplace ε=1 at the expanding unconditional rate when the cell is thin. `n_min` = 50 (15m) / 30 (1h). Thin or ineligible cell → fall back to the coarser market-only cell, then to the expanding unconditional rate.
- **T2 quantiles:** expanding empirical quantiles of `z^ρ` in the arm’s cell; same Laplace / `n_min` / fallback path. This is the MVC-003 empirical-quantile family, not a new model.
- **T3 volatility:** arm **M** issues the frozen EWMA `σ̂_t`. Arm **A** may apply a prior-only cell median residual correction `rvol / σ̂` estimated on earlier bars in the same candidate cell; thin cell → uncorrected `σ̂_t`. λ stays 0.94.

No GARCH, HAR, neural net, or hyperparameter search. No fit against transaction costs.

**Matched origins:** M and A scored on the same eligible mask for each target. Report fallback counts.

B2 and C remain frozen **reference** constructs for T2 context. The **decision comparison** is A versus M.

---

## 7. Metrics and probability calibration

Score **non-overlapping** bars. Report `n`, unique scored days, and fallback counts. Uncertainty: day-block bootstrap, block = 1 UTC calendar day, **B = 500**, 90% CI on skill versus M. Secondary thin-every-4th-bar sign check on long windows.

Apply every metric **separately** by window × horizon × target. Never pool.

### 7a. Calibration (required on every probability target)

For T1, T4, and T5:

- Reliability table on predicted-probability bins `{[0,0.1), …, [0.9,1.0]}`.
- Mean predicted probability versus realized frequency, overall and by bin with `n ≥ n_min`.
- Calibration-in-the-large: `|mean(p̂) − mean(y)|`.
- A probability forecast that improves Brier **only** by becoming sharper while reliability worsens is **not** a calibration pass.

For T2: quantile calibration `fraction(z^ρ ≤ Q̂_τ)` versus `τ` on the declared Q grid; coverage of `[Q05,Q95]` and `[Q25,Q75]`.

For T3: coverage of frozen Phase B style residual bands if those bands are issued; otherwise coverage of the expanding prior 90% residual interval around the arm’s point forecast.

### 7b. Primary metrics by target

| Target | Primary score | Skill vs M | Supporting |
| --- | --- | --- | --- |
| **T1** | Brier score of `p̂` vs `1{r_{t+1}>0}` | `1 − Brier_A / Brier_M` | log-loss; reliability |
| **T2** | mean pinball of `z^ρ` on Q | `1 − pinball_A / pinball_M` | CRPS proxy on `{0.05,…,0.95}`; coverage |
| **T3** | QLIKE of the vol forecast | `1 − QLIKE_A / QLIKE_M` when QLIKE_M > 0; also MAE on log rvol | interval coverage |
| **T4** | Brier of upside tail **and** Brier of downside tail, reported **separately** | Brier skill vs M for each tail | average precision; reliability |
| **T5** | Brier of condition-persistence probability; Brier of candle-direction persistence; Brier of candle-direction reversal, reported **separately** | Brier skill vs M for each | log-loss; G+S and R+B rows separate |

T4 and T5 do **not** collapse to one pooled disagreement score.

---

## 8. Explicit go / no-go (exploratory only)

These labels apply **only** to previously examined windows. They **cannot confirm** MVC-006. Confirmation requires a later prospective lock on unseen future observations, with this candidate set and these metrics unchanged.

Apply **separately** to each window, each horizon, and each target family. Long exploratory windows for the agreement check are **BACKWARD** and **HISTORICAL**. The 2024-11…2026-10 window is exploratory development. FORWARD, if thin, is reported and does not decide the long-window label.

**Minimum effect (exploratory reporting):** primary skill of A vs M **> +1.0%** **and** day-block 90% CI entirely above 0. This reuses the MVC-003/004 reporting threshold. On examined windows it is **not** confirmation.

**Calibration gate:** A must not worsen the §7a calibration reading versus M. Operational rule: T1/T4/T5 calibration-in-the-large of A ≤ that of M + 0.02, **or** A’s reliability bins with `n ≥ n_min` are no farther from the diagonal than M’s. T2/T3: A coverage of the declared 90% interval stays inside `[0.85, 0.95]` **or** is no worse than M by more than 0.03.

| Label | Rule |
| --- | --- |
| **EXPLORATORY-GO** | On **both** long windows, the target’s primary skill meets min-effect **and** the calibration gate holds. Headline T4 requires **both** tails. Headline T5 requires condition persistence **and** candle-direction persistence; reversal is reported beside them |
| **NO-GO** | On **both** long windows, primary skill ≤ 0, or CI includes ≤ 0 with point skill < +1%, **or** the calibration gate fails |
| **INCONCLUSIVE** | Mixed long windows; only one long window meets min-effect; unique scored days < 60; or required cells thinner than `n_min` so the contrast is undefined |

A negative result is valid. EXPLORATORY-GO is **not** authorization to trade, recommend, or open Gate 5.

**Prospective confirmation (later gate, not this PR):** after Anuj locks this predeclaration, score the **unchanged** M vs A comparison on genuinely future unseen observations. Examined MVC-005 windows cannot be reused as that confirmation set.

---

## 9. Later gates (out of scope)

Forecast quality only in MVC-006.

- Recommendation integration is a **later** gate.
- Transaction-cost evaluation is a **later** gate.
- Trading signals, sizing, and Gate 5 are **later** gates and remain unauthorized.

---

## 10. Hard exclusions

- No trading signal; no recommendation; no after-cost claim.
- No profitability, opportunity, or executable-range claim.
- No PIP-001 reactivation.
- No GARCH / HAR / ML / feature search.
- No retune from MVC-005 results.
- No pooling of windows or of 15m with 1h.
- No confirmatory claim on previously examined windows.
- No Freeze / labeler / CDR edits.
- No absorption labels from candle aggregates.
- Research-only. Live authority unchanged.

---

## 11. Hard stop before any fit

This PR stops at the revised predeclaration.

**Not authorized:** any MVC-006 fit or score; any download; any trading or recommendation object; any Gate 5 step; merge of PR #37, #38, or #39.

Anuj reviews this revision. Any later change is a labelled amendment **before** a run. Fitting starts only after explicit authorization.

---

## 12. Deliverables (this PR)

1. This revision → `research/mvc006/MVC006_PREDECLARATION_2027-01-02.md`
2. Store copy → `docs/CHRONOSENTIMENT_MVC006_PREDECLARATION_2027-01-02.md`
3. **Stop.** Review only. Do not execute the research. Do not merge.

---

## 13. Remaining open choices

These stay open. MVC-005 results must not decide them.

1. **Prospective unseen window.** Confirmation needs future observations after lock. Start date, end date, and archive source are **not** chosen here.
2. **Authorization to run** exploratory MVC-006 scoring. This draft does not grant it.
3. **Whether EXPLORATORY-GO on T1** should later be allowed to inform a directional research gate. This draft scores T1 as forecast quality only.
4. **Hour as a market-only covariate.** Locked here as a predeclared seasonal input, not a searched bucket. Anuj may drop hour from M and A together.
5. **T3 residual correction** in arm A. Locked here as a prior-only cell median of `rvol / σ̂`. Anuj may restrict T3 to uncorrected EWMA in both arms.

Until those choices are settled, MVC-006 remains a draft predeclaration and a hard stop.
