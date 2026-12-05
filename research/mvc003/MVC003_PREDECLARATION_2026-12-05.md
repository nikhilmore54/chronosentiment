# MVC-003 — Conditional Market Behaviour Forecasting (Predeclaration)

**As of:** 2026-12-05 Asia/Calcutta  
**Rules:** `.cursor/rules/chronosentiment-core.mdc`  
**Status:** LOCKED BEFORE RESULTS  
**Frozen inputs:** MVC-001 Phase B EWMA λ=**0.94**; MVC-002 quiet/normal/active (30d P33/P67), expansion/contraction/shock defs and transition-risk probabilities.  
**Immutable:** Phase A/B, MVC-002 predeclarations/results, Freeze v1.0.0, CDR/PIP-001 — **not modified**.

## Research question

Does knowing the **current volatility state** and **transition risk** improve forecasts of subsequent market **behaviour** beyond what causal **EWMA volatility forecasting** already tells us?

Focus: distribution **shape** (location, asymmetry, quantiles, tails) of **EWMA-standardized** forward outcomes — not a new magnitude model, not UP/DOWN classification, not profitability.

---

## 1. Windows (separate; no pooling)

| Label | Window (UTC) | Role |
| --- | --- | --- |
| **EXPLORATORY** | 2024-11-01 … 2026-10-31 | Design / sanity only; no confirmatory claims |
| **CONFIRMATORY-FORWARD** | 2026-11-01 … 2026-12-04 | Holdout (thin) |
| **CONFIRMATORY-BACKWARD** | 2023-11-01 … 2024-10-31 | Primary long confirmatory |
| **ADDITIONAL REPLICATION** | 2022-11-01 … 2023-10-31 (burn data from 2022-09) | Independent replication |

Every metric labelled by population. **Never pool.**

## 2. Horizons

- **Primary:** non-overlapping **15m** bars  
- **Secondary:** non-overlapping **1h** bars  
Burn-in: **60 days** of bars (same as MVC-001/002). Gaps preserved; no forward-fill.

## 3. Outcomes (next bar after origin *t*)

All causal: predicted at end of bar *t* for bar *t+1*.

| Outcome | Definition |
| --- | --- |
| Forward return | `r_{t+1} = log(close_{t+1}/open_{t+1})` (bar open→close) |
| Realized range | `rng_{t+1} = (high−low)/open` in bps (`range_bps`) |
| Signed asymmetry | `a_{t+1} = r_{t+1}` (same as return; scored for signed quantiles / P(r>0)) |
| Upside / downside legs | `r^+ = max(r,0)`, `r^- = max(−r,0)` |

## 4. EWMA scale (frozen Phase B)

At *t*, using λ=0.94 on 1m squared log returns mapped to the horizon:

- `σ̂_t` = EWMA rvol forecast for next bar (√(EWMA_var × bars)) — Phase B construct  
- `ρ̂_t` = EWMA-mapped range forecast (σ̂ × causal expanding median of `range_bps / rvol`) — Phase B construct  

**Standardized outcomes** (key test objects):

- `z^r_{t+1} = r_{t+1} / σ̂_t`  
- `z^ρ_{t+1} = rng_{t+1} / ρ̂_t`  
- `z^+`, `z^-` analogously with σ̂  

If scale ≤ 0 or non-finite → outcome unscored.

## 5. Conditioning context (frozen MVC-002)

Available at *t* only:

1. **State** ∈ {quiet, normal, active} — trailing 30d P33/P67 on same-horizon rvol (MVC-002)  
2. **Transition risk** — walk-forward logit probabilities of expansion / contraction / shock (MVC-002 predictors/protocol). For conditioning, use **terciles** of the causal expanding distribution of each probability (P33/P67 of prior scores only), labelled low/mid/high.  
3. **Near-transition flag** — state change within ±2 bars (MVC-002 reliability context; descriptive slice, not a new threshold search)

No retune of MVC-002 thresholds or logits.

## 6. Forecast models (empirical quantiles only)

Declared quantiles for pinball / intervals: **Q = {0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95}**.  
Tail event for Brier: exceedance of causal expanding **P95** of the **standardized** outcome (prior-only).

| Model | Predictive distribution of `z` (or raw where noted) |
| --- | --- |
| **B1 Unconditional** | Expanding empirical quantiles of the outcome (raw for magnitude check; of `z` for shape check) using all prior post-burn obs; Laplace: add **ε=1** pseudo-count at the expanding median (fixed) |
| **B2 EWMA-shape** | Expanding empirical quantiles of **standardized** `z` globally (no state) — captures residual shape after EWMA scale; same ε |
| **C State+transition** | Expanding empirical quantiles of `z` **within** current state, further split by contraction-risk tercile (primary split) when cell `n≥n_min`; else fall back to state-only; else to B2. Fixed **`n_min = 50`** (15m) / **30** (1h). ε as above |

No GARCH/HAR/ML; no parametric location-scale beyond this empirical conditioning. Vol-intel emitter may supply frozen features for convenience; scores must match MVC-002 constructs.

## 7. Metrics (primary → supporting)

**Primary (shape beyond EWMA):** mean **pinball loss** of model C vs B2 on `z^r` and `z^ρ` at the declared Q grid (equal weight across Q). Skill = `1 − pinball_C / pinball_B2`. Also report **CRPS** proxy = average pinball over a dense grid `{0.05,0.1,…,0.95}` on `z`.

**Supporting:**

- Interval coverage of predictive [Q05,Q95] and [Q25,Q75] on `z` (calibration)  
- Quantile calibration: fraction of outcomes ≤ predicted Qτ vs τ  
- Tail Brier / Brier skill for `1{z^r ≥ causal P95 of z^r}` and same for `|z^r|` / `z^ρ`  
- Location: mean of `z^r` by state (descriptive)  
- Asymmetry: pinball on `z^+` / `z^-` and P(r>0) Brier by state  
- Raw (unstandardized) pinball for B1 vs EWMA-scaled plug-in (sanity that EWMA magnitude matters) — **not** the primary claim  

**Slices:** overall; by state; by contraction-risk tercile; near-transition vs not. Report cell counts.

## 8. Dependence & uncertainty

- Score **non-overlapping** horizon bars only (primary table)  
- **Day-block bootstrap** (block = 1 calendar day of scored bars), B=500, for 90% CI on pinball skill vs B2  
- Report **n** scored and unique days (effective sample proxy)  
- Secondary check: thin to every k-th bar (k=4 for 15m) — skill sign must agree for “consistent” claims  

## 9. Decision rules (locked)

Apply **separately** to each confirmatory / replication population and each primary horizon. Exploratory never drives disposition.

**Minimum effect size:** pinball skill of C vs B2 on `z^r` **> +1.0%** (i.e. > 0.01) **and** day-block 90% CI entirely above 0, on the **primary** 15m table for that population.

| Disposition | Rule |
| --- | --- |
| **IMPROVES** | Min-effect skill vs B2 holds on **both** confirmatory-backward **and** additional replication at 15m for `z^r` **or** `z^ρ` (at least one outcome family), with the other not significantly worse (skill CI not entirely below 0). Forward may be thin/inconclusive without vetoing. |
| **NO IMPROVEMENT** | On both long confirmatory windows, skill vs B2 ≤ 0 or CI includes non-positive with point skill < +1%, for **both** `z^r` and `z^ρ`. |
| **INCONCLUSIVE** | Mixed signs across the two long windows, or only one long window meets min-effect, or cells too thin (scored days < 60) on a required window. |

Replication status: note whether additional replication **agrees** with confirmatory-backward.

Secondary 1h: reported; does not alone flip 15m disposition unless 15m is inconclusive and 1h is decisive on both long windows under the same min-effect rule.

## 10. Hard exclusions

No UP/DOWN objective; no trading signals / opportunity / order logic / PnL; no new model families; no Freeze/labeler/CDR edits; negative result is valid.

## 11. Deliverables

This predeclaration → `scripts/mvc003_conditional_behaviour.py` → `research/mvc003/results/*` → store report `docs/CHRONOSENTIMENT_MVC003_CONDITIONAL_MARKET_BEHAVIOUR_2026-12-05.md` → PR off `governance-hardening`.
