//! Плиточный расчёт слоёв покрытия.
//!
//! Территория разбита на квадратные плитки. Внутри плитки по областям камер
//! строятся уровни кратности `L_k = {p : p покрыта ≥ k камерами}` рекуррентно:
//! `L_k ← L_k ∪ (L_{k−1} ∩ V)` для каждой новой области `V`, сверху вниз.
//! Это точное полигональное вычисление без растра. Плитки не пересекаются,
//! поэтому площади складываются без двойного учёта, а изменение одной камеры
//! затрагивает только плитки её области (инкрементальный пересчёт).

use std::hash::{DefaultHasher, Hash, Hasher};

use geo::{BoundingRect, MultiPolygon};

use crate::engine::{CameraActual, CoverageEngine, EnvelopeKind};
use crate::geom::{self, Region};

/// Слои одной плитки (или всего района после сборки).
#[derive(Debug, Clone)]
pub struct TileLayers {
    /// C_min — подтверждённое покрытие.
    pub confirmed: Region,
    /// C_max — максимально возможное покрытие.
    pub possible: Region,
    // Взаимоисключающие категории, разбивающие S.
    pub blind: Region,
    pub unknown: Region,
    pub degraded_only: Region,
    pub single: Region,
    pub double: Region,
    pub triple_plus: Region,
    // Тематические слои.
    /// Покрыто ≥ 2 камерами (с учётом ухудшенного наблюдения).
    pub redundant: Region,
    /// S \ N_max — не наблюдается даже при исправной инфраструктуре.
    pub static_blind: Region,
    /// Подтверждённая слепая зона внутри известного номинального покрытия.
    pub dynamic_blind: Region,
    /// N_min — известное номинальное покрытие.
    pub nominal_min: Region,
    /// N_max — возможное номинальное покрытие.
    pub nominal_max: Region,
}

/// Вклад камеры в плитке.
#[derive(Debug, Clone)]
pub struct CameraTilePart {
    pub camera: usize,
    pub reliable_m2: f64,
    pub usable_m2: f64,
    pub possible_m2: f64,
    pub unique: Region,
    pub unique_m2: f64,
    pub unique_min_m2: f64,
    pub unique_max_m2: f64,
    /// Площадь уникального вклада по зонам: (индекс зоны, м²).
    pub zone_unique: Vec<(usize, f64)>,
}

/// Площади категорий для части зоны в плитке, м².
#[derive(Debug, Clone, Default, PartialEq)]
pub struct ZoneAreas {
    pub area: f64,
    pub confirmed: f64,
    pub possible: f64,
    pub blind: f64,
    pub unknown: f64,
    pub degraded_only: f64,
    pub single: f64,
    pub double: f64,
    pub triple_plus: f64,
    pub redundant: f64,
    pub static_blind: f64,
    pub dynamic_blind: f64,
}

impl ZoneAreas {
    pub fn add(&mut self, o: &ZoneAreas) {
        self.area += o.area;
        self.confirmed += o.confirmed;
        self.possible += o.possible;
        self.blind += o.blind;
        self.unknown += o.unknown;
        self.degraded_only += o.degraded_only;
        self.single += o.single;
        self.double += o.double;
        self.triple_plus += o.triple_plus;
        self.redundant += o.redundant;
        self.static_blind += o.static_blind;
        self.dynamic_blind += o.dynamic_blind;
    }
}

/// Результат по плитке.
#[derive(Debug, Clone)]
pub struct TileOutput {
    pub key: u64,
    pub layers: TileLayers,
    pub cameras: Vec<CameraTilePart>,
    pub zones: Vec<(usize, ZoneAreas)>,
}

/// Ключ входных данных плитки: меняется только при изменении затрагивающих её камер.
pub fn tile_key(tile_idx: usize, cams: &[usize], actuals: &[CameraActual]) -> u64 {
    let mut h = DefaultHasher::new();
    tile_idx.hash(&mut h);
    for &ci in cams {
        ci.hash(&mut h);
        actuals[ci].state_key.hash(&mut h);
    }
    h.finish()
}

/// Уровни кратности покрытия `L_1 ⊇ … ⊇ L_k`.
pub fn coverage_levels(parts: &[&Region], k: usize) -> Vec<Region> {
    let mut levels: Vec<Region> = vec![geom::empty(); k];
    for part in parts {
        if geom::is_empty(part) {
            continue;
        }
        for j in (1..k).rev() {
            let add = geom::intersect(&levels[j - 1], part);
            if !geom::is_empty(&add) {
                levels[j] = geom::union(&levels[j], &add);
            }
        }
        levels[0] = geom::union(&levels[0], part);
    }
    levels
}

fn clip(region: &Region, rect_region: &Region, rect: &geo::Rect<f64>) -> Region {
    match region.bounding_rect() {
        None => geom::empty(),
        Some(b)
            if b.min().x >= rect.min().x
                && b.min().y >= rect.min().y
                && b.max().x <= rect.max().x
                && b.max().y <= rect.max().y =>
        {
            region.clone()
        }
        Some(b) if !geom::rects_overlap(&b, rect, 0.0) => geom::empty(),
        Some(_) => geom::intersect(region, rect_region),
    }
}

struct Clipped {
    reliable: Region,
    usable: Region,
    possible: Region,
    nominal_min: Region,
    nominal_max: Region,
}

/// Расчёт одной плитки.
pub fn compute_tile(
    engine: &CoverageEngine,
    tile_idx: usize,
    cams: &[usize],
    actuals: &[CameraActual],
) -> TileOutput {
    let tile = &engine.tiles()[tile_idx];
    let rect_region = MultiPolygon::new(vec![tile.rect.to_polygon()]);
    let eps = engine.params().area_epsilon_m2;
    let clipped: Vec<(usize, Clipped)> = cams
        .iter()
        .map(|&ci| {
            let a = &actuals[ci];
            let env = &a.envelope;
            let known_geometry =
                matches!(env.kind, EnvelopeKind::Exact | EnvelopeKind::Approximate);
            (
                ci,
                Clipped {
                    reliable: clip(&a.reliable, &rect_region, &tile.rect),
                    usable: clip(&a.usable, &rect_region, &tile.rect),
                    possible: clip(&a.possible, &rect_region, &tile.rect),
                    nominal_min: if known_geometry {
                        clip(&env.min_usable, &rect_region, &tile.rect)
                    } else {
                        geom::empty()
                    },
                    nominal_max: clip(&env.max_usable, &rect_region, &tile.rect),
                },
            )
        })
        .collect();

    let rel: Vec<&Region> = clipped.iter().map(|(_, c)| &c.reliable).collect();
    let usa: Vec<&Region> = clipped.iter().map(|(_, c)| &c.usable).collect();
    let pos: Vec<&Region> = clipped.iter().map(|(_, c)| &c.possible).collect();
    let lr = coverage_levels(&rel, 3);
    let la = coverage_levels(&usa, 2);
    let lp = coverage_levels(&pos, 2);

    let confirmed = la[0].clone();
    let possible = geom::union(&lp[0], &tile.gaps);
    let nominal_min = geom::union_all(clipped.iter().map(|(_, c)| &c.nominal_min));
    let nominal_max = geom::union(
        &geom::union_all(clipped.iter().map(|(_, c)| &c.nominal_max)),
        &tile.gaps,
    );
    let blind = geom::subtract(&tile.study, &possible);
    let layers = TileLayers {
        unknown: geom::subtract(&possible, &confirmed),
        degraded_only: geom::subtract(&confirmed, &lr[0]),
        single: geom::subtract(&lr[0], &lr[1]),
        double: geom::subtract(&lr[1], &lr[2]),
        triple_plus: lr[2].clone(),
        redundant: la[1].clone(),
        static_blind: geom::subtract(&tile.study, &nominal_max),
        dynamic_blind: geom::intersect(&blind, &nominal_min),
        blind,
        confirmed,
        possible,
        nominal_min,
        nominal_max,
    };

    // Покрытие ≥ 2 возможными источниками или участок неполного реестра.
    let others_possible = geom::union(&lp[1], &tile.gaps);
    let cameras = clipped
        .iter()
        .map(|(ci, c)| {
            let unique = geom::subtract(&c.usable, &la[1]);
            let unique_min = geom::subtract(&c.usable, &others_possible);
            let others_min = geom::union(&la[1], &geom::subtract(&la[0], &c.usable));
            let unique_max = geom::subtract(&c.possible, &others_min);
            let zone_unique = if geom::area(&unique) > eps {
                tile.zones
                    .iter()
                    .filter_map(|(zi, zr)| {
                        let a = geom::area(&geom::intersect(&unique, zr));
                        (a > eps).then_some((*zi, a))
                    })
                    .collect()
            } else {
                Vec::new()
            };
            CameraTilePart {
                camera: *ci,
                reliable_m2: geom::area(&c.reliable),
                usable_m2: geom::area(&c.usable),
                possible_m2: geom::area(&c.possible),
                unique_m2: geom::area(&unique),
                unique_min_m2: geom::area(&unique_min),
                unique_max_m2: geom::area(&unique_max),
                unique,
                zone_unique,
            }
        })
        .collect();

    let zones = tile
        .zones
        .iter()
        .map(|(zi, zr)| {
            let a = |r: &Region| geom::area(&geom::intersect(zr, r));
            (
                *zi,
                ZoneAreas {
                    area: geom::area(zr),
                    confirmed: a(&layers.confirmed),
                    possible: a(&layers.possible),
                    blind: a(&layers.blind),
                    unknown: a(&layers.unknown),
                    degraded_only: a(&layers.degraded_only),
                    single: a(&layers.single),
                    double: a(&layers.double),
                    triple_plus: a(&layers.triple_plus),
                    redundant: a(&layers.redundant),
                    static_blind: a(&layers.static_blind),
                    dynamic_blind: a(&layers.dynamic_blind),
                },
            )
        })
        .collect();

    TileOutput {
        key: tile_key(tile_idx, cams, actuals),
        layers,
        cameras,
        zones,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::geom::{area, rect_region};

    #[test]
    fn levels_count_multiplicity_exactly() {
        let a = rect_region(0.0, 0.0, 10.0, 10.0);
        let b = rect_region(5.0, 0.0, 15.0, 10.0);
        let c = rect_region(7.0, 0.0, 20.0, 10.0);
        let l = coverage_levels(&[&a, &b, &c], 3);
        assert!((area(&l[0]) - 200.0).abs() < 1e-9);
        // ≥2: [5,15] (длина 10) по ширине 10 → 100.
        assert!((area(&l[1]) - 100.0).abs() < 1e-9);
        // ≥3: [7,10] → 30.
        assert!((area(&l[2]) - 30.0).abs() < 1e-9);
    }
}
