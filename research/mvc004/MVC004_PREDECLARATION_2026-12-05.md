# MVC-004 — Causal Candle Volume vs 1h Standardized Range (Predeclaration)

**As of:** 2026-12-05 Asia/Calcutta  
**Rules:** `.cursor/rules/chronosentiment-core.mdc`  
**Status:** LOCKED + **Amendment 1** (2026-12-05 Asia/Calcutta) — Anuj-approved narrow F1 experiment. Amendment committed **before** any confirmatory results.  
**Depends on (reproduce, do not retune):** Phase B EWMA λ=**0.94**; MVC-002 quiet/normal/active + contraction-risk logits; MVC-003 candidate **C** (state × contraction-tercile empirical quantiles) **unchanged**.  
**Immutable:** Freeze v1.0.0, labeler, CDR/PIP-001, MVC-001/002/003 result artifacts — **not modified**.

## Research question (Amendment 1 — claim precision)

Does **causal relative base volume (F1)** add predictive information to the **1h EWMA-standardized realized-range distribution** beyond (i) global EWMA-shape alone (**B2**) and (ii) the frozen MVC-003 state×contraction candidate (**C**)?

MVC-004 **does not** test trade count (**F2**), taker-buy ratio (**F3**), or volume change (**F4**) as independent predictors in forecast comparisons. A negative F1 result must **not** be read as evidence that all volume information is useless.

Focus: residual **shape** of `z^ρ = range / ρ̂` after frozen EWMA scale — not a new magnitude model, not direction, not executable BBO range, not trading/PnL.

---

## 0. Data availability (cached Binance 1m klines — audited 2026-12-05)

Source caches under `/tmp/mvc001_binance_data/parquet` (same frozen pipeline as MVC-001/002/003).

| Field | REPL 2022-09…2023-10 | BACK 2023-11…2024-10 | EXPL 2024-11…2026-10 | FWD 2026-11-01…2026-12-04 | Role in MVC-004 |
| --- | :---: | :---: | :---: | :---: | --- |
| open, high, low, close | yes | yes | yes | yes | prices; range/return/rvol |
| `volume` (base asset) | yes | yes | yes | yes | **confirmatory** volume input |
| `n_trades` | yes | yes | yes | yes | **confirmatory** volume input |
| `taker_buy_base` | yes | yes | yes | yes | **confirmatory** volume input |
| `quote_volume` | **no** | **no** | yes | **no** | **exploratory-only** (not in V confirmatory) |
| `taker_buy_quote` | **no** | **no** | yes | **no** | **exploratory-only** (not in V confirmatory) |

**Unit / format quirks (locked awareness):**

- `open_time_raw_unit`: milliseconds (REPL/BACK); mixed ms+µs (EXPL); microseconds (FWD). Timestamps normalized via existing pipeline (`open_time_ms`).
- `volume` / `taker_buy_base`: base-asset units; rare exact zeros in REPL (~0.01% of 1m bars). Taker-buy ratio `taker_buy_base/volume` ∈ [0,1] empirically (no >1 observed in caches).
- Quote fields exist only on EXPL cache — **must not** enter confirmatory V; may appear only as exploratory design probes labelled EXPLORATORY.

---

## 1. Windows (same as MVC-003; separate; no pooling)

| Label | Window (UTC) | Role |
| --- | --- | --- |
| **EXPLORATORY** | 2024-11-01 … 2026-10-31 | Design / sanity only; no confirmatory claims |
| **CONFIRMATORY-FORWARD** | 2026-11-01 … 2026-12-04 | Holdout (thin) |
| **CONFIRMATORY-BACKWARD** | 2023-11-01 … 2024-10-31 | Primary long confirmatory |
| **ADDITIONAL REPLICATION** | 2022-11-01 … 2023-10-31 (burn from 2022-09) | Independent replication |

Every metric labelled by population. **Never pool.**

### Thin forward — sufficient-sample rule (locked)

If a population×horizon comparison has **unique scored days < 60**, mark that population **INCONCLUSIVE / thin** for disposition purposes. Forward thinness **does not veto** long-window decisions (same spirit as MVC-003 §9).

---

## 2. Horizons

- **Primary:** non-overlapping **1h** bars (matches where MVC-003 IMPROVES on `z^ρ`).  
- **Secondary:** non-overlapping **15m** bars (reported; does not alone flip 1h disposition unless 1h is inconclusive and 15m is decisive under the same min-effect rule on both long windows).  
Burn-in: **60 days** of bars (MVC-001/002/003). Gaps preserved; no forward-fill.

---

## 3. Target (locked)

At origin *t* (end of completed bar *t*), forecast bar *t+1*:

- Realized range: `rng_{t+1} = (high−low)/open` in bps on OHLCV candles (price legs only).  
- EWMA scale `ρ̂_t` = frozen Phase B construct (λ=0.94).  
- **Primary object:** `z^ρ_{t+1} = rng_{t+1} / ρ̂_t`.  
- Supporting (reported, not disposition drivers unless noted): `z^r`, `z^+`, `z^-` as in MVC-003.

**Not** executable bid/ask range. No tradable-movement / opportunity / execution-risk claims (cf. PIP-001).

---

## 4. Causality for volume (hard)

Volume features use information available at the **forecast origin** *t* (completed bar *t*) or **earlier** only.

- **Forbidden:** any use of bar *t+1* volume, trade count, or taker-buy (the forecasting/target bar).  
- Horizon aggregation of volume fields for bar *t* sums 1m fields inside bar *t* only (same causal cut as prices).  
- Expanding baselines / tercile thresholds: **prior history only** (day-refit at day starts, as MVC-003).

---

## 5. Causal volume feature set (Amendment 1 — F1 forecast-only)

All computed on the horizon bar at *t* (or trailing completed bars ≤ *t*):

| ID | Feature | Role after Amendment 1 | Definition |
| --- | --- | --- | --- |
| **F1** | Relative base volume | **Sole volume conditioner** in V / V0 forecast comparisons | `log(volume_t / V̄_t)` where `V̄_t` = causal **expanding (all-prior-observation) median** of prior horizon `volume` (min_obs = `n_min`). **Global historical baseline — NOT UTC-hour / time-of-day adjusted.** Reports must not describe F1 as a time-of-day volume surprise. |
| **F2** | Relative trade count | **Descriptive only** — never enters V/V0/S/B2/C pinball comparisons | `log((1+n_trades_t) / N̄_t)` with expanding median baseline |
| **F3** | Taker-buy ratio | **Descriptive only** — missing/invalid F3 must **not** remove an otherwise valid F1 forecast origin | `taker_buy_base_t / volume_t` if `volume_t > 0`; else NaN (descriptive row only) |
| **F4** | Volume change | **Unused** in all forecast comparisons and decision rules (not even descriptive tables required) | Declared unused under Amendment 1 |

**Volume-regime label (primary split for V / V0):** causal expanding **terciles** of **F1** (low/mid/high), thresholds = prior-only P33/P67 (same day-refit protocol as MVC-003 contraction terciles). Origins with invalid F1 follow §Amendment-1-B fallback (do not invent ε after seeing results).

**Exploratory-only (EXPL cache):** quote analogues remain design probes only; **excluded** from confirmatory V / V0 / decision rules.

No other volume transforms; no ML; no search over lags on confirmatory.

---

## 6. Nested forecast models (empirical quantiles only)

Declared quantiles: **Q = {0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95}**.  
Laplace ε=1 at expanding median.  
`n_min` = **50** (15m) / **30** (1h) — same as MVC-003.

| Model | Predictive distribution of `z^ρ` |
| --- | --- |
| **B2** | Global expanding empirical quantiles of `z` (EWMA-shape baseline) |
| **C** | Frozen MVC-003 candidate: state × contraction-risk tercile; fall back per frozen MVC-003 path (cell thin → B2; invalid cell → state-only if thick else B2). **Reproduce unchanged** — no retune |
| **V** | **C + F1 volume-regime:** within current C cell (state × contraction tercile), further split by **F1 tercile** when the 3-way cell `n≥n_min`; else fall back to **C**; else to **B2**. Invalid F1 → **C** (Amendment 1-B) |
| **V0** | **B2 + F1 only:** expanding quantiles within F1 tercile; fall back to B2 if thin or F1 invalid — isolates F1 vs state |
| **S** | **State-only** ablation (quiet/normal/active; no contraction; no volume); fall back to B2 — cheap nested arm, **supporting attribution only** (not a disposition driver) |

Report **fallback counts** for C, V, V0, S (full split vs each fallback) per population×horizon.

---

## 7. Metrics (primary → supporting)

**Primary:** mean pinball of each model on `z^ρ` at Q; skills:

- `skill(V vs C) = 1 − pinball_V / pinball_C`  
- `skill(V vs B2) = 1 − pinball_V / pinball_B2`  
- Also report `skill(C vs B2)`, `skill(V0 vs B2)`, `skill(V vs V0)`, `skill(S vs B2)` as attribution.

Also **CRPS** proxy (dense grid 0.05…0.95).

**Supporting:** coverage [Q05,Q95]/[Q25,Q75]; tail Brier for causal P95 exceedance of `z^ρ`; **F1** regime counts; **F2/F3 descriptive only** by state (no threshold search; not in skills).

**Uncertainty:** day-block bootstrap, block = 1 calendar day, **B=500**, 90% CI on skills. Report **n scored** and **unique scored days**. Secondary thin-every-4th bar sign check on long windows.

**Dependence:** score **non-overlapping** horizon bars only (primary tables).

---

## 8. Decision rules (locked; apply per comparison)

**Minimum effect:** skill > **+1.0%** **and** day-block 90% CI entirely above 0, on **primary 1h `z^ρ`**, on **both** confirmatory-backward **and** additional replication. Forward thin → INCONCLUSIVE for that pop; does not veto.

Apply **separately** to:

### 8a. V vs C (volume add-on to frozen MVC-003)

| Disposition | Rule |
| --- | --- |
| **IMPROVES** | Min-effect on both long windows for `skill(V vs C)` on 1h `z^ρ` |
| **NO IMPROVEMENT** | On both long windows, skill ≤ 0 or CI includes ≤0 with point skill < +1% |
| **INCONCLUSIVE** | Mixed long windows, or insufficient days, or only one long window meets min-effect |

### 8b. V vs B2 (volume-augmented stack vs EWMA-shape)

Same three dispositions on `skill(V vs B2)` (1h `z^ρ`).

Secondary 15m: reported; flips a comparison’s disposition only if that comparison’s 1h result is INCONCLUSIVE and 15m is decisive on both long windows under the same min-effect rule.

**Attribution notes (not dispositions):** if V improves vs B2 but not vs C → gain already captured by C; if V0 improves vs B2 but V ≉ V0 → volume mainly orthogonal to state; if V beats V0 and C → interaction / stacked value.

Exploratory never drives disposition.

---

## 9. Hard exclusions

- No new model families (no GARCH/HAR/ML).  
- No UP/DOWN / trading / opportunity / PnL / executable-range claims.  
- No Freeze / labeler / CDR edits; no retune of EWMA, MVC-002, or MVC-003 C.  
- Quote/taker-quote features confirmatory-forbidden (availability gap).  
- Negative result is valid. Research-only.

---

## 10. MVC-002 / MVC-003 volume factual baseline (for readers)

- MVC-002 **states/events**: rvol only — no volume.  
- MVC-002 **headline logits**: no base/quote/taker/trade-count inputs (optional `log(volume)` / `log(1+n_trades)` were predeclared secondary and **not enabled**). Source pins: Amendment 1-E.  
- MVC-003 candidate **C**: **no** volume conditioning. Pin: Amendment 1-C.  
MVC-004 is the first confirmatory test of causal **relative base volume (F1)** for standardized **range shape**.

---

## 11. Deliverables (gated)

1. Predeclaration + **Amendment 1** → `research/mvc004/MVC004_PREDECLARATION_2026-12-05.md`  
2. Store copy → Project store `docs/CHRONOSENTIMENT_MVC004_PREDECLARATION_2026-12-05.md`  
3. After Amendment 1 commit only: implementation + confirmatory results under `research/mvc004/results/` + store `docs/CHRONOSENTIMENT_MVC004_VOLUME_RANGE_RESULTS_2026-12-05.md` (separate commit; C reproduction gate first).

---

## 12. Approval gate

Anuj approved the narrow **F1** experiment subject to **Amendment 1** below. Amendment 1 is committed **before** any confirmatory results. Any further methodology change after Amendment 1 requires another labelled amendment commit before re-running.

---

## Amendment 1 — PRE-RESULTS (2026-12-05 Asia/Calcutta)

**Label:** PRE-RESULTS AMENDMENT 1  
**Timestamp:** 2026-12-05 Asia/Calcutta (committed before any MVC-004 confirmatory scoring)  
**Locked design preserved:** 1h `z^ρ` primary; EWMA λ=0.94; MVC-002 / MVC-003 **C** frozen; nested B2 / C / V / V0 / S; V vs C and V vs B2 dispositions; four separate populations; ≥1% min-effect + day-block 90% CI; negative-result policy; no direction/trading/executable-range claims; no new model family or feature search.

### 0. Claim precision

MVC-004 tests whether causal **relative base volume (F1)** adds predictive information to the 1h EWMA-standardized range distribution. It does **not** test F2, F3, or F4 as independent predictors. F2/F3 = descriptive only; **F4 = unused**. A negative F1 result ≠ “all volume information is useless.”

### A. Matched observations

**B2, C, V, V0, and S** are compared on the **same eligible forecast origins** (intersection mask). Eligibility requires: post-burn, finite `z^ρ`, finite B2 quantile prediction, and (for volume arms’ *path*) a resolved prediction via the predeclared F1/fallback rules below. Report any unavoidable availability differences **separately**; **never** compare pinball/CRPS across different samples.

### B. Zero / missing / invalid volume (F1; F4 unused)

Predeclared **before results** (no post-hoc ε):

1. Horizon `volume_t` is the sum of 1m `volume` inside completed bar *t*.  
2. If `volume_t` is missing, non-finite, or **`≤ 0`**: F1 is **invalid** at *t*.  
3. If the causal expanding median baseline `V̄_t` is not yet available (`n_prior < n_min`) or `V̄_t ≤ 0`: F1 is **invalid** at *t*.  
4. **No additive epsilon** is applied inside the log.  
5. **Forecast path when F1 invalid:**  
   - **V:** fall back to frozen **C** prediction at that origin (then C’s own fallbacks if needed).  
   - **V0:** fall back to **B2** at that origin.  
   - Origin **remains** in the matched comparison sample if B2/C predictions exist — invalid F1 does **not** drop the origin from B2/C/S.  
6. Missing/invalid **F3** (or unused F4) **never** removes an otherwise valid F1 (or B2/C) forecast origin.  
7. Report, per population×horizon: counts of zero volume, missing/non-finite volume, invalid F1 (incl. thin baseline), and F3-missing among matched origins.

### C. Pin candidate C (exact artifacts)

| Item | Pin |
| --- | --- |
| MVC-003 PR | https://github.com/nikhilmore54/chronosentiment/pull/32 (unmerged) |
| Results commit (script + `mvc003_report.json`) | `f4e3ab49a2e5a03bc660d8e41bfe23d764cf7f42` |
| PR #32 head (docs addendum; **same C script blob**) | `82241e0805f38569b7686a2f113233e39498ac45` |
| C implementation file | `scripts/mvc003_conditional_behaviour.py` |
| Git blob SHA of C script (byte-identical at both commits) | `bf05a70461a58f0dbafd01c455ef6fefcda58171` |
| Frozen C result artifact | `research/mvc003/results/mvc003_report.json` @ `f4e3ab49…` (blob `b50f4c436b7b140c17b8d8c1af5971c518afbee7`) |

**How MVC-004 imports C:** copy `scripts/mvc003_conditional_behaviour.py` **byte-identical** from pin `82241e080…` / blob `bf05a704…` into this branch (PR #33 is based on `governance-hardening`, which lacks the file). Do **not** recreate or modify C’s quantile/fallback logic. MVC-004 calls the same cell construction (state × contraction tercile → B2/state fallbacks) for arm **C**.

**Reproduction gate (before evaluating V):** re-run frozen C on the same data windows and assert `pinball_skill_C_vs_B2` (and related headline skills for `z_range` at 15m/1h per population) match the pinned `mvc003_report.json` **byte-identically** for the compared JSON fields (or document a hard STOP if mismatch). Only after the gate passes may V / V0 skills be interpreted.

### D. F1 definition (global expanding median)

F1 uses an **expanding all-prior-observation median** of horizon base volume — a **global** historical baseline. It is **not** a UTC-hour or time-of-day-adjusted volume surprise. Findings/reports must state this explicitly and must not describe F1 as time-of-day-adjusted.

### E. Source evidence — MVC-002 volume not enabled in frozen logits

MVC-002 artifacts **untouched**. Evidence that base volume / trade count were **not** in headline transition logits:

| Evidence | Path / SHA |
| --- | --- |
| Predeclaration (optional secondary only; headline = features 1–4) | `research/mvc002/MVC002_PREDECLARATION_2026-12-05.md` §4 item 5 |
| Frozen implementation feature matrix (no `volume` / `n_trades`) | `scripts/mvc002_vol_state_transitions.py` ≈ lines 518–532: `X = [1, ewma_ratio, state_q, state_a, dlog, sin(hour), cos(hour)]` |
| Introducing commit on `governance-hardening` | `c6157b0b1bbb2f01c7c7b9f05268447611ce2236` (`research(mvc002): volatility state and transition forecast validation`) |

`aggregate_horizon` may carry `volume` / `n_trades` columns; they are **not** fed into the logit `X` in the frozen run.
