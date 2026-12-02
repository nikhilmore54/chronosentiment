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
use rayon::prelude::*;

use crate::inrc::horizon28::{
    eval_nurse_horizon, polish_horizon_deterministic, solve_nurse_horizon_rcsp,
    solve_nurse_horizon_rcsp_for_duals, solve_nurse_horizon_rcsp_with_ds_bias, HorizonProblem,
    HorizonState, RcspScratchHorizon, SlotAssign,
};

const DUAL_SCALE: i64 = 1000;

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
    let num_slots = prob.total_days * prob.num_shifts * prob.num_skills;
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

    let mut pools: Vec<Vec<NurseColumn>> = vec![Vec::new(); num_n];
    let mut seen: Vec<HashSet<u64>> = vec![HashSet::new(); num_n];
    for st in elites {
        for n in 0..num_n {
            let row = st.nurse_row(n).to_vec();
            let h = hash_row(&row);
            if seen[n].insert(h) {
                if let Some(cost) = eval_nurse_horizon(n, &row, prob) {
                    pools[n].push(NurseColumn { row, cost });
                }
            }
        }
    }
    let col_budget = if time_limit_ms >= 5_000 { 1_800 } else { 1_050 };
    let max_per_nurse =
        (col_budget / num_n.max(1)).max(if time_limit_ms >= 5_000 { 12 } else { 6 });
    if extra_cols.len() == num_n {
        for n in 0..num_n {
            for row in &extra_cols[n] {
                if pools[n].len() >= max_per_nurse {
                    break;
                }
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
    let total_cols: usize = pools.iter().map(|p| p.len()).sum();
    if total_cols <= num_n {
        return None;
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

    let mut col_ranges: Vec<(usize, usize)> = Vec::with_capacity(num_n);
    let mut warm_cols: Vec<f64> = Vec::new();
    for n in 0..num_n {
        let nr = nurse_rows[n];
        let start_col = mip_pb.num_cols();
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
            mip_pb.add_integer_column(col.cost as f64, 0.0..=1.0, &factors);
            warm_cols.push(if p_idx == 0 { 1.0 } else { 0.0 });
        }
        col_ranges.push((start_col, mip_pb.num_cols()));
    }

    for (o_idx, &(slot_idx, opt_r)) in opt_slots.iter().enumerate() {
        mip_pb.add_column(opt_w, 0.0.., &[(opt_rows[o_idx], 1.0)]);
        let u_val = opt_r.saturating_sub(elites[0].coverage[slot_idx]) as f64;
        warm_cols.push(u_val);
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
    if cand.recompute_totals(prob).is_err() {
        return None;
    }
    polish_horizon_deterministic(&mut cand, prob);
    if cand.recompute_totals(prob).is_ok() && cand.total_cost() < elites[0].total_cost() {
        Some((cand, total_cols, status_str))
    } else {
        None
    }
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
