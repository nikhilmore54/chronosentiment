# MVC-006 — Predictive Forecast-Quality Predeclaration (Draft amendment)

**As of:** 2027-01-02 Asia/Calcutta  
**Rules:** `.cursor/rules/chronosentiment-core.mdc` · `.cursor/rules/rp608-ofx.mdc` · `.cursor/rules/rp608-tick-volume-trade-filter.mdc`  
**Status:** DRAFT amendment for review on PR #37. Architecture approved in principle. **Not locked. Not merged. Not authorized to run.**  
**Phase:** Predeclaration only. No fit, score, download, trading signal, recommendation integration, or Gate 5.  
**PR:** https://github.com/nikhilmore54/chronosentiment/pull/37  
**Branch:** `cursor/mvc006-predictive-predeclaration-359e`  
**Store copy:** `docs/CHRONOSENTIMENT_MVC006_PREDECLARATION_2027-01-02.md`

Anuj closed MVC-005 as **descriptive only**: mixed / no stable cross-window behavioural edge. G+S and R+B stay in the predeclared candidate set. They are **not** dropped because MVC-005 was mixed. They are **not** proven predictive features.

**Candidate-set lock:** K1–K4 are fixed here **before** any MVC-006 fit. MVC-005 results **must not** drop, merge, reweight, or retune them.

---

## Research question

On chronological walk-forward evaluation, does **Arm A** (market-only baseline augmented with the predeclared candidate features) improve **forecast quality** versus **Arm M** (the same market-only baseline), separately at **15m** and **1h**?

Forecast quality means calibrated probabilities, quantile accuracy on the locked grid, volatility forecast error and calibration, and transition-probability accuracy. It does **not** mean a trading signal, recommendation, or after-cost edge.

---

## 0. What this draft does not do

- No model fit, scoring run, or results artifact.
- No data download, gap repair, or cache rebuild.
- No feature search, lag search, threshold search, hour search, or post-result retune.
- No trading signal, recommendation integration, or transaction-cost evaluation.
- No Gate 5 advancement.
- No merge of PR #37, #38, or #39.
- No spec programme. One predeclaration. Stop.

---

## 1. Frozen inputs (reproduce, do not retune)

| Input | Lock | Source |
| --- | --- | --- |
| Venue / symbol | Binance Vision BTCUSDT Spot 1m klines | MVC-001 pipeline |
| Magnitude scale | EWMA variance λ=**0.94**; `σ̂_t` is **volatility**; `ρ̂_t` = `σ̂_t` × causal expanding median of `range_bps / rvol` | MVC-001 Phase B; MVC-003 §4 |
| Volatility state | quiet / normal / active = trailing 30d P33/P67 | MVC-002 |
| Price–flow labels | aggregated `I`; green/red/doji; G+B / G+S / R+S / R+B; QC rows | MVC-005 §2a–§3g |
| Quote fields | forbidden in four-window tables | MVC-004 / MVC-005 |
| Origin clip | scored origin open in `[lo, hi)`; 2022-10-31 leak forbidden | MVC-005 §1a |
| Quantile grid | `Q = {0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95}` — **seven** locked quantiles | MVC-003 / MVC-005 |
| Aggregation | UTC calendar-complete 15m/1h bars; `t+1` = exact next scheduled interval; `I` from aggregated volumes | `research/mvc005/calendar_aggregate.py` |
| Cell minimum | `n_min` = **50** (15m) / **30** (1h) prior observations in the cell | MVC-003 |

Immutable: Freeze v1.0.0, labeler, CDR/PIP-001, MVC-001–004 artifacts, MVC-005 predeclaration. **Not modified.**

`I` is executed taker-volume imbalance on aggregated klines. It is **not** baseline OF ±0.30. Disagreement is **not** absorption.

Continuous values `σ̂_t`, `ρ̂_t`, `rvol_t`, and `rng_t` are **scaling or point-forecast inputs**. They are **not** cell dimensions.

---

## 2. Windows (separate; already examined; exploratory only)

All four MVC-005 windows have already been examined. They may support **exploratory development only**. They **cannot confirm** the MVC-006 predictive hypotheses.

| Label | Declared half-open window (UTC) | MVC-006 role |
| --- | --- | --- |
| **PREVIOUSLY EXAMINED — 2024-11…2026-10** | `[2024-11-01, 2026-11-01)` | Exploratory development only |
| **PREVIOUSLY EXAMINED — FORWARD** | `[2026-11-01, 2026-12-05)` | Exploratory; thin. End date stays locked |
| **PREVIOUSLY EXAMINED — BACKWARD** | `[2023-11-01, 2024-11-01)` | Exploratory long window. **Not** a confirmatory holdout |
| **PREVIOUSLY EXAMINED — HISTORICAL** | `[2022-11-01, 2023-11-01)` | Burn from **2022-09-01** only. **Not** independent confirmation |

Keep every table **separate** by window and by horizon. **Never pool.**

Scored-origin clip, burn-in, and thin-window rule (`unique scored days < 60` → INCONCLUSIVE / thin) follow MVC-005 §1a–§1c.

Exploratory scoring is **not authorized**. Wait for this corrected predeclaration to be locked **and** a separate execution authorization.

---

## 3. Horizons

- **15m** and **1h** are both scored, separately. Never pooled.
- **1m** is the aggregation source only.
- Non-overlapping completed calendar bars. Gaps preserved. No forward-fill.
- If the exact next scheduled interval is missing or incomplete, that origin is unscored for next-bar targets. Do not skip to a later bar.

---

## 4. Prediction targets

All targets are predicted at the **end of completed origin bar `t`**. Information from `t+1` never enters the forecast. `F_t` is the information set available at `t`.

Let `r_{t+1} = log(close_{t+1} / open_{t+1})`.  
Let `z^ρ_{t+1} = rng_{t+1} / ρ̂_t` and `z^r_{t+1} = r_{t+1} / σ̂_t`.  
If `σ̂_t` or `ρ̂_t` is ≤ 0 or non-finite, standardized targets that need that scale are unscored and counted.

### T1 — Direction probability

\[
\hat p_t = P(r_{t+1} > 0 \mid r_{t+1} \neq 0,\ F_t)
\]

The T1 score denominator is origins whose next bar has valid OHLC and `r_{t+1} ≠ 0`. Next-bar **doji / flat** (`close = open`, hence `r_{t+1} = 0`) is counted separately and is **excluded** from that denominator. T1 is a calibrated probability, **not** a trading side.

### T2 — Standardized range

Forecast the seven locked quantiles of `z^ρ_{t+1}` on `Q`. Score **mean pinball on those seven forecast quantiles only**. Do **not** score a denser CRPS grid unless those extra quantiles were actually issued. This draft issues **only** the seven locked quantiles.

### T3 — Volatility

`rvol_{t+1}` and `σ̂_t` are **volatility**, not variance. Variance inputs are their squares:

- realized variance `v_{t+1} = rvol_{t+1}^2`
- forecast variance `f_t = (rvolhat_{t+1})^2`

QLIKE (variance form):

\[
\mathrm{QLIKE}_t = \frac{v_{t+1}}{f_t} - \ln\frac{v_{t+1}}{f_t} - 1
\]

Log-MAE uses volatility:

\[
\mathrm{logMAE}_t = \bigl|\ln rvol_{t+1} - \ln rvolhat_{t+1}\bigr|
\]

**Zero or invalid volatility (no epsilon):** if `rvol_{t+1}` is missing, non-finite, or `≤ 0`, or `rvolhat_{t+1}` is missing, non-finite, or `≤ 0`, that origin is **unscored** for QLIKE and log-MAE. Count those origins. Do **not** add an unannounced epsilon inside the log or the QLIKE ratio.

Arm M issues `rvolhat^M_{t+1} = σ̂_t`. Arm A uses the residual correction in §6c.

### T4 — Upside and downside tails

Prior-only, day-refit thresholds on `z^r`:

- Upside event: `1{z^r_{t+1} ≥` causal expanding P95 of prior `z^r}`
- Downside event: `1{z^r_{t+1} ≤` causal expanding P05 of prior `z^r}`

Forecast calibrated event probabilities. Report the two tails **separately**.

### T5 — Persistence and reversal

`t+1` is the immediately next scheduled interval. Do not skip a missing or incomplete interval.

**Condition persistence**

- **Origin eligible** iff the origin bar is a valid member of {G+B, G+S, R+S, R+B}.
- **Next-bar eligible** iff `t+1` is a valid member of {G+B, G+S, R+S, R+B}.
- Persistence means the **exact same condition**: `C_{t+1} = C_t`.
- Origin doji, next-bar doji, `I = 0`, invalid flow, invalid candle, and missing/incomplete bars are excluded from this denominator and counted.

**Candle-direction persistence / reversal**

- **Origin eligible** iff the origin has valid OHLC and is green or red.
- **Next-bar eligible** iff `t+1` has valid OHLC and is green or red.
- Persistence: `dir_{t+1} = dir_t`. Reversal: `dir_{t+1} = −dir_t`.
- Origin doji and next-bar doji are excluded from this denominator and counted. Flow-neutral or invalid flow does **not** exclude an otherwise valid green/red candle.

Headline condition rows remain **G+S** and **R+B**, reported separately. G+B and R+S stay in the tables.

These are OHLCV candle outcomes. They are **not** executable bid/ask range.

---

## 5. Cells, candidates, and fallback

Every forecast uses **prior-only** information at the end of completed bar `t`. UTC hour uses the **same encoding in both arms**: integer hour of the origin open, `{0,…,23}`. No hour search, merge, or tuning.

### 5a. Origin classes (market-only baseline must not drop them silently)

| Origin class | Market-only handling |
| --- | --- |
| Valid green or red, valid state, valid hour | Eligible for the M cell |
| **Doji** (`close = open`, valid OHLC) | **Not** forced into green/red. Uses doji M cells: state × **doji** × hour, then coarser doji cells, then unconditional. Counted. Still receives T1–T4 forecasts |
| **Invalid origin candle** (missing/non-finite OHLC) | No direction. Falls through to state × hour if state is valid, then expanding unconditional. Counted. Still receives a forecast whenever the target’s scale inputs exist |
| Invalid or missing volatility state | Falls through to direction × hour if direction exists, then unconditional. Counted |

Doji and invalid origins **must not** silently disappear from every prediction target. Target-specific score denominators in §4 still apply (for example T5 direction excludes doji from the transition denominator, but T1–T4 still issue a market-only forecast).

### 5b. M cell and A cell

**M cell** = volatility state × origin candle class × UTC hour.

Origin candle class ∈ {green, red, doji}. Invalid-candle origins have no M cell and use the fallback path in §5a / §5c.

**A cell** = M cell × one of {G+B, G+S, R+S, R+B}.

An A cell is eligible only when the origin is a valid four-condition member. Doji, `I = 0`, invalid flow, and invalid candles are **not** A cells.

### 5c. Locked candidates

| ID | Candidate | Definition |
| --- | --- | --- |
| **K1** | **G+S** | green and `I < 0` |
| **K2** | **R+B** | red and `I > 0` |
| **K3** | **G+B** | green and `I > 0` |
| **K4** | **R+S** | red and `I < 0` |

K1 and K2 stay even though MVC-005 was mixed. **Not in the candidate set:** continuous `I`, `|I|` bands, F1 reopen, F2, F3, F4, quote fields, extra lags, activity-tercile winners, hour winners.

### 5d. Fallback hierarchy (both horizons, all targets)

Use the first eligible cell in this order. A cell is eligible for a probability or quantile estimator only when it has at least `n_min` prior valid observations for that target.

1. **Exact augmented cell**, Arm A only, if the origin is A-eligible.
2. **Corresponding market-only cell** (same state × origin candle class × hour).
3. **Coarser market-only cell**, in this fixed order:  
   a. state × origin candle class  
   b. state × UTC hour  
   c. origin candle class × UTC hour  
   d. state  
   e. origin candle class  
   f. UTC hour
4. **Expanding unconditional** prior rate or quantile set for that target.

Arm M starts at step 2. Arm A starts at step 1 and falls through the same later steps. Report fallback counts by step, window, horizon, and target.

T3 Arm A thin-cell rule is §6c and overrides a residual correction; the issued fallback forecast is the uncorrected Arm M forecast `σ̂_t`.

---

## 6. Two arms and estimators

Walk-forward, chronological, expanding after burn. At origin `t`, both arms use **prior** post-burn observations only. Day-refit: freeze cell statistics at the start of each UTC day using pairs completed on **strictly earlier** days.

| Arm | Information | Role |
| --- | --- | --- |
| **M** | Market-only cells and continuous scale inputs | Baseline |
| **A** | Same M information **plus** K1–K4 | Same baseline, augmented |

No GARCH, HAR, neural net, or hyperparameter search.

### 6a. Probability forecasts (T1, T4, T5 only)

After the chosen cell meets `n_min`:

\[
\hat p = \frac{s + p_0}{n + 1}
\]

- `s` = prior event count in that cell  
- `n` = prior trial count in that cell  
- `p_0` = **strictly prior unconditional** event rate for that target, computed on the same window×horizon history available before the day refit  

If the cell is below `n_min`, do **not** smooth that thin cell; follow §5d. If `p_0` is not yet available, the origin is unscored for that probability target and counted.

This smoothing applies to **probability forecasts only**.

### 6b. T2 quantiles

T2 uses the expanding empirical quantile estimator on the chosen cell’s prior `z^ρ` values, for each of the seven locked `τ ∈ Q`. **No Laplace or `(s+p_0)/(n+1)` smoothing** is applied to quantiles. If the cell is thin, follow §5d. Quantile definition: Hyndman–Fan type 7 on the prior cell sample (linear interpolation), matching a standard empirical quantile. Only the seven issued quantiles are scored.

### 6c. T3 residual correction (Arm A retained)

For candidate class `k` and UTC day `d`:

\[
c_{k,d} = \mathrm{median}_{u \in H_{k,d}}\bigl(rvol_{u+1} / \hat\sigma_u\bigr)
\]

\[
rvolhat^A_{t+1} = \hat\sigma_t \cdot c_{k,d}
\]

`H_{k,d}` contains **only previously completed** forecast/outcome pairs from the **same candidate class**, available **before** the current UTC day refit. Candidate class `k` is the origin’s A cell when that origin is A-eligible; otherwise Arm A does not form `c_{k,d}`.

Pairs with missing, non-finite, or non-positive `rvol_{u+1}` or `σ̂_u` are excluded from `H_{k,d}` and counted.

**Thin cell:** if `|H_{k,d}| < n_min`, or `c_{k,d}` is missing, non-finite, or `≤ 0`, Arm A falls back to the **uncorrected Arm M forecast** `σ̂_t`. λ stays 0.94. No epsilon.

### 6d. Matched comparison

M and A are scored on the same eligible mask for each target. Continuous inputs `σ̂_t`, `ρ̂_t`, `rvol_t`, `rng_t` enter scaling or the T3 point forecast; they do not define cells.

---

## 7. Metrics, calibration, and paired uncertainty

Score **non-overlapping** bars. Report `n`, unique scored days, fallback counts, and QC exclusions. Apply every metric **separately** by window × horizon × target. Never pool.

### 7a. Calibration

For T1, T4, and T5:

- Reliability table on bins `{[0,0.1), …, [0.9,1.0]}`.
- Mean predicted probability versus realized frequency, overall and by bin with `n ≥ n_min`.
- Calibration-in-the-large: `|mean(p̂) − mean(y)|`.
- A Brier improvement that worsens reliability is **not** a calibration pass.

For T2: quantile calibration `fraction(z^ρ ≤ Q̂_τ)` versus `τ` on the **seven** issued quantiles; coverage of `[Q05,Q95]` and `[Q25,Q75]`.

For T3: coverage of the expanding prior 90% residual interval around the arm’s issued point forecast.

### 7b. Primary scores

| Target | Primary score | Skill vs M |
| --- | --- | --- |
| **T1** | Brier of `p̂` vs `1{r_{t+1}>0}` on `r_{t+1} ≠ 0` | `1 − Brier_A / Brier_M` |
| **T2** | mean pinball of `z^ρ` on the seven locked quantiles | `1 − pinball_A / pinball_M` |
| **T3** | mean QLIKE (§4) | `1 − QLIKE_A / QLIKE_M` when `QLIKE_M > 0` |
| **T4** | Brier upside; Brier downside; **separate** | Brier skill vs M for each tail |
| **T5** | Brier condition persistence; Brier direction persistence; Brier direction reversal; **separate** | Brier skill vs M for each |

Supporting: T1/T5 log-loss; T3 log-MAE; T4 average precision; reliability / coverage as in §7a.

### 7c. Paired day-block resampling

Uncertainty uses **paired** day-block resampling of M and A on **identical sampled UTC days**. Block = 1 UTC calendar day of scored origins. **B = 500**. Report the 90% CI of paired skill. Do **not** resample M and A on different day sets.

Secondary thin-every-4th-bar sign check on long exploratory windows.

---

## 8. Exploratory go / no-go (descriptive only)

Exploratory labels apply **only** to previously examined windows. They **cannot confirm** MVC-006. Exploratory results stay **separate and descriptive**. Holm is **not** applied to exploratory tables.

Apply separately by window, horizon, and target. Long exploratory windows for the agreement check: **BACKWARD** and **HISTORICAL**. FORWARD, if thin, is reported and does not decide the long-window label.

**Minimum effect (exploratory reporting):** primary skill of A vs M **> +1.0%** **and** paired day-block 90% CI entirely above 0. This reuses the MVC-003/004 reporting threshold. It is **not** confirmation.

**Calibration gate:** T1/T4/T5 calibration-in-the-large of A ≤ that of M + 0.02, **or** A’s reliability bins with `n ≥ n_min` are no farther from the diagonal than M’s. T2/T3: A coverage of the declared 90% interval stays inside `[0.85, 0.95]` **or** is no worse than M by more than 0.03.

| Label | Rule |
| --- | --- |
| **EXPLORATORY-GO** | Both long windows meet min-effect **and** the calibration gate. T4 requires both tails. T5 requires condition persistence **and** direction persistence; reversal is reported beside them |
| **NO-GO** | Both long windows: skill ≤ 0, or CI includes ≤ 0 with point skill < +1%, **or** the calibration gate fails |
| **INCONCLUSIVE** | Mixed long windows; only one long window meets min-effect; unique scored days < 60; or required cells too thin |

A negative result is valid. EXPLORATORY-GO is **not** authorization to trade, recommend, or open Gate 5. Exploratory T1 improvement **cannot** open a later directional research gate.

---

## 9. Prospective confirmation (locked design; not authorized by this PR)

Confirmation uses **Binance Vision BTCUSDT Spot 1m klines**.

- **Start:** the first complete UTC day **after** the predeclaration **and** the implementation are locked.
- **Length:** **90 consecutive UTC days**.
- **Minimum:** **60 unique scored days** per target and horizon.
- **No** early stopping, outcome-driven extension, or favourable-date selection.
- Preserve **archive hashes** and the **execution manifest**.
- This window is **not** a relabelled examined window.

If a target×horizon has fewer than 60 unique scored days after the 90-day window, that comparison is INCONCLUSIVE. The window is not extended to chase a result.

### 9a. Primary comparison hierarchy (locked before confirmation)

Prospective primary comparisons, in this fixed order. Each item is A vs M on the named target and horizon:

1. T2 · 15m  
2. T2 · 1h  
3. T3 · 15m  
4. T3 · 1h  
5. T1 · 15m  
6. T1 · 1h  
7. T4 upside · 15m  
8. T4 upside · 1h  
9. T4 downside · 15m  
10. T4 downside · 1h  
11. T5 condition persistence · 15m  
12. T5 condition persistence · 1h  
13. T5 direction persistence · 15m  
14. T5 direction persistence · 1h  
15. T5 direction reversal · 15m  
16. T5 direction reversal · 1h  

No other comparison is primary.

### 9b. Multiple testing (Holm)

On the prospective window only, compute a one-sided paired day-block bootstrap p-value for skill of A vs M `> 0` on each of the 16 primary comparisons. Apply **Holm** step-down at family level **α = 0.10** across those 16 p-values, in the usual Holm order of increasing p-value (the hierarchy in §9a is the reporting order, not a gatekeeping sequence).

A prospective comparison is **CONFIRMED** only if all of the following hold:

- unique scored days ≥ 60  
- primary skill > +1.0%  
- paired 90% CI entirely above 0  
- calibration gate in §8  
- Holm rejection at α = 0.10  

Otherwise the comparison is **NOT CONFIRMED** or **INCONCLUSIVE** (thin days). Examined MVC-005 windows cannot supply this confirmation.

### 9c. T1 after prospective confirmation

T1 may inform a **later directional research gate** only **after prospective confirmation**, and only as **supporting evidence**. Confirmed T1 improvement **cannot** authorize a trading signal or live execution. Opportunity selection and after-cost outcomes need a **separate decision**.

---

## 10. Later gates (out of scope)

- Recommendation integration is a later gate.
- Transaction-cost evaluation is a later gate.
- Trading signals, sizing, opportunity selection, and Gate 5 remain unauthorized.

---

## 11. Hard exclusions

- No trading signal; no recommendation; no after-cost claim.
- No profitability, opportunity, or executable-range claim.
- No PIP-001 reactivation.
- No GARCH / HAR / ML / feature search / hour search.
- No retune from MVC-005 results. Do not drop G+S or R+B because MVC-005 was mixed.
- No pooling of windows or of 15m with 1h.
- No confirmatory claim on previously examined windows.
- No Freeze / labeler / CDR edits.
- No absorption labels from candle aggregates.
- Research-only. Live authority unchanged.

---

## 12. Hard stop

This PR stops at the amended predeclaration.

**Not authorized:** lock; merge; exploratory or prospective fit/score; download; trading or recommendation object; Gate 5.

Exploratory scoring waits for this corrected predeclaration to be locked **and** a separate execution authorization.

---

## 13. Decisions recorded in this amendment

1. Prospective confirmation design is locked in §9 (source, start rule, 90 days, 60 scored days, hashes, manifest).
2. Exploratory scoring is **not** authorized.
3. T1 later-gate rule is locked in §9c.
4. UTC hour is retained identically in both arms.
5. T3 residual correction in Arm A is retained as §6c.

No remaining Section 13 choice from the previous draft is left open. This document is still an **unlocked draft** until Anuj locks it. Lock and merge are separate acts and are **not** done here.

---

## 14. Deliverables (this PR)

1. This amendment → `research/mvc006/MVC006_PREDECLARATION_2027-01-02.md`
2. Store copy → `docs/CHRONOSENTIMENT_MVC006_PREDECLARATION_2027-01-02.md`
3. **Stop.** Review only. Do not execute. Do not merge.
