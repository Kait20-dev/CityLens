//! Статические препятствия и области, закрытые ими (модель 2.5D).
//!
//! Препятствие — призма: полигон основания и вертикальный интервал
//! `[base_m, top_m]` (у здания `base_m = 0`, у арки — высота проезда, у кроны
//! дерева — высота нижних ветвей). Цель наблюдения — точка на высоте
//! `target_height_m` над землёй (например, верхняя часть корпуса человека).
//!
//! Точка `p` закрыта, если отрезок «камера → цель над p» проходит сквозь призму.
//! Для точки `q` препятствия на том же горизонтальном луче высота линии
//! визирования равна `z = h_c − (h_c − h_t)·|q|/|p|`; условие `z ∈ [base, top]`
//! эквивалентно `|p| ∈ [λ₁|q|, λ₂|q|]`, где
//! `λ₁ = max(1, (h_c − h_t)/(h_c − base))`, `λ₂ = (h_c − h_t)/(h_c − top)`
//! (`λ₂ = ∞`, если препятствие не ниже камеры). Значит тень — объединение
//! гомотетий основания с центром в точке камеры и коэффициентами из
//! `[λ₁, λ₂]`. Для любого полигона это множество точно равно
//! `λ₁P ∪ λ₂P ∪ ⋃ трапеций(λ₁a, λ₁b, λ₂b, λ₂a)` по всем рёбрам `ab`.
//! Тень вычисляется точно для многоугольников; бесконечная тень обрезается
//! за пределами дальности камеры.

use geo::{BoundingRect, Contains, Coord, MapCoords, MultiPolygon, Orient, Point, Polygon, Rect};
use rstar::primitives::{GeomWithData, Rectangle};
use rstar::{RTree, AABB};
use serde::{Deserialize, Serialize};

use crate::error::{CoverageError, Result};
use crate::geom::{self, polygon_from_ring, Region};

/// Вид препятствия.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, Hash)]
#[serde(rename_all = "snake_case")]
pub enum ObstacleKind {
    Building,
    /// Часть здания над проходом (арка): `base_m > 0`.
    Arch,
    Wall,
    Fence,
    Kiosk,
    Shelter,
    Billboard,
    TreeCanopy,
    Other,
}

/// Препятствие (вход библиотеки).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Obstacle {
    pub id: String,
    pub kind: ObstacleKind,
    /// Кольца в локальных метрах: внешнее, затем отверстия (дворы).
    pub rings: Vec<Vec<[f64; 2]>>,
    pub base_m: f64,
    pub top_m: f64,
    #[serde(default)]
    pub block_id: Option<String>,
    /// Назначение здания: residential, commercial, ...
    #[serde(default)]
    pub usage: Option<String>,
}

impl Obstacle {
    /// Полигон основания.
    pub fn polygon(&self) -> Polygon<f64> {
        let exterior = self.rings.first().cloned().unwrap_or_default();
        geom::polygon_from_pairs(&exterior, &self.rings[1.min(self.rings.len())..])
    }

    /// Препятствие стоит на земле и занимает пешеходную поверхность.
    pub fn touches_ground(&self) -> bool {
        self.base_m <= 0.05
    }
}

/// Подготовленное препятствие.
#[derive(Debug, Clone)]
pub struct PreparedObstacle {
    pub id: String,
    pub kind: ObstacleKind,
    pub region: Region,
    pub base_m: f64,
    pub top_m: f64,
    pub bbox: Rect<f64>,
}

/// Пространственный индекс препятствий на R*-дереве.
#[derive(Debug, Clone)]
pub struct ObstacleIndex {
    items: Vec<PreparedObstacle>,
    tree: RTree<GeomWithData<Rectangle<[f64; 2]>, usize>>,
}

impl ObstacleIndex {
    /// Проверяет препятствия и строит индекс.
    pub fn new(obstacles: &[Obstacle]) -> Result<Self> {
        let mut items = Vec::with_capacity(obstacles.len());
        for o in obstacles {
            if !(o.base_m.is_finite() && o.top_m.is_finite())
                || o.base_m < 0.0
                || o.top_m <= o.base_m
            {
                return Err(CoverageError::InconsistentDistrict(format!(
                    "obstacle {} has invalid height interval [{}, {}]",
                    o.id, o.base_m, o.top_m
                )));
            }
            let region = geom::sanitize_polygon(&o.polygon(), &format!("obstacle {}", o.id))?;
            let bbox = region
                .bounding_rect()
                .ok_or_else(|| CoverageError::DegeneratePolygon {
                    context: format!("obstacle {}", o.id),
                })?;
            items.push(PreparedObstacle {
                id: o.id.clone(),
                kind: o.kind,
                region,
                base_m: o.base_m,
                top_m: o.top_m,
                bbox,
            });
        }
        let tree = RTree::bulk_load(
            items
                .iter()
                .enumerate()
                .map(|(i, it)| {
                    GeomWithData::new(
                        Rectangle::from_corners(
                            [it.bbox.min().x, it.bbox.min().y],
                            [it.bbox.max().x, it.bbox.max().y],
                        ),
                        i,
                    )
                })
                .collect(),
        );
        Ok(Self { items, tree })
    }

    pub fn items(&self) -> &[PreparedObstacle] {
        &self.items
    }

    /// Индексы препятствий, чьи прямоугольники пересекают `rect`.
    pub fn query(&self, rect: &Rect<f64>) -> Vec<usize> {
        let env = AABB::from_corners([rect.min().x, rect.min().y], [rect.max().x, rect.max().y]);
        let mut ids: Vec<usize> = self
            .tree
            .locate_in_envelope_intersecting(env)
            .map(|g| g.data)
            .collect();
        ids.sort_unstable();
        ids
    }

    /// Препятствие, внутри которого на уровне земли стоит точка (если есть).
    pub fn ground_obstacle_at(&self, p: Coord<f64>, height_m: f64) -> Option<&PreparedObstacle> {
        let rect = Rect::new(p, p);
        self.query(&rect)
            .into_iter()
            .map(|i| &self.items[i])
            .find(|o| o.base_m < height_m && o.top_m > 0.0 && o.region.contains(&Point::from(p)))
    }

    /// Область, закрытая препятствиями для камеры в точке `cam` высотой
    /// `cam_height_m`, в пределах области `within` (обычно поле зрения).
    pub fn occlusion(
        &self,
        cam: Coord<f64>,
        cam_height_m: f64,
        target_height_m: f64,
        within: &Region,
    ) -> Region {
        let Some(fov_box) = within.bounding_rect() else {
            return geom::empty();
        };
        // Тень может отбрасывать и препятствие между камерой и полем зрения,
        // поэтому запрос — по прямоугольнику, включающему точку камеры.
        let query_box = Rect::new(
            Coord {
                x: fov_box.min().x.min(cam.x),
                y: fov_box.min().y.min(cam.y),
            },
            Coord {
                x: fov_box.max().x.max(cam.x),
                y: fov_box.max().y.max(cam.y),
            },
        );
        let far = far_radius(&fov_box, cam);
        let shadows: Vec<Region> = self
            .query(&query_box)
            .into_iter()
            .filter_map(|i| shadow_of(&self.items[i], cam, cam_height_m, target_height_m, far))
            .collect();
        let union = geom::union_all(shadows.iter());
        geom::intersect(&union, within)
    }
}

fn far_radius(rect: &Rect<f64>, cam: Coord<f64>) -> f64 {
    [
        rect.min(),
        rect.max(),
        Coord {
            x: rect.min().x,
            y: rect.max().y,
        },
        Coord {
            x: rect.max().x,
            y: rect.min().y,
        },
    ]
    .iter()
    .map(|c| (c.x - cam.x).hypot(c.y - cam.y))
    .fold(0.0, f64::max)
        + 1.0
}

/// Интервал коэффициентов гомотетии `[λ₁, λ₂]` для тени, если она есть.
pub fn shadow_scale_range(
    cam_height_m: f64,
    target_height_m: f64,
    base_m: f64,
    top_m: f64,
) -> Option<(f64, f64)> {
    let hc = cam_height_m;
    let ht = target_height_m;
    if base_m >= hc || hc <= ht {
        // Препятствие целиком выше камеры: линии визирования идут вниз от неё.
        return None;
    }
    // Если top_m ≤ ht, то λ₂ ≤ 1 ≤ λ₁ и тени нет.
    let lambda1 = ((hc - ht) / (hc - base_m)).max(1.0);
    let lambda2 = if top_m >= hc {
        f64::INFINITY
    } else {
        (hc - ht) / (hc - top_m)
    };
    (lambda2 > lambda1 + 1e-12).then_some((lambda1, lambda2))
}

fn scale_about(region: &Region, c: Coord<f64>, k: f64) -> Region {
    region.map_coords(|p| Coord {
        x: c.x + k * (p.x - c.x),
        y: c.y + k * (p.y - c.y),
    })
}

/// Тень одного препятствия (точное построение для многоугольников).
pub fn shadow_of(
    obstacle: &PreparedObstacle,
    cam: Coord<f64>,
    cam_height_m: f64,
    target_height_m: f64,
    far_radius_m: f64,
) -> Option<Region> {
    let (l1, mut l2) = shadow_scale_range(
        cam_height_m,
        target_height_m,
        obstacle.base_m,
        obstacle.top_m,
    )?;
    if obstacle.region.contains(&Point::from(cam)) {
        // Камера под навесом препятствия: тень не определена гомотетией.
        // Такая позиция отклоняется при проверке района; здесь — консервативно
        // считаем закрытым всё в пределах дальности.
        return Some(MultiPolygon::new(vec![geom::inscribed_circle(
            cam,
            far_radius_m,
            64,
        )]));
    }
    let min_dist = min_distance_to_vertices(&obstacle.region, cam).max(1e-3);
    let cap = far_radius_m / min_dist + 1.0;
    if !l2.is_finite() || l2 > cap {
        l2 = cap.max(l1 + 1e-6);
    }
    let mut parts: Vec<Region> = vec![scale_about(&obstacle.region, cam, l1)];
    parts.push(scale_about(&obstacle.region, cam, l2));
    for poly in &obstacle.region.0 {
        for ring in std::iter::once(poly.exterior()).chain(poly.interiors()) {
            for seg in ring.0.windows(2) {
                let (a, b) = (seg[0], seg[1]);
                let cross = (a.x - cam.x) * (b.y - cam.y) - (a.y - cam.y) * (b.x - cam.x);
                if cross.abs() < 1e-9 {
                    continue;
                }
                let s = |p: Coord<f64>, k: f64| Coord {
                    x: cam.x + k * (p.x - cam.x),
                    y: cam.y + k * (p.y - cam.y),
                };
                if let Some(q) = polygon_from_ring(vec![s(a, l1), s(b, l1), s(b, l2), s(a, l2)]) {
                    parts.push(MultiPolygon::new(vec![
                        q.orient(geo::orient::Direction::Default)
                    ]));
                }
            }
        }
    }
    Some(geom::union_all(parts.iter()))
}

fn min_distance_to_vertices(region: &Region, c: Coord<f64>) -> f64 {
    // Расстояние до ближайшей точки границы не меньше расстояния до прямой,
    // поэтому используем расстояние до рёбер.
    let mut best = f64::INFINITY;
    for poly in &region.0 {
        for ring in std::iter::once(poly.exterior()).chain(poly.interiors()) {
            for seg in ring.0.windows(2) {
                best = best.min(point_segment_distance(c, seg[0], seg[1]));
            }
        }
    }
    best
}

fn point_segment_distance(p: Coord<f64>, a: Coord<f64>, b: Coord<f64>) -> f64 {
    let (dx, dy) = (b.x - a.x, b.y - a.y);
    let len2 = dx * dx + dy * dy;
    let t = if len2 > 0.0 {
        (((p.x - a.x) * dx + (p.y - a.y) * dy) / len2).clamp(0.0, 1.0)
    } else {
        0.0
    };
    (p.x - a.x - t * dx).hypot(p.y - a.y - t * dy)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::geom::{area, rect_region};

    fn wall(base: f64, top: f64) -> Obstacle {
        Obstacle {
            id: "w".into(),
            kind: ObstacleKind::Wall,
            rings: vec![vec![[10.0, -5.0], [11.0, -5.0], [11.0, 5.0], [10.0, 5.0]]],
            base_m: base,
            top_m: top,
            block_id: None,
            usage: None,
        }
    }

    #[test]
    fn tall_wall_shadow_extends_to_range_and_matches_wedge() {
        let idx = ObstacleIndex::new(&[wall(0.0, 20.0)]).unwrap();
        let within = rect_region(0.0, -50.0, 50.0, 50.0);
        let occ = idx.occlusion(Coord { x: 0.0, y: 0.0 }, 6.0, 1.2, &within);
        // Аналитика: клин между лучами через (10,±5) от x=10 до x=50 плюс стена.
        // Площадь трапеции x∈[10,50]: полуширина 0.5x → ∫ x dx = (50²−10²)/2 = 1200.
        let a = area(&occ);
        assert!((a - 1200.0).abs() < 1.0, "area {a}");
    }

    #[test]
    fn low_wall_casts_finite_shadow() {
        // Камера 6 м, цель 1.2 м, стена 3 м: λ₂ = 4.8/3 = 1.6 → тень до x = 17.6.
        let idx = ObstacleIndex::new(&[wall(0.0, 3.0)]).unwrap();
        let within = rect_region(0.0, -50.0, 50.0, 50.0);
        let occ = idx.occlusion(Coord { x: 0.0, y: 0.0 }, 6.0, 1.2, &within);
        let bbox = occ.bounding_rect().unwrap();
        assert!((bbox.max().x - 11.0 * 1.6).abs() < 1e-6, "{bbox:?}");
        assert!(!occ.contains(&Point::new(18.0, 0.0)));
        assert!(occ.contains(&Point::new(15.0, 0.0)));
    }

    #[test]
    fn obstacle_below_target_does_not_occlude() {
        let idx = ObstacleIndex::new(&[wall(0.0, 1.0)]).unwrap();
        let within = rect_region(0.0, -50.0, 50.0, 50.0);
        let occ = idx.occlusion(Coord { x: 0.0, y: 0.0 }, 6.0, 1.2, &within);
        assert!(geom::is_empty(&occ));
    }

    #[test]
    fn arch_lets_low_sightlines_through() {
        // Проезд под аркой с 4 м до 20 м: точка за аркой рядом с ней видна
        // (линия визирования проходит под сводом), далёкая — закрыта.
        let idx = ObstacleIndex::new(&[wall(4.0, 20.0)]).unwrap();
        let within = rect_region(0.0, -50.0, 60.0, 50.0);
        let occ = idx.occlusion(Coord { x: 0.0, y: 0.0 }, 6.0, 1.2, &within);
        // λ₁ = 4.8/2 = 2.4: закрыто от 2.4·10 = 24 м.
        assert!(!occ.contains(&Point::new(12.0, 0.0)));
        assert!(!occ.contains(&Point::new(23.0, 0.0)));
        assert!(occ.contains(&Point::new(30.0, 0.0)));
    }

    #[test]
    fn courtyard_hole_is_respected() {
        // Здание-каре со двором: камера внутри двора видит двор целиком.
        let o = Obstacle {
            id: "b".into(),
            kind: ObstacleKind::Building,
            rings: vec![
                vec![[0.0, 0.0], [60.0, 0.0], [60.0, 60.0], [0.0, 60.0]],
                vec![[15.0, 15.0], [45.0, 15.0], [45.0, 45.0], [15.0, 45.0]],
            ],
            base_m: 0.0,
            top_m: 18.0,
            block_id: None,
            usage: None,
        };
        let idx = ObstacleIndex::new(&[o]).unwrap();
        let court = rect_region(15.0, 15.0, 45.0, 45.0);
        let occ = idx.occlusion(Coord { x: 20.0, y: 20.0 }, 5.0, 1.2, &court);
        assert!(area(&occ) < 1e-6, "{}", area(&occ));
    }

    #[test]
    fn rejects_inverted_heights() {
        assert!(ObstacleIndex::new(&[wall(5.0, 2.0)]).is_err());
    }

    #[test]
    fn scale_range_cases() {
        assert_eq!(shadow_scale_range(6.0, 1.2, 0.0, 1.0), None);
        assert_eq!(shadow_scale_range(6.0, 1.2, 7.0, 20.0), None);
        let (l1, l2) = shadow_scale_range(6.0, 1.2, 0.0, 3.0).unwrap();
        assert!((l1 - 1.0).abs() < 1e-12 && (l2 - 1.6).abs() < 1e-12);
        assert!(shadow_scale_range(6.0, 1.2, 0.0, 30.0)
            .unwrap()
            .1
            .is_infinite());
    }
}
