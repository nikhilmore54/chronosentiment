//! Production INRC-II Nurse Rostering Benchmark Runner and Telemetry Generator.
//!
//! Evaluates Coralys (`InrcDecisionPlugin` + `CoralysInrcEngine`) across the canonical
//! Second International Nurse Rostering Competition (INRC-II) benchmark suite
//! against published Best Known Solutions (BKS) from Ceschia et al. (2019 / Annals of OR)
//! and competition finalists (Schedule Nurse III, Römer & Mellouli).
//!
//! Emits full structured telemetry into:
//! - `data/benchmarks/inrc/canonical_inrc_bks_benchmarks.json`
//! - `data/benchmarks/inrc/canonical_inrc_bks_benchmarks.csv`

use clap::Parser;
use rayon::prelude::*;
use serde::{Deserialize, Serialize};
use std::fs::{self, File};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Instant;

use coralys_core::{DecisionPlugin, DecisionProposal};
use ultracrew::ecology::WorkforceEcology;
use ultracrew::inrc::decision_plugin::{
    CANONICAL_INRC_BKS_TABLE, CoralysInrcVndEngine, InrcAction, InrcBksEntry,
    InrcDecisionPlugin, InrcOptimizationConfig,
};
use ultracrew::inrc::history::extract_next_history;
use ultracrew::inrc::cg_master::{
    harvest_leave_one_out_columns, polish_step2_from_base_roster, solve_elite_union_mip_with_extra,
    SizeScaledBudget,
};
use ultracrew::inrc::horizon28::{
    construct_fulltime_first_horizon, polish_horizon_alns_with_snapshots, HorizonProblem,
    HorizonState,
};
use ultracrew::inrc::models::ObjectiveWeights;
use ultracrew::inrc::optimization::{InrcContext, InrcGenome};
use ultracrew::inrc::parser::{parse_history, parse_scenario, parse_week_data};

#[derive(Parser, Debug)]
#[command(
    name = "inrc_bks_runner",
    about = "Coralys INRC-II DecisionPlugin Benchmark Runner"
)]
struct Cli {
    /// Filter to run a specific instance code (e.g. 'n030w4_1_6-2-9-1' or 'n030w4')
    #[arg(short, long)]
    instance: Option<String>,

    /// Run quick 4-week benchmark subset (one per nurse fleet size)
    #[arg(short, long)]
    quick: bool,

    /// Run only 4-week instances (14 instances)
    #[arg(long)]
    w4: bool,

    /// Run only 8-week instances (14 instances)
    #[arg(long)]
    w8: bool,

    /// Run all 28 canonical instances
    #[arg(short, long)]
    all: bool,

    /// Population size for MOGA evolution engine
    #[arg(short, long, default_value_t = 300)]
    pop: usize,

    /// Generation limit per week
    #[arg(short, long, default_value_t = 150)]
    gen: usize,

    /// Random seed
    #[arg(short, long, default_value_t = 42)]
    seed: u64,

    /// Output directory for telemetry JSON/CSV
    #[arg(short, long)]
    out_dir: Option<PathBuf>,

    /// Run instances in parallel across available CPU cores
    #[arg(short = 'P', long)]
    parallel: bool,

    /// Use official INRC-II competition time budget (10 + 30*(N-20)/10 sec per week)
    #[arg(long)]
    official_budget: bool,

    /// Optional total wall-clock budget override in milliseconds (defaults to SizeScaledBudget)
    #[arg(long)]
    budget_ms: Option<u64>,

    /// Step 1: Export certified 0-HC base rosters (`<dir>/<instance>.json`)
    #[arg(long)]
    step1_export: Option<PathBuf>,

    /// Step 1: Only overwrite an existing 0-HC base roster if the new official cost is strictly lower
    #[arg(long)]
    step1_keep_best: bool,

    /// Step 2: Load Step-1 base rosters from `<dir>/<instance>.json` and run post-optimization
    #[arg(long)]
    step2_input: Option<PathBuf>,

    /// Step 2: Export improved 0-HC rosters (`<dir>/<instance>.json`), keeping best if file exists
    #[arg(long)]
    step2_export: Option<PathBuf>,

    /// Number of concurrent instance workers when `--parallel` is set (default: 2 under `--official-budget`, 4 otherwise)
    #[arg(long)]
    threads: Option<usize>,

    /// Verbose output showing violation details
    #[arg(short, long)]
    verbose: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Step1RosterArtifact {
    pub instance_code: String,
    pub scenario: String,
    pub num_nurses: usize,
    pub total_days: usize,
    pub official_cost: i32,
    pub hc_violations: usize,
    pub breakdown: std::collections::HashMap<String, i32>,
    pub assignments: Vec<Vec<Option<(u8, u8)>>>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WeeklyBenchmarkTelemetry {
    pub week_idx: usize,
    pub week_data_idx: usize,
    pub hard_violations: usize,
    pub soft_penalty: i32,
    pub solve_time_ms: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct InstanceBenchmarkTelemetry {
    pub instance_code: String,
    pub scenario: String,
    pub num_nurses: usize,
    pub num_weeks: usize,
    pub history_idx: usize,
    pub week_indices: Vec<usize>,
    pub best_known_lb: i32,
    pub best_known_ub: i32,
    pub schedule_nurse_iii: Option<i32>,
    pub romer_mellouli_bks: Option<i32>,
    pub legrain_et_al_bks: Option<i32>,
    pub lit_source: String,
    pub coralys_penalty: i32,
    pub optimality_gap_pct: f64,
    pub is_feasible: bool,
    pub total_hard_violations: usize,
    pub hard_violations_by_type: std::collections::HashMap<String, usize>,
    pub weekly_breakdown: Vec<WeeklyBenchmarkTelemetry>,
    pub total_solve_time_ms: f64,
}

fn find_java_binary() -> Option<PathBuf> {
    if let Ok(output) = std::process::Command::new("java").arg("-version").output() {
        if output.status.success() {
            return Some(PathBuf::from("java"));
        }
    }
    let candidates = [
        "/opt/homebrew/Cellar/openjdk@21/21.0.6/bin/java",
        "/opt/homebrew/opt/openjdk@21/bin/java",
        "/opt/homebrew/opt/openjdk/bin/java",
        "/opt/homebrew/opt/openjdk@17/bin/java",
        "/opt/homebrew/Cellar/openjdk/25.0.2/bin/java",
        "/usr/local/opt/openjdk/bin/java",
    ];
    for c in &candidates {
        let p = PathBuf::from(c);
        if p.exists() {
            return Some(p);
        }
    }
    None
}

fn get_data_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests")
        .join("data")
}

fn get_output_dir(override_path: Option<PathBuf>) -> PathBuf {
    if let Some(p) = override_path {
        return p;
    }
    let manifest_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    manifest_dir
        .parent()
        .unwrap()
        .parent()
        .unwrap()
        .join("data")
        .join("benchmarks")
        .join("inrc")
}

fn run_single_instance(
    entry: &InrcBksEntry,
    data_dir: &Path,
    pop: usize,
    gen: usize,
    seed: u64,
    official_budget: bool,
    budget_ms: Option<u64>,
    step1_export: Option<&Path>,
    step1_keep_best: bool,
    step2_input: Option<&Path>,
    step2_export: Option<&Path>,
    verbose: bool,
) -> Result<InstanceBenchmarkTelemetry, String> {
    let scenario_dir = data_dir.join(entry.scenario);
    let scenario_path = scenario_dir.join(format!("Sc-{}.json", entry.scenario));
    let init_history_path = scenario_dir.join(format!("H0-{}-{}.json", entry.scenario, entry.history_idx));

    let scenario = parse_scenario(&scenario_path)
        .map_err(|e| format!("Failed to parse scenario for {}: {:?}", entry.instance_code, e))?;
    let init_history = parse_history(&init_history_path)
        .map_err(|e| format!("Failed to parse initial history for {}: {:?}", entry.instance_code, e))?;
    let mut current_history = init_history.clone();

    let ecology = WorkforceEcology::new();
    let vnd_engine = CoralysInrcVndEngine;
    let config = InrcOptimizationConfig {
        population_size: pop,
        generation_limit: gen,
        seed: Some(seed),
    };

    // Problem-size-driven wall-clock budget: B_total(N, W) = (W/4) * [10 + 3 * max(0, N - 20)] s (unless --budget-ms)
    let scaled_budget = SizeScaledBudget::from_problem(
        scenario.nurses.len(),
        entry.num_weeks * 7,
        budget_ms,
    );
    let total_horizon_ms = scaled_budget.total_budget_ms;
    let stage1_wk_sa_ms = ((total_horizon_ms * 15 / 100) / entry.num_weeks.max(1) as u64).max(150);
    let stage2_ms = (total_horizon_ms * 85 / 100).max(2_000);

    let start_total = Instant::now();
    let mut weekly_telemetry = Vec::new();
    let mut total_penalty = 0i32;
    let mut all_feasible = true;
    let mut total_hard_violations = 0usize;
    let mut hard_violations_by_type: std::collections::HashMap<String, usize> = std::collections::HashMap::new();

    let sol_dir = data_dir.parent().unwrap().parent().unwrap().join("target").join("inrc_solutions").join(&entry.instance_code);
    fs::create_dir_all(&sol_dir).ok();

    let mut week_datas = Vec::with_capacity(entry.num_weeks);
    let mut stage1_genomes = Vec::with_capacity(entry.num_weeks);
    let mut stage1_solve_ms = Vec::with_capacity(entry.num_weeks);

    if step2_input.is_some() {
        for &wd_idx in entry.week_indices {
            let wd_path = scenario_dir.join(format!("WD-{}-{}.json", entry.scenario, wd_idx));
            let week_data = parse_week_data(wd_path)
                .map_err(|e| format!("Failed to parse WD-{} for {}: {:?}", wd_idx, entry.instance_code, e))?;
            week_datas.push(week_data);
            stage1_solve_ms.push(0.0);
        }
    } else {
        // Stage 1: Fast sequential week-by-week solver to construct a certified 0-HC warm-start seed.
        for (week_num, &wd_idx) in entry.week_indices.iter().enumerate() {
            let wd_path = scenario_dir.join(format!("WD-{}-{}.json", entry.scenario, wd_idx));
            let week_data = parse_week_data(wd_path)
                .map_err(|e| format!("Failed to parse WD-{} for {}: {:?}", wd_idx, entry.instance_code, e))?;

            let context = Arc::new(InrcContext::new(
                scenario.clone(),
                week_data.clone(),
                current_history.clone(),
                ecology.clone(),
            ));

            let mut plugin = InrcDecisionPlugin::from_context(context.clone(), week_num);

            let t0 = Instant::now();
            let proposals = vnd_engine
                .solve_with_sa_budget(&mut plugin, &config, Some(stage1_wk_sa_ms))
                .map_err(|e| format!("Solve error week {}: {}", week_num, e))?;
            let solve_ms = t0.elapsed().as_secs_f64() * 1000.0;

            if let Some(proposal) = proposals.first() {
                let next_state = plugin
                    .simulate(&plugin.current_state(), proposal)
                    .map_err(|e| format!("Simulate error week {}: {}", week_num, e))?;

                let genome = InrcGenome {
                    bits: next_state.genome_bits.clone(),
                };
                current_history = extract_next_history(&context, &genome);
                week_datas.push(week_data);
                stage1_genomes.push(genome);
                stage1_solve_ms.push(solve_ms);
            } else {
                return Err(format!("Engine returned no proposal for week {}", week_num));
            }
        }
    }

    // Stage 2: Whole-horizon (N x 7*W) optimization (Step 1: 90% ALNS + 10% UnionMIP, or Step 2: 35/35/30 post-opt).
    let weights = ObjectiveWeights::default();
    let prob = HorizonProblem::from_inrc(&scenario, &init_history, &week_datas, &weights);
    let t_s2 = Instant::now();
    let mut exported_assignments: Option<Vec<Vec<Option<(u8, u8)>>>> = None;
    let final_genomes = if let Some(s2_dir) = step2_input {
        let artifact_path = s2_dir.join(format!("{}.json", entry.instance_code));
        let json_str = fs::read_to_string(&artifact_path)
            .map_err(|e| format!("Failed to read Step-1 roster {:?}: {}", artifact_path, e))?;
        let artifact: Step1RosterArtifact = serde_json::from_str(&json_str)
            .map_err(|e| format!("Failed to parse Step-1 roster {:?}: {}", artifact_path, e))?;
        let base_state = HorizonState::from_assignments(&prob, &artifact.assignments)
            .map_err(|e| format!("Invalid Step-1 assignments for {}: {}", entry.instance_code, e))?;
        let base_cost = base_state.total_cost();
        let mut state28 = base_state.clone();

        let cg_res = polish_step2_from_base_roster(
            &prob,
            &base_state,
            &mut state28,
            scaled_budget.cg_budget_ms,
            scaled_budget.dive_budget_ms + scaled_budget.mip_budget_ms,
            scaled_budget.seam_budget_ms,
            seed,
        );
        if let Err(e) = state28.recompute_totals(&prob) {
            eprintln!("  [STEP-2-AUDIT-ERR] [{}] {}", entry.instance_code, e);
        }
        let s2_cost = state28.total_cost();
        let s2_ms = t_s2.elapsed().as_secs_f64() * 1000.0;
        let weekly = state28.to_weekly_genomes(&prob);
        println!(
            "  [STEP-2-POSTOPT] [{}] {}d Horizon: Base(off={})={} -> Step2={} (lp={:.1},iters={},cols={},mip={}, {:+} pts in {:.0}ms)",
            entry.instance_code,
            prob.total_days,
            artifact.official_cost,
            base_cost,
            s2_cost,
            cg_res.lp_bound,
            cg_res.cg_iters,
            cg_res.total_columns,
            cg_res.mip_status,
            s2_cost as i64 - base_cost as i64,
            s2_ms,
        );
        if step2_export.is_some() {
            exported_assignments = Some(
                (0..prob.num_nurses)
                    .map(|n| {
                        state28
                            .nurse_row(n)
                            .iter()
                            .map(|c| c.map(|a| (a.shift, a.skill)))
                            .collect()
                    })
                    .collect(),
            );
        }
        weekly
    } else if let Ok(mut state28) =
        HorizonState::from_stage1_genomes(&scenario, &stage1_genomes, &prob)
    {
        let weekly_s1_cost = state28.total_cost();
        let mut seed_tag = "weekly";
        if let Some(ft_state) = construct_fulltime_first_horizon(&prob) {
            if ft_state.total_cost() < state28.total_cost() {
                state28 = ft_state;
                seed_tag = "28d_ft";
            }
        }
        let s1_cost = state28.total_cost();

        let mip_budget_ms = if official_budget {
            ((stage2_ms * 10) / 100).clamp(1_000, 15_000)
        } else {
            ((stage2_ms * 10) / 100).clamp(600, 1_200)
        };
        let alns_budget_ms = stage2_ms.saturating_sub(mip_budget_ms).max(1_500);
        let elites =
            polish_horizon_alns_with_snapshots(&prob, &mut state28, alns_budget_ms, seed);
        let best_island_cost = state28.total_cost();
        let loo_cols = harvest_leave_one_out_columns(&prob, &state28);
        let mut union_info = format!("seed={}(wk={})", seed_tag, weekly_s1_cost);
        if let Some((merged, cols, status)) =
            solve_elite_union_mip_with_extra(&prob, &elites, &loo_cols, mip_budget_ms)
        {
            state28 = merged;
            union_info.push_str(&format!(",cols={},mip={}", cols, status));
        }

        let s2_reported = state28.total_cost();
        if let Err(e) = state28.recompute_totals(&prob) {
            eprintln!("  [STAGE-2-AUDIT-ERR] [{}] {}", entry.instance_code, e);
        }
        let s2_cost = state28.total_cost();
        let s2_ms = t_s2.elapsed().as_secs_f64() * 1000.0;
        if step1_export.is_some() {
            let mut rows = Vec::with_capacity(prob.num_nurses);
            for n in 0..prob.num_nurses {
                let row: Vec<Option<(u8, u8)>> = state28
                    .nurse_row(n)
                    .iter()
                    .map(|c| c.map(|a| (a.shift, a.skill)))
                    .collect();
                rows.push(row);
            }
            exported_assignments = Some(rows);
        }
        let weekly = state28.to_weekly_genomes(&prob);
        let roundtrip_cost = HorizonState::from_stage1_genomes(&scenario, &weekly, &prob)
            .map(|s| s.total_cost())
            .unwrap_or(0);
        println!(
            "  [STAGE-2+UNION] [{}] {}d Horizon: S1={} -> IslandBest={} -> UnionMIP={} ({}, reported={} recomputed={} roundtrip={}, {:+} pts in {:.0}ms)",
            entry.instance_code,
            prob.total_days,
            s1_cost,
            best_island_cost,
            s2_cost,
            union_info,
            s2_reported,
            s2_cost,
            roundtrip_cost,
            s2_cost as i64 - s1_cost as i64,
            s2_ms,
        );
        if std::env::var("CORALYS_S1_DIAG").is_ok() {
            println!("  [S1-DIAG] [{}] {}", entry.instance_code, state28.diagnose_s1(&prob));
        }
        weekly
    } else {
        stage1_genomes
    };
    let s2_per_week_ms = t_s2.elapsed().as_secs_f64() * 1000.0 / entry.num_weeks.max(1) as f64;

    // Re-roll rolling history across the Stage-2 polished weekly genomes for exact metrics, HC audit, and export.
    current_history = init_history;
    for (week_num, (&wd_idx, genome)) in entry.week_indices.iter().zip(final_genomes.iter()).enumerate() {
        let context = Arc::new(InrcContext::new(
            scenario.clone(),
            week_datas[week_num].clone(),
            current_history.clone(),
            ecology.clone(),
        ));
        let plugin = InrcDecisionPlugin::from_context(context.clone(), week_num);
        let action = InrcAction::SetGenome {
            bits: genome.bits.clone(),
        };
        let proposal = DecisionProposal {
            priority: 1.0,
            estimated_gain: 0.0,
            affected_resources: scenario.nurses.iter().map(|n| n.id.clone()).collect(),
            violations_resolved: vec![],
            confidence: 1.0,
            payload: serde_json::to_value(&action).map_err(|e| e.to_string())?,
        };
        let next_state = plugin
            .simulate(&plugin.current_state(), &proposal)
            .map_err(|e| format!("Post-polish simulate error week {}: {}", week_num, e))?;

        let eval = plugin.evaluate(&next_state);
        let hard_viols = eval.hard_constraint_violations.len();
        let soft_pen = next_state.total_soft_penalty;

        for v in &eval.hard_constraint_violations {
            eprintln!("  [HC-VIOLATION] week {}: {} - {}", week_num, v.constraint_id, v.description);
            *hard_violations_by_type.entry(v.constraint_id.clone()).or_insert(0) += 1;
        }

        if hard_viols > 0 {
            all_feasible = false;
            total_hard_violations += hard_viols;
        }
        total_penalty += soft_pen;
        println!(
            "    [METRICS] [{}] week {}: assign={:.0} streak={:.0} day_off={:.0} wend={:.0} pref={:.0} opt_cov={:.0}",
            entry.instance_code,
            week_num,
            eval.metrics.get("assignment_penalty").unwrap_or(&0.0),
            eval.metrics.get("work_streak_penalty").unwrap_or(&0.0),
            eval.metrics.get("day_off_penalty").unwrap_or(&0.0),
            eval.metrics.get("weekend_penalty").unwrap_or(&0.0),
            eval.metrics.get("preferences_penalty").unwrap_or(&0.0),
            eval.metrics.get("optimal_coverage_penalty").unwrap_or(&0.0),
        );
        if verbose {
            for v in &eval.soft_constraint_violations {
                println!("       [{}] {}", v.constraint_id, v.description);
            }
        }

        let sol_path = sol_dir.join(format!("sol-w{}.txt", week_num));
        let _ = ultracrew::inrc::exporter::export_inrc_solution(genome, context.clone(), week_num, &sol_path);
        current_history = extract_next_history(&context, genome);

        weekly_telemetry.push(WeeklyBenchmarkTelemetry {
            week_idx: week_num,
            week_data_idx: wd_idx,
            hard_violations: hard_viols,
            soft_penalty: soft_pen,
            solve_time_ms: stage1_solve_ms[week_num] + s2_per_week_ms,
        });
    }

    let mut validator_penalty: Option<i32> = None;
    let mut validator_feasible: Option<bool> = None;
    let mut validator_breakdown: std::collections::HashMap<String, i32> =
        std::collections::HashMap::new();
    let mut validator_hc: usize = 0;

    if let Some(java_bin) = find_java_binary() {
        let validator_jar = data_dir.join("validator.jar");
        if validator_jar.exists() {
            let mut cmd = std::process::Command::new(java_bin);
            cmd.arg("-jar").arg(&validator_jar);
            cmd.arg("--sce").arg(&scenario_path);
            cmd.arg("--his").arg(&init_history_path);
            cmd.arg("--weeks");
            for &wd_idx in entry.week_indices {
                cmd.arg(scenario_dir.join(format!("WD-{}-{}.json", entry.scenario, wd_idx)));
            }
            cmd.arg("--sols");
            for w in 0..entry.num_weeks {
                cmd.arg(sol_dir.join(format!("sol-w{}.txt", w)));
            }
            cmd.arg("--verbose");

            if let Ok(output) = cmd.output() {
                let stdout = String::from_utf8_lossy(&output.stdout);
                let mut cost_map = std::collections::HashMap::new();
                let mut total_cost: Option<i32> = None;
                let mut hc_violations: usize = 0;

                for line in stdout.lines() {
                    let trim = line.trim();
                    if trim.starts_with("Total cost:") {
                        if let Some(val_str) = trim.split(':').nth(1) {
                            if let Ok(c) = val_str.trim().parse::<i32>() {
                                total_cost = Some(c);
                            }
                        }
                    } else if trim.starts_with("Minimal coverage constraints:")
                        || trim.starts_with("Required skill constraints:")
                        || trim.starts_with("Illegal shift type succession constraints:")
                        || trim.starts_with("Single assignment per day:")
                    {
                        if let Some(val_str) = trim.split(':').nth(1) {
                            if let Ok(c) = val_str.trim().parse::<usize>() {
                                hc_violations += c;
                            }
                        }
                    } else if trim.contains("constraints:")
                        || trim.starts_with("Preferences:")
                        || trim.starts_with("Complete weekends:")
                        || trim.starts_with("Max working weekend:")
                    {
                        let parts: Vec<&str> = trim.split(':').collect();
                        if parts.len() == 2 {
                            if let Ok(c) = parts[1].trim().parse::<i32>() {
                                cost_map.insert(parts[0].trim().to_string(), c);
                            }
                        }
                    }
                }

                let is_feas = hc_violations == 0 && !stdout.contains("INFEASIBLE");
                validator_feasible = Some(is_feas);
                validator_penalty = total_cost;
                validator_hc = hc_violations;
                validator_breakdown = cost_map.clone();

                if let Some(cost) = total_cost {
                    println!(
                        "    [VALIDATOR.JAR] [{}] Official Cost: {} | HC: {} (Feasible: {}) | Coralys Internal: {} (Diff: {:+})",
                        entry.instance_code, cost, hc_violations, is_feas, total_penalty, cost - total_penalty
                    );
                    println!(
                        "      Breakdown: S1(assign)={} S2(streak)={} S3(day_off)={} S4(pref)={} S5(wend)={} S6(max_wend)={} S8(opt_cov)={}",
                        cost_map.get("Total assignment constraints").unwrap_or(&0),
                        cost_map.get("Consecutive constraints").unwrap_or(&0),
                        cost_map.get("Non working days constraints").unwrap_or(&0),
                        cost_map.get("Preferences").unwrap_or(&0),
                        cost_map.get("Complete weekends").unwrap_or(&0),
                        cost_map.get("Max working weekend").unwrap_or(&0),
                        cost_map.get("Optimal coverage constraints").unwrap_or(&0)
                    );
                } else {
                    eprintln!("    [VALIDATOR.JAR] Could not parse output: {}", stdout);
                }
            }
        }
    }

    let final_penalty = validator_penalty.unwrap_or(total_penalty);
    let final_feasible = validator_feasible.unwrap_or(all_feasible);

    if let Some(assignments) = exported_assignments {
        if final_feasible && validator_hc == 0 {
            let export_targets = [
                step1_export.map(|d| (d, step1_keep_best)),
                step2_export.map(|d| (d, true)),
            ];
            for (export_dir, keep_best) in export_targets.into_iter().flatten() {
                fs::create_dir_all(export_dir).ok();
                let out_file = export_dir.join(format!("{}.json", entry.instance_code));
                let should_write = if keep_best {
                    match fs::read_to_string(&out_file)
                        .ok()
                        .and_then(|s| serde_json::from_str::<Step1RosterArtifact>(&s).ok())
                    {
                        Some(existing) if existing.hc_violations == 0 => {
                            final_penalty < existing.official_cost
                        }
                        _ => true,
                    }
                } else {
                    true
                };
                if should_write {
                    let artifact = Step1RosterArtifact {
                        instance_code: entry.instance_code.to_string(),
                        scenario: entry.scenario.to_string(),
                        num_nurses: prob.num_nurses,
                        total_days: prob.total_days,
                        official_cost: final_penalty,
                        hc_violations: validator_hc,
                        breakdown: validator_breakdown.clone(),
                        assignments: assignments.clone(),
                    };
                    if let Ok(json_bytes) = serde_json::to_string_pretty(&artifact) {
                        let _ = fs::write(&out_file, json_bytes);
                    }
                }
            }
        }
    }

    let total_time_ms = start_total.elapsed().as_secs_f64() * 1000.0;
    let gap_pct = if entry.best_known_ub > 0 {
        ((final_penalty - entry.best_known_ub) as f64 / entry.best_known_ub as f64) * 100.0
    } else {
        0.0
    };

    Ok(InstanceBenchmarkTelemetry {
        instance_code: entry.instance_code.to_string(),
        scenario: entry.scenario.to_string(),
        num_nurses: entry.num_nurses,
        num_weeks: entry.num_weeks,
        history_idx: entry.history_idx,
        week_indices: entry.week_indices.to_vec(),
        best_known_lb: entry.best_known_lb,
        best_known_ub: entry.best_known_ub,
        schedule_nurse_iii: entry.schedule_nurse_iii(),
        romer_mellouli_bks: entry.romer_mellouli(),
        legrain_et_al_bks: entry.legrain_et_al(),
        lit_source: entry.lit_source().to_string(),
        coralys_penalty: final_penalty,
        optimality_gap_pct: gap_pct,
        is_feasible: final_feasible,
        total_hard_violations,
        hard_violations_by_type,
        weekly_breakdown: weekly_telemetry,
        total_solve_time_ms: total_time_ms,
    })
}

fn main() {
    let args = Cli::parse();
    let data_dir = get_data_dir();
    let out_dir = get_output_dir(args.out_dir);

    fs::create_dir_all(&out_dir).expect("Failed to create output directory");

    println!("===============================================================================");
    println!("  Coralys INRC-II Nurse Rostering Production Benchmark Runner");
    println!("  Contract: coralys_core::DecisionPlugin + ReasoningEngine");
    println!("  Reference Baseline: Ceschia et al. (2019 / Annals of OR) & SN-III");
    println!("===============================================================================\n");

    let instances_to_run: Vec<&InrcBksEntry> = if let Some(ref filter) = args.instance {
        CANONICAL_INRC_BKS_TABLE
            .iter()
            .filter(|e| e.instance_code.contains(filter) || e.scenario.contains(filter))
            .collect()
    } else if args.w4 {
        CANONICAL_INRC_BKS_TABLE
            .iter()
            .filter(|e| e.num_weeks == 4)
            .collect()
    } else if args.w8 {
        CANONICAL_INRC_BKS_TABLE
            .iter()
            .filter(|e| e.num_weeks == 8)
            .collect()
    } else if args.quick {
        // One 4-week instance for each fleet size (30, 40, 50, 60, 80, 100, 120)
        vec![
            &CANONICAL_INRC_BKS_TABLE[0],  // n030w4
            &CANONICAL_INRC_BKS_TABLE[2],  // n040w4
            &CANONICAL_INRC_BKS_TABLE[4],  // n050w4
            &CANONICAL_INRC_BKS_TABLE[6],  // n060w4
            &CANONICAL_INRC_BKS_TABLE[8],  // n080w4
            &CANONICAL_INRC_BKS_TABLE[10], // n100w4
            &CANONICAL_INRC_BKS_TABLE[12], // n120w4
        ]
    } else if args.all {
        CANONICAL_INRC_BKS_TABLE.iter().collect()
    } else {
        // Default: 4-week suite (first 14 instances)
        CANONICAL_INRC_BKS_TABLE.iter().take(14).collect()
    };

    println!("Selected {} instances for evaluation (pop={}, gen={}, seed={})\n",
        instances_to_run.len(), args.pop, args.gen, args.seed);

    let results: Vec<InstanceBenchmarkTelemetry> = if args.parallel {
        let workers = args
            .threads
            .unwrap_or(if args.official_budget { 2 } else { 4 })
            .max(1);
        println!(
            "Running {} instances in parallel ({}-thread bounded Rayon pool)...",
            instances_to_run.len(),
            workers
        );
        let pool = rayon::ThreadPoolBuilder::new()
            .num_threads(workers)
            .build()
            .expect("Failed to build bounded Rayon pool");
        pool.install(|| {
            instances_to_run
                .par_iter()
                .filter_map(|entry| {
                    println!(">> Starting instance: {} (N={}, W={})", entry.instance_code, entry.num_nurses, entry.num_weeks);
                    match run_single_instance(
                        entry,
                        &data_dir,
                        args.pop,
                        args.gen,
                        args.seed,
                        args.official_budget,
                        args.budget_ms,
                        args.step1_export.as_deref(),
                        args.step1_keep_best,
                        args.step2_input.as_deref(),
                        args.step2_export.as_deref(),
                        args.verbose,
                    ) {
                        Ok(telemetry) => {
                            let status_str = if telemetry.is_feasible {
                                "FEASIBLE (0 HC)"
                            } else {
                                "VIOLATIONS"
                            };
                            println!(
                                "<< Finished: {} | Coralys: {} | BKS: {} | Gap: {:+.2}% | {} in {:.2}s",
                                entry.instance_code,
                                telemetry.coralys_penalty,
                                telemetry.best_known_ub,
                                telemetry.optimality_gap_pct,
                                status_str,
                                telemetry.total_solve_time_ms / 1000.0
                            );
                            Some(telemetry)
                        }
                        Err(err) => {
                            eprintln!("Error on {}: {}", entry.instance_code, err);
                            None
                        }
                    }
                })
                .collect()
        })
    } else {
        let mut res = Vec::new();
        for (idx, entry) in instances_to_run.iter().enumerate() {
            print!("[{:02}/{:02}] Evaluating {} (N={}, W={}) ... ",
                idx + 1, instances_to_run.len(), entry.instance_code, entry.num_nurses, entry.num_weeks);
            std::io::stdout().flush().unwrap();

            match run_single_instance(
                entry,
                &data_dir,
                args.pop,
                args.gen,
                args.seed,
                args.official_budget,
                args.budget_ms,
                args.step1_export.as_deref(),
                args.step1_keep_best,
                args.step2_input.as_deref(),
                args.step2_export.as_deref(),
                args.verbose,
            ) {
                Ok(telemetry) => {
                    let status_str = if telemetry.is_feasible {
                        "FEASIBLE (0 HC)"
                    } else {
                        "VIOLATIONS"
                    };
                    let gap_str = if telemetry.optimality_gap_pct <= 0.0 {
                        format!("\x1b[32m{:.2}%\x1b[0m (<= BKS)", telemetry.optimality_gap_pct)
                    } else {
                        format!("{:.2}%", telemetry.optimality_gap_pct)
                    };
                    println!(
                        "Coralys: {} | BKS: {} | Gap: {} | {} in {:.2}s",
                        telemetry.coralys_penalty,
                        entry.best_known_ub,
                        gap_str,
                        status_str,
                        telemetry.total_solve_time_ms / 1000.0
                    );
                    res.push(telemetry);
                }
                Err(err) => {
                    println!("\x1b[31mFAILED: {}\x1b[0m", err);
                }
            }
        }
        res
    };

    if results.is_empty() {
        eprintln!("No successful evaluations.");
        return;
    }

    // Print Markdown Summary Table
    println!("\n===============================================================================");
    println!("  CANONICAL INRC-II BENCHMARK RESULTS (Ceschia et al. 2019 / BKS)");
    println!("===============================================================================\n");

    println!("| Instance Code | Nurses | Wks | BKS (LB) | BKS (UB) | SN-III | Coralys | Gap % | Feasible | Time (s) |");
    println!("| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |");

    let mut total_gap = 0.0;
    let mut feasible_count = 0;
    let mut beat_bks_count = 0;

    for r in &results {
        let sn_str = r.schedule_nurse_iii
            .map(|v| v.to_string())
            .unwrap_or_else(|| "-".to_string());
        let feas_str = if r.is_feasible { "Yes (0 HC)" } else { "No" };
        println!(
            "| {:<24} | {:>6} | {:>3} | {:>8} | {:>8} | {:>6} | {:>7} | {:>+6.2}% | {:>10} | {:>8.2} |",
            r.instance_code,
            r.num_nurses,
            r.num_weeks,
            r.best_known_lb,
            r.best_known_ub,
            sn_str,
            r.coralys_penalty,
            r.optimality_gap_pct,
            feas_str,
            r.total_solve_time_ms / 1000.0
        );

        total_gap += r.optimality_gap_pct;
        if r.is_feasible {
            feasible_count += 1;
        }
        if r.coralys_penalty <= r.best_known_ub {
            beat_bks_count += 1;
        }
    }

    let n = results.len() as f64;
    let mean_gap = total_gap / n;
    let feas_rate = (feasible_count as f64 / n) * 100.0;

    println!("\n-------------------------------------------------------------------------------");
    println!("  Summary: Evaluated {} instances", results.len());
    println!("  Zero-Violation Feasibility Rate : {:.1}% ({}/{})", feas_rate, feasible_count, results.len());
    println!("  Matching or Beating BKS Bound   : {} / {}", beat_bks_count, results.len());
    println!("  Mean Optimality Gap to BKS      : {:+.2}%", mean_gap);
    println!("-------------------------------------------------------------------------------\n");

    // Serialize JSON Telemetry
    let json_path = out_dir.join("canonical_inrc_bks_benchmarks.json");
    let json_file = File::create(&json_path).expect("Failed to create JSON output file");
    serde_json::to_writer_pretty(json_file, &results).expect("Failed to write JSON telemetry");
    println!("Wrote JSON telemetry: {}", json_path.display());

    let bench_results_path = out_dir.join("benchmark_results.json");
    let bench_file = File::create(&bench_results_path).expect("Failed to create benchmark_results.json");
    serde_json::to_writer_pretty(bench_file, &results).expect("Failed to write benchmark_results.json");
    println!("Wrote Benchmark results: {}", bench_results_path.display());

    // Serialize CSV Telemetry
    let csv_path = out_dir.join("canonical_inrc_bks_benchmarks.csv");
    let mut csv_file = File::create(&csv_path).expect("Failed to create CSV output file");
    writeln!(
        csv_file,
        "instance_code,scenario,num_nurses,num_weeks,history_idx,best_known_lb,best_known_ub,schedule_nurse_iii,romer_mellouli,legrain_et_al,coralys_penalty,optimality_gap_pct,is_feasible,total_hard_violations,total_solve_time_ms"
    ).unwrap();

    for r in &results {
        writeln!(
            csv_file,
            "{},{},{},{},{},{},{},{},{},{},{},{:.4},{},{},{:.2}",
            r.instance_code,
            r.scenario,
            r.num_nurses,
            r.num_weeks,
            r.history_idx,
            r.best_known_lb,
            r.best_known_ub,
            r.schedule_nurse_iii.map(|v| v.to_string()).unwrap_or_default(),
            r.romer_mellouli_bks.map(|v| v.to_string()).unwrap_or_default(),
            r.legrain_et_al_bks.map(|v| v.to_string()).unwrap_or_default(),
            r.coralys_penalty,
            r.optimality_gap_pct,
            r.is_feasible,
            r.total_hard_violations,
            r.total_solve_time_ms
        ).unwrap();
    }
    println!("Wrote CSV telemetry:  {}", csv_path.display());
}
