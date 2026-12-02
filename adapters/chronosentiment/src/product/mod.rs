//! ChronoSentiment Product Domain — v0.1
//!
//! This module defines the product layer: the contracts that translate
//! market intelligence (C3-002) and execution intelligence (Coralys v0)
//! into personalised portfolio recommendations for a specific user.
//!
//! ## Architecture
//!
//! ```text
//! C3-002 Direction
//!        │
//!        ▼
//! Coralys Execution Intent
//!        │
//!        ▼
//! PortfolioAllocationRequest  ←  UserProfile
//!        │                   ←  PortfolioContext
//!        ▼
//! AllocationEngine v0  (deterministic, transparent)
//!        │
//!        ▼
//! PortfolioRecommendation[]
//!        │
//!        ▼
//! API Adapter / UI / Notification
//! ```
//!
//! ## Separation of concerns
//!
//! - [`user_profile`]       — user preferences (budget, risk tolerance, horizon)
//! - [`portfolio_context`]  — point-in-time portfolio state (holdings, cash, exposure)
//! - [`recommendation`]     — product contracts (PortfolioAllocationRequest, PortfolioRecommendation)
//! - [`allocation_engine`]  — deterministic sizing logic (no market intelligence)
//! - [`recommendation_engine`] — orchestrates all contracts into Vec<PortfolioRecommendation>
//! - [`intraday_decision`]  — IC v1 DecisionBrief assembly (adapter-owned; HTTP serializes it)
//! - [`paper_lifecycle`]    — shared TARGET/STOP/HORIZON evaluator (v0.2 walk, one observation at a time)
//! - [`paper_replay`]       — historical driver: frozen CSV blotter (does not re-walk)
//! - [`deferred_live`]      — live driver: MarketObservation → paper_lifecycle → live ledger
//! - [`deferred_live_loop`] — event-driven observation ingest / arming (no Yahoo fetch)
//! - [`deferred_live_decision_loop`] — Increment 1 sidecar: controlled-clock ingest → DecisionSurface (no new recommendation)
//! - [`deferred_live_asof_ic`] — Increment 2 sidecar: as-of IC assembler + shared live/cached ingest coordinator (no driver mutation)
//! - [`live_observation`]   — CACHED_1M / YAHOO_1M controlled clock (not a broker feed)
//! - [`live_reassess_experiment`] — opt-in sidecar: v0.2 path-shape + adverse-mark gate (does not mutate Stage C)
//!
//! ## Invariant
//!
//! No module in this layer may alter C3-002 direction or Coralys execution parameters.
//! The allocation engine is a portfolio constraint layer, not a market intelligence layer.

pub mod adapter_select_15m;
pub mod sci_adapter_rec;
pub mod sci_adapter_rec_ml1d;
pub mod allocation_engine;
pub mod coralys_state_bridge;
pub mod crypto_tick_policy;
pub mod gate2x_causal_map;
pub mod gate2x_decide;
pub mod gate2x_features;
pub mod gate2x_position_manage;
pub mod ohlcv_trend_agreement;
pub mod rp608_net_contract_v1;
pub mod rp608_plan_lifecycle;
pub mod deferred_live;
pub mod deferred_live_asof_ic;
pub mod deferred_live_decision_loop;
pub mod deferred_live_loop;
pub mod deferred_live_performance;
pub mod deferred_live_session;
pub mod e4_shadow_validator;
pub mod live_observation;
pub mod live_update_capture;
pub mod intraday_decision;
pub mod paper_lifecycle;
pub mod paper_replay;
pub mod portfolio_context;
pub mod recommendation;
pub mod recommendation_engine;
pub mod decision_card;
pub mod decision_tape;
pub mod user_profile;

pub use decision_card::{DecisionCardViewModel, ResolutionState, ResolutionsMap};
pub use decision_tape::DecisionTape;

pub use adapter_select_15m::{
    recommend as adapter_select_15m, RecommendationStamp as AdapterSelect15mStamp, ENTER_ABS,
    PROTOCOL_ID as ADAPTER_SELECT_15M_PROTOCOL_ID, SCHEMA_VERSION as ADAPTER_SELECT_15M_SCHEMA,
};
pub use sci_adapter_rec::{
    decide_generator as sci_adapter_rec_decide, FrozenTwinPack, DEFAULT_FROZEN_PACK_REL,
    PROTOCOL_ID as SCI_ADAPTER_REC_PROTOCOL_ID,
};
pub use sci_adapter_rec_ml1d::{
    decide_ml1d as sci_adapter_rec_ml1d_decide, Experiment as SciAdapterRecMl1dExperiment,
    PROTOCOL_ID as SCI_ADAPTER_REC_ML1D_PROTOCOL_ID,
};
pub use allocation_engine::{AllocationEngine, ALLOCATION_ENGINE_VERSION};
pub use coralys_state_bridge::*;
pub use gate2x_decide::{gate2x_decide, Gate2xDecision};
pub use gate2x_features::{
    Gate2xFeatureSnapshot, Gate2xParams, Gate2xPresetId, Gate2xSoftBreachState, ProtectFloorMode,
    VolSurgeBucket,
};
pub use gate2x_position_manage::{Gate2xBookKind, Gate2xPositionManager};
pub use ohlcv_trend_agreement::{
    agreement as ohlcv_trend_agreement, label_lookbacks as ohlcv_label_lookbacks,
    TrendAgreementStamp, PROTOCOL_ID as OHLCV_TREND_AGREE_PROTOCOL_ID,
};
pub use rp608_net_contract_v1::{
    compute_net_contract_v1, validate_net_identity, NetContractV1, COST_CONTRACT_ID,
    FEE_BPS_PER_LEG, NET_INVARIANT_TOL_USDT, SLIPPAGE_BPS_PER_LEG,
};
pub use rp608_plan_lifecycle::{
    OpenPlanState, PlanLifecycleConfig, PlanLifecycleManager, PlanQuote, PLAN_LIFECYCLE_PROTOCOL,
};
pub use crypto_tick_policy::{
    build_tick_snapshot, evaluate_tick_policies, evaluate_tick_policies_hygiened,
    microconfirm_gate_b, snapshot_to_json, validate_tick_quote, RecHygieneStamp,
    RecommendationStabilizer, TickEmissionGate, TickFeatureBuffer, TickFeatureSnapshot, TickQuote,
    PROTOCOL_ID as CRYPTO_TICK_PROTOCOL_ID, REC_HYGIENE_PROTOCOL_ID,
};
pub use intraday_decision::{DecisionBrief, ExecutionFacts, load_intraday_briefs};
pub use deferred_live::{
    overlay_live_quote, DeferredLiveConfig, DeferredLiveDriver, LivePaperAction,
    LivePaperLedger, LivePaperPosition, LivePaperStatus, MarketObservation, OpenError,
    EXECUTION_MODE,
};
pub use deferred_live_loop::{
    cached_1m_tape, cached_1m_through_unix, cached_session_tape, ingest_tape, lifecycle_scenario_tape,
    observation_producer_from_env, observations_from_cached_bars, yahoo_1m_tape, CachedOhlcBar,
    DeferredLiveRuntime, IngestOutcome, LifecycleScenario, load_cached_1m_observations,
};
pub use deferred_live_decision_loop::{DecisionLoopRuntime, DecisionSurface};
pub use deferred_live_asof_ic::{
    offer_asof_brief, offer_asof_from_prefix, run_cached_session, session_tape_tickers,
    AsOfIcAssembler, AsOfOffer, AsOfPathFeatures, AsOfSessionDriver, AsOfSessionEvent,
    CachedSessionRun, WatchFixture, classify_h60, compute_time_safe_oqs, H60_BAR_COUNT,
};
pub use deferred_live_session::{
    eligible_for_auto_arm, select_session_briefs, SessionState,
};
pub use deferred_live_performance::{
    score_deferred_live, DeferredLivePerformance, DeferredLivePerformanceRow,
};
pub use live_observation::{
    ControlledObservationTape, ObservationFeedSnapshot, ObservationFeedStatus, ObservationProducer,
    ObservationSourceKind, SourcedObservation, fetch_yahoo_1m_bars, inter_bar_wait_millis,
    observations_from_yahoo_chart, parse_speed, today_ist_date,
};
pub use paper_lifecycle::{
    apply_observation, signed_return, walk_bars, HorizonPolicy, PaperObservation, PaperWalkState,
    V02_HORIZON_BAR, V02_START_BAR,
};
pub use paper_replay::{
    PaperBlotter, PaperPosition, assemble_paper_blotter, attach_decision_links, load_paper_positions,
};
pub use portfolio_context::{PortfolioContext, PortfolioContextError, PortfolioPosition};
pub use recommendation::{
    PortfolioAllocationRequest, PortfolioRecommendation, RecommendationAction,
};
pub use recommendation_engine::{
    PortfolioRecommendationEngine, RecommendationEngineError, RECOMMENDATION_ENGINE_VERSION,
};
pub use user_profile::{InvestmentHorizon, RiskTolerance, UserProfile, UserProfileError};
pub use e4_shadow_validator::{E4ShadowValidator, E4ShadowPosition};


