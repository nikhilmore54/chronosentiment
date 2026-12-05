# Minimal Volatility-Intelligence Output — Design Note

**As of:** 2026-12-05 Asia/Calcutta  
**Rules:** `.cursor/rules/chronosentiment-core.mdc`  
**Status:** LOCKED BEFORE RESULTS  
**Scope:** descriptive / research-only consolidation of **already-validated** MVC-001 Phase B + MVC-002 findings.  
**Not** a new specification cycle, modelling programme, trading trigger, or production claim.

## Purpose

Emit a compact **per-origin** research table at the frozen **15m** horizon that packages three validated layers — nothing more.

## Three parts (frozen ingredients only)

1. **Expected magnitude** — Phase B: EWMA λ=**0.94** forecast of next-bar **rvol** and **range_bps** (EWMA mapped via causal expanding median `range/rvol`), with the existing causal standardized-residual prediction intervals (50%: P25–P75 of `(y−f)/f`; 90%: P05–P95).
2. **Transition risk** — MVC-002: probabilities of **expansion / contraction / shock** from the frozen walk-forward logit and state/hour conditional + base-rate baselines; **current state** (quiet/normal/active from trailing 30d P33/P67); **state persistence** as current run length plus expanding leave-hazard for the current state (same dwell/hazard definitions as MVC-002).
3. **Forecast reliability** — simple **descriptive flags/bands** from validated failure contexts only: near state-transition (±2 bars), current rvol ≥ trailing P99, weekend, UTC hour block, and recent EWMA calibration error in the top causal quintile of `|log(y/f)|`. **No new thresholds.**

## Hard exclusions

No directional output; no opportunity engine; no GARCH/HAR/ML; no new features or threshold retunes; no Freeze/V1 edits; no trading triggers or executable-range claims.

## Consistency check

Replay over the existing MVC windows and confirm that aggregated scores from this emitter **match** the already-published Phase B / MVC-002 result files (within floating tolerance) — a reproduction gate, not a new evaluation.

## Deliverables

This design note → `scripts/vol_intelligence_minimal_output.py` → `research/vol_intelligence/results/*` → store report `docs/CHRONOSENTIMENT_VOLATILITY_INTELLIGENCE_MINIMAL_OUTPUT_2026-12-05.md` → separate PR stacked on MVC-002 replication.
