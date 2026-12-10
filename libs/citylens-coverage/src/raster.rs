//! Растровая альтернатива точному полигональному расчёту — для сравнения
//! погрешности и затрат ресурсов (0.5 / 1 / 2 / 5 м).
//!
//! Каждая область растеризуется построчно (scanline, правило чётности по
//! центрам ячеек). Для ячейки хранится число камер, видящих её центр.
//! Растр используется только для исследования; основной расчёт — полигональный.

use std::time::Instant;

use geo::{BoundingRect, LineString};
use serde::Serialize;

use crate::analysis::Analysis;
use crate::engine::CoverageEngine;
use crate::geom::Region;

/// Сетка счётчиков покрытия.
#[derive(Debug, Clone)]
pub struct Grid {
    pub x0: f64,
    pub y0: f64,
    pub cell: f64,
    pub nx: usize,
    pub ny: usize,
    pub data: Vec<u8>,
}

impl Grid {
    pub fn new(bounds: [f64; 4], cell: f64) -> Self {
        let nx = ((bounds[2] - bounds[0]) / cell).ceil().max(1.0) as usize;
        let ny = ((bounds[3] - bounds[1]) / cell).ceil().max(1.0) as usize;
        Self {
            x0: bounds[0],
            y0: bounds[1],
            cell,
            nx,
            ny,
            data: vec![0; nx * ny],
        }
    }

    /// Увеличивает счётчик ячеек, центры которых лежат внутри области.
    pub fn add_region(&mut self, region: &Region) {
        let Some(bb) = region.bounding_rect() else {
            return;
        };
        let rings: Vec<&LineString<f64>> = region
            .0
            .iter()
            .flat_map(|p| std::iter::once(p.exterior()).chain(p.interiors()))
            .collect();
        let row0 = (((bb.min().y - self.y0) / self.cell) - 0.5)
            .floor()
            .max(0.0) as usize;
        let row1 = ((((bb.max().y - self.y0) / self.cell) - 0.5).ceil().max(0.0) as usize)
            .min(self.ny.saturating_sub(1));
        let mut xs: Vec<f64> = Vec::new();
        for row in row0..=row1 {
            let yc = self.y0 + (row as f64 + 0.5) * self.cell;
            xs.clear();
            for ring in &rings {
                for w in ring.0.windows(2) {
                    let (a, b) = (w[0], w[1]);
                    if (a.y > yc) != (b.y > yc) {
                        xs.push(a.x + (yc - a.y) * (b.x - a.x) / (b.y - a.y));
                    }
                }
            }
            xs.sort_by(f64::total_cmp);
            for pair in xs.as_chunks::<2>().0 {
                // Ячейки с центрами в [pair[0], pair[1]).
                let c0 = ((pair[0] - self.x0) / self.cell - 0.5).ceil().max(0.0) as usize;
                let c1f = ((pair[1] - self.x0) / self.cell - 0.5).ceil();
                if c1f <= 0.0 {
                    continue;
                }
                let c1 = (c1f as usize).min(self.nx);
                let base = row * self.nx;
                for v in &mut self.data[base + c0.min(c1)..base + c1] {
                    *v = v.saturating_add(1);
                }
            }
        }
    }

    pub fn cell_area(&self) -> f64 {
        self.cell * self.cell
    }
}

/// Результат растрового расчёта при одном размере ячейки.
#[derive(Debug, Clone, Serialize)]
pub struct RasterRun {
    pub cell_m: f64,
    pub cells: usize,
    /// Память сеток: S, кратность фактического покрытия, возможное покрытие (байт).
    pub grid_bytes: usize,
    pub compute_ms: f64,
    pub study_m2: f64,
    pub confirmed_m2: f64,
    pub redundant_m2: f64,
    pub blind_m2: f64,
    pub err_study_pct: f64,
    pub err_confirmed_pct: f64,
    pub err_redundant_pct: f64,
    pub err_blind_pct: f64,
}

/// Эталонные (точные полигональные) значения для сравнения.
#[derive(Debug, Clone, Serialize)]
pub struct ExactReference {
    pub study_m2: f64,
    pub confirmed_m2: f64,
    pub redundant_m2: f64,
    pub blind_m2: f64,
    pub evaluate_ms: f64,
    /// Вершин во всех слоях плиток (оценка объёма полигональных данных).
    pub layer_vertices: usize,
}

fn rel_err(v: f64, exact: f64) -> f64 {
    if exact.abs() < 1e-9 {
        0.0
    } else {
        100.0 * (v - exact) / exact
    }
}

/// Растровый расчёт того же состояния, что и `analysis`.
pub fn raster_run(engine: &CoverageEngine, analysis: &Analysis, cell: f64) -> RasterRun {
    let t0 = Instant::now();
    let bounds = engine.district().bounds;
    let mut study = Grid::new(bounds, cell);
    study.add_region(engine.study());
    let mut usable = Grid::new(bounds, cell);
    let mut possible = Grid::new(bounds, cell);
    for a in &analysis.actuals {
        usable.add_region(&a.usable);
        possible.add_region(&a.possible);
    }
    possible.add_region(engine.registry_gaps());
    let ca = study.cell_area();
    let (mut s, mut conf, mut red, mut blind) = (0usize, 0usize, 0usize, 0usize);
    for i in 0..study.data.len() {
        if study.data[i] == 0 {
            continue;
        }
        s += 1;
        if usable.data[i] >= 1 {
            conf += 1;
        }
        if usable.data[i] >= 2 {
            red += 1;
        }
        if possible.data[i] == 0 && usable.data[i] == 0 {
            blind += 1;
        }
    }
    let compute_ms = t0.elapsed().as_secs_f64() * 1e3;
    let t = &analysis.totals;
    RasterRun {
        cell_m: cell,
        cells: study.data.len(),
        grid_bytes: study.data.len() * 3,
        compute_ms,
        study_m2: s as f64 * ca,
        confirmed_m2: conf as f64 * ca,
        redundant_m2: red as f64 * ca,
        blind_m2: blind as f64 * ca,
        err_study_pct: rel_err(s as f64 * ca, t.study_area_m2),
        err_confirmed_pct: rel_err(conf as f64 * ca, t.confirmed_m2),
        err_redundant_pct: rel_err(red as f64 * ca, t.redundant_m2),
        err_blind_pct: rel_err(blind as f64 * ca, t.blind_m2),
    }
}

/// Эталонные значения точного расчёта.
pub fn exact_reference(analysis: &Analysis) -> ExactReference {
    let t = &analysis.totals;
    let layer_vertices = analysis
        .tiles
        .iter()
        .map(|tile| {
            let l = &tile.layers;
            [
                &l.confirmed,
                &l.possible,
                &l.blind,
                &l.unknown,
                &l.degraded_only,
                &l.single,
                &l.double,
                &l.triple_plus,
            ]
            .iter()
            .map(|r| crate::geom::vertex_count(r))
            .sum::<usize>()
        })
        .sum();
    ExactReference {
        study_m2: t.study_area_m2,
        confirmed_m2: t.confirmed_m2,
        redundant_m2: t.redundant_m2,
        blind_m2: t.blind_m2,
        evaluate_ms: analysis.timing.total_ms,
        layer_vertices,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::geom::{inscribed_circle, rect_region};
    use geo::MultiPolygon;

    #[test]
    fn rectangle_aligned_to_grid_is_exact() {
        let mut g = Grid::new([0.0, 0.0, 20.0, 20.0], 1.0);
        g.add_region(&rect_region(2.0, 3.0, 12.0, 8.0));
        let n = g.data.iter().filter(|&&v| v > 0).count();
        assert_eq!(n, 50);
    }

    #[test]
    fn hole_is_not_filled_and_overlap_is_counted() {
        let mut g = Grid::new([0.0, 0.0, 20.0, 20.0], 0.5);
        let outer = rect_region(0.0, 0.0, 10.0, 10.0);
        let hole = rect_region(4.0, 4.0, 6.0, 6.0);
        g.add_region(&crate::geom::subtract(&outer, &hole));
        g.add_region(&rect_region(5.0, 0.0, 15.0, 10.0));
        let covered = g.data.iter().filter(|&&v| v >= 1).count() as f64 * g.cell_area();
        let double = g.data.iter().filter(|&&v| v >= 2).count() as f64 * g.cell_area();
        // Объединение: 150 − 2 (половина дыры, не покрытая вторым) = 148.
        assert!((covered - 148.0).abs() < 1e-9, "{covered}");
        // Пересечение: [5,10]×[0,10] = 50 минус часть дыры [5,6]×[4,6] = 2 → 48.
        assert!((double - 48.0).abs() < 1e-9, "{double}");
    }

    #[test]
    fn circle_error_decreases_with_cell_size() {
        let c = MultiPolygon::new(vec![inscribed_circle(
            geo::Coord { x: 50.0, y: 50.0 },
            20.0,
            256,
        )]);
        let exact = crate::geom::area(&c);
        let err = |cell: f64| {
            let mut g = Grid::new([0.0, 0.0, 100.0, 100.0], cell);
            g.add_region(&c);
            let a = g.data.iter().filter(|&&v| v > 0).count() as f64 * g.cell_area();
            (a - exact).abs() / exact
        };
        assert!(err(0.5) < err(5.0));
        assert!(err(0.5) < 0.01);
    }
}
