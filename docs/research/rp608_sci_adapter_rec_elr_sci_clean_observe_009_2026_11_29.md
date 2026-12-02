# ELR-SCI-CLEAN-OBSERVE-009 — CLEAN-only provenance + shared +5 closes

**As of:** 2026-11-29 ~22:45 Asia/Calcutta (post-Mac recovery)  
**Verdict:** `DO_NOT_ADVANCE` · twins frozen · D5.1 blocked  
**Rules:** `.cursor/rules/chronosentiment-core.mdc` §3b/§3c · PATH≠DI · no remine/ML-1D/pooling/Coralys/Gate5  
**Net labeling:** reported journal net only (D5.1 blocked — no remine of friction contract)

## Anuj snapshot fields

| Field | Value |
| --- | --- |
| Stacked SCI | **1/127** · reported net **−$297.85** |
| SCI_CLEAN | **0/88** · reported net **−$171.55** |
| Δ 15:30→22:45 | **+5 closes / −$10.23** each twin (identical) |
| CLEAN-only closed | **7/7** · Σ reported net **−$15.87** · opens **0** |
| PATH closed overlap | **81/88** |
| DI | soak header **unverified** as economic treatment; journal DI_SKEW counts **184 stacked / 0 CLEAN** |
| Next (pre-audit) | provenance audit ← **completed in this ELR** |
| Next (post-audit) | taxonomy OPEN_PLAN vs DI differentials · continue soak · no DNA change |
| Decision | **hold** both DNA |

## Shared +5 closes (15:30→22:45) — same five events?

**Yes.** Append-only outcomes slices `SCI[123:]` and `CLEAN[83:]` are identical plan_ids and identical reported nets (Σ **−$10.23** each):

| plan_id | exit | reported net |
| --- | --- | --- |
| `PLAN-321630-SHORT-1795946438086` | GATE2X_MFE_GIVEBACK_PROTECT | −0.99 |
| `PLAN-321646-SHORT-1795946719885` | TRAILING_STOP_HIT | −1.09 |
| `PLAN-321742-SHORT-1795947978623` | GATE2X_MFE_GIVEBACK_PROTECT | −1.74 |
| `PLAN-321746-SHORT-1795948098995` | GATE2X_MFE_GIVEBACK_PROTECT | −0.59 |
| `PLAN-321770-SHORT-1795948398271` | STOP_LOSS_HIT | −5.82 |

These are PATH-shared closes (present on both twins). They do **not** explain CLEAN-only economics.

## CLEAN-only eligibility-provenance (n=7)

Journals lack `recommendation_id` / primary-rec fields. Proxy: plan_id stem + `timestamp_utc` / `timestamp_ms` / `direction` / entry geometry. CLEAN `trade_pattern_match.gate_enabled=False` on all seven (pattern gate off; creates not blocked by TPM).

### Key test

> Stacked rejected for DI/regime while CLEAN common gates OK?

**Partially.** True for **2/7** (explicit same-`plan_id` `SUPPRESSED_GATE2E_DI_SKEW`). Remaining **5/7** are CLEAN-only because stacked stamped `SUPPRESSED_OPEN_PLAN` (occupied by a stacked-only open plan) at the decision instant — **not** a DI/regime reject of that candidate.

| # | plan_id | side | decision (UTC) | CLEAN eligibility | stacked absence | DI/PATH/regime | exit | W/L | gross | friction | reported net |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | `PLAN-320133-LONG-1795900793059` | LONG | 2026-11-28T21:19:53Z | PLAN_CREATED; TPM off / ABSTAIN_INSUFFICIENT; b_persist oneshot | same plan_id `SUPPRESSED_GATE2E_DI_SKEW` | DI **ADVERSE_TO_DI_SKEW_BEARISH** (di_skew 10.25, TRANSITIONING); PATH N/A (never opened stacked) | MAX_HORIZON_60M_EXPIRED | L | +0.38 | 1.2002 | **−2.02** |
| 2 | `PLAN-320303-SHORT-1795904401283` | SHORT | 2026-11-28T22:20:01Z | PLAN_CREATED; TPM off | `SUPPRESSED_OPEN_PLAN` on stacked `PLAN-320273` (±5s) | No same-plan DI stamp; stacked busy | MAX_HORIZON_60M_EXPIRED | L | −1.30 | 1.2008 | **−3.70** |
| 3 | `PLAN-320370-LONG-1795908085198` | LONG | 2026-11-28T23:21:25Z | PLAN_CREATED; TPM off | `SUPPRESSED_OPEN_PLAN` on stacked `PLAN-320314` SHORT | No same-plan DI stamp; stacked busy (opp. side open) | STOP_LOSS_HIT | L | −2.22 | 1.1987 | **−4.62** |
| 4 | `PLAN-320447-LONG-1795911312205` | LONG | 2026-11-29T00:15:12Z | PLAN_CREATED; TPM off | `SUPPRESSED_OPEN_PLAN` on stacked `PLAN-320438` LONG | No same-plan DI stamp; stacked busy | GATE2X_MFE_GIVEBACK_PROTECT | L | −0.13 | 1.1999 | **−1.33** |
| 5 | `PLAN-320453-SHORT-1795911518198` | SHORT | 2026-11-29T00:18:39Z | PLAN_CREATED; TPM off | `SUPPRESSED_OPEN_PLAN` on stacked `PLAN-320438` LONG | No same-plan DI stamp; stacked busy (opp. side suppress) | GATE2X_MFE_GIVEBACK_PROTECT | L | +1.03 | 1.1994 | **−0.17** |
| 6 | `PLAN-321175-SHORT-1795937215221` | SHORT | 2026-11-29T07:26:55Z | PLAN_CREATED; TPM off | same plan_id `SUPPRESSED_GATE2E_DI_SKEW` | DI **ADVERSE_TO_DI_SKEW_BULLISH** (di_skew 11.88, SIDEWAYS) | GATE2X_MFE_GIVEBACK_PROTECT | L | +1.20 | 1.1993 | **−0.00** |
| 7 | `PLAN-321208-LONG-1795938548765` | LONG | 2026-11-29T07:49:08Z | PLAN_CREATED; TPM off / ABSTAIN_NEGATIVE_EXPECTANCY BACKOFF | `SUPPRESSED_OPEN_PLAN` on stacked `PLAN-321205` LONG | No same-plan DI stamp; stacked busy | STOP_LOSS_HIT | L | −1.64 | 1.1990 | **−4.03** |

Σ CLEAN-only reported net ≈ **−15.87**. All seven closed losses (incl. −0.00 giveback).

### OPEN_PLAN blocker note

Each OPEN_PLAN blocker plan (`320273`, `320314`, `320438`, `321205`) was **created on stacked SCI and not on CLEAN**. So CLEAN capacity was free while stacked was occupied — concurrency divergence upstream of DI, not DI treatment of the CLEAN-only candidate (except rows 1 and 6).

## Learning

1. First true DI-differential CLEAN-only exposures exist (**2/7**), both losses on reported journal net.
2. Majority CLEAN-only (**5/7**) is **open-slot / concurrency** (`SUPPRESSED_OPEN_PLAN`), not DI/regime reject — do not pool these into a “DI bypass worked” claim.
3. Shared +5 pulse (−$10.23) is identical PATH overlap — no twin divergence there.
4. D5.1 remains blocker; nets stay labeled **reported journal net**.

## ELR table

| Field | Value |
| --- | --- |
| Experiment ID | `ELR-SCI-CLEAN-OBSERVE-009` |
| Book | BTC (never pooled) |
| Result | **DIAGNOSTIC** — CLEAN-only taxonomy split DI vs OPEN_PLAN |
| Treatment differentiation | DI exposure **2/7**; OPEN_PLAN **5/7** |
| Learning | CLEAN-only ≠ DI-only; must split classes before any DNA claim |
| Next | Continue soak; keep DI vs OPEN_PLAN ledgers separate; no retune |
| Decision | **hold** |

## Paths

- Store: `/cursor/stores/bc-5dbda5ed-2596-4da2-815e-4b14076cfa09/docs/sci-adapter-rec-elr-sci-clean-observe-009-2026-11-29.md`
- Repo (PR #9): `docs/research/rp608_sci_adapter_rec_elr_sci_clean_observe_009_2026_11_29.md`
- Related soak: `docs/sci-adapter-rec-soak-check-2026-11-29-2245.md` (store)

*End — ELR-009 · ~22:51 Asia/Calcutta 2026-11-29.*
