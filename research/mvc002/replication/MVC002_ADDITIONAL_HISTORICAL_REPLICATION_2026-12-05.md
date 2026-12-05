# MVC-002 — Additional Historical Replication (2022-11 … 2023-10)

**As of:** 2026-12-05 Asia/Calcutta  
**Rules:** `.cursor/rules/chronosentiment-core.mdc`  
**Addendum (locked before results):** store `docs/CHRONOSENTIMENT_MVC002_ADDITIONAL_HISTORICAL_REPLICATION_ADDENDUM_2026-12-05.md` · repo `research/mvc002/replication/MVC002_ADDITIONAL_HISTORICAL_REPLICATION_ADDENDUM_2026-12-05.md`  
**Method:** frozen MVC-002 (unchanged). Phase A / Phase B / existing MVC-002 artifacts **not modified**.  
**Scope:** independent-period robustness of state/transition findings — not direction, not profitability, not a new modelling programme.

---

## Window

| Item | Choice |
| --- | --- |
| Label | **ADDITIONAL HISTORICAL REPLICATION** |
| Evaluation | **2022-11-01 … 2023-10-31 UTC** |
| Burn-in data | **2022-09-01 onward** (60-day burn inside frozen `evaluate_population`) |
| Primary horizon | **15m** (non-overlapping) |

Reported **separately** from EXPLORATORY / CONFIRMATORY-FORWARD / CONFIRMATORY-BACKWARD. No pooling, no threshold retune, no new predictors.

---

## Archive integrity (before analysis)

Binance Vision BTCUSDT spot monthly **1m** zips + sha256 `.CHECKSUM` for 2022-09 … 2023-10.

| Check | Result |
| --- | --- |
| HTTP / presence | All 14 months retrieved |
| sha256 | All match `.CHECKSUM` |
| Timestamp unit | **milliseconds** throughout (as expected for this period) |
| Rows | 613,360 after dedupe |
| Non-step gaps | **1** (2023-03) — preserved, **no forward-fill** |
| Duplicates | 0 |
| OHLC sanity | Pass all months |

---

## Event counts (honest, 15m, post-burn)

| Population | Expansion | Contraction | Shock | Bars scored |
| --- | ---: | ---: | ---: | ---: |
| EXPLORATORY | 5430 | 6182 | 788 | 64318 |
| CONFIRMATORY-FORWARD | 222 | 116 | 63 | 2936 |
| CONFIRMATORY-BACKWARD | 2413 | 2452 | 352 | 29374 |
| **ADDITIONAL HISTORICAL (2022-11…2023-10)** | **3337** | **3539** | **448** | **35127** |

Replication event base rates ≈ expansion 9.5%, contraction 10.1%, shock 1.3% — comparable to exploratory/backward (not the thin forward month).

---

## Compact comparison (15m walk-forward logit)

| Metric | EXPLORATORY | CONF-FORWARD | CONF-BACKWARD | **ADD. HIST. REPL.** |
| --- | ---: | ---: | ---: | ---: |
| Expansion AUC | 0.670 | 0.604 | 0.662 | **0.653** |
| Expansion Brier skill vs base | +3.1% | −3.6% | +2.9% | **+2.9%** |
| Expansion lead (anticip. before high rvol) | 0.420 | 0.236 | 0.338 | **0.330** |
| Contraction AUC | 0.744 | 0.573 | 0.751 | **0.757** |
| Contraction Brier skill vs base | +7.6% | −2.5% | +7.3% | **+8.4%** |
| Contraction lead (anticip. before high rvol) | 0.509 | 0.360 | 0.507 | **0.534** |
| Shock AUC | 0.841 | 0.740 | 0.865 | **0.834** |
| Shock Brier skill vs base | +3.7% | +1.0% | +3.3% | **+1.5%** |
| Shock anticip. before high rvol | 0.043 | 0.070 | 0.027 | **0.036** |
| Shock flagged but already high | 0.681 | 0.512 | 0.666 | **0.609** |
| Quiet mean dwell (bars) / leave hazard | 3.23 / 0.310 | 1.99 / 0.503 | 3.21 / 0.312 | **3.45 / 0.290** |
| Normal mean dwell / leave hazard | 1.96 / 0.511 | 2.08 / 0.480 | 1.95 / 0.512 | **1.97 / 0.508** |
| Active mean dwell / leave hazard | 3.26 / 0.307 | 3.71 / 0.268 | 3.38 / 0.296 | **3.45 / 0.290** |
| EWMA fail overall | 0.230 | 0.213 | 0.205 | **0.222** |
| EWMA fail near transition ±2 | 0.246 | 0.233 | 0.219 | **0.236** |
| EWMA fail not near transition | 0.181 | 0.195 | 0.160 | **0.181** |
| EWMA fail at rvol≥P99 | 0.390 | 0.460 | 0.437 | **0.494** |
| EWMA fail weekend / weekday | 0.277 / 0.212 | 0.289 / 0.186 | 0.229 / 0.196 | **0.256 / 0.209** |

Existing columns are read-only from `research/mvc002/results/mvc002_report.json`. Replication column from `research/mvc002/replication/results/`.

---

## Dispositions (six MVC-002 research questions)

| # | Question | Disposition | One-line basis |
| --- | --- | --- | --- |
| 1 | Expansion forecast skill | **REPRODUCE** | AUC 0.653 / BSS +2.9% aligns with exploratory+backward (~0.66–0.67 / ~+3%); modest skill, not contradicted. |
| 2 | Contraction forecast skill + anticipation before already-quiet/high | **REPRODUCE** | Best class again: AUC 0.757 / BSS +8.4%; **53.4%** true contractions flagged before high rvol (vs ~51% prior long windows). |
| 3 | State persistence / transitions | **REPRODUCE** | Quiet & active dwell ~3.45 bars, leave hazard ~0.29; normal transit (~1.97 / ~0.51); same qualitative step matrix. |
| 4 | Pre-RV transition forecasting | **REPRODUCE** | Same PARTIAL pattern: contraction lead strong; expansion lead moderate (~0.33, matches backward); shocks not early. |
| 5 | Shock early-warning vs already-high detection | **REPRODUCE** | High rank AUC 0.834 but anticipation only **3.6%**; **60.9%** of flagged shocks already high-rvol — detection, not warning. |
| 6 | EWMA unreliability near transitions/shocks | **REPRODUCE** | Near-transition fail 0.236 vs off 0.181; P99 fail **0.494**; weekend > weekday — same conditional failure map. |

CONFIRMATORY-FORWARD remains the thin/unstable outlier; this additional year does **not** rescue forward logit, nor does it overturn the long-window pattern.

---

## Focused notes (requested attention)

1. **Expansion / contraction skill** — Both reproduce on this independent year; contraction remains clearly stronger (BSS ~8% vs ~3%).  
2. **Contraction before the market is already quiet** — Lead fraction **0.534** with almost no “already high” contamination (0.003) — strongest early signal, reproduced.  
3. **Shocks** — Still not early-warning: ranking works; anticipation fails.  
4. **Persistence** — Quiet/active stickiness and normal as transit state hold in 2022–23.  
5. **EWMA around transitions/shocks** — Failure elevated near transitions and especially at P99 (nearly half of P99 bars); product implication unchanged: flag “EWMA unreliable here.”

---

## Overall robustness conclusion

Across an independent twelve-month evaluation window (2022-11…2023-10) with verified ms archives and frozen MVC-002 thresholds/predictors/scoring, the **long-window MVC-002 story reproduces in full**: modest expansion skill, stronger contraction skill with genuine pre-high-rvol anticipation, quiet/active persistence with normal as a transit state, shock **ranking without early warning**, and EWMA magnitude forecasts that degrade near transitions and after extreme realized vol. Nothing in this replication justifies retuning, pooling periods, or promoting state probabilities to a trade trigger; it **reinforces the original PARTIAL recommendation** and separates ChronoSentiment’s useful risk-context layer from directional or opportunity claims. Forward confirmation remains sample-limited and should not be over-weighted against three independent annual-scale windows that agree.

---

## Artifacts

| Item | Path |
| --- | --- |
| Addendum | `research/mvc002/replication/MVC002_ADDITIONAL_HISTORICAL_REPLICATION_ADDENDUM_2026-12-05.md` |
| Runner | `scripts/mvc002_additional_historical_replication.py` |
| Verification / scores | `research/mvc002/replication/results/` |
| Existing MVC-002 (untouched) | `research/mvc002/results/mvc002_report.json` |

---

## Addendum — reconciliations (post-ACCEPT)

**Labelled link only** (existing result numbers above are **not** replaced):

→ `research/mvc002/replication/MVC002_ADDITIONAL_HISTORICAL_REPLICATION_RECONCILIATION_2026-12-05.md`  
→ machine JSON: `research/mvc002/replication/results/reconciliation_2026-12-05.json`

Covers (a) 35,127 vs 35,040 scored-bar window (first scored **2022-10-31T00:15Z**, 95 origins outside declared window) and (b) DESCRIPTIVE contraction lead while rvol > trailing P33 (~0.35–0.38 per window, not pooled).
