//! Синтетический демонстрационный район и сценарии.
//!
//! Все данные этого модуля вымышлены: улицы, здания, камеры, события. Привязка
//! к WGS84 — заведомо условная точка в открытом море (55° с. ш., 3° в. д.),
//! чтобы демонстрацию нельзя было принять за реальный город.

pub mod cameras;
pub mod geo_util;
pub mod layout;
pub mod scenarios;

use crate::crs::GeoAnchor;
use crate::model::{
    BasemapFeature, BasemapKind, Block, District, Landmark, Registry, RegistryGap, UnlocatedScope,
    WalkZone,
};
use crate::obstacles::Obstacle;
use geo_util::{polygons_of, Rng};

/// Seed демонстрационного района.
pub const DEMO_SEED: u64 = 20_261_210;

/// Синтетическая географическая привязка.
pub fn synthetic_anchor() -> GeoAnchor {
    GeoAnchor {
        lat_deg: 55.0,
        lon_deg: 3.0,
        synthetic: true,
        note: "SYNTHETIC: условная точка в Северном море, не соответствует реальному городу".into(),
    }
}

/// Строит демонстрационный район (детерминированно по seed).
pub fn demo_district(seed: u64) -> District {
    let layout = layout::build_layout(seed);
    let mut rng = Rng::new(seed ^ 0xC0FF_EE00);
    let cameras = cameras::build_cameras(&layout, &mut rng);
    district_from_layout(&layout, cameras, seed)
}

/// Район для бенчмарков: та же планировка, `n` камер на опорах вдоль улиц.
pub fn bench_district(seed: u64, n: usize) -> District {
    let layout = layout::build_layout(seed);
    let mut rng = Rng::new(seed ^ 0xBE4C_0000 ^ n as u64);
    let cameras = cameras::build_bench_cameras(&layout, n, &mut rng);
    let mut d = district_from_layout(&layout, cameras, seed);
    d.id = format!("synthetic-bench-{n}");
    d.registry = Registry {
        declared_complete: true,
        gaps: Vec::new(),
        unlocated_scopes: Vec::new(),
    };
    d
}

/// Кандидаты для оптимизации размещения.
pub fn demo_candidates(seed: u64) -> Vec<crate::camera::CameraConfig> {
    let layout = layout::build_layout(seed);
    let mut rng = Rng::new(seed ^ 0xCA4D_1DA7);
    cameras::build_candidates(&layout, &mut rng)
}

fn district_from_layout(
    layout: &layout::Layout,
    cameras: Vec<crate::camera::CameraConfig>,
    seed: u64,
) -> District {
    let blocks = layout
        .blocks
        .iter()
        .map(|b| Block {
            id: b.id.to_string(),
            name: b.name.to_string(),
            rings: polygons_of(&b.region)
                .into_iter()
                .next()
                .unwrap_or_default(),
            profile: b.profile.to_string(),
        })
        .collect();
    let obstacles = layout
        .obstacles
        .iter()
        .map(|o| Obstacle {
            id: o.id.clone(),
            kind: o.kind,
            rings: polygons_of(&o.region)
                .into_iter()
                .next()
                .unwrap_or_default(),
            base_m: o.base_m,
            top_m: o.top_m,
            block_id: o.block_id.clone(),
            usage: o.usage.clone(),
        })
        .collect();
    let zones = layout
        .zones
        .iter()
        .map(|z| WalkZone {
            id: z.id.clone(),
            name: z.name.clone(),
            kind: z.kind,
            polygons: polygons_of(&z.region),
            block_id: z.block_id.clone(),
            intensity: z.intensity,
            priority: None,
        })
        .collect();
    let mut basemap = Vec::new();
    for (i, cw) in layout.carriageways.iter().enumerate() {
        basemap.push(BasemapFeature {
            id: format!("ROAD-{}", layout.streets[i].id),
            kind: BasemapKind::Carriageway,
            polygons: polygons_of(cw),
            name: layout.streets[i].name.to_string(),
        });
    }
    for (i, r) in layout.lawns.iter().enumerate() {
        basemap.push(BasemapFeature {
            id: format!("LAWN-{}", i + 1),
            kind: BasemapKind::Lawn,
            polygons: polygons_of(r),
            name: String::new(),
        });
    }
    for (i, r) in layout.water.iter().enumerate() {
        basemap.push(BasemapFeature {
            id: format!("WATER-{}", i + 1),
            kind: BasemapKind::Water,
            polygons: polygons_of(r),
            name: "Фонтан".into(),
        });
    }
    for (i, r) in layout.medians.iter().enumerate() {
        basemap.push(BasemapFeature {
            id: format!("MEDIAN-{}", i + 1),
            kind: BasemapKind::Median,
            polygons: polygons_of(r),
            name: String::new(),
        });
    }
    let mut landmarks: Vec<Landmark> = layout
        .landmarks
        .iter()
        .map(|(id, kind, name, p)| Landmark {
            id: id.clone(),
            kind: kind.clone(),
            name: name.clone(),
            position: [p.x, p.y],
        })
        .collect();
    for st in &layout.streets {
        let p = st.line.point_at(st.line.length() * 0.3);
        landmarks.push(Landmark {
            id: format!("STREET-{}", st.id),
            kind: "street".into(),
            name: st.name.to_string(),
            position: [p.x, p.y],
        });
    }
    let mut registry = Registry {
        declared_complete: false,
        gaps: Vec::new(),
        unlocated_scopes: Vec::new(),
    };
    if let Some(yard) = layout.regions.get("b5_yard") {
        if let Some(rings) = polygons_of(yard).into_iter().next() {
            registry.gaps.push(RegistryGap {
                id: "GAP-B5-YARD".into(),
                rings,
                reason: "Частная территория: камеры управляющей компании не переданы в реестр"
                    .into(),
            });
        }
    }
    if let Some(court) = layout.regions.get("b9_court") {
        if let Some(rings) = polygons_of(court).into_iter().next() {
            registry.unlocated_scopes.push(UnlocatedScope {
                camera_id: "CAM-23".into(),
                rings,
            });
        }
    }
    let [x0, y0, x1, y1] = layout.bounds;
    District {
        id: "synthetic-district-01".into(),
        name: "Синтетический район «Северная гавань» (SYNTHETIC)".into(),
        synthetic: true,
        generator: Some(format!(
            "citylens-coverage synthetic::demo_district v{}",
            env!("CARGO_PKG_VERSION")
        )),
        seed: Some(seed),
        anchor: synthetic_anchor(),
        bounds: [x0, y0, x1, y1],
        blocks,
        obstacles,
        zones,
        basemap,
        landmarks,
        cameras,
        registry,
    }
}
