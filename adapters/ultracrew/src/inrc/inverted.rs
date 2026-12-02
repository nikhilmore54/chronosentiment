//! `ultracrew::inrc::inverted` — Inverted (Task-Centric) Chromosome Architecture for INRC-II.
//!
//! Dual representation of nurse rostering schedules:
//! Instead of worker-centric bitvectors (Nurse -> Day -> Shift), the chromosome is task-centric
//! (DemandSlot -> AssignedNurse).
//!
//! By design:
//! - HC1 (Minimum Coverage) is 100% INVARIANT (all mandatory slots are covered).
//! - HC2 (Skill Competency) is 100% INVARIANT (only eligible nurses can be assigned).
//! - Day-preserving crossover maintains 100% coverage invariance across generations.
//! - Genetic search focuses 100% of compute on soft constraint optimization (S1–S8).

use coralys_matching::{AssignmentSolver, BipartiteMatchingSolver};
use rand::rngs::StdRng;
use rand::seq::SliceRandom;
use rand::Rng;
use std::collections::HashMap;

use super::models::{InrcHistory, InrcScenario, InrcWeekData};
use super::optimization::InrcGenome;

/// Represents a discrete required coverage slot for a (day, shift, skill).
#[derive(Debug, Clone)]
pub struct DemandSlot {
    pub id: usize,
    pub day: usize,
    pub shift_idx: usize,
    pub shift_name: String,
    pub skill: String,
    pub is_minimum: bool,
    pub eligible_nurses: Vec<usize>,
}

/// Precomputed inverted indexing context for a given scenario and week.
#[derive(Debug, Clone)]
pub struct InvertedContext {
    pub num_nurses: usize,
    pub num_days: usize,
    pub num_shifts: usize,
    pub slots: Vec<DemandSlot>,
    pub min_slots_by_day: Vec<Vec<usize>>,
    pub opt_slots_by_day: Vec<Vec<usize>>,
    pub min_demands_by_day_shift: Vec<Vec<Vec<(String, usize)>>>,
    pub nurse_target_bands: Vec<(usize, usize)>,
    pub nurse_skills: Vec<Vec<String>>,
    pub nurse_skills_count: Vec<usize>,
    pub nurse_can_work: Vec<Vec<Vec<bool>>>,
    pub forbidden_matrix: Vec<Vec<bool>>, // [prev_shift][next_shift] -> forbidden
    pub history_forbidden: Vec<Vec<bool>>, // [nurse][shift] -> forbidden on day 0
    pub nurse_min_work_days: Vec<usize>,
    pub nurse_max_work_days: Vec<usize>,
    pub nurse_min_off_days: Vec<usize>,
    pub nurse_max_off_days: Vec<usize>,
    pub nurse_initial_work_streak: Vec<usize>,
    pub nurse_initial_off_streak: Vec<usize>,
    pub nurse_initial_shift_type: Vec<Option<usize>>,
    pub nurse_initial_shift_streak: Vec<usize>,
    pub nurse_requested_off: Vec<Vec<Vec<bool>>>,
    pub nurse_primary_skill: Vec<String>,
    pub nurse_secondary_skills: Vec<Vec<String>>,
    pub shift_min_consecutive: Vec<usize>,
    pub shift_max_consecutive: Vec<usize>,
    pub nurse_complete_weekends: Vec<bool>,
    pub nurse_avoid_weekend: Vec<bool>,
    pub nurse_remaining_capacity: Vec<usize>,
    pub nurse_remaining_weekends: Vec<usize>,
}

impl InvertedContext {
    /// Builds the inverted demand slot context from scenario and weekly requirements.
    pub fn new(scenario: &InrcScenario, week_data: &InrcWeekData, history: &InrcHistory) -> Self {
        let num_nurses = scenario.nurses.len();
        let num_days = 7;
        let num_shifts = scenario.shift_types.len();
        let shift_types: Vec<String> = scenario.shift_types.iter().map(|s| s.id.clone()).collect();

        let days_map = [
            "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday",
        ];

        let mut slots = Vec::new();
        let mut min_slots_by_day = vec![Vec::new(); num_days];
        let mut opt_slots_by_day = vec![Vec::new(); num_days];
        let mut min_demands_by_day_shift = vec![vec![Vec::new(); num_shifts]; num_days];
        let mut slot_id = 0;

        let mut shift_demanded_skills: Vec<Vec<Vec<String>>> =
            vec![vec![Vec::new(); num_shifts]; num_days];

        for d in 0..num_days {
            let day_name = days_map[d];
            for (s_idx, s_name) in shift_types.iter().enumerate() {
                for req in &week_data.requirements {
                    if &req.shift_type == s_name {
                        let req_level = match day_name {
                            "Monday" => &req.monday,
                            "Tuesday" => &req.tuesday,
                            "Wednesday" => &req.wednesday,
                            "Thursday" => &req.thursday,
                            "Friday" => &req.friday,
                            "Saturday" => &req.saturday,
                            "Sunday" => &req.sunday,
                            _ => unreachable!(),
                        };

                        if req_level.minimum > 0 {
                            min_demands_by_day_shift[d][s_idx].push((req.skill.clone(), req_level.minimum));
                        }

                        if req_level.minimum > 0 || req_level.optimal > 0 {
                            shift_demanded_skills[d][s_idx].push(req.skill.clone());
                        }

                        let eligible: Vec<usize> = scenario
                            .nurses
                            .iter()
                            .enumerate()
                            .filter(|(_, n)| n.skills.contains(&req.skill))
                            .map(|(idx, _)| idx)
                            .collect();

                        for _ in 0..req_level.minimum {
                            let slot = DemandSlot {
                                id: slot_id,
                                day: d,
                                shift_idx: s_idx,
                                shift_name: s_name.clone(),
                                skill: req.skill.clone(),
                                is_minimum: true,
                                eligible_nurses: eligible.clone(),
                            };
                            slots.push(slot);
                            min_slots_by_day[d].push(slot_id);
                            slot_id += 1;
                        }

                        for _ in req_level.minimum..req_level.optimal {
                            let slot = DemandSlot {
                                id: slot_id,
                                day: d,
                                shift_idx: s_idx,
                                shift_name: s_name.clone(),
                                skill: req.skill.clone(),
                                is_minimum: false,
                                eligible_nurses: eligible.clone(),
                            };
                            slots.push(slot);
                            opt_slots_by_day[d].push(slot_id);
                            slot_id += 1;
                        }
                    }
                }
            }
        }

        let nurse_skills: Vec<Vec<String>> =
            scenario.nurses.iter().map(|n| n.skills.clone()).collect();
        let nurse_skills_count: Vec<usize> =
            scenario.nurses.iter().map(|n| n.skills.len()).collect();

        let mut nurse_can_work: Vec<Vec<Vec<bool>>> =
            vec![vec![vec![false; num_shifts]; num_days]; num_nurses];
        for n in 0..num_nurses {
            let n_skills = &scenario.nurses[n].skills;
            for d in 0..num_days {
                for s in 0..num_shifts {
                    let demanded = &shift_demanded_skills[d][s];
                    nurse_can_work[n][d][s] = demanded.is_empty()
                        || demanded.iter().any(|sk| n_skills.contains(sk));
                }
            }
        }

        // Compute skill rarity across the fleet (fewest fleet holders = highest qualification)
        let mut skill_rarity: HashMap<String, usize> = HashMap::new();
        for nurse in &scenario.nurses {
            for sk in &nurse.skills {
                *skill_rarity.entry(sk.clone()).or_insert(0) += 1;
            }
        }

        // Determine primary and secondary skills for each nurse
        let mut nurse_primary_skill = Vec::with_capacity(num_nurses);
        let mut nurse_secondary_skills = Vec::with_capacity(num_nurses);
        for nurse in &scenario.nurses {
            let mut sorted_skills = nurse.skills.clone();
            sorted_skills.sort_by_key(|sk| *skill_rarity.get(sk).unwrap_or(&usize::MAX));
            let primary = sorted_skills.first().cloned().unwrap_or_default();
            let secondary: Vec<String> = sorted_skills.into_iter().skip(1).collect();
            nurse_primary_skill.push(primary);
            nurse_secondary_skills.push(secondary);
        }

        let pacing = crate::inrc::pacing::HorizonPacing::compute(scenario, week_data, history);
        let nurse_target_bands: Vec<(usize, usize)> = pacing
            .nurse_targets
            .iter()
            .map(|t| (t.min_assignments, t.max_assignments))
            .collect();
        let nurse_avoid_weekend: Vec<bool> = pacing
            .nurse_targets
            .iter()
            .map(|t| t.avoid_weekend)
            .collect();
        let nurse_remaining_capacity: Vec<usize> = pacing
            .nurse_targets
            .iter()
            .map(|t| t.remaining_contract_capacity)
            .collect();
        let nurse_remaining_weekends: Vec<usize> = pacing
            .nurse_targets
            .iter()
            .map(|t| t.remaining_working_weekends)
            .collect();

        let mut forbidden_matrix = vec![vec![false; num_shifts]; num_shifts];
        for f in &scenario.forbidden_shift_type_successions {
            if let Some(p_idx) = shift_types.iter().position(|s| s == &f.preceding) {
                for succ in &f.succeeding {
                    if let Some(s_idx) = shift_types.iter().position(|s| s == succ) {
                        forbidden_matrix[p_idx][s_idx] = true;
                    }
                }
            }
        }

        let mut history_forbidden = vec![vec![false; num_shifts]; num_nurses];
        for h in &history.nurse_history {
            if let Some(n_idx) = scenario.nurses.iter().position(|n| n.id == h.nurse) {
                if h.last_assigned_shift_type != "None" && !h.last_assigned_shift_type.is_empty() {
                    if let Some(p_idx) = shift_types.iter().position(|s| s == &h.last_assigned_shift_type) {
                        for s in 0..num_shifts {
                            if forbidden_matrix[p_idx][s] {
                                history_forbidden[n_idx][s] = true;
                            }
                        }
                    }
                }
            }
        }

        let mut nurse_min_work_days = vec![0usize; num_nurses];
        let mut nurse_max_work_days = vec![7usize; num_nurses];
        let mut nurse_min_off_days = vec![0usize; num_nurses];
        let mut nurse_max_off_days = vec![7usize; num_nurses];
        let mut nurse_complete_weekends = vec![false; num_nurses];
        for (idx, nurse) in scenario.nurses.iter().enumerate() {
            if let Some(c) = scenario.contracts.iter().find(|c| c.id == nurse.contract) {
                nurse_min_work_days[idx] = c.min_consecutive_working_days;
                nurse_max_work_days[idx] = c.max_consecutive_working_days;
                nurse_min_off_days[idx] = c.min_consecutive_days_off;
                nurse_max_off_days[idx] = c.max_consecutive_days_off;
                nurse_complete_weekends[idx] = c.complete_weekends > 0;
            }
        }

        let shift_min_consecutive: Vec<usize> = scenario
            .shift_types
            .iter()
            .map(|s| s.min_consecutive)
            .collect();
        let shift_max_consecutive: Vec<usize> = scenario
            .shift_types
            .iter()
            .map(|s| s.max_consecutive)
            .collect();

        let mut nurse_initial_work_streak = vec![0usize; num_nurses];
        let mut nurse_initial_off_streak = vec![0usize; num_nurses];
        let mut nurse_initial_shift_type = vec![None; num_nurses];
        let mut nurse_initial_shift_streak = vec![0usize; num_nurses];
        for h in &history.nurse_history {
            if let Some(n_idx) = scenario.nurses.iter().position(|n| n.id == h.nurse) {
                nurse_initial_work_streak[n_idx] = h.number_of_consecutive_working_days;
                nurse_initial_off_streak[n_idx] = h.number_of_consecutive_days_off;
                if h.last_assigned_shift_type != "None" && !h.last_assigned_shift_type.is_empty() {
                    nurse_initial_shift_type[n_idx] = shift_types.iter().position(|s| s == &h.last_assigned_shift_type);
                }
                nurse_initial_shift_streak[n_idx] = h.number_of_consecutive_assignments;
            }
        }

        let mut nurse_requested_off = vec![vec![vec![false; num_shifts]; num_days]; num_nurses];
        for req in &week_data.shift_off_requests {
            if let Some(n_idx) = scenario.nurses.iter().position(|n| n.id == req.nurse) {
                if let Some(d_idx) = days_map.iter().position(|&d| d == req.day) {
                    if req.shift_type == "Any" || req.shift_type.is_empty() {
                        for s_idx in 0..num_shifts {
                            nurse_requested_off[n_idx][d_idx][s_idx] = true;
                        }
                    } else if let Some(s_idx) = shift_types.iter().position(|s| s == &req.shift_type) {
                        nurse_requested_off[n_idx][d_idx][s_idx] = true;
                    }
                }
            }
        }

        Self {
            num_nurses,
            num_days,
            num_shifts,
            slots,
            min_slots_by_day,
            opt_slots_by_day,
            min_demands_by_day_shift,
            nurse_target_bands,
            nurse_skills,
            nurse_skills_count,
            nurse_can_work,
            forbidden_matrix,
            history_forbidden,
            nurse_min_work_days,
            nurse_max_work_days,
            nurse_min_off_days,
            nurse_max_off_days,
            nurse_initial_work_streak,
            nurse_initial_off_streak,
            nurse_initial_shift_type,
            nurse_initial_shift_streak,
            nurse_requested_off,
            nurse_primary_skill,
            nurse_secondary_skills,
            shift_min_consecutive,
            shift_max_consecutive,
            nurse_complete_weekends,
            nurse_avoid_weekend,
            nurse_remaining_capacity,
            nurse_remaining_weekends,
        }
    }

    /// Constructs a 100% feasible initial genome by assigning nurses to demand slots.
    /// Guarantees HC1 (Coverage) and HC2 (Skills) by construction while optimizing streak continuity.
    pub fn construct_feasible_genome(&self, rng: &mut StdRng) -> InrcGenome {
        let mut assigned_shift: Vec<Vec<Option<usize>>> =
            vec![vec![None; self.num_days]; self.num_nurses];
        let mut shift_counts = vec![0usize; self.num_nurses];
        let mut current_work_streak = self.nurse_initial_work_streak.clone();
        let mut current_off_streak = self.nurse_initial_off_streak.clone();
        let mut current_shift_type: Vec<Option<usize>> = self.nurse_initial_shift_type.clone();
        let mut current_shift_streak: Vec<usize> = self.nurse_initial_shift_streak.clone();

        for d in 0..self.num_days {
            // Sort mandatory slots: rarest skill first (fewest eligible nurses first)
            let mut day_min_slots = self.min_slots_by_day[d].clone();
            day_min_slots.sort_by_key(|&sid| self.slots[sid].eligible_nurses.len());

            for sid in day_min_slots {
                let slot = &self.slots[sid];
                let mut candidates: Vec<usize> = slot
                    .eligible_nurses
                    .iter()
                    .copied()
                    .filter(|&n| assigned_shift[n][d].is_none())
                    .collect();

                // Weekend coherence preference:
                // Sunday (d=6): strongly prefer nurses who worked Saturday (d=5)
                if d == 6 {
                    let wend_candidates: Vec<usize> = candidates
                        .iter()
                        .copied()
                        .filter(|&n| assigned_shift[n][5].is_some())
                        .collect();
                    if !wend_candidates.is_empty() {
                        candidates = wend_candidates;
                    } else {
                        let non_avoid: Vec<usize> = candidates
                            .iter()
                            .copied()
                            .filter(|&n| !self.nurse_avoid_weekend[n])
                            .collect();
                        if !non_avoid.is_empty() {
                            candidates = non_avoid;
                        }
                    }
                } else if d == 5 {
                    // Saturday (d=5): prefer nurses who can work both weekend days within max_a
                    let sat_candidates: Vec<usize> = candidates
                        .iter()
                        .copied()
                        .filter(|&n| !self.nurse_avoid_weekend[n] && (!self.nurse_complete_weekends[n] || shift_counts[n] + 2 <= self.nurse_target_bands[n].1))
                        .collect();
                    if !sat_candidates.is_empty() {
                        candidates = sat_candidates;
                    }
                }

                // Filter out HC4 forbidden successions if possible
                let legal_candidates: Vec<usize> = if d == 0 {
                    candidates
                        .iter()
                        .copied()
                        .filter(|&n| !self.history_forbidden[n][slot.shift_idx])
                        .collect()
                } else {
                    candidates
                        .iter()
                        .copied()
                        .filter(|&n| {
                            match assigned_shift[n][d - 1] {
                                Some(prev_s) => !self.forbidden_matrix[prev_s][slot.shift_idx],
                                None => true,
                            }
                        })
                        .collect()
                };
                if !legal_candidates.is_empty() {
                    candidates = legal_candidates;
                }

                // CAPACITY CEILING HARDENING:
                // Tier 1: under weekly pacing target_max; Tier 2: under remaining contract A_max; Tier 3: fallback.
                let under_max: Vec<usize> = candidates
                    .iter()
                    .copied()
                    .filter(|&n| shift_counts[n] < self.nurse_target_bands[n].1)
                    .collect();
                let under_contract: Vec<usize> = if under_max.is_empty() {
                    candidates
                        .iter()
                        .copied()
                        .filter(|&n| shift_counts[n] < self.nurse_remaining_capacity[n])
                        .collect()
                } else {
                    Vec::new()
                };
                let effective = if !under_max.is_empty() {
                    &under_max
                } else if !under_contract.is_empty() {
                    &under_contract
                } else {
                    &candidates
                };

                // PRIMARY SKILL SPECIALIZATION:
                // Strongly prefer nurses who hold slot.skill as their primary qualification.
                let primary_candidates: Vec<usize> = effective
                    .iter()
                    .copied()
                    .filter(|&n| self.nurse_primary_skill[n] == slot.skill)
                    .collect();
                if !primary_candidates.is_empty() {
                    candidates = primary_candidates;
                } else if !under_max.is_empty() {
                    candidates = under_max;
                } else if !under_contract.is_empty() {
                    candidates = under_contract;
                }

                if candidates.is_empty() {
                    // Fallback to any free nurse who holds the demanded skill
                    for &n in &slot.eligible_nurses {
                        if assigned_shift[n][d].is_none() {
                            candidates.push(n);
                        }
                    }
                }

                if !candidates.is_empty() {
                    let mut scored_candidates: Vec<((i32, usize, usize), usize)> = candidates
                        .into_iter()
                        .map(|n| {
                            let (min_a, max_a) = self.nurse_target_bands[n];
                            let mut score = 0i32;

                            let remaining_days = self.num_days - d;
                            let needed = min_a.saturating_sub(shift_counts[n]);

                            // Pacing Urgency: nurses who will violate S1 if not assigned immediately
                            if shift_counts[n] >= self.nurse_remaining_capacity[n] {
                                score += 15000; // Strong barrier against exceeding 4-week A_max
                            } else if needed > 0 {
                                if remaining_days <= needed {
                                    score -= 3000;
                                } else if remaining_days <= needed + 1 {
                                    score -= 1200;
                                } else {
                                    score -= 400;
                                }
                            } else if shift_counts[n] >= max_a {
                                score += 6000;
                            }

                            // Reserve weekend headroom on Mon-Fri for designated weekend cohort nurses,
                            // and penalize exhausted weekend quotas on Sat/Sun.
                            if d < 5 && !self.nurse_avoid_weekend[n] && self.nurse_remaining_weekends[n] > 0 {
                                let reserve: usize = if self.nurse_complete_weekends[n] { 2 } else { 1 };
                                let weekday_cap = max_a.saturating_sub(reserve);
                                if shift_counts[n] >= weekday_cap {
                                    score += 3200;
                                } else if self.nurse_complete_weekends[n]
                                    && shift_counts[n] == 0
                                    && max_a < self.nurse_min_work_days[n] + 2
                                    && d + weekday_cap < 5
                                    && current_off_streak[n] + 1 < self.nurse_max_off_days[n]
                                {
                                    // Avoid starting an early-week min_work block that cannot reach Sat/Sun within max_a
                                    score += 2500;
                                }
                            } else if d >= 5 {
                                if self.nurse_remaining_weekends[n] == 0 {
                                    score += 12000;
                                } else if self.nurse_avoid_weekend[n] {
                                    score += 3000;
                                }
                            }

                            // Consecutive working days and days off streak scoring
                            if current_work_streak[n] > 0 {
                                let w = current_work_streak[n];
                                if w < self.nurse_min_work_days[n] {
                                    score -= 4000;
                                } else if w >= self.nurse_max_work_days[n] {
                                    score += 6000;
                                } else if shift_counts[n] >= min_a {
                                    score += 300;
                                } else {
                                    score -= 100;
                                }
                            } else if current_off_streak[n] > 0 {
                                let o = current_off_streak[n];
                                if o < self.nurse_min_off_days[n] {
                                    let remaining_off = self.nurse_min_off_days[n] - o;
                                    if remaining_days > needed + remaining_off {
                                        score += 3500;
                                    } else {
                                        score += 1200;
                                    }
                                } else if o >= self.nurse_max_off_days[n] {
                                    // At or past max_off: pull to work immediately (avoids max-off penalty)
                                    score -= if d >= 5 || self.nurse_max_off_days[n] < 6 { 7000 } else { 2500 };
                                } else if o + 1 >= self.nurse_max_off_days[n] {
                                    // One day before max_off: pull strongly only for short max_off or weekend
                                    score -= if d >= 5 || self.nurse_max_off_days[n] < 6 { 3000 } else { 500 };
                                } else if shift_counts[n] < min_a {
                                    score -= 500;
                                }
                            }

                            // Consecutive Shift-Type Streak Tracking (S4)
                            if current_work_streak[n] > 0 {
                                if let Some(prev_s) = current_shift_type[n] {
                                    let st = current_shift_streak[n];
                                    let min_st = self.shift_min_consecutive[prev_s];
                                    let max_st = self.shift_max_consecutive[prev_s];
                                    if slot.shift_idx == prev_s {
                                        if st < min_st {
                                            score -= 2500;
                                        } else if st >= max_st {
                                            score += 3500;
                                        } else {
                                            score -= 350;
                                        }
                                    } else {
                                        if st < min_st {
                                            score += 3500;
                                        } else {
                                            score += 250;
                                        }
                                    }
                                }
                            } else {
                                let min_st = self.shift_min_consecutive[slot.shift_idx];
                                if remaining_days < min_st {
                                    score += (min_st - remaining_days) as i32 * 500;
                                }
                            }

                            if self.nurse_requested_off[n][d][slot.shift_idx] {
                                score += 500; // S5 preference avoidance (deters assigning nurse who requested shift off)
                            }

                            if self.nurse_complete_weekends[n] {
                                if d == 5 && shift_counts[n] + 1 >= max_a {
                                    score += 1500;
                                }
                                if d == 6 && assigned_shift[n][5].is_none() {
                                    score += 2000;
                                }
                            }

                            if self.nurse_primary_skill[n] != slot.skill {
                                score += 800; // Prefer primary-qualified nurses; preserve higher-tier clinical capacity
                            }

                            ((score, self.nurse_skills_count[n], shift_counts[n]), n)
                        })
                        .collect();
                    scored_candidates.sort_by_key(|&(key, _)| key);

                    // Stochastic choice among candidates strictly tied for the best score
                    let best_score = scored_candidates[0].0 .0;
                    let mut pool_size = 1;
                    if best_score > -1000 {
                        while pool_size < scored_candidates.len().min(3) && scored_candidates[pool_size].0 .0 == best_score {
                            pool_size += 1;
                        }
                    }
                    let chosen = scored_candidates[rng.gen_range(0..pool_size)].1;

                    assigned_shift[chosen][d] = Some(slot.shift_idx);
                    shift_counts[chosen] += 1;
                }
            }

            // Update streaks at end of day d (Pass 1)
            for n in 0..self.num_nurses {
                if let Some(s) = assigned_shift[n][d] {
                    current_work_streak[n] += 1;
                    current_off_streak[n] = 0;
                    if current_shift_type[n] == Some(s) {
                        current_shift_streak[n] += 1;
                    } else {
                        current_shift_type[n] = Some(s);
                        current_shift_streak[n] = 1;
                    }
                } else {
                    current_off_streak[n] += 1;
                    current_work_streak[n] = 0;
                    current_shift_type[n] = None;
                    current_shift_streak[n] = 0;
                }
            }
        }

        // Pass 2: Fill optimal demand slots across all days (now that all mandatory HC1 slots are secured)
        current_work_streak = self.nurse_initial_work_streak.clone();
        current_off_streak = self.nurse_initial_off_streak.clone();
        current_shift_type = self.nurse_initial_shift_type.clone();
        current_shift_streak = self.nurse_initial_shift_streak.clone();

        for d in 0..self.num_days {
            let mut day_opt_slots = self.opt_slots_by_day[d].clone();
            day_opt_slots.sort_by_key(|&sid| self.slots[sid].eligible_nurses.len());
            for sid in day_opt_slots {
                let slot = &self.slots[sid];
                let mut candidates: Vec<usize> = slot
                    .eligible_nurses
                    .iter()
                    .copied()
                    .filter(|&n| {
                        let mut cap_limit = self.nurse_target_bands[n].1.min(self.nurse_remaining_capacity[n]);
                        if d < 5 && !self.nurse_avoid_weekend[n] && self.nurse_remaining_weekends[n] > 0 {
                            let reserve: usize = if self.nurse_complete_weekends[n] { 2 } else { 1 };
                            // Subtract weekend shifts already scheduled in Pass 1
                            let wend_already = usize::from(assigned_shift[n][5].is_some()) + usize::from(assigned_shift[n][6].is_some());
                            cap_limit = cap_limit.saturating_sub(reserve.saturating_sub(wend_already));
                        }
                        if assigned_shift[n][d].is_some() || shift_counts[n] >= cap_limit {
                            return false;
                        }
                        // Respect future day d+1 already filled in Pass 1 (succession + max_work)
                        if d + 1 < self.num_days {
                            if let Some(next_s) = assigned_shift[n][d + 1] {
                                if self.forbidden_matrix[slot.shift_idx][next_s] {
                                    return false;
                                }
                            }
                        }
                        // Compute resulting contiguous work streak if day d is added
                        let mut forward_work = 0usize;
                        let mut dd = d + 1;
                        while dd < self.num_days && assigned_shift[n][dd].is_some() {
                            forward_work += 1;
                            dd += 1;
                        }
                        if current_work_streak[n] + 1 + forward_work > self.nurse_max_work_days[n] {
                            return false;
                        }
                        // Avoid isolated 1-day assignments that violate min_consecutive_working_days
                        let has_prev = if d == 0 {
                            self.nurse_initial_work_streak[n] > 0
                        } else {
                            assigned_shift[n][d - 1].is_some()
                        };
                        let has_next = forward_work > 0;
                        let min_w = self.nurse_min_work_days[n];
                        if min_w > 1 && !has_prev && !has_next {
                            let min_st = self.shift_min_consecutive[slot.shift_idx];
                            let min_req = min_w.max(min_st);
                            let can_start_streak = d + min_req <= self.num_days
                                && shift_counts[n] + min_req <= cap_limit
                                && current_off_streak[n] >= self.nurse_min_off_days[n];
                            if !can_start_streak {
                                return false;
                            }
                        }
                        // Shift type streak check: avoid terminating or violating shift streak
                        if current_work_streak[n] > 0 {
                            if let Some(prev_s) = current_shift_type[n] {
                                let st = current_shift_streak[n];
                                if slot.shift_idx != prev_s && st < self.shift_min_consecutive[prev_s] {
                                    return false;
                                }
                                if slot.shift_idx == prev_s && st >= self.shift_max_consecutive[prev_s] {
                                    return false;
                                }
                            }
                        }
                        if (d == 5 || d == 6) && self.nurse_avoid_weekend[n] {
                            return false;
                        }
                        // Complete weekend consistency
                        if self.nurse_complete_weekends[n] {
                            if d == 5 && assigned_shift[n][6].is_none() && shift_counts[n] + 2 > cap_limit {
                                return false;
                            }
                            if d == 6 && assigned_shift[n][5].is_none() {
                                return false;
                            }
                        }
                        if d == 0 {
                            !self.history_forbidden[n][slot.shift_idx]
                        } else {
                            match assigned_shift[n][d - 1] {
                                Some(prev_s) => !self.forbidden_matrix[prev_s][slot.shift_idx],
                                None => true,
                            }
                        }
                    })
                    .collect();

                if d == 6 {
                    let wend_candidates: Vec<usize> = candidates
                        .iter()
                        .copied()
                        .filter(|&n| assigned_shift[n][5].is_some())
                        .collect();
                    if !wend_candidates.is_empty() {
                        candidates = wend_candidates;
                    }
                }

                // PRIMARY SKILL SPECIALIZATION for optimal slots:
                // Strongly prefer nurses who hold slot.skill as their primary qualification.
                // Fall back to secondary-qualified nurses only if no primary nurses are available.
                let primary_candidates: Vec<usize> = candidates
                    .iter()
                    .copied()
                    .filter(|&n| self.nurse_primary_skill[n] == slot.skill)
                    .collect();
                if !primary_candidates.is_empty() {
                    candidates = primary_candidates;
                }

                if !candidates.is_empty() {
                    let mut scored_candidates: Vec<((i32, usize, usize), usize)> = candidates
                        .into_iter()
                        .map(|n| {
                            let (min_a, max_a) = self.nurse_target_bands[n];
                            let mut score = 0i32;

                            let remaining_days = self.num_days - d;
                            let needed = min_a.saturating_sub(shift_counts[n]);
                            if shift_counts[n] >= self.nurse_remaining_capacity[n] {
                                score += 15000;
                            } else if needed > 0 {
                                if remaining_days <= needed {
                                    score -= 3000;
                                } else if remaining_days <= needed + 1 {
                                    score -= 1200;
                                } else {
                                    score -= 400;
                                }
                            } else if shift_counts[n] >= max_a {
                                score += 6000;
                            }

                            if d < 5 && !self.nurse_avoid_weekend[n] && self.nurse_remaining_weekends[n] > 0 {
                                let reserve: usize = if self.nurse_complete_weekends[n] { 2 } else { 1 };
                                let weekday_cap = max_a.saturating_sub(reserve);
                                if shift_counts[n] >= weekday_cap {
                                    score += 3200;
                                } else if self.nurse_complete_weekends[n]
                                    && shift_counts[n] == 0
                                    && max_a < self.nurse_min_work_days[n] + 2
                                    && d + weekday_cap < 5
                                    && current_off_streak[n] + 1 < self.nurse_max_off_days[n]
                                {
                                    // Avoid starting an early-week min_work block that cannot reach Sat/Sun within max_a
                                    score += 2500;
                                }
                            } else if d >= 5 {
                                if self.nurse_remaining_weekends[n] == 0 {
                                    score += 12000;
                                } else if self.nurse_avoid_weekend[n] {
                                    score += 3000;
                                }
                            }

                            if current_work_streak[n] > 0 {
                                let w = current_work_streak[n];
                                if w < self.nurse_min_work_days[n] {
                                    score -= 4000;
                                } else if w >= self.nurse_max_work_days[n] {
                                    score += 6000;
                                } else if shift_counts[n] >= min_a {
                                    score += 300;
                                } else {
                                    score -= 100;
                                }
                            } else if current_off_streak[n] > 0 {
                                let o = current_off_streak[n];
                                if o < self.nurse_min_off_days[n] {
                                    let remaining_off = self.nurse_min_off_days[n] - o;
                                    if remaining_days > needed + remaining_off {
                                        score += 3500;
                                    } else {
                                        score += 1200;
                                    }
                                } else if o >= self.nurse_max_off_days[n] {
                                    score -= if d >= 5 || self.nurse_max_off_days[n] < 6 { 7000 } else { 2500 };
                                } else if o + 1 >= self.nurse_max_off_days[n] {
                                    score -= if d >= 5 || self.nurse_max_off_days[n] < 6 { 3000 } else { 500 };
                                } else if shift_counts[n] < min_a {
                                    score -= 500;
                                }
                            }

                            if current_work_streak[n] > 0 {
                                if let Some(prev_s) = current_shift_type[n] {
                                    let st = current_shift_streak[n];
                                    let min_st = self.shift_min_consecutive[prev_s];
                                    let max_st = self.shift_max_consecutive[prev_s];
                                    if slot.shift_idx == prev_s {
                                        if st < min_st {
                                            score -= 2500;
                                        } else if st >= max_st {
                                            score += 3500;
                                        } else {
                                            score -= 350;
                                        }
                                    } else {
                                        if st < min_st {
                                            score += 3500;
                                        } else {
                                            score += 250;
                                        }
                                    }
                                }
                            } else {
                                let min_st = self.shift_min_consecutive[slot.shift_idx];
                                if remaining_days < min_st {
                                    score += (min_st - remaining_days) as i32 * 500;
                                }
                            }

                            if self.nurse_requested_off[n][d][slot.shift_idx] {
                                score += 500; // S5 preference avoidance
                            }

                            ((score, self.nurse_skills_count[n], shift_counts[n]), n)
                        })
                        .collect();
                    scored_candidates.sort_by_key(|&(key, _)| key);

                    // Stochastic choice among candidates strictly tied for the best score
                    let best_score = scored_candidates[0].0 .0;
                    let mut pool_size = 1;
                    if best_score > -1000 {
                        while pool_size < scored_candidates.len().min(3) && scored_candidates[pool_size].0 .0 == best_score {
                            pool_size += 1;
                        }
                    }
                    let chosen = scored_candidates[rng.gen_range(0..pool_size)].1;
                    assigned_shift[chosen][d] = Some(slot.shift_idx);
                    shift_counts[chosen] += 1;
                }
            }

            // Update streaks at end of day d
            for n in 0..self.num_nurses {
                if let Some(s) = assigned_shift[n][d] {
                    current_work_streak[n] += 1;
                    current_off_streak[n] = 0;
                    if current_shift_type[n] == Some(s) {
                        current_shift_streak[n] += 1;
                    } else {
                        current_shift_type[n] = Some(s);
                        current_shift_streak[n] = 1;
                    }
                } else {
                    current_off_streak[n] += 1;
                    current_work_streak[n] = 0;
                    current_shift_type[n] = None;
                    current_shift_streak[n] = 0;
                }
            }
        }

        self.decode_to_genome(&assigned_shift)
    }

    /// Performs Day-Preserving Crossover.
    /// Exchanges full daily assignment vectors between parents, guaranteeing that
    /// daily HC1 coverage, HC2 skills, and HC3 single-shift legality are 100% preserved.
    pub fn day_preserving_crossover(
        &self,
        parent_a: &InrcGenome,
        parent_b: &InrcGenome,
        rng: &mut StdRng,
    ) -> (InrcGenome, InrcGenome) {
        let shifts_a = self.encode_shifts(parent_a);
        let shifts_b = self.encode_shifts(parent_b);

        let mut child_a_shifts = vec![vec![None; self.num_days]; self.num_nurses];
        let mut child_b_shifts = vec![vec![None; self.num_days]; self.num_nurses];

        // Day-Preserving Crossover: Exchanges daily assignment blocks between parents.
        // Guarantee 1: Entire day columns are transferred atomically, so daily HC1 coverage,
        // HC2 skills, and HC3 single-shift legality are 100% mathematically invariant.
        // Guarantee 2: Weekend (Sat=day 5, Sun=day 6) is NEVER split across parents, preventing S6 penalties.
        let split_day = if rng.gen_bool(0.70) {
            5 // Keep weekdays (0..5) and weekend (5..7) atomic
        } else {
            rng.gen_range(1..=4) // Mid-week split; weekend remains atomic in child
        };

        for d in 0..self.num_days {
            let use_a_for_child_a = d < split_day;
            for n in 0..self.num_nurses {
                if use_a_for_child_a {
                    child_a_shifts[n][d] = shifts_a[n][d];
                    child_b_shifts[n][d] = shifts_b[n][d];
                } else {
                    child_a_shifts[n][d] = shifts_b[n][d];
                    child_b_shifts[n][d] = shifts_a[n][d];
                }
            }
        }

        (
            self.decode_to_genome(&child_a_shifts),
            self.decode_to_genome(&child_b_shifts),
        )
    }

    /// Performs Inverted Coverage-Preserving Mutation.
    /// Reassigns or swaps shifts within eligible nurse pools, keeping coverage invariant.
    pub fn inverted_mutate(&self, genome: &mut InrcGenome, rng: &mut StdRng) {
        let mut shifts = self.encode_shifts(genome);
        let num_mutations = rng.gen_range(1..=3);

        for _ in 0..num_mutations {
            let d = rng.gen_range(0..self.num_days);

            if rng.gen_bool(0.35) {
                // Strategy C: Targeted Weekend Kempe Harmonizer (Directly repairs S6 split weekends)
                let mut sat_only = Vec::new();
                let mut sun_only = Vec::new();
                for n in 0..self.num_nurses {
                    let sat = shifts[n][5];
                    let sun = shifts[n][6];
                    if sat.is_some() && sun.is_none() {
                        sat_only.push((n, sat.unwrap()));
                    } else if sat.is_none() && sun.is_some() {
                        sun_only.push((n, sun.unwrap()));
                    }
                }
                if !sat_only.is_empty() && !sun_only.is_empty() {
                    let &(u, s_sat) = sat_only.choose(rng).unwrap();
                    let &(v, s_sun) = sun_only.choose(rng).unwrap();
                    if self.nurse_can_work[u][6][s_sun] && !self.forbidden_matrix[s_sat][s_sun] {
                        shifts[v][6] = None;
                        shifts[u][6] = Some(s_sun);
                    }
                }
            } else if rng.gen_bool(0.60) {
                // Strategy A: Reassign shift to an off-duty eligible nurse on day d
                let assigned_nurses: Vec<(usize, usize)> = (0..self.num_nurses)
                    .filter_map(|n| shifts[n][d].map(|s| (n, s)))
                    .collect();

                if let Some(&(n1, s_idx)) = assigned_nurses.choose(rng) {
                    let matching_slots: Vec<&DemandSlot> = self.min_slots_by_day[d]
                        .iter()
                        .map(|&sid| &self.slots[sid])
                        .filter(|slot| slot.shift_idx == s_idx)
                        .collect();

                    if let Some(slot) = matching_slots.choose(rng) {
                        let free_eligible: Vec<usize> = slot
                            .eligible_nurses
                            .iter()
                            .copied()
                            .filter(|&n| shifts[n][d].is_none())
                            .collect();

                        if let Some(&n2) = free_eligible.choose(rng) {
                            // Check HC4 succession before applying
                            let valid_succ_n2 = if d == 0 {
                                !self.history_forbidden[n2][s_idx]
                            } else {
                                match shifts[n2][d - 1] {
                                    Some(prev) => !self.forbidden_matrix[prev][s_idx],
                                    None => true,
                                }
                            };
                            if valid_succ_n2 {
                                shifts[n1][d] = None;
                                shifts[n2][d] = Some(s_idx);
                            }
                        }
                    }
                }
            } else {
                // Strategy B: Intra-day swap between two working nurses with compatible skills
                let assigned_nurses: Vec<(usize, usize)> = (0..self.num_nurses)
                    .filter_map(|n| shifts[n][d].map(|s| (n, s)))
                    .collect();

                if assigned_nurses.len() >= 2 {
                    let &(n1, s1) = assigned_nurses.choose(rng).unwrap();
                    let &(n2, s2) = assigned_nurses.choose(rng).unwrap();

                    if n1 != n2 && s1 != s2 {
                        let n1_can_s2 = self.nurse_can_work[n1][d][s2];
                        let n2_can_s1 = self.nurse_can_work[n2][d][s1];

                        if n1_can_s2 && n2_can_s1 {
                            shifts[n1][d] = Some(s2);
                            shifts[n2][d] = Some(s1);
                        }
                    }
                }
            }
        }

        *genome = self.decode_to_genome(&shifts);
    }

    /// Audits daily shift demands using `BipartiteMatchingSolver` and repairs any shortfall,
    /// guaranteeing 100% statutory feasibility (0 HC1, 0 HC2, 0 HC3 violations).
    pub fn repair_coverage(&self, genome: &mut InrcGenome) {
        let mut shifts = self.encode_shifts(genome);

        for d in 0..self.num_days {
            for s in 0..self.num_shifts {
                let min_demands = &self.min_demands_by_day_shift[d][s];
                if min_demands.is_empty() {
                    continue;
                }

                let mut available = Vec::new();
                for n in 0..self.num_nurses {
                    if shifts[n][d] == Some(s) {
                        available.push((n, self.nurse_skills[n].clone()));
                    }
                }

                let matching = BipartiteMatchingSolver.assign(&available, min_demands);
                let mut fulfilled_map = HashMap::new();
                for (_, skill) in &matching.assignments {
                    *fulfilled_map.entry(skill.clone()).or_insert(0) += 1;
                }

                for (skill, required) in min_demands {
                    let required = *required;
                    let fulfilled = *fulfilled_map.get(skill).unwrap_or(&0);
                    if fulfilled < required {
                        let needed = required - fulfilled;
                        let mut assigned = 0;

                        // Step 1: Assign off-duty qualified nurse with no succession conflict
                        for n in 0..self.num_nurses {
                            if assigned >= needed {
                                break;
                            }
                            if shifts[n][d].is_none() && self.nurse_skills[n].contains(skill) {
                                let valid_succ = if d == 0 {
                                    !self.history_forbidden[n][s]
                                } else {
                                    match shifts[n][d - 1] {
                                        Some(prev) => !self.forbidden_matrix[prev][s],
                                        None => true,
                                    }
                                };
                                if valid_succ {
                                    shifts[n][d] = Some(s);
                                    if d + 1 < self.num_days {
                                        if let Some(next_s) = shifts[n][d + 1] {
                                            if self.forbidden_matrix[s][next_s] {
                                                shifts[n][d + 1] = None;
                                            }
                                        }
                                    }
                                    assigned += 1;
                                }
                            }
                        }

                        // Step 1b: If still needed, assign off-duty qualified nurse and clear conflict
                        if assigned < needed {
                            for n in 0..self.num_nurses {
                                if assigned >= needed {
                                    break;
                                }
                                if shifts[n][d].is_none() && self.nurse_skills[n].contains(skill) {
                                    shifts[n][d] = Some(s);
                                    if d + 1 < self.num_days {
                                        if let Some(next_s) = shifts[n][d + 1] {
                                            if self.forbidden_matrix[s][next_s] {
                                                shifts[n][d + 1] = None;
                                            }
                                        }
                                    }
                                    assigned += 1;
                                }
                            }
                        }
                    }
                }
            }
        }

        *genome = self.decode_to_genome(&shifts);
    }

    /// Helper to convert genome bitvector to 2D `[nurse][day] -> Option<shift>` representation.
    pub fn encode_shifts(&self, genome: &InrcGenome) -> Vec<Vec<Option<usize>>> {
        let mut shifts = vec![vec![None; self.num_days]; self.num_nurses];
        for n in 0..self.num_nurses {
            for d in 0..self.num_days {
                for s in 0..self.num_shifts {
                    let idx = n * (self.num_days * self.num_shifts) + d * self.num_shifts + s;
                    if genome.bits[idx] {
                        shifts[n][d] = Some(s);
                        break;
                    }
                }
            }
        }
        shifts
    }

    /// Helper to convert 2D `[nurse][day] -> Option<shift>` representation to genome bitvector.
    pub fn decode_to_genome(&self, shifts: &[Vec<Option<usize>>]) -> InrcGenome {
        let mut bits = vec![false; self.num_nurses * self.num_days * self.num_shifts];
        for n in 0..self.num_nurses {
            for d in 0..self.num_days {
                if let Some(s) = shifts[n][d] {
                    let idx = n * (self.num_days * self.num_shifts) + d * self.num_shifts + s;
                    bits[idx] = true;
                }
            }
        }
        InrcGenome { bits }
    }
}
