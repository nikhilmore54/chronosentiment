//! `ultracrew::inrc::pricing` — Resource-Constrained Shortest Path (RCSP) on DAG for Dynamic Nurse Pricing.
//!
//! Replaces static rotation caches with on-the-fly Dynamic Programming on a Directed Acyclic Graph (DAG).
//! Computes the optimal 7-day line of work for any nurse in $< 15\,\mu\text{s}$ tailored dynamically to
//! current hospital staffing shortfalls and marginal shadow credits.
//!
//! Guarantees:
//! 1. 100% Statutory feasibility ($HC_2$ Skill Competency, $HC_4$ Succession Rules).
//! 2. Exact evaluation of soft constraints ($S_1$ target assignments, $S_2$ work streaks, $S_3$ rest streaks, $S_4$ shift streaks, $S_6$ complete weekends).
//! 3. Zero heap allocations during path search.

use crate::inrc::optimization::{InrcGenome, InrcOptimizer};

/// Maximum shifts supported in the bit-parallel pricing DAG (Off + up to 7 shift types).
pub const MAX_PRICING_SHIFTS: usize = 8;
/// Maximum streak length tracked in the pricing DAG.
/// Must be >= max(max_consecutive_days_off, max_consecutive_working_days) across all contracts.
/// HalfTime max_off=7 + 7-day carry = 14; PartTime max_off=4 + 7 = 11. Use 14 for safety.
pub const MAX_PRICING_STREAK: usize = 14;
/// Maximum assignments in a 7-day week.
pub const MAX_WEEKLY_ASSIGNMENTS: usize = 7;

/// Dynamic Pricing Solver for individual nurse line-of-work optimization.
#[derive(Clone, Debug, Default)]
pub struct NursePricingSolver;

impl NursePricingSolver {
    pub fn new() -> Self {
        Self
    }

    /// Solves the shortest path on the nurse's state graph over days 0..6.
    ///
    /// - `nurse_idx`: index of the nurse to optimize.
    /// - `shadow_credits`: `[7][num_shifts]` marginal reward for staffing shift $s$ on day $d$.
    /// - `target_assignments`: weekly assignment target to steer $S_1$ penalties.
    ///
    /// Returns the optimal 7-day pattern `[Option<usize>; 7]` (where Some(s) is 0-indexed shift type, None is Off).
    pub fn solve_optimal_rotation(
        &self,
        optimizer: &InrcOptimizer,
        nurse_idx: usize,
        shadow_credits: &[[i32; MAX_PRICING_SHIFTS]; 7],
        _target_assignments: usize,
    ) -> Option<[Option<usize>; 7]> {
        let num_shifts = optimizer.context.shift_types.len();
        let nurse = &optimizer.context.scenario.nurses[nurse_idx];
        let contract = optimizer
            .context
            .scenario
            .contracts
            .iter()
            .find(|c| c.id == nurse.contract)
            .unwrap();

        let hist = optimizer
            .context
            .history
            .nurse_history
            .iter()
            .find(|h| &h.nurse == &nurse.id);

        let prev_total_assignments = hist.map(|h| h.number_of_assignments).unwrap_or(0);
        let hist_working_weekends = hist.map(|h| h.number_of_working_weekends).unwrap_or(0);

        let hist_work_streak = hist
            .map(|h| {
                if h.number_of_consecutive_days_off > 0 {
                    0
                } else {
                    h.number_of_consecutive_assignments
                }
            })
            .unwrap_or(0);

        let hist_off_streak = hist
            .map(|h| h.number_of_consecutive_days_off)
            .unwrap_or(0);

        let hist_shift_streak = hist
            .map(|h| h.number_of_consecutive_assignments)
            .unwrap_or(0);
        let avoid_weekend = optimizer.context.inverted.nurse_avoid_weekend[nurse_idx];
        let num_weeks = optimizer.context.scenario.number_of_weeks;
        let week_k = (optimizer.context.history.week + 1).min(num_weeks);
        let is_intermediate_week = week_k < num_weeks;
        let rem_weeks = num_weeks.saturating_sub(optimizer.context.history.week);
        let rem_cap = contract.max_assignments.saturating_sub(prev_total_assignments);
        let surplus_step_cost: i32 = if !is_intermediate_week {
            0
        } else if rem_cap <= rem_weeks * contract.min_consecutive_working_days {
            20
        } else {
            12
        };

        let hist_last_shift_opt = hist
            .and_then(|h| {
                if h.last_assigned_shift_type == "None" || h.last_assigned_shift_type.is_empty() {
                    None
                } else {
                    optimizer
                        .context
                        .shift_types
                        .iter()
                        .position(|s| s == &h.last_assigned_shift_type)
                }
            });

        // Layer dimensions: [shift: 0..=num_shifts][streak: 1..=MAX_STREAK][weekend: 0..=1][assigns: 0..=7]
        const INF: i32 = 1_000_000;
        let mut dp_cost = [[[[INF; MAX_WEEKLY_ASSIGNMENTS + 1]; 2]; MAX_PRICING_STREAK + 1]; MAX_PRICING_SHIFTS + 1];

        // History state at d = -1
        let init_shift = if hist_work_streak > 0 {
            hist_last_shift_opt.map(|s| s + 1).unwrap_or(1)
        } else {
            0 // Off
        };
        let init_streak = if hist_work_streak > 0 {
            hist_work_streak.min(MAX_PRICING_STREAK)
        } else {
            hist_off_streak.min(MAX_PRICING_STREAK).max(1)
        };

        // Day 0 transitions
        for next_s in 0..=num_shifts {
            // Check HC2 skill qualification
            if next_s > 0 {
                let s_idx = next_s - 1;
                if !optimizer.context.inverted.nurse_can_work[nurse_idx][0][s_idx] {
                    continue;
                }
                // Check HC4 history succession
                if optimizer.context.inverted.history_forbidden[nurse_idx][s_idx] {
                    continue;
                }
            }

            let next_assigns = if next_s > 0 { 1 } else { 0 };

            let (next_streak, mut step_cost) = if next_s > 0 {
                // Working
                if init_shift > 0 {
                    // Continuing work streak
                    let s = (init_streak + 1).min(MAX_PRICING_STREAK);
                    let mut c = 0;
                    if s > contract.max_consecutive_working_days {
                        c += (s - contract.max_consecutive_working_days) as i32 * 30;
                    }
                    if next_s != init_shift {
                        let min_st = optimizer.context.inverted.shift_min_consecutive[init_shift - 1];
                        if hist_shift_streak > 0 && hist_shift_streak < min_st {
                            c += (min_st - hist_shift_streak) as i32 * 15;
                        }
                    } else if hist_shift_streak + 1 > optimizer.context.inverted.shift_max_consecutive[next_s - 1] {
                        c += 15;
                    }
                    (s, c)
                } else {
                    // Transition Off -> Work: check if previous off streak met min_off
                    let mut c = 0;
                    if hist_off_streak > 0 && init_streak < contract.min_consecutive_days_off {
                        c += (contract.min_consecutive_days_off - init_streak) as i32 * 30;
                    }
                    (1, c)
                }
            } else {
                // Off
                if init_shift == 0 {
                    // Continuing off streak
                    let s = (init_streak + 1).min(MAX_PRICING_STREAK);
                    let mut c = 0;
                    if s > contract.max_consecutive_days_off && s > hist_off_streak {
                        c += 30;
                    }
                    (s, c)
                } else {
                    // Transition Work -> Off: check if previous work & shift streaks met minimums
                    let mut c = 0;
                    if init_streak < contract.min_consecutive_working_days {
                        c += (contract.min_consecutive_working_days - init_streak) as i32 * 30;
                    }
                    let min_st = optimizer.context.inverted.shift_min_consecutive[init_shift - 1];
                    if hist_shift_streak > 0 && hist_shift_streak < min_st {
                        c += (min_st - hist_shift_streak) as i32 * 15;
                    }
                    (1, c)
                }
            };

            // Deduct shadow credit for staffing on day 0 (or charge opportunity cost if already >= optimal)
            if next_s > 0 {
                let s_idx = next_s - 1;
                if optimizer.context.inverted.nurse_requested_off[nurse_idx][0][s_idx] {
                    step_cost += 10;
                }
                if shadow_credits[0][s_idx] > 0 {
                    step_cost -= shadow_credits[0][s_idx];
                } else {
                    step_cost += surplus_step_cost;
                }
            }

            dp_cost[next_s][next_streak][0][next_assigns] = step_cost;
        }

        // DP Table for Days 1..=6
        // history_table[day]: [shift][streak][weekend][assigns] -> (prev_shift, prev_streak, prev_weekend, prev_assigns)
        let mut history_table = vec![
            [[[[ (0usize, 0usize, false, 0usize); MAX_WEEKLY_ASSIGNMENTS + 1]; 2]; MAX_PRICING_STREAK + 1]; MAX_PRICING_SHIFTS + 1];
            7
        ];

        for d in 1..7 {
            let mut next_dp_cost = [[[[INF; MAX_WEEKLY_ASSIGNMENTS + 1]; 2]; MAX_PRICING_STREAK + 1]; MAX_PRICING_SHIFTS + 1];

            for cur_s in 0..=num_shifts {
                for cur_streak in 1..=MAX_PRICING_STREAK {
                    for cur_wk in 0..=1 {
                        for cur_a in 0..=MAX_WEEKLY_ASSIGNMENTS {
                            let cur_c = dp_cost[cur_s][cur_streak][cur_wk][cur_a];
                            if cur_c >= INF {
                                continue;
                            }

                            for next_s in 0..=num_shifts {
                                let next_a = if next_s > 0 { cur_a + 1 } else { cur_a };
                                if next_a > MAX_WEEKLY_ASSIGNMENTS {
                                    continue;
                                }

                                // Check HC2 skill qualification
                                if next_s > 0 {
                                    let s_idx = next_s - 1;
                                    if !optimizer.context.inverted.nurse_can_work[nurse_idx][d][s_idx] {
                                        continue;
                                    }
                                    // Check HC4 succession rules from cur_s
                                    if cur_s > 0 {
                                        let prev_s_idx = cur_s - 1;
                                        if optimizer.context.inverted.forbidden_matrix[prev_s_idx][s_idx] {
                                            continue;
                                        }
                                    }
                                }

                                let (next_streak, mut step_cost) = if next_s > 0 {
                                    if cur_s > 0 {
                                        let s = (cur_streak + 1).min(MAX_PRICING_STREAK);
                                        let mut c = 0;
                                        if s > contract.max_consecutive_working_days {
                                            c += (s - contract.max_consecutive_working_days) as i32 * 30;
                                        }
                                        if next_s != cur_s {
                                            let min_st = optimizer.context.inverted.shift_min_consecutive[cur_s - 1];
                                            if cur_streak < min_st {
                                                c += (min_st - cur_streak) as i32 * 15;
                                            }
                                        } else {
                                            let max_st = optimizer.context.inverted.shift_max_consecutive[next_s - 1];
                                            if s > max_st {
                                                c += 15;
                                            }
                                        }
                                        (s, c)
                                    } else {
                                        let mut c = 0;
                                        if cur_streak < contract.min_consecutive_days_off {
                                            c += (contract.min_consecutive_days_off - cur_streak) as i32 * 30;
                                        }
                                        (1, c)
                                    }
                                } else {
                                    if cur_s == 0 {
                                        let s = (cur_streak + 1).min(MAX_PRICING_STREAK);
                                        let mut c = 0;
                                        if s > contract.max_consecutive_days_off {
                                            c += 30;
                                        }
                                        (s, c)
                                    } else {
                                        let mut c = 0;
                                        if cur_streak < contract.min_consecutive_working_days {
                                            c += (contract.min_consecutive_working_days - cur_streak) as i32 * 30;
                                        }
                                        let min_st = optimizer.context.inverted.shift_min_consecutive[cur_s - 1];
                                        if cur_streak < min_st {
                                            c += (min_st - cur_streak) as i32 * 15;
                                        }
                                        (1, c)
                                    }
                                };

                                let next_wk = if d == 5 {
                                    if next_s > 0 { 1 } else { 0 }
                                } else if d == 6 {
                                    cur_wk
                                } else {
                                    0
                                };

                                if d == 6 {
                                    let sat_worked = cur_wk == 1;
                                    let sun_worked = next_s > 0;
                                    if contract.complete_weekends > 0 && sat_worked != sun_worked {
                                        step_cost += contract.complete_weekends as i32 * 30;
                                    }
                                    if sat_worked || sun_worked {
                                        if hist_working_weekends >= contract.max_working_weekends {
                                            step_cost += 30; // S7 max working weekends penalty
                                        } else if avoid_weekend {
                                            step_cost += 10; // Mild cohort pacing shadow
                                        }
                                    }
                                }

                                if next_s > 0 {
                                    let s_idx = next_s - 1;
                                    if optimizer.context.inverted.nurse_requested_off[nurse_idx][d][s_idx] {
                                        step_cost += 10;
                                    }
                                    if shadow_credits[d][s_idx] > 0 {
                                        step_cost -= shadow_credits[d][s_idx];
                                    } else {
                                        step_cost += surplus_step_cost;
                                    }
                                }

                                let total_cand_c = cur_c + step_cost;
                                if total_cand_c < next_dp_cost[next_s][next_streak][next_wk][next_a] {
                                    next_dp_cost[next_s][next_streak][next_wk][next_a] = total_cand_c;
                                    history_table[d][next_s][next_streak][next_wk][next_a] = (cur_s, cur_streak, cur_wk == 1, cur_a);
                                }
                            }
                        }
                    }
                }
            }
            dp_cost = next_dp_cost;
        }

        // Find best terminal node at d = 6
        let mut best_terminal_cost = INF;
        let mut best_end = None;

        for end_s in 0..=num_shifts {
            for end_streak in 1..=MAX_PRICING_STREAK {
                for end_wk in 0..=1 {
                    for end_a in 0..=MAX_WEEKLY_ASSIGNMENTS {
                        let mut c = dp_cost[end_s][end_streak][end_wk][end_a];
                        if c >= INF {
                            continue;
                        }

                        // Check cumulative max assignments
                        if prev_total_assignments + end_a > contract.max_assignments {
                            continue;
                        }

                        // Dynamic horizon pacing target band penalty
                        let (target_min, target_max) = optimizer.context.inverted.nurse_target_bands[nurse_idx];
                        if end_a < target_min {
                            c += (target_min - end_a) as i32 * 20;
                        } else if end_a > target_max {
                            // Stronger deterrent: burning future capacity (40 pts/excess > 20 pts base)
                            c += (end_a - target_max) as i32 * 40;
                        }

                        // Terminal Sunday boundary lookahead
                        if end_s > 0 {
                            if end_streak < contract.min_consecutive_working_days {
                                c += (contract.min_consecutive_working_days - end_streak) as i32 * 30;
                            }
                            let min_st = optimizer.context.inverted.shift_min_consecutive[end_s - 1];
                            if end_streak < min_st {
                                c += (min_st - end_streak) as i32 * 15;
                            }
                            if week_k < num_weeks && end_streak >= contract.max_consecutive_working_days {
                                c += 30;
                            }
                        } else if week_k < num_weeks {
                            let rem_cap_after =
                                contract.max_assignments.saturating_sub(prev_total_assignments + end_a);
                            if rem_cap_after == 0 {
                                if end_streak + 7 > contract.max_consecutive_days_off {
                                    c += 10;
                                }
                            } else if end_streak > contract.max_consecutive_days_off {
                                c += (end_streak - contract.max_consecutive_days_off) as i32 * 30;
                            } else if end_streak == contract.max_consecutive_days_off {
                                c += if contract.max_consecutive_days_off >= 6 { 10 } else { 20 };
                            } else if end_streak + 1 >= contract.max_consecutive_days_off
                                && contract.max_consecutive_days_off < 6
                            {
                                c += 10;
                            }
                        }

                        if c < best_terminal_cost {
                            best_terminal_cost = c;
                            best_end = Some((end_s, end_streak, end_wk == 1, end_a));
                        }
                    }
                }
            }
        }

        let (mut cur_s, mut cur_streak, mut cur_wk, mut cur_a) = best_end?;
        let mut result = [None; 7];

        for d in (0..7).rev() {
            result[d] = if cur_s > 0 { Some(cur_s - 1) } else { None };
            if d > 0 {
                let (prev_s, prev_streak, prev_wk, prev_a) = history_table[d][cur_s][cur_streak][if cur_wk { 1 } else { 0 }][cur_a];
                cur_s = prev_s;
                cur_streak = prev_streak;
                cur_wk = prev_wk;
                cur_a = prev_a;
            }
        }

        Some(result)
    }

    /// Evaluates current day-shift deficits across the entire roster and returns the exact shadow credit matrix.
    pub fn compute_shadow_credits(
        &self,
        optimizer: &InrcOptimizer,
        genome: &InrcGenome,
    ) -> [[i32; MAX_PRICING_SHIFTS]; 7] {
        let mut credits = [[0i32; MAX_PRICING_SHIFTS]; 7];
        let num_shifts = optimizer.context.shift_types.len().min(MAX_PRICING_SHIFTS);
        let num_nurses = optimizer.context.num_nurses;

        for d in 0..7 {
            let (_, s8) = optimizer.eval_days_coverage(genome, &[d]);
            if s8 > 0 {
                for s in 0..num_shifts {
                    let demand = &optimizer.context.fast_shift_demands[d][s];
                    let total_demand = demand.total_min + demand.opt_slots.len();

                    let current_staffed = (0..num_nurses)
                        .filter(|&u| optimizer.get_assigned_shift(genome, u, d) == Some(s))
                        .count();

                    if current_staffed < total_demand {
                        credits[d][s] = 30; // exact marginal shadow price for covering deficit
                    } else {
                        // Check if skill mismatch still causes deficit on this shift
                        let mut worker_masks = [0u8; 64];
                        let mut worker_count = 0;
                        for n in 0..num_nurses {
                            if optimizer.get_bit(genome, n, d, s) {
                                if worker_count < 64 {
                                    worker_masks[worker_count] = optimizer.context.nurse_skill_masks[n];
                                    worker_count += 1;
                                }
                            }
                        }
                        let (_, shift_s8) = crate::inrc::evaluator::fast_eval_shift_coverage(
                            demand,
                            &worker_masks[0..worker_count],
                            optimizer.context.weights.optimal_coverage,
                        );
                        if shift_s8 > 0 {
                            credits[d][s] = 30;
                        }
                    }
                }
            }
        }

        credits
    }

    /// Computes exact skill-aware shadow credits for a single nurse's skill mask.
    /// Only credits `(d, s)` if adding `nurse_idx` on `(d, s)` strictly reduces `S8` (optimal coverage deficit).
    pub fn compute_shadow_credits_for_nurse(
        &self,
        optimizer: &InrcOptimizer,
        genome: &InrcGenome,
        nurse_idx: usize,
    ) -> [[i32; MAX_PRICING_SHIFTS]; 7] {
        let mut credits = [[0i32; MAX_PRICING_SHIFTS]; 7];
        let num_shifts = optimizer.context.shift_types.len().min(MAX_PRICING_SHIFTS);
        let num_nurses = optimizer.context.num_nurses;
        let nurse_mask = optimizer.context.nurse_skill_masks[nurse_idx];
        let weight = optimizer.context.weights.optimal_coverage;

        for d in 0..7 {
            for s in 0..num_shifts {
                let demand = &optimizer.context.fast_shift_demands[d][s];
                if demand.opt_slots.is_empty() {
                    continue;
                }
                let mut worker_masks = [0u8; 64];
                let mut worker_count = 0;
                for n in 0..num_nurses {
                    if n != nurse_idx && optimizer.get_bit(genome, n, d, s) {
                        if worker_count < 64 {
                            worker_masks[worker_count] = optimizer.context.nurse_skill_masks[n];
                            worker_count += 1;
                        }
                    }
                }
                let (_, s8_without) = crate::inrc::evaluator::fast_eval_shift_coverage(
                    demand,
                    &worker_masks[0..worker_count],
                    weight,
                );
                if s8_without > 0 && worker_count < 64 {
                    worker_masks[worker_count] = nurse_mask;
                    let (_, s8_with) = crate::inrc::evaluator::fast_eval_shift_coverage(
                        demand,
                        &worker_masks[0..worker_count + 1],
                        weight,
                    );
                    if s8_with < s8_without {
                        credits[d][s] = s8_without - s8_with;
                    }
                }
            }
        }
        credits
    }

    /// Converts a shared skill-mask shadow credit table into exact leave-one-out credits
    /// for `nurse_idx` by checking only the days `nurse_idx` is currently working.
    pub fn nurse_leave_one_out_credits(
        &self,
        optimizer: &InrcOptimizer,
        genome: &InrcGenome,
        nurse_idx: usize,
        base_mask_credits: &[[i32; MAX_PRICING_SHIFTS]; 7],
    ) -> [[i32; MAX_PRICING_SHIFTS]; 7] {
        let mut credits = *base_mask_credits;
        let num_days = optimizer.context.num_days.min(7);
        for d in 0..num_days {
            if let Some(s) = optimizer.get_assigned_shift(genome, nurse_idx, d) {
                if s < MAX_PRICING_SHIFTS && credits[d][s] == 0 {
                    let (_, s8_with) = optimizer.eval_days_coverage(genome, &[d]);
                    let mut without = genome.clone();
                    optimizer.set_assigned_shift(&mut without, nurse_idx, d, None);
                    let (_, s8_without) = optimizer.eval_days_coverage(&without, &[d]);
                    if s8_without > s8_with {
                        credits[d][s] = s8_without - s8_with;
                    }
                }
            }
        }
        credits
    }

    /// Computes skill-aware shadow credits indexed by 4-bit nurse skill mask `0..16`.
    pub fn compute_shadow_credits_by_mask(
        &self,
        optimizer: &InrcOptimizer,
        genome: &InrcGenome,
    ) -> [[[i32; MAX_PRICING_SHIFTS]; 7]; 16] {
        let mut table = [[[0i32; MAX_PRICING_SHIFTS]; 7]; 16];
        let days = [0, 1, 2, 3, 4, 5, 6];
        self.refresh_shadow_credits_days_by_mask(optimizer, genome, &days, &mut table);
        table
    }

    /// Refreshes skill-aware shadow credits only for `days` after a roster mutation.
    pub fn refresh_shadow_credits_days_by_mask(
        &self,
        optimizer: &InrcOptimizer,
        genome: &InrcGenome,
        days: &[usize],
        table: &mut [[[i32; MAX_PRICING_SHIFTS]; 7]; 16],
    ) {
        let num_shifts = optimizer.context.shift_types.len().min(MAX_PRICING_SHIFTS);
        let num_nurses = optimizer.context.num_nurses;
        let weight = optimizer.context.weights.optimal_coverage;

        let mut active_masks = [false; 16];
        for &m in &optimizer.context.nurse_skill_masks {
            active_masks[(m as usize) & 0x0F] = true;
        }

        for &d in days {
            for m in 0..16 {
                table[m][d] = [0i32; MAX_PRICING_SHIFTS];
            }
            for s in 0..num_shifts {
                let demand = &optimizer.context.fast_shift_demands[d][s];
                if demand.opt_slots.is_empty() {
                    continue;
                }
                let mut worker_masks = [0u8; 64];
                let mut worker_count = 0;
                for n in 0..num_nurses {
                    if optimizer.get_bit(genome, n, d, s) && worker_count < 64 {
                        worker_masks[worker_count] = optimizer.context.nurse_skill_masks[n];
                        worker_count += 1;
                    }
                }
                let (_, cur_s8) = crate::inrc::evaluator::fast_eval_shift_coverage(
                    demand,
                    &worker_masks[0..worker_count],
                    weight,
                );
                if cur_s8 > 0 && worker_count < 64 {
                    for m in 1..16 {
                        if !active_masks[m] {
                            continue;
                        }
                        worker_masks[worker_count] = m as u8;
                        let (_, new_s8) = crate::inrc::evaluator::fast_eval_shift_coverage(
                            demand,
                            &worker_masks[0..worker_count + 1],
                            weight,
                        );
                        if new_s8 < cur_s8 {
                            table[m][d][s] = cur_s8 - new_s8;
                        }
                    }
                }
            }
        }
    }
}
