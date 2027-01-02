# MVC-006 — Predictive Research Predeclaration (Draft)

**As of:** 2027-01-02 Asia/Calcutta  
**Rules:** `.cursor/rules/chronosentiment-core.mdc` · `.cursor/rules/rp608-ofx.mdc` · `.cursor/rules/rp608-tick-volume-trade-filter.mdc`  
**Status:** DRAFT for review. Not locked. Not authorized to run.  
**Phase:** Predictive research **predeclaration only**. Characterization, downloads, scoring, and fitting are **out of scope** for this document.  
**Base tip:** `governance-hardening` `d2c0bee4920dd8603b3728caf7e7a1d26cc26be6`.  
**Store copy:** `docs/CHRONOSENTIMENT_MVC006_PREDECLARATION_2027-01-02.md`

MVC-006 is **not** defined in the repository or the project store. This draft does **not** invent that definition. It records the predictive question that follows the frozen MVC ladder, the inputs already locked, the causal rules already locked, and every choice that still needs Anuj.

**MVC-005 Q1 is a separate authorized run.** This draft does **not** read, cite, or use Q1 frequencies, activity tables, or any other Q1 output. Q1 **must not** select, drop, merge, or tune any MVC-006 feature, threshold, horizon, or window.

---

## Research question (proposed; not previously locked)

After MVC-005 Phase A has characterized the already-locked price–flow conditions, do those **causal completed-bar observations** improve the walk-forward forecast distribution of next-bar **EWMA-standardized range** beyond the frozen simple baselines?

Focus: residual **shape** of `z^ρ = rng / ρ̂` after frozen EWMA scale. Not a new magnitude model. Not UP/DOWN. Not profitability. Not executable BBO range.

This question is the predictive continuation of MVC-005 characterization. MVC-005 locked Phase A as descriptive only: it does **not** score pinball skill and does **not** fit a model of `z`. MVC-004 left volume **composition** untested as a forecast add-on and stated that a negative F1 result is not a rejection of taker-buy / signed imbalance. MVC-006 does **not** reopen F1.

**Understand behaviour first.** Predictive fitting of price–flow conditions is gated until MVC-005 characterization is reviewed on its own track. That review is **not** a licence to retune features from Q1.

---

## 0. What this draft does not do

- No characterization run.
- No data download, gap repair, or cache rebuild.
- No read of MVC-005 Q1 results.
- No scoring of any window.
- No predictive fit, quantile estimation on scored origins, or model comparison.
- No feature search, lag search, threshold search, or “best condition” search.
- No directional, profitability, opportunity, or executable-range claim.
- No spec programme. One predeclaration. Stop.

---

## 1. Frozen inputs (reproduce, do not retune)

| Input | Lock | Source |
| --- | --- | --- |
| Venue / symbol | Binance Vision BTCUSDT Spot 1m klines | MVC-001 pipeline |
| Magnitude scale | EWMA variance λ=**0.94** on 1m squared log returns; `σ̂_t`; `ρ̂_t` = `σ̂_t` × causal expanding median of `range_bps / rvol` | MVC-001 Phase B; MVC-003 §4 |
| Volatility state | quiet / normal / active = trailing 30d P33/P67 on same-horizon rvol | MVC-002 |
| Shape candidate **C** | state × contraction-risk tercile empirical quantiles; frozen fallbacks; `n_min` = 50 (15m) / 30 (1h) | MVC-003 |
| Shape baseline **B2** | global expanding empirical quantiles of `z` after EWMA scale; Laplace ε=1 at the expanding median | MVC-003 |
| F1 relative base volume | already tested; **NO IMPROVEMENT** vs C on 1h `z^ρ` | MVC-004 |
| Price–flow definitions | aggregated `I`; green/red/doji; G+B / G+S / R+S / R+B; invalid-flow / `I=0` / doji QC | MVC-005 §2a–§3g |
| Quote fields | exploratory-only on the 2024-11…2026-10 cache; **forbidden** in four-window tables | MVC-004 / MVC-005 |
| Origin clip | scored origin open in `[lo, hi)`; 2022-10-31 leak forbidden | MVC-003 addendum; MVC-004; MVC-005 §1a |
| Quantile grid | `Q = {0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95}` | MVC-003 / MVC-005 |

Immutable: Freeze v1.0.0, labeler, CDR/PIP-001, MVC-001/002/003/004 result artifacts, MVC-005 predeclaration. **Not modified.**

`I` is executed taker-volume imbalance on aggregated klines. It is **not** baseline OF ±0.30. Disagreement is **not** absorption.

### 1a. Aggregation on this tip

MVC-005 predeclaration §2a locks first/max/min/last OHLC, summed volume / `n_trades` / `taker_buy_base`, and `I` from **aggregated** volumes. Merged implementation on this tip (`research/mvc005/calendar_aggregate.py`) assigns each 1m candle to its UTC calendar bucket; a horizon bar is complete only when every constituent minute is present exactly once; `t+1` is the exact next scheduled interval.

**Proposed freeze for MVC-006:** reuse that calendar-complete aggregation and exact-next-interval rule. Do not average 1m imbalance ratios. Gaps preserved; no forward-fill.

This calendar-complete rule is implemented and reviewed for MVC-005 readiness. It is **not** rewritten into the MVC-005 predeclaration text. Treating it as the MVC-006 aggregation lock is a **flagged choice** (§9).

---

## 2. Evaluation windows (separate; previously examined; not holdouts)

Keep the four MVC-005 windows. Report every metric by window. **Never pool.**

| Label | Declared half-open window (UTC) | Role in this draft |
| --- | --- | --- |
| **PREVIOUSLY EXAMINED — 2024-11…2026-10** | `[2024-11-01, 2026-11-01)` | Previously examined. Design/sanity only. **Not** an untouched holdout |
| **PREVIOUSLY EXAMINED — FORWARD** | `[2026-11-01, 2026-12-05)` | Previously examined; thin. Window stays locked at the MVC-003/004/005 end date. Later complete days are **not** added here |
| **PREVIOUSLY EXAMINED — BACKWARD** | `[2023-11-01, 2024-11-01)` | Previously examined long window. **Not** a primary untouched confirmatory holdout |
| **PREVIOUSLY EXAMINED — HISTORICAL** | `[2022-11-01, 2023-11-01)` | Load from **2022-09-01** for burn only. **Not** an independent untouched replication holdout |

These dates have already been used in MVC-001 through MVC-005 design and/or examination. A new predictive definition does **not** restore untouched-holdout, confirmatory-forward, or independent-replication status.

**What a later authorized run could claim:** a predictive comparison on previously examined windows, with every table labelled as such.

**What it cannot claim:** untouched first examination; confirmatory holdout confirmation; independent replication of unseen data.

Scored-origin clip, burn-in, and thin-forward (`unique scored days < 60` → INCONCLUSIVE / thin) follow MVC-005 §1a–§1c. Forward thinness does not veto long-window reporting and does not create a holdout.

---

## 3. Horizons and target (proposed; not previously locked for MVC-006)

**Proposed (matches MVC-005 characterization, not a Q1 choice):**

- **Primary:** non-overlapping **15m** bars.
- **Secondary:** non-overlapping **1h** bars.
- **1m:** aggregation source only.

**Proposed primary target:** next-bar `z^ρ_{t+1} = rng_{t+1} / ρ̂_t`, with `rng = (high−low)/open` in bps on the completed horizon bar. Supporting, not proposed as disposition drivers: `z^σ`, `z^r`. `z^r` is a shape object only; MVC-003 already found no material return-shape skill after EWMA scale. `z^r` is **not** a direction claim.

MVC-003/004 used 15m then 1h under their own locks. Choosing 15m primary here follows MVC-005’s characterization horizon. It is **flagged** (§9). Do not pick the horizon from Q1 or from earlier skill tables.

If `σ̂_t` or `ρ̂_t` is ≤ 0 or non-finite, the standardized outcome is unscored.

---

## 4. Causal feature rules (no search)

All predictors use information available at the **end of completed origin bar `t`** or earlier. Bar `t+1` is the outcome only. The future candle **never** classifies the origin.

**Allowed candidate conditioner, if Anuj locks the proposed question:** the MVC-005 four conditions on the completed origin bar, using already-locked eligibility:

- Eligible origin: valid green or red **and** valid flow with `I ≠ 0`.
- Headline observations remain **G+S** and **R+B**, reported **separately**. G+B and R+S stay in every table.
- Doji, `I = 0`, invalid flow / zero volume, and invalid candles stay in QC rows. They are **not** forced into the four conditions.
- No `|I| < c` band. No continuous-`I` spline. No extra lags.

**Already locked and not reopened as MVC-006 features:**

- No completed-day high/low; no CDR-43 full-day terciles as same-day inputs.
- No bar `t+1` volume, taker-buy, trade count, or OHLC in the origin label.
- Expanding medians, terciles, EWMA scales, and MVC-002 states remain **prior-only**, day-refit.
- F1 is not reopened. F2 / F3 / F4 stay untested as forecast add-ons unless Anuj opens a **separate** labelled experiment. They are **not** a search menu inside MVC-006.
- Quote volume / `taker_buy_quote` stay forbidden in four-window tables.
- Q1 cell counts **must not** drop a rare condition, merge G+S with R+B, or pick an activity tercile as the feature.

Hour, volatility state, and `R_vol` terciles remain **descriptive slices** if reported. They are not a licence to search a best hour, state, or activity cut on previously examined windows.

---

## 5. Simple baselines before any model

Empirical quantiles only. No GARCH, HAR, ML, or new model family. No predictive fit in this PR.

Walk-forward, chronological, expanding origin after burn. At origin `t`, every baseline uses **prior** post-burn observations only.

| Arm | Predictive distribution of `z^ρ` | Role |
| --- | --- | --- |
| **B2** | Global expanding empirical quantiles (frozen MVC-003) | Simple EWMA-shape baseline |
| **C** | Frozen MVC-003 state × contraction-risk candidate | Frozen nested shape candidate |
| **P** (proposed) | Expanding empirical quantiles **within** the origin’s four-condition label, when that cell has `n ≥ n_min`; else fall back to **B2** | Proposed price–flow conditioner vs simple baselines |
| Persistence of last `z^ρ` | Last completed horizon’s standardized range | Magnitude/shape persistence check only; not a new model |

Laplace ε=1 at the expanding median, matching MVC-003/004. `n_min` = 50 (15m) / 30 (1h).

**Matched origins:** B2, C, and P compared on the same eligible mask. Invalid four-condition labels do not invent a nearest neighbour. Report fallback counts.

A later nested arm that splits **C** by the four conditions is **not** opened in this draft. Opening it would be a further design choice (§9). Simple P vs B2 comes before any richer stack.

Proposed scores, **only after an authorized run:** mean pinball on `z^ρ` at the declared Q grid; skill `1 − pinball_P / pinball_B2` and `1 − pinball_P / pinball_C`; CRPS proxy on `{0.05,…,0.95}`; coverage of [Q05,Q95] and [Q25,Q75]. Day-block bootstrap, block = 1 UTC calendar day, B=500, 90% CI. Non-overlapping bars. Report `n` and unique scored days.

MVC-003/004 min-effect (skill > +1.0% **and** CI entirely above 0 on both long windows) may be reused as a **reporting rule**. On previously examined windows that rule is **not** holdout confirmation. Whether to reuse it is **flagged** (§9).

A negative or null result is valid.

---

## 6. Hard exclusions

- No UP/DOWN classifier; no trading signal; no forecast claim of executable range.
- No directional trading, profitability, opportunity, or PnL.
- No PIP-001 reactivation.
- No GARCH / HAR / ML / new model families in this lock.
- No threshold or feature selection on previously examined windows, and none from MVC-005 Q1.
- No pooling of windows.
- No untouched-holdout, confirmatory-forward, or independent-replication claim for these dates.
- No Freeze / labeler / CDR edits; no retune of EWMA λ, MVC-002 states, MVC-003 C, or MVC-004 F1.
- No absorption / failed-auction / hidden-liquidity labels from candle aggregates.
- No averaging of 1-minute imbalance ratios to form horizon `I`.
- Research-only. Live authority unchanged.

---

## 7. Hard stop before any fit

This PR stops at the draft predeclaration.

**Not authorized by this document:**

1. Any MVC-006 characterization, scoring, or predictive fit.
2. Any download or use of new archives.
3. Any read or use of MVC-005 Q1 results.
4. Implementation of a scoring script against market windows.
5. Results artifacts.

Anuj reviews this draft. A later amendment, if needed, is committed **before** any run. Fitting starts only after an explicit authorization that is separate from MVC-005 Q1.

---

## 8. Deliverables (this PR)

1. This draft → `research/mvc006/MVC006_PREDECLARATION_2027-01-02.md`
2. Store copy → `docs/CHRONOSENTIMENT_MVC006_PREDECLARATION_2027-01-02.md`
3. **Stop.** Review only. Do not merge from this worker. Do not execute the research.

---

## 9. Open choices (not already locked)

These are **not** silently decided. Q1 must not decide them.

1. **MVC-006 definition itself.** Neither the repo nor the project store defines MVC-006. The predictive question in this draft is proposed from the MVC ladder and from MVC-005’s “characterization only / no pinball” lock. Anuj may replace the question.
2. **Whether price–flow conditions are the MVC-006 conditioner.** Alternative already-named leftovers (F2 trade count, F3 taker-buy ratio, F4 volume change) stay closed unless Anuj opens a separate experiment. This draft does not search among them.
3. **Primary horizon.** Proposed 15m to match MVC-005 characterization. MVC-004’s primary predictive horizon was 1h for a different question.
4. **Primary target.** Proposed `z^ρ`. Whether `z^σ` is co-primary is unlocked.
5. **Aggregation lock.** Proposed reuse of tip calendar-complete aggregation. MVC-005 predeclaration §2a does not use the word “calendar”; the merged code does.
6. **Comparator set.** Proposed simple path: P vs B2 first, then P vs frozen C. Nested C×condition is not opened.
7. **Disposition rule.** Reuse of the MVC-003/004 +1% / 90% CI rule is optional reporting language only. These windows cannot confirm a holdout.
8. **Gate on MVC-005 review.** Proposed: no MVC-006 fit until MVC-005 characterization is reviewed on its own track. Q1 still cannot select features after that review.
9. **Forward window end date.** Proposed: keep `[2026-11-01, 2026-12-05)`. Adding later complete days is a separate authorization.
10. **Metric family.** Proposed pinball/CRPS on `z^ρ`, matching MVC-003/004. MVC-005 Phase A used descriptive quantiles, not skill scores.

Until Anuj locks the open choices, MVC-006 remains a draft predeclaration and a hard stop.
