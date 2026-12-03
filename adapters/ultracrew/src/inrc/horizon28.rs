//! `ultracrew::inrc::horizon28` — Stage-2 Whole-Horizon Joint Optimization Engine.
//!
//! Co-optimizes the complete stitched multi-week INRC-II roster (`N x 7*W` days) starting
//! from a Stage-1 certified `0 HC` sequential warm start. Eliminates sequential boundary
//! artifacts, surrogate Week-2 pacing approximations, and inter-week `A_max`/`max_wend`
//! exhaustion via:
//! - Zero-allocation single-nurse whole-horizon exact evaluator (`eval_nurse_horizon`)
//! - Incremental `O(1)` coverage & nurse penalty delta evaluation (`HorizonState`)
//! - Five cross-week ALNS/SA operators (Cohort Week Swap, Cross-Week Weekend Transfer,
//!   Surplus-to-Deficit Reallocation, Cross-Border/Window & Cross-Skill Swap, and
//!   Compressed Multi-Week RCSP Ruin-and-Recreate)
//! - Deterministic post-SA whole-horizon local polish

use rand::rngs::StdRng;
use rand::{Rng, SeedableRng};
use std::collections::{BTreeMap, HashMap};

use crate::inrc::evaluator::{ALNS_REACTION_FACTOR, ALNS_WINDOW_SIZE};
use crate::inrc::models::{
    InrcHistory, InrcScenario, InrcWeekData, ObjectiveWeights,
};
use crate::inrc::optimization::InrcGenome;

const DP_INF: i64 = i64::MAX / 4;
const DAYS_OF_WEEK: [&str; 7] = [
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
];

/// Compact 2-byte assignment cell for cache-local multi-week nurse rows.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct SlotAssign {
    pub shift: u8,
    pub skill: u8,
}

#[derive(Clone, Copy, Debug, Default)]
pub struct NurseHistoryHorizon {
    pub init_assignments: u16,
    pub init_working_weekends: u16,
    pub last_shift: Option<u8>,
    pub work_streak: u16,
    pub off_streak: u16,
    pub shift_streak: u16,
}

#[derive(Clone, Debug)]
pub struct ContractSpecHorizon {
    pub min_assignments: u16,
    pub max_assignments: u16,
    pub min_work: u16,
    pub max_work: u16,
    pub min_off: u16,
    pub max_off: u16,
    pub max_working_weekends: u16,
    pub complete_weekends: bool,
}

#[derive(Clone, Debug)]
pub struct HorizonProblem {
    pub num_weeks: usize,
    pub total_days: usize,
    pub num_nurses: usize,
    pub num_shifts: usize,
    pub num_skills: usize,
    pub weights: ObjectiveWeights,
    pub contracts: Vec<ContractSpecHorizon>,
    pub nurse_contract: Vec<usize>,
    pub nurse_skills_mask: Vec<u32>,
    pub nurse_primary_skill: Vec<u8>,
    pub nurse_history: Vec<NurseHistoryHorizon>,
    pub shift_min_cons: Vec<u16>,
    pub shift_max_cons: Vec<u16>,
    pub forbidden_succ: Vec<bool>, // [prev_shift * num_shifts + next_shift]
    pub min_req: Vec<u16>,         // [d * num_shifts * num_skills + s * num_skills + k]
    pub opt_req: Vec<u16>,         // [d * num_shifts * num_skills + s * num_skills + k]
    pub pref_penalty: Vec<u16>,    // [n * total_days * num_shifts + d * num_shifts + s]
    pub cohorts: Vec<Vec<usize>>,  // Grouped by (contract_idx, nurse_skills_mask)
    pub nurse_cohort: Vec<usize>,
    pub skill_groups: Vec<Vec<usize>>, // Grouped by nurse_skills_mask across contracts
}

impl HorizonProblem {
    #[inline(always)]
    pub fn req_idx(&self, d: usize, s: usize, k: usize) -> usize {
        (d * self.num_shifts + s) * self.num_skills + k
    }

    #[inline(always)]
    pub fn pref_idx(&self, n: usize, d: usize, s: usize) -> usize {
        (n * self.total_days + d) * self.num_shifts + s
    }

    #[inline(always)]
    pub fn is_forbidden(&self, prev_s: usize, next_s: usize) -> bool {
        self.forbidden_succ[prev_s * self.num_shifts + next_s]
    }

    /// Builds a joint multi-week problem directly from parsed INRC-II scenario, `H0`, and weeks.
    pub fn from_inrc(
        scenario: &InrcScenario,
        init_history: &InrcHistory,
        week_datas: &[InrcWeekData],
        weights: &ObjectiveWeights,
    ) -> Self {
        let num_weeks = week_datas.len();
        let total_days = num_weeks * 7;
        let num_nurses = scenario.nurses.len();
        let num_shifts = scenario.shift_types.len();
        let num_skills = scenario.skills.len();

        let shift_min_cons: Vec<u16> = scenario
            .shift_types
            .iter()
            .map(|s| s.min_consecutive as u16)
            .collect();
        let shift_max_cons: Vec<u16> = scenario
            .shift_types
            .iter()
            .map(|s| s.max_consecutive as u16)
            .collect();

        let mut forbidden_succ = vec![false; num_shifts * num_shifts];
        for rule in &scenario.forbidden_shift_type_successions {
            if let Some(p_idx) = scenario.shift_types.iter().position(|s| s.id == rule.preceding) {
                for succ in &rule.succeeding {
                    if let Some(s_idx) = scenario.shift_types.iter().position(|s| &s.id == succ) {
                        forbidden_succ[p_idx * num_shifts + s_idx] = true;
                    }
                }
            }
        }

        let contracts: Vec<ContractSpecHorizon> = scenario
            .contracts
            .iter()
            .map(|c| ContractSpecHorizon {
                min_assignments: c.min_assignments as u16,
                max_assignments: c.max_assignments as u16,
                min_work: c.min_consecutive_working_days as u16,
                max_work: c.max_consecutive_working_days as u16,
                min_off: c.min_consecutive_days_off as u16,
                max_off: c.max_consecutive_days_off as u16,
                max_working_weekends: c.max_working_weekends as u16,
                complete_weekends: c.complete_weekends > 0,
            })
            .collect();

        let mut nurse_contract = Vec::with_capacity(num_nurses);
        let mut nurse_skills_mask = Vec::with_capacity(num_nurses);
        let mut nurse_primary_skill = Vec::with_capacity(num_nurses);

        for nurse in &scenario.nurses {
            let c_idx = scenario
                .contracts
                .iter()
                .position(|c| c.id == nurse.contract)
                .unwrap_or(0);
            nurse_contract.push(c_idx);

            let mut mask = 0u32;
            let mut primary = 0u8;
            for (pos_i, sk) in nurse.skills.iter().enumerate() {
                if let Some(k_idx) = scenario.skills.iter().position(|s| s == sk) {
                    mask |= 1u32 << k_idx;
                    if pos_i == 0 {
                        primary = k_idx as u8;
                    }
                }
            }
            nurse_skills_mask.push(mask);
            nurse_primary_skill.push(primary);
        }

        let hist_map: HashMap<&str, _> = init_history
            .nurse_history
            .iter()
            .map(|h| (h.nurse.as_str(), h))
            .collect();

        let mut nurse_history = Vec::with_capacity(num_nurses);
        for nurse in &scenario.nurses {
            if let Some(h) = hist_map.get(nurse.id.as_str()) {
                let ws = h.number_of_consecutive_working_days as u16;
                let last_shift = if ws > 0
                    && !h.last_assigned_shift_type.is_empty()
                    && h.last_assigned_shift_type != "None"
                {
                    scenario
                        .shift_types
                        .iter()
                        .position(|s| s.id == h.last_assigned_shift_type)
                        .map(|idx| idx as u8)
                } else {
                    None
                };
                nurse_history.push(NurseHistoryHorizon {
                    init_assignments: h.number_of_assignments as u16,
                    init_working_weekends: h.number_of_working_weekends as u16,
                    last_shift,
                    work_streak: ws,
                    off_streak: h.number_of_consecutive_days_off as u16,
                    shift_streak: if ws > 0 {
                        h.number_of_consecutive_assignments as u16
                    } else {
                        0
                    },
                });
            } else {
                nurse_history.push(NurseHistoryHorizon::default());
            }
        }

        let mut min_req = vec![0u16; total_days * num_shifts * num_skills];
        let mut opt_req = vec![0u16; total_days * num_shifts * num_skills];
        let mut pref_penalty = vec![0u16; num_nurses * total_days * num_shifts];

        let nurse_idx_map: HashMap<&str, usize> = scenario
            .nurses
            .iter()
            .enumerate()
            .map(|(i, n)| (n.id.as_str(), i))
            .collect();
        let shift_idx_map: HashMap<&str, usize> = scenario
            .shift_types
            .iter()
            .enumerate()
            .map(|(i, s)| (s.id.as_str(), i))
            .collect();
        let skill_idx_map: HashMap<&str, usize> = scenario
            .skills
            .iter()
            .enumerate()
            .map(|(i, sk)| (sk.as_str(), i))
            .collect();

        for (w_idx, wd) in week_datas.iter().enumerate() {
            for req in &wd.requirements {
                let Some(&s_idx) = shift_idx_map.get(req.shift_type.as_str()) else {
                    continue;
                };
                let Some(&k_idx) = skill_idx_map.get(req.skill.as_str()) else {
                    continue;
                };
                let levels = [
                    &req.monday,
                    &req.tuesday,
                    &req.wednesday,
                    &req.thursday,
                    &req.friday,
                    &req.saturday,
                    &req.sunday,
                ];
                for (dow, lvl) in levels.iter().enumerate() {
                    let d = w_idx * 7 + dow;
                    let idx = (d * num_shifts + s_idx) * num_skills + k_idx;
                    min_req[idx] = lvl.minimum as u16;
                    opt_req[idx] = lvl.optimal as u16;
                }
            }

            for pref in &wd.shift_off_requests {
                let Some(&n_idx) = nurse_idx_map.get(pref.nurse.as_str()) else {
                    continue;
                };
                let Some(dow) = DAYS_OF_WEEK.iter().position(|&day| day == pref.day) else {
                    continue;
                };
                let d = w_idx * 7 + dow;
                let pref_w = weights.preferences.max(0) as u16;
                if pref.shift_type == "Any" || pref.shift_type.is_empty() {
                    for s_idx in 0..num_shifts {
                        let p_idx = (n_idx * total_days + d) * num_shifts + s_idx;
                        pref_penalty[p_idx] = pref_w;
                    }
                } else if let Some(&s_idx) = shift_idx_map.get(pref.shift_type.as_str()) {
                    let p_idx = (n_idx * total_days + d) * num_shifts + s_idx;
                    pref_penalty[p_idx] = pref_w;
                }
            }
        }

        let mut cohort_map: BTreeMap<(usize, u32), Vec<usize>> = BTreeMap::new();
        let mut skill_map: BTreeMap<u32, Vec<usize>> = BTreeMap::new();
        for n in 0..num_nurses {
            cohort_map
                .entry((nurse_contract[n], nurse_skills_mask[n]))
                .or_default()
                .push(n);
            skill_map.entry(nurse_skills_mask[n]).or_default().push(n);
        }

        let cohorts: Vec<Vec<usize>> = cohort_map.into_values().collect();
        let mut nurse_cohort = vec![0usize; num_nurses];
        for (c_idx, members) in cohorts.iter().enumerate() {
            for &n in members {
                nurse_cohort[n] = c_idx;
            }
        }
        let skill_groups: Vec<Vec<usize>> = skill_map.into_values().collect();

        Self {
            num_weeks,
            total_days,
            num_nurses,
            num_shifts,
            num_skills,
            weights: weights.clone(),
            contracts,
            nurse_contract,
            nurse_skills_mask,
            nurse_primary_skill,
            nurse_history,
            shift_min_cons,
            shift_max_cons,
            forbidden_succ,
            min_req,
            opt_req,
            pref_penalty,
            cohorts,
            nurse_cohort,
            skill_groups,
        }
    }
}

/// Evaluates a nurse's complete `total_days` horizon schedule with zero heap allocations.
/// Returns `None` on any `HC3` (forbidden succession) or `HC4` (invalid skill) violation;
/// otherwise returns the exact INRC-II soft penalty across `S1..S7` (excluding coverage `S8`).
#[inline]
pub fn eval_nurse_horizon(
    nurse_idx: usize,
    schedule: &[Option<SlotAssign>],
    prob: &HorizonProblem,
) -> Option<u32> {
    let contract = &prob.contracts[prob.nurse_contract[nurse_idx]];
    let hist = prob.nurse_history[nurse_idx];
    let skill_mask = prob.nurse_skills_mask[nurse_idx];
    let w = &prob.weights;

    let mut prev_shift = hist.last_shift;
    let mut work_streak = hist.work_streak;
    let mut off_streak = hist.off_streak;
    let mut shift_streak = hist.shift_streak;

    let mut penalty: i32 = 0;
    let mut horizon_assignments: u16 = 0;
    let mut worked_weekends: u16 = 0;
    let mut sat_worked = false;

    for d in 0..prob.total_days {
        let dow = d % 7;
        if dow == 0 {
            sat_worked = false;
        }
        match schedule[d] {
            Some(assign) => {
                let s = assign.shift as usize;
                let k = assign.skill as usize;

                if (skill_mask & (1u32 << k)) == 0 {
                    return None;
                }

                horizon_assignments += 1;
                if dow == 5 {
                    sat_worked = true;
                }

                penalty += prob.pref_penalty[prob.pref_idx(nurse_idx, d, s)] as i32;

                if off_streak > 0 {
                    if off_streak < contract.min_off {
                        penalty +=
                            (contract.min_off - off_streak) as i32 * w.consecutive_days_off;
                    }
                    off_streak = 0;
                }

                work_streak += 1;
                if work_streak > contract.max_work {
                    penalty += w.consecutive_working_days;
                }

                match prev_shift {
                    Some(ps) if ps == assign.shift => {
                        shift_streak += 1;
                        if shift_streak > prob.shift_max_cons[s] {
                            penalty += w.consecutive_shift_days;
                        }
                    }
                    Some(ps) => {
                        let ps_idx = ps as usize;
                        if prob.is_forbidden(ps_idx, s) {
                            return None;
                        }
                        if shift_streak < prob.shift_min_cons[ps_idx] {
                            penalty += (prob.shift_min_cons[ps_idx] - shift_streak) as i32
                                * w.consecutive_shift_days;
                        }
                        shift_streak = 1;
                        if 1 > prob.shift_max_cons[s] {
                            penalty += w.consecutive_shift_days;
                        }
                    }
                    None => {
                        shift_streak = 1;
                        if 1 > prob.shift_max_cons[s] {
                            penalty += w.consecutive_shift_days;
                        }
                    }
                }
                prev_shift = Some(assign.shift);
            }
            None => {
                if work_streak > 0 {
                    if work_streak < contract.min_work {
                        penalty +=
                            (contract.min_work - work_streak) as i32 * w.consecutive_working_days;
                    }
                    work_streak = 0;
                }

                if shift_streak > 0 {
                    if let Some(ps) = prev_shift {
                        let ps_idx = ps as usize;
                        if shift_streak < prob.shift_min_cons[ps_idx] {
                            penalty += (prob.shift_min_cons[ps_idx] - shift_streak) as i32
                                * w.consecutive_shift_days;
                        }
                    }
                    shift_streak = 0;
                }

                prev_shift = None;
                off_streak += 1;
                if off_streak > contract.max_off {
                    penalty += w.consecutive_days_off;
                }
            }
        }

        if dow == 6 {
            let sun_worked = schedule[d].is_some();
            if sat_worked || sun_worked {
                worked_weekends += 1;
            }
            if contract.complete_weekends && (sat_worked ^ sun_worked) {
                penalty += w.complete_weekends;
            }
        }
    }

    // S1: Total cumulative assignments across horizon
    let total_assignments = hist.init_assignments + horizon_assignments;
    if total_assignments < contract.min_assignments {
        penalty += (contract.min_assignments - total_assignments) as i32 * w.assignments;
    } else if total_assignments > contract.max_assignments {
        let prev_ex = hist.init_assignments.saturating_sub(contract.max_assignments);
        let new_ex = total_assignments - contract.max_assignments;
        penalty += new_ex.saturating_sub(prev_ex) as i32 * w.assignments;
    }

    // S7: Cumulative working weekends
    let total_weekends = hist.init_working_weekends + worked_weekends;
    if total_weekends > contract.max_working_weekends {
        let prev_ex = hist
            .init_working_weekends
            .saturating_sub(contract.max_working_weekends);
        let new_ex = total_weekends - contract.max_working_weekends;
        penalty += new_ex.saturating_sub(prev_ex) as i32 * w.max_working_weekends;
    }

    Some(penalty.max(0) as u32)
}

#[derive(Clone, Debug)]
pub struct HorizonState {
    pub total_days: usize,
    pub schedules: Vec<Option<SlotAssign>>, // [n * total_days + d]
    pub coverage: Vec<u16>,                 // [d * num_shifts * num_skills + s * num_skills + k]
    pub nurse_penalties: Vec<u32>,
    pub total_nurse_penalty: u32,
    pub total_opt_cov_penalty: u32,
}

impl HorizonState {
    #[inline(always)]
    pub fn get(&self, n: usize, d: usize) -> Option<SlotAssign> {
        self.schedules[n * self.total_days + d]
    }

    #[inline(always)]
    pub fn nurse_row(&self, n: usize) -> &[Option<SlotAssign>] {
        let s = n * self.total_days;
        &self.schedules[s..s + self.total_days]
    }

    #[inline(always)]
    pub fn nurse_row_mut(&mut self, n: usize) -> &mut [Option<SlotAssign>] {
        let s = n * self.total_days;
        &mut self.schedules[s..s + self.total_days]
    }

    #[inline(always)]
    pub fn total_cost(&self) -> u32 {
        self.total_nurse_penalty + self.total_opt_cov_penalty
    }

    /// Initializes `HorizonState` from certified Stage-1 weekly genomes using `BipartiteMatchingSolver`
    /// (matching `exporter::export_inrc_solution` so Stage 2 begins at exact `Validator.jar` parity).
    pub fn from_assignments(
        prob: &HorizonProblem,
        assignments: &[Vec<Option<(u8, u8)>>],
    ) -> Result<Self, String> {
        if assignments.len() != prob.num_nurses {
            return Err(format!(
                "Expected {} nurse rows, got {}",
                prob.num_nurses,
                assignments.len()
            ));
        }
        let mut schedules = vec![None; prob.num_nurses * prob.total_days];
        for (n, row) in assignments.iter().enumerate() {
            if row.len() != prob.total_days {
                return Err(format!(
                    "Nurse {} expected {} days, got {}",
                    n,
                    prob.total_days,
                    row.len()
                ));
            }
            for (d, cell) in row.iter().enumerate() {
                if let Some((shift, skill)) = *cell {
                    schedules[n * prob.total_days + d] = Some(SlotAssign { shift, skill });
                }
            }
        }
        let mut st = Self {
            schedules,
            total_days: prob.total_days,
            coverage: vec![0u16; prob.total_days * prob.num_shifts * prob.num_skills],
            nurse_penalties: vec![0u32; prob.num_nurses],
            total_nurse_penalty: 0,
            total_opt_cov_penalty: 0,
        };
        st.recompute_totals(prob)?;
        Ok(st)
    }

    pub fn from_stage1_genomes(
        scenario: &InrcScenario,
        week_genomes: &[InrcGenome],
        prob: &HorizonProblem,
    ) -> Result<Self, String> {
        if week_genomes.len() != prob.num_weeks {
            return Err(format!(
                "Expected {} Stage-1 genomes, got {}",
                prob.num_weeks,
                week_genomes.len()
            ));
        }

        let mut schedules = vec![None; prob.num_nurses * prob.total_days];
        let mut coverage = vec![0u16; prob.total_days * prob.num_shifts * prob.num_skills];
        let skill_idx_map: HashMap<&str, usize> = scenario
            .skills
            .iter()
            .enumerate()
            .map(|(i, s)| (s.as_str(), i))
            .collect();

        for (w_idx, genome) in week_genomes.iter().enumerate() {
            for dow in 0..7 {
                let d = w_idx * 7 + dow;
                for s in 0..prob.num_shifts {
                    let mut min_demands = Vec::new();
                    let mut opt_demands = Vec::new();
                    for k in 0..prob.num_skills {
                        let r_idx = prob.req_idx(d, s, k);
                        let mn = prob.min_req[r_idx] as usize;
                        let opt = prob.opt_req[r_idx] as usize;
                        if mn > 0 {
                            min_demands.push((scenario.skills[k].clone(), mn));
                        }
                        if opt > mn {
                            opt_demands.push((scenario.skills[k].clone(), opt - mn));
                        }
                    }

                    let mut working = Vec::new();
                    for n in 0..prob.num_nurses {
                        let bit_idx = (n * 7 + dow) * prob.num_shifts + s;
                        if bit_idx < genome.bits.len() && genome.bits[bit_idx] {
                            working.push(n);
                        }
                    }
                    if working.is_empty() {
                        continue;
                    }

                    let workers: Vec<(usize, Vec<String>)> = working
                        .iter()
                        .map(|&n| (n, scenario.nurses[n].skills.clone()))
                        .collect();

                    let (nurse_skill_names, _, _) =
                        crate::inrc::exporter::assign_min_then_opt_skills(
                            &workers,
                            &min_demands,
                            &opt_demands,
                        );
                    let mut nurse_skill: HashMap<usize, usize> = HashMap::new();
                    for (n, sk_name) in nurse_skill_names {
                        if let Some(&k) = skill_idx_map.get(sk_name.as_str()) {
                            nurse_skill.insert(n, k);
                        }
                    }

                    for n in working {
                        let k = nurse_skill
                            .get(&n)
                            .copied()
                            .unwrap_or(prob.nurse_primary_skill[n] as usize);
                        let row_idx = n * prob.total_days + d;
                        if schedules[row_idx].is_some() {
                            return Err(format!("HC4 double booking in seed: nurse {} day {}", n, d));
                        }
                        schedules[row_idx] = Some(SlotAssign {
                            shift: s as u8,
                            skill: k as u8,
                        });
                        let c_idx = prob.req_idx(d, s, k);
                        coverage[c_idx] += 1;
                    }
                }
            }
        }

        let mut nurse_penalties = vec![0u32; prob.num_nurses];
        let mut total_nurse_penalty = 0u32;
        for n in 0..prob.num_nurses {
            let start = n * prob.total_days;
            let p = eval_nurse_horizon(n, &schedules[start..start + prob.total_days], prob)
                .ok_or_else(|| format!("Stage-1 seed violated HC3/HC4 on nurse {}", n))?;
            nurse_penalties[n] = p;
            total_nurse_penalty += p;
        }

        let mut total_opt_cov_penalty = 0u32;
        let opt_w = prob.weights.optimal_coverage as u32;
        for idx in 0..coverage.len() {
            if coverage[idx] < prob.min_req[idx] {
                return Err(format!("Stage-1 seed violated HC2 min_req at flat idx {}", idx));
            }
            if coverage[idx] < prob.opt_req[idx] {
                total_opt_cov_penalty += (prob.opt_req[idx] - coverage[idx]) as u32 * opt_w;
            }
        }

        Ok(Self {
            total_days: prob.total_days,
            schedules,
            coverage,
            nurse_penalties,
            total_nurse_penalty,
            total_opt_cov_penalty,
        })
    }

    /// Recomputes `nurse_penalties`, `total_nurse_penalty`, and `total_opt_cov_penalty` from scratch.
    pub fn recompute_totals(&mut self, prob: &HorizonProblem) -> Result<(), String> {
        let mut coverage = vec![0u16; prob.total_days * prob.num_shifts * prob.num_skills];
        for n in 0..prob.num_nurses {
            for d in 0..prob.total_days {
                if let Some(a) = self.get(n, d) {
                    let idx = prob.req_idx(d, a.shift as usize, a.skill as usize);
                    coverage[idx] += 1;
                }
            }
        }
        let mut total_opt_cov = 0u32;
        let opt_w = prob.weights.optimal_coverage as u32;
        for idx in 0..coverage.len() {
            if coverage[idx] < prob.min_req[idx] {
                return Err(format!("HC2 violation at idx {}: {} < {}", idx, coverage[idx], prob.min_req[idx]));
            }
            if coverage[idx] < prob.opt_req[idx] {
                total_opt_cov += (prob.opt_req[idx] - coverage[idx]) as u32 * opt_w;
            }
        }
        let mut nurse_penalties = vec![0u32; prob.num_nurses];
        let mut total_nurse_penalty = 0u32;
        for n in 0..prob.num_nurses {
            let p = eval_nurse_horizon(n, self.nurse_row(n), prob)
                .ok_or_else(|| format!("HC3/HC4 violation on nurse {}", n))?;
            nurse_penalties[n] = p;
            total_nurse_penalty += p;
        }
        self.coverage = coverage;
        self.nurse_penalties = nurse_penalties;
        self.total_nurse_penalty = total_nurse_penalty;
        self.total_opt_cov_penalty = total_opt_cov;
        Ok(())
    }

    /// Writes the optimized multi-week schedule back into per-week `InrcGenome`s.
    pub fn to_weekly_genomes(&self, prob: &HorizonProblem) -> Vec<InrcGenome> {
        let mut genomes = Vec::with_capacity(prob.num_weeks);
        for w_idx in 0..prob.num_weeks {
            let mut bits = vec![false; prob.num_nurses * 7 * prob.num_shifts];
            for n in 0..prob.num_nurses {
                for dow in 0..7 {
                    let d = w_idx * 7 + dow;
                    if let Some(assign) = self.get(n, d) {
                        let bit_idx = (n * 7 + dow) * prob.num_shifts + assign.shift as usize;
                        bits[bit_idx] = true;
                    }
                }
            }
            genomes.push(InrcGenome { bits });
        }
        genomes
    }

    /// Recomputes `S8` optimal coverage penalty cleanly for slot `(d, s, k)`.
    #[inline]
    pub fn opt_cov_slot(&self, prob: &HorizonProblem, d: usize, s: usize, k: usize) -> i32 {
        let idx = prob.req_idx(d, s, k);
        if self.coverage[idx] < prob.opt_req[idx] {
            (prob.opt_req[idx] - self.coverage[idx]) as i32 * prob.weights.optimal_coverage
        } else {
            0
        }
    }

    /// Diagnoses `S1` (`min_assignments` / `max_assignments`) split by `S1_under` vs `S1_over`,
    /// per-contract breakdown, and surplus shifts where `coverage > opt_req`.
    pub fn diagnose_s1(&self, prob: &HorizonProblem) -> String {
        let w_assign = prob.weights.assignments as u32;
        let num_c = prob.contracts.len();
        let mut under_by_c = vec![0u32; num_c];
        let mut over_by_c = vec![0u32; num_c];
        let mut slack_by_c = vec![0u32; num_c];
        let mut nurses_over_by_c = vec![0usize; num_c];
        let mut nurses_under_by_c = vec![0usize; num_c];
        let mut nurses_slack_by_c = vec![0usize; num_c];
        let mut total_under_shifts = 0u32;
        let mut total_over_shifts = 0u32;
        let mut total_unused_slack = 0u32;
        let mut over_nurse_on_surplus_slot = 0u32;
        let mut under_nurse_count = 0usize;
        let mut over_nurse_count = 0usize;

        for n in 0..prob.num_nurses {
            let c_idx = prob.nurse_contract[n];
            let c = &prob.contracts[c_idx];
            let init_a = prob.nurse_history[n].init_assignments;
            let mut worked = init_a;
            for d in 0..prob.total_days {
                if self.get(n, d).is_some() {
                    worked += 1;
                }
            }
            if worked < c.max_assignments {
                let sl = (c.max_assignments - worked) as u32;
                total_unused_slack += sl;
                slack_by_c[c_idx] += sl;
                nurses_slack_by_c[c_idx] += 1;
            }
            if worked < c.min_assignments {
                let diff = (c.min_assignments - worked) as u32;
                total_under_shifts += diff;
                under_by_c[c_idx] += diff;
                nurses_under_by_c[c_idx] += 1;
                under_nurse_count += 1;
            } else if worked > c.max_assignments {
                let prev_ex = init_a.saturating_sub(c.max_assignments);
                let new_ex = worked - c.max_assignments;
                let diff = new_ex.saturating_sub(prev_ex) as u32;
                if diff > 0 {
                    total_over_shifts += diff;
                    over_by_c[c_idx] += diff;
                    nurses_over_by_c[c_idx] += 1;
                    over_nurse_count += 1;
                    for d in 0..prob.total_days {
                        if let Some(a) = self.get(n, d) {
                            let idx = prob.req_idx(d, a.shift as usize, a.skill as usize);
                            if self.coverage[idx] > prob.opt_req[idx] {
                                over_nurse_on_surplus_slot += 1;
                            }
                        }
                    }
                }
            }
        }

        let mut total_surplus_slots = 0u32;
        let mut total_deficit_slots = 0u32;
        for idx in 0..self.coverage.len() {
            if self.coverage[idx] > prob.opt_req[idx] {
                total_surplus_slots += (self.coverage[idx] - prob.opt_req[idx]) as u32;
            } else if self.coverage[idx] < prob.opt_req[idx] {
                total_deficit_slots += (prob.opt_req[idx] - self.coverage[idx]) as u32;
            }
        }

        let mut c_parts = Vec::new();
        for c_idx in 0..num_c {
            let c = &prob.contracts[c_idx];
            c_parts.push(format!(
                "C{}(min={},max={}): under={}({}n)/over={}({}n)/slack={}({}n)",
                c_idx,
                c.min_assignments,
                c.max_assignments,
                under_by_c[c_idx],
                nurses_under_by_c[c_idx],
                over_by_c[c_idx],
                nurses_over_by_c[c_idx],
                slack_by_c[c_idx],
                nurses_slack_by_c[c_idx]
            ));
        }

        format!(
            "S1_total={} (under={} shifts [{}n, {} pts], over={} shifts [{}n, {} pts], unused_slack={} shifts) | cov_vs_opt: surplus_shifts={}, deficit_shifts={} | over_nurse_working_surplus_slot={} | [{}]",
            (total_under_shifts + total_over_shifts) * w_assign,
            total_under_shifts,
            under_nurse_count,
            total_under_shifts * w_assign,
            total_over_shifts,
            over_nurse_count,
            total_over_shifts * w_assign,
            total_unused_slack,
            total_surplus_slots,
            total_deficit_slots,
            over_nurse_on_surplus_slot,
            c_parts.join("; ")
        )
    }

    /// Relabels skills among workers on `(d, s)` when greedy dual-skill relief fixes a deficit
    /// (`HC2` min_req or `S8` opt_req) without changing any nurse's shift schedule.
    /// Returns exact `opt_cov` delta (`new_opt - old_opt <= 0`).
    pub fn rebalance_day_shift_skills(
        &mut self,
        prob: &HorizonProblem,
        d: usize,
        s: usize,
    ) -> i32 {
        self.rebalance_day_shift_skills_inner(prob, d, s, None)
    }

    fn rebalance_day_shift_skills_tracked(
        &mut self,
        prob: &HorizonProblem,
        d: usize,
        s: usize,
        undo: &mut Vec<(usize, u8)>,
    ) -> i32 {
        self.rebalance_day_shift_skills_inner(prob, d, s, Some(undo))
    }

    fn rebalance_day_shift_skills_inner(
        &mut self,
        prob: &HorizonProblem,
        d: usize,
        s: usize,
        mut undo: Option<&mut Vec<(usize, u8)>>,
    ) -> i32 {
        let mut delta = 0i32;
        let base = (d * prob.num_shifts + s) * prob.num_skills;
        let opt_w = prob.weights.optimal_coverage;

        // First move surplus/redundant multi-skill labels onto unmet min_req, then unmet opt_req
        for pass_min in [true, false] {
            for k_need in 0..prob.num_skills {
                let need_idx = base + k_need;
                let target = if pass_min {
                    prob.min_req[need_idx]
                } else {
                    prob.opt_req[need_idx]
                };
                while self.coverage[need_idx] < target {
                    let mut moved = false;
                    for n in 0..prob.num_nurses {
                        let row_idx = n * self.total_days + d;
                        let Some(mut assign) = self.schedules[row_idx] else {
                            continue;
                        };
                        if assign.shift as usize != s || assign.skill as usize == k_need {
                            continue;
                        }
                        if (prob.nurse_skills_mask[n] & (1u32 << k_need)) == 0 {
                            continue;
                        }
                        let k_from = assign.skill as usize;
                        let from_idx = base + k_from;
                        let from_floor = if pass_min {
                            prob.min_req[from_idx]
                        } else {
                            prob.opt_req[from_idx]
                        };
                        // Can move directly if k_from stays above floor
                        if self.coverage[from_idx] > from_floor {
                            let before = self.opt_cov_slot(prob, d, s, k_from)
                                + self.opt_cov_slot(prob, d, s, k_need);
                            if let Some(log) = undo.as_deref_mut() {
                                log.push((row_idx, k_from as u8));
                            }
                            self.coverage[from_idx] -= 1;
                            self.coverage[need_idx] += 1;
                            assign.skill = k_need as u8;
                            self.schedules[row_idx] = Some(assign);
                            let after = self.opt_cov_slot(prob, d, s, k_from)
                                + self.opt_cov_slot(prob, d, s, k_need);
                            delta += after - before;
                            moved = true;
                            break;
                        }
                    }
                    if !moved {
                        break;
                    }
                }
            }
        }
        let _ = opt_w;
        if delta != 0 {
            self.total_opt_cov_penalty =
                (self.total_opt_cov_penalty as i64 + delta as i64) as u32;
        }
        delta
    }

    /// Evaluates a single-slot change for nurse `n` on day `d` in `O(total_days)`.
    /// Returns `Some((total_delta, new_nurse_p, cov_delta))` if `HC2`, `HC3`, `HC4` all hold.
    #[inline]
    pub fn try_single_slot_delta(
        &mut self,
        n: usize,
        d: usize,
        new_assign: Option<SlotAssign>,
        prob: &HorizonProblem,
    ) -> Option<(i64, u32, i32)> {
        let row_idx = n * self.total_days + d;
        let old_assign = self.schedules[row_idx];
        if old_assign == new_assign {
            return None;
        }

        let mut cov_delta: i32 = 0;
        let opt_w = prob.weights.optimal_coverage;

        if let Some(old) = old_assign {
            let s = old.shift as usize;
            let k = old.skill as usize;
            let idx = prob.req_idx(d, s, k);
            let cur = self.coverage[idx];
            if cur <= prob.min_req[idx] {
                return None;
            }
            if cur <= prob.opt_req[idx] {
                cov_delta += opt_w;
            }
        }

        if let Some(new_a) = new_assign {
            let s = new_a.shift as usize;
            let k = new_a.skill as usize;
            if (prob.nurse_skills_mask[n] & (1u32 << k)) == 0 {
                return None;
            }
            let idx = prob.req_idx(d, s, k);
            let cur = self.coverage[idx];
            let effective_cur = match old_assign {
                Some(old) if old.shift == new_a.shift && old.skill == new_a.skill => cur - 1,
                _ => cur,
            };
            if effective_cur < prob.opt_req[idx] {
                cov_delta -= opt_w;
            }
        }

        self.schedules[row_idx] = new_assign;
        let row_start = n * self.total_days;
        let new_nurse_p =
            eval_nurse_horizon(n, &self.schedules[row_start..row_start + self.total_days], prob);
        self.schedules[row_idx] = old_assign;

        let new_p = new_nurse_p?;
        let nurse_delta = new_p as i64 - self.nurse_penalties[n] as i64;
        Some((nurse_delta + cov_delta as i64, new_p, cov_delta))
    }

    #[inline]
    pub fn apply_single_slot(
        &mut self,
        n: usize,
        d: usize,
        new_assign: Option<SlotAssign>,
        new_p: u32,
        cov_delta: i32,
        prob: &HorizonProblem,
    ) {
        let row_idx = n * self.total_days + d;
        let old_assign = self.schedules[row_idx];
        if let Some(old) = old_assign {
            let idx = prob.req_idx(d, old.shift as usize, old.skill as usize);
            self.coverage[idx] -= 1;
        }
        if let Some(new_a) = new_assign {
            let idx = prob.req_idx(d, new_a.shift as usize, new_a.skill as usize);
            self.coverage[idx] += 1;
        }
        self.schedules[row_idx] = new_assign;

        let old_p = self.nurse_penalties[n];
        self.nurse_penalties[n] = new_p;
        self.total_nurse_penalty =
            (self.total_nurse_penalty as i64 + (new_p as i64 - old_p as i64)) as u32;
        self.total_opt_cov_penalty = (self.total_opt_cov_penalty as i64 + cov_delta as i64) as u32;

        if let Some(old) = old_assign {
            self.rebalance_day_shift_skills(prob, d, old.shift as usize);
        }
        if let Some(new_a) = new_assign {
            self.rebalance_day_shift_skills(prob, d, new_a.shift as usize);
        }
    }
}

#[inline]
fn sa_accept(delta: i64, temp: f64, rng: &mut StdRng) -> bool {
    if delta <= 0 {
        true
    } else if temp <= 1e-6 {
        false
    } else {
        rng.gen::<f64>() < (-(delta as f64) / temp).exp()
    }
}

/// Deterministic ALNS weight tracker for the 8 Stage-2 whole-horizon operators.
struct HorizonAlns {
    weights: [u32; 9],
    scores: [u32; 9],
    attempts: [u32; 9],
    window_iters: usize,
}

impl HorizonAlns {
    fn new() -> Self {
        Self {
            weights: [1500, 1300, 1300, 1700, 1600, 1800, 1800, 800, 1800],
            scores: [0; 9],
            attempts: [0; 9],
            window_iters: 0,
        }
    }

    fn select(&mut self, rng: &mut StdRng) -> usize {
        let total: u32 = self.weights.iter().sum();
        let mut pick = if total > 0 { rng.gen_range(0..total) } else { 0 };
        let mut chosen = 0;
        for (i, &w) in self.weights.iter().enumerate() {
            if pick < w {
                chosen = i;
                break;
            }
            pick -= w;
        }
        self.attempts[chosen] += 1;
        self.window_iters += 1;
        chosen
    }

    fn record(&mut self, op: usize, accepted: bool, delta: i64, is_new_best: bool) {
        let reward = if is_new_best {
            5.0
        } else if accepted && delta < 0 {
            2.0
        } else if accepted {
            0.5
        } else {
            0.0
        };
        self.scores[op] += (reward * 1000.0) as u32;

        if self.window_iters >= ALNS_WINDOW_SIZE {
            self.window_iters = 0;
            let num_ops = self.weights.len();
            let mut avgs = [0.0f64; 9];
            let mut sum_avg = 0.0f64;
            for i in 0..num_ops {
                let att = self.attempts[i].max(1) as f64;
                avgs[i] = self.scores[i] as f64 / att;
                sum_avg += avgs[i];
                self.scores[i] = 0;
                self.attempts[i] = 0;
            }
            if sum_avg > 1e-6 {
                let total_w: f64 = self.weights.iter().sum::<u32>().max(10_000) as f64;
                let floor = (total_w * 0.025).round() as u32;
                let floor = floor.max(250);
                for i in 0..num_ops {
                    let target_w = total_w * (avgs[i] / sum_avg);
                    let smoothed = ((1.0 - ALNS_REACTION_FACTOR) * self.weights[i] as f64
                        + ALNS_REACTION_FACTOR * target_w)
                        .round() as u32;
                    self.weights[i] = smoothed.max(floor);
                }
                // Prevent expensive whole-horizon RCSP (op 7) from starving fast O(1) ops
                let rcsp_cap = ((self.weights.iter().sum::<u32>() as f64) * 0.22).round() as u32;
                if self.weights[7] > rcsp_cap {
                    self.weights[7] = rcsp_cap.max(floor);
                }
            }
        }
    }
}

/// Evaluates and optionally commits an in-place swap of arbitrary day sets between two cohort nurses `u` and `v`.
/// Assumes `(u, v)` share identical skills (`HC4`/`coverage` strictly invariant when swaps preserve `(shift, skill)`).
fn try_swap_day_indices(
    state: &mut HorizonState,
    prob: &HorizonProblem,
    u: usize,
    v: usize,
    days_to_swap: &[usize],
    temp: f64,
    rng: &mut StdRng,
) -> (bool, i64) {
    let td = state.total_days;
    let mut any_diff = false;
    for &d in days_to_swap {
        if state.schedules[u * td + d] != state.schedules[v * td + d] {
            any_diff = true;
            break;
        }
    }
    if !any_diff {
        return (false, 0);
    }

    for &d in days_to_swap {
        state.schedules.swap(u * td + d, v * td + d);
    }

    let res = match (
        eval_nurse_horizon(u, state.nurse_row(u), prob),
        eval_nurse_horizon(v, state.nurse_row(v), prob),
    ) {
        (Some(pu), Some(pv)) => Some((pu, pv)),
        _ => None,
    };

    if let Some((new_pu, new_pv)) = res {
        let old_sum = state.nurse_penalties[u] as i64 + state.nurse_penalties[v] as i64;
        let delta = (new_pu as i64 + new_pv as i64) - old_sum;
        if sa_accept(delta, temp, rng) {
            state.nurse_penalties[u] = new_pu;
            state.nurse_penalties[v] = new_pv;
            state.total_nurse_penalty = (state.total_nurse_penalty as i64 + delta) as u32;
            return (true, delta);
        }
    }

    for &d in days_to_swap {
        state.schedules.swap(u * td + d, v * td + d);
    }
    (false, 0)
}

#[inline]
fn nurse_assignment_slack(state: &HorizonState, prob: &HorizonProblem, n: usize) -> i32 {
    let worked = state.nurse_row(n).iter().filter(|a| a.is_some()).count() as i32;
    let tot = prob.nurse_history[n].init_assignments as i32 + worked;
    prob.contracts[prob.nurse_contract[n]].max_assignments as i32 - tot
}

/// Swaps `days_to_swap` between any skill-compatible pair `(u, v)` (verifying both nurses hold the
/// required skills on every assigned slot so `HC4`/`coverage`/`S8` remain strictly invariant).
fn try_swap_day_indices_checked(
    state: &mut HorizonState,
    prob: &HorizonProblem,
    u: usize,
    v: usize,
    days_to_swap: &[usize],
    temp: f64,
    rng: &mut StdRng,
) -> (bool, i64) {
    let mu = prob.nurse_skills_mask[u];
    let mv = prob.nurse_skills_mask[v];
    for &d in days_to_swap {
        if let Some(a) = state.get(u, d) {
            if (mv & (1u32 << a.skill)) == 0 {
                return (false, 0);
            }
        }
        if let Some(b) = state.get(v, d) {
            if (mu & (1u32 << b.skill)) == 0 {
                return (false, 0);
            }
        }
    }
    try_swap_day_indices(state, prob, u, v, days_to_swap, temp, rng)
}

/// Op 0: Cross-week 7-day block or sliding 3..5-day window swap between compatible peers `u != v`.
/// Covers cohorts, same-skill groups, AND cross-skill overlapping peers across contracts.
fn op_cohort_week_swap(
    state: &mut HorizonState,
    prob: &HorizonProblem,
    temp: f64,
    rng: &mut StdRng,
) -> (bool, i64) {
    let use_window = rng.gen_bool(0.5);
    let len = if use_window && prob.total_days >= 5 {
        rng.gen_range(3..=5).min(prob.total_days)
    } else {
        7.min(prob.total_days)
    };
    let start = if len < 7 {
        rng.gen_range(0..=(prob.total_days - len))
    } else {
        rng.gen_range(0..prob.num_weeks) * 7
    };
    let mut days = [0usize; 7];
    for k in 0..len {
        days[k] = start + k;
    }

    // 35% cross-skill-group swap between any overlapping-skill nurses `(u, v)`
    if prob.num_nurses >= 2 && rng.gen_bool(0.35) {
        let mut u = rng.gen_range(0..prob.num_nurses);
        for _ in 0..2 {
            let cand = rng.gen_range(0..prob.num_nurses);
            if state.nurse_penalties[cand] > state.nurse_penalties[u] {
                u = cand;
            }
        }
        let mu = prob.nurse_skills_mask[u];
        for _ in 0..10 {
            let v = rng.gen_range(0..prob.num_nurses);
            if v != u && (prob.nurse_skills_mask[v] & mu) != 0 {
                let res = try_swap_day_indices_checked(state, prob, u, v, &days[..len], temp, rng);
                if res.0 {
                    return res;
                }
            }
        }
        return (false, 0);
    }

    let pool = if (use_window || rng.gen_bool(0.5)) && !prob.skill_groups.is_empty() {
        &prob.skill_groups
    } else {
        &prob.cohorts
    };
    if pool.is_empty() {
        return (false, 0);
    }
    let c_idx = rng.gen_range(0..pool.len());
    let group = &pool[c_idx];
    if group.len() < 2 {
        return (false, 0);
    }
    let mut i = rng.gen_range(0..group.len());
    if group.len() >= 4 {
        let alt = rng.gen_range(0..group.len());
        if state.nurse_penalties[group[alt]] > state.nurse_penalties[group[i]] {
            i = alt;
        }
    }
    let mut j = rng.gen_range(0..(group.len() - 1));
    if j >= i {
        j += 1;
    }
    try_swap_day_indices(state, prob, group[i], group[j], &days[..len], temp, rng)
}

/// Returns remaining working-weekend slack `(max_working_weekends - worked_weekends)` for nurse `n`.
#[inline]
fn nurse_weekend_slack(state: &HorizonState, prob: &HorizonProblem, n: usize) -> i32 {
    let max_w = prob.contracts[prob.nurse_contract[n]].max_working_weekends as i32;
    let worked = prob.nurse_history[n].init_working_weekends as i32
        + (0..prob.num_weeks)
            .filter(|&w| state.get(n, 7 * w + 5).is_some() || state.get(n, 7 * w + 6).is_some())
            .count() as i32;
    max_w - worked
}

/// Op 1: Cross-Week Weekend Pair Transfer / Multi-Day Weekend Swap (`S7` / `S5` / `S2` relief).
/// Supports any skill-compatible idle nurse across contracts and 2..=4 day Fri-Sun / Sat-Mon blocks.
fn op_cross_week_weekend_transfer(
    state: &mut HorizonState,
    prob: &HorizonProblem,
    temp: f64,
    rng: &mut StdRng,
) -> (bool, i64) {
    let mut overloaded = Vec::new();
    for n in 0..prob.num_nurses {
        if nurse_weekend_slack(state, prob, n) < 0 {
            overloaded.push(n);
        }
    }

    let u = if !overloaded.is_empty() && rng.gen_bool(0.85) {
        overloaded[rng.gen_range(0..overloaded.len())]
    } else {
        rng.gen_range(0..prob.num_nurses)
    };

    let active_wends: Vec<usize> = (0..prob.num_weeks)
        .filter(|&w| state.get(u, 7 * w + 5).is_some() || state.get(u, 7 * w + 6).is_some())
        .collect();
    if active_wends.is_empty() {
        return (false, 0);
    }
    let w = active_wends[rng.gen_range(0..active_wends.len())];
    let sat = 7 * w + 5;
    let sun = 7 * w + 6;

    // Any nurse `v != u` who is idle on [sat, sun] and skill-compatible with `u`'s active weekend shifts
    let idle_peers: Vec<usize> = (0..prob.num_nurses)
        .filter(|&v| {
            if v == u || state.get(v, sat).is_some() || state.get(v, sun).is_some() {
                return false;
            }
            let mv = prob.nurse_skills_mask[v];
            let sat_ok = state
                .get(u, sat)
                .map_or(true, |a| (mv & (1u32 << a.skill)) != 0);
            let sun_ok = state
                .get(u, sun)
                .map_or(true, |a| (mv & (1u32 << a.skill)) != 0);
            sat_ok && sun_ok
        })
        .collect();
    if idle_peers.is_empty() {
        return (false, 0);
    }
    let mut v = idle_peers[rng.gen_range(0..idle_peers.len())];
    for _ in 0..4 {
        let cand = idle_peers[rng.gen_range(0..idle_peers.len())];
        let sw_c = nurse_weekend_slack(state, prob, cand);
        let sw_v = nurse_weekend_slack(state, prob, v);
        if sw_c > sw_v
            || (sw_c == sw_v
                && nurse_assignment_slack(state, prob, cand)
                    > nurse_assignment_slack(state, prob, v))
        {
            v = cand;
        }
    }

    let mv = prob.nurse_skills_mask[v];
    // Try [Sat, Sun, Mon] (or [Sat, Sun, Mon, Tue]) when `u` continues working into Monday
    if sun + 1 < state.total_days
        && rng.gen_bool(0.35)
        && state.get(v, sun + 1).is_none()
        && state
            .get(u, sun + 1)
            .map_or(false, |a| (mv & (1u32 << a.skill)) != 0)
    {
        if sun + 2 < state.total_days
            && state.get(v, sun + 2).is_none()
            && state
                .get(u, sun + 2)
                .map_or(false, |a| (mv & (1u32 << a.skill)) != 0)
            && rng.gen_bool(0.5)
        {
            return try_swap_day_indices(
                state,
                prob,
                u,
                v,
                &[sat, sun, sun + 1, sun + 2],
                temp,
                rng,
            );
        }
        return try_swap_day_indices(state, prob, u, v, &[sat, sun, sun + 1], temp, rng);
    }

    // Try [Fri, Sat, Sun] if `u` worked Friday and `v` is compatible & idle on Friday
    if w * 7 + 4 < state.total_days
        && rng.gen_bool(0.35)
        && state.get(v, w * 7 + 4).is_none()
        && state
            .get(u, w * 7 + 4)
            .map_or(false, |a| (mv & (1u32 << a.skill)) != 0)
    {
        return try_swap_day_indices(state, prob, u, v, &[7 * w + 4, sat, sun], temp, rng);
    }

    try_swap_day_indices(state, prob, u, v, &[sat, sun], temp, rng)
}

/// Op 2: Horizon Surplus-to-Deficit Reallocation.
/// Handles: (1) moving a worker directly from a surplus slot (Weeks 0..W-1) onto a deficit slot,
/// (2) trimming a surplus slot cleanly, or (3) filling an optimal deficit on an adjoining nurse.
fn op_surplus_to_deficit_reallocation(
    state: &mut HorizonState,
    prob: &HorizonProblem,
    temp: f64,
    rng: &mut StdRng,
) -> (bool, i64) {
    let mut surplus_slots = Vec::new();
    let mut deficit_slots = Vec::new();

    for d in 0..prob.total_days {
        for s in 0..prob.num_shifts {
            for k in 0..prob.num_skills {
                let idx = prob.req_idx(d, s, k);
                let cov = state.coverage[idx];
                let opt = prob.opt_req[idx];
                if cov > opt && cov > prob.min_req[idx] {
                    surplus_slots.push((d, s as u8, k as u8));
                } else if cov < opt {
                    deficit_slots.push((d, s as u8, k as u8));
                }
            }
        }
    }

    // Mode A: Direct 1-for-1 surplus->deficit shift move for a single nurse (preserves S1 total_assignments!)
    if !surplus_slots.is_empty() && !deficit_slots.is_empty() && rng.gen_bool(0.45) {
        let (d_sur, s_sur, k_sur) = surplus_slots[rng.gen_range(0..surplus_slots.len())];
        let (d_def, s_def, k_def) = deficit_slots[rng.gen_range(0..deficit_slots.len())];
        if d_sur != d_def {
            let sur_assign = SlotAssign {
                shift: s_sur,
                skill: k_sur,
            };
            let def_assign = SlotAssign {
                shift: s_def,
                skill: k_def,
            };
            let candidates: Vec<usize> = (0..prob.num_nurses)
                .filter(|&n| {
                    state.get(n, d_sur) == Some(sur_assign)
                        && state.get(n, d_def).is_none()
                        && (prob.nurse_skills_mask[n] & (1u32 << k_def)) != 0
                })
                .collect();
            if !candidates.is_empty() {
                let n = candidates[rng.gen_range(0..candidates.len())];
                let td = state.total_days;
                let row_sur = n * td + d_sur;
                let row_def = n * td + d_def;
                state.schedules[row_sur] = None;
                state.schedules[row_def] = Some(def_assign);
                if let Some(new_p) = eval_nurse_horizon(n, state.nurse_row(n), prob) {
                    let nurse_delta = new_p as i64 - state.nurse_penalties[n] as i64;
                    let idx_sur = prob.req_idx(d_sur, s_sur as usize, k_sur as usize);
                    let idx_def = prob.req_idx(d_def, s_def as usize, k_def as usize);
                    let cov_delta = if state.coverage[idx_def] < prob.opt_req[idx_def] {
                        -prob.weights.optimal_coverage
                    } else {
                        0
                    };
                    let total_delta = nurse_delta + cov_delta as i64;
                    if sa_accept(total_delta, temp, rng) {
                        state.coverage[idx_sur] -= 1;
                        state.coverage[idx_def] += 1;
                        state.nurse_penalties[n] = new_p;
                        state.total_nurse_penalty =
                            (state.total_nurse_penalty as i64 + nurse_delta) as u32;
                        state.total_opt_cov_penalty =
                            (state.total_opt_cov_penalty as i64 + cov_delta as i64) as u32;
                        state.rebalance_day_shift_skills(prob, d_sur, s_sur as usize);
                        state.rebalance_day_shift_skills(prob, d_def, s_def as usize);
                        return (true, total_delta);
                    }
                }
                state.schedules[row_sur] = Some(sur_assign);
                state.schedules[row_def] = None;
            }
        }
    }

    // Mode B: Trim a surplus slot and/or fill a deficit slot
    let mut accepted_any = false;
    let mut net_delta: i64 = 0;

    if !surplus_slots.is_empty() && (deficit_slots.is_empty() || rng.gen_bool(0.5)) {
        let (d_sur, s_sur, k_sur) = surplus_slots[rng.gen_range(0..surplus_slots.len())];
        let target_a = Some(SlotAssign {
            shift: s_sur,
            skill: k_sur,
        });
        let workers: Vec<usize> = (0..prob.num_nurses)
            .filter(|&n| state.get(n, d_sur) == target_a)
            .collect();
        if !workers.is_empty() {
            let n = workers[rng.gen_range(0..workers.len())];
            if let Some((delta, new_p, cov_d)) = state.try_single_slot_delta(n, d_sur, None, prob) {
                if sa_accept(delta, temp, rng) {
                    state.apply_single_slot(n, d_sur, None, new_p, cov_d, prob);
                    accepted_any = true;
                    net_delta += delta;
                }
            }
        }
    }

    if !deficit_slots.is_empty() {
        let (d_def, s_def, k_def) = deficit_slots[rng.gen_range(0..deficit_slots.len())];
        let def_assign = Some(SlotAssign {
            shift: s_def,
            skill: k_def,
        });
        let candidates: Vec<usize> = (0..prob.num_nurses)
            .filter(|&m| {
                if state.get(m, d_def).is_some()
                    || (prob.nurse_skills_mask[m] & (1u32 << k_def)) == 0
                {
                    return false;
                }
                let min_w = prob.contracts[prob.nurse_contract[m]].min_work;
                let adj = (d_def > 0 && state.get(m, d_def - 1).is_some())
                    || (d_def + 1 < prob.total_days && state.get(m, d_def + 1).is_some());
                adj || min_w <= 1
            })
            .collect();
        if !candidates.is_empty() {
            let m = candidates[rng.gen_range(0..candidates.len())];
            if let Some((delta, new_p, cov_d)) =
                state.try_single_slot_delta(m, d_def, def_assign, prob)
            {
                if sa_accept(delta, temp, rng) {
                    state.apply_single_slot(m, d_def, def_assign, new_p, cov_d, prob);
                    accepted_any = true;
                    net_delta += delta;
                }
            }
        }
    }

    (accepted_any, net_delta)
}

/// Transfers a contiguous work block `days = [l..=r]` one-way from nurse `u` to idle compatible nurse `v`
/// (`coverage` and `S8` remain strictly invariant).
fn try_transfer_streak(
    state: &mut HorizonState,
    prob: &HorizonProblem,
    u: usize,
    v: usize,
    l: usize,
    r: usize,
    temp: f64,
    rng: &mut StdRng,
    strict_only: bool,
) -> (bool, i64) {
    if u == v {
        return (false, 0);
    }
    let td = state.total_days;
    let mask_v = prob.nurse_skills_mask[v];
    for d in l..=r {
        if state.schedules[v * td + d].is_some() {
            return (false, 0);
        }
        let Some(a) = state.schedules[u * td + d] else {
            return (false, 0);
        };
        if (mask_v & (1u32 << a.skill)) == 0 {
            return (false, 0);
        }
    }

    for d in l..=r {
        state.schedules.swap(u * td + d, v * td + d);
    }

    let res = match (
        eval_nurse_horizon(u, state.nurse_row(u), prob),
        eval_nurse_horizon(v, state.nurse_row(v), prob),
    ) {
        (Some(pu), Some(pv)) => Some((pu, pv)),
        _ => None,
    };

    if let Some((new_pu, new_pv)) = res {
        let old_sum = state.nurse_penalties[u] as i64 + state.nurse_penalties[v] as i64;
        let delta = (new_pu as i64 + new_pv as i64) - old_sum;
        let ok = if strict_only {
            delta < 0
        } else {
            sa_accept(delta, temp, rng)
        };
        if ok {
            state.nurse_penalties[u] = new_pu;
            state.nurse_penalties[v] = new_pv;
            state.total_nurse_penalty = (state.total_nurse_penalty as i64 + delta) as u32;
            return (true, delta);
        }
    }

    for d in l..=r {
        state.schedules.swap(u * td + d, v * td + d);
    }
    (false, 0)
}

/// Deletes a whole contiguous work block `[l..=r]` from nurse `u` when all days stay at/above `min_req`.
fn try_trim_streak(
    state: &mut HorizonState,
    prob: &HorizonProblem,
    u: usize,
    l: usize,
    r: usize,
    temp: f64,
    rng: &mut StdRng,
    strict_only: bool,
) -> (bool, i64) {
    let td = state.total_days;
    let opt_w = prob.weights.optimal_coverage;
    let mut cov_delta: i32 = 0;

    for d in l..=r {
        let Some(a) = state.schedules[u * td + d] else {
            return (false, 0);
        };
        let idx = prob.req_idx(d, a.shift as usize, a.skill as usize);
        let cur = state.coverage[idx];
        if cur <= prob.min_req[idx] {
            return (false, 0);
        }
        if cur <= prob.opt_req[idx] {
            cov_delta += opt_w;
        }
    }

    let mut saved: [Option<SlotAssign>; 32] = [None; 32];
    if r - l + 1 > saved.len() {
        return (false, 0);
    }
    for (offset, d) in (l..=r).enumerate() {
        saved[offset] = state.schedules[u * td + d];
        state.schedules[u * td + d] = None;
    }

    if let Some(new_pu) = eval_nurse_horizon(u, state.nurse_row(u), prob) {
        let nurse_delta = new_pu as i64 - state.nurse_penalties[u] as i64;
        let delta = nurse_delta + cov_delta as i64;
        let ok = if strict_only {
            delta < 0
        } else {
            sa_accept(delta, temp, rng)
        };
        if ok {
            for (offset, d) in (l..=r).enumerate() {
                if let Some(a) = saved[offset] {
                    let idx = prob.req_idx(d, a.shift as usize, a.skill as usize);
                    state.coverage[idx] -= 1;
                }
            }
            state.nurse_penalties[u] = new_pu;
            state.total_nurse_penalty = (state.total_nurse_penalty as i64 + nurse_delta) as u32;
            state.total_opt_cov_penalty = (state.total_opt_cov_penalty as i64 + cov_delta as i64) as u32;
            for (offset, d) in (l..=r).enumerate() {
                if let Some(a) = saved[offset] {
                    state.rebalance_day_shift_skills(prob, d, a.shift as usize);
                }
            }
            return (true, delta);
        }
    }

    for (offset, d) in (l..=r).enumerate() {
        state.schedules[u * td + d] = saved[offset];
    }
    (false, 0)
}

/// Op 3: Cross-Border Seam & Single-Day/2-Day Cohort Swap + Contiguous Streak Load-Balance/Trim.
/// Directly stitches broken Sun<->Mon streaks across week seams `d % 7 in {0, 1, 5, 6}`
/// and moves or trims whole contiguous work blocks between overloaded and slack nurses.
fn op_cross_border_and_day_swap(
    state: &mut HorizonState,
    prob: &HorizonProblem,
    temp: f64,
    rng: &mut StdRng,
) -> (bool, i64) {
    let roll = rng.gen_range(0..100);
    if roll < 40 {
        // Pick boundary-biased day and cohort pair -> 1-day swap
        if prob.skill_groups.is_empty() {
            return (false, 0);
        }
        let grp_idx = rng.gen_range(0..prob.skill_groups.len());
        let grp = &prob.skill_groups[grp_idx];
        if grp.len() < 2 {
            return (false, 0);
        }
        let i = rng.gen_range(0..grp.len());
        let mut j = rng.gen_range(0..(grp.len() - 1));
        if j >= i {
            j += 1;
        }
        let d = if rng.gen_bool(0.6) && prob.num_weeks >= 2 {
            let seam = rng.gen_range(1..prob.num_weeks) * 7;
            let off = rng.gen_range(0..4); // {seam-2, seam-1, seam, seam+1}
            (seam + off).saturating_sub(2).min(prob.total_days - 1)
        } else {
            rng.gen_range(0..prob.total_days)
        };
        try_swap_day_indices(state, prob, grp[i], grp[j], &[d], temp, rng)
    } else if roll < 70 {
        // 2-day contiguous swap across ANY seam (including (6,7), (13,14), (20,21)!)
        if prob.skill_groups.is_empty() || prob.total_days < 2 {
            return (false, 0);
        }
        let grp_idx = rng.gen_range(0..prob.skill_groups.len());
        let grp = &prob.skill_groups[grp_idx];
        if grp.len() < 2 {
            return (false, 0);
        }
        let i = rng.gen_range(0..grp.len());
        let mut j = rng.gen_range(0..(grp.len() - 1));
        if j >= i {
            j += 1;
        }
        let d = if rng.gen_bool(0.5) && prob.num_weeks >= 2 {
            rng.gen_range(1..prob.num_weeks) * 7 - 1 // Exact Sun-Mon boundary
        } else {
            rng.gen_range(0..(prob.total_days - 1))
        };
        try_swap_day_indices(state, prob, grp[i], grp[j], &[d, d + 1], temp, rng)
    } else if roll < 82 {
        // Fast O(1) cross-skill intra-day swap (`u` <-> `v` on day `d`, coverage strictly invariant)
        op_28d_day_swap(state, prob, temp, rng)
    } else {
        // Contiguous work-block one-way transfer (overloaded -> slack compatible nurse) or surplus block trim
        let mut u = rng.gen_range(0..prob.num_nurses);
        for _ in 0..3 {
            let cand = rng.gen_range(0..prob.num_nurses);
            if state.nurse_penalties[cand] > state.nurse_penalties[u]
                || nurse_assignment_slack(state, prob, cand) < nurse_assignment_slack(state, prob, u)
            {
                u = cand;
            }
        }
        let td = state.total_days;
        let mut streaks: [(usize, usize); 32] = [(0, 0); 32];
        let mut s_count = 0usize;
        let mut d = 0usize;
        while d < td {
            if state.get(u, d).is_some() {
                let l = d;
                while d + 1 < td && state.get(u, d + 1).is_some() {
                    d += 1;
                }
                if s_count < streaks.len() {
                    streaks[s_count] = (l, d);
                    s_count += 1;
                }
            }
            d += 1;
        }
        if s_count == 0 {
            return (false, 0);
        }
        let (l, r) = streaks[rng.gen_range(0..s_count)];

        // With 45% chance when streak is full surplus (cov > opt_req everywhere), try deleting the block
        let is_pure_surplus = (l..=r).all(|day| {
            let a = state.get(u, day).unwrap();
            let idx = prob.req_idx(day, a.shift as usize, a.skill as usize);
            state.coverage[idx] > prob.min_req[idx] && state.coverage[idx] > prob.opt_req[idx]
        });
        if is_pure_surplus && rng.gen_bool(0.45) {
            let res = try_trim_streak(state, prob, u, l, r, temp, rng, false);
            if res.0 {
                return res;
            }
        }

        // Otherwise try one-way contiguous transfer to slack peer `v`
        let v_candidates: Vec<usize> = (0..prob.num_nurses)
            .filter(|&v| {
                v != u
                    && (l..=r).all(|day| {
                        state.get(v, day).is_none()
                            && (prob.nurse_skills_mask[v] & (1u32 << state.get(u, day).unwrap().skill)) != 0
                    })
            })
            .collect();
        if !v_candidates.is_empty() {
            let mut v = v_candidates[rng.gen_range(0..v_candidates.len())];
            for _ in 0..3 {
                let cand = v_candidates[rng.gen_range(0..v_candidates.len())];
                if nurse_assignment_slack(state, prob, cand) > nurse_assignment_slack(state, prob, v) {
                    v = cand;
                }
            }
            let res = try_transfer_streak(state, prob, u, v, l, r, temp, rng, false);
            if res.0 {
                return res;
            }
        }

        try_trim_streak(state, prob, u, l, r, temp, rng, false)
    }
}

/// Fast `O(1)` intra-day cross-skill & cross-contract swap (`u` <-> `v` on day `d`).
/// Keeps `coverage[d][s][k]` 100% invariant (`ΔHC2 = 0`, `ΔOptCov = 0`) even across distinct skill groups.
fn op_28d_day_swap(
    state: &mut HorizonState,
    prob: &HorizonProblem,
    temp: f64,
    rng: &mut StdRng,
) -> (bool, i64) {
    if prob.num_nurses < 2 || prob.total_days == 0 {
        return (false, 0);
    }
    let d = if rng.gen_bool(0.5) && prob.num_weeks >= 2 {
        let seam = rng.gen_range(1..prob.num_weeks) * 7;
        let off = rng.gen_range(0..4);
        (seam + off).saturating_sub(2).min(prob.total_days - 1)
    } else {
        rng.gen_range(0..prob.total_days)
    };
    let mut u = rng.gen_range(0..prob.num_nurses);
    for _ in 0..2 {
        let cand = rng.gen_range(0..prob.num_nurses);
        if state.nurse_penalties[cand] > state.nurse_penalties[u] {
            u = cand;
        }
    }
    let su = state.get(u, d);
    let mask_u = prob.nurse_skills_mask[u];
    for _ in 0..10 {
        let v = rng.gen_range(0..prob.num_nurses);
        if v == u {
            continue;
        }
        let sv = state.get(v, d);
        if su == sv {
            continue;
        }
        let u_ok = sv.map_or(true, |b| (mask_u & (1u32 << b.skill)) != 0);
        let v_ok = su.map_or(true, |a| (prob.nurse_skills_mask[v] & (1u32 << a.skill)) != 0);
        if u_ok && v_ok {
            return try_swap_day_indices(state, prob, u, v, &[d], temp, rng);
        }
    }
    (false, 0)
}

/// Slides a nurse's contiguous work block `[l..=r]` by `shift_delta in {-2, -1, +1, +2}`,
/// preserving `S2` block length (`ΔS2_work = 0`) while aligning shifts with `S4/S5/S8`.
fn try_slide_block(
    state: &mut HorizonState,
    prob: &HorizonProblem,
    u: usize,
    l: usize,
    r: usize,
    shift_delta: isize,
    temp: f64,
    rng: &mut StdRng,
    strict_only: bool,
) -> (bool, i64) {
    let td = state.total_days;
    let nl_i = l as isize + shift_delta;
    let nr_i = r as isize + shift_delta;
    if shift_delta == 0 || nl_i < 0 || nr_i >= td as isize {
        return (false, 0);
    }
    let nl = nl_i as usize;
    let nr = nr_i as usize;
    let block_len = r - l + 1;
    if block_len > 32 {
        return (false, 0);
    }

    // Target slots outside `[l..=r]` must currently be empty on `u`
    for d in nl..=nr {
        if (d < l || d > r) && state.schedules[u * td + d].is_some() {
            return (false, 0);
        }
    }

    let mut orig: [Option<SlotAssign>; 32] = [None; 32];
    for i in 0..block_len {
        orig[i] = state.schedules[u * td + l + i];
    }

    let lo = l.min(nl);
    let hi = r.max(nr);
    let opt_w = prob.weights.optimal_coverage;
    let mut cov_delta: i32 = 0;

    // Check EVERY changed day in `lo..=hi` (both edges AND overlap days where shift changes!)
    for d in lo..=hi {
        let old_d = state.schedules[u * td + d];
        let new_d = if d >= nl && d <= nr {
            orig[d - nl]
        } else {
            None
        };
        if old_d == new_d {
            continue;
        }
        if let Some(a) = old_d {
            let idx = prob.req_idx(d, a.shift as usize, a.skill as usize);
            let cur = state.coverage[idx];
            if cur <= prob.min_req[idx] {
                return (false, 0);
            }
            if cur <= prob.opt_req[idx] {
                cov_delta += opt_w;
            }
        }
        if let Some(b) = new_d {
            let idx = prob.req_idx(d, b.shift as usize, b.skill as usize);
            if state.coverage[idx] < prob.opt_req[idx] {
                cov_delta -= opt_w;
            }
        }
    }

    // Apply candidate schedule temporarily to `u`
    for d in lo..=hi {
        state.schedules[u * td + d] = if d >= nl && d <= nr {
            orig[d - nl]
        } else {
            None
        };
    }

    if let Some(new_pu) = eval_nurse_horizon(u, state.nurse_row(u), prob) {
        let nurse_delta = new_pu as i64 - state.nurse_penalties[u] as i64;
        let delta = nurse_delta + cov_delta as i64;
        let ok = if strict_only {
            delta < 0
        } else {
            sa_accept(delta, temp, rng)
        };
        if ok {
            for d in lo..=hi {
                let old_d = if d >= l && d <= r { orig[d - l] } else { None };
                let new_d = if d >= nl && d <= nr {
                    orig[d - nl]
                } else {
                    None
                };
                if old_d == new_d {
                    continue;
                }
                if let Some(a) = old_d {
                    let idx = prob.req_idx(d, a.shift as usize, a.skill as usize);
                    state.coverage[idx] -= 1;
                }
                if let Some(b) = new_d {
                    let idx = prob.req_idx(d, b.shift as usize, b.skill as usize);
                    state.coverage[idx] += 1;
                }
            }
            state.nurse_penalties[u] = new_pu;
            state.total_nurse_penalty = (state.total_nurse_penalty as i64 + nurse_delta) as u32;
            state.total_opt_cov_penalty =
                (state.total_opt_cov_penalty as i64 + cov_delta as i64) as u32;
            for d in lo..=hi {
                let old_d = if d >= l && d <= r { orig[d - l] } else { None };
                let new_d = if d >= nl && d <= nr {
                    orig[d - nl]
                } else {
                    None
                };
                if old_d == new_d {
                    continue;
                }
                if let Some(a) = old_d {
                    state.rebalance_day_shift_skills(prob, d, a.shift as usize);
                }
                if let Some(b) = new_d {
                    state.rebalance_day_shift_skills(prob, d, b.shift as usize);
                }
            }
            return (true, delta);
        }
    }

    // Rollback `u`'s row cleanly
    for d in lo..=hi {
        state.schedules[u * td + d] = if d >= l && d <= r { orig[d - l] } else { None };
    }
    (false, 0)
}

/// Op 4: Contiguous Work-Block Slide (`±1` or `±2` days).
fn op_28d_block_slide(
    state: &mut HorizonState,
    prob: &HorizonProblem,
    temp: f64,
    rng: &mut StdRng,
) -> (bool, i64) {
    if prob.num_nurses == 0 || prob.total_days < 3 {
        return (false, 0);
    }
    let mut u = rng.gen_range(0..prob.num_nurses);
    for _ in 0..3 {
        let cand = rng.gen_range(0..prob.num_nurses);
        if state.nurse_penalties[cand] > state.nurse_penalties[u] {
            u = cand;
        }
    }
    let td = state.total_days;
    let mut streaks: [(usize, usize); 32] = [(0, 0); 32];
    let mut s_count = 0usize;
    let mut d = 0usize;
    while d < td {
        if state.get(u, d).is_some() {
            let l = d;
            while d + 1 < td && state.get(u, d + 1).is_some() {
                d += 1;
            }
            if s_count < streaks.len() {
                streaks[s_count] = (l, d);
                s_count += 1;
            }
        }
        d += 1;
    }
    if s_count == 0 {
        return (false, 0);
    }
    let (l, r) = streaks[rng.gen_range(0..s_count)];
    let shifts = [-1isize, 1, -2, 2];
    let sd = shifts[rng.gen_range(0..shifts.len())];
    try_slide_block(state, prob, u, l, r, sd, temp, rng, false)
}

/// Reusable scratch buffers for whole-horizon RCSP dynamic programming (`zero` hot-loop allocations).
pub struct RcspScratchHorizon {
    dp: Vec<i64>,
    parent: Vec<u64>,
    chosen_skill: Vec<u8>, // [d * num_shifts + s]
    slot_reward: Vec<i64>, // [d * num_shifts + s]
}

impl RcspScratchHorizon {
    pub fn new(total_days: usize, num_shifts: usize) -> Self {
        let initial_cap = (total_days + 1) * 40_000;
        Self {
            dp: vec![DP_INF; initial_cap],
            parent: vec![0; initial_cap],
            chosen_skill: vec![u8::MAX; total_days * num_shifts],
            slot_reward: vec![0; total_days * num_shifts],
        }
    }

    fn ensure_capacity(&mut self, total_states: usize, total_days: usize, num_shifts: usize) {
        if self.dp.len() < total_states {
            self.dp.resize(total_states, DP_INF);
            self.parent.resize(total_states, 0);
        }
        let ds = total_days * num_shifts;
        if self.chosen_skill.len() < ds {
            self.chosen_skill.resize(ds, u8::MAX);
            self.slot_reward.resize(ds, 0);
        }
    }
}

#[derive(Clone, Copy)]
struct DpLayoutHorizon {
    num_shifts: usize,
    num_weeks: usize,
    max_off_cap: usize,
    max_work_cap: usize,
    max_shift_cap: usize,
    max_assign_cap: usize,
    num_modes: usize,
    stride_day: usize,
}

impl DpLayoutHorizon {
    fn new(contract: &ContractSpecHorizon, prob: &HorizonProblem) -> Self {
        let max_off_cap = contract.max_off.max(contract.min_off).max(1) as usize;
        let max_work_cap = contract.max_work.max(contract.min_work).max(1) as usize;

        // Compress huge sentinel shift_max_cons (e.g. Day = 28) safely while preserving exact small bounds
        let bounded_max_shift = prob
            .shift_max_cons
            .iter()
            .filter(|&&m| (m as usize) < prob.total_days && m <= 10)
            .copied()
            .max()
            .unwrap_or(1);
        let max_min_shift = prob.shift_min_cons.iter().copied().max().unwrap_or(1);
        let max_shift_cap = bounded_max_shift
            .max(max_min_shift)
            .max(1)
            .min((max_work_cap as u16 + 2).min(9)) as usize;

        let max_assign_cap = ((contract.max_assignments as usize) + 5).min(prob.total_days);

        let num_modes = 1 + max_off_cap + max_work_cap * prob.num_shifts * max_shift_cap;
        let stride_day = num_modes * 2 * (prob.num_weeks + 1) * (max_assign_cap + 1);

        Self {
            num_shifts: prob.num_shifts,
            num_weeks: prob.num_weeks,
            max_off_cap,
            max_work_cap,
            max_shift_cap,
            max_assign_cap,
            num_modes,
            stride_day,
        }
    }

    #[inline(always)]
    fn mode_off(&self, os: usize) -> usize {
        os.min(self.max_off_cap)
    }

    #[inline(always)]
    fn mode_work(&self, ws: usize, s: usize, ss: usize) -> usize {
        let ws_c = ws.min(self.max_work_cap) - 1;
        let ss_c = ss.min(self.max_shift_cap) - 1;
        1 + self.max_off_cap + (ws_c * self.num_shifts + s) * self.max_shift_cap + ss_c
    }

    #[inline(always)]
    fn encode(&self, mode: usize, sat: usize, wend: usize, assign: usize) -> usize {
        (((assign * (self.num_weeks + 1) + wend) * 2 + sat) * self.num_modes) + mode
    }

    #[inline(always)]
    fn decode_mode(&self, mode: usize) -> (u16, u16, Option<u8>, u16) {
        if mode == 0 {
            (0, 0, None, 0)
        } else if mode <= self.max_off_cap {
            (0, mode as u16, None, 0)
        } else {
            let rem = mode - 1 - self.max_off_cap;
            let ss = (rem % self.max_shift_cap) as u16 + 1;
            let rem2 = rem / self.max_shift_cap;
            let s = (rem2 % self.num_shifts) as u8;
            let ws = (rem2 / self.num_shifts) as u16 + 1;
            (ws, 0, Some(s), ss)
        }
    }
}

/// Exact whole-horizon RCSP DP solver for a single nurse against residual `coverage`.
pub fn solve_nurse_horizon_rcsp(
    nurse_idx: usize,
    coverage: &[u16],
    prob: &HorizonProblem,
    scratch: &mut RcspScratchHorizon,
) -> Option<Vec<Option<SlotAssign>>> {
    solve_nurse_horizon_rcsp_jitter(nurse_idx, coverage, prob, scratch, None)
}

/// Whole-horizon RCSP DP solver with optional tie-breaking `jitter = Some((salt, amp))`
/// to propose phase-shifted LNS reconstructions while leaving exact `min_req` ranking intact.
pub fn solve_nurse_horizon_rcsp_jitter(
    nurse_idx: usize,
    coverage: &[u16],
    prob: &HorizonProblem,
    scratch: &mut RcspScratchHorizon,
    jitter: Option<(u64, i64)>,
) -> Option<Vec<Option<SlotAssign>>> {
    solve_nurse_horizon_rcsp_with_bias_and_jitter(nurse_idx, coverage, prob, scratch, jitter, None)
}

/// Whole-horizon RCSP DP solver with per-`(day, shift)` reward bias (`ds_bias[d * ns + s]`,
/// where positive masks out slots and negative incentivizes takeover) for column harvesting.
pub fn solve_nurse_horizon_rcsp_with_ds_bias(
    nurse_idx: usize,
    coverage: &[u16],
    prob: &HorizonProblem,
    scratch: &mut RcspScratchHorizon,
    ds_bias: &[i64],
) -> Option<Vec<Option<SlotAssign>>> {
    solve_nurse_horizon_rcsp_with_bias_and_jitter(
        nurse_idx,
        coverage,
        prob,
        scratch,
        None,
        Some(ds_bias),
    )
}

fn solve_nurse_horizon_rcsp_with_bias_and_jitter(
    nurse_idx: usize,
    coverage: &[u16],
    prob: &HorizonProblem,
    scratch: &mut RcspScratchHorizon,
    jitter: Option<(u64, i64)>,
    ds_bias: Option<&[i64]>,
) -> Option<Vec<Option<SlotAssign>>> {
    let contract = &prob.contracts[prob.nurse_contract[nurse_idx]];
    let skill_mask = prob.nurse_skills_mask[nurse_idx];
    if skill_mask == 0 {
        return None;
    }

    let layout = DpLayoutHorizon::new(contract, prob);
    let total_states = (prob.total_days + 1) * layout.stride_day;
    scratch.ensure_capacity(total_states, prob.total_days, prob.num_shifts);

    let opt_w = prob.weights.optimal_coverage as i64;
    let primary_k = prob.nurse_primary_skill[nurse_idx] as usize;

    // 1. Pre-select best eligible skill for each `(d, s)` against residual coverage
    //    with primary-skill + deficit-scarcity tie-breaking while storing exact INRC cost (+ optional jitter).
    for d in 0..prob.total_days {
        for s in 0..prob.num_shifts {
            let mut best_k = u8::MAX;
            let mut best_rew = i64::MAX;
            let mut best_key = (i64::MAX, 1i32, 0i32);
            for k in 0..prob.num_skills {
                if (skill_mask & (1u32 << k)) == 0 {
                    continue;
                }
                let r_idx = prob.req_idx(d, s, k);
                let cur = coverage[r_idx];
                let min_r = prob.min_req[r_idx];
                let opt_r = prob.opt_req[r_idx];
                let rew = if cur < min_r {
                    -100_000 - 1_000 * (min_r - cur) as i64
                } else if cur < opt_r {
                    -opt_w
                } else {
                    0
                };
                let non_primary = if k == primary_k { 0 } else { 1 };
                let deficit_order = -(opt_r as i32 - cur as i32);
                let key = (rew, non_primary, deficit_order);
                if key < best_key {
                    best_key = key;
                    best_rew = rew;
                    best_k = k as u8;
                }
            }
            let ds_idx = d * prob.num_shifts + s;
            scratch.chosen_skill[ds_idx] = best_k;
            let adj_rew = if best_k != u8::MAX {
                if let Some((salt, amp)) = jitter {
                    if amp > 0 {
                        let mut h = salt
                            ^ ((nurse_idx as u64).wrapping_mul(0x9E37_79B9_7F4A_7C15))
                            ^ ((d as u64).wrapping_mul(0xBF58_476D_1CE4_E5B9))
                            ^ ((s as u64).wrapping_mul(0x94D0_49BB_1331_11EB));
                        h ^= h >> 30;
                        h = h.wrapping_mul(0xBF58_476D_1CE4_E5B9);
                        h ^= h >> 27;
                        let span = (2 * amp + 1) as u64;
                        let j = (h % span) as i64 - amp;
                        best_rew + j
                    } else {
                        best_rew
                    }
                } else {
                    best_rew
                }
            } else {
                best_rew
            };
            let bias = ds_bias.and_then(|b| b.get(ds_idx).copied()).unwrap_or(0);
            if bias >= 25_000 {
                scratch.chosen_skill[ds_idx] = u8::MAX;
                scratch.slot_reward[ds_idx] = DP_INF;
            } else {
                scratch.slot_reward[ds_idx] = adj_rew.saturating_add(bias);
            }
        }
    }

    scratch.dp[..total_states].fill(DP_INF);
    solve_nurse_horizon_rcsp_dp_inner(nurse_idx, prob, scratch, &layout, total_states, 1)
}

/// Whole-horizon RCSP DP pricer for Dantzig-Wolfe Column Generation using LP duals `pi`
/// (with `scale = 1000` fixed-point precision so `slot_reward = -round(pi * scale)`).
/// When `diversity_salt > 0`, applies a tiny `+1..=+3` (`0.001..0.003` pts) deterministic
/// cohort-diversity tie-break on `(d, s)` and rotates tied skills to avoid cohort clones.
pub fn solve_nurse_horizon_rcsp_for_duals(
    nurse_idx: usize,
    duals_pi: &[f64],
    prob: &HorizonProblem,
    scratch: &mut RcspScratchHorizon,
    scale: i64,
    diversity_salt: u64,
) -> Option<Vec<Option<SlotAssign>>> {
    let contract = &prob.contracts[prob.nurse_contract[nurse_idx]];
    let skill_mask = prob.nurse_skills_mask[nurse_idx];
    if skill_mask == 0 {
        return None;
    }

    let layout = DpLayoutHorizon::new(contract, prob);
    let total_states = (prob.total_days + 1) * layout.stride_day;
    scratch.ensure_capacity(total_states, prob.total_days, prob.num_shifts);

    for d in 0..prob.total_days {
        for s in 0..prob.num_shifts {
            let mut best_k = u8::MAX;
            let mut best_pi = f64::NEG_INFINITY;
            let mut best_gap = i32::MIN;
            let mut best_rot = usize::MAX;
            for offset in 0..prob.num_skills {
                let k = (offset + nurse_idx + d + diversity_salt as usize) % prob.num_skills;
                if (skill_mask & (1u32 << k)) == 0 {
                    continue;
                }
                let r_idx = prob.req_idx(d, s, k);
                let pi = duals_pi[r_idx];
                let opt_gap = prob.opt_req[r_idx] as i32 - prob.min_req[r_idx] as i32;
                let better = if pi > best_pi + 1e-6 {
                    true
                } else if (pi - best_pi).abs() <= 1e-6 {
                    if opt_gap != best_gap {
                        opt_gap > best_gap
                    } else {
                        offset < best_rot
                    }
                } else {
                    false
                };
                if better {
                    best_pi = pi;
                    best_gap = opt_gap;
                    best_rot = offset;
                    best_k = k as u8;
                }
            }
            let ds_idx = d * prob.num_shifts + s;
            scratch.chosen_skill[ds_idx] = best_k;
            let base_rew = if best_k != u8::MAX {
                -(best_pi * scale as f64).round() as i64
            } else {
                0
            };
            let pert = if best_k != u8::MAX && diversity_salt > 0 {
                let jitter_val = ((nurse_idx * 37 + d * 13 + s * 7 + diversity_salt as usize) % 11) as i64;
                jitter_val + 1 // +1..=+11 in 1000-scale units
            } else {
                0
            };
            scratch.slot_reward[ds_idx] = base_rew + pert;
        }
    }

    scratch.dp[..total_states].fill(DP_INF);
    solve_nurse_horizon_rcsp_dp_inner(nurse_idx, prob, scratch, &layout, total_states, scale)
}

/// Arc constraint for 28-day RCSP subproblem pricing (supports tabu diversity and Ryan-Foster branching).
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum ArcMask {
    Free,
    Forbidden,
    Required,
}

/// Shift-only whole-horizon RCSP DP pricer for decoupled skill-routing Dantzig-Wolfe CG.
/// `ds_duals[d * ns + s]` gives the exact `(day, shift)` dual price (`-mu_{n,d,s}` for
/// multi-skilled nurses, or `pi_{d,s,k_only}` for single-skill nurses). When `tabu_days`
/// marks active days from Pass 1, adds `+18 * scale` penalty to break cohort symmetry.
pub fn solve_nurse_horizon_rcsp_for_ds_duals(
    nurse_idx: usize,
    ds_duals: &[f64],
    prob: &HorizonProblem,
    scratch: &mut RcspScratchHorizon,
    scale: i64,
    tabu_days: Option<&[bool]>,
) -> Option<Vec<Option<SlotAssign>>> {
    let contract = &prob.contracts[prob.nurse_contract[nurse_idx]];
    let skill_mask = prob.nurse_skills_mask[nurse_idx];
    if skill_mask == 0 {
        return None;
    }

    let layout = DpLayoutHorizon::new(contract, prob);
    let total_states = (prob.total_days + 1) * layout.stride_day;
    scratch.ensure_capacity(total_states, prob.total_days, prob.num_shifts);

    let placeholder_k = prob.nurse_primary_skill[nurse_idx];
    let tabu_pen = 18 * scale;

    for d in 0..prob.total_days {
        let is_tabu = tabu_days.and_then(|t| t.get(d).copied()).unwrap_or(false);
        for s in 0..prob.num_shifts {
            let ds_idx = d * prob.num_shifts + s;
            scratch.chosen_skill[ds_idx] = placeholder_k;
            let mut rew = -(ds_duals[ds_idx] * scale as f64).round() as i64;
            if is_tabu {
                rew = rew.saturating_add(tabu_pen);
            }
            scratch.slot_reward[ds_idx] = rew;
        }
    }

    scratch.dp[..total_states].fill(DP_INF);
    solve_nurse_horizon_rcsp_dp_inner(nurse_idx, prob, scratch, &layout, total_states, scale)
}

/// Context-aware Pareto-bucket 28-day RCSP pricer.
/// Enforces `arc_masks[d][s]` (`Free`/`Forbidden`/`Required`), applies `ds_duals` + `residual_bias`
/// on work transitions and `off_bonus[d]` on Day-Off transitions, and returns up to `max_pareto`
/// non-dominated `(total_work, total_wend)` schedules in a single DP sweep.
pub fn solve_nurse_rcsp_with_context(
    nurse_idx: usize,
    ds_duals: &[f64],
    residual_bias: &[[f64; 4]],
    off_bonus: &[f64],
    arc_masks: &[[ArcMask; 4]],
    prob: &HorizonProblem,
    scratch: &mut RcspScratchHorizon,
    scale: i64,
    max_pareto: usize,
) -> Vec<Vec<Option<SlotAssign>>> {
    let contract = &prob.contracts[prob.nurse_contract[nurse_idx]];
    let skill_mask = prob.nurse_skills_mask[nurse_idx];
    if skill_mask == 0 || max_pareto == 0 {
        return Vec::new();
    }

    let layout = DpLayoutHorizon::new(contract, prob);
    let total_states = (prob.total_days + 1) * layout.stride_day;
    scratch.ensure_capacity(total_states, prob.total_days, prob.num_shifts);

    let placeholder_k = prob.nurse_primary_skill[nurse_idx];
    let mut req_shift_per_day: Vec<Option<u8>> = vec![None; prob.total_days];
    let mut off_reward: Vec<i64> = vec![0; prob.total_days];

    for d in 0..prob.total_days {
        off_reward[d] = (off_bonus[d] * scale as f64).round() as i64;
        for s in 0..prob.num_shifts {
            let ds_idx = d * prob.num_shifts + s;
            let mask = arc_masks[d][s];
            if mask == ArcMask::Forbidden {
                scratch.chosen_skill[ds_idx] = u8::MAX;
            } else {
                scratch.chosen_skill[ds_idx] = placeholder_k;
                if mask == ArcMask::Required {
                    req_shift_per_day[d] = Some(s as u8);
                }
            }
            let total_price = ds_duals[ds_idx] - residual_bias[d][s];
            scratch.slot_reward[ds_idx] = -(total_price * scale as f64).round() as i64;
        }
    }

    scratch.dp[..total_states].fill(DP_INF);
    solve_nurse_horizon_rcsp_dp_inner_multi(
        nurse_idx,
        prob,
        scratch,
        &layout,
        total_states,
        scale,
        Some(&req_shift_per_day),
        Some(&off_reward),
        max_pareto,
    )
}

fn solve_nurse_horizon_rcsp_dp_inner(
    nurse_idx: usize,
    prob: &HorizonProblem,
    scratch: &mut RcspScratchHorizon,
    layout: &DpLayoutHorizon,
    total_states: usize,
    scale: i64,
) -> Option<Vec<Option<SlotAssign>>> {
    solve_nurse_horizon_rcsp_dp_inner_multi(
        nurse_idx,
        prob,
        scratch,
        layout,
        total_states,
        scale,
        None,
        None,
        1,
    )
    .into_iter()
    .next()
}

fn solve_nurse_horizon_rcsp_dp_inner_multi(
    nurse_idx: usize,
    prob: &HorizonProblem,
    scratch: &mut RcspScratchHorizon,
    layout: &DpLayoutHorizon,
    _total_states: usize,
    scale: i64,
    req_shift_per_day: Option<&[Option<u8>]>,
    off_reward: Option<&[i64]>,
    max_pareto: usize,
) -> Vec<Vec<Option<SlotAssign>>> {
    let contract = &prob.contracts[prob.nurse_contract[nurse_idx]];
    let hist = prob.nurse_history[nurse_idx];
    let w = &prob.weights;

    // 2. Initialize d = 0 state from `H0` + active slab masks
    let slab_stride = (layout.max_assign_cap + 1) * (prob.num_weeks + 1) * 2;
    let mut active_curr = vec![false; slab_stride];
    let mut active_next = vec![false; slab_stride];

    let init_mode = if hist.work_streak > 0 {
        let s = hist.last_shift.unwrap_or(0) as usize;
        let ss = (hist.shift_streak as usize).max(1);
        layout.mode_work(hist.work_streak as usize, s, ss)
    } else if hist.off_streak > 0 {
        layout.mode_off(hist.off_streak as usize)
    } else {
        0
    };
    let init_idx = layout.encode(init_mode, 0, 0, 0);
    scratch.dp[init_idx] = 0;
    active_curr[0] = true;

    // 3. Forward DP over d = 0..total_days
    for d in 0..prob.total_days {
        let day_base = d * layout.stride_day;
        let next_base = (d + 1) * layout.stride_day;
        let dow = d % 7;
        let max_wend_now = ((d + 2) / 7).min(prob.num_weeks);
        let max_a_now = d.min(layout.max_assign_cap);
        let sat_limit = if dow == 6 { 2 } else { 1 };
        let nw1 = prob.num_weeks + 1;

        for assign in 0..=max_a_now {
            for wend in 0..=max_wend_now {
                for sat in 0..sat_limit {
                    if !active_curr[(assign * nw1 + wend) * 2 + sat] {
                        continue;
                    }
                    for mode in 0..layout.num_modes {
                        let s_idx = layout.encode(mode, sat, wend, assign);
                        let cur_cost = scratch.dp[day_base + s_idx];
                        if cur_cost >= DP_INF / 2 {
                            continue;
                        }

                        let (ws, os, prev_shift, ss) = layout.decode_mode(mode);

                        // Action 0: Day Off
                        let req_s_today = req_shift_per_day.and_then(|r| r.get(d).copied().flatten());
                        if req_s_today.is_none() {
                            let mut step_cost = cur_cost + off_reward.map_or(0, |r| r[d]);
                            if ws > 0 {
                                if ws < contract.min_work {
                                    step_cost += (contract.min_work - ws) as i64
                                        * w.consecutive_working_days as i64
                                        * scale;
                                }
                                if let Some(ps) = prev_shift {
                                    let ps_idx = ps as usize;
                                    if ss < prob.shift_min_cons[ps_idx] {
                                        step_cost += (prob.shift_min_cons[ps_idx] - ss) as i64
                                            * w.consecutive_shift_days as i64
                                            * scale;
                                    }
                                }
                            }
                            let next_os = os + 1;
                            if next_os > contract.max_off {
                                step_cost += w.consecutive_days_off as i64 * scale;
                            }
                            if dow == 6 && sat == 1 && contract.complete_weekends {
                                step_cost += w.complete_weekends as i64 * scale;
                            }

                            let next_mode = layout.mode_off(next_os as usize);
                            let n_idx = layout.encode(next_mode, 0, wend, assign);
                            if step_cost < scratch.dp[next_base + n_idx] {
                                scratch.dp[next_base + n_idx] = step_cost;
                                scratch.parent[next_base + n_idx] = (s_idx as u64) << 8;
                                active_next[(assign * nw1 + wend) * 2] = true;
                            }
                        }

                        // Actions 1..=num_shifts: Work Shift `s`
                        if assign < layout.max_assign_cap {
                            for s in 0..prob.num_shifts {
                                if req_s_today.map_or(false, |rs| rs as usize != s) {
                                    continue;
                                }
                                let ds_idx = d * prob.num_shifts + s;
                                if scratch.chosen_skill[ds_idx] == u8::MAX {
                                    continue;
                                }
                                if ws > 0 {
                                    if let Some(ps) = prev_shift {
                                        if prob.is_forbidden(ps as usize, s) {
                                            continue;
                                        }
                                    }
                                }

                                let mut step_cost = cur_cost
                                    + prob.pref_penalty[prob.pref_idx(nurse_idx, d, s)] as i64
                                        * scale
                                    + scratch.slot_reward[ds_idx];

                                if os > 0 && os < contract.min_off {
                                    step_cost += (contract.min_off - os) as i64
                                        * w.consecutive_days_off as i64
                                        * scale;
                                }

                                let next_ws = ws + 1;
                                if next_ws > contract.max_work {
                                    step_cost += w.consecutive_working_days as i64 * scale;
                                }

                                let next_ss = if ws > 0 && prev_shift == Some(s as u8) {
                                    let ns = ss + 1;
                                    if ns > prob.shift_max_cons[s] {
                                        step_cost += w.consecutive_shift_days as i64 * scale;
                                    }
                                    ns
                                } else {
                                    if ws > 0 {
                                        if let Some(ps) = prev_shift {
                                            let ps_idx = ps as usize;
                                            if ss < prob.shift_min_cons[ps_idx] {
                                                step_cost += (prob.shift_min_cons[ps_idx] - ss)
                                                    as i64
                                                    * w.consecutive_shift_days as i64
                                                    * scale;
                                            }
                                        }
                                    }
                                    if 1 > prob.shift_max_cons[s] {
                                        step_cost += w.consecutive_shift_days as i64 * scale;
                                    }
                                    1
                                };

                                let (next_sat, next_wend) = if dow == 5 {
                                    (1, (wend + 1).min(prob.num_weeks))
                                } else if dow == 6 {
                                    if sat == 1 {
                                        (0, wend)
                                    } else {
                                        if contract.complete_weekends {
                                            step_cost += w.complete_weekends as i64 * scale;
                                        }
                                        (0, (wend + 1).min(prob.num_weeks))
                                    }
                                } else {
                                    (0, wend)
                                };

                                let next_mode =
                                    layout.mode_work(next_ws as usize, s, next_ss as usize);
                                let n_idx =
                                    layout.encode(next_mode, next_sat, next_wend, assign + 1);
                                if step_cost < scratch.dp[next_base + n_idx] {
                                    scratch.dp[next_base + n_idx] = step_cost;
                                    scratch.parent[next_base + n_idx] =
                                        ((s_idx as u64) << 8) | ((s as u64) + 1);
                                    active_next[((assign + 1) * nw1 + next_wend) * 2 + next_sat] =
                                        true;
                                }
                            }
                        }
                    }
                }
            }
        }
        std::mem::swap(&mut active_curr, &mut active_next);
        active_next.fill(false);
    }

    // 4. Evaluate terminal S1 (total assignments) and S7 (max working weekends)
    // Collect best mode per distinct `(assign, wend)` endpoint for Pareto diversity.
    let final_base = prob.total_days * layout.stride_day;
    let mut pareto_endpoints: Vec<(i64, usize)> = Vec::new();

    for assign in 0..=layout.max_assign_cap {
        let tot_a = hist.init_assignments + assign as u16;
        let s1_pen = if tot_a < contract.min_assignments {
            (contract.min_assignments - tot_a) as i64 * w.assignments as i64 * scale
        } else if tot_a > contract.max_assignments {
            let prev_ex = hist.init_assignments.saturating_sub(contract.max_assignments);
            let new_ex = tot_a - contract.max_assignments;
            new_ex.saturating_sub(prev_ex) as i64 * w.assignments as i64 * scale
        } else {
            0
        };

        for wend in 0..=prob.num_weeks {
            let tot_w = hist.init_working_weekends + wend as u16;
            let s7_pen = if tot_w > contract.max_working_weekends {
                let prev_ex = hist
                    .init_working_weekends
                    .saturating_sub(contract.max_working_weekends);
                let new_ex = tot_w - contract.max_working_weekends;
                new_ex.saturating_sub(prev_ex) as i64 * w.max_working_weekends as i64 * scale
            } else {
                0
            };

            let mut best_aw_cost = DP_INF;
            let mut best_aw_idx = usize::MAX;
            for mode in 0..layout.num_modes {
                let s_idx = layout.encode(mode, 0, wend, assign);
                let path_cost = scratch.dp[final_base + s_idx];
                if path_cost < DP_INF / 2 {
                    let total = path_cost + s1_pen + s7_pen;
                    if total < best_aw_cost {
                        best_aw_cost = total;
                        best_aw_idx = s_idx;
                    }
                }
            }
            if best_aw_idx != usize::MAX {
                pareto_endpoints.push((best_aw_cost, best_aw_idx));
            }
        }
    }

    if pareto_endpoints.is_empty() {
        return Vec::new();
    }

    pareto_endpoints.sort_by_key(|&(cost, _)| cost);
    let best_cost = pareto_endpoints[0].0;
    let cutoff_slack = ((prob.total_days as i64 * 85) / 28).max(85);
    let cost_cutoff = best_cost.saturating_add(cutoff_slack * scale);

    let mut results = Vec::with_capacity(max_pareto.min(pareto_endpoints.len()));
    for (idx, &(cost, final_idx)) in pareto_endpoints.iter().enumerate() {
        if idx >= max_pareto || (idx > 0 && cost > cost_cutoff) {
            break;
        }
        let mut out = vec![None; prob.total_days];
        let mut cur_idx = final_idx;
        for d in (0..prob.total_days).rev() {
            let packed = scratch.parent[(d + 1) * layout.stride_day + cur_idx];
            let prev_idx = (packed >> 8) as usize;
            let action = (packed & 0xFF) as u8;
            if action > 0 {
                let s = action - 1;
                let k = scratch.chosen_skill[d * prob.num_shifts + s as usize];
                out[d] = Some(SlotAssign { shift: s, skill: k });
            }
            cur_idx = prev_idx;
        }
        results.push(out);
    }

    results
}

/// Runs exact RCSP ruin-and-recreate on the given subset `ruined` (1 or 2 nurses), solving in `order`.
fn apply_rcsp_ruin(
    state: &mut HorizonState,
    prob: &HorizonProblem,
    scratch: &mut RcspScratchHorizon,
    ruined: &[usize],
    order: &[usize],
    temp: f64,
    rng: &mut StdRng,
    strict_only: bool,
) -> (bool, i64) {
    let td = state.total_days;
    let old_total_cost = state.total_cost();
    let old_opt_cov = state.total_opt_cov_penalty;
    let mut snapshots: Vec<(usize, Vec<Option<SlotAssign>>, u32)> =
        Vec::with_capacity(ruined.len());
    let mut touched_ds: Vec<(usize, usize)> = Vec::with_capacity(ruined.len() * td);

    for &n in ruined {
        let row = state.nurse_row(n).to_vec();
        let pen = state.nurse_penalties[n];
        for d in 0..td {
            if let Some(a) = row[d] {
                let s = a.shift as usize;
                let idx = prob.req_idx(d, s, a.skill as usize);
                state.coverage[idx] -= 1;
                state.schedules[n * td + d] = None;
                touched_ds.push((d, s));
            }
        }
        snapshots.push((n, row, pen));
    }

    touched_ds.sort_unstable();
    touched_ds.dedup();

    // Rebalance remaining non-ruined workers FIRST so RCSP sees true residual min/opt capacity
    // without false `-100_000` HC2 traps from static multi-skill labels.
    let mut rebalance_undo: Vec<(usize, u8)> = Vec::new();
    for &(d, s) in &touched_ds {
        state.rebalance_day_shift_skills_tracked(prob, d, s, &mut rebalance_undo);
    }

    let jitter = if !strict_only && temp > 1.0 && rng.gen_bool(0.55) {
        Some((rng.gen::<u64>(), if temp > 6.0 { 22 } else { 10 }))
    } else {
        None
    };

    let mut failed = false;
    for &n in order {
        match solve_nurse_horizon_rcsp_jitter(n, &state.coverage, prob, scratch, jitter) {
            Some(new_sched) => {
                for d in 0..td {
                    if let Some(a) = new_sched[d] {
                        let s = a.shift as usize;
                        let idx = prob.req_idx(d, s, a.skill as usize);
                        state.coverage[idx] += 1;
                        touched_ds.push((d, s));
                    }
                    state.schedules[n * td + d] = new_sched[d];
                }
            }
            None => {
                failed = true;
                break;
            }
        }
    }

    if !failed {
        touched_ds.sort_unstable();
        touched_ds.dedup();
        for &(d, s) in &touched_ds {
            state.rebalance_day_shift_skills_tracked(prob, d, s, &mut rebalance_undo);
        }
        for idx in 0..state.coverage.len() {
            if state.coverage[idx] < prob.min_req[idx] {
                failed = true;
                break;
            }
        }
    }

    let mut new_pens: Vec<u32> = Vec::with_capacity(ruined.len());
    if !failed {
        for &n in ruined {
            match eval_nurse_horizon(n, state.nurse_row(n), prob) {
                Some(p) => new_pens.push(p),
                None => {
                    failed = true;
                    break;
                }
            }
        }
    }

    if !failed {
        let mut new_opt_cov: u32 = 0;
        let opt_w = prob.weights.optimal_coverage as u32;
        for idx in 0..state.coverage.len() {
            if state.coverage[idx] < prob.opt_req[idx] {
                new_opt_cov += (prob.opt_req[idx] - state.coverage[idx]) as u32 * opt_w;
            }
        }
        let old_sum: u32 = snapshots.iter().map(|s| s.2).sum();
        let new_sum: u32 = new_pens.iter().sum();
        let new_total_nurse = state.total_nurse_penalty - old_sum + new_sum;
        let new_total_cost = new_total_nurse + new_opt_cov;
        let delta = new_total_cost as i64 - old_total_cost as i64;

        let ok = if strict_only {
            delta < 0
        } else {
            sa_accept(delta, temp, rng)
        };
        if ok {
            for (i, &n) in ruined.iter().enumerate() {
                state.nurse_penalties[n] = new_pens[i];
            }
            state.total_nurse_penalty = new_total_nurse;
            state.total_opt_cov_penalty = new_opt_cov;
            return (true, delta);
        }
    }

    // Rollback any third-party skill relabelings in exact LIFO order first
    for (row_idx, old_skill) in rebalance_undo.into_iter().rev() {
        if let Some(mut a) = state.schedules[row_idx] {
            let d = row_idx % td;
            let cur_idx = prob.req_idx(d, a.shift as usize, a.skill as usize);
            let old_idx = prob.req_idx(d, a.shift as usize, old_skill as usize);
            state.coverage[cur_idx] -= 1;
            state.coverage[old_idx] += 1;
            a.skill = old_skill;
            state.schedules[row_idx] = Some(a);
        }
    }

    for &n in ruined {
        for d in 0..td {
            if let Some(a) = state.get(n, d) {
                let idx = prob.req_idx(d, a.shift as usize, a.skill as usize);
                state.coverage[idx] -= 1;
            }
        }
    }
    for (n, old_row, old_pen) in snapshots {
        for d in 0..td {
            if let Some(a) = old_row[d] {
                let idx = prob.req_idx(d, a.shift as usize, a.skill as usize);
                state.coverage[idx] += 1;
            }
            state.schedules[n * td + d] = old_row[d];
        }
        state.nurse_penalties[n] = old_pen;
    }
    state.total_opt_cov_penalty = old_opt_cov;
    (false, 0)
}

/// Op 5: Deficit-Aware & Multi-Order 1-Nurse / 2-Nurse 28-Day RCSP Ruin-and-Recreate.
/// - Targets both overloaded/penalized nurses AND idle nurses adjacent to `coverage < opt_req` deficits.
/// - Rebalances residual `(d, s)` skills BEFORE DP to eliminate false `min_req` lock-in.
/// - Falls back across both reconstruction orderings when the slack-first order fails or rejects.
fn op_horizon_rcsp_ruin_recreate(
    state: &mut HorizonState,
    prob: &HorizonProblem,
    scratch: &mut RcspScratchHorizon,
    temp: f64,
    rng: &mut StdRng,
) -> (bool, i64) {
    if prob.num_nurses < 2 {
        return (false, 0);
    }

    let mut seed_opt: Option<usize> = None;
    if state.total_opt_cov_penalty > 0 && rng.gen_bool(0.35) {
        for _ in 0..12 {
            let d = rng.gen_range(0..prob.total_days);
            let s = rng.gen_range(0..prob.num_shifts);
            let k = rng.gen_range(0..prob.num_skills);
            let idx = prob.req_idx(d, s, k);
            if state.coverage[idx] < prob.opt_req[idx] {
                let mut best_cand: Option<usize> = None;
                let mut best_slack = i32::MIN;
                for _ in 0..6 {
                    let cand = rng.gen_range(0..prob.num_nurses);
                    if state.get(cand, d).is_none()
                        && (prob.nurse_skills_mask[cand] & (1u32 << k)) != 0
                    {
                        let sl = nurse_assignment_slack(state, prob, cand);
                        if sl > best_slack {
                            best_slack = sl;
                            best_cand = Some(cand);
                        }
                    }
                }
                if let Some(c) = best_cand {
                    seed_opt = Some(c);
                    break;
                }
            }
        }
    }

    let seed = seed_opt.unwrap_or_else(|| {
        let mut s_pick = rng.gen_range(0..prob.num_nurses);
        let bias_overload = rng.gen_bool(0.55);
        for _ in 0..3 {
            let cand = rng.gen_range(0..prob.num_nurses);
            let better = if bias_overload {
                nurse_assignment_slack(state, prob, cand)
                    < nurse_assignment_slack(state, prob, s_pick)
                    || (nurse_assignment_slack(state, prob, cand)
                        == nurse_assignment_slack(state, prob, s_pick)
                        && state.nurse_penalties[cand] > state.nurse_penalties[s_pick])
            } else {
                state.nurse_penalties[cand] > state.nurse_penalties[s_pick]
            };
            if better {
                s_pick = cand;
            }
        }
        s_pick
    });

    // 28% single-nurse whole-horizon RCSP (fast surplus trimmer + opt filler + streak optimizer)
    if rng.gen_bool(0.28) {
        return apply_rcsp_ruin(state, prob, scratch, &[seed], &[seed], temp, rng, false);
    }

    let seed_mask = prob.nurse_skills_mask[seed];
    let mut peers: Vec<usize> = (0..prob.num_nurses)
        .filter(|&n| n != seed && (prob.nurse_skills_mask[n] & seed_mask) != 0)
        .collect();
    if peers.is_empty() {
        peers = (0..prob.num_nurses).filter(|&n| n != seed).collect();
    }

    // Score peers by temporal complementarity on a working day of `seed` + weekend/assignment slack
    let worked_count = state.nurse_row(seed).iter().filter(|a| a.is_some()).count();
    let hot_day: Option<(usize, u8)> = if worked_count > 0 {
        (0..prob.total_days)
            .filter_map(|d| state.get(seed, d).map(|a| (d, a.skill)))
            .nth(rng.gen_range(0..worked_count))
    } else {
        None
    };
    let use_comp = hot_day.is_some() && rng.gen_bool(0.50);
    let seed_wend_over = nurse_weekend_slack(state, prob, seed) < 0;
    let use_wend_sort = seed_wend_over && rng.gen_bool(0.55);
    let want_slack = nurse_assignment_slack(state, prob, seed) <= 0;
    peers.sort_by(|&a, &b| {
        if use_comp {
            let (hd, hsk) = hot_day.unwrap();
            let comp_a = state.get(a, hd).is_none()
                && (prob.nurse_skills_mask[a] & (1u32 << hsk)) != 0;
            let comp_b = state.get(b, hd).is_none()
                && (prob.nurse_skills_mask[b] & (1u32 << hsk)) != 0;
            if comp_b != comp_a {
                return comp_b.cmp(&comp_a);
            }
        }
        if use_wend_sort {
            nurse_weekend_slack(state, prob, b)
                .cmp(&nurse_weekend_slack(state, prob, a))
                .then_with(|| nurse_assignment_slack(state, prob, b).cmp(&nurse_assignment_slack(state, prob, a)))
        } else {
            let sa = nurse_assignment_slack(state, prob, a);
            let sb = nurse_assignment_slack(state, prob, b);
            if want_slack { sb.cmp(&sa) } else { sa.cmp(&sb) }
        }
    });

    if prob.num_nurses >= 5 && peers.len() >= 4 && rng.gen_bool(0.14) {
        let p1 = peers[0];
        let mut group = vec![seed, p1];
        for _ in 0..8 {
            if group.len() >= 5 {
                break;
            }
            let cand = peers[rng.gen_range(0..peers.len())];
            if !group.contains(&cand) {
                group.push(cand);
            }
        }
        if group.len() >= 4 {
            let mut order_g = group.clone();
            order_g.sort_by(|&a, &b| {
                nurse_assignment_slack(state, prob, b)
                    .cmp(&nurse_assignment_slack(state, prob, a))
                    .then_with(|| {
                        nurse_weekend_slack(state, prob, b).cmp(&nurse_weekend_slack(state, prob, a))
                    })
            });
            return apply_rcsp_ruin(state, prob, scratch, &group, &order_g, temp, rng, false);
        }
    }

    if prob.num_nurses >= 3 && peers.len() >= 2 && rng.gen_bool(0.22) {
        let p1 = peers[rng.gen_range(0..peers.len().min(3))];
        let mut p2 = peers[rng.gen_range(0..peers.len())];
        if p2 == p1 {
            p2 = peers.iter().copied().find(|&x| x != p1).unwrap_or(p1);
        }
        if p2 != p1 {
            let ruined3 = [seed, p1, p2];
            let mut order3 = ruined3;
            order3.sort_by(|&a, &b| {
                nurse_assignment_slack(state, prob, b)
                    .cmp(&nurse_assignment_slack(state, prob, a))
                    .then_with(|| {
                        prob.nurse_skills_mask[a]
                            .count_ones()
                            .cmp(&prob.nurse_skills_mask[b].count_ones())
                    })
            });
            return apply_rcsp_ruin(state, prob, scratch, &ruined3, &order3, temp, rng, false);
        }
    }

    // Bias 80% directly toward highest-slack / weekend-slack / overloaded-inverse overlapping peers
    let partner = if rng.gen_bool(0.80) {
        let top_k = peers.len().min(4);
        peers[rng.gen_range(0..top_k)]
    } else {
        peers[rng.gen_range(0..peers.len())]
    };

    let ruined = [seed, partner];
    let mut order_a = ruined;
    order_a.sort_by(|&a, &b| {
        nurse_assignment_slack(state, prob, b)
            .cmp(&nurse_assignment_slack(state, prob, a))
            .then_with(|| nurse_weekend_slack(state, prob, b).cmp(&nurse_weekend_slack(state, prob, a)))
            .then_with(|| {
                prob.nurse_skills_mask[a]
                    .count_ones()
                    .cmp(&prob.nurse_skills_mask[b].count_ones())
            })
    });

    let res = apply_rcsp_ruin(state, prob, scratch, &ruined, &order_a, temp, rng, false);
    if res.0 || !rng.gen_bool(0.35) {
        return res;
    }

    let order_b = [order_a[1], order_a[0]];
    apply_rcsp_ruin(state, prob, scratch, &ruined, &order_b, temp, rng, false)
}

/// Deterministic sweep moving contiguous work blocks from penalized nurses onto compatible idle peers
/// or deleting pure surplus work blocks (`delta < 0`).
fn polish_streak_transfers_and_trims(state: &mut HorizonState, prob: &HorizonProblem) -> bool {
    let mut dummy_rng = StdRng::seed_from_u64(0);
    let td = state.total_days;
    let mut improved = false;

    for u in 0..prob.num_nurses {
        if state.nurse_penalties[u] == 0 {
            continue;
        }
        let mut d = 0usize;
        while d < td {
            if state.get(u, d).is_none() {
                d += 1;
                continue;
            }
            let l = d;
            while d + 1 < td && state.get(u, d + 1).is_some() {
                d += 1;
            }
            let r = d;
            d += 1;

            let mut moved = false;
            // Try transferring `[l..=r]` onto any compatible idle peer (prioritizing positive slack)
            for pass_slack in [true, false] {
                for v in 0..prob.num_nurses {
                    if v == u {
                        continue;
                    }
                    let slack_ok = nurse_assignment_slack(state, prob, v) > 0;
                    if slack_ok != pass_slack {
                        continue;
                    }
                    let (acc, _) =
                        try_transfer_streak(state, prob, u, v, l, r, 0.0, &mut dummy_rng, true);
                    if acc {
                        improved = true;
                        moved = true;
                        break;
                    }
                }
                if moved {
                    break;
                }
            }
            if !moved {
                let (acc, _) = try_trim_streak(state, prob, u, l, r, 0.0, &mut dummy_rng, true);
                if acc {
                    improved = true;
                } else {
                    // Also try trimming 1-day / 2-day endpoints of the streak (e.g. surplus Friday/Monday)
                    let mut trimmed_sub = false;
                    if r > l {
                        for (sl, sr) in [
                            (l, l),
                            (r, r),
                            (l, (l + 1).min(r)),
                            (r.saturating_sub(1).max(l), r),
                        ] {
                            let (s_acc, _) =
                                try_trim_streak(state, prob, u, sl, sr, 0.0, &mut dummy_rng, true);
                            if s_acc {
                                improved = true;
                                trimmed_sub = true;
                                break;
                            }
                        }
                    }
                    if !trimmed_sub {
                        for sd in [-1isize, 1, -2, 2] {
                            let (s_acc, _) = try_slide_block(
                                state,
                                prob,
                                u,
                                l,
                                r,
                                sd,
                                0.0,
                                &mut dummy_rng,
                                true,
                            );
                            if s_acc {
                                improved = true;
                                break;
                            }
                        }
                    }
                }
            }
        }
        // Composite S1_over + S6_wend weekend drop (`[Sat, Sun]`) on penalized nurses
        for w in 0..prob.num_weeks {
            let sat = 7 * w + 5;
            let sun = 7 * w + 6;
            if sun < td && state.get(u, sat).is_some() && state.get(u, sun).is_some() {
                let (w_acc, _) =
                    try_trim_streak(state, prob, u, sat, sun, 0.0, &mut dummy_rng, true);
                if w_acc {
                    improved = true;
                }
            }
        }
    }
    improved
}

/// Deterministic post-SA local search polish across all weeks and borders (`T = 0`).
pub fn polish_horizon_deterministic(state: &mut HorizonState, prob: &HorizonProblem) {
    let mut dummy_rng = StdRng::seed_from_u64(0);
    let td = state.total_days;

    // 1. Optimal skill relabeling everywhere
    for d in 0..td {
        for s in 0..prob.num_shifts {
            state.rebalance_day_shift_skills(prob, d, s);
        }
    }

    // 2. Deterministic single-day, weekend, contiguous streak transfer/trim/slide & single-slot sweeps
    for _pass in 0..2 {
        let mut improved = false;
        for grp in &prob.skill_groups {
            for i in 0..grp.len().saturating_sub(1) {
                for j in (i + 1)..grp.len() {
                    let u = grp[i];
                    let v = grp[j];
                    for d in 0..td {
                        let (acc, _) =
                            try_swap_day_indices(state, prob, u, v, &[d], 0.0, &mut dummy_rng);
                        if acc {
                            improved = true;
                        }
                    }
                    for w in 0..prob.num_weeks {
                        let (acc, _) = try_swap_day_indices(
                            state,
                            prob,
                            u,
                            v,
                            &[7 * w + 5, 7 * w + 6],
                            0.0,
                            &mut dummy_rng,
                        );
                        if acc {
                            improved = true;
                        }
                    }
                }
            }
        }
        // Cross-skill 1-day swaps from penalized nurses to compatible peers
        for u in 0..prob.num_nurses {
            if state.nurse_penalties[u] == 0 {
                continue;
            }
            let mask_u = prob.nurse_skills_mask[u];
            for v in 0..prob.num_nurses {
                if v == u || prob.nurse_skills_mask[v] == mask_u {
                    continue;
                }
                for d in 0..td {
                    let su = state.get(u, d);
                    let sv = state.get(v, d);
                    if su == sv {
                        continue;
                    }
                    let u_ok = sv.map_or(true, |b| (mask_u & (1u32 << b.skill)) != 0);
                    let v_ok =
                        su.map_or(true, |a| (prob.nurse_skills_mask[v] & (1u32 << a.skill)) != 0);
                    if u_ok && v_ok {
                        let (acc, delta) =
                            try_swap_day_indices(state, prob, u, v, &[d], 0.0, &mut dummy_rng);
                        if acc && delta < 0 {
                            improved = true;
                        }
                    }
                }
            }
        }
        if polish_streak_transfers_and_trims(state, prob) {
            improved = true;
        }
        // Trim pure surplus that reduces nurse penalty & fill opt deficits that reduce total penalty
        for d in 0..td {
            for n in 0..prob.num_nurses {
                if let Some(a) = state.get(n, d) {
                    let idx = prob.req_idx(d, a.shift as usize, a.skill as usize);
                    if state.coverage[idx] > prob.opt_req[idx]
                        && state.coverage[idx] > prob.min_req[idx]
                    {
                        if let Some((delta, new_p, cov_d)) =
                            state.try_single_slot_delta(n, d, None, prob)
                        {
                            if delta < 0 {
                                state.apply_single_slot(n, d, None, new_p, cov_d, prob);
                                improved = true;
                            }
                        }
                    }
                } else {
                    for s in 0..prob.num_shifts {
                        for k in 0..prob.num_skills {
                            if (prob.nurse_skills_mask[n] & (1u32 << k)) == 0 {
                                continue;
                            }
                            let idx = prob.req_idx(d, s, k);
                            if state.coverage[idx] < prob.opt_req[idx] {
                                let assign = Some(SlotAssign {
                                    shift: s as u8,
                                    skill: k as u8,
                                });
                                if let Some((delta, new_p, cov_d)) =
                                    state.try_single_slot_delta(n, d, assign, prob)
                                {
                                    if delta < 0 {
                                        state.apply_single_slot(n, d, assign, new_p, cov_d, prob);
                                        improved = true;
                                        break;
                                    }
                                }
                            }
                        }
                        if state.get(n, d).is_some() {
                            break;
                        }
                    }
                }
            }
        }
        if !improved {
            break;
        }
    }

    // Same-day cross-shift switch (`(n, d, s1) -> (n, d, s2)` for penalized nurses to cure isolated shift stubs & S4/S8)
    for n in 0..prob.num_nurses {
        if state.nurse_penalties[n] == 0 {
            continue;
        }
        for d in 0..td {
            let Some(old_a) = state.get(n, d) else {
                continue;
            };
            let s1 = old_a.shift as usize;
            let k1 = old_a.skill as usize;
            let idx1 = prob.req_idx(d, s1, k1);
            if state.coverage[idx1] <= prob.min_req[idx1] {
                continue;
            }
            for s2 in 0..prob.num_shifts {
                if s2 == s1 {
                    continue;
                }
                for k2 in 0..prob.num_skills {
                    if (prob.nurse_skills_mask[n] & (1u32 << k2)) == 0 {
                        continue;
                    }
                    let new_assign = Some(SlotAssign {
                        shift: s2 as u8,
                        skill: k2 as u8,
                    });
                    if let Some((delta, new_p, cov_d)) =
                        state.try_single_slot_delta(n, d, new_assign, prob)
                    {
                        if delta < 0 {
                            state.apply_single_slot(n, d, new_assign, new_p, cov_d, prob);
                            break;
                        }
                    }
                }
            }
        }
    }

    // 3. Deterministic 1-nurse RCSP sweep on every penalized or slack nurse (`T=0`),
    //    then targeted `(under-max, over-max)` 2-nurse RCSP pairs to absorb remaining excess into FullTime headroom.
    let mut scratch = RcspScratchHorizon::new(prob.total_days, prob.num_shifts);
    for n in 0..prob.num_nurses {
        if state.nurse_penalties[n] > 0 || nurse_assignment_slack(state, prob, n) != 0 {
            let _ = apply_rcsp_ruin(state, prob, &mut scratch, &[n], &[n], 0.0, &mut dummy_rng, true);
        }
    }
    for u in 0..prob.num_nurses {
        if nurse_assignment_slack(state, prob, u) <= 0 {
            continue;
        }
        let mask_u = prob.nurse_skills_mask[u];
        let mut over_peers: Vec<usize> = (0..prob.num_nurses)
            .filter(|&v| {
                v != u
                    && (prob.nurse_skills_mask[v] & mask_u) != 0
                    && nurse_assignment_slack(state, prob, v) < 0
            })
            .collect();
        over_peers.sort_by(|&a, &b| {
            let same_a = prob.nurse_skills_mask[a] == mask_u;
            let same_b = prob.nurse_skills_mask[b] == mask_u;
            same_b
                .cmp(&same_a)
                .then_with(|| nurse_assignment_slack(state, prob, a).cmp(&nurse_assignment_slack(state, prob, b)))
        });
        for v in over_peers.into_iter().take(2) {
            if nurse_assignment_slack(state, prob, u) <= 0 {
                break;
            }
            let _ = apply_rcsp_ruin(
                state,
                prob,
                &mut scratch,
                &[u, v],
                &[u, v],
                0.0,
                &mut dummy_rng,
                true,
            );
        }
    }
    let _ = polish_streak_transfers_and_trims(state, prob);
}

/// Op 5: Cross-Contract Asymmetric Block Handoff (`S1_over` `C1-C3` -> slack `FullTime` `C0`).
/// Drops a `1..=4` day contiguous block `[d1..=d2]` from an overloaded nurse `u`, dropping
/// `coverage > opt_req` surplus days directly and handing tight days to slack `C0` peers `v`
/// already working adjacent days (`d-1` or `d+1`) in one atomic SA step.
fn op_cross_contract_block_handoff(
    state: &mut HorizonState,
    prob: &HorizonProblem,
    temp: f64,
    rng: &mut StdRng,
) -> (bool, i64) {
    let td = prob.total_days;
    if prob.num_nurses < 2 {
        return (false, 0);
    }

    let mut u_opt: Option<usize> = None;
    let mut best_sl = 0i32;
    for _ in 0..8 {
        let cand = rng.gen_range(0..prob.num_nurses);
        let sl = nurse_assignment_slack(state, prob, cand);
        if sl < best_sl {
            best_sl = sl;
            u_opt = Some(cand);
        }
    }
    let Some(u) = u_opt else {
        return (false, 0);
    };

    let d0 = rng.gen_range(0..td);
    let Some(d_start) = (0..td)
        .map(|off| (d0 + off) % td)
        .find(|&d| state.get(u, d).is_some())
    else {
        return (false, 0);
    };

    let mut l = d_start;
    while l > 0 && state.get(u, l - 1).is_some() {
        l -= 1;
    }
    let mut r = d_start;
    while r + 1 < td && state.get(u, r + 1).is_some() {
        r += 1;
    }

    let len = (r - l + 1).min(4);
    let (d1, d2) = if r - l + 1 <= 4 {
        (l, r)
    } else if rng.gen_bool(0.5) {
        (l, l + len - 1)
    } else {
        (r + 1 - len, r)
    };
    let span = d2 - d1 + 1;

    // Match each non-surplus day in [d1..=d2] to a slack nurse `v` (preferring C0 adjacent workers)
    let mut saved_u: [Option<SlotAssign>; 4] = [None; 4];
    let mut day_absorber: [Option<usize>; 4] = [None; 4];
    let mut unique_absorbers: Vec<usize> = Vec::with_capacity(4);
    let mut surplus_drop_indices: Vec<usize> = Vec::with_capacity(4);

    for off in 0..span {
        let d = d1 + off;
        let a = state.get(u, d).unwrap();
        saved_u[off] = Some(a);
        let idx = prob.req_idx(d, a.shift as usize, a.skill as usize);
        if state.coverage[idx] > prob.opt_req[idx] && state.coverage[idx] > prob.min_req[idx] {
            surplus_drop_indices.push(idx);
            continue;
        }
        // First check if an already-selected absorber can also take day `d`
        let skill_bit = 1u32 << (a.skill as usize);
        let mut picked_v = unique_absorbers.iter().copied().find(|&v| {
            state.get(v, d).is_none()
                && (prob.nurse_skills_mask[v] & skill_bit) != 0
                && (nurse_assignment_slack(state, prob, v)
                    > day_absorber.iter().filter(|&&x| x == Some(v)).count() as i32)
        });
        if picked_v.is_none() {
            let mut best_score = i32::MIN;
            let start_v = rng.gen_range(0..prob.num_nurses);
            for step in 0..prob.num_nurses.min(28) {
                let v = (start_v + step) % prob.num_nurses;
                if v == u || state.get(v, d).is_some() || (prob.nurse_skills_mask[v] & skill_bit) == 0
                {
                    continue;
                }
                let sl = nurse_assignment_slack(state, prob, v);
                if sl <= 0 {
                    continue;
                }
                let adj = (d > 0 && state.get(v, d - 1).is_some())
                    || (d + 1 < td && state.get(v, d + 1).is_some());
                let sc = sl + if adj { 40 } else { 0 };
                if sc > best_score {
                    best_score = sc;
                    picked_v = Some(v);
                }
            }
        }
        let Some(v) = picked_v else {
            return (false, 0);
        };
        day_absorber[off] = Some(v);
        if !unique_absorbers.contains(&v) {
            unique_absorbers.push(v);
        }
    }

    // Apply temporarily and evaluate exact nurse penalties
    for off in 0..span {
        let d = d1 + off;
        state.schedules[u * td + d] = None;
        if let Some(v) = day_absorber[off] {
            state.schedules[v * td + d] = saved_u[off];
        }
    }

    let Some(new_pu) = eval_nurse_horizon(u, state.nurse_row(u), prob) else {
        for off in 0..span {
            let d = d1 + off;
            state.schedules[u * td + d] = saved_u[off];
            if let Some(v) = day_absorber[off] {
                state.schedules[v * td + d] = None;
            }
        }
        return (false, 0);
    };

    let mut total_delta: i64 = new_pu as i64 - state.nurse_penalties[u] as i64;
    let mut new_pv_list: Vec<(usize, u32)> = Vec::with_capacity(unique_absorbers.len());
    let mut extra_cov_changes: Vec<(usize, i32)> = Vec::new();
    let mut opt_cov_delta: i64 = 0;
    let opt_w = prob.weights.optimal_coverage as i64;
    let mut valid = true;

    for &v in &unique_absorbers {
        if let Some(npv) = eval_nurse_horizon(v, state.nurse_row(v), prob) {
            total_delta += npv as i64 - state.nurse_penalties[v] as i64;
            new_pv_list.push((v, npv));
        } else {
            // Fallback: try substituting any legal shift `s_v` on a day `v` absorbed
            // (preserving `HC3` succession and `shift_max_cons[s]`) when `u`'s slot > min_req.
            let mut best_sub: Option<(usize, SlotAssign, u32, usize, usize, i64)> = None;
            for off in 0..span {
                if day_absorber[off] != Some(v) {
                    continue;
                }
                let d = d1 + off;
                let orig = saved_u[off].unwrap();
                let u_idx = prob.req_idx(d, orig.shift as usize, orig.skill as usize);
                if state.coverage[u_idx] <= prob.min_req[u_idx] {
                    continue;
                }
                let u_cov_d = if state.coverage[u_idx] <= prob.opt_req[u_idx] {
                    opt_w
                } else {
                    0
                };
                for s_v in 0..prob.num_shifts {
                    if s_v == orig.shift as usize {
                        continue;
                    }
                    let alt = SlotAssign {
                        shift: s_v as u8,
                        skill: orig.skill,
                    };
                    state.schedules[v * td + d] = Some(alt);
                    if let Some(npv) = eval_nurse_horizon(v, state.nurse_row(v), prob) {
                        let v_idx = prob.req_idx(d, s_v, orig.skill as usize);
                        let v_cov_d = if state.coverage[v_idx] < prob.opt_req[v_idx] {
                            -opt_w
                        } else {
                            0
                        };
                        let n_d = npv as i64 - state.nurse_penalties[v] as i64;
                        let tot = n_d + u_cov_d + v_cov_d;
                        if best_sub.map_or(true, |b| tot < b.5) {
                            best_sub = Some((d, alt, npv, u_idx, v_idx, tot));
                        }
                    }
                    state.schedules[v * td + d] = Some(orig);
                }
                if best_sub.is_some() {
                    break;
                }
            }
            if let Some((d, alt, npv, u_idx, v_idx, tot)) = best_sub {
                state.schedules[v * td + d] = Some(alt);
                total_delta += tot;
                opt_cov_delta += tot - (npv as i64 - state.nurse_penalties[v] as i64);
                extra_cov_changes.push((u_idx, -1));
                extra_cov_changes.push((v_idx, 1));
                new_pv_list.push((v, npv));
            } else {
                valid = false;
                break;
            }
        }
    }

    if valid && sa_accept(total_delta, temp, rng) {
        state.nurse_penalties[u] = new_pu;
        for (v, npv) in new_pv_list {
            state.nurse_penalties[v] = npv;
        }
        state.total_nurse_penalty =
            (state.total_nurse_penalty as i64 + (total_delta - opt_cov_delta)) as u32;
        state.total_opt_cov_penalty =
            (state.total_opt_cov_penalty as i64 + opt_cov_delta) as u32;
        for idx in surplus_drop_indices {
            state.coverage[idx] -= 1;
        }
        for (idx, diff) in extra_cov_changes {
            state.coverage[idx] = (state.coverage[idx] as i32 + diff) as u16;
        }
        (true, total_delta)
    } else {
        for off in 0..span {
            let d = d1 + off;
            state.schedules[u * td + d] = saved_u[off];
            if let Some(v) = day_absorber[off] {
                state.schedules[v * td + d] = None;
            }
        }
        (false, 0)
    }
}

/// Op 8: Whole-Block Surplus Drop (`S1_over` `C1–C3` nurses).
/// Drops an entire contiguous work block `[d1..=d2]` (or `[Sat, Sun]` pair) from an `S1_over`
/// nurse whenever `coverage > min_req` across `[d1..=d2]` and the total nurse savings
/// (`S1_over` + `S6`/`S4`/`S2`) justifies any `S8` optimal-coverage cost.
fn op_drop_surplus_block(
    state: &mut HorizonState,
    prob: &HorizonProblem,
    temp: f64,
    rng: &mut StdRng,
) -> (bool, i64) {
    let td = prob.total_days;
    if prob.num_nurses == 0 || td == 0 {
        return (false, 0);
    }

    let mut u_opt: Option<usize> = None;
    let mut best_sl = 0i32;
    for _ in 0..8 {
        let cand = rng.gen_range(0..prob.num_nurses);
        let sl = nurse_assignment_slack(state, prob, cand);
        if sl < best_sl {
            best_sl = sl;
            u_opt = Some(cand);
        }
    }
    let Some(u) = u_opt else {
        return (false, 0);
    };

    let mut candidates: Vec<(usize, usize)> = Vec::with_capacity(12);
    let mut d = 0;
    while d < td {
        if state.get(u, d).is_some() {
            let l = d;
            while d + 1 < td && state.get(u, d + 1).is_some() {
                d += 1;
            }
            candidates.push((l, d));
        }
        d += 1;
    }
    for w in 0..prob.num_weeks {
        let sat = 7 * w + 5;
        let sun = 7 * w + 6;
        if sun < td && state.get(u, sat).is_some() && state.get(u, sun).is_some() {
            candidates.push((sat, sun));
        }
    }
    if candidates.is_empty() {
        return (false, 0);
    }

    let opt_w = prob.weights.optimal_coverage;
    let mut best_pair: Option<(usize, usize)> = None;
    let mut best_delta = i64::MAX;

    for &(d1, d2) in &candidates {
        if d2 - d1 + 1 > 32 {
            continue;
        }
        let mut min_ok = true;
        let mut cov_delta: i32 = 0;
        for day in d1..=d2 {
            let a = state.get(u, day).unwrap();
            let idx = prob.req_idx(day, a.shift as usize, a.skill as usize);
            let cur = state.coverage[idx];
            if cur <= prob.min_req[idx] {
                min_ok = false;
                break;
            }
            if cur <= prob.opt_req[idx] {
                cov_delta += opt_w;
            }
        }
        if !min_ok {
            continue;
        }

        let mut saved: [Option<SlotAssign>; 32] = [None; 32];
        for (off, day) in (d1..=d2).enumerate() {
            saved[off] = state.schedules[u * td + day];
            state.schedules[u * td + day] = None;
        }
        if let Some(new_pu) = eval_nurse_horizon(u, state.nurse_row(u), prob) {
            let delta = (new_pu as i64 - state.nurse_penalties[u] as i64) + cov_delta as i64;
            if delta < best_delta {
                best_delta = delta;
                best_pair = Some((d1, d2));
            }
        }
        for (off, day) in (d1..=d2).enumerate() {
            state.schedules[u * td + day] = saved[off];
        }
    }

    if let Some((d1, d2)) = best_pair {
        try_trim_streak(state, prob, u, d1, d2, temp, rng, false)
    } else {
        (false, 0)
    }
}

/// Op 6: Violation-Directed Peer Scan (`S5` half-weekends, `S4` preference violations, `S2` streak edges).
/// Picks a penalized nurse `u` and an active violation day `d`, then scans compatible peers `v`
/// on `d` (or `[Sat, Sun]`) for the lowest-delta swap instead of uniform random sampling.
fn op_targeted_violation_repair(
    state: &mut HorizonState,
    prob: &HorizonProblem,
    temp: f64,
    rng: &mut StdRng,
) -> (bool, i64) {
    let td = prob.total_days;
    if prob.num_nurses < 2 {
        return (false, 0);
    }

    let mut u_opt = None;
    let mut best_p = 0u32;
    for _ in 0..8 {
        let cand = rng.gen_range(0..prob.num_nurses);
        if state.nurse_penalties[cand] > best_p {
            best_p = state.nurse_penalties[cand];
            u_opt = Some(cand);
        }
    }
    let Some(u) = u_opt else {
        return (false, 0);
    };

    // Locate an active violation hotspot day on nurse `u`
    let c = &prob.contracts[prob.nurse_contract[u]];
    let mut hotspot: Option<usize> = None;
    if c.complete_weekends {
        for w in 0..prob.num_weeks {
            let sat = w * 7 + 5;
            let sun = w * 7 + 6;
            if sun < td && (state.get(u, sat).is_some() ^ state.get(u, sun).is_some()) {
                hotspot = Some(if state.get(u, sat).is_some() { sat } else { sun });
                break;
            }
        }
    }
    if hotspot.is_none() {
        let start_d = rng.gen_range(0..td);
        for off in 0..td {
            let d = (start_d + off) % td;
            if let Some(a) = state.get(u, d) {
                if prob.pref_penalty[prob.pref_idx(u, d, a.shift as usize)] > 0 {
                    hotspot = Some(d);
                    break;
                }
            }
        }
    }
    if hotspot.is_none() {
        let start_d = rng.gen_range(0..td);
        for off in 0..td {
            let d = (start_d + off) % td;
            if state.get(u, d).is_some()
                && ((d == 0 || state.get(u, d - 1).is_none())
                    || (d + 1 == td || state.get(u, d + 1).is_none()))
            {
                hotspot = Some(d);
                break;
            }
        }
    }
    let Some(d) = hotspot else {
        return (false, 0);
    };

    // Scan up to 24 peers on day `d` for the minimum-delta compatible swap
    let su = state.get(u, d);
    let mask_u = prob.nurse_skills_mask[u];
    let mut best_v: Option<usize> = None;
    let mut best_delta = i64::MAX;
    let start_v = rng.gen_range(0..prob.num_nurses);

    for step in 0..prob.num_nurses.min(24) {
        let v = (start_v + step) % prob.num_nurses;
        if v == u {
            continue;
        }
        let sv = state.get(v, d);
        if su == sv {
            continue;
        }
        let u_ok = sv.map_or(true, |b| (mask_u & (1u32 << b.skill)) != 0);
        let v_ok = su.map_or(true, |a| (prob.nurse_skills_mask[v] & (1u32 << a.skill)) != 0);
        if !u_ok || !v_ok {
            continue;
        }
        state.schedules[u * td + d] = sv;
        state.schedules[v * td + d] = su;
        let eval_res = eval_nurse_horizon(u, state.nurse_row(u), prob)
            .and_then(|pu| eval_nurse_horizon(v, state.nurse_row(v), prob).map(|pv| (pu, pv)));
        state.schedules[u * td + d] = su;
        state.schedules[v * td + d] = sv;

        if let Some((pu, pv)) = eval_res {
            let delta = (pu as i64 - state.nurse_penalties[u] as i64)
                + (pv as i64 - state.nurse_penalties[v] as i64);
            if delta < best_delta {
                best_delta = delta;
                best_v = Some(v);
            }
        }
    }

    if let Some(v) = best_v {
        try_swap_day_indices_checked(state, prob, u, v, &[d], temp, rng)
    } else {
        (false, 0)
    }
}

/// Runs one ALNS/SA cooling wave on `state` until `deadline` is reached, optionally capturing
/// trajectory elite snapshots at `45%`, `75%`, and major global-best milestones.
fn run_alns_wave(
    prob: &HorizonProblem,
    state: &mut HorizonState,
    alns: &mut HorizonAlns,
    scratch: &mut RcspScratchHorizon,
    rng: &mut StdRng,
    t_init: f64,
    t_min: f64,
    wave_budget_ms: u64,
    mut snapshots: Option<&mut Vec<HorizonState>>,
) {
    let mut best_state = state.clone();
    let mut best_cost = state.total_cost();
    let mut last_snap_cost = best_cost;
    let mut snap45 = false;
    let mut snap75 = false;
    let start = std::time::Instant::now();
    let log_ratio = (t_min / t_init).ln();
    let mut iter: u64 = 0;

    loop {
        if (iter & 15) == 0 && start.elapsed().as_millis() as u64 >= wave_budget_ms {
            break;
        }
        let progress =
            ((start.elapsed().as_secs_f64() * 1000.0) / wave_budget_ms.max(1) as f64).clamp(0.0, 1.0);
        if let Some(ref mut snaps) = snapshots {
            if progress >= 0.35 && !snap45 {
                snap45 = true;
                snaps.push(best_state.clone());
            } else if progress >= 0.65 && !snap75 {
                snap75 = true;
                snaps.push(best_state.clone());
            }
        }
        let temp = t_init * (log_ratio * progress).exp();

        let op = alns.select(rng);
        let batch = if op != 7 { 5 } else { 1 };
        let mut any_acc = false;
        let mut net_delta = 0i64;
        let mut any_best = false;
        for _ in 0..batch {
            let (accepted, delta) = match op {
                0 => op_cohort_week_swap(state, prob, temp, rng),
                1 => op_cross_week_weekend_transfer(state, prob, temp, rng),
                2 => op_surplus_to_deficit_reallocation(state, prob, temp, rng),
                3 => op_cross_border_and_day_swap(state, prob, temp, rng),
                4 => op_28d_block_slide(state, prob, temp, rng),
                5 => op_cross_contract_block_handoff(state, prob, temp, rng),
                6 => op_targeted_violation_repair(state, prob, temp, rng),
                7 => op_horizon_rcsp_ruin_recreate(state, prob, scratch, temp, rng),
                _ => op_drop_surplus_block(state, prob, temp, rng),
            };
            if accepted {
                any_acc = true;
                net_delta += delta;
                let cur_cost = state.total_cost();
                if cur_cost < best_cost {
                    best_cost = cur_cost;
                    best_state = state.clone();
                    any_best = true;
                    if let Some(ref mut snaps) = snapshots {
                        if cur_cost + 40 <= last_snap_cost && snaps.len() < 6 {
                            last_snap_cost = cur_cost;
                            snaps.push(best_state.clone());
                        }
                    }
                }
            }
        }
        alns.record(op, any_acc, net_delta, any_best);
        iter += 1;
    }

    *state = best_state;
}

/// Runs Stage-2 whole-horizon ALNS/SA polishing for `stage2_budget_ms` wall-clock milliseconds
/// with explicit `(t_init, t_min)` cooling bounds, returning `elites` with `elites[0]` equal to
/// the final polished best state followed by trajectory milestone snapshots.
pub fn polish_horizon_alns_with_temps(
    prob: &HorizonProblem,
    state: &mut HorizonState,
    stage2_budget_ms: u64,
    t_init: f64,
    t_min: f64,
    seed: u64,
) -> Vec<HorizonState> {
    let mut rng = StdRng::seed_from_u64(seed.wrapping_add(0x9E37_79B9_7F4A_7C15));
    let mut alns = HorizonAlns::new();
    let mut scratch = RcspScratchHorizon::new(prob.total_days, prob.num_shifts);
    let mut snapshots = Vec::with_capacity(8);

    let budget_ms = stage2_budget_ms.max(500);
    run_alns_wave(
        prob,
        state,
        &mut alns,
        &mut scratch,
        &mut rng,
        t_init,
        t_min,
        budget_ms,
        Some(&mut snapshots),
    );
    polish_horizon_deterministic(state, prob);

    let mut elites = Vec::with_capacity(snapshots.len() + 1);
    elites.push(state.clone());
    elites.extend(snapshots);
    elites
}

/// Runs Stage-2 whole-horizon ALNS/SA polishing (`20.0 -> 0.12`) for `stage2_budget_ms`
/// wall-clock milliseconds.
pub fn polish_horizon_alns_with_snapshots(
    prob: &HorizonProblem,
    state: &mut HorizonState,
    stage2_budget_ms: u64,
    seed: u64,
) -> Vec<HorizonState> {
    polish_horizon_alns_with_temps(prob, state, stage2_budget_ms, 20.0, 0.12, seed)
}

/// Phase-4 Low-Temperature Post-MIP ALNS Polish (`T = 3.5 -> 0.05`).
/// Biases operator weights toward `op_targeted_violation_repair`, `op_drop_surplus_block`,
/// `op_cross_contract_block_handoff`, and `op_horizon_rcsp_ruin_recreate` to repair
/// discrete column seams (`S2`/`S4`/`1`-day `S8`).
pub fn polish_horizon_alns_focused(
    prob: &HorizonProblem,
    state: &mut HorizonState,
    budget_ms: u64,
    seed: u64,
) -> Vec<HorizonState> {
    let mut rng = StdRng::seed_from_u64(seed.wrapping_add(0xD1B5_4A32_D192_ED03));
    let mut alns = HorizonAlns {
        weights: [900, 900, 1000, 1100, 1000, 2400, 2600, 1600, 2600],
        scores: [0; 9],
        attempts: [0; 9],
        window_iters: 0,
    };
    let mut scratch = RcspScratchHorizon::new(prob.total_days, prob.num_shifts);
    let mut snapshots = Vec::with_capacity(8);

    run_alns_wave(
        prob,
        state,
        &mut alns,
        &mut scratch,
        &mut rng,
        3.5,
        0.05,
        budget_ms.max(500),
        Some(&mut snapshots),
    );
    polish_horizon_deterministic(state, prob);

    let mut elites = Vec::with_capacity(snapshots.len() + 1);
    elites.push(state.clone());
    elites.extend(snapshots);
    elites
}

/// Step-2 Cold Seam Polish (`T = 3.0 -> 0.05`) for post-MIP boundary refinement.
pub fn polish_horizon_cold_seam(
    prob: &HorizonProblem,
    state: &mut HorizonState,
    budget_ms: u64,
    seed: u64,
) -> Vec<HorizonState> {
    let mut rng = StdRng::seed_from_u64(seed.wrapping_add(0xA24B_AED4_963E_E407));
    let mut alns = HorizonAlns {
        weights: [900, 900, 1000, 1100, 1000, 2400, 2600, 1600, 2600],
        scores: [0; 9],
        attempts: [0; 9],
        window_iters: 0,
    };
    let mut scratch = RcspScratchHorizon::new(prob.total_days, prob.num_shifts);
    let mut snapshots = Vec::with_capacity(8);

    run_alns_wave(
        prob,
        state,
        &mut alns,
        &mut scratch,
        &mut rng,
        3.0,
        0.05,
        budget_ms.max(500),
        Some(&mut snapshots),
    );
    polish_horizon_deterministic(state, prob);

    let mut elites = Vec::with_capacity(snapshots.len() + 1);
    elites.push(state.clone());
    elites.extend(snapshots);
    elites
}

/// Builds an initial `0 HC` 28-day roster in `< 80 ms` by solving `solve_nurse_horizon_rcsp`
/// sequentially from largest capacity (`FullTime` `C0`) down to `PartTime`/`HalfTime`/`20Percent`
/// (breaking ties by fewest eligible skills so specialists claim scarce slots first),
/// followed by a greedy `min_req` RCSP patch and `polish_horizon_deterministic`.
pub fn construct_fulltime_first_horizon(prob: &HorizonProblem) -> Option<HorizonState> {
    let num_n = prob.num_nurses;
    let td = prob.total_days;
    let ns = prob.num_shifts;
    let nk = prob.num_skills;
    let num_slots = td * ns * nk;

    let mut order: Vec<usize> = (0..num_n).collect();
    order.sort_by(|&a, &b| {
        let ca = &prob.contracts[prob.nurse_contract[a]];
        let cb = &prob.contracts[prob.nurse_contract[b]];
        cb.max_assignments
            .cmp(&ca.max_assignments)
            .then_with(|| {
                prob.nurse_skills_mask[a]
                    .count_ones()
                    .cmp(&prob.nurse_skills_mask[b].count_ones())
            })
            .then_with(|| a.cmp(&b))
    });

    let mut schedules = vec![None; num_n * td];
    let mut coverage = vec![0u16; num_slots];
    let mut scratch = RcspScratchHorizon::new(td, ns);

    for &n in &order {
        let row = solve_nurse_horizon_rcsp(n, &coverage, prob, &mut scratch)?;
        let base = n * td;
        for d in 0..td {
            if let Some(a) = row[d] {
                schedules[base + d] = Some(a);
                coverage[prob.req_idx(d, a.shift as usize, a.skill as usize)] += 1;
            }
        }
    }

    // Patch any remaining `min_req` deficits via RCSP on slack/compatible nurses
    for _step in 0..num_n {
        let deficit = (0..num_slots).find(|&idx| coverage[idx] < prob.min_req[idx]);
        let Some(slot_idx) = deficit else {
            break;
        };
        let k = slot_idx % nk;
        let d = (slot_idx / nk) / ns;
        let best_n = (0..num_n)
            .filter(|&n| {
                (prob.nurse_skills_mask[n] & (1u32 << k)) != 0 && schedules[n * td + d].is_none()
            })
            .max_by_key(|&n| {
                let c = &prob.contracts[prob.nurse_contract[n]];
                let worked = prob.nurse_history[n].init_assignments as i32
                    + schedules[n * td..(n + 1) * td]
                        .iter()
                        .filter(|x| x.is_some())
                        .count() as i32;
                c.max_assignments as i32 - worked
            });
        let Some(n) = best_n else {
            break;
        };
        let base = n * td;
        for day in 0..td {
            if let Some(a) = schedules[base + day] {
                coverage[prob.req_idx(day, a.shift as usize, a.skill as usize)] -= 1;
            }
        }
        if let Some(new_row) = solve_nurse_horizon_rcsp(n, &coverage, prob, &mut scratch) {
            for day in 0..td {
                schedules[base + day] = new_row[day];
                if let Some(a) = new_row[day] {
                    coverage[prob.req_idx(day, a.shift as usize, a.skill as usize)] += 1;
                }
            }
        } else {
            return None;
        }
    }

    let mut st = HorizonState {
        total_days: td,
        schedules,
        coverage,
        nurse_penalties: vec![0; num_n],
        total_nurse_penalty: 0,
        total_opt_cov_penalty: 0,
    };
    if st.recompute_totals(prob).is_err() {
        return None;
    }
    polish_horizon_deterministic(&mut st, prob);
    if st.recompute_totals(prob).is_ok() {
        Some(st)
    } else {
        None
    }
}

/// Runs Stage-2 whole-horizon ALNS/SA polishing for `stage2_budget_ms` wall-clock milliseconds.
pub fn polish_horizon_alns(
    prob: &HorizonProblem,
    state: &mut HorizonState,
    stage2_budget_ms: u64,
    seed: u64,
) {
    let _ = polish_horizon_alns_with_snapshots(prob, state, stage2_budget_ms, seed);
}

/// Reusable scratch buffers for zero-allocation exact 2-phase bipartite skill matching on `(d, s)`.
pub struct BipartiteSkillScratch {
    workers: Vec<usize>,
    slot_skills: Vec<u8>,
    match_worker: Vec<Option<usize>>,
    match_slot: Vec<Option<usize>>,
    visited: Vec<bool>,
}

impl BipartiteSkillScratch {
    pub fn new(num_nurses: usize) -> Self {
        Self {
            workers: Vec::with_capacity(num_nurses),
            slot_skills: Vec::with_capacity(num_nurses),
            match_worker: Vec::with_capacity(num_nurses),
            match_slot: Vec::with_capacity(num_nurses),
            visited: Vec::with_capacity(num_nurses),
        }
    }
}

fn bip_dfs_aug(
    u: usize,
    workers: &[usize],
    slot_skills: &[u8],
    slot_limit: usize,
    skills_mask: &[u32],
    match_worker: &mut [Option<usize>],
    match_slot: &mut [Option<usize>],
    visited: &mut [bool],
) -> bool {
    let mask = skills_mask[workers[u]];
    for v in 0..slot_limit {
        if visited[v] || (mask & (1u32 << slot_skills[v])) == 0 {
            continue;
        }
        visited[v] = true;
        if match_slot[v].is_none()
            || bip_dfs_aug(
                match_slot[v].unwrap(),
                workers,
                slot_skills,
                slot_limit,
                skills_mask,
                match_worker,
                match_slot,
                visited,
            )
        {
            match_slot[v] = Some(u);
            match_worker[u] = Some(v);
            return true;
        }
    }
    false
}

/// Zero-allocation exact 2-phase augmenting-path bipartite skill matching for `(d, s)`.
/// Maximizes `min_req` cardinality first (`None` if `HC2` infeasible), then augments unmatched
/// workers into `opt_req` slots. Updates `state.schedules`, `state.coverage`, and
/// `state.total_opt_cov_penalty`, logging changed skills to `undo_skills` if provided.
pub fn reassign_day_shift_skills_exact(
    state: &mut HorizonState,
    prob: &HorizonProblem,
    d: usize,
    s: usize,
    scratch: &mut BipartiteSkillScratch,
    mut undo_skills: Option<&mut Vec<(usize, u8)>>,
) -> Option<i32> {
    let td = state.total_days;
    let ns = prob.num_shifts;
    let nk = prob.num_skills;
    let base = (d * ns + s) * nk;

    scratch.workers.clear();
    for n in 0..prob.num_nurses {
        if let Some(a) = state.schedules[n * td + d] {
            if a.shift as usize == s {
                scratch.workers.push(n);
            }
        }
    }

    scratch.slot_skills.clear();
    for k in 0..nk {
        let m_req = prob.min_req[base + k] as usize;
        for _ in 0..m_req {
            scratch.slot_skills.push(k as u8);
        }
    }
    let min_count = scratch.slot_skills.len();
    if scratch.workers.len() < min_count {
        return None;
    }
    for k in 0..nk {
        let extra_opt = prob.opt_req[base + k].saturating_sub(prob.min_req[base + k]) as usize;
        for _ in 0..extra_opt {
            scratch.slot_skills.push(k as u8);
        }
    }

    let nw = scratch.workers.len();
    let total_slots = scratch.slot_skills.len();
    scratch.match_worker.clear();
    scratch.match_worker.resize(nw, None);
    scratch.match_slot.clear();
    scratch.match_slot.resize(total_slots, None);
    scratch.visited.clear();
    scratch.visited.resize(total_slots, false);

    // Phase 1: Maximize minimum coverage strictly first
    for i in 0..nw {
        scratch.visited[..min_count].fill(false);
        let _ = bip_dfs_aug(
            i,
            &scratch.workers,
            &scratch.slot_skills,
            min_count,
            &prob.nurse_skills_mask,
            &mut scratch.match_worker,
            &mut scratch.match_slot,
            &mut scratch.visited,
        );
    }
    for j in 0..min_count {
        if scratch.match_slot[j].is_none() {
            return None;
        }
    }

    // Phase 2: Augment unmatched workers through [min_slots ++ opt_slots]
    if total_slots > min_count {
        for i in 0..nw {
            if scratch.match_worker[i].is_none() {
                scratch.visited.fill(false);
                let _ = bip_dfs_aug(
                    i,
                    &scratch.workers,
                    &scratch.slot_skills,
                    total_slots,
                    &prob.nurse_skills_mask,
                    &mut scratch.match_worker,
                    &mut scratch.match_slot,
                    &mut scratch.visited,
                );
            }
        }
    }

    let mut old_opt = 0i32;
    for k in 0..nk {
        old_opt += state.opt_cov_slot(prob, d, s, k);
        state.coverage[base + k] = 0;
    }

    for (i, &n) in scratch.workers.iter().enumerate() {
        let row_idx = n * td + d;
        let cur = state.schedules[row_idx].unwrap();
        let new_skill = if let Some(slot_idx) = scratch.match_worker[i] {
            scratch.slot_skills[slot_idx]
        } else if (prob.nurse_skills_mask[n] & (1u32 << cur.skill)) != 0 {
            cur.skill
        } else {
            prob.nurse_primary_skill[n]
        };
        if new_skill != cur.skill {
            if let Some(log) = undo_skills.as_deref_mut() {
                log.push((row_idx, cur.skill));
            }
            state.schedules[row_idx] = Some(SlotAssign {
                shift: cur.shift,
                skill: new_skill,
            });
        }
        state.coverage[base + new_skill as usize] += 1;
    }

    let mut new_opt = 0i32;
    for k in 0..nk {
        new_opt += state.opt_cov_slot(prob, d, s, k);
    }
    let delta = new_opt - old_opt;
    state.total_opt_cov_penalty = (state.total_opt_cov_penalty as i32 + delta) as u32;
    Some(delta)
}

/// Public convenience wrapper for exact `(d, s)` bipartite skill reassignment.
pub fn reassign_day_shift_skills_exact_pub(
    state: &mut HorizonState,
    prob: &HorizonProblem,
    d: usize,
    s: usize,
) -> bool {
    let mut scratch = BipartiteSkillScratch::new(prob.num_nurses);
    reassign_day_shift_skills_exact(state, prob, d, s, &mut scratch, None).is_some()
}

fn rollback_ds_coverage(
    state: &mut HorizonState,
    prob: &HorizonProblem,
    d: usize,
    s: usize,
) {
    let td = state.total_days;
    let ns = prob.num_shifts;
    let nk = prob.num_skills;
    let base = (d * ns + s) * nk;
    let mut old_opt = 0i32;
    for k in 0..nk {
        old_opt += state.opt_cov_slot(prob, d, s, k);
        state.coverage[base + k] = 0;
    }
    for n in 0..prob.num_nurses {
        if let Some(a) = state.schedules[n * td + d] {
            if a.shift as usize == s {
                state.coverage[base + a.skill as usize] += 1;
            }
        }
    }
    let mut new_opt = 0i32;
    for k in 0..nk {
        new_opt += state.opt_cov_slot(prob, d, s, k);
    }
    state.total_opt_cov_penalty = (state.total_opt_cov_penalty as i32 + (new_opt - old_opt)) as u32;
}

/// CG-Guided Multi-Nurse Block-Transfer, Multi-Skill Ripple-Swap, and 2-Nurse Coupled RCSP LNS.
/// Uses Phase-1 CG's LP workload delta `delta_n` and `ds_duals` to target `S1_over -> C0` transfers
/// and skill-chain ripples with exact bipartite matching (`0 HC` invariant throughout).
pub fn run_cg_guided_block_lns(
    prob: &HorizonProblem,
    state: &mut HorizonState,
    delta_n: &[f64],
    ds_duals: &[Vec<f64>],
    budget_ms: u64,
    seed: u64,
) -> usize {
    if budget_ms < 50 || prob.num_nurses < 2 {
        return 0;
    }
    let num_n = prob.num_nurses;
    let td = prob.total_days;
    let ns = prob.num_shifts;
    let nk = prob.num_skills;

    let mut rng = StdRng::seed_from_u64(seed.wrapping_add(0xC6A4_A793_5BD1_E995));
    let mut bip_scratch = BipartiteSkillScratch::new(num_n);
    let mut rcsp_scratch = RcspScratchHorizon::new(td, ns);

    let mut best_state = state.clone();
    let mut best_cost = state.total_cost();
    let mut improvements = 0usize;

    let mut donors: Vec<usize> = Vec::with_capacity(num_n);
    let mut receivers: Vec<usize> = Vec::with_capacity(num_n);
    let mut multi_nurses: Vec<usize> = Vec::with_capacity(num_n);
    let mut penalized: Vec<usize> = Vec::with_capacity(num_n);
    for n in 0..num_n {
        let c = &prob.contracts[prob.nurse_contract[n]];
        let worked = prob.nurse_history[n].init_assignments as usize
            + state.nurse_row(n).iter().filter(|a| a.is_some()).count();
        if delta_n.get(n).copied().unwrap_or(0.0) > 0.05 || worked > c.max_assignments as usize {
            donors.push(n);
        }
        if delta_n.get(n).copied().unwrap_or(0.0) < -0.05 || worked < c.max_assignments as usize {
            receivers.push(n);
        }
        if prob.nurse_skills_mask[n].count_ones() > 1 {
            multi_nurses.push(n);
        }
        if state.nurse_penalties[n] > 0 {
            penalized.push(n);
        }
    }

    let t_init = 15.0f64;
    let t_min = 0.1f64;
    let log_ratio = (t_min / t_init).ln();
    let start = std::time::Instant::now();

    let mut old_u: Vec<Option<SlotAssign>> = vec![None; td];
    let mut old_v: Vec<Option<SlotAssign>> = vec![None; td];
    let mut undo_skills: Vec<(usize, u8)> = Vec::with_capacity(num_n * 7);
    let mut mod_ds: Vec<(usize, usize)> = Vec::with_capacity(14);
    let mut iter: u64 = 0;

    loop {
        if (iter & 31) == 0 && start.elapsed().as_millis() as u64 >= budget_ms {
            break;
        }
        let progress = ((start.elapsed().as_secs_f64() * 1000.0) / budget_ms.max(1) as f64)
            .clamp(0.0, 1.0);
        let temp = t_init * (log_ratio * progress).exp();

        let do_rcsp = (iter % 400) == 399;
        let do_transfer = !do_rcsp && rng.gen_bool(0.5);

        if do_rcsp {
            // Move 3: 2-Nurse Coupled RCSP Ruin & Recreate
            let u = if !donors.is_empty() && rng.gen_bool(0.6) {
                donors[rng.gen_range(0..donors.len())]
            } else if !penalized.is_empty() && rng.gen_bool(0.5) {
                penalized[rng.gen_range(0..penalized.len())]
            } else {
                rng.gen_range(0..num_n)
            };
            let v = if !receivers.is_empty() && rng.gen_bool(0.6) {
                receivers[rng.gen_range(0..receivers.len())]
            } else {
                rng.gen_range(0..num_n)
            };
            if u != v {
                old_u.copy_from_slice(state.nurse_row(u));
                old_v.copy_from_slice(state.nurse_row(v));
                let saved_cov = state.coverage.clone();
                let saved_opt = state.total_opt_cov_penalty;
                let saved_pu = state.nurse_penalties[u];
                let saved_pv = state.nurse_penalties[v];
                let saved_tot_n = state.total_nurse_penalty;

                for d in 0..td {
                    if let Some(a) = old_u[d] {
                        let idx = prob.req_idx(d, a.shift as usize, a.skill as usize);
                        state.coverage[idx] = state.coverage[idx].saturating_sub(1);
                    }
                    if let Some(a) = old_v[d] {
                        let idx = prob.req_idx(d, a.shift as usize, a.skill as usize);
                        state.coverage[idx] = state.coverage[idx].saturating_sub(1);
                    }
                }

                let mut accepted = false;
                let use_duals = rng.gen_bool(0.35) && u < ds_duals.len() && v < ds_duals.len();
                let new_u_opt = if use_duals {
                    solve_nurse_horizon_rcsp_for_ds_duals(
                        u,
                        &ds_duals[u],
                        prob,
                        &mut rcsp_scratch,
                        1000,
                        None,
                    )
                } else {
                    solve_nurse_horizon_rcsp(u, &state.coverage, prob, &mut rcsp_scratch)
                };
                if let Some(new_u) = new_u_opt {
                    for d in 0..td {
                        state.schedules[u * td + d] = new_u[d];
                        if let Some(a) = new_u[d] {
                            let idx = prob.req_idx(d, a.shift as usize, a.skill as usize);
                            state.coverage[idx] += 1;
                        }
                    }
                    if let Some(new_v) =
                        solve_nurse_horizon_rcsp(v, &state.coverage, prob, &mut rcsp_scratch)
                    {
                        for d in 0..td {
                            state.schedules[v * td + d] = new_v[d];
                            if let Some(a) = new_v[d] {
                                let idx = prob.req_idx(d, a.shift as usize, a.skill as usize);
                                state.coverage[idx] += 1;
                            }
                        }
                        // Exact bipartite skill matching on all days where u or v changed
                        undo_skills.clear();
                        let mut hc2_ok = true;
                        for d in 0..td {
                            if old_u[d].map(|a| a.shift) != new_u[d].map(|a| a.shift)
                                || old_v[d].map(|a| a.shift) != new_v[d].map(|a| a.shift)
                            {
                                for s in 0..ns {
                                    if reassign_day_shift_skills_exact(
                                        state,
                                        prob,
                                        d,
                                        s,
                                        &mut bip_scratch,
                                        Some(&mut undo_skills),
                                    )
                                    .is_none()
                                    {
                                        hc2_ok = false;
                                        break;
                                    }
                                }
                                if !hc2_ok {
                                    break;
                                }
                            }
                        }
                        if hc2_ok {
                            // Verify global HC2 (in case u or v dropped a shift without replacement)
                            let min_ok = (0..state.coverage.len())
                                .all(|idx| state.coverage[idx] >= prob.min_req[idx]);
                            if min_ok {
                                if let (Some(pu), Some(pv)) = (
                                    eval_nurse_horizon(u, state.nurse_row(u), prob),
                                    eval_nurse_horizon(v, state.nurse_row(v), prob),
                                ) {
                                    let new_opt: u32 = (0..td)
                                        .flat_map(|d| (0..ns).map(move |s| (d, s)))
                                        .flat_map(|(d, s)| (0..nk).map(move |k| (d, s, k)))
                                        .map(|(d, s, k)| state.opt_cov_slot(prob, d, s, k) as u32)
                                        .sum();
                                    let nurse_delta = (pu as i64 + pv as i64)
                                        - (saved_pu as i64 + saved_pv as i64);
                                    let opt_delta = new_opt as i64 - saved_opt as i64;
                                    let total_delta = nurse_delta + opt_delta;
                                    if sa_accept(total_delta, temp, &mut rng) {
                                        state.nurse_penalties[u] = pu;
                                        state.nurse_penalties[v] = pv;
                                        state.total_nurse_penalty =
                                            (saved_tot_n as i64 + nurse_delta) as u32;
                                        state.total_opt_cov_penalty = new_opt;
                                        accepted = true;
                                        if state.total_cost() < best_cost {
                                            best_cost = state.total_cost();
                                            best_state = state.clone();
                                            improvements += 1;
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
                if !accepted {
                    for &(row_idx, sk) in undo_skills.iter().rev() {
                        if let Some(ref mut a) = state.schedules[row_idx] {
                            a.skill = sk;
                        }
                    }
                    state.schedules[u * td..(u + 1) * td].copy_from_slice(&old_u);
                    state.schedules[v * td..(v + 1) * td].copy_from_slice(&old_v);
                    state.coverage = saved_cov;
                    state.total_opt_cov_penalty = saved_opt;
                    state.nurse_penalties[u] = saved_pu;
                    state.nurse_penalties[v] = saved_pv;
                    state.total_nurse_penalty = saved_tot_n;
                }
            }
            iter += 1;
            continue;
        }

        // Select (u, v) and contiguous block [d1..=d2] of length 1..=7
        let u = if do_transfer && !donors.is_empty() && rng.gen_bool(0.7) {
            donors[rng.gen_range(0..donors.len())]
        } else if !do_transfer && !multi_nurses.is_empty() && rng.gen_bool(0.65) {
            multi_nurses[rng.gen_range(0..multi_nurses.len())]
        } else if !penalized.is_empty() && rng.gen_bool(0.5) {
            penalized[rng.gen_range(0..penalized.len())]
        } else {
            rng.gen_range(0..num_n)
        };
        let v = if do_transfer && !receivers.is_empty() && rng.gen_bool(0.7) {
            receivers[rng.gen_range(0..receivers.len())]
        } else {
            rng.gen_range(0..num_n)
        };
        if u == v {
            iter += 1;
            continue;
        }
        let len = rng.gen_range(1..=7.min(td));
        let d1 = rng.gen_range(0..=(td - len));
        let d2 = d1 + len - 1;

        old_u[d1..=d2].copy_from_slice(&state.schedules[u * td + d1..=u * td + d2]);
        old_v[d1..=d2].copy_from_slice(&state.schedules[v * td + d1..=v * td + d2]);

        mod_ds.clear();
        let mut any_change = false;
        let v_default_sk = prob.nurse_primary_skill[v];
        let u_default_sk = prob.nurse_primary_skill[u];
        let u_mask = prob.nurse_skills_mask[u];
        let v_mask = prob.nurse_skills_mask[v];

        if do_transfer {
            // Move 1: Transfer u's working days in [d1..=d2] where v is OFF to v
            for d in d1..=d2 {
                if let (Some(au), None) = (old_u[d], old_v[d]) {
                    if v_mask == 0 {
                        continue;
                    }
                    let sk = if (v_mask & (1u32 << au.skill)) != 0 {
                        au.skill
                    } else {
                        v_default_sk
                    };
                    state.schedules[u * td + d] = None;
                    state.schedules[v * td + d] = Some(SlotAssign {
                        shift: au.shift,
                        skill: sk,
                    });
                    mod_ds.push((d, au.shift as usize));
                    any_change = true;
                }
            }
        } else {
            // Move 2: Multi-Skill Ripple Block Swap over [d1..=d2]
            for d in d1..=d2 {
                if old_u[d] == old_v[d] {
                    continue;
                }
                any_change = true;
                state.schedules[u * td + d] = old_v[d].map(|av| {
                    let sk = if (u_mask & (1u32 << av.skill)) != 0 {
                        av.skill
                    } else {
                        u_default_sk
                    };
                    SlotAssign {
                        shift: av.shift,
                        skill: sk,
                    }
                });
                state.schedules[v * td + d] = old_u[d].map(|au| {
                    let sk = if (v_mask & (1u32 << au.skill)) != 0 {
                        au.skill
                    } else {
                        v_default_sk
                    };
                    SlotAssign {
                        shift: au.shift,
                        skill: sk,
                    }
                });
                if let Some(au) = old_u[d] {
                    mod_ds.push((d, au.shift as usize));
                }
                if let Some(av) = old_v[d] {
                    if old_u[d].map(|x| x.shift) != Some(av.shift) {
                        mod_ds.push((d, av.shift as usize));
                    }
                }
            }
        }

        if !any_change {
            iter += 1;
            continue;
        }

        undo_skills.clear();
        let mut opt_delta = 0i32;
        let mut hc2_ok = true;
        let mut done_ds = 0usize;
        for &(d, s) in &mod_ds {
            if let Some(dlt) = reassign_day_shift_skills_exact(
                state,
                prob,
                d,
                s,
                &mut bip_scratch,
                Some(&mut undo_skills),
            ) {
                opt_delta += dlt;
                done_ds += 1;
            } else {
                hc2_ok = false;
                break;
            }
        }

        let mut accepted = false;
        if hc2_ok {
            if let (Some(pu), Some(pv)) = (
                eval_nurse_horizon(u, state.nurse_row(u), prob),
                eval_nurse_horizon(v, state.nurse_row(v), prob),
            ) {
                let nurse_delta = (pu as i64 + pv as i64)
                    - (state.nurse_penalties[u] as i64 + state.nurse_penalties[v] as i64);
                let total_delta = nurse_delta + opt_delta as i64;
                if sa_accept(total_delta, temp, &mut rng) {
                    state.nurse_penalties[u] = pu;
                    state.nurse_penalties[v] = pv;
                    state.total_nurse_penalty =
                        (state.total_nurse_penalty as i64 + nurse_delta) as u32;
                    accepted = true;
                    if state.total_cost() < best_cost {
                        best_cost = state.total_cost();
                        best_state = state.clone();
                        improvements += 1;
                    }
                }
            }
        }

        if !accepted {
            for &(row_idx, sk) in undo_skills.iter().rev() {
                if let Some(ref mut a) = state.schedules[row_idx] {
                    a.skill = sk;
                }
            }
            state.schedules[u * td + d1..=u * td + d2].copy_from_slice(&old_u[d1..=d2]);
            state.schedules[v * td + d1..=v * td + d2].copy_from_slice(&old_v[d1..=d2]);
            for &(d, s) in &mod_ds[..done_ds] {
                rollback_ds_coverage(state, prob, d, s);
            }
        }

        iter += 1;
    }

    *state = best_state;
    improvements
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;
    use std::sync::Arc;

    use coralys_core::DecisionPlugin;

    use crate::ecology::WorkforceEcology;
    use crate::inrc::decision_plugin::{
        CoralysInrcVndEngine, InrcDecisionPlugin, InrcOptimizationConfig,
    };
    use crate::inrc::history::extract_next_history;
    use crate::inrc::optimization::InrcContext;
    use crate::inrc::parser::{parse_history, parse_scenario, parse_week_data};

    #[test]
    fn test_stage2_horizon_polish_n030w4_preserves_hc_and_improves() {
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

        let prob = HorizonProblem::from_inrc(
            &scenario,
            &init_history,
            &week_datas,
            &ObjectiveWeights::default(),
        );
        let mut state =
            HorizonState::from_stage1_genomes(&scenario, &stage1_genomes, &prob).unwrap();
        let initial_cost = state.total_cost();

        polish_horizon_alns(&prob, &mut state, 800, 42);
        let reported_cost = state.total_cost();
        state.recompute_totals(&prob).unwrap();
        let recomputed_cost = state.total_cost();
        assert_eq!(
            reported_cost, recomputed_cost,
            "Incremental cost drifted: reported={}, recomputed={}",
            reported_cost, recomputed_cost
        );
        let final_cost = recomputed_cost;
        assert!(
            final_cost <= initial_cost,
            "Stage 2 should not degrade seed: initial={}, final={}",
            initial_cost,
            final_cost
        );

        // Verify exact HC1..HC4 preservation on every day & nurse
        for n in 0..prob.num_nurses {
            assert!(eval_nurse_horizon(n, state.nurse_row(n), &prob).is_some());
        }
        for idx in 0..state.coverage.len() {
            assert!(state.coverage[idx] >= prob.min_req[idx]);
        }
    }
}
