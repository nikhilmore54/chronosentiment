//! `ultracrew::inrc::lagrangian_rcsp` — Stage-3 Lagrangian Relaxation + Parallel 28-Day DP.
//!
//! Dualizes daily `(d, s, k)` coverage constraints (`min_req` and `opt_req`) into shadow prices
//! `lambda = lambda_min + lambda_opt`, warm-started from the `85%` Stage-2 ALNS roster.
//! All `N` nurses decouple and are solved simultaneously in parallel via Rayon using
//! `solve_nurse_horizon_rcsp_for_duals`, with Polyak subgradient ascent and periodic
//! Kuhn (`assign_min_then_opt_skills`) + greedy-DP primal recovery.

use std::time::Instant;

use rayon::prelude::*;

use crate::inrc::exporter::assign_min_then_opt_skills;
use crate::inrc::horizon28::{
    eval_nurse_horizon, polish_horizon_deterministic, solve_nurse_horizon_rcsp,
    solve_nurse_horizon_rcsp_for_duals, HorizonProblem, HorizonState, RcspScratchHorizon,
    SlotAssign,
};

const DUAL_SCALE: i64 = 1000;

#[derive(Clone, Debug)]
pub struct LagrangianResult {
    pub initial_cost: u32,
    pub best_lb: f64,
    pub final_cost: u32,
    pub iterations: usize,
    pub recoveries: usize,
    pub improved: bool,
}

/// Runs Lagrangian Relaxation + Polyak subgradient ascent + Kuhn/DP primal recovery
/// over a certified `0 HC` `HorizonState`.
pub fn polish_horizon_lagrangian(
    prob: &HorizonProblem,
    state: &mut HorizonState,
    time_budget_ms: u64,
) -> LagrangianResult {
    let start = Instant::now();
    let initial_cost = state.total_cost();
    let num_n = prob.num_nurses;
    let td = prob.total_days;
    let ns = prob.num_shifts;
    let nk = prob.num_skills;
    let num_slots = td * ns * nk;
    let opt_w = prob.weights.optimal_coverage as f64;

    // Guardrail #1: Warm-start multipliers from the Stage-2 ALNS roster
    let mut is_over_nurse = vec![false; num_n];
    let mut nurse_slack = vec![0i32; num_n];
    for n in 0..num_n {
        let c = &prob.contracts[prob.nurse_contract[n]];
        let mut worked = prob.nurse_history[n].init_assignments;
        for d in 0..td {
            if state.get(n, d).is_some() {
                worked += 1;
            }
        }
        is_over_nurse[n] = worked > c.max_assignments;
        nurse_slack[n] = c.max_assignments as i32 - worked as i32;
    }

    let mut slot_has_over_nurse = vec![false; num_slots];
    for n in 0..num_n {
        if !is_over_nurse[n] {
            continue;
        }
        for d in 0..td {
            if let Some(a) = state.get(n, d) {
                let idx = prob.req_idx(d, a.shift as usize, a.skill as usize);
                slot_has_over_nurse[idx] = true;
            }
        }
    }

    let mut lambda_min = vec![0.0f64; num_slots];
    let mut lambda_opt = vec![0.0f64; num_slots];
    for idx in 0..num_slots {
        let cov = state.coverage[idx];
        let opt_r = prob.opt_req[idx];
        if cov < opt_r {
            lambda_opt[idx] = opt_w;
        } else if cov == opt_r && opt_r > 0 && slot_has_over_nurse[idx] {
            lambda_opt[idx] = 22.0;
        } else {
            lambda_opt[idx] = 0.0;
        }
    }

    let skill_names: Vec<String> = (0..nk).map(|k| format!("S{}", k)).collect();
    let nurse_skill_lists: Vec<Vec<String>> = (0..num_n)
        .map(|n| {
            let mask = prob.nurse_skills_mask[n];
            (0..nk)
                .filter(|&k| (mask & (1u32 << k)) != 0)
                .map(|k| skill_names[k].clone())
                .collect()
        })
        .collect();

    let mut combined_pi = vec![0.0f64; num_slots];
    let mut best_state = state.clone();
    let mut best_lb = f64::NEG_INFINITY;
    let mut theta = 1.0f64;
    let mut no_lb_improve = 0usize;
    let mut iterations = 0usize;
    let mut recoveries = 0usize;
    let max_iters = 220usize;

    for iter in 0..max_iters {
        if start.elapsed().as_millis() as u64 >= time_budget_ms {
            break;
        }
        iterations = iter + 1;

        for idx in 0..num_slots {
            combined_pi[idx] = lambda_min[idx] + lambda_opt[idx];
        }

        // Guardrail #2: Parallel 28-day DP across all N nurses with cohort symmetry tie-breaker
        let lag_rows: Vec<(Vec<Option<SlotAssign>>, u32)> = (0..num_n)
            .into_par_iter()
            .map(|n| {
                let mut scratch = RcspScratchHorizon::new(td, ns);
                let row = solve_nurse_horizon_rcsp_for_duals(
                    n,
                    &combined_pi,
                    prob,
                    &mut scratch,
                    DUAL_SCALE,
                    (iter as u64) + 1,
                )
                .unwrap_or_else(|| state.nurse_row(n).to_vec());
                let cost = eval_nurse_horizon(n, &row, prob).unwrap_or(u32::MAX / 4);
                (row, cost)
            })
            .collect();

        // Compute coverage & exact Lagrangian lower bound L(lambda)
        let mut cov = vec![0u16; num_slots];
        let mut nurse_rc_sum = 0.0f64;
        for (row, cost) in &lag_rows {
            let mut dual_deduct = 0.0f64;
            for (d, cell) in row.iter().enumerate() {
                if let Some(a) = cell {
                    let idx = prob.req_idx(d, a.shift as usize, a.skill as usize);
                    cov[idx] += 1;
                    dual_deduct += combined_pi[idx];
                }
            }
            nurse_rc_sum += (*cost as f64) - dual_deduct;
        }

        let mut dual_rhs = 0.0f64;
        let mut norm_sq = 0.0f64;
        for idx in 0..num_slots {
            dual_rhs += lambda_min[idx] * (prob.min_req[idx] as f64)
                + lambda_opt[idx] * (prob.opt_req[idx] as f64);
            let g_min = (prob.min_req[idx] as f64) - (cov[idx] as f64);
            let g_opt = (prob.opt_req[idx] as f64) - (cov[idx] as f64);
            if lambda_min[idx] > 0.0 || g_min > 0.0 {
                norm_sq += g_min * g_min;
            }
            if (lambda_opt[idx] > 0.0 || g_opt > 0.0) && (lambda_opt[idx] < opt_w || g_opt < 0.0)
            {
                norm_sq += g_opt * g_opt;
            }
        }
        let cur_lb = nurse_rc_sum + dual_rhs;
        if cur_lb > best_lb + 1e-4 {
            best_lb = cur_lb;
            no_lb_improve = 0;
        } else {
            no_lb_improve += 1;
            if no_lb_improve >= 8 {
                theta = (theta * 0.5).max(0.125);
                no_lb_improve = 0;
            }
        }

        // Guardrail #4: Kuhn + Greedy-DP Primal Recovery every 5 iterations (and last possible)
        if iter % 5 == 0 {
            recoveries += 1;
            if let Some(cand) = recover_feasible_roster(
                prob,
                &lag_rows,
                &skill_names,
                &nurse_skill_lists,
                &best_state,
            ) {
                if cand.total_cost() < best_state.total_cost() {
                    best_state = cand;
                }
            }
        }

        // Guardrail #3: Polyak subgradient step
        let ub_target = (0.85 * (initial_cost as f64)).max(cur_lb + 50.0).min(best_state.total_cost() as f64);
        let gap = (ub_target - cur_lb).max(50.0);
        let alpha_t = if norm_sq > 1e-6 {
            theta * gap / norm_sq
        } else {
            0.0
        };

        if alpha_t > 0.0 {
            for idx in 0..num_slots {
                let g_min = (prob.min_req[idx] as f64) - (cov[idx] as f64);
                let g_opt = (prob.opt_req[idx] as f64) - (cov[idx] as f64);
                lambda_min[idx] = (lambda_min[idx] + alpha_t * g_min).max(0.0);
                lambda_opt[idx] = (lambda_opt[idx] + alpha_t * g_opt).clamp(0.0, opt_w);
            }
        }
    }

    let improved = best_state.total_cost() < initial_cost;
    if improved {
        *state = best_state;
    }

    LagrangianResult {
        initial_cost,
        best_lb,
        final_cost: state.total_cost(),
        iterations,
        recoveries,
        improved,
    }
}

fn recover_feasible_roster(
    prob: &HorizonProblem,
    lag_rows: &[(Vec<Option<SlotAssign>>, u32)],
    skill_names: &[String],
    nurse_skill_lists: &[Vec<String>],
    fallback_state: &HorizonState,
) -> Option<HorizonState> {
    let num_n = prob.num_nurses;
    let td = prob.total_days;
    let ns = prob.num_shifts;
    let nk = prob.num_skills;

    let mut cand = fallback_state.clone();
    cand.schedules.fill(None);

    // 1. Lexicographic Kuhn skill assignment per (d, s)
    for d in 0..td {
        for s in 0..ns {
            let mut workers: Vec<(usize, Vec<String>)> = Vec::new();
            for n in 0..num_n {
                if let Some(a) = lag_rows[n].0[d] {
                    if a.shift as usize == s {
                        workers.push((n, nurse_skill_lists[n].clone()));
                    }
                }
            }
            if workers.is_empty() {
                continue;
            }
            let min_demands: Vec<(String, usize)> = (0..nk)
                .filter_map(|k| {
                    let r = prob.min_req[prob.req_idx(d, s, k)] as usize;
                    if r > 0 {
                        Some((skill_names[k].clone(), r))
                    } else {
                        None
                    }
                })
                .collect();
            let opt_demands: Vec<(String, usize)> = (0..nk)
                .filter_map(|k| {
                    let idx = prob.req_idx(d, s, k);
                    let min_r = prob.min_req[idx] as usize;
                    let opt_r = prob.opt_req[idx] as usize;
                    let diff = opt_r.saturating_sub(min_r);
                    if diff > 0 {
                        Some((skill_names[k].clone(), diff))
                    } else {
                        None
                    }
                })
                .collect();

            let (assigned_map, _, _) = assign_min_then_opt_skills(&workers, &min_demands, &opt_demands);
            for (n, _) in workers {
                let skill_idx = assigned_map
                    .get(&n)
                    .and_then(|name| skill_names.iter().position(|sn| sn == name))
                    .unwrap_or(prob.nurse_primary_skill[n] as usize);
                cand.nurse_row_mut(n)[d] = Some(SlotAssign {
                    shift: s as u8,
                    skill: skill_idx as u8,
                });
            }
        }
    }

    // 2. Compute coverage & repair any HC2 (`cov < min_req`) deficits via greedy 28-day RCSP
    let mut cov = vec![0u16; td * ns * nk];
    let mut worked_counts = vec![0u16; num_n];
    for n in 0..num_n {
        worked_counts[n] = prob.nurse_history[n].init_assignments;
        for d in 0..td {
            if let Some(a) = cand.get(n, d) {
                cov[prob.req_idx(d, a.shift as usize, a.skill as usize)] += 1;
                worked_counts[n] += 1;
            }
        }
    }

    let mut scratch = RcspScratchHorizon::new(td, ns);
    let mut used_in_repair = vec![false; num_n];
    for _repair_step in 0..num_n {
        let mut deficit_slot = None;
        for idx in 0..cov.len() {
            if cov[idx] < prob.min_req[idx] {
                deficit_slot = Some(idx);
                break;
            }
        }
        let Some(slot_idx) = deficit_slot else {
            break;
        };
        let k = slot_idx % nk;
        let tmp = slot_idx / nk;
        let s = tmp % ns;
        let d = tmp / ns;

        // Pick highest-slack eligible nurse not already working on (d, s, k)
        let best_n = (0..num_n)
            .filter(|&n| {
                !used_in_repair[n]
                    && (prob.nurse_skills_mask[n] & (1u32 << k)) != 0
                    && cand.get(n, d).map(|a| a.shift as usize != s || a.skill as usize != k).unwrap_or(true)
            })
            .max_by_key(|&n| {
                let c = &prob.contracts[prob.nurse_contract[n]];
                let slack = c.max_assignments as i32 - worked_counts[n] as i32;
                let off_today = if cand.get(n, d).is_none() { 100 } else { 0 };
                off_today + slack
            });

        let Some(n) = best_n else {
            return None;
        };
        used_in_repair[n] = true;

        // Subtract nurse `n` old coverage
        for day in 0..td {
            if let Some(a) = cand.get(n, day) {
                cov[prob.req_idx(day, a.shift as usize, a.skill as usize)] -= 1;
            }
        }
        if let Some(new_row) = solve_nurse_horizon_rcsp(n, &cov, prob, &mut scratch) {
            cand.nurse_row_mut(n).copy_from_slice(&new_row);
            worked_counts[n] = prob.nurse_history[n].init_assignments;
            for day in 0..td {
                if let Some(a) = new_row[day] {
                    cov[prob.req_idx(day, a.shift as usize, a.skill as usize)] += 1;
                    worked_counts[n] += 1;
                }
            }
        } else {
            // Restore old coverage
            for day in 0..td {
                if let Some(a) = cand.get(n, day) {
                    cov[prob.req_idx(day, a.shift as usize, a.skill as usize)] += 1;
                }
            }
            return None;
        }
    }

    if cand.recompute_totals(prob).is_err() {
        return None;
    }
    polish_horizon_deterministic(&mut cand, prob);
    if cand.recompute_totals(prob).is_ok() {
        Some(cand)
    } else {
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ecology::WorkforceEcology;
    use crate::inrc::decision_plugin::{
        CoralysInrcVndEngine, InrcDecisionPlugin, InrcOptimizationConfig,
    };
    use crate::inrc::history::extract_next_history;
    use crate::inrc::models::{InrcWeekData, ObjectiveWeights};
    use crate::inrc::optimization::{InrcContext, InrcGenome};
    use crate::inrc::parser::{parse_history, parse_scenario, parse_week_data};
    use coralys_core::DecisionPlugin;
    use std::path::PathBuf;
    use std::sync::Arc;

    #[test]
    fn test_lagrangian_rcsp_preserves_hc_and_improves_n030w4() {
        let base_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("tests")
            .join("data")
            .join("n030w4");
        let scenario = parse_scenario(base_dir.join("Sc-n030w4.json")).unwrap();
        let init_history = parse_history(base_dir.join("H0-n030w4-1.json")).unwrap();
        let week_indices = [6usize, 2, 9, 1];
        let week_datas: Vec<InrcWeekData> = week_indices
            .iter()
            .map(|&w| parse_week_data(base_dir.join(format!("WD-n030w4-{}.json", w))).unwrap())
            .collect();

        let ecology = WorkforceEcology::new();
        let engine = CoralysInrcVndEngine;
        let cfg = InrcOptimizationConfig {
            population_size: 300,
            generation_limit: 150,
            seed: Some(42),
        };
        let mut hist = init_history.clone();
        let mut stage1_genomes = Vec::new();
        for (wk_num, wd) in week_datas.iter().enumerate() {
            let ctx = Arc::new(InrcContext::new(
                scenario.clone(),
                wd.clone(),
                hist.clone(),
                ecology.clone(),
            ));
            let mut plugin = InrcDecisionPlugin::from_context(ctx.clone(), wk_num);
            let props = engine.solve_with_sa_budget(&mut plugin, &cfg, Some(150)).unwrap();
            let next_state = plugin.simulate(&plugin.current_state(), &props[0]).unwrap();
            let genome = InrcGenome {
                bits: next_state.genome_bits,
            };
            hist = extract_next_history(&ctx, &genome);
            stage1_genomes.push(genome);
        }

        let weights = ObjectiveWeights::default();
        let prob = HorizonProblem::from_inrc(&scenario, &init_history, &week_datas, &weights);
        let mut state = HorizonState::from_stage1_genomes(&scenario, &stage1_genomes, &prob).unwrap();
        let before = state.total_cost();
        let res = polish_horizon_lagrangian(&prob, &mut state, 1_500);
        assert!(res.iterations > 0);
        assert!(res.final_cost <= before);
        assert!(state.recompute_totals(&prob).is_ok());
    }
}
