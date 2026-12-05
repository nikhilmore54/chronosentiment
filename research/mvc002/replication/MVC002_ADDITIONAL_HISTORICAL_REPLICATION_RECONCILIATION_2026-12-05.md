# MVC-002 Additional Historical Replication — Reconciliation Note

**As of:** 2026-12-05 Asia/Calcutta  
**Rules:** `.cursor/rules/chronosentiment-core.mdc`  
**Status:** APPEND-ONLY reconciliation after Anuj ACCEPT (REPRODUCES / overall PARTIAL).  
**Existing result files:** **not edited**. Machine detail: `research/mvc002/replication/results/reconciliation_2026-12-05.json`.

---

## (a) Scored-bar count vs declared evaluation window

| Item | Value |
| --- | --- |
| Published `n_scored` (15m) | **35,127** |
| Declared eval window | 2022-11-01 … 2023-10-31 UTC |
| Calendar upper bound `365 × 96` | **35,040** |
| Δ (published − bound) | **+87** |
| Series `n` 15m bars | 40,888 |
| Burn-in | 5,760 (= 60 × 96) |
| Formula | `n_scored = n − burn − 1` (terminal origin dropped: no next-bar target) |

### Exact timestamps (UTC)

| Bound | Timestamp |
| --- | --- |
| First bar in loaded series | 2022-09-01T00:15:00Z |
| First **scored** origin | **2022-10-31T00:15:00Z** |
| Last **scored** origin | **2023-10-31T23:20:00Z** |
| Last bar in series | 2023-10-31T23:35:00Z |

### Origins outside the declared window

| Class | Count |
| --- | --- |
| Before 2022-11-01 | **95** (all on **2022-10-31**, 00:15 … 23:45 UTC) |
| After 2023-10-31 | **0** |
| **Total outside** | **95** |
| Strictly inside window | **35,032** |
| Origins whose next bar falls after 2023-10-31 | 0 |

### Precise explanation

Frozen `evaluate_population` does **not** calendar-clip to the declared eval label. With burn-in data loaded from **2022-09-01**, the 60-day burn ends at the start of **2022-10-31**, so scoring begins that day — **one calendar day before** the declared 2022-11-01 start (95 fifteen-minute origins). The published 35,127 is therefore `40888 − 5760 − 1`, not a clipped 365-day count. Relative to `365 × 96 = 35040`, the +87 gap is that extra October-31 day (+95) minus the shortfall of in-window scoreable origins vs a full 35,040 grid (−8; last origin of the series cannot be scored, and the 15m grid is offset from a perfect midnight lattice). Gaps were preserved (1 non-step gap in 2023-03); no forward-fill.

### Descriptive restriction (does **not** replace published numbers)

When logit headlines are recomputed on origins with open time **strictly inside** 2022-11-01…2023-10-31, AUC / Brier skill are **unchanged** vs the published replication figures (expansion AUC 0.653 / BSS +2.9%; contraction 0.757 / +8.4%; shock 0.834 / +1.5%). Reason: the 95 outside origins fall inside the walk-forward logit’s post-burn start-up (predictions non-finite until ~`burn+100`), so they were already absent from the published logit `n` (e.g. expansion logit `n=34835`). The discrepancy is in the **reported `n_scored` event-count denominator**, not in the logit skill tables.

---

## (b) Contraction anticipation while not yet quiet (rvol > trailing P33)

### Predeclaration check

MVC-002 predeclaration §5 lead check: among true **expansions/shocks**, fraction with score ≥ causal P80 **before** `rvol_t` ≥ trailing **P80**.  
The replication addendum freezes that method. **No** metric of the form “contraction warning while current rvol still **above** trailing **P33**” was predeclared.

→ Evidence class: **DESCRIPTIVE** (not confirmatory). Windows reported **separately**; **no pooling**.

### Definition (descriptive)

Among true contraction events, fraction where walk-forward logit ≥ causal expanding P80 of the score **and** current `rvol` is still **>** trailing causal **P33** (market not yet quiet).

| Population | n true contractions scored | frac flagged while rvol > P33 | frac flagged (any) | published P80-lead (before high rvol) |
| --- | ---: | ---: | ---: | ---: |
| EXPLORATORY | 6142 | **0.355** | 0.519 | 0.509 |
| CONFIRMATORY-FORWARD | 89 | **0.371** | 0.427 | 0.360 |
| CONFIRMATORY-BACKWARD | 2426 | **0.382** | 0.514 | 0.507 |
| ADDITIONAL HIST. (2022-11…2023-10) | 3508 | **0.381** | 0.536 | 0.534 |

On long windows, roughly **35–38%** of true contractions are flagged while realized vol is still above the quiet threshold — supportive descriptive context for “anticipation before already quiet,” but **not** a confirmatory claim under the frozen predeclaration.

---

## Closure

With (a) and (b) recorded, this additional historical replication is **closed** for Anuj’s task handling. Overall disposition remains **REPRODUCES**; programme recommendation remains **PARTIAL**.
