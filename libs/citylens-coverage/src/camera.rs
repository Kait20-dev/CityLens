//! Модель камеры: конфигурация, проекция «камера-обскура» и геометрическое поле
//! зрения на плоскости земли.
//!
//! Система координат мира: x — восток, y — север, z — вверх, метры. Азимут
//! отсчитывается по часовой стрелке от севера, наклон — вниз от горизонтали.
//! Крен считается нулевым. Дисторсия объектива не моделируется.
//!
//! Поле зрения на земле строится точно: пирамида обзора задаётся четырьмя
//! полупространствами через центр камеры; их пересечение с плоскостью z = 0 —
//! четыре полуплоскости. Отсечение ими круга дальности даёт выпуклый
//! многоугольник. Лучи выше горизонта не пересекают землю и автоматически не
//! дают вклада, а ограничение дальности делает результат конечным при любом
//! наклоне.

use geo::{Contains, Coord, MultiPolygon, Point, Polygon};
use serde::{Deserialize, Serialize};

use crate::error::{CoverageError, Result};
use crate::geom::{self, clip_halfplane, inscribed_circle, polygon_from_ring, Region};
use crate::projection::{Homography, ImageToGround, Similarity2};

/// Тип установки камеры.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, Hash)]
#[serde(rename_all = "snake_case")]
pub enum MountType {
    Pole,
    Facade,
    Mast,
    TrafficLight,
}

/// Заявленный статус камеры по последней телеметрии.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, Hash)]
#[serde(rename_all = "snake_case")]
pub enum CameraStatus {
    /// Работает штатно.
    Online,
    /// Работает с ухудшенным качеством изображения.
    Degraded,
    /// Отключение подтверждено.
    Offline,
    /// Состояние неизвестно. Не равно отключению.
    Unknown,
}

/// Достоверность геометрии установки.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum GeometryConfidence {
    /// Положение и ориентация измерены.
    Surveyed,
    /// Известны приближённо, с оценками погрешностей.
    Approximate {
        azimuth_sigma_deg: f64,
        tilt_sigma_deg: f64,
        height_sigma_m: f64,
    },
    /// Известно только положение; ориентация и высота неизвестны.
    PositionOnly,
}

/// Готовый полигон покрытия, переданный извне (например, обследованием).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct PreparedCoverage {
    /// Полигоны в локальных метрах района: `[внешнее кольцо, отверстия...]`.
    pub polygons: Vec<Vec<Vec<[f64; 2]>>>,
    /// Учтены ли в полигоне статические препятствия.
    #[serde(default)]
    pub includes_occlusion: bool,
}

/// Внешняя гомография изображение → наземная плоскость камеры и её геопривязка.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct GroundMappingConfig {
    /// Нормализованное изображение → метрическая плоскость калибровки (строки 3×3).
    pub image_to_plane: Homography,
    /// Плоскость калибровки → локальная система района. Без неё маски нельзя
    /// перенести на карту: метрическая калибровка не задаёт абсолютных координат.
    #[serde(default)]
    pub plane_to_district: Option<Similarity2>,
}

/// Конфигурация камеры (вход библиотеки).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct CameraConfig {
    pub id: String,
    #[serde(default)]
    pub label: String,
    /// Положение в локальных метрах; `None` — камера в реестре, место неизвестно.
    pub position: Option<[f64; 2]>,
    /// Высота установки над землёй, м.
    pub height_m: Option<f64>,
    /// Азимут оптической оси, градусы по часовой от севера.
    pub azimuth_deg: Option<f64>,
    /// Наклон оси вниз от горизонтали, градусы.
    pub tilt_deg: Option<f64>,
    pub hfov_deg: f64,
    pub vfov_deg: f64,
    /// Разрешение `[ширина, высота]`, пиксели.
    pub resolution: [u32; 2],
    /// Максимальная полезная наклонная дальность, м.
    pub max_range_m: f64,
    pub mount: MountType,
    pub status: CameraStatus,
    /// Время последней телеметрии, секунды от начала сценария.
    #[serde(default)]
    pub last_telemetry_s: Option<f64>,
    #[serde(default = "default_geometry_version")]
    pub geometry_version: u32,
    pub geometry: GeometryConfidence,
    #[serde(default)]
    pub ground_mapping: Option<GroundMappingConfig>,
    /// Статическая маска плохой видимости в нормализованных координатах кадра.
    #[serde(default)]
    pub bad_visibility_mask: Vec<Vec<[f64; 2]>>,
    #[serde(default)]
    pub prepared_coverage: Option<PreparedCoverage>,
    /// Группа питания или связи для сценариев группового отказа.
    #[serde(default)]
    pub group: Option<String>,
}

fn default_geometry_version() -> u32 {
    1
}

/// Полностью определённая поза камеры.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct CameraPose {
    pub x: f64,
    pub y: f64,
    pub height_m: f64,
    pub azimuth_deg: f64,
    pub tilt_deg: f64,
    pub hfov_deg: f64,
    pub vfov_deg: f64,
    pub width_px: u32,
    pub height_px: u32,
    pub max_range_m: f64,
}

impl CameraConfig {
    /// Поза камеры, если положение, высота и ориентация заданы.
    pub fn pose(&self) -> Option<CameraPose> {
        let p = self.position?;
        Some(CameraPose {
            x: p[0],
            y: p[1],
            height_m: self.height_m?,
            azimuth_deg: self.azimuth_deg?,
            tilt_deg: self.tilt_deg?,
            hfov_deg: self.hfov_deg,
            vfov_deg: self.vfov_deg,
            width_px: self.resolution[0],
            height_px: self.resolution[1],
            max_range_m: self.max_range_m,
        })
    }

    /// Проверка физической допустимости параметров.
    pub fn validate(&self, target_height_m: f64) -> Result<()> {
        let bad = |reason: String| {
            Err(CoverageError::InvalidCamera {
                camera_id: self.id.clone(),
                reason,
            })
        };
        if self.id.trim().is_empty() {
            return bad("empty id".into());
        }
        let finite_opt = |v: Option<f64>| v.is_none_or(f64::is_finite);
        if let Some(p) = self.position {
            if !(p[0].is_finite() && p[1].is_finite()) {
                return bad("non-finite position".into());
            }
        }
        if !(finite_opt(self.height_m) && finite_opt(self.azimuth_deg) && finite_opt(self.tilt_deg))
        {
            return bad("non-finite pose".into());
        }
        if let Some(h) = self.height_m {
            if h <= target_height_m || h > 300.0 {
                return bad(format!(
                    "mount height {h} m must exceed target height {target_height_m} m and be ≤ 300 m"
                ));
            }
        }
        if let Some(t) = self.tilt_deg {
            if !(-45.0..=90.0).contains(&t) {
                return bad(format!("tilt {t}° outside [-45°, 90°]"));
            }
        }
        if !(1.0..170.0).contains(&self.hfov_deg) || !(1.0..170.0).contains(&self.vfov_deg) {
            return bad("field of view must be within (1°, 170°)".into());
        }
        if self.resolution[0] == 0 || self.resolution[1] == 0 {
            return bad("zero resolution".into());
        }
        if !(self.max_range_m.is_finite() && self.max_range_m > 0.0) {
            return bad("max range must be positive".into());
        }
        if let GeometryConfidence::Approximate {
            azimuth_sigma_deg,
            tilt_sigma_deg,
            height_sigma_m,
        } = self.geometry
        {
            if [azimuth_sigma_deg, tilt_sigma_deg, height_sigma_m]
                .iter()
                .any(|v| !v.is_finite() || *v < 0.0)
            {
                return bad("uncertainty sigmas must be finite and non-negative".into());
            }
        }
        for poly in &self.bad_visibility_mask {
            if poly.len() < 3
                || poly
                    .iter()
                    .any(|p| !(0.0..=1.0).contains(&p[0]) || !(0.0..=1.0).contains(&p[1]))
            {
                return bad("bad visibility mask must use normalized image coordinates".into());
            }
        }
        Ok(())
    }
}

/// Камера-обскура с известной позой.
#[derive(Debug, Clone)]
pub struct PinholeCamera {
    pub pose: CameraPose,
    center: [f64; 3],
    forward: [f64; 3],
    right: [f64; 3],
    up: [f64; 3],
    tan_h: f64,
    tan_v: f64,
}

fn dot(a: [f64; 3], b: [f64; 3]) -> f64 {
    a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
}

fn cross(a: [f64; 3], b: [f64; 3]) -> [f64; 3] {
    [
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    ]
}

impl PinholeCamera {
    pub fn new(pose: CameraPose) -> Self {
        let (sa, ca) = pose.azimuth_deg.to_radians().sin_cos();
        let (st, ct) = pose.tilt_deg.to_radians().sin_cos();
        Self {
            pose,
            center: [pose.x, pose.y, pose.height_m],
            forward: [ct * sa, ct * ca, -st],
            right: [ca, -sa, 0.0],
            up: [sa * st, ca * st, ct],
            tan_h: (pose.hfov_deg.to_radians() / 2.0).tan(),
            tan_v: (pose.vfov_deg.to_radians() / 2.0).tan(),
        }
    }

    /// Точка камеры на земле.
    pub fn ground_xy(&self) -> Coord<f64> {
        Coord {
            x: self.pose.x,
            y: self.pose.y,
        }
    }

    /// Горизонтальный радиус круга дальности на земле.
    pub fn ground_range(&self) -> f64 {
        let r = self.pose.max_range_m;
        let h = self.pose.height_m;
        if r <= h {
            0.0
        } else {
            (r * r - h * h).sqrt()
        }
    }

    /// Проекция точки мира в нормализованные координаты кадра `(u, v)` и глубину.
    /// `None`, если точка позади камеры.
    pub fn project(&self, p: [f64; 3]) -> Option<(f64, f64, f64)> {
        let d = [
            p[0] - self.center[0],
            p[1] - self.center[1],
            p[2] - self.center[2],
        ];
        let zc = dot(d, self.forward);
        if zc <= 1e-9 {
            return None;
        }
        let xc = dot(d, self.right);
        let yc = dot(d, self.up);
        Some((
            0.5 + 0.5 * xc / (zc * self.tan_h),
            0.5 - 0.5 * yc / (zc * self.tan_v),
            zc,
        ))
    }

    /// Видна ли точка земли в кадре (без учёта препятствий и дальности).
    pub fn sees_ground_point(&self, x: f64, y: f64) -> bool {
        self.project([x, y, 0.0])
            .is_some_and(|(u, v, _)| (0.0..=1.0).contains(&u) && (0.0..=1.0).contains(&v))
    }

    /// Высота человека на изображении в пикселях, если он стоит в точке `(x, y)`.
    pub fn person_pixel_height(&self, x: f64, y: f64, person_height_m: f64) -> f64 {
        let foot = self.project([x, y, 0.0]);
        let head = self.project([x, y, person_height_m]);
        match (foot, head) {
            (Some((uf, vf, _)), Some((uh, vh, _))) => {
                let du = (uh - uf) * self.pose.width_px as f64;
                let dv = (vh - vf) * self.pose.height_px as f64;
                (du * du + dv * dv).sqrt()
            }
            _ => 0.0,
        }
    }

    /// Четыре полуплоскости `a·x + b·y + c ≥ 0` — след пирамиды обзора на земле.
    fn ground_halfplanes(&self) -> [[f64; 3]; 4] {
        let corner = |sx: f64, sy: f64| -> [f64; 3] {
            [
                self.forward[0] + sx * self.tan_h * self.right[0] + sy * self.tan_v * self.up[0],
                self.forward[1] + sx * self.tan_h * self.right[1] + sy * self.tan_v * self.up[1],
                self.forward[2] + sx * self.tan_h * self.right[2] + sy * self.tan_v * self.up[2],
            ]
        };
        let corners = [
            corner(-1.0, -1.0),
            corner(1.0, -1.0),
            corner(1.0, 1.0),
            corner(-1.0, 1.0),
        ];
        let mut out = [[0.0; 3]; 4];
        for k in 0..4 {
            let mut n = cross(corners[k], corners[(k + 1) % 4]);
            if dot(n, self.forward) < 0.0 {
                n = [-n[0], -n[1], -n[2]];
            }
            let [cx, cy, h] = self.center;
            out[k] = [n[0], n[1], -n[0] * cx - n[1] * cy - n[2] * h];
        }
        out
    }

    /// Геометрическое поле зрения F на земле в пределах дальности.
    pub fn ground_footprint(&self, segments: usize) -> Region {
        let radius = self.ground_range();
        if radius <= 0.0 {
            return geom::empty();
        }
        let circle = inscribed_circle(self.ground_xy(), radius, segments);
        let mut ring: Vec<Coord<f64>> = circle.exterior().0.clone();
        for [a, b, c] in self.ground_halfplanes() {
            if a.abs() < 1e-15 && b.abs() < 1e-15 {
                if c < 0.0 {
                    return geom::empty();
                }
                continue;
            }
            ring = clip_halfplane(&ring, a, b, c);
            if ring.len() < 3 {
                return geom::empty();
            }
        }
        polygon_from_ring(ring)
            .map(|p| MultiPolygon::new(vec![p]))
            .unwrap_or_else(geom::empty)
    }

    /// Гомография «земля района → нормализованное изображение».
    pub fn ground_to_image(&self) -> Homography {
        let [cx, cy, h] = self.center;
        let row = |v: [f64; 3]| [v[0], v[1], -(v[0] * cx + v[1] * cy + v[2] * h)];
        let (r, u, f) = (row(self.right), row(self.up), row(self.forward));
        let a = Homography([r[0], r[1], r[2], u[0], u[1], u[2], f[0], f[1], f[2]]);
        let k = Homography([
            0.5 / self.tan_h,
            0.0,
            0.5,
            0.0,
            -0.5 / self.tan_v,
            0.5,
            0.0,
            0.0,
            1.0,
        ]);
        k.mul(&a)
    }

    /// Отображение изображения на землю района, выведенное из позы.
    pub fn image_to_ground(&self) -> Result<ImageToGround> {
        let inv = self.ground_to_image().inverse()?;
        Ok(ImageToGround {
            h: inv,
            valid_sign: 1.0,
            far_limit_m: self.pose.max_range_m * 3.0,
            camera_xy: Some(self.ground_xy()),
        })
    }

    /// Полоса пригодности для компьютерного зрения: точки, где человек
    /// ростом `person_height_m` занимает не меньше `min_px` пикселей по высоте.
    ///
    /// Вдоль каждого горизонтального луча из точки камеры высота силуэта
    /// унимодальна: у основания столба человек виден сверху и укорочен, далее
    /// убывает с расстоянием. Интервал `[r_lo, r_hi]` находится сканированием с
    /// шагом и уточняется бисекцией; соседние лучи соединяются четырёхугольниками.
    pub fn cv_band(
        &self,
        footprint: &Region,
        person_height_m: f64,
        min_px: f64,
        rays: usize,
    ) -> Region {
        let radius = self.ground_range();
        if radius <= 0.0 || geom::is_empty(footprint) {
            return geom::empty();
        }
        let origin = self.ground_xy();
        let (start, span) = angular_span(footprint, origin);
        let n = rays.max(8);
        let px = |theta: f64, r: f64| {
            self.person_pixel_height(
                origin.x + r * theta.cos(),
                origin.y + r * theta.sin(),
                person_height_m,
            )
        };
        let intervals: Vec<Option<(f64, f64, f64)>> = (0..=n)
            .map(|i| {
                let theta = start + span * i as f64 / n as f64;
                radial_interval(|r| px(theta, r), radius, min_px).map(|(lo, hi)| (theta, lo, hi))
            })
            .collect();
        let mut quads: Vec<Region> = Vec::with_capacity(n);
        for pair in intervals.windows(2) {
            if let (Some((t0, lo0, hi0)), Some((t1, lo1, hi1))) = (pair[0], pair[1]) {
                let pt = |t: f64, r: f64| Coord {
                    x: origin.x + r * t.cos(),
                    y: origin.y + r * t.sin(),
                };
                let ring = vec![pt(t0, lo0), pt(t0, hi0), pt(t1, hi1), pt(t1, lo1)];
                if let Some(poly) = polygon_from_ring(ring) {
                    if let Ok(region) = geom::sanitize_polygon(&poly, "cv band quad") {
                        quads.push(region);
                    }
                }
            }
        }
        let band = geom::union_all(quads.iter());
        geom::intersect(&band, footprint)
    }
}

/// Угловой сектор (начало, ширина) в радианах, охватывающий область из точки
/// `origin`. Если область содержит саму точку, возвращается полный круг.
fn angular_span(region: &Region, origin: Coord<f64>) -> (f64, f64) {
    if region.contains(&Point::from(origin)) {
        return (0.0, std::f64::consts::TAU);
    }
    let angles: Vec<f64> = region
        .0
        .iter()
        .flat_map(|p: &Polygon<f64>| p.exterior().0.iter())
        .filter(|c| (c.x - origin.x).hypot(c.y - origin.y) > 1e-9)
        .map(|c| (c.y - origin.y).atan2(c.x - origin.x))
        .collect();
    if angles.is_empty() {
        return (0.0, std::f64::consts::TAU);
    }
    // Ищем наибольший разрыв между отсортированными углами — сектор лежит вне него.
    let mut sorted = angles;
    sorted.sort_by(f64::total_cmp);
    let mut best_gap = sorted[0] + std::f64::consts::TAU - sorted[sorted.len() - 1];
    let mut start = sorted[0];
    for w in sorted.windows(2) {
        let gap = w[1] - w[0];
        if gap > best_gap {
            best_gap = gap;
            start = w[1];
        }
    }
    let margin = 1e-3;
    (
        start - margin,
        (std::f64::consts::TAU - best_gap + 2.0 * margin).min(std::f64::consts::TAU),
    )
}

/// Интервал радиусов, где `f(r) ≥ threshold`, при унимодальной `f`.
fn radial_interval<F: Fn(f64) -> f64>(f: F, max_r: f64, threshold: f64) -> Option<(f64, f64)> {
    let steps = ((max_r / 0.5).ceil() as usize).clamp(16, 2000);
    let dr = max_r / steps as f64;
    let mut first: Option<usize> = None;
    let mut last: Option<usize> = None;
    for i in 0..=steps {
        if f(i as f64 * dr) >= threshold {
            first.get_or_insert(i);
            last = Some(i);
        }
    }
    let (first, last) = (first?, last?);
    let refine = |mut inside: f64, mut outside: f64| {
        for _ in 0..30 {
            let mid = 0.5 * (inside + outside);
            if f(mid) >= threshold {
                inside = mid;
            } else {
                outside = mid;
            }
        }
        inside
    };
    let lo = if first == 0 {
        0.0
    } else {
        refine(first as f64 * dr, (first - 1) as f64 * dr)
    };
    let hi = if last == steps {
        max_r
    } else {
        refine(last as f64 * dr, (last + 1) as f64 * dr)
    };
    (hi > lo).then_some((lo, hi))
}

/// Отображение изображения на землю района из внешней гомографии с геопривязкой.
/// `None`, если геопривязка отсутствует: перенос на карту невозможен.
pub fn external_image_to_ground(
    cfg: &GroundMappingConfig,
    far_limit_m: f64,
    camera_xy: Option<Coord<f64>>,
) -> Option<Result<ImageToGround>> {
    let to_district = cfg.plane_to_district?;
    let h = to_district.to_homography().mul(&cfg.image_to_plane);
    Some(ImageToGround::from_matrix(
        h,
        Coord { x: 0.5, y: 1.0 },
        far_limit_m,
        camera_xy,
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn pose(tilt: f64) -> CameraPose {
        CameraPose {
            x: 0.0,
            y: 0.0,
            height_m: 6.0,
            azimuth_deg: 0.0,
            tilt_deg: tilt,
            hfov_deg: 60.0,
            vfov_deg: 40.0,
            width_px: 1920,
            height_px: 1080,
            max_range_m: 60.0,
        }
    }

    #[test]
    fn principal_point_projects_to_image_centre() {
        let cam = PinholeCamera::new(pose(20.0));
        let d = 6.0 / 20f64.to_radians().tan();
        let (u, v, _) = cam.project([0.0, d, 0.0]).unwrap();
        assert!((u - 0.5).abs() < 1e-12 && (v - 0.5).abs() < 1e-12);
    }

    #[test]
    fn footprint_is_trapezoid_for_moderate_tilt() {
        let cam = PinholeCamera::new(pose(30.0));
        let f = cam.ground_footprint(256);
        assert!(!geom::is_empty(&f));
        // Ближняя граница: луч нижнего края кадра под углом 30+20=50° к горизонту.
        let near = 6.0 / 50f64.to_radians().tan();
        assert!(!f.contains(&Point::new(0.0, near - 0.2)));
        assert!(f.contains(&Point::new(0.0, near + 0.2)));
        // Каждая вершина F проецируется внутрь кадра или на окружность дальности.
        for c in &f.0[0].exterior().0 {
            let (u, v, _) = cam.project([c.x, c.y, 0.0]).unwrap();
            let inside = (-1e-6..=1.0 + 1e-6).contains(&u) && (-1e-6..=1.0 + 1e-6).contains(&v);
            assert!(inside, "vertex {c:?} -> ({u}, {v})");
        }
    }

    #[test]
    fn rays_above_horizon_are_bounded_by_range() {
        // Наклон 5° при вертикальном поле 40°: верхние лучи смотрят выше горизонта.
        let cam = PinholeCamera::new(pose(5.0));
        let f = cam.ground_footprint(256);
        let r = cam.ground_range();
        for c in &f.0[0].exterior().0 {
            assert!(c.x.hypot(c.y) <= r + 1e-9);
        }
        assert!(geom::area(&f) > 0.0);
    }

    #[test]
    fn upward_camera_sees_no_ground() {
        let cam = PinholeCamera::new(pose(-30.0));
        assert!(geom::is_empty(&cam.ground_footprint(128)));
    }

    #[test]
    fn nadir_camera_contains_its_foot_point() {
        let cam = PinholeCamera::new(pose(90.0));
        let f = cam.ground_footprint(128);
        assert!(f.contains(&Point::new(0.0, 0.0)));
    }

    #[test]
    fn homography_matches_projection() {
        let cam = PinholeCamera::new(pose(25.0));
        let h = cam.ground_to_image();
        let (u, v, _) = cam.project([3.0, 20.0, 0.0]).unwrap();
        let p = h.apply(Coord { x: 3.0, y: 20.0 }).unwrap();
        assert!((p.x - u).abs() < 1e-12 && (p.y - v).abs() < 1e-12);
        let back = cam
            .image_to_ground()
            .unwrap()
            .h
            .apply(Coord { x: u, y: v })
            .unwrap();
        assert!((back.x - 3.0).abs() < 1e-9 && (back.y - 20.0).abs() < 1e-9);
    }

    #[test]
    fn person_pixel_height_decreases_with_distance() {
        let cam = PinholeCamera::new(pose(15.0));
        let near = cam.person_pixel_height(0.0, 15.0, 1.7);
        let far = cam.person_pixel_height(0.0, 45.0, 1.7);
        assert!(near > far && far > 0.0);
        // Вдали от камеры высота силуэта ≈ f_y·H/Z.
        let fy = 540.0 / 20f64.to_radians().tan();
        let (_, _, z) = cam.project([0.0, 45.0, 0.85]).unwrap();
        assert!((far - fy * 1.7 / z).abs() / far < 0.05);
    }

    #[test]
    fn cv_band_is_subset_of_footprint_and_shrinks_with_threshold() {
        let cam = PinholeCamera::new(pose(15.0));
        let f = cam.ground_footprint(256);
        let loose = cam.cv_band(&f, 1.7, 20.0, 96);
        let strict = cam.cv_band(&f, 1.7, 60.0, 96);
        let a_f = geom::area(&f);
        let a_l = geom::area(&loose);
        let a_s = geom::area(&strict);
        // Допуск 0,01 м²: результаты булевых операций привязаны к сетке 0,1 мм,
        // а контур полного поля зрения — нет.
        assert!(a_s < a_l && a_l <= a_f + 1e-2, "{a_s} {a_l} {a_f}");
        assert!(geom::area(&geom::subtract(&strict, &loose)) < 1e-3);
    }

    #[test]
    fn image_polygon_projects_inside_footprint() {
        let cam = PinholeCamera::new(pose(20.0));
        let map = cam.image_to_ground().unwrap();
        let bottom_half = map.project_polygon(&[[0.0, 0.5], [1.0, 0.5], [1.0, 1.0], [0.0, 1.0]]);
        let f = cam.ground_footprint(512);
        let outside = geom::subtract(&bottom_half, &f);
        assert!(geom::area(&bottom_half) > 10.0);
        assert!(geom::area(&outside) < 0.05 * geom::area(&bottom_half));
    }

    #[test]
    fn validation_rejects_impossible_camera() {
        let mut cfg = CameraConfig {
            id: "c".into(),
            label: String::new(),
            position: Some([0.0, 0.0]),
            height_m: Some(0.5),
            azimuth_deg: Some(0.0),
            tilt_deg: Some(10.0),
            hfov_deg: 60.0,
            vfov_deg: 40.0,
            resolution: [1920, 1080],
            max_range_m: 50.0,
            mount: MountType::Pole,
            status: CameraStatus::Online,
            last_telemetry_s: None,
            geometry_version: 1,
            geometry: GeometryConfidence::Surveyed,
            ground_mapping: None,
            bad_visibility_mask: vec![],
            prepared_coverage: None,
            group: None,
        };
        assert!(cfg.validate(1.2).is_err());
        cfg.height_m = Some(6.0);
        assert!(cfg.validate(1.2).is_ok());
        cfg.hfov_deg = 190.0;
        assert!(cfg.validate(1.2).is_err());
    }
}
