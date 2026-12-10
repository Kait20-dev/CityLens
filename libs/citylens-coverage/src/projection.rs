//! Проективные преобразования изображение ↔ плоскость земли.
//!
//! Нормализованные координаты изображения: `u` вправо, `v` вниз, оба в `[0, 1]`
//! (как в контракте Visibility). Гомография переводит их в однородные координаты
//! наземной плоскости. Перед переносом полигона на землю он отсекается линией
//! горизонта: проективное отображение переводит отрезки в отрезки только по одну
//! сторону от неё, а точки за горизонтом не лежат на земле перед камерой.

use geo::Coord;
use serde::{Deserialize, Serialize};

use crate::error::{CoverageError, Result};
use crate::geom::{self, clip_halfplane, polygon_from_ring, Region};

/// Матрица 3×3 в порядке строк.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct Homography(pub [f64; 9]);

impl Homography {
    /// Единичная матрица.
    pub fn identity() -> Self {
        Self([1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0])
    }

    /// Применяет матрицу к однородной точке `(x, y, 1)`.
    pub fn apply_h(&self, x: f64, y: f64) -> [f64; 3] {
        let m = &self.0;
        [
            m[0] * x + m[1] * y + m[2],
            m[3] * x + m[4] * y + m[5],
            m[6] * x + m[7] * y + m[8],
        ]
    }

    /// Применяет матрицу и выполняет деление на однородную координату.
    pub fn apply(&self, p: Coord<f64>) -> Option<Coord<f64>> {
        let [x, y, w] = self.apply_h(p.x, p.y);
        if w.abs() < 1e-15 {
            return None;
        }
        Some(Coord { x: x / w, y: y / w })
    }

    /// Произведение `self · rhs`.
    pub fn mul(&self, rhs: &Homography) -> Homography {
        let a = &self.0;
        let b = &rhs.0;
        let mut out = [0.0; 9];
        for r in 0..3 {
            for c in 0..3 {
                out[r * 3 + c] = (0..3).map(|k| a[r * 3 + k] * b[k * 3 + c]).sum();
            }
        }
        Homography(out)
    }

    /// Определитель.
    pub fn determinant(&self) -> f64 {
        let m = &self.0;
        m[0] * (m[4] * m[8] - m[5] * m[7]) - m[1] * (m[3] * m[8] - m[5] * m[6])
            + m[2] * (m[3] * m[7] - m[4] * m[6])
    }

    /// Обратная матрица.
    pub fn inverse(&self) -> Result<Homography> {
        let m = &self.0;
        if !m.iter().all(|v| v.is_finite()) {
            return Err(CoverageError::SingularMatrix("non-finite entries".into()));
        }
        let det = self.determinant();
        let scale = m.iter().map(|v| v.abs()).fold(0.0, f64::max).powi(3);
        if det.abs() <= 1e-12 * scale.max(1e-300) {
            return Err(CoverageError::SingularMatrix(format!("det = {det:e}")));
        }
        let inv = [
            m[4] * m[8] - m[5] * m[7],
            m[2] * m[7] - m[1] * m[8],
            m[1] * m[5] - m[2] * m[4],
            m[5] * m[6] - m[3] * m[8],
            m[0] * m[8] - m[2] * m[6],
            m[2] * m[3] - m[0] * m[5],
            m[3] * m[7] - m[4] * m[6],
            m[1] * m[6] - m[0] * m[7],
            m[0] * m[4] - m[1] * m[3],
        ];
        Ok(Homography(inv.map(|v| v / det)))
    }
}

/// Подобие плоскости: поворот, масштаб и перенос из системы наземной плоскости
/// камеры в локальную систему района. Нужна для геопривязки: метрическая
/// калибровка задаёт плоскость с точностью до такого преобразования.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct Similarity2 {
    pub scale: f64,
    pub rotation_deg: f64,
    pub tx: f64,
    pub ty: f64,
}

impl Similarity2 {
    /// Матрица подобия как гомография.
    pub fn to_homography(&self) -> Homography {
        let (s, c) = self.rotation_deg.to_radians().sin_cos();
        let k = self.scale;
        Homography([k * c, -k * s, self.tx, k * s, k * c, self.ty, 0.0, 0.0, 1.0])
    }
}

/// Отображение нормализованного изображения на наземную плоскость района.
#[derive(Debug, Clone)]
pub struct ImageToGround {
    /// Матрица изображение → локальные метры района.
    pub h: Homography,
    /// Знак однородной координаты для точек перед камерой.
    pub valid_sign: f64,
    /// Предельная дальность переноса, м (точки у горизонта отсекаются).
    pub far_limit_m: f64,
    /// Положение камеры на плоскости, если известно (для ограничения дальности).
    pub camera_xy: Option<Coord<f64>>,
}

impl ImageToGround {
    /// Создаёт отображение по матрице и опорной точке изображения, заведомо
    /// лежащей на земле (обычно середина нижнего края кадра).
    pub fn from_matrix(
        h: Homography,
        reference_uv: Coord<f64>,
        far_limit_m: f64,
        camera_xy: Option<Coord<f64>>,
    ) -> Result<Self> {
        h.inverse()?;
        let w = h.apply_h(reference_uv.x, reference_uv.y)[2];
        if w.abs() < 1e-15 || !w.is_finite() {
            return Err(CoverageError::SingularMatrix(
                "reference point maps to the horizon".into(),
            ));
        }
        Ok(Self {
            h,
            valid_sign: w.signum(),
            far_limit_m,
            camera_xy,
        })
    }

    /// Переносит полигон изображения на землю. Часть полигона за горизонтом и
    /// дальше `far_limit_m` отсекается. Возвращает пустую область, если на землю
    /// не попадает ничего.
    pub fn project_polygon(&self, uv: &[[f64; 2]]) -> Region {
        if uv.len() < 3 {
            return geom::empty();
        }
        let ring: Vec<Coord<f64>> = uv
            .iter()
            .map(|p| Coord {
                x: p[0].clamp(0.0, 1.0),
                y: p[1].clamp(0.0, 1.0),
            })
            .collect();
        let m = &self.h.0;
        // w(u, v) = m6·u + m7·v + m8 — линейна, значит «перед горизонтом» —
        // полуплоскость в координатах изображения. Порог w_min ограничивает
        // дальность переносимых точек величиной far_limit_m.
        let max_xy = ring
            .iter()
            .map(|c| {
                let [x, y, _] = self.h.apply_h(c.x, c.y);
                x.abs().max(y.abs())
            })
            .fold(0.0, f64::max)
            .max(1.0);
        let offset = self
            .camera_xy
            .map(|c| c.x.abs().max(c.y.abs()))
            .unwrap_or(0.0);
        let w_min = max_xy / (self.far_limit_m + offset).max(1.0);
        let s = self.valid_sign;
        let clipped = clip_halfplane(&ring, s * m[6], s * m[7], s * m[8] - w_min);
        if clipped.len() < 3 {
            return geom::empty();
        }
        let ground: Vec<Coord<f64>> = clipped.iter().filter_map(|c| self.h.apply(*c)).collect();
        if ground.len() != clipped.len() {
            return geom::empty();
        }
        match polygon_from_ring(ground) {
            Some(poly) => geom::sanitize_polygon(&poly, "projected image polygon")
                .unwrap_or_else(|_| geom::empty()),
            None => geom::empty(),
        }
    }

    /// Переносит набор полигонов изображения на землю и объединяет их.
    pub fn project_polygons(&self, polys: &[Vec<[f64; 2]>]) -> Region {
        let parts: Vec<Region> = polys.iter().map(|p| self.project_polygon(p)).collect();
        geom::union_all(parts.iter())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn inverse_roundtrip() {
        let h = Homography([2.0, 0.1, 3.0, -0.2, 1.5, 4.0, 0.001, 0.002, 1.0]);
        let inv = h.inverse().unwrap();
        let p = Coord { x: 0.3, y: 0.7 };
        let q = inv.apply(h.apply(p).unwrap()).unwrap();
        assert!((q.x - p.x).abs() < 1e-12 && (q.y - p.y).abs() < 1e-12);
    }

    #[test]
    fn singular_matrix_is_rejected() {
        let h = Homography([1.0, 2.0, 3.0, 2.0, 4.0, 6.0, 0.0, 0.0, 1.0]);
        assert!(h.inverse().is_err());
    }

    #[test]
    fn similarity_maps_unit_square() {
        let s = Similarity2 {
            scale: 2.0,
            rotation_deg: 90.0,
            tx: 10.0,
            ty: 0.0,
        };
        let p = s.to_homography().apply(Coord { x: 1.0, y: 0.0 }).unwrap();
        assert!((p.x - 10.0).abs() < 1e-12 && (p.y - 2.0).abs() < 1e-12);
    }

    #[test]
    fn affine_projection_preserves_area_scale() {
        // Аффинная «гомография»: 1 нормализованная единица = 20 м.
        let h = Homography([20.0, 0.0, 0.0, 0.0, 20.0, 0.0, 0.0, 0.0, 1.0]);
        let map = ImageToGround::from_matrix(h, Coord { x: 0.5, y: 1.0 }, 1000.0, None).unwrap();
        let region = map.project_polygon(&[[0.0, 0.0], [0.5, 0.0], [0.5, 0.5], [0.0, 0.5]]);
        assert!((geom::area(&region) - 100.0).abs() < 1e-9);
    }
}
