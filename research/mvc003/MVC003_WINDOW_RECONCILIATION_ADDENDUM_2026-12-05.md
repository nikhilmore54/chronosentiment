# MVC-003 — Window reconciliation addendum (additional replication)

**As of:** 2026-12-05 Asia/Calcutta  
**Rules:** `.cursor/rules/chronosentiment-core.mdc`  
**Label:** RECONCILIATION ADDENDUM — does **not** overwrite `mvc003_report.json` / findings headline tables.  
**Trigger:** Same boundary issue raised on MVC-004 additional replication (Anuj data-integrity audit).

## Root cause

Additional-replication parquet starts **2022-09-01** for burn. Frozen scoring uses `n_scored = n_bars − burn − 1` **without** calendar-clipping origins to the declared window **2022-11-01 … 2023-10-31 UTC**. After burn, origins on **2022-10-31** are scored (15m: **95** origins; 1h: **23** origins). Published n: 15m **35127** / 366 days; 1h **8779** / 366 days — both exceed a clean 365-day calendar cut (max 35040 / 8760).

This matches MVC-002 reconciliation: `research/mvc002/replication/results/reconciliation_2026-12-05.json`.

**Other MVC-003 populations** (exploratory, confirmatory-forward, confirmatory-backward): scored origins lie **inside** their declared windows (burn only delays the first origin; no pre-window leak).

## Corrected counts (origin clip `[2022-11-01, 2023-11-01)`, descriptive)

Using the same origin-window rule as MVC-004 correction (origin open ts in `[lo,hi)`; target = next bar):

| Horizon | Published n / days | Outside | Clipped n / days |
| --- | ---: | ---: | ---: |
| 15m `z_range` | 35127 / 366 | 95 | **35032 / 365** |
| 1h `z_range` | 8779 / 366 | 23 | **8756 / 365** |

(Identical masks to MVC-004 corrected replication; shared pipeline.)

## Disposition impact

MVC-003 disposition **IMPROVES** via 1h `z_range` min-effect on **both** confirmatory-backward **and** additional replication.

On the clipped replication sample, MVC-004’s reproduction of C vs B2 1h skill is **+2.194%** (CI above 0, meets min-effect) vs published **+2.200%**. **Disposition does not change.**

No silent overwrite of pending PR #32 result artifacts; this addendum is labelling/selection reconciliation only unless Anuj authorizes a replaced results commit.
