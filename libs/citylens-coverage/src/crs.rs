//! Системы координат: локальная касательная плоскость (ENU, метры) и WGS84.
//!
//! Все расчёты площадей выполняются в локальной метрической системе. В WGS84
//! (долгота, широта в градусах) координаты переводятся только при экспорте.
//! Преобразование точное: геодезические координаты → ECEF → ENU на эллипсоиде
//! WGS84, без приближения «метры на градус». Точки локальной плоскости z = 0
//! экспортируются с отбрасыванием эллипсоидальной высоты (на расстоянии 1 км от
//! начала точка плоскости лежит примерно на 8 см выше эллипсоида; горизонтальное
//! смещение от этого — порядка 1e-5 м).

use geo::{Coord, MapCoords, MultiPolygon};
use serde::{Deserialize, Serialize};

use crate::error::{CoverageError, Result};

const WGS84_A: f64 = 6_378_137.0;
const WGS84_F: f64 = 1.0 / 298.257_223_563;

/// Географическая привязка начала локальной системы.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct GeoAnchor {
    /// Широта начала координат, градусы WGS84.
    pub lat_deg: f64,
    /// Долгота начала координат, градусы WGS84.
    pub lon_deg: f64,
    /// Признак синтетической привязки (не соответствует реальному месту).
    pub synthetic: bool,
    /// Пояснение к привязке.
    #[serde(default)]
    pub note: String,
}

/// Локальная касательная плоскость ENU с точными прямым и обратным преобразованиями.
#[derive(Debug, Clone)]
pub struct LocalFrame {
    anchor: GeoAnchor,
    sin_lat: f64,
    cos_lat: f64,
    sin_lon: f64,
    cos_lon: f64,
    origin_ecef: [f64; 3],
}

fn e2() -> f64 {
    WGS84_F * (2.0 - WGS84_F)
}

fn geodetic_to_ecef(lat: f64, lon: f64, h: f64) -> [f64; 3] {
    let (sl, cl) = lat.sin_cos();
    let (so, co) = lon.sin_cos();
    let n = WGS84_A / (1.0 - e2() * sl * sl).sqrt();
    [
        (n + h) * cl * co,
        (n + h) * cl * so,
        (n * (1.0 - e2()) + h) * sl,
    ]
}

fn ecef_to_geodetic(p: [f64; 3]) -> (f64, f64, f64) {
    let [x, y, z] = p;
    let lon = y.atan2(x);
    let rho = (x * x + y * y).sqrt();
    let mut lat = z.atan2(rho * (1.0 - e2()));
    let mut h = 0.0;
    for _ in 0..8 {
        let sl = lat.sin();
        let n = WGS84_A / (1.0 - e2() * sl * sl).sqrt();
        h = rho / lat.cos() - n;
        lat = z.atan2(rho * (1.0 - e2() * n / (n + h)));
    }
    (lat, lon, h)
}

impl LocalFrame {
    /// Создаёт систему с началом в точке привязки.
    pub fn new(anchor: GeoAnchor) -> Result<Self> {
        if !(anchor.lat_deg.is_finite()
            && anchor.lon_deg.is_finite()
            && anchor.lat_deg.abs() < 89.0
            && anchor.lon_deg.abs() <= 180.0)
        {
            return Err(CoverageError::InvalidParameter(format!(
                "geo anchor out of range: lat {}, lon {}",
                anchor.lat_deg, anchor.lon_deg
            )));
        }
        let lat = anchor.lat_deg.to_radians();
        let lon = anchor.lon_deg.to_radians();
        Ok(Self {
            sin_lat: lat.sin(),
            cos_lat: lat.cos(),
            sin_lon: lon.sin(),
            cos_lon: lon.cos(),
            origin_ecef: geodetic_to_ecef(lat, lon, 0.0),
            anchor,
        })
    }

    /// Привязка системы.
    pub fn anchor(&self) -> &GeoAnchor {
        &self.anchor
    }

    /// Локальная точка (восток, север, м) → (долгота, широта) в градусах.
    pub fn to_wgs84(&self, p: Coord<f64>) -> Coord<f64> {
        let (e, n) = (p.x, p.y);
        let dx = -self.sin_lon * e - self.sin_lat * self.cos_lon * n;
        let dy = self.cos_lon * e - self.sin_lat * self.sin_lon * n;
        let dz = self.cos_lat * n;
        let ecef = [
            self.origin_ecef[0] + dx,
            self.origin_ecef[1] + dy,
            self.origin_ecef[2] + dz,
        ];
        let (lat, lon, _h) = ecef_to_geodetic(ecef);
        Coord {
            x: lon.to_degrees(),
            y: lat.to_degrees(),
        }
    }

    /// (долгота, широта) в градусах → локальная точка (м) на касательной плоскости.
    pub fn from_wgs84(&self, lonlat: Coord<f64>) -> Coord<f64> {
        let ecef = geodetic_to_ecef(lonlat.y.to_radians(), lonlat.x.to_radians(), 0.0);
        let dx = ecef[0] - self.origin_ecef[0];
        let dy = ecef[1] - self.origin_ecef[1];
        let dz = ecef[2] - self.origin_ecef[2];
        Coord {
            x: -self.sin_lon * dx + self.cos_lon * dy,
            y: -self.sin_lat * self.cos_lon * dx - self.sin_lat * self.sin_lon * dy
                + self.cos_lat * dz,
        }
    }

    /// Перепроецирование области из локальной системы в WGS84.
    pub fn region_to_wgs84(&self, region: &MultiPolygon<f64>) -> MultiPolygon<f64> {
        region.map_coords(|c| self.to_wgs84(c))
    }

    /// Перепроецирование области из WGS84 в локальную систему.
    pub fn region_from_wgs84(&self, region: &MultiPolygon<f64>) -> MultiPolygon<f64> {
        region.map_coords(|c| self.from_wgs84(c))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::geom::{area, rect_region};
    use geo::GeodesicArea;

    fn frame() -> LocalFrame {
        LocalFrame::new(GeoAnchor {
            lat_deg: 55.0,
            lon_deg: 3.0,
            synthetic: true,
            note: "test".into(),
        })
        .unwrap()
    }

    #[test]
    fn origin_maps_to_anchor() {
        let f = frame();
        let g = f.to_wgs84(Coord { x: 0.0, y: 0.0 });
        assert!((g.x - 3.0).abs() < 1e-12 && (g.y - 55.0).abs() < 1e-12);
    }

    #[test]
    fn roundtrip_is_submillimetre() {
        let f = frame();
        for &(x, y) in &[
            (0.0, 0.0),
            (1500.0, -800.0),
            (-2000.0, 2000.0),
            (123.4, 987.6),
        ] {
            let back = f.from_wgs84(f.to_wgs84(Coord { x, y }));
            assert!(
                (back.x - x).abs() < 1e-3 && (back.y - y).abs() < 1e-3,
                "{back:?}"
            );
        }
    }

    #[test]
    fn one_km_north_is_about_0_009_degrees() {
        let f = frame();
        let g = f.to_wgs84(Coord { x: 0.0, y: 1000.0 });
        // Длина градуса меридиана на 55° ≈ 111 263 м.
        let expected = 1000.0 / 111_263.0;
        assert!((g.y - 55.0 - expected).abs() < 1e-5);
        assert!((g.x - 3.0).abs() < 1e-9);
    }

    #[test]
    fn reprojected_area_matches_geodesic_area() {
        let f = frame();
        let local = rect_region(200.0, 300.0, 700.0, 900.0);
        let wgs = f.region_to_wgs84(&local);
        let geodesic = wgs.geodesic_area_unsigned();
        let planar = area(&local);
        assert!(
            (geodesic - planar).abs() / planar < 1e-4,
            "{geodesic} vs {planar}"
        );
        // Площадь «в градусах» бессмысленна: она на десять порядков меньше.
        assert!(area(&wgs) < 1e-4);
    }

    #[test]
    fn rejects_polar_anchor() {
        let bad = GeoAnchor {
            lat_deg: 90.0,
            lon_deg: 0.0,
            synthetic: true,
            note: String::new(),
        };
        assert!(LocalFrame::new(bad).is_err());
    }
}
