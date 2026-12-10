//! Сборка результата: слои района, общие показатели, статистика камер,
//! зон и кварталов. Расчёт плиток выполняется параллельно и инкрементально.

use std::collections::{BTreeMap, BTreeSet};
use std::sync::Arc;
use std::time::Instant;

use geo::MultiPolygon;
use serde::Serialize;

use crate::camera::CameraStatus;
use crate::engine::{cameras_by_tile, CameraActual, CoverageEngine, EnvelopeKind};
use crate::error::Result;
use crate::geom::{self, Region};
use crate::state::InfrastructureState;
use crate::tiles::{compute_tile, tile_key, TileLayers, TileOutput, ZoneAreas};

/// Общие показатели района.
#[derive(Debug, Clone, Serialize, PartialEq)]
pub struct Totals {
    pub study_area_m2: f64,
    pub confirmed_m2: f64,
    pub possible_m2: f64,
    pub blind_m2: f64,
    pub unknown_m2: f64,
    pub degraded_only_m2: f64,
    pub single_m2: f64,
    pub double_m2: f64,
    pub triple_plus_m2: f64,
    pub redundant_m2: f64,
    pub static_blind_m2: f64,
    pub dynamic_blind_m2: f64,
    /// Слепая зона, причина которой (статика или динамика) не установлена.
    pub ambiguous_blind_m2: f64,
    pub nominal_min_m2: f64,
    pub nominal_max_m2: f64,
    /// K_min = Area(C_min)/Area(S)·100 %.
    pub k_min_pct: f64,
    /// K_max = Area(C_max)/Area(S)·100 %.
    pub k_max_pct: f64,
    pub weighted_k_min_pct: f64,
    pub weighted_k_max_pct: f64,
    /// |S − Σ категорий| — контроль разбиения, должен быть ≈ 0.
    pub partition_residual_m2: f64,
    pub cameras_total: usize,
    pub cameras_by_status: BTreeMap<String, usize>,
    pub cameras_by_envelope: BTreeMap<String, usize>,
    pub registry_declared_complete: bool,
    pub registry_gap_m2: f64,
}

/// Зона, теряющая покрытие при отключении камеры.
#[derive(Debug, Clone, Serialize, PartialEq)]
pub struct ZoneLoss {
    pub zone_id: String,
    pub lost_m2: f64,
    /// Доля потерянного от подтверждённого покрытия зоны, %.
    pub share_of_zone_coverage_pct: f64,
    pub weight: f64,
}

/// Камера, резервирующая часть области данной.
#[derive(Debug, Clone, Serialize, PartialEq)]
pub struct Backup {
    pub camera_id: String,
    pub overlap_m2: f64,
}

/// Показатели камеры.
#[derive(Debug, Clone, Serialize, PartialEq)]
pub struct CameraStats {
    pub id: String,
    pub label: String,
    pub status: CameraStatus,
    pub envelope: EnvelopeKind,
    pub group: Option<String>,
    /// Геометрическое поле зрения на земле (вся земля, не только S).
    pub fov_m2: Option<f64>,
    /// Закрыто препятствиями внутри поля зрения.
    pub occluded_m2: Option<f64>,
    /// Номинальная площадь покрытия в S (нижняя оценка позы, без событий).
    pub nominal_m2: f64,
    pub nominal_possible_m2: f64,
    /// Фактическая площадь (подтверждённое покрытие камеры в момент t).
    pub actual_m2: f64,
    pub reliable_m2: f64,
    pub possible_m2: f64,
    /// U_i = (S ∩ V_i) \ ⋃ V_j — потеря покрытия при отключении.
    pub unique_m2: f64,
    pub unique_min_m2: f64,
    pub unique_max_m2: f64,
    /// Уникальная площадь неопределённа из-за неизвестных камер.
    pub unique_uncertain: bool,
    pub reserved_m2: f64,
    pub weighted_loss: f64,
    pub zone_losses: Vec<ZoneLoss>,
    pub sole_source_zones: Vec<String>,
    pub backups: Vec<Backup>,
    pub notes: Vec<String>,
}

/// Показатели пешеходной зоны.
#[derive(Debug, Clone, Serialize, PartialEq)]
pub struct ZoneStats {
    pub id: String,
    pub name: String,
    pub kind: crate::model::ZoneKind,
    pub block_id: Option<String>,
    pub weight: f64,
    pub areas: ZoneAreasOut,
    pub k_min_pct: f64,
    pub k_max_pct: f64,
    pub observers: Vec<String>,
    pub sole_camera: Option<String>,
}

/// Площади зоны (сериализуемая копия).
#[derive(Debug, Clone, Serialize, PartialEq, Default)]
pub struct ZoneAreasOut {
    pub area_m2: f64,
    pub confirmed_m2: f64,
    pub possible_m2: f64,
    pub blind_m2: f64,
    pub unknown_m2: f64,
    pub degraded_only_m2: f64,
    pub single_m2: f64,
    pub double_m2: f64,
    pub triple_plus_m2: f64,
    pub redundant_m2: f64,
    pub static_blind_m2: f64,
    pub dynamic_blind_m2: f64,
}

impl From<&ZoneAreas> for ZoneAreasOut {
    fn from(a: &ZoneAreas) -> Self {
        Self {
            area_m2: a.area,
            confirmed_m2: a.confirmed,
            possible_m2: a.possible,
            blind_m2: a.blind,
            unknown_m2: a.unknown,
            degraded_only_m2: a.degraded_only,
            single_m2: a.single,
            double_m2: a.double,
            triple_plus_m2: a.triple_plus,
            redundant_m2: a.redundant,
            static_blind_m2: a.static_blind,
            dynamic_blind_m2: a.dynamic_blind,
        }
    }
}

/// Показатели квартала (по зонам квартала).
#[derive(Debug, Clone, Serialize, PartialEq)]
pub struct BlockStats {
    pub id: String,
    pub name: String,
    pub profile: String,
    pub areas: ZoneAreasOut,
    pub k_min_pct: f64,
    pub k_max_pct: f64,
    pub weighted_k_min_pct: f64,
    pub cameras_observing: Vec<String>,
    pub sole_source_cameras: Vec<String>,
    /// Камера, отказ которой уменьшает покрытие квартала сильнее всего.
    pub dominant_camera: Option<String>,
    /// Потеря покрытия квартала при её отказе, м².
    pub dominant_loss_m2: f64,
    /// Та же потеря в процентах от подтверждённого покрытия квартала.
    pub dominant_share_pct: f64,
}

/// Время расчёта.
#[derive(Debug, Clone, Serialize, PartialEq)]
pub struct Timing {
    pub cameras_ms: f64,
    pub tiles_ms: f64,
    pub stats_ms: f64,
    pub total_ms: f64,
    pub tiles_total: usize,
    pub tiles_recomputed: usize,
}

/// Результат анализа состояния.
#[derive(Debug, Clone)]
pub struct Analysis {
    pub time_s: f64,
    pub label: String,
    pub actuals: Vec<CameraActual>,
    pub tiles: Vec<Arc<TileOutput>>,
    pub totals: Totals,
    pub cameras: Vec<CameraStats>,
    pub zones: Vec<ZoneStats>,
    pub blocks: Vec<BlockStats>,
    pub timing: Timing,
}

fn pct(part: f64, whole: f64) -> f64 {
    if whole > 0.0 {
        100.0 * part / whole
    } else {
        0.0
    }
}

fn parallel_map<T: Send, F: Fn(usize) -> T + Sync>(n: usize, f: F) -> Vec<T> {
    let threads = std::thread::available_parallelism()
        .map(|v| v.get())
        .unwrap_or(1)
        .min(n.max(1));
    if threads <= 1 || n < 4 {
        return (0..n).map(&f).collect();
    }
    let mut slots: Vec<Option<T>> = (0..n).map(|_| None).collect();
    let chunk = n.div_ceil(threads);
    std::thread::scope(|s| {
        for (ci, part) in slots.chunks_mut(chunk).enumerate() {
            let f = &f;
            s.spawn(move || {
                for (k, slot) in part.iter_mut().enumerate() {
                    *slot = Some(f(ci * chunk + k));
                }
            });
        }
    });
    slots.into_iter().map(|v| v.expect("filled")).collect()
}

/// Полный или инкрементальный расчёт: при переданном `prev` плитки с
/// неизменными входными данными берутся из него.
pub fn evaluate(
    engine: &CoverageEngine,
    state: &InfrastructureState,
    prev: Option<&Analysis>,
) -> Result<Analysis> {
    let t0 = Instant::now();
    let actuals: Vec<CameraActual> = parallel_map(state.cameras.len(), |i| {
        let cfg = &state.cameras[i];
        let rt = state
            .runtime
            .get(&cfg.id)
            .cloned()
            .unwrap_or_else(|| crate::state::CameraRuntime::from_config(cfg));
        engine.camera_actual(cfg, &rt, state.time_s)
    })
    .into_iter()
    .collect::<Result<_>>()?;
    let t1 = Instant::now();

    let by_tile = cameras_by_tile(engine, &actuals);
    let n_tiles = engine.tiles().len();
    let reusable = |ti: usize| -> Option<Arc<TileOutput>> {
        let p = prev?;
        let old = p.tiles.get(ti)?;
        (old.key == tile_key(ti, &by_tile[ti], &actuals)).then(|| old.clone())
    };
    let tiles: Vec<Arc<TileOutput>> = parallel_map(n_tiles, |ti| {
        reusable(ti).unwrap_or_else(|| Arc::new(compute_tile(engine, ti, &by_tile[ti], &actuals)))
    });
    let recomputed = (0..n_tiles).filter(|&ti| reusable(ti).is_none()).count();
    let t2 = Instant::now();

    let totals = totals(engine, &actuals, &tiles);
    let zones = zone_stats(engine, &actuals, &tiles);
    let cameras = camera_stats(engine, &actuals, &tiles, &zones);
    let blocks = block_stats(engine, &zones, &cameras);
    let t3 = Instant::now();
    let ms = |a: Instant, b: Instant| (b - a).as_secs_f64() * 1000.0;
    Ok(Analysis {
        time_s: state.time_s,
        label: state.label.clone(),
        actuals,
        tiles,
        totals,
        cameras,
        zones,
        blocks,
        timing: Timing {
            cameras_ms: ms(t0, t1),
            tiles_ms: ms(t1, t2),
            stats_ms: ms(t2, t3),
            total_ms: ms(t0, t3),
            tiles_total: n_tiles,
            tiles_recomputed: recomputed,
        },
    })
}

fn sum_layer(tiles: &[Arc<TileOutput>], f: impl Fn(&TileLayers) -> &Region) -> f64 {
    tiles.iter().map(|t| geom::area(f(&t.layers))).sum()
}

fn totals(engine: &CoverageEngine, actuals: &[CameraActual], tiles: &[Arc<TileOutput>]) -> Totals {
    let s = engine.study_area_m2();
    let blind = sum_layer(tiles, |l| &l.blind);
    let unknown = sum_layer(tiles, |l| &l.unknown);
    let degraded_only = sum_layer(tiles, |l| &l.degraded_only);
    let single = sum_layer(tiles, |l| &l.single);
    let double = sum_layer(tiles, |l| &l.double);
    let triple = sum_layer(tiles, |l| &l.triple_plus);
    let confirmed = sum_layer(tiles, |l| &l.confirmed);
    let possible = sum_layer(tiles, |l| &l.possible);
    let static_blind = sum_layer(tiles, |l| &l.static_blind);
    let dynamic_blind = sum_layer(tiles, |l| &l.dynamic_blind);
    let static_in_blind: f64 = tiles
        .iter()
        .map(|t| geom::area(&geom::intersect(&t.layers.blind, &t.layers.static_blind)))
        .sum();
    let (mut w_area, mut w_min, mut w_max) = (0.0, 0.0, 0.0);
    for t in tiles {
        for (zi, za) in &t.zones {
            let w = engine.zones()[*zi].weight;
            w_area += w * za.area;
            w_min += w * za.confirmed;
            w_max += w * za.possible;
        }
    }
    let mut by_status = BTreeMap::new();
    let mut by_env = BTreeMap::new();
    for a in actuals {
        *by_status
            .entry(format!("{:?}", a.status).to_lowercase())
            .or_insert(0) += 1;
        *by_env
            .entry(format!("{:?}", a.envelope.kind).to_lowercase())
            .or_insert(0) += 1;
    }
    Totals {
        study_area_m2: s,
        confirmed_m2: confirmed,
        possible_m2: possible,
        blind_m2: blind,
        unknown_m2: unknown,
        degraded_only_m2: degraded_only,
        single_m2: single,
        double_m2: double,
        triple_plus_m2: triple,
        redundant_m2: sum_layer(tiles, |l| &l.redundant),
        static_blind_m2: static_blind,
        dynamic_blind_m2: dynamic_blind,
        ambiguous_blind_m2: (blind - static_in_blind - dynamic_blind).max(0.0),
        nominal_min_m2: sum_layer(tiles, |l| &l.nominal_min),
        nominal_max_m2: sum_layer(tiles, |l| &l.nominal_max),
        k_min_pct: pct(confirmed, s),
        k_max_pct: pct(possible, s),
        weighted_k_min_pct: pct(w_min, w_area),
        weighted_k_max_pct: pct(w_max, w_area),
        partition_residual_m2: (s - (blind + unknown + degraded_only + single + double + triple))
            .abs(),
        cameras_total: actuals.len(),
        cameras_by_status: by_status,
        cameras_by_envelope: by_env,
        registry_declared_complete: engine.district().registry.declared_complete,
        registry_gap_m2: geom::area(engine.registry_gaps()),
    }
}

fn zone_stats(
    engine: &CoverageEngine,
    actuals: &[CameraActual],
    tiles: &[Arc<TileOutput>],
) -> Vec<ZoneStats> {
    let eps = engine.params().area_epsilon_m2;
    let mut sums: Vec<ZoneAreas> = vec![ZoneAreas::default(); engine.zones().len()];
    for t in tiles {
        for (zi, za) in &t.zones {
            sums[*zi].add(za);
        }
    }
    let mut unique_by_zone: Vec<BTreeMap<usize, f64>> = vec![BTreeMap::new(); engine.zones().len()];
    for t in tiles {
        for c in &t.cameras {
            for (zi, a) in &c.zone_unique {
                *unique_by_zone[*zi].entry(c.camera).or_insert(0.0) += a;
            }
        }
    }
    engine
        .zones()
        .iter()
        .enumerate()
        .map(|(zi, z)| {
            let a = &sums[zi];
            let observers: Vec<String> = actuals
                .iter()
                .filter(|act| {
                    geom::bbox(&act.usable).is_some_and(|b| geom::rects_overlap(&b, &z.bbox, 0.0))
                        && geom::area(&geom::intersect(&act.usable, &z.region)) > eps
                })
                .map(|act| act.camera_id.clone())
                .collect();
            let sole_camera = unique_by_zone[zi]
                .iter()
                .find(|(_, u)| a.confirmed > eps && **u >= a.confirmed - eps.max(1e-6 * a.area))
                .map(|(ci, _)| actuals[*ci].camera_id.clone());
            ZoneStats {
                id: z.id.clone(),
                name: z.name.clone(),
                kind: z.kind,
                block_id: z.block_id.clone(),
                weight: z.weight,
                areas: a.into(),
                k_min_pct: pct(a.confirmed, a.area),
                k_max_pct: pct(a.possible, a.area),
                observers,
                sole_camera,
            }
        })
        .collect()
}

fn camera_stats(
    engine: &CoverageEngine,
    actuals: &[CameraActual],
    tiles: &[Arc<TileOutput>],
    zones: &[ZoneStats],
) -> Vec<CameraStats> {
    let eps = engine.params().area_epsilon_m2;
    let n = actuals.len();
    let mut unique = vec![0.0; n];
    let mut unique_min = vec![0.0; n];
    let mut unique_max = vec![0.0; n];
    let mut zone_unique: Vec<BTreeMap<usize, f64>> = vec![BTreeMap::new(); n];
    for t in tiles {
        for c in &t.cameras {
            unique[c.camera] += c.unique_m2;
            unique_min[c.camera] += c.unique_min_m2;
            unique_max[c.camera] += c.unique_max_m2;
            for (zi, a) in &c.zone_unique {
                *zone_unique[c.camera].entry(*zi).or_insert(0.0) += a;
            }
        }
    }
    let boxes: Vec<_> = actuals.iter().map(|a| geom::bbox(&a.usable)).collect();
    parallel_map(n, |i| {
        let a = &actuals[i];
        let cfg_group = engine
            .district()
            .cameras
            .iter()
            .find(|c| c.id == a.camera_id)
            .and_then(|c| c.group.clone());
        let actual_m2 = geom::area(&a.usable);
        let mut backups: Vec<Backup> = match boxes[i] {
            Some(bi) => (0..n)
                .filter(|&j| j != i)
                .filter(|&j| boxes[j].is_some_and(|bj| geom::rects_overlap(&bi, &bj, 0.0)))
                .filter_map(|j| {
                    let ov = geom::area(&geom::intersect(&a.usable, &actuals[j].usable));
                    (ov > eps).then(|| Backup {
                        camera_id: actuals[j].camera_id.clone(),
                        overlap_m2: ov,
                    })
                })
                .collect(),
            None => Vec::new(),
        };
        backups.sort_by(|x, y| y.overlap_m2.total_cmp(&x.overlap_m2));
        let zone_losses: Vec<ZoneLoss> = zone_unique[i]
            .iter()
            .map(|(zi, lost)| ZoneLoss {
                zone_id: zones[*zi].id.clone(),
                lost_m2: *lost,
                share_of_zone_coverage_pct: pct(*lost, zones[*zi].areas.confirmed_m2),
                weight: zones[*zi].weight,
            })
            .collect();
        // `+ 0.0` убирает отрицательный ноль у пустой суммы.
        let weighted_loss = zone_losses
            .iter()
            .map(|z| z.weight * z.lost_m2)
            .sum::<f64>()
            + 0.0;
        let sole_source_zones = zones
            .iter()
            .filter(|z| z.sole_camera.as_deref() == Some(a.camera_id.as_str()))
            .map(|z| z.id.clone())
            .collect();
        let nominal = a.envelope.nominal.as_ref();
        CameraStats {
            id: a.camera_id.clone(),
            label: engine
                .district()
                .cameras
                .iter()
                .find(|c| c.id == a.camera_id)
                .map(|c| c.label.clone())
                .unwrap_or_default(),
            status: a.status,
            envelope: a.envelope.kind,
            group: cfg_group,
            fov_m2: nominal.map(|g| geom::area(&g.footprint)),
            occluded_m2: nominal.map(|g| geom::area(&g.occluded)),
            nominal_m2: geom::area(&a.envelope.min_usable),
            nominal_possible_m2: geom::area(&a.envelope.max_usable),
            actual_m2,
            reliable_m2: geom::area(&a.reliable),
            possible_m2: geom::area(&a.possible),
            unique_m2: unique[i],
            unique_min_m2: unique_min[i],
            unique_max_m2: unique_max[i],
            unique_uncertain: (unique_max[i] - unique_min[i]) > eps,
            reserved_m2: (actual_m2 - unique[i]).max(0.0),
            weighted_loss,
            zone_losses,
            sole_source_zones,
            backups,
            notes: a.envelope.notes.clone(),
        }
    })
}

fn block_stats(
    engine: &CoverageEngine,
    zones: &[ZoneStats],
    cameras: &[CameraStats],
) -> Vec<BlockStats> {
    engine
        .blocks()
        .iter()
        .map(|b| {
            let mut a = ZoneAreasOut::default();
            let (mut w_area, mut w_min) = (0.0, 0.0);
            let mut observing = BTreeSet::new();
            for &zi in &b.zone_indices {
                let z = &zones[zi];
                let s = &z.areas;
                a.area_m2 += s.area_m2;
                a.confirmed_m2 += s.confirmed_m2;
                a.possible_m2 += s.possible_m2;
                a.blind_m2 += s.blind_m2;
                a.unknown_m2 += s.unknown_m2;
                a.degraded_only_m2 += s.degraded_only_m2;
                a.single_m2 += s.single_m2;
                a.double_m2 += s.double_m2;
                a.triple_plus_m2 += s.triple_plus_m2;
                a.redundant_m2 += s.redundant_m2;
                a.static_blind_m2 += s.static_blind_m2;
                a.dynamic_blind_m2 += s.dynamic_blind_m2;
                w_area += z.weight * s.area_m2;
                w_min += z.weight * s.confirmed_m2;
                observing.extend(z.observers.iter().cloned());
            }
            let zone_ids: BTreeSet<&str> = b
                .zone_indices
                .iter()
                .map(|&zi| zones[zi].id.as_str())
                .collect();
            let sole_source_cameras = cameras
                .iter()
                .filter(|c| {
                    c.sole_source_zones
                        .iter()
                        .any(|z| zone_ids.contains(z.as_str()))
                })
                .map(|c| c.id.clone())
                .collect();
            // Камера, при отказе которой квартал теряет наибольшую долю покрытия.
            let dominant = cameras
                .iter()
                .map(|c| {
                    let lost: f64 = c
                        .zone_losses
                        .iter()
                        .filter(|z| zone_ids.contains(z.zone_id.as_str()))
                        .map(|z| z.lost_m2)
                        .sum();
                    (c.id.as_str(), lost)
                })
                .filter(|(_, lost)| *lost > engine.params().area_epsilon_m2)
                .max_by(|x, y| x.1.total_cmp(&y.1));
            BlockStats {
                dominant_camera: dominant.map(|(id, _)| id.to_string()),
                dominant_loss_m2: dominant.map_or(0.0, |(_, l)| l),
                dominant_share_pct: dominant.map_or(0.0, |(_, l)| pct(l, a.confirmed_m2)),
                id: b.id.clone(),
                name: b.name.clone(),
                profile: b.profile.clone(),
                k_min_pct: pct(a.confirmed_m2, a.area_m2),
                k_max_pct: pct(a.possible_m2, a.area_m2),
                weighted_k_min_pct: pct(w_min, w_area),
                areas: a,
                cameras_observing: observing.into_iter().collect(),
                sole_source_cameras,
            }
        })
        .collect()
}

/// Имена слоёв для экспорта и визуализации.
pub const LAYER_NAMES: [&str; 13] = [
    "confirmed",
    "possible",
    "blind",
    "unknown",
    "degraded_only",
    "single",
    "double",
    "triple_plus",
    "redundant",
    "static_blind",
    "dynamic_blind",
    "nominal_min",
    "nominal_max",
];

impl Analysis {
    /// Слой района, собранный из плиток (без растворения швов).
    pub fn layer(&self, name: &str) -> Option<Region> {
        let mut polys = Vec::new();
        for t in &self.tiles {
            polys.extend(Analysis::layer_of(&t.layers, name)?.0.iter().cloned());
        }
        Some(MultiPolygon::new(polys))
    }

    /// Слой с растворёнными границами плиток (для экспорта).
    pub fn dissolved_layer(&self, name: &str) -> Option<Region> {
        let parts: Vec<&Region> = self
            .tiles
            .iter()
            .map(|t| Analysis::layer_of(&t.layers, name))
            .collect::<Option<_>>()?;
        Some(geom::union_all(parts))
    }

    pub(crate) fn layer_of<'a>(l: &'a TileLayers, name: &str) -> Option<&'a Region> {
        Some(match name {
            "confirmed" => &l.confirmed,
            "possible" => &l.possible,
            "blind" => &l.blind,
            "unknown" => &l.unknown,
            "degraded_only" => &l.degraded_only,
            "single" => &l.single,
            "double" => &l.double,
            "triple_plus" => &l.triple_plus,
            "redundant" => &l.redundant,
            "static_blind" => &l.static_blind,
            "dynamic_blind" => &l.dynamic_blind,
            "nominal_min" => &l.nominal_min,
            "nominal_max" => &l.nominal_max,
            _ => return None,
        })
    }

    /// Уникальная область камеры (собранная из плиток).
    pub fn unique_region(&self, camera_idx: usize) -> Region {
        let mut polys = Vec::new();
        for t in &self.tiles {
            for c in &t.cameras {
                if c.camera == camera_idx {
                    polys.extend(c.unique.0.iter().cloned());
                }
            }
        }
        MultiPolygon::new(polys)
    }

    pub fn camera_index(&self, id: &str) -> Option<usize> {
        self.actuals.iter().position(|a| a.camera_id == id)
    }

    pub fn camera(&self, id: &str) -> Option<&CameraStats> {
        self.cameras.iter().find(|c| c.id == id)
    }
}
