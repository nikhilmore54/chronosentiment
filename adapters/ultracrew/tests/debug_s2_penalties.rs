use std::path::PathBuf;
use std::sync::Arc;
use coralys_core::{DecisionPlugin, ReasoningEngine};
use ultracrew::ecology::WorkforceEcology;
use ultracrew::inrc::decision_plugin::{CoralysInrcEngine, InrcDecisionPlugin, InrcOptimizationConfig};
use ultracrew::inrc::optimization::InrcContext;
use ultracrew::inrc::parser::{parse_history, parse_scenario, parse_week_data};

#[test]
fn test_debug_s2_penalties() {
    let data_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests/data/n120w8");

    let scenario = parse_scenario(data_dir.join("Sc-n120w8.json")).unwrap();
    let history = parse_history(data_dir.join("H0-n120w8-0.json")).unwrap();
    let week_data = parse_week_data(data_dir.join("WD-n120w8-0.json")).unwrap();

    let ecology = WorkforceEcology::new();
    let context = Arc::new(InrcContext::new(scenario.clone(), week_data.clone(), history.clone(), ecology));
    let mut plugin = InrcDecisionPlugin::from_context(context.clone(), 0);

    let config = InrcOptimizationConfig {
        population_size: 300,
        generation_limit: 150,
        seed: Some(42),
    };

    let proposals = CoralysInrcEngine.solve(&mut plugin, &config).unwrap();
    let next_state = plugin.simulate(&plugin.current_state(), &proposals[0]).unwrap();
    let eval = plugin.evaluate(&next_state);

    println!("\n=== EVALUATION REPORT ===");
    println!("Total soft penalty: {}", next_state.total_soft_penalty);
    println!("Violations count: {}", eval.soft_constraint_violations.len());

    let mut by_type = std::collections::HashMap::new();
    for v in &eval.soft_constraint_violations {
        *by_type.entry(v.constraint_id.clone()).or_insert(0) += v.penalty;
    }
    for (k, v) in &by_type {
        println!("  {}: {}", k, v);
    }

    println!("\n=== OPTIMAL COVERAGE VIOLATIONS ===");
    for v in &eval.soft_constraint_violations {
        if v.constraint_id.contains("Coverage") || v.constraint_id.contains("Optimal") {
            println!("  {}", v.description);
        }
    }

    println!("\n=== STREAK VIOLATIONS ===");
    for v in &eval.soft_constraint_violations {
        if v.constraint_id.contains("Consecutive") || v.constraint_id.contains("Streak") {
            println!("  [{}] {}", v.constraint_id, v.description);
        }
    }
}
