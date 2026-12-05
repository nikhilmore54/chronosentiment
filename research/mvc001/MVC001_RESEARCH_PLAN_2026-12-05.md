# MVC-001 — Market Volatility Characterization (Research Plan)

**As of:** 2026-12-05 Asia/Calcutta  
**Rules:** `.cursor/rules/chronosentiment-core.mdc`  
**Status:** PLAN LOCKED BEFORE RESULTS (pre-analysis)  
**Objective ladder:** understand volatility/behaviour → forecast vol → conditional prediction → opportunities. Directional work paused.

CDR-39…43 are starting evidence only. CDR-43 daily-range terciles used full-day outcomes and **cannot** be used as same-day predictive inputs.

---

## 1. Scope and data window

| Item | Choice |
| --- | --- |
| Symbol / venue | BTCUSDT Binance Spot (`https://data.binance.vision`) |
| Window | **24 complete UTC months ending at latest complete monthly archive: 2024-11-01 … 2026-10-31** |
| Primary bars | Monthly **1d** and **1m** klines (full window) |
| Selective bars | **1s** klines and/or aggTrades only for a small set of shock / high-activity UTC days identified *after* daily characterization (disk-managed; not committed) |
| Raw archives | Download to `/tmp/mvc001_binance_data/` (or local `data/mvc001_binance_raw/`); **never commit** |
| Gaps | Preserve; **no forward-fill**; drop any horizon window that would span a gap |

**Verification (mandatory before analysis):** archive reachability; sha256 vs `.CHECKSUM`; per-file timestamp unit (ms vs µs; detect by magnitude, including 2025-01-01 Spot change); gap/duplicate counts; OHLC sanity (`H≥max(O,C,L)`, `L≤min(O,C,H)`, prices > 0).

Reuse PIP-001 download/checksum/timestamp helpers conceptually (CDR-43 branch reusable patterns); do **not** modify Freeze v1.0.0, V1, V0.2, labeler, or H3/H4/H5/CDR result artifacts.

---

## 2. Measurement definitions (declared up front)

All returns = log close-to-close on the bar, unless noted. Annualization not required for characterization; report raw and annualized where useful.

| Proxy | Definition |
| --- | --- |
| Realized variance (RV) | Sum of squared log returns over horizon; RV^{1/2} = realized vol |
| Parkinson | \(\sigma_P^2 = \frac{1}{4\ln 2}(\ln H/L)^2\) per bar; aggregate by sum over horizon |
| Garman–Klass | Standard OHLC GK estimator per bar; aggregate by sum |
| Semivolatility | Upside / downside: sqrt of sum of squared positive / negative log returns |
| Jump proxy | \(J = \max(RV - BPV, 0)\) with bipower variation from adjacent \|r_t\|\|r_{t-1}\| (Barndorff-Nielsen–Shephard style); report jump frequency and relative magnitude |
| Volume / activity | Kline `volume`, `number_of_trades`, `taker_buy_base` / volume as **liquidity proxies only** (not exact liquidity; no BBO/OFI) |

**Horizons:** 1m, 5m, 15m, 1h, 1d — built from 1m (and 1d native) by non-overlapping aggregation where possible; overlapping forecast targets disclosed separately.

---

## 3. Causal vs descriptive separation

| Layer | Allowed inputs | Forbidden |
| --- | --- | --- |
| **Descriptive** | Full-sample distributions, ACF, scaling laws, calendar profiles, state frequencies | Claims of predictability |
| **Causal / information** | Only information available at decision time \(t\): trailing rolling vol, EWMA(\(\lambda=0.94\)), prior-only intraday seasonal profile, prior volume/trade counts, hour-of-day dummies built from past data | Completed-day H/L as same-day features; any future bar; CDR-43 full-day terciles as predictors; direction labels |

**States / events (transparent, causal rolling quantiles — no tuning):**

- At each \(t\), compute trailing 30d distribution of a chosen vol proxy (e.g. 15m RV^{1/2}).
- **Quiet / normal / active:** causal terciles of that trailing distribution (≤P33 / mid / ≥P67).
- **Expansion:** proxy crosses above trailing P80 and stays ≥2 consecutive bars.
- **Contraction:** proxy crosses below trailing P20 and stays ≥2 bars.
- **Shock:** 1m \|return\| or 15m RV exceeds trailing 30d P99.

Thresholds are fixed quantile rules declared here; not optimized against forecast scores.

---

## 4. Investigation map (descriptive → causal-information)

1. RV vs Parkinson/GK across horizons; distributions; rough scaling (σ vs √Δt).  
2. Clustering: ACF of vol proxies; approximate half-life from ACF decay / AR(1) on log-vol.  
3. Expansion / contraction / shock: frequency, duration, what precedes (prior vol, volume, hour).  
4. Semi-vol asymmetry; continuous vs jump (BPV vs RV).  
5. Intraday UTC hour / weekday–weekend patterns; day-to-day persistence.  
6. Vol vs volume, n_trades, taker-buy ratio — contemporaneous correlation **and** lead/lag with strict chronology (does volume lead subsequent vol?).  
7. Quiet / normal / active characterization (causal definitions above).  
8. Information content for **subsequent vol / range magnitude** (not direction): next 1m/5m/15m/1h RV and range.

---

## 5. Evaluation design (area 8 only; simple baselines)

**Baselines (fixed; no hyperparameter search):**

1. Trailing rolling realized vol (windows: 15, 60, 240 of 1m bars → 15m / 1h / 4h lookbacks).  
2. EWMA variance with **λ = 0.94** on 1m squared returns, aggregated to target horizon.  
3. Causal intraday seasonal profile: mean vol by UTC hour from **prior data only** (expanding).  
4. Optional HAR-style regression: next-horizon log-RV on prior day / prior hour / prior 15m log-RV; coefficients re-fit chronologically (expanding or rolling origin); no feature hunt.

**Protocol:** chronological walk-forward (expanding origin after 60-day burn-in). Metrics: RMSE / MAE on log-RV or RV^{1/2}; QLIKE; Spearman rank correlation; simple prediction-interval calibration (e.g. expanding residual quantiles). Slice by quiet/normal/active and by calendar sub-periods (e.g. two 12-month halves).

**Overlap / dependence:** for overlapping forecast horizons use **non-overlapping subsample evaluation** as primary (stride = horizon) and report **block bootstrap** (block ≈ horizon) CIs on score differences as secondary. State which metric uses which.

**Hard limits:** no directional prediction; no H6; no opportunity engine; no strategy; no ML / GARCH fitting programme (GARCH may be named as a Phase B candidate only); no Freeze/V1/V0.2/labeler/CDR edits. Candle OHLC cannot reconstruct historical BBO, executable bid/ask returns, or exact intra-candle event order.

---

## 6. Deliverables

| Deliverable | Location |
| --- | --- |
| This plan | `research/mvc001/MVC001_RESEARCH_PLAN_2026-12-05.md` (committed before results) |
| Findings report | Project store `docs/CHRONOSENTIMENT_MVC001_MARKET_VOLATILITY_CHARACTERIZATION_2026-12-05.md` |
| Code | `scripts/mvc001_*.py` |
| Compact results | `research/mvc001/results/*.{json,csv}` · charts `research/mvc001/charts/*.png` |
| Branch / PR | `cursor/mvc001-volatility-characterization-*` off `governance-hardening`; PR open, not merged |

---

## 7. Suggested Phase B teaser (plan only; not executed here)

If causal baselines show stable rank correlation / QLIKE skill for subsequent vol, Phase B may add disciplined vol forecasting (e.g. HAR refinements, optional GARCH) under the same chronology rules — still without directional claims.
