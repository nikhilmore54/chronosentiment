# ELR-SCI-CLEAN-OBSERVE-011 — Six-event PATH ledger + CLEAN-only DI reconfirm

**As of:** 2026-11-30 ~08:13 Asia/Calcutta  
**Verdict:** `DO_NOT_ADVANCE` · twins frozen · ops **HOLD**  
**Rules:** `.cursor/rules/chronosentiment-core.mdc` §3b/§3c · PATH≠DI · no remine/ML-1D/pooling/Coralys/Gate5  
**Net labeling:** reported journal net only (D5.1 blocked)

## Anuj disposition fields (~08:00 soak baseline)

| Field | Value |
| --- | --- |
| Stacked SCI | **3/143** · reported net **−$343.38** |
| SCI_CLEAN | **2/104** · reported net **−$217.08** |
| Δ 06:00→07:30 | **+1W / +5L** · Σ **−$13.68** each twin (identical PATH pulse) |
| CLEAN-only | **7/7** closed · Σ **≈ −$15.87** · opens **0** |
| PATH closed overlap | **99/106** (= **99** shared + **7** CLEAN-only unique) |
| DI_SKEW counters | stacked **184** · CLEAN **0** (lifetime suppress stamps ≠ CLEAN-only DI class) |
| DI economic milestone | **unmet** (2 DI-differential CLEAN-only exposures confirmed; both losses) |
| Decision | **HOLD** both DNA · no twin unfreeze · no Coralys/Gate5 |

## 1) Six-event PATH-shared ledger (06:00 → 07:30)

Append-only slices `SCI[140:146]` and `CLEAN[100:106]` — **same six plan IDs**, identical G/F/N/MFE. Soak increments reconcile:

| window | Δ reported net | plans |
| --- | --- | --- |
| 06:00→06:30 | **+$0.62** | 1 win |
| 06:30→07:00 | **−$2.96** | 2 losses |
| 07:00→07:30 | **−$11.34** | 3 losses |
| **Σ** | **−$13.68** | **1W + 5L** |

| # | plan_id | side | exit | gross | friction | reported net | peak MFE | twin match |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | `PLAN-323371-LONG-1795996055421` | LONG | MAX_HORIZON_60M_EXPIRED | +3.02 | 1.2018 | **+0.62** | 4.00 | identical |
| 2 | `PLAN-323590-LONG-1795999705774` | LONG | GATE2X_MFE_GIVEBACK_PROTECT | −0.25 | 1.1998 | **−1.45** | 5.94 | identical |
| 3 | `PLAN-323723-LONG-1796001970272` | LONG | GATE2X_MFE_GIVEBACK_PROTECT | −0.31 | 1.1998 | **−1.51** | 6.17 | identical |
| 4 ★ | `PLAN-323734-LONG-1796002099108` | LONG | STOP_LOSS_HIT | −6.86 | 1.1959 | **−9.25** | 0.17 | identical |
| 5 ★ | `PLAN-323808-LONG-1796003002434` | LONG | TRAILING_STOP_HIT | +1.24 | 1.2007 | **−1.16** | 4.14 | identical |
| 6 ★ | `PLAN-323857-SHORT-1796003561569` | SHORT | TRAILING_STOP_HIT | +1.47 | 1.1991 | **−0.93** | 4.91 | identical |
| **Σ** | | | | | | **−13.68** | | |

★ = final three (07:00→07:30, Σ **−$11.34**) — **flagged for later D5 reconciliation**. Do not invent fees. SL row `323734` shows Net deeper than Gross−friction (~−$1.20 residual; D1 Rust fixture pattern). TRAIL rows closer to G−F. All nets **reported journal net**.

These are PATH-shared. They do **not** change CLEAN-only economics.

## 2) CLEAN-only provenance reconciliation (n=7, Σ ≈ −$15.87)

Re-pulled from Pi journals ~08:13. Taxonomy **confirmed** (ELR-009 hold):

| # | plan_id | class | exit | gross | friction | reported net | stacked absence (verified) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | `PLAN-320133-LONG-1795900793059` | **DI** | MAX_HORIZON_60M_EXPIRED | +0.38 | 1.2002 | **−2.02** | same `plan_id` `SUPPRESSED_GATE2E_DI_SKEW` · `ADVERSE_TO_DI_SKEW_BEARISH` (di_skew 10.25, TRANSITIONING) · **not** OPEN_PLAN |
| 2 | `PLAN-320303-SHORT-1795904401283` | OPEN_PLAN | MAX_HORIZON_60M_EXPIRED | −1.30 | 1.2008 | **−3.70** | `SUPPRESSED_OPEN_PLAN` on stacked `PLAN-320273` (Δt=0 ms); no DI near-window |
| 3 | `PLAN-320370-LONG-1795908085198` | OPEN_PLAN | STOP_LOSS_HIT | −2.22 | 1.1987 | **−4.62** | `SUPPRESSED_OPEN_PLAN` on stacked `PLAN-320314` SHORT; no DI near-window |
| 4 | `PLAN-320447-LONG-1795911312205` | OPEN_PLAN | GATE2X_MFE_GIVEBACK_PROTECT | −0.13 | 1.1999 | **−1.33** | `SUPPRESSED_OPEN_PLAN` on stacked `PLAN-320438`; no DI near-window |
| 5 | `PLAN-320453-SHORT-1795911518198` | OPEN_PLAN | GATE2X_MFE_GIVEBACK_PROTECT | +1.03 | 1.1994 | **−0.17** | `SUPPRESSED_OPEN_PLAN` on stacked `PLAN-320438`; no DI near-window |
| 6 | `PLAN-321175-SHORT-1795937215221` | **DI** | GATE2X_MFE_GIVEBACK_PROTECT | +1.20 | 1.1993 | **−0.00** | same `plan_id` `SUPPRESSED_GATE2E_DI_SKEW` · `ADVERSE_TO_DI_SKEW_BULLISH` (di_skew 11.88, SIDEWAYS) · **not** OPEN_PLAN |
| 7 | `PLAN-321208-LONG-1795938548765` | OPEN_PLAN | STOP_LOSS_HIT | −1.64 | 1.1990 | **−4.03** | `SUPPRESSED_OPEN_PLAN` on stacked `PLAN-321205`; no DI near-window |

### DI label vs real DI gate rejection

| Counter / class | Meaning | Status |
| --- | --- | --- |
| Journal DI_SKEW **184 / 0** | Lifetime stacked suppress stamps | unchanged; not the CLEAN-only DI class size |
| CLEAN-only DI-labelled **2** | Prior ELR-009 taxonomy label | **reconfirmed as real DI gate rejection** (same-`plan_id` `SUPPRESSED_GATE2E_DI_SKEW`; `blocks_entry=True`; zero OPEN_PLAN on those IDs) |
| DI economic treatment milestone | Durable DI-differential win / expectancy claim | **still unmet** — both DI CLEAN-only closed losses on reported journal net |

### PATH identity check

At ~08:00 soak: closed overlap **99/106** = **99** PATH-shared identities + **7** CLEAN-only unique (= the table above). Matches Anuj’s “99 shared + 7 unique.”

## Learning

1. 06:00→07:30 SCI/CLEAN Δ is one identical six-event PATH pulse (Σ −$13.68); six IDs match; final three (−$11.34) flagged for D5 later.
2. CLEAN-only DI class (**2/7**) is **real DI gate rejection**, not a mislabeled OPEN_PLAN — but economic DI milestone remains unmet.
3. OPEN_PLAN class (**5/7**) reconfirmed concurrency-only; no near-window DI stamps.
4. Ops **HOLD**; D5.1 blocked; no DNA / Coralys / Gate5 / unfreeze.

## ELR table

| Field | Value |
| --- | --- |
| Experiment ID | `ELR-SCI-CLEAN-OBSERVE-011` |
| Book | BTC (never pooled) |
| Result | **DIAGNOSTIC** — PATH six-ledger + DI provenance reconfirm |
| Treatment differentiation | PATH pulse identical; CLEAN-only DI 2/7 real; OPEN_PLAN 5/7 |
| Learning | DI labels = real rejects; DI economic milestone still unmet |
| Next | Continue soak; D5 later on ★ three; no retune |
| Decision | **HOLD** |

## Paths

- Store: `/cursor/stores/bc-5dbda5ed-2596-4da2-815e-4b14076cfa09/docs/sci-adapter-rec-elr-sci-clean-observe-011-2026-11-30.md`
- Repo: `docs/research/rp608_sci_adapter_rec_elr_sci_clean_observe_011_2026_11_30.md`
- Prior: ELR-009 / ELR-010 store docs; soak `sci-adapter-rec-soak-check-2026-11-30-0800.md`

*End of initial ELR-011 body · ~08:13 Asia/Calcutta 2026-11-30.*

---

## Anuj revised fields (~09:20 Asia/Calcutta) — reconstructions append

| Field | Revised value |
| --- | --- |
| Verdict | **DO_NOT_ADVANCE** · twins frozen · **HOLD** |
| D5.1 | still blocked — journal nets only; no remine / cost invent |
| DI bypasses | **2 genuine** (`PLAN-320133`, `PLAN-321175`) — stacked `DI_SKEW` vs CLEAN `p1a_sci_clean_bypass=true`; SCI rec ENTER; losses = MAX_HORIZON / GIVEBACK — **no new filter** |
| OPEN_PLAN | **5** concurrency-only — **exclude from DI effect** |
| SL −9.x (D5 later) | `PLAN-323734` −9.25 · `PLAN-323863` −9.38 (08:30 shared) — Net−(G−F)≈−$1.20 each |
| ETH B −$1.20 (09:00) | `PLAN-111867-LONG-1796006846186` TRAIL · Net ≈ G−2F (D1 residual signature) |
| DI economic milestone | **still unmet** |
| Decision | **HOLD** · no Coralys / Gate5 / twin unfreeze |

Evidence: `docs/sci-adapter-rec-elr-011-reconstructions-2026-11-30.md`

*End — ELR-011 revised · ~09:20 Asia/Calcutta 2026-11-30.*
