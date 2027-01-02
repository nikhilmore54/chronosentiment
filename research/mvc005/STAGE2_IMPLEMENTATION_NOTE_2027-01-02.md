# MVC-005 Stage 2 implementation note

**As of:** 2027-01-02 Asia/Calcutta  
**Rules:** `.cursor/rules/chronosentiment-core.mdc`  
**Predeclaration:** `research/mvc005/MVC005_PREDECLARATION_2026-12-05.md` (unchanged)  
**Status:** Written before Stage 2 scoring. These are execution details required to apply the lock. They are not threshold or definition changes.

## Locked choices

1. **Population.** Stage 2 uses the same scored origins as Q1: completed bars after burn, open in `[lo, hi)`, with the immediately next scheduled interval present and complete. `t+1` is never a later substitute bar.
2. **Origin labels.** Condition, hour, volatility state, and activity terciles come from the completed origin bar only. Next-bar fields are outcomes.
3. **Scales.** `σ̂_t` and `ρ̂_t` use the same frozen EWMA λ=0.94 mapping and causal range/rvol median as Q1 unscored-scale QC. Standardized outcomes with non-positive or non-finite scale are unscored and counted.
4. **Q4 thresholds.** Causal expanding P95 of prior `|z^r|`, P95 of prior `z^r`, and P05 of prior `z^r`, frozen at each UTC day start. A `z^r` value enters history only when its outcome bar open is strictly before that day start. The threshold is unavailable when fewer than `n_min` prior valid `z^r` values exist (`n_min` 50 at 15m, 30 at 1h). This reuses the lock's existing sample floor. It is not a searched cutoff.
5. **Q5 eligibility.** Condition transitions require `t+1` in {G+B, G+S, R+S, R+B}. Candle-direction persistence/reversal requires valid green or red OHLC. A green or red `t+1` with `I = 0` or invalid flow stays eligible for direction and ineligible for the condition transition. Missing or incomplete scheduled intervals are excluded and are not skipped.
6. **Run length.** A condition run continues only across consecutive scheduled intervals with the same eligible condition. It ends on a gap, a QC exclusion, or a condition change.
7. **Bootstrap.** Day-block, UTC day, B=500, seed 42, 90% interval, on headline Stage 2 median `z` summaries and Q5 persistence/reversal rates.
8. **Separate-window label.** Applied per horizon after Stage 2 tables exist, comparing previously examined historical and backward windows only. Forward, if thin, does not decide the label. No window is an untouched holdout.

No Q1 result file is rewritten by this stage.
