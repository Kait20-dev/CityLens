//! Критичность камер, сценарии отказов и сравнение состояний «до/после».

use std::collections::BTreeMap;

use serde::Serialize;

use crate::analysis::{evaluate, Analysis, Totals};
use crate::camera::CameraStatus;
use crate::engine::CoverageEngine;
use crate::error::Result;
use crate::geom;
use crate::state::InfrastructureState;

/// Разность общих показателей.
#[derive(Debug, Clone, Serialize, PartialEq)]
pub struct TotalsDelta {
    pub confirmed_m2: f64,
    pub possible_m2: f64,
    pub blind_m2: f64,
    pub unknown_m2: f64,
    pub degraded_only_m2: f64,
    pub redundant_m2: f64,
    pub dynamic_blind_m2: f64,
    pub k_min_pp: f64,
    pub k_max_pp: f64,
    pub weighted_k_min_pp: f64,
}

/// Изменение зоны.
#[derive(Debug, Clone, Serialize, PartialEq)]
pub struct ZoneDelta {
    pub zone_id: String,
    pub kind: crate::model::ZoneKind,
    pub weight: f64,
    pub before_confirmed_m2: f64,
    pub after_confirmed_m2: f64,
    pub before_blind_m2: f64,
    pub after_blind_m2: f64,
    pub weighted_change: f64,
}

/// Изменение квартала.
#[derive(Debug, Clone, Serialize, PartialEq)]
pub struct BlockDelta {
    pub block_id: String,
    pub before_k_min_pct: f64,
    pub after_k_min_pct: f64,
    pub before_k_max_pct: f64,
    pub after_k_max_pct: f64,
}

/// Изменение статуса камеры.
#[derive(Debug, Clone, Serialize, PartialEq)]
pub struct CameraDelta {
    pub camera_id: String,
    pub before: CameraStatus,
    pub after: CameraStatus,
    pub before_actual_m2: f64,
    pub after_actual_m2: f64,
}

/// Сравнительный анализ двух состояний.
#[derive(Debug, Clone, Serialize, PartialEq)]
pub struct Comparison {
    pub before_label: String,
    pub after_label: String,
    pub before: Totals,
    pub after: Totals,
    pub delta: TotalsDelta,
    /// Площадь, ставшая подтверждённо слепой.
    pub newly_blind_m2: f64,
    /// Площадь, перешедшая из подтверждённой в неизвестную.
    pub newly_unknown_m2: f64,
    /// Площадь, потерявшая подтверждённое покрытие.
    pub lost_confirmed_m2: f64,
    /// Площадь, получившая подтверждённое покрытие.
    pub gained_confirmed_m2: f64,
    pub zones: Vec<ZoneDelta>,
    pub blocks: Vec<BlockDelta>,
    pub cameras: Vec<CameraDelta>,
}

/// Слои изменений «до/после» для карты сравнения.
pub const CHANGE_LAYERS: [&str; 4] = [
    "lost_confirmed",
    "gained_confirmed",
    "newly_blind",
    "newly_unknown",
];

/// Область изменения между двумя состояниями одного района.
///
/// * `lost_confirmed` — было подтверждено, стало не подтверждено;
/// * `gained_confirmed` — стало подтверждено;
/// * `newly_blind` — стало подтверждённо слепым;
/// * `newly_unknown` — стало неизвестным.
///
/// Плитки обоих результатов совпадают, поэтому разность считается по плиткам.
pub fn change_region(before: &Analysis, after: &Analysis, name: &str) -> Option<geom::Region> {
    let (from, to, layer) = match name {
        "lost_confirmed" => (before, after, "confirmed"),
        "gained_confirmed" => (after, before, "confirmed"),
        "newly_blind" => (after, before, "blind"),
        "newly_unknown" => (after, before, "unknown"),
        _ => return None,
    };
    let mut polys = Vec::new();
    for (tf, tt) in from.tiles.iter().zip(&to.tiles) {
        let a = Analysis::layer_of(&tf.layers, layer)?;
        let b = Analysis::layer_of(&tt.layers, layer)?;
        polys.extend(geom::subtract(a, b).0);
    }
    Some(geo::MultiPolygon::new(polys))
}

fn change_area(before: &Analysis, after: &Analysis, name: &str) -> f64 {
    change_region(before, after, name).map_or(0.0, |r| geom::area(&r))
}

/// Сравнивает два результата одного района.
pub fn compare(before: &Analysis, after: &Analysis) -> Comparison {
    let (b, a) = (&before.totals, &after.totals);
    let mut zones: Vec<ZoneDelta> = before
        .zones
        .iter()
        .zip(&after.zones)
        .filter(|(zb, za)| {
            (zb.areas.confirmed_m2 - za.areas.confirmed_m2).abs() > 1e-3
                || (zb.areas.blind_m2 - za.areas.blind_m2).abs() > 1e-3
        })
        .map(|(zb, za)| ZoneDelta {
            zone_id: zb.id.clone(),
            kind: zb.kind,
            weight: zb.weight,
            before_confirmed_m2: zb.areas.confirmed_m2,
            after_confirmed_m2: za.areas.confirmed_m2,
            before_blind_m2: zb.areas.blind_m2,
            after_blind_m2: za.areas.blind_m2,
            weighted_change: zb.weight * (za.areas.confirmed_m2 - zb.areas.confirmed_m2),
        })
        .collect();
    zones.sort_by(|x, y| x.weighted_change.total_cmp(&y.weighted_change));
    let blocks = before
        .blocks
        .iter()
        .zip(&after.blocks)
        .filter(|(bb, ba)| {
            (bb.k_min_pct - ba.k_min_pct).abs() > 1e-6 || (bb.k_max_pct - ba.k_max_pct).abs() > 1e-6
        })
        .map(|(bb, ba)| BlockDelta {
            block_id: bb.id.clone(),
            before_k_min_pct: bb.k_min_pct,
            after_k_min_pct: ba.k_min_pct,
            before_k_max_pct: bb.k_max_pct,
            after_k_max_pct: ba.k_max_pct,
        })
        .collect();
    let after_by_id: BTreeMap<&str, _> = after.cameras.iter().map(|c| (c.id.as_str(), c)).collect();
    let cameras = before
        .cameras
        .iter()
        .filter_map(|cb| {
            let ca = after_by_id.get(cb.id.as_str())?;
            ((cb.status != ca.status) || (cb.actual_m2 - ca.actual_m2).abs() > 1e-3).then(|| {
                CameraDelta {
                    camera_id: cb.id.clone(),
                    before: cb.status,
                    after: ca.status,
                    before_actual_m2: cb.actual_m2,
                    after_actual_m2: ca.actual_m2,
                }
            })
        })
        .collect();
    Comparison {
        before_label: before.label.clone(),
        after_label: after.label.clone(),
        before: b.clone(),
        after: a.clone(),
        delta: TotalsDelta {
            confirmed_m2: a.confirmed_m2 - b.confirmed_m2,
            possible_m2: a.possible_m2 - b.possible_m2,
            blind_m2: a.blind_m2 - b.blind_m2,
            unknown_m2: a.unknown_m2 - b.unknown_m2,
            degraded_only_m2: a.degraded_only_m2 - b.degraded_only_m2,
            redundant_m2: a.redundant_m2 - b.redundant_m2,
            dynamic_blind_m2: a.dynamic_blind_m2 - b.dynamic_blind_m2,
            k_min_pp: a.k_min_pct - b.k_min_pct,
            k_max_pp: a.k_max_pct - b.k_max_pct,
            weighted_k_min_pp: a.weighted_k_min_pct - b.weighted_k_min_pct,
        },
        newly_blind_m2: change_area(before, after, "newly_blind"),
        newly_unknown_m2: change_area(before, after, "newly_unknown"),
        lost_confirmed_m2: change_area(before, after, "lost_confirmed"),
        gained_confirmed_m2: change_area(before, after, "gained_confirmed"),
        zones,
        blocks,
        cameras,
    }
}

/// Отказ набора камер: инкрементальный пересчёт и сравнение с базой.
pub fn failure_impact(
    engine: &CoverageEngine,
    base_state: &InfrastructureState,
    base: &Analysis,
    camera_ids: &[&str],
) -> Result<(Analysis, Comparison)> {
    let mut state = base_state.with_offline(camera_ids);
    state.label = format!("failure: {}", camera_ids.join(", "));
    let after = evaluate(engine, &state, Some(base))?;
    let cmp = compare(base, &after);
    Ok((after, cmp))
}

/// Строка рейтинга критичности.
#[derive(Debug, Clone, Serialize, PartialEq)]
pub struct CriticalityRank {
    pub camera_id: String,
    pub unique_m2: f64,
    pub unique_min_m2: f64,
    pub unique_max_m2: f64,
    pub weighted_loss: f64,
    pub sole_source_zones: usize,
    pub reserved_share_pct: f64,
}

/// Рейтинг N−1: потеря при отключении одной камеры равна её уникальной площади
/// (точно, без пересчёта). Сортировка по взвешенной потере.
pub fn n_minus_1(analysis: &Analysis) -> Vec<CriticalityRank> {
    let mut out: Vec<CriticalityRank> = analysis
        .cameras
        .iter()
        .filter(|c| c.actual_m2 > 0.0)
        .map(|c| CriticalityRank {
            camera_id: c.id.clone(),
            unique_m2: c.unique_m2,
            unique_min_m2: c.unique_min_m2,
            unique_max_m2: c.unique_max_m2,
            weighted_loss: c.weighted_loss,
            sole_source_zones: c.sole_source_zones.len(),
            reserved_share_pct: if c.actual_m2 > 0.0 {
                100.0 * c.reserved_m2 / c.actual_m2
            } else {
                0.0
            },
        })
        .collect();
    out.sort_by(|a, b| b.weighted_loss.total_cmp(&a.weighted_loss));
    out
}

/// Результат поиска худшего двойного отказа.
#[derive(Debug, Clone, Serialize, PartialEq)]
pub struct PairFailure {
    pub cameras: [String; 2],
    pub lost_confirmed_m2: f64,
    /// Сверх суммы уникальных площадей: область, которую резервировали только эти двое.
    pub joint_only_m2: f64,
    pub weighted_k_min_pp: f64,
}

/// Перебор пар среди `top_k` камер с наибольшим фактическим покрытием,
/// области которых пересекаются. Это эвристический отбор кандидатов, а не
/// полный перебор всех пар.
pub fn worst_pair_failures(
    engine: &CoverageEngine,
    base_state: &InfrastructureState,
    base: &Analysis,
    top_k: usize,
) -> Result<Vec<PairFailure>> {
    let mut cands: Vec<&crate::analysis::CameraStats> =
        base.cameras.iter().filter(|c| c.actual_m2 > 0.0).collect();
    cands.sort_by(|a, b| b.actual_m2.total_cmp(&a.actual_m2));
    cands.truncate(top_k);
    let mut out = Vec::new();
    for (i, a) in cands.iter().enumerate() {
        for b in &cands[i + 1..] {
            if !a.backups.iter().any(|x| x.camera_id == b.id) {
                continue;
            }
            let (_, cmp) = failure_impact(engine, base_state, base, &[&a.id, &b.id])?;
            out.push(PairFailure {
                cameras: [a.id.clone(), b.id.clone()],
                lost_confirmed_m2: cmp.lost_confirmed_m2,
                joint_only_m2: (cmp.lost_confirmed_m2 - a.unique_m2 - b.unique_m2).max(0.0),
                weighted_k_min_pp: cmp.delta.weighted_k_min_pp,
            });
        }
    }
    out.sort_by(|x, y| y.lost_confirmed_m2.total_cmp(&x.lost_confirmed_m2));
    Ok(out)
}
