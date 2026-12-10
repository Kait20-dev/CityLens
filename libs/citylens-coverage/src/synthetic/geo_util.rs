//! Вспомогательная геометрия для генератора синтетического района.

use geo::algorithm::buffer::{BufferStyle, LineCap, LineJoin};
use geo::{Buffer, Coord, LineString, MultiPolygon, Polygon};

use crate::geom::{self, Region};

/// Детерминированный генератор SplitMix64 (фиксированный seed → тот же район).
#[derive(Debug, Clone)]
pub struct Rng(u64);

impl Rng {
    pub fn new(seed: u64) -> Self {
        Self(seed)
    }

    pub fn next_u64(&mut self) -> u64 {
        self.0 = self.0.wrapping_add(0x9E37_79B9_7F4A_7C15);
        let mut z = self.0;
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        z ^ (z >> 31)
    }

    /// Равномерно в `[0, 1)`.
    pub fn unit(&mut self) -> f64 {
        (self.next_u64() >> 11) as f64 / (1u64 << 53) as f64
    }

    /// Равномерно в `[a, b)`.
    pub fn range(&mut self, a: f64, b: f64) -> f64 {
        a + (b - a) * self.unit()
    }
}

/// Ломаная с параметризацией по длине дуги.
#[derive(Debug, Clone)]
pub struct Polyline {
    pub pts: Vec<Coord<f64>>,
    cum: Vec<f64>,
}

impl Polyline {
    pub fn new(pts: &[[f64; 2]]) -> Self {
        let pts: Vec<Coord<f64>> = pts.iter().map(|p| Coord { x: p[0], y: p[1] }).collect();
        Self::from_coords(pts)
    }

    pub fn from_coords(pts: Vec<Coord<f64>>) -> Self {
        let mut cum = vec![0.0];
        for w in pts.windows(2) {
            let d = (w[1].x - w[0].x).hypot(w[1].y - w[0].y);
            cum.push(cum.last().copied().unwrap_or(0.0) + d);
        }
        Self { pts, cum }
    }

    /// Сглаживание Чайкина: плавные изгибы улиц вместо изломов.
    pub fn smoothed(&self, iterations: usize) -> Self {
        let mut pts = self.pts.clone();
        for _ in 0..iterations {
            let mut next = vec![pts[0]];
            for w in pts.windows(2) {
                let (a, b) = (w[0], w[1]);
                next.push(Coord {
                    x: 0.75 * a.x + 0.25 * b.x,
                    y: 0.75 * a.y + 0.25 * b.y,
                });
                next.push(Coord {
                    x: 0.25 * a.x + 0.75 * b.x,
                    y: 0.25 * a.y + 0.75 * b.y,
                });
            }
            next.push(*pts.last().unwrap_or(&pts[0]));
            pts = next;
        }
        Self::from_coords(pts)
    }

    pub fn length(&self) -> f64 {
        self.cum.last().copied().unwrap_or(0.0)
    }

    fn segment_at(&self, s: f64) -> (usize, f64) {
        let s = s.clamp(0.0, self.length());
        let i = match self.cum.binary_search_by(|v| v.total_cmp(&s)) {
            Ok(i) => i.min(self.pts.len() - 2),
            Err(i) => (i.max(1) - 1).min(self.pts.len() - 2),
        };
        let seg = self.cum[i + 1] - self.cum[i];
        let t = if seg > 0.0 {
            (s - self.cum[i]) / seg
        } else {
            0.0
        };
        (i, t)
    }

    pub fn point_at(&self, s: f64) -> Coord<f64> {
        let (i, t) = self.segment_at(s);
        let (a, b) = (self.pts[i], self.pts[i + 1]);
        Coord {
            x: a.x + t * (b.x - a.x),
            y: a.y + t * (b.y - a.y),
        }
    }

    /// Единичный касательный вектор.
    pub fn tangent_at(&self, s: f64) -> Coord<f64> {
        let (i, _) = self.segment_at(s);
        let (a, b) = (self.pts[i], self.pts[i + 1]);
        let d = (b.x - a.x).hypot(b.y - a.y).max(1e-12);
        Coord {
            x: (b.x - a.x) / d,
            y: (b.y - a.y) / d,
        }
    }

    /// Точка со смещением вбок: `lateral > 0` — слева по направлению ломаной.
    pub fn offset_point(&self, s: f64, lateral: f64) -> Coord<f64> {
        let p = self.point_at(s);
        let t = self.tangent_at(s);
        Coord {
            x: p.x - t.y * lateral,
            y: p.y + t.x * lateral,
        }
    }

    /// Параметр ближайшей точки ломаной.
    pub fn project(&self, p: Coord<f64>) -> f64 {
        let mut best = (f64::INFINITY, 0.0);
        for (i, w) in self.pts.windows(2).enumerate() {
            let (a, b) = (w[0], w[1]);
            let (dx, dy) = (b.x - a.x, b.y - a.y);
            let len2 = dx * dx + dy * dy;
            let t = if len2 > 0.0 {
                (((p.x - a.x) * dx + (p.y - a.y) * dy) / len2).clamp(0.0, 1.0)
            } else {
                0.0
            };
            let q = Coord {
                x: a.x + t * dx,
                y: a.y + t * dy,
            };
            let d = (p.x - q.x).hypot(p.y - q.y);
            if d < best.0 {
                best = (d, self.cum[i] + t * len2.sqrt());
            }
        }
        best.1
    }

    pub fn line_string(&self) -> LineString<f64> {
        LineString::new(self.pts.clone())
    }

    /// Полоса шириной `2·half_width` вокруг ломаной.
    pub fn band(&self, half_width: f64) -> Region {
        let style = BufferStyle::new(half_width)
            .line_join(LineJoin::Round(0.2))
            .line_cap(LineCap::Round(0.2));
        geom::clean(&self.line_string().buffer_with_style(style), 1e-3)
    }

    /// Первое пересечение с другой ломаной.
    pub fn intersection(&self, other: &Polyline) -> Option<Coord<f64>> {
        for a in self.pts.windows(2) {
            for b in other.pts.windows(2) {
                if let Some(p) = segment_intersection(a[0], a[1], b[0], b[1]) {
                    return Some(p);
                }
            }
        }
        None
    }
}

fn segment_intersection(
    p: Coord<f64>,
    p2: Coord<f64>,
    q: Coord<f64>,
    q2: Coord<f64>,
) -> Option<Coord<f64>> {
    let r = Coord {
        x: p2.x - p.x,
        y: p2.y - p.y,
    };
    let s = Coord {
        x: q2.x - q.x,
        y: q2.y - q.y,
    };
    let denom = r.x * s.y - r.y * s.x;
    if denom.abs() < 1e-12 {
        return None;
    }
    let t = ((q.x - p.x) * s.y - (q.y - p.y) * s.x) / denom;
    let u = ((q.x - p.x) * r.y - (q.y - p.y) * r.x) / denom;
    ((0.0..=1.0).contains(&t) && (0.0..=1.0).contains(&u)).then_some(Coord {
        x: p.x + t * r.x,
        y: p.y + t * r.y,
    })
}

/// Внутренний отступ области (отрицательный буфер) с острыми углами.
pub fn inset(region: &Region, d: f64) -> Region {
    let style = BufferStyle::new(-d).line_join(LineJoin::Miter(2.0));
    geom::clean(&region.buffer_with_style(style), 1.0)
}

/// Внешний буфер области.
pub fn outset(region: &Region, d: f64) -> Region {
    let style = BufferStyle::new(d).line_join(LineJoin::Miter(2.0));
    geom::clean(&region.buffer_with_style(style), 1e-3)
}

/// Многоугольник из относительных смещений вокруг точки.
pub fn poly_around(c: Coord<f64>, offsets: &[[f64; 2]]) -> Region {
    let ring: Vec<Coord<f64>> = offsets
        .iter()
        .map(|o| Coord {
            x: c.x + o[0],
            y: c.y + o[1],
        })
        .collect();
    geom::polygon_from_ring(ring)
        .and_then(|p| geom::sanitize_polygon(&p, "poly_around").ok())
        .unwrap_or_else(geom::empty)
}

/// Повёрнутый прямоугольник: центр, длина вдоль `dir`, ширина поперёк.
pub fn oriented_rect(c: Coord<f64>, dir: Coord<f64>, length: f64, width: f64) -> Region {
    let n = Coord {
        x: -dir.y,
        y: dir.x,
    };
    let (hl, hw) = (length / 2.0, width / 2.0);
    let p = |a: f64, b: f64| Coord {
        x: c.x + dir.x * a + n.x * b,
        y: c.y + dir.y * a + n.y * b,
    };
    geom::polygon_from_ring(vec![p(-hl, -hw), p(hl, -hw), p(hl, hw), p(-hl, hw)])
        .and_then(|poly| geom::sanitize_polygon(&poly, "oriented_rect").ok())
        .unwrap_or_else(geom::empty)
}

/// Круг (вписанный многоугольник).
pub fn disc(c: Coord<f64>, r: f64, n: usize) -> Region {
    MultiPolygon::new(vec![geom::inscribed_circle(c, r, n)])
}

/// Кольца полигона в формате модели.
pub fn rings_of(poly: &Polygon<f64>) -> Vec<Vec<[f64; 2]>> {
    geom::polygon_to_pairs(poly)
}

/// Все полигоны области в формате модели.
pub fn polygons_of(region: &Region) -> Vec<Vec<Vec<[f64; 2]>>> {
    region.0.iter().map(rings_of).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rng_is_deterministic() {
        let mut a = Rng::new(42);
        let mut b = Rng::new(42);
        for _ in 0..10 {
            assert_eq!(a.next_u64(), b.next_u64());
        }
        let u = Rng::new(7).unit();
        assert!((0.0..1.0).contains(&u));
    }

    #[test]
    fn polyline_offsets_left() {
        let l = Polyline::new(&[[0.0, 0.0], [10.0, 0.0]]);
        let p = l.offset_point(5.0, 2.0);
        assert!((p.x - 5.0).abs() < 1e-12 && (p.y - 2.0).abs() < 1e-12);
        assert!((l.project(Coord { x: 3.0, y: 7.0 }) - 3.0).abs() < 1e-12);
    }
}
