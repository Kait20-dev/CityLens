//! Геометрические операции над областями в метрической локальной системе координат.
//!
//! Все области представлены как [`Region`] (`MultiPolygon<f64>`), координаты — метры
//! локальной плоскости района (x — восток, y — север). Булевы операции выполняются
//! библиотекой `geo` (движок `i_overlay`), которая возвращает валидные мультиполигоны
//! с внутренними кольцами. Здесь добавлены быстрые отсечения по ограничивающим
//! прямоугольникам, пакетное объединение и контроль численных артефактов.

use geo::{
    unary_union, Area, BooleanOps, BoundingRect, Coord, LineString, MultiPolygon, Orient, Polygon,
    Rect, RemoveRepeatedPoints, Simplify, Validation,
};

use crate::error::{CoverageError, Result};

/// Область на плоскости: объединение полигонов с отверстиями.
pub type Region = MultiPolygon<f64>;

/// Площадь, ниже которой фрагменты считаются численным шумом, м².
pub const DEFAULT_SLIVER_AREA_M2: f64 = 1e-4;

/// Шаг сетки, к которой привязываются результаты булевых операций, м (0,1 мм).
///
/// Без привязки почти совпадающие рёбра (граница слепой зоны и номинального
/// покрытия той же камеры) порождали в оверлее до 1,5·10⁵ вершин нулевой
/// площади и секунды на одну плитку. Изменение площади — порядка
/// периметр × 5·10⁻⁵ м, то есть ниже точности любых исходных данных.
pub const SNAP_GRID_M: f64 = 1e-4;

/// Кольца с площадью меньше этой после привязки отбрасываются, м².
const SNAPPED_RING_MIN_AREA_M2: f64 = 1e-9;

fn snap_coord(c: &Coord<f64>) -> Coord<f64> {
    // Деление на точное целое 1/шаг даёт корректно округлённые координаты:
    // 4,5 остаётся 4,5, а не 4,500000000000001.
    let inv = 1.0 / SNAP_GRID_M;
    Coord {
        x: (c.x * inv).round() / inv,
        y: (c.y * inv).round() / inv,
    }
}

fn ring_area(pts: &[Coord<f64>]) -> f64 {
    let twice: f64 = pts
        .windows(2)
        .map(|w| w[0].x * w[1].y - w[1].x * w[0].y)
        .sum();
    twice.abs() / 2.0
}

fn snap_ring(ring: &LineString<f64>) -> Option<LineString<f64>> {
    let mut pts: Vec<Coord<f64>> = ring.0.iter().map(snap_coord).collect();
    pts.dedup();
    (pts.len() >= 4 && ring_area(&pts) > SNAPPED_RING_MIN_AREA_M2).then(|| LineString::new(pts))
}

/// Привязывает вершины к сетке [`SNAP_GRID_M`] и удаляет выродившиеся кольца.
fn snap(region: Region) -> Region {
    let polys = region
        .0
        .iter()
        .filter_map(|p| {
            let exterior = snap_ring(p.exterior())?;
            let holes = p.interiors().iter().filter_map(snap_ring).collect();
            Some(Polygon::new(exterior, holes))
        })
        .collect();
    MultiPolygon::new(polys)
}

/// Пустая область.
pub fn empty() -> Region {
    MultiPolygon::new(Vec::new())
}

/// Площадь области в м² (координаты обязаны быть метрическими).
pub fn area(region: &Region) -> f64 {
    region.unsigned_area()
}

/// Признак пустой области.
pub fn is_empty(region: &Region) -> bool {
    region.0.is_empty()
}

/// Ограничивающий прямоугольник области.
pub fn bbox(region: &Region) -> Option<Rect<f64>> {
    region.bounding_rect()
}

/// Пересекаются ли прямоугольники (с допуском `pad`).
pub fn rects_overlap(a: &Rect<f64>, b: &Rect<f64>, pad: f64) -> bool {
    a.min().x <= b.max().x + pad
        && b.min().x <= a.max().x + pad
        && a.min().y <= b.max().y + pad
        && b.min().y <= a.max().y + pad
}

/// Пересечение областей с отсечением по ограничивающим прямоугольникам.
pub fn intersect(a: &Region, b: &Region) -> Region {
    match (bbox(a), bbox(b)) {
        (Some(ra), Some(rb)) if rects_overlap(&ra, &rb, 0.0) => snap(a.intersection(b)),
        _ => empty(),
    }
}

/// Разность `a \ b` с отсечением непересекающихся операндов.
pub fn subtract(a: &Region, b: &Region) -> Region {
    match (bbox(a), bbox(b)) {
        (None, _) => empty(),
        (Some(_), None) => a.clone(),
        (Some(ra), Some(rb)) if !rects_overlap(&ra, &rb, 0.0) => a.clone(),
        _ => snap(a.difference(b)),
    }
}

/// Объединение двух областей.
pub fn union(a: &Region, b: &Region) -> Region {
    if is_empty(a) {
        return b.clone();
    }
    if is_empty(b) {
        return a.clone();
    }
    snap(a.union(b))
}

/// Пакетное объединение многих областей за одну операцию оверлея.
///
/// Перекрывающиеся части учитываются один раз: результат — точечное множество
/// объединения, поэтому двойной учёт площади невозможен.
pub fn union_all<'a, I>(regions: I) -> Region
where
    I: IntoIterator<Item = &'a Region>,
{
    let parts: Vec<&Region> = regions.into_iter().filter(|r| !is_empty(r)).collect();
    match parts.len() {
        0 => empty(),
        1 => parts[0].clone(),
        _ => snap(unary_union(parts)),
    }
}

/// Прямоугольная область.
pub fn rect_region(min_x: f64, min_y: f64, max_x: f64, max_y: f64) -> Region {
    let rect = Rect::new(Coord { x: min_x, y: min_y }, Coord { x: max_x, y: max_y });
    MultiPolygon::new(vec![rect.to_polygon()])
}

/// Правильный n-угольник, вписанный в окружность: никогда не превышает круг.
pub fn inscribed_circle(center: Coord<f64>, radius: f64, segments: usize) -> Polygon<f64> {
    let n = segments.max(8);
    let coords: Vec<Coord<f64>> = (0..n)
        .map(|i| {
            let a = std::f64::consts::TAU * i as f64 / n as f64;
            Coord {
                x: center.x + radius * a.cos(),
                y: center.y + radius * a.sin(),
            }
        })
        .collect();
    Polygon::new(LineString::new(close_ring(coords)), Vec::new())
}

/// Замыкает кольцо, если первая и последняя точки различаются.
pub fn close_ring(mut coords: Vec<Coord<f64>>) -> Vec<Coord<f64>> {
    if let (Some(first), Some(last)) = (coords.first().copied(), coords.last().copied()) {
        if first != last {
            coords.push(first);
        }
    }
    coords
}

/// Отсечение выпуклого (или произвольного простого) кольца полуплоскостью
/// `a·x + b·y + c ≥ 0` (алгоритм Сазерленда — Ходжмана).
pub fn clip_halfplane(ring: &[Coord<f64>], a: f64, b: f64, c: f64) -> Vec<Coord<f64>> {
    let open: &[Coord<f64>] = if ring.len() > 1 && ring.first() == ring.last() {
        &ring[..ring.len() - 1]
    } else {
        ring
    };
    let n = open.len();
    let mut out = Vec::with_capacity(n + 2);
    if n == 0 {
        return out;
    }
    let side = |p: &Coord<f64>| a * p.x + b * p.y + c;
    for i in 0..n {
        let cur = open[i];
        let next = open[(i + 1) % n];
        let sc = side(&cur);
        let sn = side(&next);
        if sc >= 0.0 {
            out.push(cur);
        }
        if (sc >= 0.0) != (sn >= 0.0) {
            let t = sc / (sc - sn);
            out.push(Coord {
                x: cur.x + t * (next.x - cur.x),
                y: cur.y + t * (next.y - cur.y),
            });
        }
    }
    out
}

/// Создаёт полигон из открытого или замкнутого кольца, если он невырожден.
pub fn polygon_from_ring(ring: Vec<Coord<f64>>) -> Option<Polygon<f64>> {
    let mut ring = close_ring(ring);
    ring.dedup();
    if ring.len() < 4 {
        return None;
    }
    let poly = Polygon::new(LineString::new(ring), Vec::new());
    if poly.unsigned_area() <= DEFAULT_SLIVER_AREA_M2 {
        return None;
    }
    Some(poly)
}

/// Удаляет фрагменты и отверстия меньше `min_area` и повторяющиеся вершины.
pub fn clean(region: &Region, min_area: f64) -> Region {
    let polys = region
        .0
        .iter()
        .filter(|p| p.unsigned_area() >= min_area)
        .map(|p| {
            let interiors = p
                .interiors()
                .iter()
                .filter(|ring| {
                    Polygon::new((*ring).clone(), Vec::new()).unsigned_area() >= min_area
                })
                .cloned()
                .collect();
            Polygon::new(p.exterior().clone(), interiors).remove_repeated_points()
        })
        .collect();
    MultiPolygon::new(polys)
}

/// Количество вершин области.
pub fn vertex_count(region: &Region) -> usize {
    region
        .0
        .iter()
        .map(|p| p.exterior().0.len() + p.interiors().iter().map(|r| r.0.len()).sum::<usize>())
        .sum()
}

/// Контролируемое упрощение: допуск увеличивается вдвое, пока число вершин
/// превышает лимит, но не выше `max_tolerance`. Возвращает область и
/// использованный допуск. Упрощение не применяется к точным расчётам площадей
/// покрытия, только к экспорту и визуализации.
pub fn limit_vertices(
    region: &Region,
    max_vertices: usize,
    start_tolerance: f64,
    max_tolerance: f64,
) -> (Region, f64) {
    if vertex_count(region) <= max_vertices {
        return (region.clone(), 0.0);
    }
    let mut tol = start_tolerance.max(1e-6);
    loop {
        let simplified = region.simplify(tol);
        if vertex_count(&simplified) <= max_vertices || tol >= max_tolerance {
            return (clean(&simplified, DEFAULT_SLIVER_AREA_M2), tol);
        }
        tol *= 2.0;
    }
}

fn check_finite(coords: &[Coord<f64>], context: &str) -> Result<()> {
    if coords.iter().all(|c| c.x.is_finite() && c.y.is_finite()) {
        Ok(())
    } else {
        Err(CoverageError::NonFiniteCoordinate {
            context: context.to_string(),
        })
    }
}

/// Проверяет и при необходимости исправляет входной полигон.
///
/// Неконечные координаты и вырожденные кольца — ошибка. Самопересечения
/// разрешаются оверлеем с правилом заполнения non-zero; результат проверяется
/// ещё раз. Возвращает валидную область.
pub fn sanitize_polygon(poly: &Polygon<f64>, context: &str) -> Result<Region> {
    check_finite(&poly.exterior().0, context)?;
    for ring in poly.interiors() {
        check_finite(&ring.0, context)?;
    }
    // Внешнее кольцо — против часовой стрелки, отверстия — по часовой: иначе
    // оверлей с правилом non-zero закрасил бы отверстие.
    let deduped = poly
        .remove_repeated_points()
        .orient(geo::orient::Direction::Default);
    if deduped.exterior().0.len() < 4 {
        return Err(CoverageError::DegeneratePolygon {
            context: context.to_string(),
        });
    }
    let region = if deduped.is_valid() {
        MultiPolygon::new(vec![deduped])
    } else {
        // Оверлей с пустым множеством перестраивает контур по правилу заполнения
        // и устраняет самопересечения.
        let repaired = deduped.union(&empty());
        if !repaired.is_valid() {
            let reason = repaired
                .validation_errors()
                .first()
                .map(|e| e.to_string())
                .unwrap_or_else(|| "unknown".to_string());
            return Err(CoverageError::InvalidPolygon {
                context: context.to_string(),
                reason,
            });
        }
        repaired
    };
    let cleaned = clean(&region, DEFAULT_SLIVER_AREA_M2);
    if is_empty(&cleaned) {
        return Err(CoverageError::DegeneratePolygon {
            context: context.to_string(),
        });
    }
    Ok(cleaned)
}

/// Проверка и исправление набора полигонов.
pub fn sanitize_region(region: &Region, context: &str) -> Result<Region> {
    let parts: Vec<Region> = region
        .0
        .iter()
        .map(|p| sanitize_polygon(p, context))
        .collect::<Result<_>>()?;
    Ok(union_all(parts.iter()))
}

/// Полигон из массива пар `[x, y]`.
pub fn polygon_from_pairs(exterior: &[[f64; 2]], holes: &[Vec<[f64; 2]>]) -> Polygon<f64> {
    let to_ring = |pts: &[[f64; 2]]| {
        LineString::new(close_ring(
            pts.iter().map(|p| Coord { x: p[0], y: p[1] }).collect(),
        ))
    };
    Polygon::new(
        to_ring(exterior),
        holes.iter().map(|h| to_ring(h)).collect(),
    )
}

/// Обратное преобразование: кольца полигона в массивы пар.
pub fn polygon_to_pairs(poly: &Polygon<f64>) -> Vec<Vec<[f64; 2]>> {
    std::iter::once(poly.exterior())
        .chain(poly.interiors().iter())
        .map(|ring| ring.0.iter().map(|c| [c.x, c.y]).collect())
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn square(x0: f64, y0: f64, side: f64) -> Region {
        rect_region(x0, y0, x0 + side, y0 + side)
    }

    #[test]
    fn union_counts_overlap_once() {
        let a = square(0.0, 0.0, 10.0);
        let b = square(5.0, 0.0, 10.0);
        let u = union_all([&a, &b]);
        assert!((area(&u) - 150.0).abs() < 1e-9);
    }

    #[test]
    fn subtract_creates_hole() {
        let outer = square(0.0, 0.0, 10.0);
        let inner = square(4.0, 4.0, 2.0);
        let diff = subtract(&outer, &inner);
        assert!((area(&diff) - 96.0).abs() < 1e-9);
        assert_eq!(diff.0.len(), 1);
        assert_eq!(diff.0[0].interiors().len(), 1);
    }

    #[test]
    fn halfplane_clip_halves_square() {
        let ring = vec![
            Coord { x: 0.0, y: 0.0 },
            Coord { x: 2.0, y: 0.0 },
            Coord { x: 2.0, y: 2.0 },
            Coord { x: 0.0, y: 2.0 },
        ];
        // x <= 1  <=>  -x + 1 >= 0
        let clipped = polygon_from_ring(clip_halfplane(&ring, -1.0, 0.0, 1.0)).unwrap();
        assert!((clipped.unsigned_area() - 2.0).abs() < 1e-12);
    }

    #[test]
    fn inscribed_circle_never_exceeds_disc() {
        let poly = inscribed_circle(Coord { x: 0.0, y: 0.0 }, 10.0, 256);
        let disc = std::f64::consts::PI * 100.0;
        assert!(poly.unsigned_area() < disc);
        assert!(poly.unsigned_area() > disc * 0.999);
    }

    #[test]
    fn sanitize_rejects_nan_and_degenerate() {
        let nan = polygon_from_pairs(&[[0.0, 0.0], [f64::NAN, 1.0], [1.0, 1.0]], &[]);
        assert!(matches!(
            sanitize_polygon(&nan, "t"),
            Err(CoverageError::NonFiniteCoordinate { .. })
        ));
        let line = polygon_from_pairs(&[[0.0, 0.0], [1.0, 1.0], [2.0, 2.0]], &[]);
        assert!(matches!(
            sanitize_polygon(&line, "t"),
            Err(CoverageError::DegeneratePolygon { .. })
        ));
    }

    #[test]
    fn sanitize_repairs_bowtie() {
        // Самопересекающаяся «бабочка»: два треугольника площадью по 1 м².
        let bowtie = polygon_from_pairs(&[[0.0, 0.0], [2.0, 2.0], [2.0, 0.0], [0.0, 2.0]], &[]);
        let fixed = sanitize_polygon(&bowtie, "bowtie").unwrap();
        assert!(fixed.is_valid());
        assert!((area(&fixed) - 2.0).abs() < 1e-9);
    }

    #[test]
    fn limit_vertices_respects_budget() {
        let circle =
            MultiPolygon::new(vec![inscribed_circle(Coord { x: 0.0, y: 0.0 }, 50.0, 2000)]);
        let (simplified, tol) = limit_vertices(&circle, 200, 0.001, 5.0);
        assert!(vertex_count(&simplified) <= 200);
        assert!(tol > 0.0);
        let rel = (area(&simplified) - area(&circle)).abs() / area(&circle);
        assert!(rel < 0.01, "relative area change {rel}");
    }
}
