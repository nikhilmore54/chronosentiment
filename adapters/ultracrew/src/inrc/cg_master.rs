//! `ultracrew::inrc::cg_master` — Dantzig-Wolfe Column Generation + Exact HiGHS Set-Partitioning Master.
//!
//! Uses explicit separate `min_req` (`>= min_req`) and `opt_req` (`>= opt_req` with elastic slack `u >= 0`)
//! rows in the Restricted Master Problem so `min_req` duals can rise cleanly above `w_opt = 30`,
//! cohort-diversity perturbation in the 28-day RCSP pricer (`solve_nurse_horizon_rcsp_for_duals`),
//! and iterative LP-diving (`Fix-and-Reoptimize` down to `<= 16` unfixed nurses + fast exact MIP).

use std::collections::HashSet;
use std::hash::{Hash, Hasher};
use std::time::Instant;

use highs::{ColProblem, HighsModelStatus, Model, Row, Sense};
use rand::rngs::StdRng;
use rand::{Rng, SeedableRng};
use rayon::prelude::*;

use crate::inrc::horizon28::{
    eval_nurse_horizon, polish_horizon_cold_seam, polish_horizon_deterministic,
    reassign_day_shift_skills_exact_pub, solve_nurse_horizon_rcsp,
    solve_nurse_horizon_rcsp_for_duals, solve_nurse_horizon_rcsp_with_ds_bias,
    solve_nurse_rcsp_with_context, ArcMask, HorizonProblem, HorizonState, RcspScratchHorizon,
    SlotAssign,
};

const DUAL_SCALE: i64 = 1000;

/// Size-scaled budget and solver parameters derived strictly from problem dimensions `(N, W)`.
#[derive(Debug, Clone, Copy)]
pub struct SizeScaledBudget {
    pub total_budget_ms: u64,
    pub cg_budget_ms: u64,
    pub dive_budget_ms: u64,
    pub mip_budget_ms: u64,
    pub seam_budget_ms: u64,
    pub target_unfixed_nurses: usize,
    pub dive_lock_step: usize,
    pub cols_per_unfixed_nurse: usize,
}

impl SizeScaledBudget {
    pub fn from_problem(num_nurses: usize, num_days: usize, override_total_ms: Option<u64>) -> Self {
        let weeks = (num_days.max(7) as f64) / 7.0;
        let default_secs = (weeks / 4.0) * (10.0 + 3.0 * num_nurses.saturating_sub(20) as f64);
        let total_ms = override_total_ms.unwrap_or((default_secs.max(10.0) * 1000.0).round() as u64);

        let rho = ((num_nurses.saturating_sub(30) as f64) / 90.0).clamp(0.0, 1.0);
        let w_cg = 0.15 + 0.20 * rho;
        let w_dive = 0.20 + 0.20 * rho;
        let w_mip = 0.45 - 0.30 * rho;

        let cg_ms = (((total_ms as f64) * w_cg).round() as u64)
            .max(12_000)
            .min(total_ms / 3);
        let dive_ms = ((total_ms as f64) * w_dive).round() as u64;
        let rem_after = total_ms.saturating_sub(cg_ms + dive_ms);
        let mip_ms = (((total_ms as f64) * w_mip).round() as u64).min(rem_after);
        let seam_ms = total_ms.saturating_sub(cg_ms + dive_ms + mip_ms);

        let target_unfixed = (12 + num_nurses / 15).clamp(14, 20);
        let dive_lock_step = (num_nurses / 45).max(1);
        let cols_per_unfixed = (320 / target_unfixed).clamp(12, 22);

        Self {
            total_budget_ms: total_ms,
            cg_budget_ms: cg_ms,
            dive_budget_ms: dive_ms,
            mip_budget_ms: mip_ms,
            seam_budget_ms: seam_ms,
            target_unfixed_nurses: target_unfixed,
            dive_lock_step,
            cols_per_unfixed_nurse: cols_per_unfixed,
        }
    }
}

#[derive(Clone, Debug)]
pub struct CgResult {
    pub initial_cost: u32,
    pub lp_bound: f64,
    pub dive_cost: u32,
    pub mip_cost: u32,
    pub final_cost: u32,
    pub cg_iters: usize,
    pub total_columns: usize,
    pub mip_status: String,
    pub improved: bool,
}

#[derive(Clone)]
struct NurseColumn {
    row: Vec<Option<SlotAssign>>,
    cost: u32,
}

fn hash_row(row: &[Option<SlotAssign>]) -> u64 {
    let mut hasher = std::collections::hash_map::DefaultHasher::new();
    for cell in row {
        match cell {
            Some(a) => {
                1u8.hash(&mut hasher);
                a.shift.hash(&mut hasher);
                a.skill.hash(&mut hasher);
            }
            None => 0u8.hash(&mut hasher),
        }
    }
    hasher.finish()
}

fn column_reduced_cost(
    row: &[Option<SlotAssign>],
    cost: u32,
    alpha_n: f64,
    pi: &[f64],
    prob: &HorizonProblem,
) -> f64 {
    let mut dual_sum = 0.0;
    for (d, cell) in row.iter().enumerate() {
        if let Some(a) = cell {
            dual_sum += pi[prob.req_idx(d, a.shift as usize, a.skill as usize)];
        }
    }
    (cost as f64) - alpha_n - dual_sum
}

/// Runs Dantzig-Wolfe Column Generation + Iterative LP Diving + Exact HiGHS Set-Partitioning MIP
/// starting from a certified `0 HC` `HorizonState`.
pub fn polish_horizon_cg(
    prob: &HorizonProblem,
    state: &mut HorizonState,
    time_budget_ms: u64,
) -> CgResult {
    polish_horizon_cg_with_pool(prob, state, time_budget_ms).0
}

/// Runs box-step stabilized Dantzig-Wolfe Column Generation + geometric LP diving + residual MIP,
/// returning `(CgResult, harvested_cg_columns)` for downstream ALNS + Union-MIP polishing.
pub fn polish_horizon_cg_with_pool(
    prob: &HorizonProblem,
    state: &mut HorizonState,
    time_budget_ms: u64,
) -> (CgResult, Vec<Vec<Vec<Option<SlotAssign>>>>) {
    let start = Instant::now();
    let initial_cost = state.total_cost();
    let num_n = prob.num_nurses;
    let num_slots = prob.total_days * prob.num_shifts * prob.num_skills;
    let opt_w = prob.weights.optimal_coverage as f64;

    // Explicit separate `min_req` and `opt_req` rows for clean unbounded `pi_min >= 0` + `0 <= pi_opt <= 30`.
    let mut min_slots: Vec<(usize, u16)> = Vec::new();
    let mut slot_to_min = vec![usize::MAX; num_slots];
    let mut opt_slots: Vec<(usize, u16)> = Vec::new();
    let mut slot_to_opt = vec![usize::MAX; num_slots];

    for idx in 0..num_slots {
        if prob.min_req[idx] > 0 {
            slot_to_min[idx] = min_slots.len();
            min_slots.push((idx, prob.min_req[idx]));
        }
        if prob.opt_req[idx] > 0 {
            slot_to_opt[idx] = opt_slots.len();
            opt_slots.push((idx, prob.opt_req[idx]));
        }
    }

    // Initialize column pool per nurse with current Stage-2 row + zero-dual min-cost row
    let mut pools: Vec<Vec<NurseColumn>> = Vec::with_capacity(num_n);
    let mut seen_hashes: Vec<HashSet<u64>> = Vec::with_capacity(num_n);
    let zero_duals = vec![0.0; num_slots];

    let min_cost_rows: Vec<Option<Vec<Option<SlotAssign>>>> = (0..num_n)
        .into_par_iter()
        .map(|n| {
            let mut scratch = RcspScratchHorizon::new(prob.total_days, prob.num_shifts);
            solve_nurse_horizon_rcsp_for_duals(n, &zero_duals, prob, &mut scratch, DUAL_SCALE, 0)
        })
        .collect();

    for n in 0..num_n {
        let mut p_n = Vec::with_capacity(32);
        let mut h_n = HashSet::with_capacity(32);

        let cur_row = state.nurse_row(n).to_vec();
        let cur_cost = eval_nurse_horizon(n, &cur_row, prob).unwrap_or(state.nurse_penalties[n]);
        let cur_h = hash_row(&cur_row);
        h_n.insert(cur_h);
        p_n.push(NurseColumn {
            row: cur_row,
            cost: cur_cost,
        });

        if let Some(mc_row) = &min_cost_rows[n] {
            let mc_h = hash_row(mc_row);
            if h_n.insert(mc_h) {
                if let Some(mc_cost) = eval_nurse_horizon(n, mc_row, prob) {
                    p_n.push(NurseColumn {
                        row: mc_row.clone(),
                        cost: mc_cost,
                    });
                }
            }
        }

        pools.push(p_n);
        seen_hashes.push(h_n);
    }

    let lp_budget_ms = ((time_budget_ms as f64) * 0.45) as u64;
    let dive_budget_ms = ((time_budget_ms as f64) * 0.72) as u64;
    let max_cg_iters = 60usize;
    let mut cg_iters = 0usize;
    let mut lp_bound = initial_cost as f64;
    let mut pi_smooth = vec![0.0f64; num_slots];
    let mut pi_exact = vec![0.0f64; num_slots];
    let mut last_lp_lambdas: Vec<Vec<f64>> = vec![Vec::new(); num_n];
    let mut last_alpha = vec![0.0f64; num_n];

    let solve_lp_master = |pools: &[Vec<NurseColumn>],
                           fixed_col: &[Option<usize>]|
     -> Option<(f64, Vec<f64>, Vec<f64>, Vec<Vec<f64>>)> {
        let mut pb = ColProblem::default();
        let mut nurse_rows: Vec<Row> = Vec::with_capacity(num_n);
        for _ in 0..num_n {
            nurse_rows.push(pb.add_row(1.0..=1.0));
        }
        let mut min_rows: Vec<Row> = Vec::with_capacity(min_slots.len());
        for &(_idx, min_r) in &min_slots {
            min_rows.push(pb.add_row((min_r as f64)..));
        }
        let mut opt_rows: Vec<Row> = Vec::with_capacity(opt_slots.len());
        for &(_idx, opt_r) in &opt_slots {
            opt_rows.push(pb.add_row((opt_r as f64)..));
        }

        let mut col_ranges = Vec::with_capacity(num_n);
        for n in 0..num_n {
            let nr = nurse_rows[n];
            let s_c = pb.num_cols();
            for (p_idx, col) in pools[n].iter().enumerate() {
                let mut factors = Vec::with_capacity(prob.total_days * 2 + 1);
                factors.push((nr, 1.0));
                for (d, cell) in col.row.iter().enumerate() {
                    if let Some(a) = cell {
                        let slot = prob.req_idx(d, a.shift as usize, a.skill as usize);
                        let m_idx = slot_to_min[slot];
                        if m_idx != usize::MAX {
                            factors.push((min_rows[m_idx], 1.0));
                        }
                        let o_idx = slot_to_opt[slot];
                        if o_idx != usize::MAX {
                            factors.push((opt_rows[o_idx], 1.0));
                        }
                    }
                }
                let bounds = match fixed_col[n] {
                    Some(fp) if fp == p_idx => 1.0..=1.0,
                    Some(_) => 0.0..=0.0,
                    None => 0.0..=1.0,
                };
                pb.add_column(col.cost as f64, bounds, &factors);
            }
            col_ranges.push((s_c, pb.num_cols()));
        }

        // Unbounded elastic slack u_r >= 0 for S8(opt_cov) on opt_rows
        for o_idx in 0..opt_slots.len() {
            pb.add_column(opt_w, 0.0.., &[(opt_rows[o_idx], 1.0)]);
        }

        let mut model = Model::new(pb);
        model.make_quiet();
        model.set_option("threads", 1);
        model.set_sense(Sense::Minimise);
        let solved = model.solve();
        if solved.status() != HighsModelStatus::Optimal {
            return None;
        }
        let obj = solved.objective_value();
        let sol = solved.get_solution();
        let duals = sol.dual_rows();
        let cols_val = sol.columns();

        let alpha: Vec<f64> = (0..num_n).map(|n| duals[n]).collect();
        let mut combined_pi = vec![0.0f64; num_slots];
        let min_base = num_n;
        let opt_base = num_n + min_slots.len();
        for (m_idx, &(slot_idx, _)) in min_slots.iter().enumerate() {
            combined_pi[slot_idx] += duals[min_base + m_idx].max(0.0);
        }
        for (o_idx, &(slot_idx, _)) in opt_slots.iter().enumerate() {
            combined_pi[slot_idx] += duals[opt_base + o_idx].max(0.0);
        }
        let mut lambdas = Vec::with_capacity(num_n);
        for &(s_c, e_c) in &col_ranges {
            lambdas.push(cols_val[s_c..e_c].to_vec());
        }
        Some((obj, alpha, combined_pi, lambdas))
    };

    // Phase 1: Box-step dual stabilized Column Generation (`+-5.0` trust region around `pi_center`)
    let no_fixes = vec![None; num_n];
    let mut best_lp_obj = f64::NEG_INFINITY;
    for iter in 0..max_cg_iters {
        if start.elapsed().as_millis() as u64 >= lp_budget_ms {
            break;
        }
        cg_iters = iter + 1;

        let Some((obj, alpha, combined_pi, lambdas)) = solve_lp_master(&pools, &no_fixes) else {
            break;
        };
        lp_bound = obj;
        last_lp_lambdas = lambdas;
        last_alpha = alpha.clone();

        for idx in 0..num_slots {
            pi_exact[idx] = combined_pi[idx];
            if iter == 0 {
                pi_smooth[idx] = combined_pi[idx];
            } else {
                // Box-step trust region +-5.0 around stabilized center `pi_smooth`
                pi_smooth[idx] = combined_pi[idx]
                    .clamp(pi_smooth[idx] - 5.0, pi_smooth[idx] + 5.0)
                    .max(0.0);
            }
        }
        if obj > best_lp_obj + 1e-4 {
            best_lp_obj = obj;
        }

        let salt = (iter as u64) + 1;
        let mut added = price_unfixed_nurses(
            prob,
            &alpha,
            &pi_smooth,
            &no_fixes,
            &mut pools,
            &mut seen_hashes,
            salt,
        );
        if added == 0 && iter > 0 {
            added = price_unfixed_nurses(
                prob,
                &alpha,
                &pi_exact,
                &no_fixes,
                &mut pools,
                &mut seen_hashes,
                salt + 1000,
            );
            if added > 0 {
                pi_smooth.copy_from_slice(&pi_exact);
            }
        }
        if added == 0 {
            break;
        }
    }

    // Phase 2: Fast Geometric LP-Diving (`fix max(4, unfixed / 3)` per step down to <= 16 unfixed)
    let mut fixed_col: Vec<Option<usize>> = vec![None; num_n];
    let mut cur_lambdas = last_lp_lambdas.clone();
    let mut dive_step = 0usize;
    loop {
        if start.elapsed().as_millis() as u64 >= dive_budget_ms {
            break;
        }
        let mut unfixed_scores: Vec<(usize, usize, f64)> = Vec::new();
        for n in 0..num_n {
            if fixed_col[n].is_some() || cur_lambdas[n].is_empty() {
                continue;
            }
            let (best_p, best_v) = cur_lambdas[n]
                .iter()
                .enumerate()
                .max_by(|a, b| a.1.partial_cmp(b.1).unwrap_or(std::cmp::Ordering::Equal))
                .map(|(i, &v)| (i, v))
                .unwrap_or((0, 0.0));
            unfixed_scores.push((n, best_p, best_v));
        }
        if unfixed_scores.len() <= 16 {
            break;
        }
        unfixed_scores.sort_by(|a, b| b.2.partial_cmp(&a.2).unwrap_or(std::cmp::Ordering::Equal));

        let step_size = (unfixed_scores.len() / 3).max(4);
        let batch_target = (unfixed_scores.len() - 16).min(step_size).max(1);
        let prev_fixed = fixed_col.clone();
        for &(n, best_p, _) in unfixed_scores.iter().take(batch_target) {
            fixed_col[n] = Some(best_p);
        }

        let mut newly_fixed = batch_target;
        let mut lp_res = solve_lp_master(&pools, &fixed_col);
        if lp_res.is_none() {
            // Batch caused min_req infeasibility; revert and lock 1-by-1 while feasible
            fixed_col = prev_fixed;
            newly_fixed = 0;
            for &(n, best_p, _) in unfixed_scores.iter().take(batch_target) {
                fixed_col[n] = Some(best_p);
                if let Some(res) = solve_lp_master(&pools, &fixed_col) {
                    newly_fixed += 1;
                    lp_res = Some(res);
                } else {
                    fixed_col[n] = None;
                }
            }
        }
        if newly_fixed == 0 {
            break;
        }

        if let Some((_obj, alpha, combined_pi, lambdas)) = lp_res {
            cur_lambdas = lambdas;
            // Re-price unfixed nurses every 2 diving steps so cohort peers break symmetry
            if dive_step % 2 == 0 {
                let added = price_unfixed_nurses(
                    prob,
                    &alpha,
                    &combined_pi,
                    &fixed_col,
                    &mut pools,
                    &mut seen_hashes,
                    (dive_step as u64) + 5000,
                );
                if added > 0 {
                    if let Some((_o2, _a2, _p2, l2)) = solve_lp_master(&pools, &fixed_col) {
                        cur_lambdas = l2;
                    }
                }
            }
        }
        dive_step += 1;
    }

    // Phase 3a: Fast Exact Sub-MIP (<= 16 unfixed nurses -> solves in < 100ms)
    let mut best_cand = state.clone();
    let mut best_cand_cols: Vec<usize> = vec![0; num_n];
    {
        let mut sub_pb = ColProblem::default();
        let mut nr_vec = Vec::with_capacity(num_n);
        for _ in 0..num_n {
            nr_vec.push(sub_pb.add_row(1.0..=1.0));
        }
        let mut min_rows = Vec::with_capacity(min_slots.len());
        for &(_idx, min_r) in &min_slots {
            min_rows.push(sub_pb.add_row((min_r as f64)..));
        }
        let mut opt_rows = Vec::with_capacity(opt_slots.len());
        for &(_idx, opt_r) in &opt_slots {
            opt_rows.push(sub_pb.add_row((opt_r as f64)..));
        }
        let mut sub_ranges = Vec::with_capacity(num_n);
        for n in 0..num_n {
            let nr = nr_vec[n];
            let s_c = sub_pb.num_cols();
            for (p_idx, col) in pools[n].iter().enumerate() {
                let mut factors = Vec::with_capacity(prob.total_days * 2 + 1);
                factors.push((nr, 1.0));
                for (d, cell) in col.row.iter().enumerate() {
                    if let Some(a) = cell {
                        let slot = prob.req_idx(d, a.shift as usize, a.skill as usize);
                        let m_idx = slot_to_min[slot];
                        if m_idx != usize::MAX {
                            factors.push((min_rows[m_idx], 1.0));
                        }
                        let o_idx = slot_to_opt[slot];
                        if o_idx != usize::MAX {
                            factors.push((opt_rows[o_idx], 1.0));
                        }
                    }
                }
                match fixed_col[n] {
                    Some(fp) if fp == p_idx => sub_pb.add_column(col.cost as f64, 1.0..=1.0, &factors),
                    Some(_) => sub_pb.add_column(col.cost as f64, 0.0..=0.0, &factors),
                    None => sub_pb.add_integer_column(col.cost as f64, 0.0..=1.0, &factors),
                };
            }
            sub_ranges.push((s_c, sub_pb.num_cols()));
        }
        for o_idx in 0..opt_slots.len() {
            sub_pb.add_column(opt_w, 0.0.., &[(opt_rows[o_idx], 1.0)]);
        }
        let mut sub_m = Model::new(sub_pb);
        sub_m.make_quiet();
        sub_m.set_option("threads", 1);
        sub_m.set_option("time_limit", 0.5);
        sub_m.set_option("mip_rel_gap", 0.0);
        sub_m.set_sense(Sense::Minimise);
        let sub_solved = sub_m.solve();
        if matches!(
            sub_solved.status(),
            HighsModelStatus::Optimal
                | HighsModelStatus::ReachedTimeLimit
                | HighsModelStatus::ObjectiveBound
                | HighsModelStatus::ObjectiveTarget
        ) {
            let s_sol = sub_solved.get_solution();
            let vals = s_sol.columns();
            if vals.len() >= sub_ranges.last().map(|r| r.1).unwrap_or(0) {
                let mut cand = state.clone();
                let mut cand_cols = vec![0; num_n];
                let mut valid = true;
                for n in 0..num_n {
                    let (s_col, e_col) = sub_ranges[n];
                    if let Some(offset) = (s_col..e_col).position(|c_idx| vals[c_idx] > 0.5) {
                        cand.nurse_row_mut(n).copy_from_slice(&pools[n][offset].row);
                        cand_cols[n] = offset;
                    } else {
                        valid = false;
                        break;
                    }
                }
                if valid && cand.recompute_totals(prob).is_ok() && cand.total_cost() < best_cand.total_cost() {
                    best_cand = cand;
                    best_cand_cols = cand_cols;
                }
            }
        }
    }

    // Phase 3b: Filtered Set-Partitioning MIP over all LP-active & low-rc columns, warm-started with `best_cand`
    let rem_ms = time_budget_ms.saturating_sub(start.elapsed().as_millis() as u64).max(1_500);
    let mut mip_pb = ColProblem::default();
    let mut nurse_rows: Vec<Row> = Vec::with_capacity(num_n);
    for _ in 0..num_n {
        nurse_rows.push(mip_pb.add_row(1.0..=1.0));
    }
    let mut min_rows: Vec<Row> = Vec::with_capacity(min_slots.len());
    for &(_idx, min_r) in &min_slots {
        min_rows.push(mip_pb.add_row((min_r as f64)..));
    }
    let mut opt_rows: Vec<Row> = Vec::with_capacity(opt_slots.len());
    for &(_idx, opt_r) in &opt_slots {
        opt_rows.push(mip_pb.add_row((opt_r as f64)..));
    }

    let mut kept_indices: Vec<Vec<usize>> = Vec::with_capacity(num_n);
    let mut col_ranges: Vec<(usize, usize)> = Vec::with_capacity(num_n);
    let mut warm_cols: Vec<f64> = Vec::new();
    for n in 0..num_n {
        let nr = nurse_rows[n];
        let start_col = mip_pb.num_cols();
        let mut scored: Vec<(usize, bool, f64)> = pools[n]
            .iter()
            .enumerate()
            .map(|(p_idx, col)| {
                let lp_val = last_lp_lambdas[n].get(p_idx).copied().unwrap_or(0.0);
                let must = p_idx == 0
                    || p_idx == best_cand_cols[n]
                    || fixed_col[n] == Some(p_idx)
                    || lp_val > 1e-4;
                let rc = column_reduced_cost(&col.row, col.cost, last_alpha[n], &pi_exact, prob);
                (p_idx, must, rc)
            })
            .collect();
        scored.sort_by(|a, b| {
            b.1.cmp(&a.1)
                .then_with(|| a.2.partial_cmp(&b.2).unwrap_or(std::cmp::Ordering::Equal))
        });
        let mut k_n = Vec::new();
        let mut extra = 0usize;
        for (p_idx, must, rc) in scored {
            if !must {
                if rc > 8.0 || extra >= 4 {
                    continue;
                }
                extra += 1;
            }
            let col = &pools[n][p_idx];
            k_n.push(p_idx);
            let mut factors = Vec::with_capacity(prob.total_days * 2 + 1);
            factors.push((nr, 1.0));
            for (d, cell) in col.row.iter().enumerate() {
                if let Some(a) = cell {
                    let slot = prob.req_idx(d, a.shift as usize, a.skill as usize);
                    let m_idx = slot_to_min[slot];
                    if m_idx != usize::MAX {
                        factors.push((min_rows[m_idx], 1.0));
                    }
                    let o_idx = slot_to_opt[slot];
                    if o_idx != usize::MAX {
                        factors.push((opt_rows[o_idx], 1.0));
                    }
                }
            }
            mip_pb.add_integer_column(col.cost as f64, 0.0..=1.0, &factors);
            warm_cols.push(if p_idx == best_cand_cols[n] { 1.0 } else { 0.0 });
        }
        kept_indices.push(k_n);
        let end_col = mip_pb.num_cols();
        col_ranges.push((start_col, end_col));
    }

    for (o_idx, &(slot_idx, opt_r)) in opt_slots.iter().enumerate() {
        mip_pb.add_column(opt_w, 0.0.., &[(opt_rows[o_idx], 1.0)]);
        let cov = best_cand.coverage[slot_idx];
        let u_val = opt_r.saturating_sub(cov) as f64;
        warm_cols.push(u_val);
    }

    let mut mip_model = Model::new(mip_pb);
    mip_model.make_quiet();
    mip_model.set_option("threads", 1);
    mip_model.set_option("time_limit", (rem_ms as f64) / 1000.0);
    mip_model.set_option("mip_rel_gap", 0.005);
    mip_model.set_sense(Sense::Minimise);
    let _ = mip_model.try_set_solution(Some(&warm_cols), None, None, None);
    let mip_solved = mip_model.solve();

    let total_columns: usize = pools.iter().map(|p| p.len()).sum();
    let mip_status = format!("{:?}", mip_solved.status());
    let dive_cost = best_cand.total_cost();
    let mut mip_cost = dive_cost;
    let mut final_cost = initial_cost;
    let mut improved = false;

    if best_cand.total_cost() < state.total_cost() {
        let mut cand = best_cand.clone();
        polish_horizon_deterministic(&mut cand, prob);
        if cand.recompute_totals(prob).is_ok() && cand.total_cost() < state.total_cost() {
            final_cost = cand.total_cost();
            *state = cand;
            improved = true;
        }
    }

    if matches!(
        mip_solved.status(),
        HighsModelStatus::Optimal
            | HighsModelStatus::ReachedTimeLimit
            | HighsModelStatus::ReachedIterationLimit
            | HighsModelStatus::ObjectiveBound
            | HighsModelStatus::ObjectiveTarget
    ) {
        let mip_sol = mip_solved.get_solution();
        let vals = mip_sol.columns();
        if vals.len() >= col_ranges.last().map(|r| r.1).unwrap_or(0) {
            let mut cand = state.clone();
            let mut valid = true;
            for n in 0..num_n {
                let (s_col, e_col) = col_ranges[n];
                let mut chosen_p = None;
                for (offset, c_idx) in (s_col..e_col).enumerate() {
                    if vals[c_idx] > 0.5 {
                        chosen_p = Some(offset);
                        break;
                    }
                }
                if let Some(local_p) = chosen_p {
                    let p_idx = kept_indices[n][local_p];
                    cand.nurse_row_mut(n).copy_from_slice(&pools[n][p_idx].row);
                } else {
                    valid = false;
                    break;
                }
            }

            if valid && cand.recompute_totals(prob).is_ok() {
                mip_cost = mip_cost.min(cand.total_cost());
                polish_horizon_deterministic(&mut cand, prob);
                if cand.recompute_totals(prob).is_ok() && cand.total_cost() < state.total_cost() {
                    final_cost = cand.total_cost();
                    *state = cand;
                    improved = true;
                }
            }
        }
    }

    let exported_cols: Vec<Vec<Vec<Option<SlotAssign>>>> = (0..num_n)
        .map(|n| {
            kept_indices[n]
                .iter()
                .take(6)
                .map(|&p_idx| pools[n][p_idx].row.clone())
                .collect()
        })
        .collect();

    (
        CgResult {
            initial_cost,
            lp_bound,
            dive_cost,
            mip_cost,
            final_cost,
            cg_iters,
            total_columns,
            mip_status,
            improved,
        },
        exported_cols,
    )
}

fn price_unfixed_nurses(
    prob: &HorizonProblem,
    alpha: &[f64],
    pi: &[f64],
    fixed_col: &[Option<usize>],
    pools: &mut [Vec<NurseColumn>],
    seen_hashes: &mut [HashSet<u64>],
    diversity_salt: u64,
) -> usize {
    let candidates: Vec<(usize, Option<(Vec<Option<SlotAssign>>, u32, u64)>)> = (0..prob.num_nurses)
        .into_par_iter()
        .filter(|&n| fixed_col[n].is_none())
        .map(|n| {
            let mut scratch = RcspScratchHorizon::new(prob.total_days, prob.num_shifts);
            if let Some(row) = solve_nurse_horizon_rcsp_for_duals(
                n,
                pi,
                prob,
                &mut scratch,
                DUAL_SCALE,
                diversity_salt,
            ) {
                if let Some(cost) = eval_nurse_horizon(n, &row, prob) {
                    let rc = column_reduced_cost(&row, cost, alpha[n], pi, prob);
                    if rc < -1e-3 {
                        let h = hash_row(&row);
                        return (n, Some((row, cost, h)));
                    }
                }
            }
            (n, None)
        })
        .collect();

    let mut added = 0usize;
    for (n, cand) in candidates {
        if let Some((row, cost, h)) = cand {
            if seen_hashes[n].insert(h) {
                pools[n].push(NurseColumn { row, cost });
                added += 1;
            }
        }
    }
    added
}

/// Runs perturbed leave-one-out RCSP sweeps over `0..num_nurses` against `best_state`:
/// 1. `0.75x` & `1.35x` `S1` assignment weight perturbations
/// 2. `S1_over` Release Shadow (for slack `FullTime` nurses `worked < max_assignments`)
/// 3. Excess-Weekend Release Shadow (for nurses with `worked_weekends < max_working_weekends`)
/// 4. Violation-Day Tabu Perturbation (`+25` on penalized nurses' S4/streak-break days)
pub fn harvest_leave_one_out_columns(
    prob: &HorizonProblem,
    best_state: &HorizonState,
) -> Vec<Vec<Vec<Option<SlotAssign>>>> {
    let mut prob_lo = prob.clone();
    prob_lo.weights.assignments = ((prob.weights.assignments as f64) * 0.75).round() as i32;
    let mut prob_hi = prob.clone();
    prob_hi.weights.assignments = ((prob.weights.assignments as f64) * 1.35).round() as i32;

    let td = prob.total_days;
    let ns = prob.num_shifts;
    let num_n = prob.num_nurses;
    let num_slots = best_state.coverage.len();

    // Precompute nurse assignment & weekend counts
    let mut nurse_assign_slack = vec![0i32; num_n];
    let mut nurse_wend_slack = vec![0i32; num_n];
    for n in 0..num_n {
        let c = &prob.contracts[prob.nurse_contract[n]];
        let hist = prob.nurse_history[n];
        let mut a = hist.init_assignments;
        let mut wends = hist.init_working_weekends;
        for d in 0..td {
            if best_state.get(n, d).is_some() {
                a += 1;
            }
        }
        for w in 0..prob.num_weeks {
            let sat = w * 7 + 5;
            let sun = w * 7 + 6;
            if best_state.get(n, sat).is_some() || (sun < td && best_state.get(n, sun).is_some()) {
                wends += 1;
            }
        }
        nurse_assign_slack[n] = c.max_assignments as i32 - a as i32;
        nurse_wend_slack[n] = c.max_working_weekends as i32 - wends as i32;
    }

    // Pass 1 Shadow: subtract 1 on slots covered by S1_over nurses (clamping to opt_req - 1)
    let mut shadow_over_cov = best_state.coverage.clone();
    let mut over_slot_seen = vec![false; num_slots];
    for n in 0..num_n {
        if nurse_assign_slack[n] >= 0 {
            continue;
        }
        for d in 0..td {
            if let Some(a) = best_state.get(n, d) {
                let idx = prob.req_idx(d, a.shift as usize, a.skill as usize);
                over_slot_seen[idx] = true;
            }
        }
    }
    for idx in 0..num_slots {
        if over_slot_seen[idx] && prob.opt_req[idx] > 0 {
            shadow_over_cov[idx] = best_state.coverage[idx]
                .min(prob.opt_req[idx])
                .saturating_sub(1);
        }
    }

    // Pass 2 Shadow: subtract 1 on weekends worked by S6_max_wend > 0 nurses
    let mut shadow_wend_cov = best_state.coverage.clone();
    let mut wend_slot_seen = vec![false; num_slots];
    for n in 0..num_n {
        if nurse_wend_slack[n] >= 0 {
            continue;
        }
        for w in 0..prob.num_weeks {
            for dow in [5usize, 6usize] {
                let d = w * 7 + dow;
                if d < td {
                    if let Some(a) = best_state.get(n, d) {
                        let idx = prob.req_idx(d, a.shift as usize, a.skill as usize);
                        wend_slot_seen[idx] = true;
                    }
                }
            }
        }
    }
    for idx in 0..num_slots {
        if wend_slot_seen[idx] && prob.opt_req[idx] > 0 {
            shadow_wend_cov[idx] = best_state.coverage[idx]
                .min(prob.opt_req[idx])
                .saturating_sub(1);
        }
    }

    // Pass 3 Tabu: +25 penalty on penalized nurses' preference-violating or streak-edge worked days
    let mut prob_tabu = prob.clone();
    for n in 0..num_n {
        if best_state.nurse_penalties[n] == 0 {
            continue;
        }
        let mut perturbed = false;
        for d in 0..td {
            if let Some(a) = best_state.get(n, d) {
                let p_idx = prob.pref_idx(n, d, a.shift as usize);
                if prob_tabu.pref_penalty[p_idx] > 0 {
                    prob_tabu.pref_penalty[p_idx] = prob_tabu.pref_penalty[p_idx].saturating_add(25);
                    perturbed = true;
                }
            }
        }
        if !perturbed {
            for d in 0..td {
                if let Some(a) = best_state.get(n, d) {
                    let is_edge = (d == 0 || best_state.get(n, d - 1).is_none())
                        || (d + 1 == td || best_state.get(n, d + 1).is_none());
                    if is_edge {
                        let p_idx = prob.pref_idx(n, d, a.shift as usize);
                        prob_tabu.pref_penalty[p_idx] =
                            prob_tabu.pref_penalty[p_idx].saturating_add(25);
                    }
                }
            }
        }
    }

    // Pass 4 Block-Ban & C0-Fill: collect contiguous work blocks [d1..=d2] and exact (d, s) pairs of S1_over nurses
    let mut nurse_blocks: Vec<Vec<(usize, usize)>> = vec![Vec::new(); num_n];
    let mut ds_block_freq: std::collections::HashMap<Vec<(usize, usize)>, usize> =
        std::collections::HashMap::new();
    for n in 0..num_n {
        if nurse_assign_slack[n] >= 0 {
            continue;
        }
        let mut d = 0;
        while d < td {
            if let Some(a0) = best_state.get(n, d) {
                let l = d;
                let mut ds_pairs = vec![(d, a0.shift as usize)];
                while d + 1 < td {
                    if let Some(an) = best_state.get(n, d + 1) {
                        d += 1;
                        ds_pairs.push((d, an.shift as usize));
                    } else {
                        break;
                    }
                }
                nurse_blocks[n].push((l, d));
                *ds_block_freq.entry(ds_pairs).or_insert(0) += 1;
            }
            d += 1;
        }
    }
    let mut top_over_blocks: Vec<(Vec<(usize, usize)>, usize)> = ds_block_freq.into_iter().collect();
    top_over_blocks.sort_by(|a, b| b.1.cmp(&a.1).then_with(|| a.0.cmp(&b.0)));
    let fill_patterns: Vec<Vec<(usize, usize)>> = top_over_blocks
        .into_iter()
        .take(20)
        .map(|(pat, _)| pat)
        .collect();

    let subtract_nurse = |base: &[u16], n: usize| -> Vec<u16> {
        let mut cov = base.to_vec();
        for d in 0..td {
            if let Some(a) = best_state.get(n, d) {
                let idx = prob.req_idx(d, a.shift as usize, a.skill as usize);
                cov[idx] = cov[idx].saturating_sub(1);
            }
        }
        cov
    };

    (0..num_n)
        .into_par_iter()
        .map(|n| {
            let res_cov = subtract_nurse(&best_state.coverage, n);
            let mut scratch = RcspScratchHorizon::new(td, ns);
            let mut cols = Vec::with_capacity(8);
            if let Some(r_lo) = solve_nurse_horizon_rcsp(n, &res_cov, &prob_lo, &mut scratch) {
                cols.push(r_lo);
            }
            if let Some(r_hi) = solve_nurse_horizon_rcsp(n, &res_cov, &prob_hi, &mut scratch) {
                cols.push(r_hi);
            }
            if nurse_assign_slack[n] < 0 {
                let mut ds_bias = vec![0i64; td * ns];
                for &(d1, d2) in &nurse_blocks[n] {
                    ds_bias.fill(0);
                    for d in d1..=d2 {
                        for s in 0..ns {
                            ds_bias[d * ns + s] = 50_000;
                        }
                    }
                    if let Some(r_ban) = solve_nurse_horizon_rcsp_with_ds_bias(
                        n,
                        &res_cov,
                        prob,
                        &mut scratch,
                        &ds_bias,
                    ) {
                        cols.push(r_ban);
                    }
                }
            }
            if nurse_assign_slack[n] > 0 {
                let s_over = subtract_nurse(&shadow_over_cov, n);
                if let Some(r_ov) = solve_nurse_horizon_rcsp(n, &s_over, prob, &mut scratch) {
                    cols.push(r_ov);
                }
                let mut ds_bias = vec![0i64; td * ns];
                for pat in &fill_patterns {
                    ds_bias.fill(0);
                    for &(d, s) in pat {
                        ds_bias[d * ns + s] = -32;
                    }
                    if let Some(r_fill) = solve_nurse_horizon_rcsp_with_ds_bias(
                        n,
                        &s_over,
                        prob,
                        &mut scratch,
                        &ds_bias,
                    ) {
                        cols.push(r_fill);
                    }
                }
            }
            if nurse_wend_slack[n] > 0 {
                let s_wend = subtract_nurse(&shadow_wend_cov, n);
                if let Some(r_wd) = solve_nurse_horizon_rcsp(n, &s_wend, prob, &mut scratch) {
                    cols.push(r_wd);
                }
            }
            if best_state.nurse_penalties[n] > 0 {
                if let Some(r_tb) = solve_nurse_horizon_rcsp(n, &res_cov, &prob_tabu, &mut scratch)
                {
                    cols.push(r_tb);
                }
            }
            cols
        })
        .collect()
}

/// Solves an exact Set-Partitioning MIP over the union of distinct nurse schedules from multiple
/// ALNS elite trajectories (`elites[0]` must be the best incumbent used for warm-starting).
pub fn solve_elite_union_mip(
    prob: &HorizonProblem,
    elites: &[HorizonState],
    time_limit_ms: u64,
) -> Option<(HorizonState, usize, String)> {
    solve_elite_union_mip_with_extra(prob, elites, &[], time_limit_ms)
}

/// Solves an exact Set-Partitioning MIP over `elites` plus per-nurse `extra_cols`
/// (e.g. from 2-pass perturbed leave-one-out RCSP sweeps).
pub fn solve_elite_union_mip_with_extra(
    prob: &HorizonProblem,
    elites: &[HorizonState],
    extra_cols: &[Vec<Vec<Option<SlotAssign>>>],
    time_limit_ms: u64,
) -> Option<(HorizonState, usize, String)> {
    if elites.is_empty() {
        return None;
    }
    let num_n = prob.num_nurses;
    let td = prob.total_days;
    let ns = prob.num_shifts;
    let nk = prob.num_skills;
    let num_slots = td * ns * nk;
    let opt_w = prob.weights.optimal_coverage as f64;

    let mut min_slots: Vec<(usize, u16)> = Vec::new();
    let mut slot_to_min = vec![usize::MAX; num_slots];
    let mut opt_slots: Vec<(usize, u16)> = Vec::new();
    let mut slot_to_opt = vec![usize::MAX; num_slots];
    for idx in 0..num_slots {
        if prob.min_req[idx] > 0 {
            slot_to_min[idx] = min_slots.len();
            min_slots.push((idx, prob.min_req[idx]));
        }
        if prob.opt_req[idx] > 0 {
            slot_to_opt[idx] = opt_slots.len();
            opt_slots.push((idx, prob.opt_req[idx]));
        }
    }

    let mut multi_masks: Vec<u32> = Vec::new();
    let mut nurse_mask_idx: Vec<usize> = vec![usize::MAX; num_n];
    let mut single_skill: Vec<usize> = vec![0; num_n];
    for n in 0..num_n {
        let mask = prob.nurse_skills_mask[n];
        if mask.count_ones() > 1 {
            let pos = multi_masks.iter().position(|&m| m == mask).unwrap_or_else(|| {
                multi_masks.push(mask);
                multi_masks.len() - 1
            });
            nurse_mask_idx[n] = pos;
        } else {
            single_skill[n] = prob.nurse_primary_skill[n] as usize;
        }
    }

    let mut pools: Vec<Vec<NurseColumn>> = vec![Vec::new(); num_n];
    let mut seen: Vec<HashSet<u64>> = vec![HashSet::new(); num_n];
    // 1. elites[0] first so col[0] is always the warm-start incumbent
    for n in 0..num_n {
        let row = elites[0].nurse_row(n).to_vec();
        let h = hash_row(&row);
        if seen[n].insert(h) {
            if let Some(cost) = eval_nurse_horizon(n, &row, prob) {
                pools[n].push(NurseColumn { row, cost });
            }
        }
    }
    // 2. Non-evictable extra_cols (Phase-1 LP basis + bridge + LOO columns)
    if extra_cols.len() == num_n {
        for n in 0..num_n {
            for row in &extra_cols[n] {
                let h = hash_row(row);
                if seen[n].insert(h) {
                    if let Some(cost) = eval_nurse_horizon(n, row, prob) {
                        pools[n].push(NurseColumn {
                            row: row.clone(),
                            cost,
                        });
                    }
                }
            }
        }
    }
    // 3. Fill remaining capacity from elites[1..]
    let max_per_nurse = if time_limit_ms >= 5_000 { 16 } else { 12 };
    for st in elites.iter().skip(1) {
        for n in 0..num_n {
            if pools[n].len() >= max_per_nurse {
                continue;
            }
            let row = st.nurse_row(n).to_vec();
            let h = hash_row(&row);
            if seen[n].insert(h) {
                if let Some(cost) = eval_nurse_horizon(n, &row, prob) {
                    pools[n].push(NurseColumn { row, cost });
                }
            }
        }
    }
    let total_cols: usize = pools.iter().map(|p| p.len()).sum();
    if total_cols <= num_n {
        return None;
    }

    let mut cell_used = vec![false; multi_masks.len() * td * ns];
    for n in 0..num_n {
        let m_group = nurse_mask_idx[n];
        if m_group == usize::MAX {
            continue;
        }
        for col in &pools[n] {
            for (d, cell) in col.row.iter().enumerate() {
                if let Some(a) = cell {
                    cell_used[(m_group * td + d) * ns + a.shift as usize] = true;
                }
            }
        }
    }

    let mut mip_pb = ColProblem::default();
    let mut nurse_rows: Vec<Row> = Vec::with_capacity(num_n);
    for _ in 0..num_n {
        nurse_rows.push(mip_pb.add_row(1.0..=1.0));
    }
    let mut min_rows: Vec<Row> = Vec::with_capacity(min_slots.len());
    for &(_idx, min_r) in &min_slots {
        min_rows.push(mip_pb.add_row((min_r as f64)..));
    }
    let mut opt_rows: Vec<Row> = Vec::with_capacity(opt_slots.len());
    for &(_idx, opt_r) in &opt_slots {
        opt_rows.push(mip_pb.add_row((opt_r as f64)..));
    }
    let mut agg_link_rows: Vec<Option<Row>> = vec![None; multi_masks.len() * td * ns];
    for idx in 0..cell_used.len() {
        if cell_used[idx] {
            agg_link_rows[idx] = Some(mip_pb.add_row(0.0..=0.0));
        }
    }

    let mut col_ranges: Vec<(usize, usize)> = Vec::with_capacity(num_n);
    let mut warm_cols: Vec<f64> = Vec::new();
    for n in 0..num_n {
        let nr = nurse_rows[n];
        let m_group = nurse_mask_idx[n];
        let start_col = mip_pb.num_cols();
        for (p_idx, col) in pools[n].iter().enumerate() {
            let mut factors = Vec::with_capacity(td * 2 + 1);
            factors.push((nr, 1.0));
            for (d, cell) in col.row.iter().enumerate() {
                if let Some(a) = cell {
                    let s = a.shift as usize;
                    if m_group != usize::MAX {
                        if let Some(l_row) = agg_link_rows[(m_group * td + d) * ns + s] {
                            factors.push((l_row, -1.0));
                        }
                    } else {
                        let slot = prob.req_idx(d, s, single_skill[n]);
                        let m_idx = slot_to_min[slot];
                        if m_idx != usize::MAX {
                            factors.push((min_rows[m_idx], 1.0));
                        }
                        let o_idx = slot_to_opt[slot];
                        if o_idx != usize::MAX {
                            factors.push((opt_rows[o_idx], 1.0));
                        }
                    }
                }
            }
            mip_pb.add_integer_column(col.cost as f64, 0.0..=1.0, &factors);
            warm_cols.push(if p_idx == 0 { 1.0 } else { 0.0 });
        }
        col_ranges.push((start_col, mip_pb.num_cols()));
    }

    for (m_group, &mask) in multi_masks.iter().enumerate() {
        for d in 0..td {
            for s in 0..ns {
                let Some(l_row) = agg_link_rows[(m_group * td + d) * ns + s] else {
                    continue;
                };
                for k in 0..nk {
                    if (mask & (1u32 << k)) == 0 {
                        continue;
                    }
                    let mut z_factors = Vec::with_capacity(3);
                    z_factors.push((l_row, 1.0));
                    let slot = prob.req_idx(d, s, k);
                    let m_idx = slot_to_min[slot];
                    if m_idx != usize::MAX {
                        z_factors.push((min_rows[m_idx], 1.0));
                    }
                    let o_idx = slot_to_opt[slot];
                    if o_idx != usize::MAX {
                        z_factors.push((opt_rows[o_idx], 1.0));
                    }
                    mip_pb.add_integer_column(0.0, 0.0.., &z_factors);
                    let z_w = (0..num_n)
                        .filter(|&n| {
                            nurse_mask_idx[n] == m_group
                                && elites[0].get(n, d).map_or(false, |a| {
                                    a.shift as usize == s && a.skill as usize == k
                                })
                        })
                        .count() as f64;
                    warm_cols.push(z_w);
                }
            }
        }
    }

    for (o_idx, &(slot_idx, opt_r)) in opt_slots.iter().enumerate() {
        mip_pb.add_column(opt_w, 0.0.., &[(opt_rows[o_idx], 1.0)]);
        warm_cols.push(opt_r.saturating_sub(elites[0].coverage[slot_idx]) as f64);
    }

    let mut model = Model::new(mip_pb);
    model.make_quiet();
    model.set_option("threads", 1);
    model.set_option("time_limit", (time_limit_ms as f64) / 1000.0);
    model.set_option("mip_rel_gap", 0.0);
    model.set_sense(Sense::Minimise);
    let _ = model.try_set_solution(Some(&warm_cols), None, None, None);
    let solved = model.solve();
    let status_str = format!("{:?}", solved.status());

    if !matches!(
        solved.status(),
        HighsModelStatus::Optimal
            | HighsModelStatus::ReachedTimeLimit
            | HighsModelStatus::ReachedIterationLimit
            | HighsModelStatus::ObjectiveBound
            | HighsModelStatus::ObjectiveTarget
    ) {
        return None;
    }

    let sol = solved.get_solution();
    let vals = sol.columns();
    if vals.len() < col_ranges.last().map(|r| r.1).unwrap_or(0) {
        return None;
    }

    let mut cand = elites[0].clone();
    for n in 0..num_n {
        let (s_col, e_col) = col_ranges[n];
        let chosen_p = (s_col..e_col).position(|c_idx| vals[c_idx] > 0.5)?;
        cand.nurse_row_mut(n).copy_from_slice(&pools[n][chosen_p].row);
    }
    cand.coverage.fill(0);
    for n in 0..num_n {
        for d in 0..td {
            if let Some(a) = cand.get(n, d) {
                cand.coverage[prob.req_idx(d, a.shift as usize, a.skill as usize)] += 1;
            }
        }
    }
    for d in 0..td {
        for s in 0..ns {
            if !reassign_day_shift_skills_exact_pub(&mut cand, prob, d, s) {
                return None;
            }
        }
    }
    polish_horizon_deterministic(&mut cand, prob);
    if cand.recompute_totals(prob).is_ok() && cand.total_cost() < elites[0].total_cost() {
        Some((cand, total_cols, status_str))
    } else {
        None
    }
}

/// Unfrozen 28-day dual-guided Bridge Column Generation (`ArcMask::Free` across all 28 days).
/// Computes live residual potentials from `best_state`: `-12.0` Off release bonus on days where
/// `S1_over` / penalized nurses work above `min_req`, and `-12.0` work absorption bonus on
/// `(d, s)` slots with `S8` deficits or slack `C0` (`FullTime`) capacity, pricing `6` Pareto
/// schedules per nurse for `solve_elite_union_mip_with_extra`.
pub fn generate_bridge_columns_28d(
    prob: &HorizonProblem,
    best_state: &HorizonState,
    ds_duals: &[Vec<f64>],
) -> Vec<Vec<Vec<Option<SlotAssign>>>> {
    let num_n = prob.num_nurses;
    let td = prob.total_days;
    let ns = prob.num_shifts;
    let nk = prob.num_skills;
    let free_masks = vec![[ArcMask::Free; 4]; td];

    let mut slot_opt_def = vec![false; td * ns];
    for d in 0..td {
        for s in 0..ns {
            for k in 0..nk {
                let slot = prob.req_idx(d, s, k);
                if best_state.coverage[slot] < prob.opt_req[slot] {
                    slot_opt_def[d * ns + s] = true;
                    break;
                }
            }
        }
    }

    let mut s6_over = vec![false; num_n];
    let mut s6_slack = vec![false; num_n];
    let mut s6_over_wend_mask = vec![0u32; prob.num_weeks * ns];
    for n in 0..num_n {
        let c = &prob.contracts[prob.nurse_contract[n]];
        let wends = prob.nurse_history[n].init_working_weekends
            + (0..prob.num_weeks)
                .filter(|&w| {
                    best_state.get(n, w * 7 + 5).is_some()
                        || best_state.get(n, w * 7 + 6).is_some()
                })
                .count() as u16;
        if wends > c.max_working_weekends {
            s6_over[n] = true;
            for w in 0..prob.num_weeks {
                for d_off in [5usize, 6] {
                    if let Some(a) = best_state.get(n, w * 7 + d_off) {
                        s6_over_wend_mask[w * ns + a.shift as usize] |= prob.nurse_skills_mask[n];
                    }
                }
            }
        } else if wends < c.max_working_weekends {
            s6_slack[n] = true;
        }
    }

    (0..num_n)
        .into_par_iter()
        .map(|n| {
            let c = &prob.contracts[prob.nurse_contract[n]];
            let worked = prob.nurse_history[n].init_assignments as usize
                + best_state.nurse_row(n).iter().filter(|a| a.is_some()).count();
            let is_over = worked > c.max_assignments as usize;
            let is_slack_c0 = c.max_assignments >= 20 && worked < c.max_assignments as usize;
            let has_pen = best_state.nurse_penalties[n] > 0;

            let mut off_bonus = vec![0.0f64; td];
            let mut residual_bias = vec![[0.0f64; 4]; td];
            for d in 0..td {
                let is_wend = (d % 7) >= 5;
                if let Some(a) = best_state.get(n, d) {
                    let slot = prob.req_idx(d, a.shift as usize, a.skill as usize);
                    if is_wend && s6_over[n] {
                        off_bonus[d] = -25.0;
                    } else if is_over || has_pen || best_state.coverage[slot] > prob.min_req[slot] {
                        off_bonus[d] = -12.0;
                    }
                }
                for s in 0..ns.min(4) {
                    if is_wend
                        && s6_slack[n]
                        && best_state.get(n, d).is_none()
                        && (s6_over_wend_mask[(d / 7) * ns + s] & prob.nurse_skills_mask[n]) != 0
                    {
                        residual_bias[d][s] = -25.0;
                    } else if slot_opt_def[d * ns + s]
                        || (is_slack_c0 && best_state.get(n, d).is_none())
                    {
                        residual_bias[d][s] = -12.0;
                    }
                }
            }

            let duals = ds_duals
                .get(n)
                .map(|v| v.as_slice())
                .unwrap_or(&[]);
            if duals.len() < td * ns {
                return Vec::new();
            }
            let mut scratch = RcspScratchHorizon::new(td, ns);
            solve_nurse_rcsp_with_context(
                n,
                duals,
                &residual_bias,
                &off_bonus,
                &free_masks,
                prob,
                &mut scratch,
                DUAL_SCALE,
                6,
            )
        })
        .collect()
}

/// 28-Day LP-Guided Sub-Fleet Exact Set-Partitioning MIP (`K ~ 20` coupled nurses across all 28 days).
/// Freezes the remaining `N - K` nurses to `state`, keeping zero big-M rows and `z_{m_group, d, s, k}`
/// skill routing so HiGHS solves full-horizon Week 1 <-> Week 4 and 4-weekend transfers to `Optimal`.
fn solve_subfleet_28d_exact_mip(
    prob: &HorizonProblem,
    state: &mut HorizonState,
    subset: &[usize],
    lp_active_cols: &[Vec<Vec<Option<SlotAssign>>>],
    bridge_cols: &[Vec<Vec<Option<SlotAssign>>>],
    elites: &[HorizonState],
    time_limit_ms: u64,
) -> Option<(HorizonState, String)> {
    let num_n = prob.num_nurses;
    let td = prob.total_days;
    let ns = prob.num_shifts;
    let nk = prob.num_skills;
    let k_len = subset.len();
    if k_len < 2 || time_limit_ms < 150 {
        return None;
    }

    let mut in_sub = vec![false; num_n];
    for &n in subset {
        in_sub[n] = true;
    }

    let num_slots = td * ns * nk;
    let mut fixed_cov = vec![0u16; num_slots];
    for n in 0..num_n {
        if in_sub[n] {
            continue;
        }
        for d in 0..td {
            if let Some(a) = state.get(n, d) {
                fixed_cov[prob.req_idx(d, a.shift as usize, a.skill as usize)] += 1;
            }
        }
    }

    let mut min_slots: Vec<(usize, u16)> = Vec::new();
    let mut slot_to_min = vec![usize::MAX; num_slots];
    let mut opt_slots: Vec<(usize, u16)> = Vec::new();
    let mut slot_to_opt = vec![usize::MAX; num_slots];
    for idx in 0..num_slots {
        let r_min = prob.min_req[idx].saturating_sub(fixed_cov[idx]);
        if r_min > 0 {
            slot_to_min[idx] = min_slots.len();
            min_slots.push((idx, r_min));
        }
        let r_opt = prob.opt_req[idx].saturating_sub(fixed_cov[idx]);
        if r_opt > 0 {
            slot_to_opt[idx] = opt_slots.len();
            opt_slots.push((idx, r_opt));
        }
    }

    let mut multi_masks: Vec<u32> = Vec::new();
    let mut sub_mask_idx: Vec<usize> = vec![usize::MAX; k_len];
    let mut sub_single_skill: Vec<usize> = vec![0; k_len];
    for (si, &n) in subset.iter().enumerate() {
        let mask = prob.nurse_skills_mask[n];
        if mask.count_ones() > 1 {
            let pos = multi_masks.iter().position(|&m| m == mask).unwrap_or_else(|| {
                multi_masks.push(mask);
                multi_masks.len() - 1
            });
            sub_mask_idx[si] = pos;
        } else {
            sub_single_skill[si] = prob.nurse_primary_skill[n] as usize;
        }
    }

    let mut pools: Vec<Vec<NurseColumn>> = vec![Vec::new(); k_len];
    let mut sh_seens: Vec<HashSet<u64>> = vec![HashSet::with_capacity(32); k_len];
    for (si, &n) in subset.iter().enumerate() {
        let base_row = state.nurse_row(n).to_vec();
        sh_seens[si].insert(hash_shift_row(&to_shift_row(&base_row)));
        let base_c = eval_nurse_horizon(n, &base_row, prob).unwrap_or(state.nurse_penalties[n]);
        pools[si].push(NurseColumn {
            row: base_row,
            cost: base_c,
        });

        for row in lp_active_cols.get(n).into_iter().flatten().take(8) {
            if sh_seens[si].insert(hash_shift_row(&to_shift_row(row))) {
                if let Some(c) = eval_nurse_horizon(n, row, prob) {
                    pools[si].push(NurseColumn {
                        row: row.clone(),
                        cost: c,
                    });
                }
            }
        }
        for row in bridge_cols.get(n).into_iter().flatten().take(8) {
            if sh_seens[si].insert(hash_shift_row(&to_shift_row(row))) {
                if let Some(c) = eval_nurse_horizon(n, row, prob) {
                    pools[si].push(NurseColumn {
                        row: row.clone(),
                        cost: c,
                    });
                }
            }
        }
        for st in elites.iter().take(6) {
            let row = st.nurse_row(n).to_vec();
            if sh_seens[si].insert(hash_shift_row(&to_shift_row(&row))) {
                if let Some(c) = eval_nurse_horizon(n, &row, prob) {
                    pools[si].push(NurseColumn { row, cost: c });
                }
            }
        }
    }

    let opt_w = prob.weights.optimal_coverage as f64;
    let zero_bias = vec![[0.0f64; 4]; td];
    let zero_off = vec![0.0f64; td];
    let free_masks = vec![[ArcMask::Free; 4]; td];

    // 2 rounds of 28-day LP dual pricing on the K-nurse subfleet
    for _lp_round in 0..2usize {
        let mut cell_used_lp = vec![false; multi_masks.len() * td * ns];
        for (si, cols) in pools.iter().enumerate() {
            let m_group = sub_mask_idx[si];
            if m_group == usize::MAX {
                continue;
            }
            for col in cols {
                for (d, cell) in col.row.iter().enumerate() {
                    if let Some(a) = cell {
                        cell_used_lp[(m_group * td + d) * ns + a.shift as usize] = true;
                    }
                }
            }
        }

        let mut lp_pb = ColProblem::default();
        let mut lp_n_rows: Vec<Row> = Vec::with_capacity(k_len);
        for _ in 0..k_len {
            lp_n_rows.push(lp_pb.add_row(1.0..=1.0));
        }
        let lp_min_base = k_len;
        let mut lp_min_rows: Vec<Row> = Vec::with_capacity(min_slots.len());
        for &(_idx, min_r) in &min_slots {
            lp_min_rows.push(lp_pb.add_row((min_r as f64)..));
        }
        let lp_opt_base = lp_min_base + min_slots.len();
        let mut lp_opt_rows: Vec<Row> = Vec::with_capacity(opt_slots.len());
        for &(_idx, opt_r) in &opt_slots {
            lp_opt_rows.push(lp_pb.add_row((opt_r as f64)..));
        }
        let lp_link_base = lp_opt_base + opt_slots.len();
        let mut lp_link_rows: Vec<Row> = Vec::new();
        let mut lp_link_idx = vec![usize::MAX; multi_masks.len() * td * ns];
        for idx in 0..cell_used_lp.len() {
            if cell_used_lp[idx] {
                lp_link_idx[idx] = lp_link_base + lp_link_rows.len();
                lp_link_rows.push(lp_pb.add_row(0.0..=0.0));
            }
        }

        for si in 0..k_len {
            let nr = lp_n_rows[si];
            let m_group = sub_mask_idx[si];
            for col in &pools[si] {
                let mut factors = Vec::with_capacity(td * 2 + 1);
                factors.push((nr, 1.0));
                for (d, cell) in col.row.iter().enumerate() {
                    if let Some(a) = cell {
                        let s = a.shift as usize;
                        if m_group != usize::MAX {
                            let raw = lp_link_idx[(m_group * td + d) * ns + s];
                            if raw != usize::MAX {
                                factors.push((lp_link_rows[raw - lp_link_base], -1.0));
                            }
                        } else {
                            let slot = prob.req_idx(d, s, sub_single_skill[si]);
                            let m_idx = slot_to_min[slot];
                            if m_idx != usize::MAX {
                                factors.push((lp_min_rows[m_idx], 1.0));
                            }
                            let o_idx = slot_to_opt[slot];
                            if o_idx != usize::MAX {
                                factors.push((lp_opt_rows[o_idx], 1.0));
                            }
                        }
                    }
                }
                lp_pb.add_column(col.cost as f64, 0.0..=1.0, &factors);
            }
        }
        for (m_group, &mask) in multi_masks.iter().enumerate() {
            for d in 0..td {
                for s in 0..ns {
                    let raw = lp_link_idx[(m_group * td + d) * ns + s];
                    if raw == usize::MAX {
                        continue;
                    }
                    let l_row = lp_link_rows[raw - lp_link_base];
                    for k in 0..nk {
                        if (mask & (1u32 << k)) == 0 {
                            continue;
                        }
                        let mut z_factors = Vec::with_capacity(3);
                        z_factors.push((l_row, 1.0));
                        let slot = prob.req_idx(d, s, k);
                        let m_idx = slot_to_min[slot];
                        if m_idx != usize::MAX {
                            z_factors.push((lp_min_rows[m_idx], 1.0));
                        }
                        let o_idx = slot_to_opt[slot];
                        if o_idx != usize::MAX {
                            z_factors.push((lp_opt_rows[o_idx], 1.0));
                        }
                        lp_pb.add_column(0.0, 0.0.., &z_factors);
                    }
                }
            }
        }
        for o_idx in 0..opt_slots.len() {
            lp_pb.add_column(opt_w, 0.0.., &[(lp_opt_rows[o_idx], 1.0)]);
        }

        let mut lp_model = Model::new(lp_pb);
        lp_model.make_quiet();
        lp_model.set_option("threads", 1);
        lp_model.set_sense(Sense::Minimise);
        let lp_solved = lp_model.solve();
        if lp_solved.status() != HighsModelStatus::Optimal {
            break;
        }
        let duals = lp_solved.get_solution().dual_rows().to_vec();
        let mut sub_pi = vec![0.0f64; num_slots];
        for (m_idx, &(slot_idx, _)) in min_slots.iter().enumerate() {
            sub_pi[slot_idx] += duals[lp_min_base + m_idx].max(0.0);
        }
        for (o_idx, &(slot_idx, _)) in opt_slots.iter().enumerate() {
            sub_pi[slot_idx] += duals[lp_opt_base + o_idx].max(0.0);
        }

        let sub_ds_duals: Vec<Vec<f64>> = (0..k_len)
            .map(|si| {
                let mut v = vec![0.0f64; td * ns];
                let m_group = sub_mask_idx[si];
                for d in 0..td {
                    for s in 0..ns {
                        if m_group != usize::MAX {
                            let raw = lp_link_idx[(m_group * td + d) * ns + s];
                            if raw != usize::MAX {
                                v[d * ns + s] = (-duals[raw]).max(0.0);
                            }
                        } else {
                            v[d * ns + s] = sub_pi[prob.req_idx(d, s, sub_single_skill[si])];
                        }
                    }
                }
                v
            })
            .collect();

        let priced: Vec<Vec<Vec<Option<SlotAssign>>>> = (0..k_len)
            .into_par_iter()
            .map(|si| {
                let mut scratch = RcspScratchHorizon::new(td, ns);
                solve_nurse_rcsp_with_context(
                    subset[si],
                    &sub_ds_duals[si],
                    &zero_bias,
                    &zero_off,
                    &free_masks,
                    prob,
                    &mut scratch,
                    DUAL_SCALE,
                    6,
                )
            })
            .collect();

        let mut added = 0usize;
        for si in 0..k_len {
            let n = subset[si];
            for row in &priced[si] {
                if sh_seens[si].insert(hash_shift_row(&to_shift_row(row))) {
                    if let Some(c) = eval_nurse_horizon(n, row, prob) {
                        pools[si].push(NurseColumn {
                            row: row.clone(),
                            cost: c,
                        });
                        added += 1;
                    }
                }
            }
        }
        if added == 0 {
            break;
        }
    }

    let mut cell_used = vec![false; multi_masks.len() * td * ns];
    for (si, cols) in pools.iter().enumerate() {
        let m_group = sub_mask_idx[si];
        if m_group == usize::MAX {
            continue;
        }
        for col in cols {
            for (d, cell) in col.row.iter().enumerate() {
                if let Some(a) = cell {
                    cell_used[(m_group * td + d) * ns + a.shift as usize] = true;
                }
            }
        }
    }
    let mut mip_pb = ColProblem::default();
    let mut nurse_rows: Vec<Row> = Vec::with_capacity(k_len);
    for _ in 0..k_len {
        nurse_rows.push(mip_pb.add_row(1.0..=1.0));
    }
    let mut min_rows: Vec<Row> = Vec::with_capacity(min_slots.len());
    for &(_idx, min_r) in &min_slots {
        min_rows.push(mip_pb.add_row((min_r as f64)..));
    }
    let mut opt_rows: Vec<Row> = Vec::with_capacity(opt_slots.len());
    for &(_idx, opt_r) in &opt_slots {
        opt_rows.push(mip_pb.add_row((opt_r as f64)..));
    }
    let mut agg_link_rows: Vec<Option<Row>> = vec![None; multi_masks.len() * td * ns];
    for idx in 0..cell_used.len() {
        if cell_used[idx] {
            agg_link_rows[idx] = Some(mip_pb.add_row(0.0..=0.0));
        }
    }

    let mut col_ranges: Vec<(usize, usize)> = Vec::with_capacity(k_len);
    let mut warm_cols: Vec<f64> = Vec::new();
    for si in 0..k_len {
        let nr = nurse_rows[si];
        let m_group = sub_mask_idx[si];
        let s_col = mip_pb.num_cols();
        for (p_idx, col) in pools[si].iter().enumerate() {
            let mut factors = Vec::with_capacity(td * 2 + 1);
            factors.push((nr, 1.0));
            for (d, cell) in col.row.iter().enumerate() {
                if let Some(a) = cell {
                    let s = a.shift as usize;
                    if m_group != usize::MAX {
                        if let Some(l_row) = agg_link_rows[(m_group * td + d) * ns + s] {
                            factors.push((l_row, -1.0));
                        }
                    } else {
                        let slot = prob.req_idx(d, s, sub_single_skill[si]);
                        let m_idx = slot_to_min[slot];
                        if m_idx != usize::MAX {
                            factors.push((min_rows[m_idx], 1.0));
                        }
                        let o_idx = slot_to_opt[slot];
                        if o_idx != usize::MAX {
                            factors.push((opt_rows[o_idx], 1.0));
                        }
                    }
                }
            }
            mip_pb.add_integer_column(col.cost as f64, 0.0..=1.0, &factors);
            warm_cols.push(if p_idx == 0 { 1.0 } else { 0.0 });
        }
        col_ranges.push((s_col, mip_pb.num_cols()));
    }

    for (m_group, &mask) in multi_masks.iter().enumerate() {
        for d in 0..td {
            for s in 0..ns {
                let Some(l_row) = agg_link_rows[(m_group * td + d) * ns + s] else {
                    continue;
                };
                for k in 0..nk {
                    if (mask & (1u32 << k)) == 0 {
                        continue;
                    }
                    let mut z_factors = Vec::with_capacity(3);
                    z_factors.push((l_row, 1.0));
                    let slot = prob.req_idx(d, s, k);
                    let m_idx = slot_to_min[slot];
                    if m_idx != usize::MAX {
                        z_factors.push((min_rows[m_idx], 1.0));
                    }
                    let o_idx = slot_to_opt[slot];
                    if o_idx != usize::MAX {
                        z_factors.push((opt_rows[o_idx], 1.0));
                    }
                    mip_pb.add_integer_column(0.0, 0.0.., &z_factors);
                    let z_w = (0..k_len)
                        .filter(|&si| {
                            sub_mask_idx[si] == m_group
                                && state.get(subset[si], d).map_or(false, |a| {
                                    a.shift as usize == s && a.skill as usize == k
                                })
                        })
                        .count() as f64;
                    warm_cols.push(z_w);
                }
            }
        }
    }
    for (o_idx, &(slot_idx, opt_r)) in opt_slots.iter().enumerate() {
        mip_pb.add_column(opt_w, 0.0.., &[(opt_rows[o_idx], 1.0)]);
        let sub_cov = state.coverage[slot_idx].saturating_sub(fixed_cov[slot_idx]);
        warm_cols.push(opt_r.saturating_sub(sub_cov) as f64);
    }

    let mut model = Model::new(mip_pb);
    model.make_quiet();
    model.set_option("threads", 1);
    model.set_option("time_limit", (time_limit_ms as f64) / 1000.0);
    model.set_option("mip_rel_gap", 0.0);
    model.set_sense(Sense::Minimise);
    let _ = model.try_set_solution(Some(&warm_cols), None, None, None);
    let solved = model.solve();
    let status_str = format!("{:?}", solved.status());

    if !matches!(
        solved.status(),
        HighsModelStatus::Optimal
            | HighsModelStatus::ReachedTimeLimit
            | HighsModelStatus::ReachedIterationLimit
            | HighsModelStatus::ObjectiveBound
            | HighsModelStatus::ObjectiveTarget
    ) {
        return None;
    }

    let sol = solved.get_solution();
    let vals = sol.columns();
    if vals.len() < col_ranges.last().map(|r| r.1).unwrap_or(0) {
        return None;
    }

    let mut cand = state.clone();
    for (si, &n) in subset.iter().enumerate() {
        let (s_col, e_col) = col_ranges[si];
        let chosen_p = (s_col..e_col).position(|c_idx| vals[c_idx] > 0.5)?;
        cand.nurse_row_mut(n).copy_from_slice(&pools[si][chosen_p].row);
    }
    cand.coverage.fill(0);
    for n in 0..num_n {
        for d in 0..td {
            if let Some(a) = cand.get(n, d) {
                cand.coverage[prob.req_idx(d, a.shift as usize, a.skill as usize)] += 1;
            }
        }
    }
    for d in 0..td {
        for s in 0..ns {
            if !reassign_day_shift_skills_exact_pub(&mut cand, prob, d, s) {
                return None;
            }
        }
    }
    polish_horizon_deterministic(&mut cand, prob);
    if cand.recompute_totals(prob).is_ok() && cand.total_cost() < state.total_cost() {
        *state = cand.clone();
        Some((cand, status_str))
    } else {
        None
    }
}

/// Short-Depth Ryan-Foster Branch-and-Price (`depth <= 3`, up to 7 nodes, 4 warm 28d RCSP re-pricing
/// sweeps per node) branching on the most fractional `(nurse, day, shift)` arc via `ArcMask::Required`
/// and `ArcMask::Forbidden` to synthesize compensating discrete columns below root `LP LB`.
fn run_short_depth_branch_and_price(
    prob: &HorizonProblem,
    state: &mut HorizonState,
    pools: &mut [Vec<ShiftColumn>],
    seen: &mut [HashSet<u64>],
    lp_active_cols: &mut [Vec<Vec<Option<SlotAssign>>>],
    out_rosters: &mut Vec<HorizonState>,
    budget_ms: u64,
) -> bool {
    let num_n = prob.num_nurses;
    let td = prob.total_days;
    let ns = prob.num_shifts;
    let nk = prob.num_skills;
    if budget_ms < 1_000 || num_n == 0 {
        return false;
    }

    let num_slots = td * ns * nk;
    let opt_w = prob.weights.optimal_coverage as f64;
    let mut min_slots: Vec<(usize, u16)> = Vec::new();
    let mut slot_to_min = vec![usize::MAX; num_slots];
    let mut opt_slots: Vec<(usize, u16)> = Vec::new();
    let mut slot_to_opt = vec![usize::MAX; num_slots];
    for idx in 0..num_slots {
        if prob.min_req[idx] > 0 {
            slot_to_min[idx] = min_slots.len();
            min_slots.push((idx, prob.min_req[idx]));
        }
        if prob.opt_req[idx] > 0 {
            slot_to_opt[idx] = opt_slots.len();
            opt_slots.push((idx, prob.opt_req[idx]));
        }
    }

    let mut is_multi = vec![false; num_n];
    let mut single_skill = vec![0usize; num_n];
    for n in 0..num_n {
        let mask = prob.nurse_skills_mask[n];
        if mask.count_ones() > 1 {
            is_multi[n] = true;
        } else {
            single_skill[n] = prob.nurse_primary_skill[n] as usize;
        }
    }

    struct BnpNode {
        arc_masks: Vec<Vec<[ArcMask; 4]>>,
        depth: usize,
    }

    let col_matches_masks = |shifts: &[Option<u8>], masks: &[[ArcMask; 4]]| -> bool {
        for (d, cell) in shifts.iter().enumerate() {
            for s in 0..ns.min(4) {
                match masks[d][s] {
                    ArcMask::Required => {
                        if *cell != Some(s as u8) {
                            return false;
                        }
                    }
                    ArcMask::Forbidden => {
                        if *cell == Some(s as u8) {
                            return false;
                        }
                    }
                    ArcMask::Free => {}
                }
            }
        }
        true
    };

    let bnp_start = Instant::now();
    let zero_bias = vec![[0.0f64; 4]; td];
    let zero_off = vec![0.0f64; td];
    let empty_bridge = vec![Vec::new(); num_n];
    let mut any_improved = false;
    let mut nodes_visited = 0usize;
    let mut stack = vec![BnpNode {
        arc_masks: vec![vec![[ArcMask::Free; 4]; td]; num_n],
        depth: 0,
    }];

    while let Some(node) = stack.pop() {
        if nodes_visited >= 7 || bnp_start.elapsed().as_millis() as u64 + 350 >= budget_ms {
            break;
        }
        nodes_visited += 1;

        let mut valid_idxs: Vec<Vec<usize>> = (0..num_n)
            .map(|n| {
                (0..pools[n].len())
                    .filter(|&p_idx| col_matches_masks(&pools[n][p_idx].shifts, &node.arc_masks[n]))
                    .collect()
            })
            .collect();

        let mut final_lp_bound = f64::INFINITY;
        let mut final_col_vals: Vec<f64> = Vec::new();
        let mut final_ranges: Vec<(usize, usize)> = Vec::new();

        for sweep in 0..4usize {
            if bnp_start.elapsed().as_millis() as u64 + 250 >= budget_ms {
                break;
            }
            let mut pb = ColProblem::default();
            let mut n_rows: Vec<Row> = Vec::with_capacity(num_n);
            for _ in 0..num_n {
                n_rows.push(pb.add_row(1.0..=1.0));
            }
            let min_base = num_n;
            let mut min_rows: Vec<Row> = Vec::with_capacity(min_slots.len());
            for &(_idx, min_r) in &min_slots {
                min_rows.push(pb.add_row((min_r as f64)..));
            }
            let opt_base = min_base + min_slots.len();
            let mut opt_rows: Vec<Row> = Vec::with_capacity(opt_slots.len());
            for &(_idx, opt_r) in &opt_slots {
                opt_rows.push(pb.add_row((opt_r as f64)..));
            }
            let link_base = opt_base + opt_slots.len();
            let mut link_rows: Vec<Row> = Vec::new();
            let mut link_idx = vec![usize::MAX; num_n * td * ns];
            for n in 0..num_n {
                if !is_multi[n] {
                    continue;
                }
                for d in 0..td {
                    for s in 0..ns {
                        link_idx[(n * td + d) * ns + s] = link_base + link_rows.len();
                        link_rows.push(pb.add_row(0.0..=0.0));
                    }
                }
            }

            let mut ranges: Vec<(usize, usize)> = Vec::with_capacity(num_n);
            for n in 0..num_n {
                let s_col = pb.num_cols();
                for &p_idx in &valid_idxs[n] {
                    let col = &pools[n][p_idx];
                    let mut factors = Vec::with_capacity(td * 2 + 1);
                    factors.push((n_rows[n], 1.0));
                    for (d, cell) in col.shifts.iter().enumerate() {
                        if let Some(s_u8) = *cell {
                            let s = s_u8 as usize;
                            if is_multi[n] {
                                let l_row =
                                    link_rows[link_idx[(n * td + d) * ns + s] - link_base];
                                factors.push((l_row, -1.0));
                            } else {
                                let slot = prob.req_idx(d, s, single_skill[n]);
                                let m_idx = slot_to_min[slot];
                                if m_idx != usize::MAX {
                                    factors.push((min_rows[m_idx], 1.0));
                                }
                                let o_idx = slot_to_opt[slot];
                                if o_idx != usize::MAX {
                                    factors.push((opt_rows[o_idx], 1.0));
                                }
                            }
                        }
                    }
                    pb.add_column(col.cost as f64, 0.0..=1.0, &factors);
                }
                ranges.push((s_col, pb.num_cols()));
                if valid_idxs[n].is_empty() {
                    pb.add_column(100_000.0, 0.0..=1.0, &[(n_rows[n], 1.0)]);
                }
            }
            for n in 0..num_n {
                if !is_multi[n] {
                    continue;
                }
                let mask = prob.nurse_skills_mask[n];
                for d in 0..td {
                    for s in 0..ns {
                        let l_row = link_rows[link_idx[(n * td + d) * ns + s] - link_base];
                        for k in 0..nk {
                            if (mask & (1u32 << k)) == 0 {
                                continue;
                            }
                            let mut z_factors = Vec::with_capacity(3);
                            z_factors.push((l_row, 1.0));
                            let slot = prob.req_idx(d, s, k);
                            let m_idx = slot_to_min[slot];
                            if m_idx != usize::MAX {
                                z_factors.push((min_rows[m_idx], 1.0));
                            }
                            let o_idx = slot_to_opt[slot];
                            if o_idx != usize::MAX {
                                z_factors.push((opt_rows[o_idx], 1.0));
                            }
                            pb.add_column(0.0, 0.0.., &z_factors);
                        }
                    }
                }
            }
            for o_idx in 0..opt_slots.len() {
                pb.add_column(opt_w, 0.0.., &[(opt_rows[o_idx], 1.0)]);
            }
            for m_idx in 0..min_slots.len() {
                pb.add_column(100_000.0, 0.0.., &[(min_rows[m_idx], 1.0)]);
            }

            let mut model = Model::new(pb);
            model.make_quiet();
            model.set_option("threads", 1);
            model.set_sense(Sense::Minimise);
            let solved = model.solve();
            if solved.status() != HighsModelStatus::Optimal {
                break;
            }
            final_lp_bound = solved.objective_value();
            let sol = solved.get_solution();
            let duals = sol.dual_rows().to_vec();
            final_col_vals = sol.columns().to_vec();
            final_ranges = ranges;

            if sweep == 3 {
                break;
            }

            let mut pi = vec![0.0f64; num_slots];
            for (m_idx, &(slot_idx, _)) in min_slots.iter().enumerate() {
                pi[slot_idx] += duals[min_base + m_idx].max(0.0);
            }
            for (o_idx, &(slot_idx, _)) in opt_slots.iter().enumerate() {
                pi[slot_idx] += duals[opt_base + o_idx].max(0.0);
            }
            let node_ds_duals: Vec<Vec<f64>> = (0..num_n)
                .map(|n| {
                    let mut v = vec![0.0f64; td * ns];
                    if is_multi[n] {
                        for d in 0..td {
                            for s in 0..ns {
                                let raw = link_idx[(n * td + d) * ns + s];
                                v[d * ns + s] = (-duals[raw]).max(0.0);
                            }
                        }
                    } else {
                        let k_only = single_skill[n];
                        for d in 0..td {
                            for s in 0..ns {
                                v[d * ns + s] = pi[prob.req_idx(d, s, k_only)];
                            }
                        }
                    }
                    v
                })
                .collect();

            let priced: Vec<Vec<Vec<Option<SlotAssign>>>> = (0..num_n)
                .into_par_iter()
                .map(|n| {
                    let mut scratch = RcspScratchHorizon::new(td, ns);
                    solve_nurse_rcsp_with_context(
                        n,
                        &node_ds_duals[n],
                        &zero_bias,
                        &zero_off,
                        &node.arc_masks[n],
                        prob,
                        &mut scratch,
                        DUAL_SCALE,
                        4,
                    )
                })
                .collect();

            let mut added = 0usize;
            for n in 0..num_n {
                let alpha_n = duals[n];
                for slot_row in &priced[n] {
                    let shifts = to_shift_row(slot_row);
                    let h = hash_shift_row(&shifts);
                    if seen[n].contains(&h) {
                        continue;
                    }
                    let Some(cost) = eval_nurse_horizon(n, slot_row, prob) else {
                        continue;
                    };
                    let mut dual_sum = 0.0;
                    for (d, cell) in shifts.iter().enumerate() {
                        if let Some(s_u8) = *cell {
                            dual_sum += node_ds_duals[n][d * ns + s_u8 as usize];
                        }
                    }
                    if (cost as f64) - alpha_n - dual_sum < -1e-4 || valid_idxs[n].is_empty() {
                        seen[n].insert(h);
                        let new_idx = pools[n].len();
                        pools[n].push(ShiftColumn { shifts, cost });
                        valid_idxs[n].push(new_idx);
                        added += 1;
                    }
                }
            }
            if added == 0 {
                break;
            }
        }

        if final_lp_bound >= (state.total_cost() as f64) - 0.5 || final_ranges.len() != num_n {
            continue;
        }

        // Collect node LP-active columns into both node_active_cols and global lp_active_cols
        let mut node_active_cols: Vec<Vec<Vec<Option<SlotAssign>>>> = vec![Vec::new(); num_n];
        let mut node_frac = vec![0.0f64; num_n];
        for n in 0..num_n {
            let pk = if is_multi[n] {
                prob.nurse_primary_skill[n]
            } else {
                single_skill[n] as u8
            };
            let (s_col, e_col) = final_ranges[n];
            for (pos, c_idx) in (s_col..e_col).enumerate() {
                if pos >= valid_idxs[n].len() {
                    break;
                }
                let w = final_col_vals.get(c_idx).copied().unwrap_or(0.0);
                if w > 1e-5 {
                    node_frac[n] += w * (1.0 - w);
                    let p_idx = valid_idxs[n][pos];
                    let row: Vec<Option<SlotAssign>> = pools[n][p_idx]
                        .shifts
                        .iter()
                        .map(|c| c.map(|s| SlotAssign { shift: s, skill: pk }))
                        .collect();
                    node_active_cols[n].push(row.clone());
                    if lp_active_cols[n].len() < 16 {
                        lp_active_cols[n].push(row);
                    }
                }
            }
        }

        if node.depth >= 1 && bnp_start.elapsed().as_millis() as u64 + 600 < budget_ms {
            let sub_k = if num_n <= 50 { num_n } else { 24usize.min(num_n) };
            let mut sub: Vec<usize> = (0..num_n).collect();
            if num_n > 50 {
                sub.sort_by(|&a, &b| {
                    let sa = node_frac[a] * 30.0 + (state.nurse_penalties[a] as f64);
                    let sb = node_frac[b] * 30.0 + (state.nurse_penalties[b] as f64);
                    sb.partial_cmp(&sa).unwrap_or(std::cmp::Ordering::Equal)
                });
                sub.truncate(sub_k);
            }
            if let Some((cand, status)) = solve_subfleet_28d_exact_mip(
                prob,
                state,
                &sub,
                &node_active_cols,
                &empty_bridge,
                out_rosters,
                1_500,
            ) {
                any_improved = true;
                out_rosters.insert(0, cand);
                eprintln!(
                    "  [STEP2-BNP] depth={} node_lp={:.1} status={} cost={} (improved)",
                    node.depth,
                    final_lp_bound,
                    status,
                    state.total_cost()
                );
            }
        }

        if node.depth < 3 {
            let mut best_branch: Option<(usize, usize, usize, f64, f64)> = None;
            for n in 0..num_n {
                let (s_col, e_col) = final_ranges[n];
                for d in 0..td {
                    for s in 0..ns.min(4) {
                        if node.arc_masks[n][d][s] != ArcMask::Free {
                            continue;
                        }
                        let mut x_val = 0.0f64;
                        for (pos, c_idx) in (s_col..e_col).enumerate() {
                            if pos < valid_idxs[n].len()
                                && pools[n][valid_idxs[n][pos]].shifts[d] == Some(s as u8)
                            {
                                x_val += final_col_vals.get(c_idx).copied().unwrap_or(0.0);
                            }
                        }
                        if x_val > 0.08 && x_val < 0.92 {
                            let dist = (x_val - 0.5).abs();
                            if best_branch.map_or(true, |b| dist < b.3) {
                                best_branch = Some((n, d, s, dist, x_val));
                            }
                        }
                    }
                }
            }
            if let Some((bn, bd, bs, _, x_val)) = best_branch {
                let mut req_masks = node.arc_masks.clone();
                for s in 0..ns.min(4) {
                    req_masks[bn][bd][s] = if s == bs {
                        ArcMask::Required
                    } else {
                        ArcMask::Forbidden
                    };
                }
                let mut forb_masks = node.arc_masks.clone();
                forb_masks[bn][bd][bs] = ArcMask::Forbidden;

                if x_val >= 0.5 {
                    stack.push(BnpNode {
                        arc_masks: forb_masks,
                        depth: node.depth + 1,
                    });
                    stack.push(BnpNode {
                        arc_masks: req_masks,
                        depth: node.depth + 1,
                    });
                } else {
                    stack.push(BnpNode {
                        arc_masks: req_masks,
                        depth: node.depth + 1,
                    });
                    stack.push(BnpNode {
                        arc_masks: forb_masks,
                        depth: node.depth + 1,
                    });
                }
            }
        }
    }

    any_improved
}

#[derive(Clone)]
struct ShiftColumn {
    shifts: Vec<Option<u8>>,
    cost: u32,
}

fn hash_shift_row(shifts: &[Option<u8>]) -> u64 {
    let mut hasher = std::collections::hash_map::DefaultHasher::new();
    for cell in shifts {
        match cell {
            Some(s) => {
                1u8.hash(&mut hasher);
                s.hash(&mut hasher);
            }
            None => 0u8.hash(&mut hasher),
        }
    }
    hasher.finish()
}

fn to_shift_row(row: &[Option<SlotAssign>]) -> Vec<Option<u8>> {
    row.iter().map(|c| c.map(|a| a.shift)).collect()
}

/// Closed-Loop Multi-Skill Dantzig-Wolfe Column Generation + Exact Set-Partitioning MIP.
///
/// 1. Decouples skill routing from columns (`a_{n,r,d,s}` shift-only columns + continuous
///    `z_{n,d,s,k} >= 0` for multi-skilled nurses, eliminating `best_k` lock-in).
/// 2. Keeps a single persistent `highs::Model` alive across CG rounds using `model.add_col(...)`.
/// 3. Runs 2-pass perturbed pricing per round (`Pass 1` exact duals, `Pass 2` `+18` tabu on
///    2 sampled active days) to break cohort symmetry.
/// 4. Finishes with an exact warm-started Set-Partitioning MIP and Kuhn skill recovery.
pub fn polish_horizon_closed_loop_cg_mip(
    prob: &HorizonProblem,
    elites: &[HorizonState],
    extra_cols: &[Vec<Vec<Option<SlotAssign>>>],
    state: &mut HorizonState,
    cg_budget_ms: u64,
    mip_budget_ms: u64,
    seed: u64,
) -> (CgResult, Vec<HorizonState>) {
    let start = Instant::now();
    let initial_cost = state.total_cost();
    let num_n = prob.num_nurses;
    let td = prob.total_days;
    let ns = prob.num_shifts;
    let nk = prob.num_skills;
    let num_slots = td * ns * nk;
    let opt_w = prob.weights.optimal_coverage as f64;

    let mut min_slots: Vec<(usize, u16)> = Vec::new();
    let mut slot_to_min = vec![usize::MAX; num_slots];
    let mut opt_slots: Vec<(usize, u16)> = Vec::new();
    let mut slot_to_opt = vec![usize::MAX; num_slots];
    for idx in 0..num_slots {
        if prob.min_req[idx] > 0 {
            slot_to_min[idx] = min_slots.len();
            min_slots.push((idx, prob.min_req[idx]));
        }
        if prob.opt_req[idx] > 0 {
            slot_to_opt[idx] = opt_slots.len();
            opt_slots.push((idx, prob.opt_req[idx]));
        }
    }

    let is_multi: Vec<bool> = (0..num_n)
        .map(|n| prob.nurse_skills_mask[n].count_ones() > 1)
        .collect();
    let single_skill: Vec<usize> = (0..num_n)
        .map(|n| prob.nurse_skills_mask[n].trailing_zeros() as usize)
        .collect();

    // Initialize shift-only column pool per nurse with `state` first, then `elites` & `extra_cols`.
    let mut pools: Vec<Vec<ShiftColumn>> = vec![Vec::new(); num_n];
    let mut seen: Vec<HashSet<u64>> = vec![HashSet::new(); num_n];

    let mut push_slot_row = |n: usize, row: &[Option<SlotAssign>]| {
        let shifts = to_shift_row(row);
        let h = hash_shift_row(&shifts);
        if seen[n].insert(h) {
            if let Some(cost) = eval_nurse_horizon(n, row, prob) {
                pools[n].push(ShiftColumn { shifts, cost });
            }
        }
    };

    for n in 0..num_n {
        push_slot_row(n, state.nurse_row(n));
    }
    for st in elites {
        for n in 0..num_n {
            push_slot_row(n, st.nurse_row(n));
        }
    }
    if extra_cols.len() == num_n {
        for n in 0..num_n {
            for row in &extra_cols[n] {
                push_slot_row(n, row);
            }
        }
    }

    // Helper to build RMP rows and factor lists consistently for both LP and MIP.
    let mut pb = ColProblem::default();
    let mut next_row_idx = 0usize;

    let mut nurse_rows: Vec<Row> = Vec::with_capacity(num_n);
    for _ in 0..num_n {
        nurse_rows.push(pb.add_row(1.0..=1.0));
        next_row_idx += 1;
    }

    let min_base_row = next_row_idx;
    let mut min_rows: Vec<Row> = Vec::with_capacity(min_slots.len());
    for &(_idx, min_r) in &min_slots {
        min_rows.push(pb.add_row((min_r as f64)..));
        next_row_idx += 1;
    }

    let opt_base_row = next_row_idx;
    let mut opt_rows: Vec<Row> = Vec::with_capacity(opt_slots.len());
    for &(_idx, opt_r) in &opt_slots {
        opt_rows.push(pb.add_row((opt_r as f64)..));
        next_row_idx += 1;
    }

    let mut link_rows: Vec<Row> = Vec::new();
    let mut link_lookup = vec![usize::MAX; num_n * td * ns];
    let mut link_raw_idx = vec![usize::MAX; num_n * td * ns];
    for n in 0..num_n {
        if !is_multi[n] {
            continue;
        }
        for d in 0..td {
            for s in 0..ns {
                let key = (n * td + d) * ns + s;
                link_lookup[key] = link_rows.len();
                link_raw_idx[key] = next_row_idx;
                link_rows.push(pb.add_row(0.0..=0.0));
                next_row_idx += 1;
            }
        }
    }

    let col_factors = |n: usize, shifts: &[Option<u8>]| -> Vec<(Row, f64)> {
        let mut factors = Vec::with_capacity(td * 2 + 1);
        factors.push((nurse_rows[n], 1.0));
        for (d, cell) in shifts.iter().enumerate() {
            if let Some(s_u8) = *cell {
                let s = s_u8 as usize;
                if is_multi[n] {
                    let l_idx = link_lookup[(n * td + d) * ns + s];
                    factors.push((link_rows[l_idx], -1.0));
                } else {
                    let slot = prob.req_idx(d, s, single_skill[n]);
                    let m_idx = slot_to_min[slot];
                    if m_idx != usize::MAX {
                        factors.push((min_rows[m_idx], 1.0));
                    }
                    let o_idx = slot_to_opt[slot];
                    if o_idx != usize::MAX {
                        factors.push((opt_rows[o_idx], 1.0));
                    }
                }
            }
        }
        factors
    };

    let mut model = Model::new(pb);
    model.make_quiet();
    model.set_option("threads", 1);
    model.set_sense(Sense::Minimise);

    let mut lp_col_handles: Vec<Vec<highs::Col>> = vec![Vec::new(); num_n];
    for n in 0..num_n {
        for col in &pools[n] {
            let factors = col_factors(n, &col.shifts);
            let h = model.add_col(col.cost as f64, 0.0..=1.0, factors);
            lp_col_handles[n].push(h);
        }
    }

    let mut z_col_lookup = vec![usize::MAX; num_n * td * ns * nk];
    let mut z_next_col = pools.iter().map(|p| p.len()).sum::<usize>();
    // Continuous skill-routing variables z_{n,d,s,k} in [0, 1] for multi-skilled nurses
    for n in 0..num_n {
        if !is_multi[n] {
            continue;
        }
        let mask = prob.nurse_skills_mask[n];
        for d in 0..td {
            for s in 0..ns {
                let l_row = link_rows[link_lookup[(n * td + d) * ns + s]];
                for k in 0..nk {
                    if (mask & (1u32 << k)) == 0 {
                        continue;
                    }
                    let mut z_factors = Vec::with_capacity(3);
                    z_factors.push((l_row, 1.0));
                    let slot = prob.req_idx(d, s, k);
                    let m_idx = slot_to_min[slot];
                    if m_idx != usize::MAX {
                        z_factors.push((min_rows[m_idx], 1.0));
                    }
                    let o_idx = slot_to_opt[slot];
                    if o_idx != usize::MAX {
                        z_factors.push((opt_rows[o_idx], 1.0));
                    }
                    model.add_col(0.0, 0.0..=1.0, z_factors);
                    z_col_lookup[((n * td + d) * ns + s) * nk + k] = z_next_col;
                    z_next_col += 1;
                }
            }
        }
    }

    // Unbounded elastic slack u >= 0 for S8(opt_cov) on opt_rows, plus Big-M slack on min_rows for Phase-2 diving
    for o_idx in 0..opt_slots.len() {
        model.add_col(opt_w, 0.0.., [(opt_rows[o_idx], 1.0)]);
    }
    let u_min_start = pools.iter().map(|p| p.len()).sum::<usize>()
        + (0..num_n)
            .filter(|&n| is_multi[n])
            .map(|n| td * ns * (prob.nurse_skills_mask[n].count_ones() as usize))
            .sum::<usize>()
        + opt_slots.len();
    for m_idx in 0..min_slots.len() {
        model.add_col(100_000.0, 0.0.., [(min_rows[m_idx], 1.0)]);
    }
    let u_min_end = u_min_start + min_slots.len();

    let max_cg_iters = 400usize;
    let mut cg_iters = 0usize;
    let mut lp_bound = initial_cost as f64;
    let mut pi = vec![0.0f64; num_slots];
    let mut ds_duals: Vec<Vec<f64>> = vec![vec![0.0f64; td * ns]; num_n];
    let mut last_alpha = vec![0.0f64; num_n];
    let mut last_col_vals: Vec<f64> = Vec::new();
    let mut lp_col_ranges: Vec<(usize, usize)> = vec![(0, 0); num_n];
    let mut lp_col_indices: Vec<Vec<usize>> = (0..num_n)
        .map(|_| Vec::new())
        .collect();
    // Track exact HiGHS column index for each nurse's columns in `model`
    {
        let mut c_idx = 0usize;
        for n in 0..num_n {
            let s_c = c_idx;
            for _ in 0..pools[n].len() {
                lp_col_indices[n].push(c_idx);
                c_idx += 1;
            }
            lp_col_ranges[n] = (s_c, c_idx);
        }
    }
    let mut next_lp_col_idx: usize = pools.iter().map(|p| p.len()).sum::<usize>()
        + (0..num_n)
            .filter(|&n| is_multi[n])
            .map(|n| td * ns * (prob.nurse_skills_mask[n].count_ones() as usize))
            .sum::<usize>()
        + opt_slots.len()
        + min_slots.len();
    let mut ever_active: Vec<Vec<bool>> = (0..num_n)
        .map(|n| vec![false; pools[n].len()])
        .collect();

    // Unified Downward Seam (`PricingContext`): Wentges dual smoothing + residual handoff + ArcMask
    struct PricingContext {
        smoothed_ds_duals: Vec<Vec<f64>>,
        dual_center: Vec<Vec<f64>>,
        best_lp_for_center: f64,
        alpha: f64,
        residual_bias: Vec<Vec<[f64; 4]>>,
        off_bonus: Vec<Vec<f64>>,
        arc_masks: Vec<Vec<[ArcMask; 4]>>,
    }

    impl PricingContext {
        fn new(num_n: usize, td: usize, ns: usize, init_lp: f64) -> Self {
            Self {
                smoothed_ds_duals: vec![vec![0.0; td * ns]; num_n],
                dual_center: vec![vec![0.0; td * ns]; num_n],
                best_lp_for_center: init_lp,
                alpha: 0.30,
                residual_bias: vec![vec![[0.0; 4]; td]; num_n],
                off_bonus: vec![vec![0.0; td]; num_n],
                arc_masks: vec![vec![[ArcMask::Free; 4]; td]; num_n],
            }
        }

        fn update_wentges(
            &mut self,
            raw: &[Vec<f64>],
            lp_val: f64,
            is_first: bool,
            exact_fallback: bool,
            force_zero_alpha: bool,
        ) {
            if is_first || exact_fallback || force_zero_alpha {
                for n in 0..raw.len() {
                    self.dual_center[n].copy_from_slice(&raw[n]);
                    self.smoothed_ds_duals[n].copy_from_slice(&raw[n]);
                }
                self.best_lp_for_center = lp_val.min(self.best_lp_for_center);
                if force_zero_alpha {
                    self.alpha = 0.0;
                } else if is_first {
                    self.alpha = 0.30;
                }
                return;
            }
            let improved = lp_val < self.best_lp_for_center - 1e-4;
            if improved {
                self.best_lp_for_center = lp_val;
            }
            let a = self.alpha;
            for n in 0..raw.len() {
                for i in 0..raw[n].len() {
                    let s = a * self.dual_center[n][i] + (1.0 - a) * raw[n][i];
                    self.smoothed_ds_duals[n][i] = s;
                    if improved {
                        self.dual_center[n][i] = s;
                    }
                }
            }
            self.alpha *= 0.85;
        }

        #[allow(dead_code)]
        fn refresh_residual_handoff(&mut self, prob: &HorizonProblem, state: &HorizonState) {
            let num_n = prob.num_nurses;
            let td = prob.total_days;
            for n in 0..num_n {
                self.off_bonus[n].fill(0.0);
                for d in 0..td {
                    self.residual_bias[n][d] = [0.0; 4];
                }
            }

            let mut slack_c0: Vec<(usize, u16)> = Vec::new();
            let mut over_nurses: Vec<usize> = Vec::new();
            for n in 0..num_n {
                let c = &prob.contracts[prob.nurse_contract[n]];
                let mut worked = prob.nurse_history[n].init_assignments;
                for d in 0..td {
                    if state.get(n, d).is_some() {
                        worked += 1;
                    }
                }
                if worked > c.max_assignments {
                    over_nurses.push(n);
                } else if c.max_assignments >= 20 && worked < c.max_assignments {
                    slack_c0.push((n, c.max_assignments - worked));
                }
            }

            for &n_over in &over_nurses {
                let over_mask = prob.nurse_skills_mask[n_over];
                let mut d = 0usize;
                while d < td {
                    let is_surplus = state.get(n_over, d).map_or(false, |a| {
                        let slot = prob.req_idx(d, a.shift as usize, a.skill as usize);
                        state.coverage[slot] > prob.min_req[slot]
                    });
                    if !is_surplus {
                        d += 1;
                        continue;
                    }
                    let d1 = d;
                    while d < td
                        && state.get(n_over, d).map_or(false, |a| {
                            let slot = prob.req_idx(d, a.shift as usize, a.skill as usize);
                            state.coverage[slot] > prob.min_req[slot]
                        })
                    {
                        d += 1;
                    }
                    let d2 = d; // [d1..d2)
                    if d2 - d1 >= 2 {
                        for day in d1..d2 {
                            self.off_bonus[n_over][day] = -14.0;
                            if let Some(a) = state.get(n_over, day) {
                                let s = a.shift as usize;
                                for &(n_c0, _) in &slack_c0 {
                                    if (prob.nurse_skills_mask[n_c0] & over_mask) != 0 {
                                        self.residual_bias[n_c0][day][s] = -14.0;
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    let mut pricing_ctx = PricingContext::new(num_n, td, ns, initial_cost as f64);
    // Phase 1: Pure dual convergence (residual_bias = 0.0, off_bonus = 0.0)
    let mut exact_fallback = false;

    for iter in 0..max_cg_iters {
        if start.elapsed().as_millis() as u64 >= cg_budget_ms {
            break;
        }
        cg_iters = iter + 1;
        let solved = model.solve();
        if solved.status() != HighsModelStatus::Optimal {
            model = Model::from(solved);
            break;
        }
        lp_bound = solved.objective_value();
        let sol = solved.get_solution();
        let duals = sol.dual_rows().to_vec();
        last_col_vals = sol.columns().to_vec();
        last_alpha.copy_from_slice(&duals[..num_n]);
        for n in 0..num_n {
            for (p_idx, &ci) in lp_col_indices[n].iter().enumerate() {
                if last_col_vals.get(ci).copied().unwrap_or(0.0) > 1e-5 {
                    ever_active[n][p_idx] = true;
                }
            }
        }
        model = Model::from(solved);

        pi.fill(0.0);
        for (m_idx, &(slot_idx, _)) in min_slots.iter().enumerate() {
            pi[slot_idx] += duals[min_base_row + m_idx].max(0.0);
        }
        for (o_idx, &(slot_idx, _)) in opt_slots.iter().enumerate() {
            pi[slot_idx] += duals[opt_base_row + o_idx].max(0.0);
        }

        for n in 0..num_n {
            if is_multi[n] {
                for d in 0..td {
                    for s in 0..ns {
                        let raw = link_raw_idx[(n * td + d) * ns + s];
                        ds_duals[n][d * ns + s] = (-duals[raw]).max(0.0);
                    }
                }
            } else {
                let k_only = single_skill[n];
                for d in 0..td {
                    for s in 0..ns {
                        ds_duals[n][d * ns + s] = pi[prob.req_idx(d, s, k_only)];
                    }
                }
            }
        }

        let force_zero = (start.elapsed().as_millis() as u64) >= (cg_budget_ms * 50) / 100;
        pricing_ctx.update_wentges(&ds_duals, lp_bound, iter == 0, exact_fallback, force_zero);
        let pareto_k = if force_zero || exact_fallback { 4 } else { 2 };

        // Pass 1: Pareto-bucket 28d RCSP under Wentges-smoothed duals + residual handoff
        let pass1_pareto: Vec<Vec<Vec<Option<SlotAssign>>>> = (0..num_n)
            .into_par_iter()
            .map(|n| {
                let mut scratch = RcspScratchHorizon::new(td, ns);
                solve_nurse_rcsp_with_context(
                    n,
                    &pricing_ctx.smoothed_ds_duals[n],
                    &pricing_ctx.residual_bias[n],
                    &pricing_ctx.off_bonus[n],
                    &pricing_ctx.arc_masks[n],
                    prob,
                    &mut scratch,
                    DUAL_SCALE,
                    pareto_k,
                )
            })
            .collect();

        // Pass 2: ArcMask::Forbidden diversity on 2 randomly sampled active days from Pass 1's best path
        let pass2_pareto: Vec<Vec<Vec<Option<SlotAssign>>>> = (0..num_n)
            .into_par_iter()
            .map(|n| {
                let Some(p1) = pass1_pareto[n].first() else {
                    return Vec::new();
                };
                let active_days: Vec<usize> = (0..td).filter(|&d| p1[d].is_some()).collect();
                if active_days.len() < 2 {
                    return Vec::new();
                }
                let mut rng =
                    StdRng::seed_from_u64(seed ^ ((iter as u64).wrapping_mul(0x9E37_79B9)) ^ n as u64);
                let mut masks = pricing_ctx.arc_masks[n].clone();
                let i1 = rng.gen_range(0..active_days.len());
                let mut i2 = rng.gen_range(0..active_days.len());
                if i2 == i1 {
                    i2 = (i1 + 1) % active_days.len();
                }
                for d_idx in [active_days[i1], active_days[i2]] {
                    if let Some(a) = p1[d_idx] {
                        masks[d_idx][a.shift as usize] = ArcMask::Forbidden;
                    }
                }

                let mut scratch = RcspScratchHorizon::new(td, ns);
                solve_nurse_rcsp_with_context(
                    n,
                    &pricing_ctx.smoothed_ds_duals[n],
                    &pricing_ctx.residual_bias[n],
                    &pricing_ctx.off_bonus[n],
                    &masks,
                    prob,
                    &mut scratch,
                    DUAL_SCALE,
                    2,
                )
            })
            .collect();

        let mut added_this_iter = 0usize;
        for n in 0..num_n {
            let alpha_n = duals[n];
            for slot_row in pass1_pareto[n].iter().chain(pass2_pareto[n].iter()) {
                let shifts = to_shift_row(slot_row);
                let h = hash_shift_row(&shifts);
                if seen[n].contains(&h) {
                    continue;
                }
                let Some(cost) = eval_nurse_horizon(n, slot_row, prob) else {
                    continue;
                };
                // Validate exact reduced cost against raw RMP duals
                let mut dual_sum = 0.0;
                for (d, cell) in shifts.iter().enumerate() {
                    if let Some(s_u8) = *cell {
                        dual_sum += ds_duals[n][d * ns + s_u8 as usize];
                    }
                }
                let rc = (cost as f64) - alpha_n - dual_sum;
                if rc < -1e-4 {
                    seen[n].insert(h);
                    let factors = col_factors(n, &shifts);
                    let col_h = model.add_col(cost as f64, 0.0..=1.0, factors);
                    pools[n].push(ShiftColumn { shifts, cost });
                    ever_active[n].push(false);
                    lp_col_indices[n].push(next_lp_col_idx);
                    lp_col_handles[n].push(col_h);
                    next_lp_col_idx += 1;
                    added_this_iter += 1;
                }
            }
        }

        if added_this_iter == 0 {
            if !exact_fallback {
                // One exact unsmoothed pass to guarantee true RMP optimality
                exact_fallback = true;
                continue;
            }
            break;
        }
        exact_fallback = false;
    }

    let _ = lp_col_ranges;
    let _ = z_next_col;

    // Identify top 12 S1_over nurses for prioritizing Block-Ban / C0-Fill extra_cols
    let mut is_top_over = vec![false; num_n];
    {
        let mut over_scored: Vec<(usize, u16)> = (0..num_n)
            .filter_map(|n| {
                let c = &prob.contracts[prob.nurse_contract[n]];
                let mut worked = prob.nurse_history[n].init_assignments;
                for d in 0..td {
                    if state.get(n, d).is_some() {
                        worked += 1;
                    }
                }
                if worked > c.max_assignments {
                    Some((n, worked - c.max_assignments))
                } else {
                    None
                }
            })
            .collect();
        over_scored.sort_by(|a, b| b.1.cmp(&a.1));
        for &(n, _) in over_scored.iter().take(12) {
            is_top_over[n] = true;
        }
    }

    let p3_start = Instant::now();
    let _ = (lp_col_handles, u_min_start, u_min_end);

    let mut out_rosters: Vec<HorizonState> = Vec::with_capacity(16);
    out_rosters.push(state.clone());
    let mut mip_cost = initial_cost;
    let mut improved = false;
    let mut mip_status = String::from("Skipped");
    let mut last_mip_cols = 0usize;

    // Solve converged Phase-1 LP to keep latest LP bound & column weights
    {
        let solved = model.solve();
        if solved.status() == HighsModelStatus::Optimal {
            lp_bound = solved.objective_value();
            let sol = solved.get_solution();
            last_col_vals = sol.columns().to_vec();
            let duals = sol.dual_rows().to_vec();
            last_alpha.copy_from_slice(&duals[..num_n]);
        }
        let _ = solved;
    }

    // Extract ALL non-evictable Phase-1 CG LP-active 28-day basis columns (lambda > 1e-5) & fractionality scores
    let mut lp_active_cols: Vec<Vec<Vec<Option<SlotAssign>>>> = vec![Vec::new(); num_n];
    let mut lp_frac_score: Vec<f64> = vec![0.0; num_n];
    for n in 0..num_n {
        let pk = if is_multi[n] {
            prob.nurse_primary_skill[n]
        } else {
            single_skill[n] as u8
        };
        let mut active_pairs: Vec<(f64, usize)> = Vec::new();
        for (p_idx, &ci) in lp_col_indices[n].iter().enumerate() {
            if ci != usize::MAX {
                let w = last_col_vals.get(ci).copied().unwrap_or(0.0);
                if w > 1e-5 {
                    lp_frac_score[n] += w * (1.0 - w);
                    active_pairs.push((w, p_idx));
                }
            }
        }
        active_pairs.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap_or(std::cmp::Ordering::Equal));
        for (_, p_idx) in active_pairs {
            let row: Vec<Option<SlotAssign>> = pools[n][p_idx]
                .shifts
                .iter()
                .map(|c| c.map(|s| SlotAssign { shift: s, skill: pk }))
                .collect();
            lp_active_cols[n].push(row);
        }
    }

    // Direct LP-Basis + Elite z_{M,d,s,k} MIP (full fleet for N<=50, K=24 highest-LP-delta for N>50)
    {
        let basis_k = if num_n <= 50 { num_n } else { 24usize.min(num_n) };
        let mut basis_sub: Vec<usize> = (0..num_n).collect();
        if num_n > 50 {
            basis_sub.sort_by(|&a, &b| {
                let sa = lp_frac_score[a] * 30.0 + (state.nurse_penalties[a] as f64);
                let sb = lp_frac_score[b] * 30.0 + (state.nurse_penalties[b] as f64);
                sb.partial_cmp(&sa).unwrap_or(std::cmp::Ordering::Equal)
            });
            basis_sub.truncate(basis_k);
        }
        let basis_ms = if num_n <= 50 {
            mip_budget_ms.min(5_000)
        } else {
            mip_budget_ms.min(2_500)
        };
        let empty_bridge = vec![Vec::new(); num_n];
        if let Some((b_cand, b_status)) = solve_subfleet_28d_exact_mip(
            prob,
            state,
            &basis_sub,
            &lp_active_cols,
            &empty_bridge,
            &out_rosters,
            basis_ms,
        ) {
            improved = true;
            mip_cost = mip_cost.min(state.total_cost());
            out_rosters.insert(0, b_cand);
            eprintln!(
                "  [STEP2-LPBASIS] k={} status={} cost={} (improved)",
                basis_sub.len(),
                b_status,
                state.total_cost()
            );
        }
    }

    // Short-Depth Ryan-Foster Branch-and-Price (depth <= 3, 4 warm 28d RCSP re-pricing sweeps/node)
    let bnp_budget_ms = ((mip_budget_ms * 20) / 100).clamp(2_000, 15_000);
    if run_short_depth_branch_and_price(
        prob,
        state,
        &mut pools,
        &mut seen,
        &mut lp_active_cols,
        &mut out_rosters,
        bnp_budget_ms,
    ) {
        improved = true;
        mip_cost = mip_cost.min(state.total_cost());
    }

    // Phase 2 & 3: Budget-Driven Alternating Cycles of (WIN10/12/14/18 -> SUB28 -> Cold Seam -> UnionMIP)
    let mut multi_masks: Vec<u32> = Vec::new();
    let mut nurse_mask_idx: Vec<usize> = vec![usize::MAX; num_n];
    for n in 0..num_n {
        if !is_multi[n] {
            continue;
        }
        let mask = prob.nurse_skills_mask[n];
        let pos = multi_masks.iter().position(|&m| m == mask).unwrap_or_else(|| {
            multi_masks.push(mask);
            multi_masks.len() - 1
        });
        nurse_mask_idx[n] = pos;
    }

    let mut windows_even: Vec<(usize, usize)> = Vec::new();
    let mut windows_odd: Vec<(usize, usize)> = Vec::new();
    if td >= 28 {
        windows_even.extend_from_slice(&[
            (0, 10),
            (5, 15),
            (10, 20),
            (15, 25),
            (18, 28),
            (4, 16),
            (11, 23),
            (0, 14),
            (14, 28),
            (0, 18),
            (10, 28),
        ]);
        windows_odd.extend_from_slice(&[
            (0, 10),
            (3, 13),
            (6, 16),
            (9, 19),
            (12, 22),
            (15, 25),
            (18, 28),
            (4, 16),
            (11, 23),
            (0, 18),
            (10, 28),
        ]);
    } else if td >= 10 {
        let mut ws = 0usize;
        while ws + 10 <= td {
            windows_even.push((ws, ws + 10));
            windows_odd.push((ws, ws + 10));
            if ws + 10 == td {
                break;
            }
            ws = (ws + 5).min(td - 10);
        }
    } else {
        windows_even.push((0, td));
        windows_odd.push((0, td));
    }

    #[derive(Clone)]
    struct WinPat {
        shifts: Vec<Option<u8>>,
        skills: Option<Vec<Option<u8>>>,
        full_cost: u32,
    }

    let zero_bias = vec![[0.0f64; 4]; td];
    let zero_off = vec![0.0f64; td];
    let mut cycle = 0usize;
    let mut no_imp_cycles = 0usize;

    loop {
        let rem_total_ms = mip_budget_ms.saturating_sub(p3_start.elapsed().as_millis() as u64);
        if rem_total_ms < 1_000 || no_imp_cycles >= 5 {
            break;
        }
        let target_cycle_ms = (mip_budget_ms / 4).clamp(3_500, 28_000);
        let cycle_budget_ms = if rem_total_ms < target_cycle_ms + 1_200 {
            rem_total_ms
        } else {
            target_cycle_ms
        };
        let win_sweep_ms = (cycle_budget_ms * 65) / 100;
        let cold_ms = ((cycle_budget_ms * 18) / 100).max(350);
        let union_ms = cycle_budget_ms
            .saturating_sub(win_sweep_ms + cold_ms)
            .clamp(500, 3_500);
        let sweep_start = Instant::now();
        let mut cycle_improved = false;
        let active_windows = if cycle % 2 == 0 {
            &windows_even
        } else {
            &windows_odd
        };
        let rot = (cycle / 2) % active_windows.len().max(1);

        for w_idx in 0..active_windows.len() {
            let &(w_start, w_end) = &active_windows[(rot + w_idx) % active_windows.len()];
            let rem_sweep_ms = win_sweep_ms.saturating_sub(sweep_start.elapsed().as_millis() as u64);
            if rem_sweep_ms < 250 {
                break;
            }
            let w_len = w_end - w_start;

            // Cohort-scoped WIN18 (K = 28 coupled nurses when N > 40 and w_len >= 16)
            let win_active: Vec<usize> = if num_n > 40 && w_len >= 16 {
                let target_k = 28usize.min(num_n);
                let mut pen_ranked: Vec<(usize, f64)> = (0..num_n)
                    .map(|n| {
                        let c = &prob.contracts[prob.nurse_contract[n]];
                        let worked = prob.nurse_history[n].init_assignments as usize
                            + state.nurse_row(n).iter().filter(|a| a.is_some()).count();
                        let over = worked.saturating_sub(c.max_assignments as usize) as f64;
                        let sc = over * 30.0
                            + (state.nurse_penalties[n] as f64)
                            + lp_frac_score[n] * 25.0;
                        (n, sc)
                    })
                    .collect();
                pen_ranked.sort_by(|a, b| b.1.partial_cmp(&a.1).unwrap_or(std::cmp::Ordering::Equal));

                let mut slack_ranked: Vec<(usize, f64)> = (0..num_n)
                    .map(|n| {
                        let c = &prob.contracts[prob.nurse_contract[n]];
                        let worked = prob.nurse_history[n].init_assignments as usize
                            + state.nurse_row(n).iter().filter(|a| a.is_some()).count();
                        let slack = if c.max_assignments >= 20 {
                            c.max_assignments.saturating_sub(worked as u16) as f64
                        } else {
                            0.0
                        };
                        let sc = slack * 20.0
                            + if is_multi[n] { 8.0 } else { 0.0 }
                            + lp_frac_score[n] * 20.0;
                        (n, sc)
                    })
                    .collect();
                slack_ranked
                    .sort_by(|a, b| b.1.partial_cmp(&a.1).unwrap_or(std::cmp::Ordering::Equal));

                let mut in_w = vec![false; num_n];
                let mut act = Vec::with_capacity(target_k);
                let off = (cycle * 3) % num_n.max(1);
                for i in 0..num_n {
                    if act.len() >= target_k / 2 {
                        break;
                    }
                    let n = pen_ranked[(off + i) % num_n].0;
                    if !in_w[n] {
                        in_w[n] = true;
                        act.push(n);
                    }
                }
                for i in 0..num_n {
                    if act.len() >= target_k {
                        break;
                    }
                    let n = slack_ranked[(off + i) % num_n].0;
                    if !in_w[n] {
                        in_w[n] = true;
                        act.push(n);
                    }
                }
                act
            } else {
                (0..num_n).collect()
            };
            let win_k = win_active.len();
            let mut in_win_active = vec![false; num_n];
            for &n in &win_active {
                in_win_active[n] = true;
            }
            let mut win_fixed_cov = vec![0u16; w_len * ns * nk];
            if win_k < num_n {
                for n in 0..num_n {
                    if in_win_active[n] {
                        continue;
                    }
                    for i in 0..w_len {
                        if let Some(a) = state.get(n, w_start + i) {
                            win_fixed_cov[(i * ns + a.shift as usize) * nk + a.skill as usize] += 1;
                        }
                    }
                }
            }

            // Step A: Initial Pattern Pool (incumbent + CG LP slices + fast local edits)
            let mut win_pools: Vec<Vec<WinPat>> = Vec::with_capacity(win_k);
            let mut pat_seens: Vec<HashSet<u64>> = Vec::with_capacity(win_k);
            for &n in &win_active {
                let mut pats: Vec<WinPat> = Vec::with_capacity(28);
                let mut pat_seen: HashSet<u64> = HashSet::with_capacity(32);
                let mut full_row: Vec<Option<SlotAssign>> = state.nurse_row(n).to_vec();
                let pk = if nurse_mask_idx[n] == usize::MAX {
                    single_skill[n] as u8
                } else {
                    prob.nurse_primary_skill[n]
                };

                let base_sh = to_shift_row(&state.nurse_row(n)[w_start..w_end]);
                pat_seen.insert(hash_shift_row(&base_sh));
                let base_cost =
                    eval_nurse_horizon(n, &full_row, prob).unwrap_or(state.nurse_penalties[n]);
                pats.push(WinPat {
                    shifts: base_sh.clone(),
                    skills: None,
                    full_cost: base_cost,
                });

                let mut ranked: Vec<(usize, f64)> = (0..pools[n].len())
                    .map(|p_idx| {
                        let w = lp_col_indices[n]
                            .get(p_idx)
                            .and_then(|&ci| {
                                if ci != usize::MAX {
                                    last_col_vals.get(ci).copied()
                                } else {
                                    None
                                }
                            })
                            .unwrap_or(0.0);
                        (p_idx, w)
                    })
                    .collect();
                ranked.sort_by(|a, b| b.1.partial_cmp(&a.1).unwrap_or(std::cmp::Ordering::Equal));
                for &(p_idx, _) in ranked.iter().take(8) {
                    if pats.len() >= 9 {
                        break;
                    }
                    let slice = pools[n][p_idx].shifts[w_start..w_end].to_vec();
                    if pat_seen.insert(hash_shift_row(&slice)) {
                        for (i, d) in (w_start..w_end).enumerate() {
                            full_row[d] = slice[i].map(|s| SlotAssign { shift: s, skill: pk });
                        }
                        if let Some(c) = eval_nurse_horizon(n, &full_row, prob) {
                            pats.push(WinPat {
                                shifts: slice,
                                skills: None,
                                full_cost: c,
                            });
                        }
                    }
                }

                let mut local_cands: Vec<(f64, Vec<Option<u8>>)> = Vec::new();
                for i in 0..w_len {
                    if base_sh[i].is_some() {
                        let mut c1 = base_sh.clone();
                        c1[i] = None;
                        for (j, dj) in (w_start..w_end).enumerate() {
                            full_row[dj] = c1[j].map(|s| SlotAssign { shift: s, skill: pk });
                        }
                        if let Some(cost) = eval_nurse_horizon(n, &full_row, prob) {
                            let d_sum: f64 = (0..w_len)
                                .filter_map(|j| {
                                    c1[j].map(|s| ds_duals[n][(w_start + j) * ns + s as usize])
                                })
                                .sum();
                            local_cands.push((cost as f64 - d_sum, c1));
                        }
                    }
                    for s in 0..ns {
                        if base_sh[i] == Some(s as u8) {
                            continue;
                        }
                        let mut c1 = base_sh.clone();
                        c1[i] = Some(s as u8);
                        for (j, dj) in (w_start..w_end).enumerate() {
                            full_row[dj] = c1[j].map(|sh| SlotAssign {
                                shift: sh,
                                skill: pk,
                            });
                        }
                        if let Some(cost) = eval_nurse_horizon(n, &full_row, prob) {
                            let d_sum: f64 = (0..w_len)
                                .filter_map(|j| {
                                    c1[j].map(|sh| ds_duals[n][(w_start + j) * ns + sh as usize])
                                })
                                .sum();
                            local_cands.push((cost as f64 - d_sum, c1));
                        }
                    }
                    if i + 1 < w_len && base_sh[i] != base_sh[i + 1] {
                        let mut c1 = base_sh.clone();
                        c1.swap(i, i + 1);
                        for (j, dj) in (w_start..w_end).enumerate() {
                            full_row[dj] = c1[j].map(|sh| SlotAssign {
                                shift: sh,
                                skill: pk,
                            });
                        }
                        if let Some(cost) = eval_nurse_horizon(n, &full_row, prob) {
                            let d_sum: f64 = (0..w_len)
                                .filter_map(|j| {
                                    c1[j].map(|sh| ds_duals[n][(w_start + j) * ns + sh as usize])
                                })
                                .sum();
                            local_cands.push((cost as f64 - d_sum, c1));
                        }
                    }
                }
                local_cands
                    .sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal));
                for (_, c_sh) in local_cands {
                    if pats.len() >= 14 {
                        break;
                    }
                    if pat_seen.insert(hash_shift_row(&c_sh)) {
                        for (j, dj) in (w_start..w_end).enumerate() {
                            full_row[dj] = c_sh[j].map(|sh| SlotAssign {
                                shift: sh,
                                skill: pk,
                            });
                        }
                        if let Some(cost) = eval_nurse_horizon(n, &full_row, prob) {
                            pats.push(WinPat {
                                shifts: c_sh,
                                skills: None,
                                full_cost: cost,
                            });
                        }
                    }
                }
                win_pools.push(pats);
                pat_seens.push(pat_seen);
            }

            // Active window min/opt slots (subtracting frozen nurses when cohort-scoped)
            let mut w_min_slots: Vec<(usize, usize, usize, u16)> = Vec::new();
            let mut w_opt_slots: Vec<(usize, usize, usize, u16)> = Vec::new();
            let mut w_slot_to_min = vec![usize::MAX; w_len * ns * nk];
            let mut w_slot_to_opt = vec![usize::MAX; w_len * ns * nk];
            for i in 0..w_len {
                let d = w_start + i;
                for s in 0..ns {
                    for k in 0..nk {
                        let g_slot = prob.req_idx(d, s, k);
                        let w_slot = (i * ns + s) * nk + k;
                        let fixed = win_fixed_cov[w_slot];
                        let r_min = prob.min_req[g_slot].saturating_sub(fixed);
                        if r_min > 0 {
                            w_slot_to_min[w_slot] = w_min_slots.len();
                            w_min_slots.push((i, s, k, r_min));
                        }
                        let r_opt = prob.opt_req[g_slot].saturating_sub(fixed);
                        if r_opt > 0 {
                            w_slot_to_opt[w_slot] = w_opt_slots.len();
                            w_opt_slots.push((i, s, k, r_opt));
                        }
                    }
                }
            }

            // Step B: Multi-Round (2-3 Passes) Window LP Relaxation -> Window Duals -> RCSP Pricing
            let mut win_pi = vec![0.0f64; w_len * ns * nk];
            let mut win_ds_duals = vec![vec![0.0f64; td * ns]; win_k];
            let max_lp_rounds = if w_len >= 18 { 2usize } else { 3usize };
            for lp_round in 0..max_lp_rounds {
                if lp_round > 0 && win_sweep_ms.saturating_sub(sweep_start.elapsed().as_millis() as u64) < 350 {
                    break;
                }
                win_pi.fill(0.0);
                let mut lp_pb = ColProblem::default();
                let mut lp_n_rows: Vec<Row> = Vec::with_capacity(win_k);
                for _ in 0..win_k {
                    lp_n_rows.push(lp_pb.add_row(1.0..=1.0));
                }
                let lp_min_base = win_k;
                let mut lp_min_rows: Vec<Row> = Vec::with_capacity(w_min_slots.len());
                for &(_, _, _, min_r) in &w_min_slots {
                    lp_min_rows.push(lp_pb.add_row((min_r as f64)..));
                }
                let lp_opt_base = lp_min_base + w_min_slots.len();
                let mut lp_opt_rows: Vec<Row> = Vec::with_capacity(w_opt_slots.len());
                for &(_, _, _, opt_r) in &w_opt_slots {
                    lp_opt_rows.push(lp_pb.add_row((opt_r as f64)..));
                }
                let lp_link_base = lp_opt_base + w_opt_slots.len();
                let mut lp_link_rows: Vec<Row> =
                    Vec::with_capacity(multi_masks.len() * w_len * ns);
                let mut lp_link_idx = vec![usize::MAX; multi_masks.len() * w_len * ns];
                for m_group in 0..multi_masks.len() {
                    for i in 0..w_len {
                        for s in 0..ns {
                            let idx = (m_group * w_len + i) * ns + s;
                            lp_link_idx[idx] = lp_link_base + lp_link_rows.len();
                            lp_link_rows.push(lp_pb.add_row(0.0..=0.0));
                        }
                    }
                }

                for (ai, &n) in win_active.iter().enumerate() {
                    let m_group = nurse_mask_idx[n];
                    for pat in &win_pools[ai] {
                        let mut factors = Vec::with_capacity(w_len * 2 + 1);
                        factors.push((lp_n_rows[ai], 1.0));
                        for (i, cell) in pat.shifts.iter().enumerate() {
                            if let Some(s_u8) = *cell {
                                let s = s_u8 as usize;
                                if m_group != usize::MAX {
                                    let l_row = lp_link_rows
                                        [lp_link_idx[(m_group * w_len + i) * ns + s] - lp_link_base];
                                    factors.push((l_row, -1.0));
                                } else {
                                    let w_slot = (i * ns + s) * nk + single_skill[n];
                                    let m_idx = w_slot_to_min[w_slot];
                                    if m_idx != usize::MAX {
                                        factors.push((lp_min_rows[m_idx], 1.0));
                                    }
                                    let o_idx = w_slot_to_opt[w_slot];
                                    if o_idx != usize::MAX {
                                        factors.push((lp_opt_rows[o_idx], 1.0));
                                    }
                                }
                            }
                        }
                        lp_pb.add_column(pat.full_cost as f64, 0.0..=1.0, &factors);
                    }
                }
                for (m_group, &mask) in multi_masks.iter().enumerate() {
                    for i in 0..w_len {
                        for s in 0..ns {
                            let l_row = lp_link_rows
                                [lp_link_idx[(m_group * w_len + i) * ns + s] - lp_link_base];
                            for k in 0..nk {
                                if (mask & (1u32 << k)) == 0 {
                                    continue;
                                }
                                let mut z_factors = Vec::with_capacity(3);
                                z_factors.push((l_row, 1.0));
                                let w_slot = (i * ns + s) * nk + k;
                                let m_idx = w_slot_to_min[w_slot];
                                if m_idx != usize::MAX {
                                    z_factors.push((lp_min_rows[m_idx], 1.0));
                                }
                                let o_idx = w_slot_to_opt[w_slot];
                                if o_idx != usize::MAX {
                                    z_factors.push((lp_opt_rows[o_idx], 1.0));
                                }
                                lp_pb.add_column(0.0, 0.0.., &z_factors);
                            }
                        }
                    }
                }
                for o_idx in 0..w_opt_slots.len() {
                    lp_pb.add_column(opt_w, 0.0.., &[(lp_opt_rows[o_idx], 1.0)]);
                }

                let mut lp_model = Model::new(lp_pb);
                lp_model.make_quiet();
                lp_model.set_option("threads", 1);
                lp_model.set_sense(Sense::Minimise);
                let lp_solved = lp_model.solve();
                if lp_solved.status() != HighsModelStatus::Optimal {
                    break;
                }
                let duals = lp_solved.get_solution().dual_rows().to_vec();
                for (m_idx, &(i, s, k, _)) in w_min_slots.iter().enumerate() {
                    win_pi[(i * ns + s) * nk + k] += duals[lp_min_base + m_idx].max(0.0);
                }
                for (o_idx, &(i, s, k, _)) in w_opt_slots.iter().enumerate() {
                    win_pi[(i * ns + s) * nk + k] += duals[lp_opt_base + o_idx].max(0.0);
                }
                for (ai, &n) in win_active.iter().enumerate() {
                    let m_group = nurse_mask_idx[n];
                    for i in 0..w_len {
                        let d = w_start + i;
                        for s in 0..ns {
                            if m_group != usize::MAX {
                                let raw = lp_link_idx[(m_group * w_len + i) * ns + s];
                                win_ds_duals[ai][d * ns + s] = (-duals[raw]).max(0.0);
                            } else {
                                win_ds_duals[ai][d * ns + s] =
                                    win_pi[(i * ns + s) * nk + single_skill[n]];
                            }
                        }
                    }
                }

                let pareto_k = if w_len >= 18 {
                    6
                } else if lp_round == 0 {
                    8
                } else {
                    4
                };
                let rcsp_priced: Vec<Vec<Vec<Option<SlotAssign>>>> = (0..win_k)
                    .into_par_iter()
                    .map(|ai| {
                        let n = win_active[ai];
                        let mut arc_masks = vec![[ArcMask::Free; 4]; td];
                        for d in 0..td {
                            if d < w_start || d >= w_end {
                                if let Some(a) = state.get(n, d) {
                                    for s in 0..ns.min(4) {
                                        arc_masks[d][s] = if s == a.shift as usize {
                                            ArcMask::Required
                                        } else {
                                            ArcMask::Forbidden
                                        };
                                    }
                                } else {
                                    for s in 0..ns.min(4) {
                                        arc_masks[d][s] = ArcMask::Forbidden;
                                    }
                                }
                            }
                        }
                        let mut scratch = RcspScratchHorizon::new(td, ns);
                        solve_nurse_rcsp_with_context(
                            n,
                            &win_ds_duals[ai],
                            &zero_bias,
                            &zero_off,
                            &arc_masks,
                            prob,
                            &mut scratch,
                            DUAL_SCALE,
                            pareto_k,
                        )
                    })
                    .collect();

                let mut added_in_round = 0usize;
                for (ai, &n) in win_active.iter().enumerate() {
                    let mut full_row: Vec<Option<SlotAssign>> = state.nurse_row(n).to_vec();
                    let pk = if nurse_mask_idx[n] == usize::MAX {
                        single_skill[n] as u8
                    } else {
                        prob.nurse_primary_skill[n]
                    };
                    for sched in &rcsp_priced[ai] {
                        let slice = to_shift_row(&sched[w_start..w_end]);
                        if pat_seens[ai].insert(hash_shift_row(&slice)) {
                            for (i, d) in (w_start..w_end).enumerate() {
                                full_row[d] = slice[i].map(|s| SlotAssign { shift: s, skill: pk });
                            }
                            if let Some(cost) = eval_nurse_horizon(n, &full_row, prob) {
                                win_pools[ai].push(WinPat {
                                    shifts: slice,
                                    skills: None,
                                    full_cost: cost,
                                });
                                added_in_round += 1;
                            }
                        }
                    }
                }
                if added_in_round == 0 {
                    break;
                }
            }

            // Step C: 2-Skill Variant Materialization for Multi-Skilled Nurses
            for (ai, &n) in win_active.iter().enumerate() {
                if nurse_mask_idx[n] == usize::MAX {
                    continue;
                }
                let mask = prob.nurse_skills_mask[n];
                let num_base = win_pools[ai].len().min(3);
                let mut mat_pats: Vec<WinPat> = Vec::with_capacity(4);
                for p_idx in 0..num_base {
                    let pat = &win_pools[ai][p_idx];
                    if pat.skills.is_some() {
                        continue;
                    }
                    let mut sk_best: Vec<Option<u8>> = vec![None; w_len];
                    let mut sk_alt: Vec<Option<u8>> = vec![None; w_len];
                    let mut alt_diff = false;
                    for i in 0..w_len {
                        let Some(s_u8) = pat.shifts[i] else {
                            continue;
                        };
                        let s = s_u8 as usize;
                        let mut k1 = prob.nurse_primary_skill[n] as usize;
                        let mut s1 = f64::NEG_INFINITY;
                        let mut k2 = k1;
                        let mut s2 = f64::NEG_INFINITY;
                        for k in 0..nk {
                            if (mask & (1u32 << k)) == 0 {
                                continue;
                            }
                            let g_slot = prob.req_idx(w_start + i, s, k);
                            let opt_def =
                                prob.opt_req[g_slot].saturating_sub(state.coverage[g_slot]) as f64;
                            let sc = win_pi[(i * ns + s) * nk + k] + opt_def * 0.1;
                            if sc > s1 {
                                s2 = s1;
                                k2 = k1;
                                s1 = sc;
                                k1 = k;
                            } else if sc > s2 {
                                s2 = sc;
                                k2 = k;
                            }
                        }
                        sk_best[i] = Some(k1 as u8);
                        sk_alt[i] = Some(k2 as u8);
                        if k2 != k1 {
                            alt_diff = true;
                        }
                    }
                    mat_pats.push(WinPat {
                        shifts: pat.shifts.clone(),
                        skills: Some(sk_best),
                        full_cost: pat.full_cost,
                    });
                    if alt_diff && mat_pats.len() < 4 {
                        mat_pats.push(WinPat {
                            shifts: pat.shifts.clone(),
                            skills: Some(sk_alt),
                            full_cost: pat.full_cost,
                        });
                    }
                    if mat_pats.len() >= 2 {
                        break;
                    }
                }
                win_pools[ai].extend(mat_pats);
            }

            let total_win_cols: usize = win_pools.iter().map(|p| p.len()).sum();
            last_mip_cols = total_win_cols;

            // Step D: Build & Solve Zero-Big-M Window Set-Partitioning 0-1 MIP
            let mut cell_used = vec![false; multi_masks.len() * w_len * ns];
            for (ai, &n) in win_active.iter().enumerate() {
                let m_group = nurse_mask_idx[n];
                if m_group == usize::MAX {
                    continue;
                }
                for pat in &win_pools[ai] {
                    if pat.skills.is_some() {
                        continue;
                    }
                    for (i, cell) in pat.shifts.iter().enumerate() {
                        if let Some(s_u8) = *cell {
                            cell_used[(m_group * w_len + i) * ns + s_u8 as usize] = true;
                        }
                    }
                }
            }

            let mut mip_pb = ColProblem::default();
            let mut m_nurse_rows: Vec<Row> = Vec::with_capacity(win_k);
            for _ in 0..win_k {
                m_nurse_rows.push(mip_pb.add_row(1.0..=1.0));
            }
            let mut m_min_rows: Vec<Row> = Vec::with_capacity(w_min_slots.len());
            for &(_, _, _, min_r) in &w_min_slots {
                m_min_rows.push(mip_pb.add_row((min_r as f64)..));
            }
            let mut m_opt_rows: Vec<Row> = Vec::with_capacity(w_opt_slots.len());
            for &(_, _, _, opt_r) in &w_opt_slots {
                m_opt_rows.push(mip_pb.add_row((opt_r as f64)..));
            }
            let mut m_agg_link_rows: Vec<Option<Row>> = vec![None; multi_masks.len() * w_len * ns];
            for idx in 0..cell_used.len() {
                if cell_used[idx] {
                    m_agg_link_rows[idx] = Some(mip_pb.add_row(0.0..=0.0));
                }
            }

            let mut col_ranges: Vec<(usize, usize)> = Vec::with_capacity(win_k);
            for (ai, &n) in win_active.iter().enumerate() {
                let s_col = mip_pb.num_cols();
                let m_group = nurse_mask_idx[n];
                for pat in &win_pools[ai] {
                    let mut factors = Vec::with_capacity(w_len * 2 + 1);
                    factors.push((m_nurse_rows[ai], 1.0));
                    for (i, cell) in pat.shifts.iter().enumerate() {
                        if let Some(s_u8) = *cell {
                            let s = s_u8 as usize;
                            if let Some(ref sk_vec) = pat.skills {
                                let k = sk_vec[i].unwrap_or(prob.nurse_primary_skill[n]) as usize;
                                let w_slot = (i * ns + s) * nk + k;
                                let m_idx = w_slot_to_min[w_slot];
                                if m_idx != usize::MAX {
                                    factors.push((m_min_rows[m_idx], 1.0));
                                }
                                let o_idx = w_slot_to_opt[w_slot];
                                if o_idx != usize::MAX {
                                    factors.push((m_opt_rows[o_idx], 1.0));
                                }
                            } else if m_group != usize::MAX {
                                if let Some(l_row) = m_agg_link_rows[(m_group * w_len + i) * ns + s] {
                                    factors.push((l_row, -1.0));
                                }
                            } else {
                                let w_slot = (i * ns + s) * nk + single_skill[n];
                                let m_idx = w_slot_to_min[w_slot];
                                if m_idx != usize::MAX {
                                    factors.push((m_min_rows[m_idx], 1.0));
                                }
                                let o_idx = w_slot_to_opt[w_slot];
                                if o_idx != usize::MAX {
                                    factors.push((m_opt_rows[o_idx], 1.0));
                                }
                            }
                        }
                    }
                    mip_pb.add_integer_column(pat.full_cost as f64, 0.0..=1.0, &factors);
                }
                col_ranges.push((s_col, mip_pb.num_cols()));
            }

            for (m_group, &mask) in multi_masks.iter().enumerate() {
                for i in 0..w_len {
                    for s in 0..ns {
                        let Some(l_row) = m_agg_link_rows[(m_group * w_len + i) * ns + s] else {
                            continue;
                        };
                        for k in 0..nk {
                            if (mask & (1u32 << k)) == 0 {
                                continue;
                            }
                            let mut z_factors = Vec::with_capacity(3);
                            z_factors.push((l_row, 1.0));
                            let w_slot = (i * ns + s) * nk + k;
                            let m_idx = w_slot_to_min[w_slot];
                            if m_idx != usize::MAX {
                                z_factors.push((m_min_rows[m_idx], 1.0));
                            }
                            let o_idx = w_slot_to_opt[w_slot];
                            if o_idx != usize::MAX {
                                z_factors.push((m_opt_rows[o_idx], 1.0));
                            }
                            mip_pb.add_integer_column(0.0, 0.0.., &z_factors);
                        }
                    }
                }
            }
            for o_idx in 0..w_opt_slots.len() {
                mip_pb.add_column(opt_w, 0.0.., &[(m_opt_rows[o_idx], 1.0)]);
            }

            let mip_cap_ms = if w_len >= 18 {
                rem_sweep_ms.min(1_800)
            } else {
                rem_sweep_ms.min(2_500)
            };
            let mut mip_model = Model::new(mip_pb);
            mip_model.make_quiet();
            mip_model.set_option("threads", 1);
            mip_model.set_option("time_limit", (mip_cap_ms as f64) / 1000.0);
            mip_model.set_option("mip_rel_gap", 0.0);
            mip_model.set_sense(Sense::Minimise);
            let mip_solved = mip_model.solve();
            mip_status = format!("{:?}(c{},w={}..{})", mip_solved.status(), cycle, w_start, w_end);

            if matches!(
                mip_solved.status(),
                HighsModelStatus::Optimal
                    | HighsModelStatus::ReachedTimeLimit
                    | HighsModelStatus::ReachedIterationLimit
                    | HighsModelStatus::ObjectiveBound
                    | HighsModelStatus::ObjectiveTarget
            ) {
                let sol = mip_solved.get_solution();
                let vals = sol.columns();
                if vals.len() >= col_ranges.last().map(|r| r.1).unwrap_or(0) {
                    let mut cand = state.clone();
                    let mut valid = true;
                    for (ai, &n) in win_active.iter().enumerate() {
                        let (s_col, e_col) = col_ranges[ai];
                        let Some(chosen_p) = (s_col..e_col).position(|c_idx| vals[c_idx] > 0.5)
                        else {
                            valid = false;
                            break;
                        };
                        let pk = if nurse_mask_idx[n] == usize::MAX {
                            single_skill[n] as u8
                        } else {
                            prob.nurse_primary_skill[n]
                        };
                        let pat = &win_pools[ai][chosen_p];
                        for (i, d) in (w_start..w_end).enumerate() {
                            cand.nurse_row_mut(n)[d] = pat.shifts[i].map(|s| {
                                let sk = pat
                                    .skills
                                    .as_ref()
                                    .and_then(|sv| sv[i])
                                    .unwrap_or(pk);
                                SlotAssign {
                                    shift: s,
                                    skill: sk,
                                }
                            });
                        }
                    }
                    if valid {
                        let mut hc2_ok = true;
                        for d in w_start..w_end {
                            for s in 0..ns {
                                if !reassign_day_shift_skills_exact_pub(&mut cand, prob, d, s) {
                                    hc2_ok = false;
                                    break;
                                }
                            }
                            if !hc2_ok {
                                break;
                            }
                        }
                        if hc2_ok {
                            polish_horizon_deterministic(&mut cand, prob);
                            if cand.recompute_totals(prob).is_ok() {
                                let c_cost = cand.total_cost();
                                mip_cost = mip_cost.min(c_cost);
                                if c_cost < state.total_cost() {
                                    *state = cand.clone();
                                    improved = true;
                                    cycle_improved = true;
                                    eprintln!(
                                        "  [STEP2-WIN] c={} w={}..{} status={} cols={} cost={} (improved)",
                                        cycle, w_start, w_end, mip_status, total_win_cols, c_cost
                                    );
                                }
                                if out_rosters.iter().all(|r| r.total_cost() != c_cost) {
                                    out_rosters.push(cand);
                                }
                            }
                        }
                    }
                }
            }
        }

        // Cycle Cold Seam Polish
        let mut seam_cand = state.clone();
        let seam_snaps = polish_horizon_cold_seam(prob, &mut seam_cand, cold_ms, seed + cycle as u64);
        if seam_cand.recompute_totals(prob).is_ok() {
            let s_cost = seam_cand.total_cost();
            if s_cost < state.total_cost() {
                *state = seam_cand.clone();
                improved = true;
                cycle_improved = true;
            }
            if out_rosters.iter().all(|r| r.total_cost() != s_cost) {
                out_rosters.push(seam_cand);
            }
        }
        for snap in seam_snaps {
            if out_rosters.len() < 16 && out_rosters.iter().all(|r| r.total_cost() != snap.total_cost()) {
                out_rosters.push(snap);
            }
        }

        // Cycle Elite UnionMIP recombination across accumulated window & seam elites
        out_rosters.sort_by_key(|r| r.total_cost());
        out_rosters.truncate(12);
        if out_rosters.first().map(|r| r.total_cost()) != Some(state.total_cost()) {
            out_rosters.insert(0, state.clone());
        }
        let mut cyc_extra = harvest_leave_one_out_columns(prob, state);
        let bridge_cols = generate_bridge_columns_28d(prob, state, &ds_duals);
        for n in 0..num_n {
            for r in &lp_active_cols[n] {
                cyc_extra[n].push(r.clone());
            }
            for r in &bridge_cols[n] {
                cyc_extra[n].push(r.clone());
            }
        }

        // SUB28: 28-Day LP-Guided Sub-Fleet Exact MIP (K = 22 coupled nurses across all 28 days)
        let sub_k = 22usize.min(num_n);
        let sub_ms = rem_total_ms.min(2_500);
        if sub_k >= 4 {
            let mut over_ranked: Vec<(usize, f64)> = (0..num_n)
                .map(|n| {
                    let c = &prob.contracts[prob.nurse_contract[n]];
                    let worked = prob.nurse_history[n].init_assignments as usize
                        + state.nurse_row(n).iter().filter(|a| a.is_some()).count();
                    let over = worked.saturating_sub(c.max_assignments as usize) as f64;
                    let sc = over * 30.0 + (state.nurse_penalties[n] as f64) + lp_frac_score[n] * 25.0;
                    (n, sc)
                })
                .collect();
            over_ranked.sort_by(|a, b| b.1.partial_cmp(&a.1).unwrap_or(std::cmp::Ordering::Equal));

            let mut slack_ranked: Vec<(usize, f64)> = (0..num_n)
                .map(|n| {
                    let c = &prob.contracts[prob.nurse_contract[n]];
                    let worked = prob.nurse_history[n].init_assignments as usize
                        + state.nurse_row(n).iter().filter(|a| a.is_some()).count();
                    let slack = if c.max_assignments >= 20 {
                        c.max_assignments.saturating_sub(worked as u16) as f64
                    } else {
                        0.0
                    };
                    let sc = slack * 20.0
                        + if is_multi[n] { 8.0 } else { 0.0 }
                        + lp_frac_score[n] * 20.0;
                    (n, sc)
                })
                .collect();
            slack_ranked.sort_by(|a, b| b.1.partial_cmp(&a.1).unwrap_or(std::cmp::Ordering::Equal));

            let mut in_s = vec![false; num_n];
            let mut sub: Vec<usize> = Vec::with_capacity(sub_k);
            let o_off = (cycle * 3) % num_n.max(1);
            for i in 0..num_n {
                if sub.len() >= sub_k / 2 {
                    break;
                }
                let n = over_ranked[(o_off + i) % num_n].0;
                if !in_s[n] {
                    in_s[n] = true;
                    sub.push(n);
                }
            }
            let s_off = (cycle * 3) % num_n.max(1);
            for i in 0..num_n {
                if sub.len() >= sub_k {
                    break;
                }
                let n = slack_ranked[(s_off + i) % num_n].0;
                if !in_s[n] {
                    in_s[n] = true;
                    sub.push(n);
                }
            }
            if let Some((sub_cand, sub_status)) = solve_subfleet_28d_exact_mip(
                prob,
                state,
                &sub,
                &lp_active_cols,
                &bridge_cols,
                &out_rosters,
                sub_ms,
            ) {
                improved = true;
                cycle_improved = true;
                mip_cost = mip_cost.min(state.total_cost());
                out_rosters.insert(0, sub_cand);
                eprintln!(
                    "  [STEP2-SUB28] c={} k={} status={} cost={} (improved)",
                    cycle,
                    sub.len(),
                    sub_status,
                    state.total_cost()
                );
            }
        }

        if let Some((merged, _cols, u_status)) =
            solve_elite_union_mip_with_extra(prob, &out_rosters, &cyc_extra, union_ms)
        {
            if merged.total_cost() < state.total_cost() {
                *state = merged.clone();
                improved = true;
                cycle_improved = true;
                mip_cost = mip_cost.min(state.total_cost());
                out_rosters.insert(0, merged);
                eprintln!(
                    "  [STEP2-CYCLE-UNION] c={} status={} cost={} (improved)",
                    cycle,
                    u_status,
                    state.total_cost()
                );
            }
        }
        if cycle_improved {
            no_imp_cycles = 0;
        } else {
            no_imp_cycles += 1;
        }
        cycle += 1;
    }

    (
        CgResult {
            initial_cost,
            lp_bound,
            dive_cost: mip_cost,
            mip_cost,
            final_cost: state.total_cost(),
            cg_iters,
            total_columns: last_mip_cols,
            mip_status,
            improved,
        },
        out_rosters,
    )
}

/// Step-2 Base-Anchored Post-Optimization (`35%` CG LP + `35%` <=650-col Pure MIP Waves + `30%` Cold Seam Polish).
/// Strictly monotonic: initializes `state = base_state` (`0 HC`) and rejects any candidate
/// that fails `recompute_totals` or has `cost >= state.total_cost()`.
pub fn polish_step2_from_base_roster(
    prob: &HorizonProblem,
    base_state: &HorizonState,
    state: &mut HorizonState,
    cg_budget_ms: u64,
    mip_budget_ms: u64,
    seam_budget_ms: u64,
    seed: u64,
) -> CgResult {
    *state = base_state.clone();
    let loo_cols = harvest_leave_one_out_columns(prob, base_state);

    let (mut res, mut p3_rosters) = polish_horizon_closed_loop_cg_mip(
        prob,
        &[base_state.clone()],
        &loo_cols,
        state,
        cg_budget_ms,
        mip_budget_ms,
        seed,
    );

    // Phase 2C: Low-Temperature Cold Seam Polish (T = 3.0 -> 0.05) + Final UnionMIP
    let cold_ms = ((seam_budget_ms * 80) / 100).max(500);
    let union_ms = seam_budget_ms.saturating_sub(cold_ms).clamp(1_500, 5_000);

    let mut seam_cand = state.clone();
    let mut seam_elites = polish_horizon_cold_seam(prob, &mut seam_cand, cold_ms, seed);
    if seam_cand.recompute_totals(prob).is_ok() && seam_cand.total_cost() < state.total_cost() {
        *state = seam_cand;
        res.improved = true;
    }

    p3_rosters.insert(0, state.clone());
    seam_elites.extend(p3_rosters);
    let final_loo = harvest_leave_one_out_columns(prob, state);
    if let Some((merged, _cols, status)) =
        solve_elite_union_mip_with_extra(prob, &seam_elites, &final_loo, union_ms)
    {
        if merged.total_cost() < state.total_cost() {
            *state = merged;
            res.mip_status = format!("{}+{}", res.mip_status, status);
            res.improved = true;
        }
    }

    res.final_cost = state.total_cost();
    res
}

#[cfg(test)]
mod tests {
    use highs::{ColProblem, HighsModelStatus, Model, Sense};

    #[test]
    fn test_highs_dual_sign_convention() {
        let mut pb = ColProblem::default();
        let r_conv = pb.add_row(1.0..=1.0);
        let r_cov = pb.add_row(0.4..);
        pb.add_column(5.0, 0.0..=1.0, &[(r_conv, 1.0), (r_cov, 1.0)]);
        pb.add_column(2.0, 0.0..=1.0, &[(r_conv, 1.0)]);
        let mut m = Model::new(pb);
        m.make_quiet();
        m.set_sense(Sense::Minimise);
        let solved = m.solve();
        assert_eq!(solved.status(), HighsModelStatus::Optimal);
        let sol = solved.get_solution();
        let duals = sol.dual_rows();
        assert!((duals[0] - 2.0).abs() < 1e-6, "alpha={}", duals[0]);
        assert!((duals[1] - 3.0).abs() < 1e-6, "pi={}", duals[1]);
    }
}
