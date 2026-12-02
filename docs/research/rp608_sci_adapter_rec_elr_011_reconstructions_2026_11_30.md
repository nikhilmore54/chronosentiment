# ELR-011 reconstructions — DI bypasses · OPEN_PLAN · SL −9.x · ETH B −$1.20

**As of:** 2026-11-30 ~09:20 Asia/Calcutta  
**Verdict:** `DO_NOT_ADVANCE` · twins frozen · **HOLD**  
**Rules:** `.cursor/rules/chronosentiment-core.mdc` §3b/§3c · no remine / Coralys / Gate5 / cost invent  
**Nets:** reported journal net only (D5.1 blocked)

## 1) Genuine DI bypasses — full event record

Both plans share pattern: stacked stamps `SUPPRESSED_GATE2E_DI_SKEW` (`blocks_entry=true`); CLEAN creates with `regime_align.p1a_sci_clean_bypass=true` and `blocks_entry=false` despite same adverse DI geometry. SCI adapter rec (`RP-608-SCI-ADAPTER-REC-001`, rust authority) band **ENTER**. TPM gate off (`gate_enabled=false`). No new filter proposed.

### `PLAN-320133-LONG-1795900793059`

| field | value |
| --- | --- |
| decision UTC | 2026-11-28T21:19:53Z |
| stacked gate | `SUPPRESSED_GATE2E_DI_SKEW` · `ADVERSE_TO_DI_SKEW_BEARISH` · di_skew **10.25** · +DI 21.43 / −DI 31.68 · TRANSITIONING / BEARISH · `blocks_entry=true` |
| CLEAN allow | `PLAN_CREATED` · `p1a_sci_clean_bypass=true` · same DI numbers but `blocks_entry=false` |
| SCI rec | ladder A · side LONG · p_hat 0.339 · band **ENTER** · `blocks_entry=false` · authority `rust_sci_adapter_rec` |
| TPM | ABSTAIN_INSUFFICIENT · gate off · does not block |
| b_persist | isolated oneshot · does not block |
| geometry | entry 59293.57 · SL 59142.78 · TP 59519.75 |
| exit | **MAX_HORIZON_60M_EXPIRED** · exit 59316.03 · hold 3600s |
| cost fields present | gross **+0.38** · friction **1.2002** · est_fric 1.2023 · rt_bps **12.0** · reported net **−2.02** |
| path | peak MFE **1.52** (mfe_px 59383.62); MAE px 59162.85; never hit SL/TP |
| why lost | Gross slightly positive but below friction; horizon expired with residual Net deeper than G−F (~−1.20). Exit family = time, not adverse stop. **No new filter.** |

### `PLAN-321175-SHORT-1795937215221`

| field | value |
| --- | --- |
| decision UTC | 2026-11-29T07:26:55Z |
| stacked gate | `SUPPRESSED_GATE2E_DI_SKEW` · `ADVERSE_TO_DI_SKEW_BULLISH` · di_skew **11.88** · +DI 28.66 / −DI 16.78 · SIDEWAYS / BULLISH · `blocks_entry=true` |
| CLEAN allow | `PLAN_CREATED` · `p1a_sci_clean_bypass=true` · `blocks_entry=false` |
| SCI rec | ladder A · side SHORT · p_hat 0.310 · band **ENTER** · rust_ok |
| TPM | ABSTAIN_INSUFFICIENT · gate off |
| b_persist | isolated oneshot · does not block |
| geometry | entry 59551.84 · SL 59647.58 · TP 59408.23 |
| exit | **GATE2X_MFE_GIVEBACK_PROTECT** · detail `ADAPTIVE_CORALYS_MFE_GIVEBACK_TO_COST_CLEAR_HARD_FLOOR` · exit 59480.45 · hold ~1333s |
| cost fields present | gross **+1.20** · friction **1.1993** · est_fric 1.1985 · rt_bps **12.0** · reported net **−0.00** |
| path | peak MFE **1.22** (≈ friction); MAE px 59647.05 (near SL) |
| why lost | Favorable print ≈ cost only; giveback-to-cost-clear fired → journal net ~0. Exit family = Gate2X giveback. **No new filter.** |

## 2) Five OPEN_PLAN concurrency-only — exclude from DI effect

| plan_id | exit | reported net | classification |
| --- | --- | --- | --- |
| `PLAN-320303-SHORT-1795904401283` | MAX_HORIZON_60M_EXPIRED | −3.70 | OPEN_PLAN (blocker `PLAN-320273`) · **non-treatment** |
| `PLAN-320370-LONG-1795908085198` | STOP_LOSS_HIT | −4.62 | OPEN_PLAN (blocker `PLAN-320314`) · **non-treatment** |
| `PLAN-320447-LONG-1795911312205` | GATE2X_MFE_GIVEBACK_PROTECT | −1.33 | OPEN_PLAN (blocker `PLAN-320438`) · **non-treatment** |
| `PLAN-320453-SHORT-1795911518198` | GATE2X_MFE_GIVEBACK_PROTECT | −0.17 | OPEN_PLAN (blocker `PLAN-320438`) · **non-treatment** |
| `PLAN-321208-LONG-1795938548765` | STOP_LOSS_HIT | −4.03 | OPEN_PLAN (blocker `PLAN-321205`) · **non-treatment** |

Σ OPEN_PLAN reported net ≈ **−13.85**. No same-plan DI_SKEW; near-window DI empty. **Exclude from DI treatment effect claims.**

## 3) SL −9.x reconstructions (PATH-shared) — flag for later D5

Do not invent fees. Both twins identical.

| plan_id | when | exit | entry→exit | hold | gross | friction | G−F | reported net | N−(G−F) | peak MFE |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `PLAN-323734-LONG-1796002099108` | 07:00→07:30 ★ | STOP_LOSS_HIT | 60062.21→59650.32 (=SL) | 900.7s | −6.86 | 1.1959 | −8.06 | **−9.25** | **≈ −1.19** | 0.17 |
| `PLAN-323863-SHORT-1796003779160` | 08:00→08:30 shared | STOP_LOSS_HIT | 60023.60→60442.05 (=SL) | 2745.8s | −6.97 | 1.2042 | −8.17 | **−9.38** | **≈ −1.21** | 3.44 |

rt_bps stamped **12.0** on both. Residual ≈ −$1.20 matches prior D1 Rust fixture pattern (Net deeper than stamped Gross−friction). **Flag both for later D5 reconciliation** — no remine now.

## 4) ETH Gate2E B −$1.20 close (~09:00)

| field | value |
| --- | --- |
| plan_id | `PLAN-111867-LONG-1796006846186` |
| book move | 5/129 −$277.95 → 5/130 −$279.15 |
| side / exit | LONG · **TRAILING_STOP_HIT** |
| gross / friction / net | **+1.20** / **1.2007** / **−1.20** |
| G − F | ≈ −0.0007 |
| G − 2×F | ≈ **−1.2014** |
| N − (G−2F) | ≈ **+0.001** |

**Check:** stamped Net ≈ Gross − 2×FrictionStamped (**yes**, residual vs G−F ≈ −$1.20). Matches D1 residual signature. Do **not** restate with an assumed cost contract — journal fields only; D5.1 blocked.

Path note: peak MFE ≈ 3.91; exit 1673.48 vs entry 1671.47 (gross positive) but reported net negative after stamped friction geometry.

## MATERIAL findings

1. DI bypasses are real CLEAN `p1a_sci_clean_bypass` vs stacked DI_SKEW; both losses explained by exit family (horizon / giveback) — **no new filter**.
2. OPEN_PLAN **5** remain non-treatment for DI effect.
3. `323734` (−9.25) and `323863` (−9.38) are PATH-shared SL with ~−$1.20 Net vs G−F residual — **D5 later**.
4. ETH `PLAN-111867` Net ≈ G−2F — D1 signature observed; no contract invent.

## Paths

- This doc: `/cursor/stores/bc-5dbda5ed-2596-4da2-815e-4b14076cfa09/docs/sci-adapter-rec-elr-011-reconstructions-2026-11-30.md`
- Parent ELR: `docs/sci-adapter-rec-elr-sci-clean-observe-011-2026-11-30.md`

*End — reconstructions · ~09:20 Asia/Calcutta 2026-11-30.*
