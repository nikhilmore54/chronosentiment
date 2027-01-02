# MVC-006 — Predictive Forecast-Quality Predeclaration (Draft amendment)

**As of:** 2027-01-02 Asia/Calcutta  
**Rules:** `.cursor/rules/chronosentiment-core.mdc` · `.cursor/rules/rp608-ofx.mdc` · `.cursor/rules/rp608-tick-volume-trade-filter.mdc`  
**Status:** DRAFT final specification amendment for review on PR #37. Architecture and the four earlier specification corrections are accepted. **Not locked. Not merged. Not authorized to run.**  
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

T1 is the **conditional** probability

\[
\hat p_t = P(r_{t+1} > 0 \mid r_{t+1} \neq 0,\ F_t).
\]

T1 is **not** the unconditional probability `P(r_{t+1} > 0 | F_t)`. The conditioning event `r_{t+1} ≠ 0` is part of the target definition. Any later decision layer, if one is ever authorized, **must preserve that distinction**. T1 must not be restated, scored, or acted on as an unconditional probability of a positive next-bar return.

The T1 score denominator is origins whose next bar has valid OHLC and `r_{t+1} ≠ 0`. Next-bar **doji / flat** (`close = open`, hence `r_{t+1} = 0`) is counted separately and is **excluded** from that denominator. T1 is a calibrated probability, **not** a trading side.

**Required report field — T1 non-doji eligibility rate**, separately by window and horizon:

\[
R^{\mathrm{T1}}_t = \frac{n(\text{T1-eligible origins})}{n(\text{window-clipped post-burn origins with an existing next scheduled bar})}.
\]

A T1-eligible origin has valid next-bar OHLC and `r_{t+1} ≠ 0`. The report must print `R^{T1}` and the numerator/denominator counts. T1 scores use only the T1-eligible set.

### T2 — Standardized range

Forecast the seven locked quantiles of `z^ρ_{t+1}` on `Q`. Score **mean pinball on those seven forecast quantiles only**. Do **not** score a denser CRPS grid unless those extra quantiles were actually issued. This draft issues **only** the seven locked quantiles.

### T3 — Volatility

`rvol_{t+1}` and the issued forecast volatility `σ̂_{t+1}` are **volatility**, not variance. QLIKE uses **variance**:

\[
\hat v_{t+1} = \hat\sigma_{t+1}^{2}, \qquad v_{t+1} = rvol_{t+1}^{2}.
\]

\[
\mathrm{QLIKE}_t = \frac{v_{t+1}}{\hat v_{t+1}} - \ln\frac{v_{t+1}}{\hat v_{t+1}} - 1.
\]

Arm M issues `σ̂_{t+1} = σ̂_t`. Arm A issues `σ̂_{t+1} = σ̂^A_{t+1}` from §6c, or `σ̂_t` on the thin-cell fallback.

**Positive-value eligibility (no epsilon):** an origin is T3-eligible for QLIKE and log-MAE only when **all** of the following hold: `rvol_{t+1}` is finite and `> 0`; issued `σ̂_{t+1}` is finite and `> 0`; therefore `v_{t+1} > 0` and `v̂_{t+1} > 0`. If any value is missing, non-finite, zero, or negative, the origin is **unscored** and counted. Do **not** add an epsilon inside the squares, the QLIKE ratio, or the log.

Log-MAE uses volatility and the same eligibility rule:

\[
\mathrm{logMAE}_t = \bigl|\ln rvol_{t+1} - \ln \hat\sigma_{t+1}\bigr|.
\]

### T4 — Upside and downside tails

Prior-only, day-refit thresholds on `z^r`:

- Upside event: `1{z^r_{t+1} ≥` causal expanding P95 of prior `z^r}`
- Downside event: `1{z^r_{t+1} ≤` causal expanding P05 of prior `z^r}`

Forecast calibrated event probabilities. Report the two tails **separately**.

### T5 — Persistence and reversal

`t+1` is the immediately next scheduled interval. Do not skip a missing or incomplete interval.

**Condition persistence** is conditional on an eligible next-bar condition.

- **Origin eligible** iff the origin bar is a valid member of {G+B, G+S, R+S, R+B}.
- **Next-bar eligible** iff `t+1` is a valid member of {G+B, G+S, R+S, R+B}.
- The scored event is defined only on origins that are origin-eligible **and** next-bar eligible.
- Persistence means the **exact same condition**: `C_{t+1} = C_t`.
- Origin doji, next-bar doji, `I = 0`, invalid flow, invalid candle, and missing/incomplete bars are excluded from this denominator and counted.

**Required report field — T5 condition eligibility rate**, separately by window and horizon:

\[
R^{\mathrm{T5,cond}}_t = \frac{n(\text{origin-eligible and next-bar condition-eligible})}{n(\text{origin-eligible})}.
\]

**Candle-direction persistence / reversal** are conditional on an eligible next-bar direction.

- **Origin eligible** iff the origin has valid OHLC and is green or red.
- **Next-bar eligible** iff `t+1` has valid OHLC and is green or red.
- The scored events are defined only on origins that are origin-eligible **and** next-bar eligible.
- Persistence: `dir_{t+1} = dir_t`. Reversal: `dir_{t+1} = −dir_t`.
- Origin doji and next-bar doji are excluded from this denominator and counted. Flow-neutral or invalid flow does **not** exclude an otherwise valid green/red candle.

**Required report field — T5 direction eligibility rate**, separately by window and horizon:

\[
R^{\mathrm{T5,dir}}_t = \frac{n(\text{origin-eligible and next-bar direction-eligible})}{n(\text{origin-eligible})}.
\]

The report must print `R^{T5,cond}` and `R^{T5,dir}` with numerator/denominator counts. T5 scores use only the corresponding eligible set.

**Direction complement (locked).** On the identical T5 direction-eligible set, eligible directions are only green and red, and dojis are excluded. Therefore the two events are complementary:

\[
P(\text{reversal} \mid F_t) = 1 - P(\text{persistence} \mid F_t).
\]

Issue the persistence probability from §6a. Issue the reversal probability **only** as `p̂^{rev}_t = 1 − p̂^{pers}_t`. Do **not** fit a separate reversal cell rate. Use the same eligible observations, the same smoothing, and the same fallback step. On that identical set, `y^{rev} = 1 − y^{pers}`, so the two Brier losses are identical and the two forecast skills versus Arm M are identical.

Both comparisons stay in the declared 16-comparison Holm family as a **conservative** choice. The implementation **must** assert, for every scored origin and for the aggregated Brier and skill, that the complement holds. If the assertion fails, stop and do not report either direction result. The reversal result **must not** be presented as independent predictive evidence. It is the complement of direction persistence, reported beside it.

Headline condition rows remain **G+S** and **R+B**, reported separately. G+B and R+S stay in the tables.

These are OHLCV candle outcomes. They are **not** executable bid/ask range.

---

## 5. Cells, candidates, and fallback

Every forecast uses **prior-only** information at the end of completed bar `t`. UTC hour uses the **same encoding in both arms**: integer hour of the origin open, `{0,…,23}`. No hour search, merge, or tuning.

### 5a. Origin-to-cell mapping (no runtime discretion)

Origin candle class is assigned by this rule only:

| Origin OHLC | Candle class |
| --- | --- |
| finite `open` and `close`, `close > open` | **green** |
| finite `open` and `close`, `close < open` | **red** |
| finite `open` and `close`, `close = open` | **doji** |
| missing or non-finite `open` or `close` | **invalid** — no candle class |

Volatility state is valid only when the frozen MVC-002 label is quiet, normal, or active. UTC hour is valid only when it is an integer in `{0,…,23}`.

| Origin class | Arm A start | Arm M / market-only start | Forecast issued? |
| --- | --- | --- | --- |
| green or red, valid state, valid hour, valid four-condition label | A cell = state × class × hour × condition | M cell = state × class × hour | yes, subject to target score rules |
| green or red, valid state, valid hour, but `I = 0` or invalid flow | no A cell | M cell = state × class × hour | yes, subject to target score rules |
| **doji**, valid state, valid hour | no A cell | M cell = state × **doji** × hour | yes for T1–T4; T5 uses §4 denominators |
| **invalid** candle, valid state, valid hour | no A cell | no M cell; start at **state × hour** | yes, subject to target score rules |
| green or red, invalid/missing state, valid hour | no A cell | no M cell; start at **candle class × hour** | yes, subject to target score rules |
| invalid candle and invalid/missing state, valid hour | no A cell | no M cell; start at **hour** | yes, subject to target score rules |
| green or red, valid state, invalid hour | no A cell | no full M cell; start at **state × candle class** | yes, subject to target score rules |
| doji, invalid/missing state, valid hour | no A cell | no M cell; start at **doji × hour** | yes, subject to target score rules |
| doji, valid state, invalid hour | no A cell | no full M cell; start at **state × doji** | yes, subject to target score rules |
| doji, invalid/missing state, invalid hour | no A cell | start at **candle class = doji** | yes, subject to target score rules |
| invalid candle, valid state, invalid hour | no A cell | start at **state** | yes, subject to target score rules |
| invalid candle, invalid/missing state, invalid hour | no A cell | start at **unconditional** | yes, subject to target score rules |
| green or red, invalid/missing state, invalid hour | no A cell | start at **candle class** | yes, subject to target score rules |

Doji and invalid origins **must not** silently disappear from every prediction target. They still receive a market-only forecast. T5 score denominators remain those in §4.

### 5b. M cell and A cell

**M cell** = volatility state × origin candle class × UTC hour, with candle class ∈ {green, red, doji}.

**A cell** = M cell × one of {G+B, G+S, R+S, R+B}. An A cell exists only for green/red origins with a valid four-condition label, valid state, and valid hour. Doji, `I = 0`, invalid flow, and invalid candles are **not** A cells.

### 5c. Locked candidates

| ID | Candidate | Definition |
| --- | --- | --- |
| **K1** | **G+S** | green and `I < 0` |
| **K2** | **R+B** | red and `I > 0` |
| **K3** | **G+B** | green and `I > 0` |
| **K4** | **R+S** | red and `I < 0` |

K1 and K2 stay even though MVC-005 was mixed. **Not in the candidate set:** continuous `I`, `|I|` bands, F1 reopen, F2, F3, F4, quote fields, extra lags, activity-tercile winners, hour winners.

### 5d. Fallback hierarchy (both horizons, all targets; fixed order)

Use the first step in this numbered list that (i) is defined for the origin under §5a and (ii) has at least `n_min` prior valid observations for that target. Skip a step only when §5a says that cell is undefined for the origin, or when the cell is below `n_min`. Do not skip, reorder, or invent a cell at runtime.

1. **A cell:** state × candle class × hour × condition. Arm A only.
2. **M cell:** state × candle class × hour.
3. **state × candle class**
4. **state × hour**
5. **candle class × hour**
6. **state**
7. **candle class**
8. **hour**
9. **Expanding unconditional** prior rate or quantile set for that target.

Arm M never uses step 1. Arm A starts at step 1 when an A cell exists; otherwise it starts at the §5a market-only start step and then continues down this same list. Report fallback counts by step number, window, horizon, and target.

T3 Arm A does **not** walk residual corrections down this list. If the A-cell history in §6c is thin or invalid, Arm A issues the uncorrected Arm M forecast `σ̂_t`.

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
- `p_0` = **strictly prior** event rate for that target on the same window×horizon history available before the day refit. For T1, `p_0` is computed only on prior T1-eligible trials (`r ≠ 0`). For T5, `p_0` is computed only on prior trials eligible for that T5 event. For T5 direction reversal, do **not** estimate a separate `p_0`; set the issued reversal probability to `1 − p̂^{pers}` after the persistence forecast is issued (§4).  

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
\hat\sigma^A_{t+1} = \hat\sigma_t \cdot c_{k,d}
\]

`H_{k,d}` contains **only previously completed** forecast/outcome pairs from the **same candidate class**, available **before** the current UTC day refit. Candidate class `k` is the origin’s A cell when that origin is A-eligible; otherwise Arm A does not form `c_{k,d}`.

Pairs with missing, non-finite, or non-positive `rvol_{u+1}` or `σ̂_u` are excluded from `H_{k,d}` and counted.

**Thin cell:** if `|H_{k,d}| < n_min`, or `c_{k,d}` is missing, non-finite, or `≤ 0`, Arm A falls back to the **uncorrected Arm M forecast** `σ̂_t`. λ stays 0.94. No epsilon.

### 6d. Matched comparison

M and A are scored on the same eligible mask for each target. Continuous inputs `σ̂_t`, `ρ̂_t`, `rvol_t`, `rng_t` enter scaling or the T3 point forecast; they do not define cells.

---

## 7. Metrics, calibration, and paired uncertainty

Score **non-overlapping** bars. Report `n`, unique scored days, fallback counts, QC exclusions, **T1 non-doji eligibility rate**, **T5 condition eligibility rate**, and **T5 direction eligibility rate**. Apply every metric **separately** by window × horizon × target. Never pool.

### 7a. Calibration

For T1, T4, and T5:

- Reliability table on bins `{[0,0.1), …, [0.9,1.0]}`.
- Mean predicted probability versus realized frequency, overall and by bin with `n ≥ n_min`.
- Calibration-in-the-large: `|mean(p̂) − mean(y)|`.
- A Brier improvement that worsens reliability is **not** a calibration pass.

**Probability calibration gate (T1, T4, T5).** A pass requires **both** of the following. There is no OR alternative.

1. Arm A calibration-in-the-large is no worse than Arm M by more than **0.02**:  
   `CIL_A ≤ CIL_M + 0.02`.
2. Reliability-bin calibration does not materially worsen relative to Arm M. A reliability bin is **sufficiently populated** only when **both** arms have `n ≥ n_min` scored forecasts in that bin. Compare Arm A and Arm M on that shared set of bins only. Material worsen means Arm A’s mean absolute deviation `|realized frequency − mean predicted probability|` is **greater** than Arm M’s on those shared bins. Reliability passes only when Arm A is no farther from the diagonal than Arm M.

If there are **no** bins that are sufficiently populated for both arms, reliability cannot be assessed. The calibration result is then **INCONCLUSIVE**, not an automatic pass. CIL alone cannot pass the gate.

For T2: quantile calibration `fraction(z^ρ ≤ Q̂_τ)` versus `τ` on the **seven** issued quantiles; coverage of `[Q05,Q95]` and `[Q25,Q75]`.

For T3: coverage of the expanding prior 90% residual interval around the arm’s issued point forecast.

**Coverage gate (T2 and T3).** Apply the same joint principle. A pass requires **both** stated coverage conditions. There is no OR alternative.

- **T2 90% coverage** `[Q05,Q95]` and **T3 90% residual-interval coverage**: pass only if Arm A coverage stays inside `[0.85, 0.95]` **and** Arm A coverage is no worse than Arm M by more than **0.03**. “No worse” means `|coverage_A − 0.90| ≤ |coverage_M − 0.90| + 0.03`.
- **T2 interquartile coverage** `[Q25,Q75]`: pass only if Arm A coverage is no worse than Arm M by more than **0.03**, using `|coverage_A − 0.50| ≤ |coverage_M − 0.50| + 0.03`. T2 coverage passes only when **both** the 90% interval and the interquartile interval pass.

If coverage cannot be computed because scored observations are insufficient (`n` below the metric minimum, or unique scored days `< 60`), the coverage result is **INCONCLUSIVE**, not an automatic pass.

### 7b. Primary scores

| Target | Primary score | Skill vs M |
| --- | --- | --- |
| **T1** | Brier of `p̂` vs `1{r_{t+1}>0}` on `r_{t+1} ≠ 0` | `1 − Brier_A / Brier_M` |
| **T2** | mean pinball of `z^ρ` on the seven locked quantiles | `1 − pinball_A / pinball_M` |
| **T3** | mean QLIKE (§4) | `1 − QLIKE_A / QLIKE_M` when `QLIKE_M > 0` |
| **T4** | Brier upside; Brier downside; **separate** | Brier skill vs M for each tail |
| **T5** | Brier condition persistence; Brier direction persistence; Brier direction reversal as the **complement** of direction persistence; **not independent evidence** | Brier skill vs M for each; direction-reversal skill must equal direction-persistence skill |

Supporting: T1/T5 log-loss; T3 log-MAE; T4 average precision; reliability / coverage as in §7a.

### 7c. Paired day-block resampling

Uncertainty uses **paired** day-block resampling of M and A on **identical sampled UTC days**. Block = 1 UTC calendar day of scored origins. Do **not** resample M and A on different day sets.

**Exploratory pointwise intervals** retain **B = 500** paired day-block replications. Report the **pointwise** 90% CI of paired skill as the `[0.05, 0.95]` linear quantiles of the 500 bootstrap skills. Use `numpy.random.default_rng(20270102)`, reset for each window × horizon × target comparison. Draw `|D|` days with replacement from the ordered unique scored UTC days `D`, and score every origin on the sampled days for both arms.

These pointwise 90% bootstrap intervals are **not** family-wise-adjusted intervals. Prospective confirmation p-values use **B = 20,000** and the null-centred formula in §9b. They are not computed from the exploratory B = 500 draws. Prospective decisions use Holm-adjusted p-values (§9b), not a family-wise rewrite of the 90% interval.

Secondary thin-every-4th-bar sign check on long exploratory windows.

---

## 8. Exploratory go / no-go (descriptive only)

Exploratory labels apply **only** to previously examined windows. They **cannot confirm** MVC-006. Exploratory results stay **separate and descriptive**. Holm is **not** applied to exploratory tables.

Apply separately by window, horizon, and target. Long exploratory windows for the agreement check: **BACKWARD** and **HISTORICAL**. FORWARD, if thin, is reported and does not decide the long-window label.

**Minimum effect (exploratory reporting):** primary skill of A vs M **> +1.0%** **and** paired day-block 90% CI entirely above 0. This reuses the MVC-003/004 reporting threshold. It is **not** confirmation.

**Calibration / coverage gate:** use the joint gates in §7a. Probability calibration passes only when **both** the CIL condition and the reliability-bin condition hold. T2 and T3 coverage pass only when **both** stated coverage conditions hold. An OR shortcut is forbidden. If reliability or coverage cannot be assessed, the result is **INCONCLUSIVE**, not a pass.

| Label | Rule |
| --- | --- |
| **EXPLORATORY-GO** | Both long windows meet min-effect **and** the calibration/coverage gate **passes**. T4 requires both tails. T5 requires condition persistence **and** direction persistence. Direction reversal is the complement of direction persistence and is **not** independent evidence |
| **NO-GO** | Both long windows: skill ≤ 0, or CI includes ≤ 0 with point skill < +1%, **or** the calibration/coverage gate **fails** |
| **INCONCLUSIVE** | Mixed long windows; only one long window meets min-effect; unique scored days < 60; required cells too thin; **or** calibration/coverage is INCONCLUSIVE because reliability or coverage cannot be assessed |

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

### 9a. Sixteen Holm primary comparisons (locked before confirmation)

The prospective family contains **exactly** these 16 A-vs-M comparisons. Reporting order is fixed as listed. Holm itself orders by increasing p-value (§9b).

1. T1 · 15m  
2. T1 · 1h  
3. T2 · 15m  
4. T2 · 1h  
5. T3 · 15m  
6. T3 · 1h  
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

Comparisons 15 and 16 remain in this family as a **conservative** choice. They are complements of comparisons 13 and 14, not independent predictive evidence. The implementation assertion in §4 must hold before Holm is applied.

Separate **G+S** and **R+B** subgroup results are **secondary**. They are **not** additional primary comparisons and they do **not** enter the Holm family. No other comparison is primary.

### 9b. Prospective bootstrap p-values and Holm

Prospective confirmation p-values use **B = 20,000** paired day-block replications. Exploratory pointwise intervals remain **B = 500** (§7c).

**Fixed seed and paired draws.** For each of the 16 comparisons in §9a, reset `numpy.random.default_rng(20270102)`. Let `D` be the ordered list of unique scored UTC days for that comparison. For replicate `b = 1,…,20000`, draw `|D|` days from `D` with replacement using `rng.integers(0, |D|, size=|D|)`. Score **both** Arm M and Arm A on **exactly those sampled UTC days**. The same day draw is used for both arms in every replicate.

**Null-centred one-sided p-value.** Let `S` be the observed forecast skill of A versus M. Let `S_b*` be the bootstrap skill on replicate `b`. The null-centred error is

\[
E_b = S_b^* - S.
\]

The one-sided p-value for skill `> 0` comes from the **upper tail** of that centred distribution:

\[
p = \frac{1 + \#\{b : E_b \ge S\}}{20000 + 1}.
\]

Do **not** use an uncentred tail count, a two-sided p-value, or a p-value read from the pointwise 90% interval.

The prospective **pointwise** 90% CI used in the confirmation checklist is the `[0.05, 0.95]` linear quantiles of the same 20,000 bootstrap skills `S_b*`. That interval is still **not** family-wise-adjusted.

Apply **Holm** step-down at family level **α = 0.10** across those 16 null-centred p-values, in Holm order of increasing p-value.

The **decision uses Holm-adjusted p-values**. Pointwise 90% bootstrap intervals are **not** family-wise-adjusted intervals and do **not** replace Holm.

A prospective comparison is **CONFIRMED** only if all of the following hold:

- unique scored days ≥ 60  
- primary skill > +1.0%  
- paired pointwise 90% CI entirely above 0  
- calibration/coverage gate in §7a and §8 **passes**  
- Holm-adjusted rejection at α = 0.10  

If the calibration/coverage gate is **INCONCLUSIVE**, the comparison is **INCONCLUSIVE**. Otherwise a failed confirmation rule is **NOT CONFIRMED**, or **INCONCLUSIVE** when unique scored days `< 60`. Examined MVC-005 windows cannot supply this confirmation. T5 direction-reversal confirmation, if it occurs, is **not** independent predictive evidence.

### 9c. T1 after prospective confirmation

T1 may inform a **later directional research gate** only **after prospective confirmation**, and only as **supporting evidence**. Confirmed T1 improvement **cannot** authorize a trading signal or live execution. Opportunity selection and after-cost outcomes need a **separate decision**.

T1 remains the **conditional** non-doji probability `P(r_{t+1} > 0 | r_{t+1} ≠ 0, F_t)`. It is **not** an unconditional probability of a positive return. Any future decision layer **must preserve that distinction**.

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

## 13. Decisions recorded; specification checks A–D; final specification changes

Previous Section 13 decisions remain:

1. Prospective confirmation design is in §9 (source, start rule, 90 days, 60 scored days, hashes, manifest).
2. Exploratory scoring is **not** authorized.
3. T1 later-gate rule is in §9c.
4. UTC hour is retained identically in both arms.
5. T3 residual correction in Arm A is retained as §6c.

This revision only tightens four specification checks. It does **not** change the experimental design.

- **A.** T1 is conditional on `r_{t+1} ≠ 0`. Reports must show T1 non-doji eligibility and T5 next-bar eligibility rates (§4).
- **B.** Fallback order and doji/invalid mapping are fully enumerated (§5). No runtime discretion.
- **C.** The 16 Holm primary comparisons are named in §9a. G+S and R+B subgroups are secondary. Decisions use Holm-adjusted p-values; pointwise 90% intervals are not family-wise-adjusted.
- **D.** T3 QLIKE uses `v̂_{t+1} = σ̂_{t+1}^2` and `v_{t+1} = rvol_{t+1}^2`, with positive-value eligibility and no epsilon (§4).

This later revision makes only the three final specification changes. It does **not** change the candidate set, forecast targets, windows, cell definitions, or research architecture.

1. **Bootstrap.** Exploratory pointwise intervals keep **B = 500**. Prospective confirmation p-values use **B = 20,000**, seed `20270102`, and the null-centred formula `E_b = S_b* − S` with `p = (1 + #{E_b ≥ S}) / 20001` (§9b). M and A use the same sampled UTC days in every replicate.
2. **Calibration gate.** The OR loophole is removed. Probability calibration requires **both** CIL and reliability. Insufficient reliability observations make the result **INCONCLUSIVE**. T2 and T3 coverage likewise require **both** stated coverage conditions; insufficient observations make coverage **INCONCLUSIVE**.
3. **T5 complement.** Direction persistence and reversal are complementary. Both stay in the 16-comparison Holm family as a conservative choice. An implementation assertion must verify the complement. Reversal is **not** independent predictive evidence.

T1 remains a conditional non-doji probability. Any future decision layer must preserve that distinction.

This document stays **unlocked** until Anuj approves. Lock and merge are separate acts and are **not** done here.

---

## 14. Deliverables (this PR)

1. This final specification amendment → `research/mvc006/MVC006_PREDECLARATION_2027-01-02.md`
2. Store copy → `docs/CHRONOSENTIMENT_MVC006_PREDECLARATION_2027-01-02.md`
3. **Stop.** Review only. Do not execute. Do not merge. Keep unlocked until Anuj approves.
