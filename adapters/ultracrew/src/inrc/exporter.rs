use super::optimization::{InrcContext, InrcGenome, InrcOptimizer};
use crate::inrc::models::InrcHistory;
use std::collections::HashMap;
use std::fs::File;
use std::io::{Result, Write};
use std::path::Path;

fn dfs_aug(
    u: usize,
    adj: &[Vec<usize>],
    match_worker: &mut [Option<usize>],
    match_slot: &mut [Option<usize>],
    visited: &mut [bool],
) -> bool {
    for &v in &adj[u] {
        if !visited[v] {
            visited[v] = true;
            if match_slot[v].is_none()
                || dfs_aug(match_slot[v].unwrap(), adj, match_worker, match_slot, visited)
            {
                match_worker[u] = Some(v);
                match_slot[v] = Some(u);
                return true;
            }
        }
    }
    false
}

/// Lexicographically maximizes `(min_demands, opt_demands)` skill coverage for a single `(day, shift)`.
/// Phase 1 maximizes cardinality over `min_demands` (guaranteeing HC2 feasibility whenever one exists).
/// Phase 2 augments unmatched workers through ALL `[min_slots ++ opt_slots]` so multi-skill workers
/// currently filling a `min` slot can step into an `opt` slot while an unmatched specialist covers `min`.
pub fn assign_min_then_opt_skills(
    workers: &[(usize, Vec<String>)],
    min_demands: &[(String, usize)],
    opt_demands: &[(String, usize)],
) -> (
    HashMap<usize, String>,
    HashMap<String, usize>,
    HashMap<String, usize>,
) {
    let mut demand_slots: Vec<String> = Vec::new();
    for (skill, count) in min_demands {
        for _ in 0..*count {
            demand_slots.push(skill.clone());
        }
    }
    let min_count = demand_slots.len();
    for (skill, count) in opt_demands {
        for _ in 0..*count {
            demand_slots.push(skill.clone());
        }
    }
    let total_slots = demand_slots.len();
    let num_workers = workers.len();

    let mut min_adj = vec![Vec::new(); num_workers];
    let mut full_adj = vec![Vec::new(); num_workers];
    for (i, (_, skills)) in workers.iter().enumerate() {
        for (j, slot_skill) in demand_slots.iter().enumerate() {
            if skills.contains(slot_skill) {
                if j < min_count {
                    min_adj[i].push(j);
                }
                full_adj[i].push(j);
            }
        }
    }

    let mut match_worker: Vec<Option<usize>> = vec![None; num_workers];
    let mut match_slot: Vec<Option<usize>> = vec![None; total_slots];
    let mut visited = vec![false; total_slots];

    // Phase 1: Maximize minimum coverage strictly first
    for i in 0..num_workers {
        visited[..min_count].fill(false);
        let _ = dfs_aug(i, &min_adj, &mut match_worker, &mut match_slot, &mut visited);
    }

    // Phase 2: Augment unmatched workers into [min_slots ++ opt_slots] preserving all matched min slots
    if total_slots > min_count {
        for i in 0..num_workers {
            if match_worker[i].is_none() {
                visited.fill(false);
                let _ = dfs_aug(i, &full_adj, &mut match_worker, &mut match_slot, &mut visited);
            }
        }
    }

    let mut nurse_to_skill = HashMap::with_capacity(num_workers);
    let mut min_fulfilled: HashMap<String, usize> = HashMap::new();
    let mut opt_fulfilled: HashMap<String, usize> = HashMap::new();

    for (slot_idx, opt_w) in match_slot.iter().enumerate() {
        if let Some(worker_pos) = *opt_w {
            let nurse_idx = workers[worker_pos].0;
            let skill = &demand_slots[slot_idx];
            nurse_to_skill.insert(nurse_idx, skill.clone());
            if slot_idx < min_count {
                *min_fulfilled.entry(skill.clone()).or_insert(0) += 1;
            } else {
                *opt_fulfilled.entry(skill.clone()).or_insert(0) += 1;
            }
        }
    }

    (nurse_to_skill, min_fulfilled, opt_fulfilled)
}

pub fn export_inrc_solution(
    genome: &InrcGenome,
    context: std::sync::Arc<InrcContext>,
    week_idx: usize,
    path: &Path,
) -> Result<()> {
    let mut file = File::create(path)?;

    writeln!(file, "SOLUTION")?;
    writeln!(file, "{} {}", week_idx, context.scenario.id)?;

    // Count assignments
    let mut assignments = Vec::new();
    let num_nurses = context.num_nurses;
    let num_days = context.num_days;
    let num_shifts = context.shift_types.len();

    let days_map = vec!["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

    let optimizer = InrcOptimizer {
        context: context.clone(),
    };

    for d in 0..num_days {
        for s in 0..num_shifts {
            let shift_name = &context.shift_types[s];
            let day_name = days_map[d];

            // Get all demands for this shift (minimum first, then optimal increment)
            let mut min_demands = Vec::new();
            let mut opt_demands = Vec::new();
            for req in &context.week_data.requirements {
                if req.shift_type == *shift_name {
                    let req_level = match day_name {
                        "Mon" => &req.monday,
                        "Tue" => &req.tuesday,
                        "Wed" => &req.wednesday,
                        "Thu" => &req.thursday,
                        "Fri" => &req.friday,
                        "Sat" => &req.saturday,
                        "Sun" => &req.sunday,
                        _ => unreachable!(),
                    };
                    if req_level.minimum > 0 {
                        min_demands.push((req.skill.clone(), req_level.minimum));
                    }
                    if req_level.optimal > req_level.minimum {
                        opt_demands.push((req.skill.clone(), req_level.optimal - req_level.minimum));
                    }
                }
            }

            // Get nurses working this shift
            let mut available_nurses = Vec::new();
            for n in 0..num_nurses {
                if optimizer.get_bit(genome, n, d, s) {
                    available_nurses.push(n);
                }
            }

            let workers: Vec<(usize, Vec<String>)> = available_nurses
                .iter()
                .map(|&n| (n, context.scenario.nurses[n].skills.clone()))
                .collect();

            let (mut nurse_to_skill, _, _) =
                assign_min_then_opt_skills(&workers, &min_demands, &opt_demands);

            // For leftovers (unmatched nurses), assign them to their first skill
            for &n in &available_nurses {
                if !nurse_to_skill.contains_key(&n) {
                    nurse_to_skill.insert(n, context.scenario.nurses[n].skills[0].clone());
                }
            }

            // Output assignments
            for n in 0..num_nurses {
                if optimizer.get_bit(genome, n, d, s) {
                    let nurse_name = &context.scenario.nurses[n].id;
                    let assigned_skill = &nurse_to_skill[&n];
                    assignments.push(format!(
                        "{} {} {} {}",
                        nurse_name, day_name, shift_name, assigned_skill
                    ));
                }
            }
        }
    }

    writeln!(file, "ASSIGNMENTS = {}", assignments.len())?;
    for assign in assignments {
        writeln!(file, "{}", assign)?;
    }

    Ok(())
}

pub fn export_inrc_history(history: &InrcHistory, path: &Path) -> Result<()> {
    let mut file = File::create(path)?;
    writeln!(file, "HISTORY")?;
    writeln!(file, "{} {}", history.week, history.scenario)?;
    writeln!(file, "\nNURSE_HISTORY")?;

    for nh in &history.nurse_history {
        writeln!(
            file,
            "{} {} {} {} {} {} {}",
            nh.nurse,
            nh.number_of_assignments,
            nh.number_of_working_weekends,
            nh.last_assigned_shift_type,
            nh.number_of_consecutive_assignments,
            nh.number_of_consecutive_working_days,
            nh.number_of_consecutive_days_off
        )?;
    }
    Ok(())
}
