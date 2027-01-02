# MVC-005 — Price–Flow Agreement Characterization (Predeclaration)

**As of:** 2026-12-05 Asia/Calcutta (recovered 2026-12-31 Asia/Calcutta)  
**Rules:** `.cursor/rules/chronosentiment-core.mdc`  
**Status:** Corrected follow-up predeclaration + **Amendment 1** + **Amendment 2** (2026-12-31 Asia/Calcutta). Anuj-approved preparation only. This is **not** the first MVC-005 lock.  
**Phase:** **A — characterization only.**  
**Frozen inputs (reproduce, do not retune):** Phase B EWMA λ=**0.94**; MVC-002 quiet/normal/active (trailing 30d P33/P67).  
**Immutable:** Freeze v1.0.0, labeler, CDR/PIP-001, MVC-001/002/003/004 result artifacts — **not modified**.  
**Base tip at lock:** `governance-hardening` `532e38aef31302bbb937cc3ef14d223b3df383cf`.  
**PR:** https://github.com/nikhilmore54/chronosentiment/pull/34

## Research question

When **executed buy/sell aggression** disagrees with the **completed candle's price direction**, what does that tell us about **subsequent market behaviour**?

MVC-005 Phase A is **characterization only**. It describes frequencies, persistence, and conditional distributions of subsequent range, volatility, and standardized returns. It does **not** build an UP/DOWN classifier, a trading signal, or a forecast claim.

**Headline focus:** the two **disagreement** conditions, reported **separately**:

- **G+S** — green candle and sell-dominant aggression (`close > open` and `I < 0`)
- **R+B** — red candle and buy-dominant aggression (`close < open` and `I > 0`)

The two agreement conditions (**G+B**, **R+S**) remain in every table. Pooled agreement-versus-disagreement contrasts are **supporting only**, never the headline.

Focus: first characterize each condition on the completed observation candle; only then describe subsequent behaviour. Not direction classification, not profitability, not executable BBO range. Disagreement is an **observation**, not an absorption finding (§3g).

---

## Provenance (prior MVC-005 research)

Prior MVC-005 research provenance: An earlier MVC-005 characterization results artifact is present in the project conversation history as `Pasted text(20261216-014614).txt`. Its metadata references `research/mvc005/MVC005_PREDECLARATION_2026-12-08.md`, but the original predeclaration, execution audit and source implementation have not been located in the current repository or project store. The results artifact contains earlier characterization outputs using the labels Agree-Up, Agree-Down, Disagree-1 and Disagree-2 across four historical windows and two horizons. Their exact mapping to the corrected G+S/R+B definitions has not been independently established. The present predeclaration therefore governs a corrected follow-up characterization, not an untouched first examination of these data. Previously examined windows must not be represented as untouched confirmatory holdouts.

The pasted-text artifact was **not reachable** on this worker VM or in the project store during Amendment 2. The JSON was **not re-opened** in this amendment. The paragraph above is Anuj’s provenance statement. This document does **not** claim that the 8 December predeclaration, the execution audit, or the source implementation was recovered. This document does **not** map Agree-Up / Agree-Down / Disagree-1 / Disagree-2 onto G+B / R+S / G+S / R+B.

This amendment locks the corrected aggregation and characterization methodology for the follow-up run. A historical period does not become an untouched holdout because the analysis now uses corrected definitions.

---

## 0. Data availability (field presence only — no condition frequencies)

**This lock does not compute condition frequencies, disagreement shares, or any characterization statistic.** Counts of the four conditions, doji, invalid flow, and activity cells are **deferred to the authorized run**.

Source: Binance Vision BTCUSDT Spot **1m** klines, same frozen pipeline as MVC-001/002/003/004. Cached parquets were **not mounted** on the recovery VM (`/tmp/mvc001_binance_data` absent). Presence was confirmed by downloading **one source archive per window** and checking that required columns exist and contain at least one finite value. Probe archives: monthly `2022-09`, `2022-11`, `2023-11`, `2024-11`; daily `2026-11-01`. **No** imbalance, candle-direction, or condition labels were computed on those files.

Canonical kline schema (`research/mvc001/binance_io.py`): `open_time, open, high, low, close, volume, close_time, quote_volume, n_trades, taker_buy_base, taker_buy_quote, ignore`. All five probe archives had **12** columns and finite values for every field in the table below.

### 0a. Source archives (probed 2026-12-31)

| Field | REPL burn 2022-09 | REPL 2022-11 | BACK 2023-11 | EXPL 2024-11 | FWD 2026-11-01 | Role in MVC-005 |
| --- | :---: | :---: | :---: | :---: | :---: | --- |
| open, high, low, close | yes | yes | yes | yes | yes | candle OHLC; direction; range/return/rvol |
| `volume` (base asset) | yes | yes | yes | yes | yes | **characterization input** |
| `n_trades` | yes | yes | yes | yes | yes | **characterization input** |
| `taker_buy_base` | yes | yes | yes | yes | yes | **characterization input** (`V_buy`) |
| `quote_volume` | yes | yes | yes | yes | yes | **exploratory-only** |
| `taker_buy_quote` | yes | yes | yes | yes | yes | **exploratory-only** |

### 0b. Frozen parquet keep-lists (pipeline, not re-audited caches)

The frozen writers drop quote fields on the backward, forward, and historical-replication caches. MVC-005 **does not rebuild** those caches to add quote fields.

| Writer | Populations | Quote fields kept? |
| --- | --- | --- |
| `scripts/mvc001_binance_download_verify.py` | EXPL 2024-11…2026-10 | **yes** (`quote_volume`, `taker_buy_quote`) |
| `scripts/mvc001_phase_b_forecast_validate.py` | BACK monthly; FWD daily | **no** |
| `scripts/mvc002_additional_historical_replication.py` | REPL 2022-09…2023-10 | **no** |

**Role lock (same spirit as MVC-004):** MVC-005 characterization uses **base** `volume`, `taker_buy_base`, and `n_trades` only. Quote analogues remain **exploratory-only** design probes on the 2024-11…2026-10 cache, labelled EXPLORATORY. They **must not** enter the four-window characterization tables. Archive presence of quote fields **does not** authorize adding them to the caches that currently omit them.

**Unit / format awareness (locked, not re-measured here):**

- Timestamps normalized via the existing pipeline (`open_time_ms`); Spot archives use ms before 2025-01-01 and µs from 2025-01-01 (detect by magnitude).
- `volume` / `taker_buy_base`: base-asset units.
- Horizon bars are built from 1m by the aggregation rules in §2a. Gaps preserved; **no forward-fill**. A horizon bar that would span a 1m gap is dropped.

---

## 1. Windows (separate; no pooling; not untouched holdouts)

These four date windows are retained from the MVC-003/004 split so tables stay comparable. They are **not** labelled as untouched confirmatory holdouts. Earlier MVC-005 characterization already examined historical windows, including forward-period results. A corrected definition does not restore untouched-holdout status.

| Label | Declared half-open window (UTC) | Load / burn | Role |
| --- | --- | --- | --- |
| **PREVIOUSLY EXAMINED — 2024-11…2026-10** | `[2024-11-01, 2026-11-01)` | burn inside window | Previously examined window. Not an untouched holdout. Design/sanity use only; no holdout claim |
| **PREVIOUSLY EXAMINED — FORWARD** | `[2026-11-01, 2026-12-05)` | daily klines; short-window burn (below) | Previously examined forward-period window (thin). **Not** an untouched confirmatory-forward holdout. Window **locked** at the MVC-003/004 end date; later complete days are **not** added in this predeclaration |
| **PREVIOUSLY EXAMINED — BACKWARD** | `[2023-11-01, 2024-11-01)` | burn inside window | Previously examined long window. **Not** a primary untouched confirmatory holdout |
| **PREVIOUSLY EXAMINED — HISTORICAL** | `[2022-11-01, 2023-11-01)` | load from **2022-09-01** for burn | Previously examined historical window. **Not** an independent untouched replication holdout |

Every metric labelled by window. **Never pool.** The four windows stay separate in every frequency table, every activity summary, and every subsequent-behaviour table.

**What the new run can claim:** a corrected follow-up characterization on these previously examined windows, using the aggregation and definitions locked here.

**What the new run cannot claim:** an untouched first examination; confirmatory holdout confirmation; independent replication of previously unseen data.

### 1a. Scored-origin window clip (hard — 2022-10-31 leak must not recur)

A scored **origin** is eligible iff **all** of the following hold:

1. The origin is a completed horizon bar after burn, with a next horizon bar `t+1` that exists (needed for subsequent-behaviour outcomes).
2. The origin bar **open timestamp** (UTC) lies in the declared half-open interval **`[lo, hi)`**.
3. For the previously examined historical window, bars on **2022-10-31** (and any other timestamp `< 2022-11-01`) may be used **only** as burn / causal history. They **must not** be scored origins.

Burn may use data before `lo` for warm-up only. The known MVC-002/003/004 leak — scoring **95** (15m) / **23** (1h) origins on **2022-10-31** after a 60-day burn from 2022-09-01 — is **forbidden**. Implementation must emit a window audit (`n_origins_outside_declared_[lo,hi)` must be **0** on every window×horizon) **before** any characterization table is interpreted.

The **target** is the next horizon bar. The last origin whose `t+1` would fall on or after `hi` is dropped because `t+1` must exist inside the loaded series; scored origins themselves remain clipped to `[lo, hi)`.

### 1b. Burn-in (frozen pipeline)

- Default: **60 days** of horizon bars, as `burn = min(60 × bars_per_day, max(0, n // 5))` (MVC-003).
- **PREVIOUSLY EXAMINED — FORWARD** only: same short-window rule as MVC-003/004 — `burn = min(burn, max(2 × bars_per_day, n // 10))` — because a 60-day burn would consume the thin forward window. This is warm-up length, not a threshold search.

### 1c. Thin forward — sufficient-sample rule (locked)

If a window×horizon table has **unique scored days < 60**, mark that window **INCONCLUSIVE / thin**. Forward thinness **does not veto** long-window characterization. Same spirit as MVC-003 §9. Thinness does **not** make the forward window an untouched holdout.

---

## 2. Horizons

- **Primary:** non-overlapping **15m** bars.
- **Secondary:** non-overlapping **1h** bars.
- **1m:** **not included** as a scored characterization horizon. 1m klines are the aggregation source only. No 1m diagnostic tables in this Phase A lock.

Gaps preserved; no forward-fill.

### 2a. Aggregation from 1m to 15m / 1h (hard)

Each scored 15m or 1h bar is a **completed** non-overlapping aggregate of its constituent 1m candles. Aggregation is:

| Horizon field | Rule |
| --- | --- |
| `open` | **first** 1m `open` |
| `close` | **last** 1m `close` |
| `high` | **max** 1m `high` |
| `low` | **min** 1m `low` |
| base `volume` | **sum** of 1m `volume` |
| `n_trades` | **sum** of 1m `n_trades` |
| `taker_buy_base` | **sum** of 1m `taker_buy_base` |
| average volume per trade | **total** aggregated base `volume` **/** **total** aggregated `n_trades` (when `n_trades > 0`) |

**Imbalance `I` is computed from the aggregated volumes** (`V_buy` and `volume` on the completed 15m/1h bar). It is **never** the mean, median, or any other average of the 1-minute imbalance ratios.

Average volume per trade is **never** the mean of the 1-minute average-volume-per-trade values.

---

## 3. Definitions (locked)

All condition variables are computed on the **completed** origin bar `t`. Subsequent outcomes use bar `t+1` only. The future candle is **never** used to classify the present condition.

### 3.0 Classification lock (unmistakable)

On the completed observation candle, after aggregation (§2a):

| Object | Rule | Disposition |
| --- | --- | --- |
| **green** | `close > open` | eligible candle direction |
| **red** | `close < open` | eligible candle direction |
| **doji / flat** | `close = open` | **reported separately**; **not** a fifth condition; **not** forced into the four conditions |
| **buy-dominant** | `I > 0` | eligible flow direction |
| **sell-dominant** | `I < 0` | eligible flow direction |
| **exactly balanced** | `I = 0` with otherwise valid volume | **reported separately**; **not** forced into the four conditions |
| **invalid volume / flow** | any §3b failure, including zero volume | **reported separately**; **not** forced into the four conditions |

A candle enters one of the four conditions **only** when it is green or red **and** flow is buy-dominant or sell-dominant. Doji candles and invalid-volume candles stay in their own QC rows. They are **never** reassigned to G+B, G+S, R+S, or R+B.

### 3a. Signed executed imbalance

On the completed **aggregated** horizon bar:

- `V_buy = taker_buy_base` (sum of 1m taker-buy base volume; §2a)
- `V_sell = volume − V_buy` (`volume` = sum of 1m base volume; §2a)
- `I = (V_buy − V_sell) / (V_buy + V_sell)` when the denominator is valid

`I` uses those **aggregated** volumes only. Averaging 1-minute `I` values is forbidden.

`I ∈ [−1, 1]` when valid. Positive `I` means executed **buy-dominant** aggression; negative `I` means executed **sell-dominant** aggression.

This construct is **executed taker volume imbalance** on Binance klines. It is **not** L1 resting bid/ask quantity imbalance (baseline OF ±0.30). Do not relabel historical OF. Do not equate `I` with RP-608-OFX absorption/acceptance labels.

### 3b. Zero or invalid volume / flow (explicit; no post-hoc epsilon)

An origin has **invalid flow** (and cannot enter the four conditions) if **any** of the following holds:

1. `volume` is missing or non-finite.
2. `taker_buy_base` is missing or non-finite.
3. `volume ≤ 0` (includes exact zero).
4. `taker_buy_base < 0`.
5. `taker_buy_base > volume` (would make `V_sell < 0`).
6. `V_buy + V_sell ≤ 0` (equivalent to `volume ≤ 0` when `V_sell = volume − V_buy` and (5) is already excluded).

**No additive epsilon** is applied to volume, to `V_buy + V_sell`, or inside `I`. Invalid-flow origins, including **zero volume**, stay in QC counts and **drop** from the four conditions and from condition-conditional outcome tables. They are **not** reassigned to a nearest valid neighbour, **not** treated as doji, and **not** forced into G+B / G+S / R+S / R+B. Zero and invalid cases are **preserved** in every window’s QC report.

**Counts to report later** (authorized run only), per window×horizon:

- zero volume (`volume = 0`)
- negative / missing / non-finite volume
- missing / non-finite `taker_buy_base`
- `taker_buy_base < 0` or `taker_buy_base > volume`
- total invalid-flow origins among post-burn, window-clipped bars

### 3c. Candle direction

On the completed origin bar, using that bar’s open and close:

| Label | Rule |
| --- | --- |
| **green** | `close > open` |
| **red** | `close < open` |
| **doji / flat** | `close = open` (exact equality of the stored floats) |

Doji/flat is a **separate** candle class. It is **counted** and **excluded** from the four price–flow conditions. A doji is **never** forced into G+B, G+S, R+S, or R+B, even if `I` is valid and nonzero. Missing or non-finite open/close → invalid candle, counted, excluded.

The same rule labels the **next** bar’s direction for persistence-versus-reversal (Q5). Next-bar doji is counted separately and is neither persistence nor reversal. The next bar is an **outcome** only; it is not used to classify the origin.

### 3d. Flow direction and neutral band (a priori)

Flow direction is the **sign of `I`**. The neutral rule is fixed **now**:

| Label | Rule |
| --- | --- |
| **buy-dominant** | `I > 0` |
| **sell-dominant** | `I < 0` |
| **flow-neutral** | `I = 0` exactly (valid flow, equal buy and sell volume) |

There is **no** `|I| < c` band. `I = 0` is counted as flow-neutral (exactly balanced) and **excluded** from the four conditions. Exactly balanced volume is **reported separately**. This rule is **not** set from exploratory data. Changing it after results would require a labelled amendment **before** re-running.

### 3e. Four conditions (agreement vs disagreement)

Eligible origin: valid candle direction ∈ {green, red} **and** valid flow with `I ≠ 0`. Classification uses **only** the completed observation candle at the origin.

| ID | Candle | Flow | Class | Role |
| --- | --- | --- | --- | --- |
| **G+S** | green (`close > open`) | sell-dominant (`I < 0`) | **disagreement** | **headline** |
| **R+B** | red (`close < open`) | buy-dominant (`I > 0`) | **disagreement** | **headline** |
| **G+B** | green (`close > open`) | buy-dominant (`I > 0`) | **agreement** | reported |
| **R+S** | red (`close < open`) | sell-dominant (`I < 0`) | **agreement** | reported |

**Headline tables report G+S and R+B separately.** They are not collapsed into one disagreement bucket for the primary reading.

Supporting only: **Disagreement share** = `(n_{G+S} + n_{R+B}) / n_eligible`; **Agreement share** = `(n_{G+B} + n_{R+S}) / n_eligible`.

Doji, exactly balanced flow (`I = 0`), invalid flow / invalid volume (including zero volume), and invalid candle are reported as separate QC rows and are **not** in the denominator of the four-condition shares. Those candles are **not** forced into the four conditions.

### 3f. Activity (causal relative baselines)

On the completed origin bar:

| Activity | Raw | Relative (causal) |
| --- | --- | --- |
| Base volume | `volume_t` | `R_vol,t = volume_t / V̄_t` |
| Trade count | `n_trades_t` | `R_n,t = n_trades_t / N̄_t` |
| Average volume per trade | `avpt_t = volume_t / n_trades_t` on the **aggregated** bar (`volume` and `n_trades` are horizon totals; §2a) | `R_avpt,t = avpt_t / Ā_t` |

**Baselines (precise):**

- `V̄_t` = causal **expanding median** of **prior** same-horizon `volume` (all prior completed horizon bars in the loaded series, **not** UTC-hour adjusted).
- `N̄_t` = causal expanding median of prior same-horizon `n_trades`.
- `Ā_t` = causal expanding median of prior same-horizon `avpt`, using only prior bars with `n_trades > 0` and finite `avpt`.
- **Day-refit:** at the start of each UTC calendar day, freeze the median of observations from **strictly earlier days** (same protocol as MVC-004 `expanding_median_baseline`). Same-day later bars do not update that day’s baseline.
- **min_obs** = `n_min` = **50** (15m) / **30** (1h). If fewer than `n_min` prior valid observations exist, the baseline is unavailable.

**Invalid activity (no epsilon):**

- `R_vol` invalid if `volume_t` missing/non-finite/`≤ 0`, or `V̄_t` unavailable/`≤ 0`.
- `R_n` invalid if `n_trades_t` missing/non-finite/`≤ 0`, or `N̄_t` unavailable/`≤ 0`.
- `avpt_t` invalid if `n_trades_t ≤ 0` or non-finite, or `volume_t` invalid; `R_avpt` invalid if `avpt_t` invalid or `Ā_t` unavailable/`≤ 0`.
- **No** `log`, **no** additive epsilon inside any ratio.

Invalid activity does **not** by itself drop an otherwise eligible four-condition origin from unconditioned tables. It drops that origin only from the corresponding activity-conditioned slice. Report invalid-activity counts later.

**Activity terciles (conditioning, not a search):** for each relative measure, causal expanding **P33/P67** of **prior** valid relative values, day-refit, labelled low/mid/high. **Headline** activity conditioner = **`R_vol` terciles**. `R_n` and `R_avpt` terciles are **supporting** slices, reported in parallel. Previously examined windows **must not** be used to pick a winning activity measure.

Baselines are **global historical**, not time-of-day surprises. Reports must not describe them as hour-adjusted.

### 3g. Disagreement is not absorption (hard)

A green candle with sell-dominant aggression (**G+S**), and a red candle with buy-dominant aggression (**R+B**), are **observations** of price–flow disagreement on a completed candle aggregate.

**Do not equate disagreement with absorption.** Candle aggregates alone **cannot** prove that passive buyers absorbed selling, or that passive sellers absorbed buying. Investigating that mechanism would require trade ordering, liquidity replenishment, and order-book information. MVC-005 has none of those inputs. Reports must describe G+S and R+B as disagreement observations. They must **not** label them absorption, failed auction, or hidden liquidity.

---

## 4. Causality (hard)

- Condition, activity, hour, and volatility state use information available at the **end of completed bar `t`** or earlier.
- **All conditioning information comes from completed candles at the observation origin.**
- **Forbidden:** any use of bar `t+1` volume, trade count, taker-buy, or OHLC to label the origin condition. The future candle is **not** used to classify the present condition.
- Subsequent outcomes are bar `t+1` only (one-bar-ahead characterization). Multi-bar paths are out of scope for this lock.
- Expanding medians, terciles, EWMA scales, and MVC-002 states are **prior-only**.

---

## 4a. Two-stage reporting order (hard)

Phase A has two stages. Stage 2 **must not** be interpreted before Stage 1 tables exist.

**Stage 1 — characterize the conditions themselves** (completed observation candle only):

1. Frequency of **each** of the four conditions, with **G+S** and **R+B** shown separately as the headline.
2. Volume and trade-count characteristics of each condition (raw and causal relative activity; §3f).
3. Distribution of those frequencies and activity characteristics across the **four previously examined windows, unpooled**.
4. QC rows for doji, exactly balanced flow, zero/invalid volume, and invalid candles — preserved, not forced into the four conditions.

**Stage 2 — subsequent behaviour** (only after Stage 1), still unpooled by window:

- subsequent range and volatility
- upside / downside movement
- returns, quantiles, asymmetry, and tails
- persistence and reversal of the observed candle direction

Stage 2 outcomes use bar `t+1`. Stage 2 never feeds back into Stage 1 labels.

---

## 5. Subsequent outcomes (locked)

Stage 2 only. At origin `t`, after the completed observation candle has already been classified, characterize bar `t+1`. These outcomes **do not** enter the origin classification.

EWMA scale at `t` uses frozen Phase B λ=**0.94** on 1m squared log returns mapped to the horizon (MVC-003 §4):

- `σ̂_t` = EWMA rvol forecast for the next bar
- `ρ̂_t` = EWMA-mapped range forecast (`σ̂_t` × causal expanding median of `range_bps / rvol`)

| Outcome | Definition |
| --- | --- |
| Next-bar return | `r_{t+1} = log(close_{t+1} / open_{t+1})` |
| Upside / downside movement | `r^+_{t+1} = max(r_{t+1}, 0)`, `r^-_{t+1} = max(−r_{t+1}, 0)` |
| Next-bar realized range | `rng_{t+1} = (high−low)/open` in bps (`range_bps`) |
| Next-bar realized vol | `rvol_{t+1}` = sqrt of sum of 1m squared log returns inside bar `t+1` |
| Standardized range | `z^ρ_{t+1} = rng_{t+1} / ρ̂_t` |
| Standardized vol | `z^σ_{t+1} = rvol_{t+1} / σ̂_t` |
| Standardized return | `z^r_{t+1} = r_{t+1} / σ̂_t` |
| Standardized upside / downside | `z^+_{t+1} = r^+_{t+1} / σ̂_t`, `z^-_{t+1} = r^-_{t+1} / σ̂_t` |
| Next-bar candle direction | green / red / doji by §3c on bar `t+1` |

If `σ̂_t` or `ρ̂_t` is ≤ 0 or non-finite, the corresponding standardized outcome is **unscored** (count later). Raw `rng` and `rvol` may be reported as supporting magnitude context; **headline** range/vol objects are the EWMA-standardized ones.

These are OHLCV candle outcomes. They are **not** executable bid/ask range. No tradable-movement / opportunity / execution-risk claims.

Declared quantile grid for distributions: **Q = {0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95}**.

---

## 6. Conditioning context

Available at origin `t` only:

1. **UTC hour** of the origin bar open, `{0,…,23}`.
2. **Volatility state** ∈ {quiet, normal, active} — frozen MVC-002 trailing 30d P33/P67 on same-horizon rvol. No retune.
3. **Activity terciles** of `R_vol` (headline) and of `R_n` / `R_avpt` (supporting), §3f.

Hour and state slices are descriptive context. They are not a licence to search a “best hour” or “best state” on previously examined windows.

---

## 7. Questions to predeclare (not answered in this document)

Phase A reports **descriptive characterization**. It does **not** score pinball skill, does **not** declare IMPROVES / NO IMPROVEMENT, and does **not** fit a predictive model of `z`.

Apply every question **separately** to each of the four previously examined windows and each scored horizon (15m primary, 1h secondary). No window is treated as an untouched confirmatory holdout. **Q1 is Stage 1. Q2–Q5 are Stage 2** and are interpreted only after Q1.

Headline of every question: **G+S** and **R+B**, reported **separately**. G+B and R+S remain in the tables. Pooled agreement vs disagreement is supporting only.

### Q1 — Stage 1: frequency and activity characteristics of each condition

- Counts and shares of **G+S, R+B, G+B, R+S** among eligible origins, **unpooled** across the four previously examined windows.
- Volume and trade-count characteristics of each condition: `volume`, `n_trades`, `avpt`, and the causal relative measures `R_vol`, `R_n`, `R_avpt` (median and the declared Q grid).
- QC counts, preserved separately: doji, exactly balanced flow (`I = 0`), zero/invalid volume and flow, invalid candle, unscored scale.
- Same frequencies and activity summaries **by UTC hour** and **by volatility state**.
- Same frequencies **conditional on `R_vol` tercile**; supporting tables for `R_n` and `R_avpt` terciles.
- Supporting only: pooled disagreement share and agreement share.
- Report cell `n`. Thin cells (`n < n_min`) are labelled thin; they are not dropped silently.

### Q2 — Stage 2: subsequent standardized range and volatility

For **G+S** and **R+B** separately (headline), and for G+B and R+S:

- Distribution of `z^ρ_{t+1}` and `z^σ_{t+1}`: `n`, mean, and the declared Q grid.
- Same summaries by hour, by volatility state, and by `R_vol` tercile (supporting: other activity terciles).
- Supporting only: pooled disagreement-minus-agreement contrast on **median** `z^ρ` and **median** `z^σ`.

### Q3 — Stage 2: subsequent upside/downside movement and standardized returns

For **G+S** and **R+B** separately (headline), and for G+B and R+S:

- Distribution of `z^r_{t+1}`, `z^+_{t+1}`, and `z^-_{t+1}`: `n`, mean, median, declared Q grid.
- **Asymmetry:** Bowley skew `(Q75 + Q25 − 2×Q50) / (Q75 − Q25)` when `Q75 ≠ Q25`; also `P(z^r > 0)` and mean of `z^+` vs mean of `z^-`.
- Supporting only: the same summaries for pooled disagreement vs pooled agreement.

Q3 describes the subsequent return **distribution**. It is **not** an UP/DOWN accuracy claim.

### Q4 — Stage 2: subsequent tails

For **G+S** and **R+B** separately (headline), and for G+B and R+S:

- **Tail exceedance:** `P(|z^r_{t+1}| ≥` causal expanding **P95** of prior `|z^r|`)`; separately upside `P(z^r ≥` causal P95 of `z^r`)` and downside `P(z^r ≤` causal P05 of `z^r`)`. Tail thresholds use **prior-only** history, day-refit, not the full sample of the scored window.
- Supporting only: pooled disagreement vs pooled agreement tail rates.

### Q5 — Stage 2: persistence versus reversal

On origins already classified from the completed observation candle. Price-direction validity is **not** conflated with flow validity.

**Q5 — outcome-specific next-bar eligibility**

1. `t+1` means the immediately next scheduled horizon interval. Never skip a missing or incomplete interval to find a later eligible bar.
2. Condition persistence: `t+1` must be a valid member of G+B, G+S, R+S or R+B. Doji, balanced flow, invalid flow and missing/incomplete bars are excluded from this transition denominator.
3. Candle-direction persistence/reversal: `t+1` must have valid OHLC and be green or red. Flow-neutral or invalid flow does not exclude an otherwise valid candle direction.
4. A doji is excluded from both transition calculations. A missing/incomplete bar is excluded from both.
5. Report exclusions separately for each outcome and calculate transition probabilities using their respective eligible denominators.

Example that remains allowed: a green `t+1` with `I = 0` is ineligible for the four-condition transition and eligible for candle-direction persistence/reversal. Same for a green or red candle with invalid volume if OHLC direction is valid.

Then report:

- **Condition persistence:** 1-step transition matrix `P(C_{t+1} | C_t)` using only origins whose `t+1` is a valid member of G+B, G+S, R+S or R+B; mean and median run length of each condition, ending a run when the immediately next scheduled interval is excluded from the condition denominator or changes condition; share of origins whose `t+1` repeats the same condition. Headline rows: **G+S** and **R+B**.
- **Candle-direction persistence:** `P(dir_{t+1} = dir_t | C_t)` only when `t+1` has valid OHLC and is green or red
- **Candle-direction reversal:** `P(dir_{t+1} = −dir_t | C_t)` only when `t+1` has valid OHLC and is green or red
- Condition-transition exclusions, reported separately: doji, balanced flow, invalid flow, and missing/incomplete bars. These origins contribute **no** condition transition.
- Candle-direction exclusions, reported separately: doji, missing/incomplete bars, and bars without valid OHLC. Flow-neutral or invalid flow is **not** a candle-direction exclusion when OHLC direction is valid.
- Same rates by hour, by volatility state, and by `R_vol` tercile
- Supporting only: pooled disagreement vs pooled agreement persistence/reversal rates

Q5 is a characterization of next-bar condition and candle direction **given** the observed condition. It is **not** a trading rule and **not** a classifier objective. Persistence uses `t+1` only as an **outcome**, never to classify the origin.

---

## 8. Uncertainty, dependence, and separate-window reading

- Score **non-overlapping** horizon bars only.
- Report **n scored** and **unique scored days**.
- **Day-block bootstrap** (block = 1 calendar day of scored origins), **B = 500**, 90% CI on: **G+S** and **R+B** shares (headline), supporting disagreement share, Stage 2 median-`z` summaries, and persistence/reversal rates (Q5). These CIs describe sampling uncertainty. They are **not** a forecast-skill gate.
- Secondary thin-every-4th-bar check on long windows: sign of the Stage 2 **G+S** and **R+B** median-`z` and persistence contrasts versus the matching agreement condition should agree for a “consistent” descriptive reading. Supporting pooled disagreement-versus-agreement signs are reported beside them.

**Separate-window reading (locked labels, applied only after an authorized run).** These labels compare previously examined windows. They are **not** untouched-holdout confirmation or independent replication of unseen data.

| Label | Rule |
| --- | --- |
| **DESCRIBED** | Long-window tables complete; cell counts reported; window audit clean |
| **INCONCLUSIVE / thin** | Unique scored days < 60, or required cells thinner than `n_min` so a contrast is undefined |
| **WINDOWS-AGREE** | The previously examined historical window matches the previously examined backward window on **all** of: (i) ranking of the four condition shares, with **G+S** and **R+B** compared separately, (ii) **G+S** share and **R+B** share each within overlapping 90% CIs **or** absolute difference ≤ 0.02, (iii) same **sign**, separately for **G+S** versus G+B and for **R+B** versus R+S, of the Stage 2 contrasts on median `z^ρ`, median `z^σ`, and candle-direction persistence |
| **WINDOWS-DISAGREE** | Any of (i)–(iii) fails on those two long windows |
| **WINDOWS-MIXED** | Some of (i)–(iii) agree and some fail |

Pooled disagreement share and pooled disagreement-minus-agreement contrasts may be reported as supporting notes. They **do not** replace (i)–(iii).

Forward, if thin, is reported and **does not** decide the separate-window label. The 2024-11…2026-10 window is labelled previously examined only.

A negative or null characterization (a disagreement condition looks like its matching agreement condition) is a **valid** Phase A result.

---

## 9. MVC-004 context (do not reopen F1)

MVC-004 tested whether causal **relative base volume (F1)** improved the **1h** EWMA-standardized range forecast beyond frozen MVC-003 candidate **C**. Disposition: **F1 did not improve the 1h standardized range forecast beyond C** (V vs C = NO IMPROVEMENT). That result is **not** a rejection of volume **composition** (taker-buy / signed imbalance). MVC-004 left F2/F3/F4 untested as forecast add-ons.

MVC-005 **does not reopen F1**, does **not** retune V/V0/C, and does **not** treat a characterization of `I` as a second F1 forecast experiment. Relative volume here is an **activity context** for conditioning, using the ratio-to-median definition in §3f, not a revival of the F1 pinball comparison.

---

## 10. Hard exclusions

- No UP/DOWN classifier; no trading signal; no forecast claim.
- No directional trading, profitability, opportunity, or PnL.
- No executable-range / BBO claims.
- No PIP-001 reactivation.
- No GARCH / HAR / ML / new model families.
- No threshold selection on the previously examined windows.
- No pooling of windows or of the four books / other research lines.
- No untouched-holdout, confirmatory-forward, or independent-replication claim for previously examined data.
- No Freeze / labeler / CDR edits; no retune of EWMA λ, MVC-002 states, MVC-003 C, or MVC-004 F1.
- Quote fields forbidden in the four-window characterization tables.
- No absorption / failed-auction / hidden-liquidity labels from candle aggregates (§3g).
- No averaging of 1-minute imbalance ratios to form horizon `I`.
- Zero/invalid volume, doji, and exactly balanced flow stay in QC rows; they are not forced into the four conditions.
- Negative result is valid. Research-only.

---

## 11. Deliverables (gated)

1. **This predeclaration + Amendment 1 + Amendment 2** → `research/mvc005/MVC005_PREDECLARATION_2026-12-05.md`  
   Store copy → `docs/CHRONOSENTIMENT_MVC005_PREDECLARATION_2026-12-05.md`
2. **Stop.** Anuj reviews. **No** characterization script run, **no** scoring of the previously examined windows, **no** results artifacts in this PR.
3. **Only after Anuj authorizes a run:** implementation + corrected follow-up characterization under `research/mvc005/results/` and a store findings report. Results must include the window audit (§1a), Stage 1 Q1 tables, and the QC counts in §3b / §3c / §3d **before** Stage 2 (Q2–Q5) tables are interpreted.

Any methodology change after this lock requires a labelled amendment **before** a run.

---

## 12. Approval gate

Anuj approved **preparation only** on 2026-12-31 Asia/Calcutta. This document locks corrected definitions, previously examined windows, horizons, QC rules, and questions for a **follow-up** characterization. It is **not** the first MVC-005 lock. Characterization and results generation are **not** authorized by this PR. Anuj reviews Amendment 2 before any run.

---

## Amendment 1 — (2026-12-31 Asia/Calcutta)

**Label:** AMENDMENT 1  
**Timestamp:** 2026-12-31 Asia/Calcutta  
**Trigger:** Anuj review of the MVC-005 predeclaration; preparation only.

Locked design preserved: Phase A characterization only; four unpooled previously examined windows; 15m primary / 1h secondary; origin clip `[lo, hi)`; 2022-10-31 leak forbidden; no UP/DOWN / trading / forecast / absorption claim; F1 not reopened; quote fields exploratory-only.

### A1. Classification remains unambiguous

- Green: `close > open`. Red: `close < open`. Doji: `close = open`, reported separately.
- Buy-dominant: `I > 0`. Sell-dominant: `I < 0`. Exactly balanced (`I = 0`) or invalid volume: reported separately.
- Doji candles and invalid-volume candles are **not** forced into the four conditions.

### A2. Aggregation

15m/1h bars: open = first open, close = last close, high = max high, low = min low; base volume, trade count, and taker-buy volume are sums; average volume per trade = total base volume / total trade count. **`I` is computed from the aggregated volumes, never by averaging the 1-minute imbalance ratios.**

### A3. Characterization before subsequent behaviour

Stage 1 first: frequency of each condition, its volume and trade-count characteristics, and its distribution across the four previously examined windows (unpooled). Only then Stage 2: subsequent range, upside/downside movement, returns, tails, persistence and reversal. All conditioning information comes from completed candles at the observation origin. The future candle is not used to classify the present condition.

### A4. Disagreement is not absorption

G+S and R+B are observations. Candle aggregates alone cannot prove that passive buyers absorbed selling or that passive sellers absorbed buying. Trade ordering, liquidity replenishment, and order-book information would be needed to investigate that mechanism.

### A5. Headline focus

The two disagreement conditions, **G+S** and **R+B**, are the central focus and are reported separately. Pooled agreement vs disagreement may remain supporting, not the headline. Zero/invalid cases are preserved. The four windows stay separate.

---

## Amendment 2 — (2026-12-31 Asia/Calcutta)

**Label:** AMENDMENT 2  
**Timestamp:** 2026-12-31 Asia/Calcutta  
**Trigger:** Anuj review of PR #34 and Amendment 1; provenance correction; preparation only.

### B1. Provenance

Prior MVC-005 research provenance is recorded in the Provenance section above, in Anuj’s statement, without strengthening it. The pasted-text JSON was not re-opened in this amendment. The 8 December predeclaration, execution audit, and source implementation are **not** claimed as recovered. Agree-Up / Agree-Down / Disagree-1 / Disagree-2 are **not** mapped onto G+S / R+B.

This document governs a corrected follow-up characterization. Previously examined windows are not untouched confirmatory holdouts.

### B2. A4 symmetry

Amendment 1 A4 now matches §3g: candle aggregates alone cannot prove that passive buyers absorbed selling **or** that passive sellers absorbed buying.

### B3. Q5 immediate next bar

Q5 uses the immediately following chronological horizon bar. If that next bar is ineligible **for that outcome**, record no transition for that outcome and report the exclusion separately. Do not skip to a later eligible bar. The same immediate-next-interval rule applies to condition persistence and to candle-direction persistence versus reversal. Eligibility is outcome-specific (§Q5): price-direction validity is not conflated with flow validity.
