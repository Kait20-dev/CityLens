//! Экспериментальная оптимизация размещения: жадный алгоритм задачи
//! Maximum Coverage на заданном наборе кандидатов.
//!
//! На каждом шаге выбирается кандидат с наибольшим приростом подтверждённого
//! покрытия (или взвешенного по приоритетам зон). Целевая функция монотонна
//! и субмодулярна, поэтому жадный выбор даёт не менее (1 − 1/e) ≈ 63 %
//! оптимума **для этого набора кандидатов**. Это не глобальный оптимум:
//! кандидаты заданы заранее, непрерывное пространство поз не исследуется.

use serde::Serialize;

use crate::analysis::{evaluate, Analysis};
use crate::camera::CameraConfig;
use crate::engine::CoverageEngine;
use crate::error::{CoverageError, Result};
use crate::geom::{self, Region};
use crate::state::InfrastructureState;

/// Критерий выбора.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Objective {
    /// Прирост площади подтверждённого покрытия, м².
    Area,
    /// Прирост, взвешенный приоритетами зон.
    Weighted,
}

/// Шаг жадного выбора.
#[derive(Debug, Clone, Serialize)]
pub struct GreedyStep {
    pub rank: usize,
    pub camera_id: String,
    pub label: String,
    pub gain_m2: f64,
    pub weighted_gain: f64,
    pub cumulative_confirmed_m2: f64,
    pub cumulative_k_min_pct: f64,
}

/// Результат оптимизации.
#[derive(Debug, Clone, Serialize)]
pub struct GreedyResult {
    pub objective: Objective,
    pub budget: usize,
    pub candidates: usize,
    pub base_confirmed_m2: f64,
    pub base_k_min_pct: f64,
    pub steps: Vec<GreedyStep>,
    /// Проверка полным пересчётом с добавленными камерами.
    pub verified_k_min_pct: f64,
    pub verified_confirmed_m2: f64,
    pub note: String,
}

fn weighted_area(engine: &CoverageEngine, region: &Region) -> f64 {
    let Some(bb) = geom::bbox(region) else {
        return 0.0;
    };
    engine
        .zones()
        .iter()
        .filter(|z| geom::rects_overlap(&z.bbox, &bb, 0.0))
        .map(|z| z.weight * geom::area(&geom::intersect(&z.region, region)))
        .sum()
}

/// Жадный выбор до `budget` камер из `candidates` поверх состояния `base`.
pub fn greedy_placement(
    engine: &CoverageEngine,
    base_state: &InfrastructureState,
    base: &Analysis,
    candidates: &[CameraConfig],
    budget: usize,
    objective: Objective,
) -> Result<GreedyResult> {
    if let Some(c) = candidates
        .iter()
        .find(|c| base_state.camera(&c.id).is_some())
    {
        return Err(CoverageError::DuplicateId {
            kind: "camera",
            id: c.id.clone(),
        });
    }
    let mut covered = base
        .dissolved_layer("confirmed")
        .unwrap_or_else(geom::empty);
    let study = engine.study_area_m2();
    let mut pool: Vec<(usize, Region)> = Vec::new();
    for (i, c) in candidates.iter().enumerate() {
        c.validate(engine.params().target_height_m)?;
        pool.push((i, engine.envelope(c)?.min_usable.clone()));
    }
    let mut steps = Vec::new();
    let mut confirmed = geom::area(&covered);
    for rank in 1..=budget.min(candidates.len()) {
        let best = pool
            .iter()
            .enumerate()
            .map(|(k, (i, r))| {
                let gain = geom::subtract(r, &covered);
                let a = geom::area(&gain);
                let w = weighted_area(engine, &gain);
                let score = match objective {
                    Objective::Area => a,
                    Objective::Weighted => w,
                };
                (k, *i, score, a, w)
            })
            .max_by(|x, y| x.2.total_cmp(&y.2));
        let Some((k, i, score, a, w)) = best else {
            break;
        };
        if score <= engine.params().area_epsilon_m2 {
            break;
        }
        let (_, region) = pool.swap_remove(k);
        covered = geom::union(&covered, &region);
        confirmed += a;
        steps.push(GreedyStep {
            rank,
            camera_id: candidates[i].id.clone(),
            label: candidates[i].label.clone(),
            gain_m2: a,
            weighted_gain: w,
            cumulative_confirmed_m2: confirmed,
            cumulative_k_min_pct: if study > 0.0 {
                100.0 * confirmed / study
            } else {
                0.0
            },
        });
    }
    // Проверка: полный пересчёт с добавленными камерами.
    let mut state = base_state.clone();
    for s in &steps {
        if let Some(c) = candidates.iter().find(|c| c.id == s.camera_id) {
            state.cameras.push(c.clone());
        }
    }
    state.label = format!("{} + greedy({})", base_state.label, steps.len());
    let verified = evaluate(engine, &state, Some(base))?;
    Ok(GreedyResult {
        objective,
        budget,
        candidates: candidates.len(),
        base_confirmed_m2: base.totals.confirmed_m2,
        base_k_min_pct: base.totals.k_min_pct,
        steps,
        verified_k_min_pct: verified.totals.k_min_pct,
        verified_confirmed_m2: verified.totals.confirmed_m2,
        note: "Жадный алгоритм Maximum Coverage по заданному набору кандидатов; гарантия ≥ (1 − 1/e) оптимума только для этого набора. Глобальная оптимальность не заявляется.".into(),
    })
}
