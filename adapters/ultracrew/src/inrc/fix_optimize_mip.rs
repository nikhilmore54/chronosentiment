//! `ultracrew::inrc::fix_optimize_mip` — Stage-3 Subproblem Fix-and-Optimize Matheuristic (`highs`).
//!
//! Operates directly on a certified `0 HC` 28-day `HorizonState` by iteratively unfreezing:
//! 1. Mixed-contract 28-day cohorts (`K = 10` nurses: highest `S1_over` PartTime/HalfTime/20Percent
//!    paired with slack `FullTime` and multi-skilled bridge nurses) across all `total_days`,
//!    simultaneously coordinating multi-day block drops and cross-contract handoffs.
//! 2. 7-day sliding time-window subproblems (`24` active nurses across `[w0 .. w0 + 7]`)
//!    with exact carry-in/carry-out streak accounting.
//!
//! Every sub-MILP is warm-started via `try_set_solution`, capped at `0.28s`, and verified with
//! `HorizonState::recompute_totals` before acceptance (`0 HC`, strict monotonic improvement).

use std::time::Instant;

use highs::{Col, HighsModelStatus, Model, RowProblem, Sense};
use rand::rngs::StdRng;
use rand::{Rng, SeedableRng};

use crate::inrc::horizon28::{
    polish_horizon_deterministic, HorizonProblem, HorizonState, SlotAssign,
};

#[derive(Clone, Debug)]
pub struct FixOptResult {
    pub initial_cost: u32,
    pub final_cost: u32,
    pub subproblems_solved: usize,
    pub subproblems_improved: usize,
}

/// Runs Fix-and-Optimize Sub-MILP polishing over a certified `0 HC` `HorizonState`.
/// Alternates 28-day targeted mixed-cohort waves (`K <= 30`, full fleet when `N <= 30`)
/// with 7-day full-fleet seam windows (`all N nurses x [w0 .. w0 + 7]`).
pub fn polish_horizon_fix_optimize(
    prob: &HorizonProblem,
    state: &mut HorizonState,
    time_budget_ms: u64,
    seed: u64,
) -> FixOptResult {
    let start = Instant::now();
    let initial_cost = state.total_cost();
    let mut rng = StdRng::seed_from_u64(seed ^ 0xF1E2_D3C4_B5A6_9788);
    let mut subproblems_solved = 0usize;
    let mut subproblems_improved = 0usize;

    let k_sub = 8usize.min(prob.num_nurses);
    let k_win7 = 12usize.min(prob.num_nurses);
    let wave28_cap_ms: u64 = 1_500u64.min((time_budget_ms * 60) / 100).max(250);
    let wave7_cap_ms: u64 = 800u64.min((time_budget_ms * 40) / 100).max(250);

    let w7_candidates = [0usize, 7, 14, 21, 4, 11, 18];
    let mut round = 0usize;

    while (start.elapsed().as_millis() as u64) + 150 < time_budget_ms {
        // 1. 28-day targeted mixed-cohort wave (`K = 8` nurses across all 28 days)
        let rem1 = time_budget_ms.saturating_sub(start.elapsed().as_millis() as u64);
        if rem1 < 150 {
            break;
        }
        let subset = select_mixed_cohort(prob, state, k_sub, round, &mut rng);
        subproblems_solved += 1;
        let cap1 = rem1.min(wave28_cap_ms);
        if solve_nurse_subset_mip(prob, state, &subset, 0, prob.total_days, cap1) {
            subproblems_improved += 1;
            polish_horizon_deterministic(state, prob);
            let _ = state.recompute_totals(prob);
        }

        // 2. 7-day seam window (`K = 12` targeted nurses x `[w7_start .. w7_start + 7]`)
        let rem2 = time_budget_ms.saturating_sub(start.elapsed().as_millis() as u64);
        if rem2 >= 200 && prob.total_days > 7 {
            let win7 = 7usize.min(prob.total_days);
            let max_s7 = prob.total_days.saturating_sub(win7);
            let w7_start = w7_candidates[round % w7_candidates.len()].min(max_s7);
            let subset7 = select_mixed_cohort(prob, state, k_win7, round + 1, &mut rng);
            subproblems_solved += 1;
            let cap2 = rem2.min(wave7_cap_ms);
            if solve_nurse_subset_mip(
                prob,
                state,
                &subset7,
                w7_start,
                w7_start + win7,
                cap2,
            ) {
                subproblems_improved += 1;
                polish_horizon_deterministic(state, prob);
                let _ = state.recompute_totals(prob);
            }
        }

        round += 1;
    }

    FixOptResult {
        initial_cost,
        final_cost: state.total_cost(),
        subproblems_solved,
        subproblems_improved,
    }
}

fn nurse_worked_total(prob: &HorizonProblem, state: &HorizonState, n: usize) -> u16 {
    let mut a = prob.nurse_history[n].init_assignments;
    for d in 0..prob.total_days {
        if state.get(n, d).is_some() {
            a += 1;
        }
    }
    a
}

fn select_mixed_cohort(
    prob: &HorizonProblem,
    state: &HorizonState,
    k: usize,
    round: usize,
    rng: &mut StdRng,
) -> Vec<usize> {
    let mut group1_over: Vec<(usize, u32)> = Vec::new();
    let mut group2_slack: Vec<(usize, u32)> = Vec::new();
    let mut group3_bridge: Vec<(usize, u32)> = Vec::new();
    let mut other_nurses: Vec<(usize, u32)> = Vec::new();

    // Identify days with active S8(opt_cov) deficits and their skill masks
    let mut deficit_day_skills = vec![0u32; prob.total_days];
    for d in 0..prob.total_days {
        let mut mask = 0u32;
        for s in 0..prob.num_shifts {
            for sk in 0..prob.num_skills {
                let idx = prob.req_idx(d, s, sk);
                if state.coverage[idx] < prob.opt_req[idx] {
                    mask |= 1u32 << sk;
                }
            }
        }
        deficit_day_skills[d] = mask;
    }

    let max_cap = prob
        .contracts
        .iter()
        .map(|c| c.max_assignments)
        .max()
        .unwrap_or(20);

    for n in 0..prob.num_nurses {
        let c = &prob.contracts[prob.nurse_contract[n]];
        let worked = nurse_worked_total(prob, state, n);
        let skills = prob.nurse_skills_mask[n];
        let mut wends = prob.nurse_history[n].init_working_weekends;
        for w in 0..prob.num_weeks {
            let sat = 7 * w + 5;
            let sun = 7 * w + 6;
            if state.get(n, sat).is_some() || (sun < prob.total_days && state.get(n, sun).is_some())
            {
                wends += 1;
            }
        }
        let wend_slack = c.max_working_weekends.saturating_sub(wends) as u32;

        if worked > c.max_assignments || (c.max_assignments < max_cap && state.nurse_penalties[n] > 0)
        {
            let over = worked.saturating_sub(c.max_assignments) as u32 * 20;
            let score = over + state.nurse_penalties[n] + rng.gen_range(0..15);
            group1_over.push((n, score));
        } else if worked < c.max_assignments {
            let slack = (c.max_assignments - worked) as u32;
            let c0_bonus = if c.max_assignments == max_cap { 50 } else { 0 };
            let score = c0_bonus + slack * 12 + wend_slack * 15 + rng.gen_range(0..10);
            group2_slack.push((n, score));
        } else {
            other_nurses.push((n, state.nurse_penalties[n] + rng.gen_range(0..10)));
        }

        if skills.count_ones() >= 2 {
            let mut def_hits = 0u32;
            for d in 0..prob.total_days {
                if (deficit_day_skills[d] & skills) != 0 {
                    def_hits += 1;
                }
            }
            if def_hits > 0 {
                group3_bridge.push((n, def_hits * 4 + skills.count_ones() * 10 + rng.gen_range(0..12)));
            }
        }
    }

    group1_over.sort_by(|a, b| b.1.cmp(&a.1));
    group2_slack.sort_by(|a, b| b.1.cmp(&a.1));
    group3_bridge.sort_by(|a, b| b.1.cmp(&a.1));
    other_nurses.sort_by(|a, b| b.1.cmp(&a.1));

    let mut chosen = Vec::with_capacity(k);
    let mut used = vec![false; prob.num_nurses];

    // Group 1: 10-12 highest S1_over + S6 + S2 nurses
    let g1_target = ((k * 4) / 10).clamp(1, 12).min(group1_over.len());
    let g1_off = if group1_over.len() > g1_target && round > 0 {
        rng.gen_range(0..(group1_over.len() - g1_target + 1).min(5))
    } else {
        0
    };
    for &(n, _) in group1_over.iter().skip(g1_off).take(g1_target) {
        if !used[n] {
            used[n] = true;
            chosen.push(n);
        }
    }

    let mut combined_mask = 0u32;
    for &n in &chosen {
        combined_mask |= prob.nurse_skills_mask[n];
    }
    if combined_mask == 0 {
        combined_mask = u32::MAX;
    }

    // Group 2: 10-12 C0 / slack nurses sharing overlapping skills with Group 1
    let g2_target = (chosen.len() + ((k * 4) / 10).clamp(1, 12)).min(k);
    for &(n, _) in &group2_slack {
        if chosen.len() >= g2_target {
            break;
        }
        if !used[n] && (prob.nurse_skills_mask[n] & combined_mask) != 0 {
            used[n] = true;
            chosen.push(n);
        }
    }
    for &(n, _) in &group2_slack {
        if chosen.len() >= g2_target {
            break;
        }
        if !used[n] {
            used[n] = true;
            chosen.push(n);
        }
    }

    // Group 3: 4-6 multi-skilled bridge nurses covering S8 deficit days
    let g3_target = (chosen.len() + 6).min(k);
    for &(n, _) in &group3_bridge {
        if chosen.len() >= g3_target {
            break;
        }
        if !used[n] {
            used[n] = true;
            chosen.push(n);
        }
    }

    // Fill remaining capacity up to k
    for &(n, _) in group1_over.iter().chain(group2_slack.iter()).chain(other_nurses.iter()) {
        if chosen.len() >= k {
            break;
        }
        if !used[n] {
            used[n] = true;
            chosen.push(n);
        }
    }

    chosen
}

/// Solves an exact compact INRC-II MILP over `subset` nurses and days `[d_start .. d_end)`.
/// Days outside `[d_start .. d_end)` and nurses outside `subset` remain fixed.
pub fn solve_nurse_subset_mip(
    prob: &HorizonProblem,
    state: &mut HorizonState,
    subset: &[usize],
    d_start: usize,
    d_end: usize,
    time_limit_ms: u64,
) -> bool {
    if subset.is_empty() || d_start >= d_end || d_end > prob.total_days {
        return false;
    }

    let td = prob.total_days;
    let ns = prob.num_shifts;
    let nk = prob.num_skills;
    let w_len = d_end - d_start;
    let w = &prob.weights;

    // Residual coverage from frozen nurses (and frozen days for subset nurses)
    let mut frozen_cov = state.coverage.clone();
    for &n in subset {
        for d in d_start..d_end {
            if let Some(a) = state.get(n, d) {
                let idx = prob.req_idx(d, a.shift as usize, a.skill as usize);
                frozen_cov[idx] -= 1;
            }
        }
    }

    let mut pb = RowProblem::default();
    let mut warm_vals: Vec<f64> = Vec::new();
    let mut x_vars: Vec<Vec<Vec<(u8, usize)>>> = Vec::with_capacity(subset.len());

    let push_col = |pb: &mut RowProblem,
                    warm_vals: &mut Vec<f64>,
                    cost: f64,
                    is_int: bool,
                    ub: Option<f64>,
                    warm: f64|
     -> Col {
        warm_vals.push(warm);
        match (is_int, ub) {
            (true, Some(u)) => pb.add_integer_column(cost, 0.0..=u),
            (true, None) => pb.add_integer_column(cost, 0.0..),
            (false, Some(u)) => pb.add_column(cost, 0.0..=u),
            (false, None) => pb.add_column(cost, 0.0..),
        }
    };
    let add_upper_slack = |pb: &mut RowProblem,
                           warm_vals: &mut Vec<f64>,
                           cost: f64,
                           terms: &[(Col, f64, f64)],
                           rhs: f64| {
        let lhs_eval: f64 = terms.iter().map(|&(_, coeff, v)| coeff * v).sum();
        let slack_val = (lhs_eval - rhs).max(0.0);
        warm_vals.push(slack_val);
        let s_col = pb.add_column(cost, 0.0..);
        let mut row_terms: Vec<(Col, f64)> = terms.iter().map(|&(c, f, _)| (c, f)).collect();
        row_terms.push((s_col, -1.0));
        pb.add_row(..=rhs, &row_terms);
    };

    // Helper: work/shift/off status for nurse `n` at day `t` (variable if in [d_start..d_end), else fixed constant)
    let fixed_work_val = |n: usize, t: isize| -> f64 {
        if t < 0 {
            let hist = prob.nurse_history[n];
            if hist.work_streak > 0 && (-t) <= hist.work_streak as isize {
                1.0
            } else {
                0.0
            }
        } else {
            let tu = t as usize;
            if tu < td && state.get(n, tu).is_some() {
                1.0
            } else {
                0.0
            }
        }
    };
    let fixed_off_val = |n: usize, t: isize| -> f64 {
        if t < 0 {
            let hist = prob.nurse_history[n];
            if hist.off_streak > 0 && (-t) <= hist.off_streak as isize {
                1.0
            } else {
                0.0
            }
        } else {
            let tu = t as usize;
            if tu < td && state.get(n, tu).is_none() {
                1.0
            } else {
                0.0
            }
        }
    };
    let fixed_shift_val = |n: usize, t: isize, s: usize| -> f64 {
        if t < 0 {
            let hist = prob.nurse_history[n];
            if hist.work_streak > 0
                && hist.last_shift == Some(s as u8)
                && (-t) <= hist.shift_streak as isize
            {
                1.0
            } else {
                0.0
            }
        } else {
            let tu = t as usize;
            if tu < td {
                if let Some(a) = state.get(n, tu) {
                    if a.shift as usize == s {
                        1.0
                    } else {
                        0.0
                    }
                } else {
                    0.0
                }
            } else {
                0.0
            }
        }
    };

    // Coverage accumulation buffers per active (d, s, k)
    let mut cov_terms: Vec<Vec<(Col, f64)>> = vec![Vec::new(); w_len * ns * nk];
    let mut cov_warm: Vec<f64> = vec![0.0; w_len * ns * nk];

    for &n in subset {
        let c = &prob.contracts[prob.nurse_contract[n]];
        let hist = prob.nurse_history[n];
        let skill_mask = prob.nurse_skills_mask[n];

        let mut nurse_x_days: Vec<Vec<(u8, usize)>> = Vec::with_capacity(w_len);
        let mut y_cols: Vec<Vec<(Col, f64)>> = Vec::with_capacity(w_len);
        let mut w_cols: Vec<(Col, f64)> = Vec::with_capacity(w_len);

        // 1. Add binary x_{n,d,s,k}, continuous y_{n,d,s} in [0,1], and w_{n,d} in [0,1]
        for ld in 0..w_len {
            let d = d_start + ld;
            let cur_a = state.get(n, d);
            let mut day_x = Vec::new();
            let mut day_y = Vec::with_capacity(ns);
            let w_val = if cur_a.is_some() { 1.0 } else { 0.0 };
            let w_col = push_col(&mut pb, &mut warm_vals, 0.0, false, Some(1.0), w_val);
            let mut all_x_day = Vec::new();

            for s in 0..ns {
                let pref_cost = prob.pref_penalty[prob.pref_idx(n, d, s)] as f64;
                let y_val = if cur_a.map(|a| a.shift as usize == s).unwrap_or(false) {
                    1.0
                } else {
                    0.0
                };
                let y_col = push_col(&mut pb, &mut warm_vals, pref_cost, false, Some(1.0), y_val);
                let mut x_for_s = Vec::new();
                for k in 0..nk {
                    if (skill_mask & (1u32 << k)) == 0 {
                        continue;
                    }
                    let x_val = if cur_a
                        .map(|a| a.shift as usize == s && a.skill as usize == k)
                        .unwrap_or(false)
                    {
                        1.0
                    } else {
                        0.0
                    };
                    let col_idx = pb.num_cols();
                    let x_col = push_col(&mut pb, &mut warm_vals, 0.0, true, Some(1.0), x_val);
                    day_x.push((s as u8 * 32 + k as u8, col_idx));
                    all_x_day.push((x_col, 1.0));
                    x_for_s.push((x_col, 1.0));
                    let local_idx = (ld * ns + s) * nk + k;
                    cov_terms[local_idx].push((x_col, 1.0));
                    cov_warm[local_idx] += x_val;
                }
                let mut y_row_terms = x_for_s;
                y_row_terms.push((y_col, -1.0));
                pb.add_row(0.0..=0.0, &y_row_terms);
                day_y.push((y_col, y_val));
            }

            let mut w_row_terms = all_x_day;
            w_row_terms.push((w_col, -1.0));
            pb.add_row(0.0..=0.0, &w_row_terms);

            nurse_x_days.push(day_x);
            y_cols.push(day_y);
            w_cols.push((w_col, w_val));
        }
        x_vars.push(nurse_x_days);

        // 2. HC3: Forbidden shift successions
        for ld in 0..w_len {
            let d = d_start + ld;
            if ld == 0 {
                let prev_s = if d_start == 0 {
                    if hist.work_streak > 0 {
                        hist.last_shift
                    } else {
                        None
                    }
                } else {
                    state.get(n, d_start - 1).map(|a| a.shift)
                };
                if let Some(ps) = prev_s {
                    for s in 0..ns {
                        if prob.is_forbidden(ps as usize, s) {
                            pb.add_row(..=0.0, &[(y_cols[0][s].0, 1.0)]);
                        }
                    }
                }
            } else {
                for ps in 0..ns {
                    for s in 0..ns {
                        if prob.is_forbidden(ps, s) {
                            pb.add_row(..=1.0, &[(y_cols[ld - 1][ps].0, 1.0), (y_cols[ld][s].0, 1.0)]);
                        }
                    }
                }
            }
            if ld == w_len - 1 && d + 1 < td {
                if let Some(next_a) = state.get(n, d + 1) {
                    let next_s = next_a.shift as usize;
                    for ps in 0..ns {
                        if prob.is_forbidden(ps, next_s) {
                            pb.add_row(..=0.0, &[(y_cols[ld][ps].0, 1.0)]);
                        }
                    }
                }
            }
        }

        // 3. S1: Total assignments bounds
        let mut fixed_assigns = hist.init_assignments as i32;
        for d in 0..td {
            if (d < d_start || d >= d_end) && state.get(n, d).is_some() {
                fixed_assigns += 1;
            }
        }
        let win_assigns: f64 = w_cols.iter().map(|&(_, v)| v).sum();
        let cur_total_a = (fixed_assigns as f64) + win_assigns;
        let prev_ex_a = hist.init_assignments.saturating_sub(c.max_assignments) as i32;
        let under_a_warm = (c.min_assignments as f64 - cur_total_a).max(0.0);
        let over_a_warm = (cur_total_a - (c.max_assignments + prev_ex_a as u16) as f64).max(0.0);
        let under_a = push_col(&mut pb, &mut warm_vals, w.assignments as f64, false, None, under_a_warm);
        let over_a = push_col(&mut pb, &mut warm_vals, w.assignments as f64, false, None, over_a_warm);

        let mut s1_min_terms: Vec<(Col, f64)> = w_cols.iter().map(|&(c_w, _)| (c_w, 1.0)).collect();
        s1_min_terms.push((under_a, 1.0));
        pb.add_row(((c.min_assignments as i32 - fixed_assigns) as f64).., &s1_min_terms);

        let mut s1_max_terms: Vec<(Col, f64)> = w_cols.iter().map(|&(c_w, _)| (c_w, 1.0)).collect();
        s1_max_terms.push((over_a, -1.0));
        pb.add_row(
            ..=((c.max_assignments as i32 + prev_ex_a - fixed_assigns) as f64),
            &s1_max_terms,
        );

        // 4. S5 (complete_weekends) & S6 (max_working_weekends)
        let mut fixed_wends = hist.init_working_weekends as i32;
        let mut wend_cols: Vec<(Col, f64)> = Vec::new();
        for wk in 0..prob.num_weeks {
            let sat = wk * 7 + 5;
            let sun = wk * 7 + 6;
            let sat_in = sat >= d_start && sat < d_end;
            let sun_in = sun >= d_start && sun < d_end;
            let sat_w = if sat_in {
                w_cols[sat - d_start].1
            } else if state.get(n, sat).is_some() {
                1.0
            } else {
                0.0
            };
            let sun_w = if sun_in {
                w_cols[sun - d_start].1
            } else if state.get(n, sun).is_some() {
                1.0
            } else {
                0.0
            };
            if !sat_in && !sun_in {
                if sat_w > 0.5 || sun_w > 0.5 {
                    fixed_wends += 1;
                }
                continue;
            }
            let wend_w = if sat_w > 0.5 || sun_w > 0.5 { 1.0 } else { 0.0 };
            let wend_col = push_col(&mut pb, &mut warm_vals, 0.0, true, Some(1.0), wend_w);
            wend_cols.push((wend_col, wend_w));

            if sat_in {
                pb.add_row(0.0.., &[(wend_col, 1.0), (w_cols[sat - d_start].0, -1.0)]);
            } else if sat_w > 0.5 {
                pb.add_row(1.0.., &[(wend_col, 1.0)]);
            }
            if sun_in {
                pb.add_row(0.0.., &[(wend_col, 1.0), (w_cols[sun - d_start].0, -1.0)]);
            } else if sun_w > 0.5 {
                pb.add_row(1.0.., &[(wend_col, 1.0)]);
            }

            if c.complete_weekends {
                let inc_w = if (sat_w - sun_w).abs() > 0.5 { 1.0 } else { 0.0 };
                let inc_col = push_col(&mut pb, &mut warm_vals, w.complete_weekends as f64, false, None, inc_w);
                match (sat_in, sun_in) {
                    (true, true) => {
                        let ws = w_cols[sat - d_start].0;
                        let wn = w_cols[sun - d_start].0;
                        pb.add_row(0.0.., &[(inc_col, 1.0), (ws, -1.0), (wn, 1.0)]);
                        pb.add_row(0.0.., &[(inc_col, 1.0), (wn, -1.0), (ws, 1.0)]);
                    }
                    (true, false) => {
                        let ws = w_cols[sat - d_start].0;
                        pb.add_row((-sun_w).., &[(inc_col, 1.0), (ws, -1.0)]);
                        pb.add_row(sun_w.., &[(inc_col, 1.0), (ws, 1.0)]);
                    }
                    (false, true) => {
                        let wn = w_cols[sun - d_start].0;
                        pb.add_row((-sat_w).., &[(inc_col, 1.0), (wn, -1.0)]);
                        pb.add_row(sat_w.., &[(inc_col, 1.0), (wn, 1.0)]);
                    }
                    (false, false) => {}
                }
            }
        }
        let prev_ex_w = hist.init_working_weekends.saturating_sub(c.max_working_weekends) as i32;
        let win_wends: f64 = wend_cols.iter().map(|&(_, v)| v).sum();
        let over_wend_w = ((fixed_wends as f64 + win_wends) - (c.max_working_weekends as i32 + prev_ex_w) as f64).max(0.0);
        let over_wend = push_col(&mut pb, &mut warm_vals, w.max_working_weekends as f64, false, None, over_wend_w);
        let mut s6_terms: Vec<(Col, f64)> = wend_cols.iter().map(|&(wc, _)| (wc, 1.0)).collect();
        s6_terms.push((over_wend, -1.0));
        pb.add_row(
            ..=((c.max_working_weekends as i32 + prev_ex_w - fixed_wends) as f64),
            &s6_terms,
        );

        // 5. S2 (min_work..=max_work), S3 (min_off..=max_off), S2_shift (shift_min_cons..=shift_max_cons)
        let max_w = c.max_work as isize;
        let max_o = c.max_off as isize;
        let check_end = (d_end + 6).min(td);

        // Over max_work
        for d in d_start..check_end {
            let mut lhs_terms = Vec::new();
            let mut rhs = c.max_work as f64;
            let mut touches_window = false;
            for t in (d as isize - max_w)..=(d as isize) {
                if t >= d_start as isize && t < d_end as isize {
                    let (col, val) = w_cols[t as usize - d_start];
                    lhs_terms.push((col, 1.0, val));
                    touches_window = true;
                } else {
                    rhs -= fixed_work_val(n, t);
                }
            }
            if touches_window {
                add_upper_slack(&mut pb, &mut warm_vals, w.consecutive_working_days as f64, &lhs_terms, rhs);
            }
        }

        // Over max_off
        for d in d_start..check_end {
            let mut lhs_terms = Vec::new();
            let mut rhs = c.max_off as f64;
            let mut touches_window = false;
            for t in (d as isize - max_o)..=(d as isize) {
                if t >= d_start as isize && t < d_end as isize {
                    let (col, val) = w_cols[t as usize - d_start];
                    lhs_terms.push((col, -1.0, val));
                    rhs -= 1.0;
                    touches_window = true;
                } else {
                    rhs -= fixed_off_val(n, t);
                }
            }
            if touches_window {
                add_upper_slack(&mut pb, &mut warm_vals, w.consecutive_days_off as f64, &lhs_terms, rhs);
            }
        }

        // Under min_work
        if c.min_work >= 2 {
            let mw = c.min_work as usize;
            for d in d_start..check_end {
                for len in 1..mw {
                    let start_t = d as isize - len as isize;
                    let pre_t = start_t - 1;
                    let mut lhs_terms = Vec::new();
                    let mut rhs = (len as f64) - 1.0;
                    let mut touches_window = false;
                    for t in start_t..(d as isize) {
                        if t >= d_start as isize && t < d_end as isize {
                            let (col, val) = w_cols[t as usize - d_start];
                            lhs_terms.push((col, 1.0, val));
                            touches_window = true;
                        } else {
                            rhs -= fixed_work_val(n, t);
                        }
                    }
                    if d >= d_start && d < d_end {
                        let (col, val) = w_cols[d - d_start];
                        lhs_terms.push((col, -1.0, val));
                        touches_window = true;
                    } else {
                        rhs += fixed_work_val(n, d as isize);
                    }
                    if pre_t >= d_start as isize && pre_t < d_end as isize {
                        let (col, val) = w_cols[pre_t as usize - d_start];
                        lhs_terms.push((col, -1.0, val));
                        touches_window = true;
                    } else {
                        rhs += fixed_work_val(n, pre_t);
                    }
                    if touches_window {
                        let cost = ((mw - len) as i32 * w.consecutive_working_days) as f64;
                        add_upper_slack(&mut pb, &mut warm_vals, cost, &lhs_terms, rhs);
                    }
                }
            }
        }

        // Under min_off
        if c.min_off >= 2 {
            let mo = c.min_off as usize;
            for d in d_start..check_end {
                for len in 1..mo {
                    let start_t = d as isize - len as isize;
                    let pre_t = start_t - 1;
                    let mut lhs_terms = Vec::new();
                    let mut rhs = (len as f64) - 1.0;
                    let mut touches_window = false;
                    for t in start_t..(d as isize) {
                        if t >= d_start as isize && t < d_end as isize {
                            let (col, val) = w_cols[t as usize - d_start];
                            lhs_terms.push((col, -1.0, val));
                            rhs -= 1.0;
                            touches_window = true;
                        } else {
                            rhs -= fixed_off_val(n, t);
                        }
                    }
                    if d >= d_start && d < d_end {
                        let (col, val) = w_cols[d - d_start];
                        lhs_terms.push((col, 1.0, val));
                        rhs += 1.0;
                        touches_window = true;
                    } else {
                        rhs += fixed_off_val(n, d as isize);
                    }
                    if pre_t >= d_start as isize && pre_t < d_end as isize {
                        let (col, val) = w_cols[pre_t as usize - d_start];
                        lhs_terms.push((col, 1.0, val));
                        rhs += 1.0;
                        touches_window = true;
                    } else {
                        rhs += fixed_off_val(n, pre_t);
                    }
                    if touches_window {
                        let cost = ((mo - len) as i32 * w.consecutive_days_off) as f64;
                        add_upper_slack(&mut pb, &mut warm_vals, cost, &lhs_terms, rhs);
                    }
                }
            }
        }

        // Shift min/max consecutive days
        for s in 0..ns {
            let s_max = prob.shift_max_cons[s] as isize;
            for d in d_start..check_end {
                let mut lhs_terms = Vec::new();
                let mut rhs = s_max as f64;
                let mut touches_window = false;
                for t in (d as isize - s_max)..=(d as isize) {
                    if t >= d_start as isize && t < d_end as isize {
                        let (col, val) = y_cols[t as usize - d_start][s];
                        lhs_terms.push((col, 1.0, val));
                        touches_window = true;
                    } else {
                        rhs -= fixed_shift_val(n, t, s);
                    }
                }
                if touches_window {
                    add_upper_slack(&mut pb, &mut warm_vals, w.consecutive_shift_days as f64, &lhs_terms, rhs);
                }
            }

            let s_min = prob.shift_min_cons[s] as usize;
            if s_min >= 2 {
                for d in d_start..check_end {
                    for len in 1..s_min {
                        let start_t = d as isize - len as isize;
                        let pre_t = start_t - 1;
                        let mut lhs_terms = Vec::new();
                        let mut rhs = (len as f64) - 1.0;
                        let mut touches_window = false;
                        for t in start_t..(d as isize) {
                            if t >= d_start as isize && t < d_end as isize {
                                let (col, val) = y_cols[t as usize - d_start][s];
                                lhs_terms.push((col, 1.0, val));
                                touches_window = true;
                            } else {
                                rhs -= fixed_shift_val(n, t, s);
                            }
                        }
                        if d >= d_start && d < d_end {
                            let (col, val) = y_cols[d - d_start][s];
                            lhs_terms.push((col, -1.0, val));
                            touches_window = true;
                        } else {
                            rhs += fixed_shift_val(n, d as isize, s);
                        }
                        if pre_t >= d_start as isize && pre_t < d_end as isize {
                            let (col, val) = y_cols[pre_t as usize - d_start][s];
                            lhs_terms.push((col, -1.0, val));
                            touches_window = true;
                        } else {
                            rhs += fixed_shift_val(n, pre_t, s);
                        }
                        if touches_window {
                            let cost = ((s_min - len) as i32 * w.consecutive_shift_days) as f64;
                            add_upper_slack(&mut pb, &mut warm_vals, cost, &lhs_terms, rhs);
                        }
                    }
                }
            }
        }
    }

    // 6. Add coverage rows + opt slack variables
    for ld in 0..w_len {
        for s in 0..ns {
            for k in 0..nk {
                let local_idx = (ld * ns + s) * nk + k;
                let terms = &cov_terms[local_idx];
                let r_idx = prob.req_idx(d_start + ld, s, k);
                let rem_min = prob.min_req[r_idx].saturating_sub(frozen_cov[r_idx]);
                let rem_opt = prob.opt_req[r_idx].saturating_sub(frozen_cov[r_idx]);
                if rem_min > 0 {
                    pb.add_row((rem_min as f64).., terms);
                }
                if rem_opt > 0 {
                    let u_warm = (rem_opt as f64 - cov_warm[local_idx]).max(0.0);
                    let u_col = push_col(&mut pb, &mut warm_vals, w.optimal_coverage as f64, false, None, u_warm);
                    let mut opt_terms = terms.clone();
                    opt_terms.push((u_col, 1.0));
                    pb.add_row((rem_opt as f64).., &opt_terms);
                }
            }
        }
    }

    let mut model = Model::new(pb);
    model.make_quiet();
    model.set_option("threads", 1);
    model.set_option("time_limit", (time_limit_ms as f64) / 1000.0);
    model.set_option("mip_rel_gap", 0.0);
    model.set_sense(Sense::Minimise);
    let _ = model.try_set_solution(Some(&warm_vals), None, None, None);
    let solved = model.solve();

    if !matches!(
        solved.status(),
        HighsModelStatus::Optimal
            | HighsModelStatus::ReachedTimeLimit
            | HighsModelStatus::ReachedIterationLimit
            | HighsModelStatus::ObjectiveBound
            | HighsModelStatus::ObjectiveTarget
    ) {
        return false;
    }

    let sol = solved.get_solution();
    let vals = sol.columns();
    let mut cand = state.clone();
    for (sub_i, &n) in subset.iter().enumerate() {
        for ld in 0..w_len {
            let d = d_start + ld;
            let mut assigned = None;
            for &(sk, col_idx) in &x_vars[sub_i][ld] {
                if vals[col_idx] > 0.5 {
                    assigned = Some(SlotAssign {
                        shift: sk / 32,
                        skill: sk % 32,
                    });
                    break;
                }
            }
            cand.nurse_row_mut(n)[d] = assigned;
        }
    }

    let recomputed = cand.recompute_totals(prob);
    if recomputed.is_ok() && cand.total_cost() < state.total_cost() {
        *state = cand;
        true
    } else {
        false
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::inrc::decision_plugin::{
        CoralysInrcVndEngine, InrcDecisionPlugin, InrcOptimizationConfig,
    };
    use crate::inrc::history::extract_next_history;
    use crate::inrc::models::{InrcWeekData, ObjectiveWeights};
    use crate::ecology::WorkforceEcology;
    use crate::inrc::optimization::{InrcContext, InrcGenome};
    use crate::inrc::parser::{parse_history, parse_scenario, parse_week_data};
    use coralys_core::DecisionPlugin;
    use std::path::PathBuf;
    use std::sync::Arc;

    #[test]
    fn test_fix_optimize_mip_diagnostics_n030w4() {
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
        let res = polish_horizon_fix_optimize(&prob, &mut state, 2_500, 42);
        println!(
            "FixOpt test: before={} after={} solved={} imp={}",
            before, res.final_cost, res.subproblems_solved, res.subproblems_improved
        );
        assert!(res.subproblems_solved > 0);
        assert!(res.final_cost <= before);
    }
}
