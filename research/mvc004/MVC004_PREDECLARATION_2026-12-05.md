# MVC-004 — Causal Candle Volume vs 1h Standardized Range (Predeclaration)

**As of:** 2026-12-05 Asia/Calcutta  
**Rules:** `.cursor/rules/chronosentiment-core.mdc`  
**Status:** LOCKED BEFORE RESULTS — **STOP after this document**. No scoring, no confirmatory fitting, no results commit until Anuj approves.  
**Depends on (reproduce, do not retune):** Phase B EWMA λ=**0.94**; MVC-002 quiet/normal/active + contraction-risk logits; MVC-003 candidate **C** (state × contraction-tercile empirical quantiles) **unchanged**.  
**Immutable:** Freeze v1.0.0, labeler, CDR/PIP-001, MVC-001/002/003 result artifacts — **not modified**.

## Research question

Does **causal candle volume information** improve forecasts of the **1h EWMA-standardized realized range** beyond (i) global EWMA-shape alone (**B2**) and (ii) the frozen MVC-003 state×contraction candidate (**C**)?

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

## 5. Causal volume feature set (small; fixed; confirmatory)

All computed on the horizon bar at *t* (or trailing completed bars ≤ *t*):

| ID | Feature | Definition |
| --- | --- | --- |
| **F1** | Relative base volume | `log(volume_t / V̄_t)` where `V̄_t` = causal expanding median of prior `volume` (min_obs as `n_min`) |
| **F2** | Relative trade count | `log((1+n_trades_t) / N̄_t)` with `N̄_t` = causal expanding median of prior `(1+n_trades)` |
| **F3** | Taker-buy ratio | `taker_buy_base_t / volume_t` if `volume_t > 0`; else unscored for volume arms requiring F3 |
| **F4** | Volume change | `log(volume_t / volume_{t-1})` when both > 0 |

**Volume-regime label (primary split for V):** causal expanding **terciles** of **F1** (low/mid/high), thresholds = prior-only P33/P67 (same protocol as MVC-003 contraction terciles).

**Exploratory-only (EXPL cache):** quote analogues of F1/F3 using `quote_volume` / `taker_buy_quote` — design probes; **excluded** from confirmatory V / V0 / decision rules.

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
| **V** | **C + volume:** within current C cell (state × contraction tercile), further split by **F1 volume-regime tercile** when the 3-way cell `n≥n_min`; else fall back to **C**; else to **B2** |
| **V0** | **B2 + volume only:** expanding quantiles within F1 volume-regime tercile; fall back to B2 if thin — isolates volume vs state |
| **S** | **State-only** ablation (quiet/normal/active; no contraction; no volume); fall back to B2 — cheap nested arm, **supporting attribution only** (not a disposition driver) |

Report **fallback counts** for C, V, V0, S (full split vs each fallback) per population×horizon.

---

## 7. Metrics (primary → supporting)

**Primary:** mean pinball of each model on `z^ρ` at Q; skills:

- `skill(V vs C) = 1 − pinball_V / pinball_C`  
- `skill(V vs B2) = 1 − pinball_V / pinball_B2`  
- Also report `skill(C vs B2)`, `skill(V0 vs B2)`, `skill(V vs V0)`, `skill(S vs B2)` as attribution.

Also **CRPS** proxy (dense grid 0.05…0.95).

**Supporting:** coverage [Q05,Q95]/[Q25,Q75]; tail Brier for causal P95 exceedance of `z^ρ`; F1/F2/F3 descriptive by state (no threshold search).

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
- MVC-002 **headline logits**: no base/quote/taker/trade-count inputs (optional `log(volume)` / `log(1+n_trades)` were predeclared secondary and **not enabled**).  
- MVC-003 candidate **C**: **no** volume conditioning.  
MVC-004 is the first confirmatory test of causal candle volume for standardized **range shape**.

---

## 11. Deliverables (gated)

1. **This predeclaration** → `research/mvc004/MVC004_PREDECLARATION_2026-12-05.md`  
2. Store copy → Project store `docs/CHRONOSENTIMENT_MVC004_PREDECLARATION_2026-12-05.md`  
3. **STOP** — await Anuj approval before any script results / confirmatory run.  
4. After approval only: implementation script + results under `research/mvc004/results/` + findings, separate commits with predeclaration strictly first.

---

## 12. Approval gate

**No results until Anuj approves this predeclaration.** Any change to features, nests, min-effect, or decision rules after approval requires an explicit amendment committed before re-running.
