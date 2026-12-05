# Minimal Volatility-Intelligence Output

**As of:** 2026-12-05 Asia/Calcutta  
**Rules:** `.cursor/rules/chronosentiment-core.mdc`  
**Design (locked before results):** repo `research/vol_intelligence/VOL_INTELLIGENCE_MINIMAL_OUTPUT_DESIGN_2026-12-05.md`  
**Status:** descriptive / research-only packaging of **validated** MVC-001 Phase B + MVC-002 layers.  
**Not** a trading system, production API, directional forecast, or new modelling programme.

---

## What it is

A compact **per-origin 15m** research table with three frozen parts:

| Part | Contents | Source |
| --- | --- | --- |
| 1. Expected magnitude | EWMA λ=0.94 next-bar **rvol** + **range_bps** (causal median range/rvol map) and causal residual PIs (50% / 90%) | Phase B |
| 2. Transition risk | `p(expansion/contraction/shock)` from logit + state/hour/base baselines; current **state**; run length + expanding leave-hazard | MVC-002 |
| 3. Forecast reliability | Flags only: near-transition ±2, rvol≥trailing P99, weekend, hour block, EWMA calib-error top causal quintile | MVC-002 failure contexts |

No new thresholds, features, GARCH/ML, direction, opportunity engine, or trade triggers.

---

## Schema (compact)

See `research/vol_intelligence/results/schema.json`. Key columns:

- Magnitude: `ewma094_rvol_forecast`, `ewma094_rvol_pi{50,90}_{lo,hi}`, `ewma094_range_bps_forecast`, `ewma094_range_pi{50,90}_{lo,hi}`
- Transition: `state`, `state_run_length_bars`, `state_leave_hazard_expanding`, `p_{expansion,contraction,shock}_{logit,state_cond,hour_cond,base}`
- Reliability: `flag_near_state_transition`, `flag_rvol_ge_trailing_p99`, `flag_weekend`, `hour_block_utc`, `flag_ewma_calib_error_top_quintile`

---

## Consistency check (replay)

Emitter aggregates were compared to published result files (not re-tuned):

| Population | Phase B rvol/range metrics | MVC-002 event logit/baselines + hazards | Result |
| --- | --- | --- | --- |
| EXPLORATORY | match (n, QLIKE/Spearman/PI covers) | match (n, AUC, Brier, skills, leave-hazards) | **OK** |
| CONFIRMATORY-FORWARD | match | match | **OK** |
| CONFIRMATORY-BACKWARD | match | match | **OK** |

`research/vol_intelligence/results/consistency_report.json` → **`all_ok: true`** (49 checks × 3 windows, 0 mismatches).

---

## Artifacts

| Item | Path |
| --- | --- |
| Design | `research/vol_intelligence/VOL_INTELLIGENCE_MINIMAL_OUTPUT_DESIGN_2026-12-05.md` |
| Script | `scripts/vol_intelligence_minimal_output.py` |
| Schema / consistency / samples | `research/vol_intelligence/results/` |
| Full per-origin tables | `vol_intel_{population}.parquet` (local/replay; samples committed as CSV) |

---

## Limits

Candle OHLC only. Research packaging of PARTIAL MVC-002 + accepted Phase B magnitude — useful as **risk context**, not as an alert or order signal.
