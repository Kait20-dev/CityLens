//! Экспорт результатов: GeoJSON в WGS84 (RFC 7946) и JSON статистики.
//!
//! Все площади и показатели вычисляются в локальной метрической системе
//! координат; GeoJSON — только представление для карты и интеграции.
//! Геометрия для экспорта упрощается с допуском [`ExportOptions::simplify_m`]
//! (по умолчанию 5 см), на площади в статистике это не влияет.
//! Каждая коллекция несёт блок `metadata` с признаком синтетических данных.

use geo::{Coord, LineString, Simplify};
use serde::Serialize;
use serde_json::{json, Value};

use crate::analysis::{Analysis, LAYER_NAMES};
use crate::criticality::{change_region, compare, n_minus_1, CHANGE_LAYERS};
use crate::crs::LocalFrame;
use crate::engine::CoverageEngine;
use crate::events::Event;
use crate::geom::{self, Region};
use crate::model::{polygons_region, rings_region};

/// Версия формата экспортируемых документов.
pub const FORMAT_VERSION: &str = "citylens-coverage/1";

/// Взаимоисключающие категории, разбивающие S.
pub const CATEGORY_LAYERS: [&str; 6] = [
    "blind",
    "unknown",
    "degraded_only",
    "single",
    "double",
    "triple_plus",
];

/// Параметры экспорта геометрии.
#[derive(Debug, Clone, Copy)]
pub struct ExportOptions {
    /// Допуск упрощения (Рамер — Дуглас — Пекер), м; 0 — без упрощения.
    pub simplify_m: f64,
    /// Знаков после запятой в градусах (7 ≈ 1 см).
    pub decimals: i32,
}

impl Default for ExportOptions {
    fn default() -> Self {
        Self {
            simplify_m: 0.05,
            decimals: 7,
        }
    }
}

fn round(v: f64, decimals: i32) -> f64 {
    let k = 10f64.powi(decimals);
    (v * k).round() / k
}

fn ring_json(frame: &LocalFrame, ring: &LineString<f64>, opts: &ExportOptions) -> Value {
    let pts: Vec<[f64; 2]> = ring
        .0
        .iter()
        .map(|c| {
            let g = frame.to_wgs84(*c);
            [round(g.x, opts.decimals), round(g.y, opts.decimals)]
        })
        .collect();
    json!(pts)
}

/// Геометрия GeoJSON (MultiPolygon, WGS84) для области в локальной СК.
/// Пустая после упрощения область даёт `None`.
pub fn region_geometry(frame: &LocalFrame, region: &Region, opts: &ExportOptions) -> Option<Value> {
    let simplified = if opts.simplify_m > 0.0 {
        geom::clean(&region.simplify(opts.simplify_m), 1e-4)
    } else {
        region.clone()
    };
    if simplified.0.is_empty() {
        return None;
    }
    let polys: Vec<Value> = simplified
        .0
        .iter()
        .map(|p| {
            let mut rings = vec![ring_json(frame, p.exterior(), opts)];
            rings.extend(p.interiors().iter().map(|r| ring_json(frame, r, opts)));
            Value::Array(rings)
        })
        .collect();
    Some(json!({"type": "MultiPolygon", "coordinates": polys}))
}

/// Точка GeoJSON (WGS84).
pub fn point_geometry(frame: &LocalFrame, p: [f64; 2], opts: &ExportOptions) -> Value {
    let g = frame.to_wgs84(Coord { x: p[0], y: p[1] });
    json!({"type": "Point", "coordinates": [round(g.x, opts.decimals), round(g.y, opts.decimals)]})
}

fn feature(id: String, geometry: Value, properties: Value) -> Value {
    json!({"type": "Feature", "id": id, "geometry": geometry, "properties": properties})
}

fn region_feature(
    frame: &LocalFrame,
    id: String,
    region: &Region,
    properties: Value,
    opts: &ExportOptions,
) -> Option<Value> {
    region_geometry(frame, region, opts).map(|g| feature(id, g, properties))
}

/// Метаданные документа: источник, синтетичность, СК.
pub fn metadata(engine: &CoverageEngine) -> Value {
    let d = engine.district();
    json!({
        "format": FORMAT_VERSION,
        "district_id": d.id,
        "district_name": d.name,
        "synthetic": d.synthetic,
        "synthetic_notice": if d.synthetic {
            "СИНТЕТИЧЕСКИЕ ДАННЫЕ: район, камеры и события сгенерированы; результаты вычислены алгоритмически и не являются измерениями"
        } else {
            ""
        },
        "generator": d.generator,
        "seed": d.seed,
        "anchor": d.anchor,
        "crs": "EPSG:4326 (RFC 7946, долгота/широта)",
        "computation_crs": "локальная касательная плоскость ENU, метры; площади в м²",
        "bounds_local_m": d.bounds,
    })
}

fn collection(engine: &CoverageEngine, name: &str, features: Vec<Value>) -> Value {
    json!({
        "type": "FeatureCollection",
        "name": name,
        "metadata": metadata(engine),
        "features": features,
    })
}

/// GeoJSON инфраструктуры: граница района, кварталы, препятствия, зоны S,
/// подложка, ориентиры, камеры, участки неполного реестра.
pub fn infrastructure_geojson(engine: &CoverageEngine, opts: &ExportOptions) -> Value {
    let d = engine.district();
    let frame = engine.frame();
    let mut f = Vec::new();
    let [x0, y0, x1, y1] = d.bounds;
    if let Some(x) = region_feature(
        frame,
        "district".into(),
        &geom::rect_region(x0, y0, x1, y1),
        json!({"layer": "district_boundary", "name": d.name, "synthetic": d.synthetic}),
        opts,
    ) {
        f.push(x);
    }
    for bf in &d.basemap {
        if let Ok(r) = polygons_region(&bf.polygons, &bf.id) {
            if let Some(x) = region_feature(
                frame,
                bf.id.clone(),
                &r,
                json!({"layer": "basemap", "kind": bf.kind, "name": bf.name}),
                opts,
            ) {
                f.push(x);
            }
        }
    }
    for b in engine.blocks() {
        let props =
            json!({"layer": "block", "block_id": b.id, "name": b.name, "profile": b.profile});
        if let Some(x) = region_feature(frame, b.id.clone(), &b.region, props, opts) {
            f.push(x);
        }
    }
    for z in engine.zones() {
        let intensity = d.zones.iter().find(|w| w.id == z.id).map(|w| w.intensity);
        let props = json!({
            "layer": "zone", "zone_id": z.id, "name": z.name, "kind": z.kind,
            "block_id": z.block_id, "weight": z.weight, "intensity": intensity, "area_m2": z.area_m2,
        });
        if let Some(x) = region_feature(frame, z.id.clone(), &z.region, props, opts) {
            f.push(x);
        }
    }
    for o in &d.obstacles {
        if let Ok(r) = rings_region(&o.rings, &o.id) {
            let props = json!({
                "layer": "obstacle", "obstacle_id": o.id, "kind": o.kind, "base_m": o.base_m,
                "top_m": o.top_m, "block_id": o.block_id, "usage": o.usage,
            });
            if let Some(x) = region_feature(frame, o.id.clone(), &r, props, opts) {
                f.push(x);
            }
        }
    }
    for g in &d.registry.gaps {
        if let Ok(r) = rings_region(&g.rings, &g.id) {
            let props = json!({"layer": "registry_gap", "gap_id": g.id, "reason": g.reason});
            if let Some(x) = region_feature(frame, g.id.clone(), &r, props, opts) {
                f.push(x);
            }
        }
    }
    for u in &d.registry.unlocated_scopes {
        if let Ok(r) = rings_region(&u.rings, &u.camera_id) {
            let props = json!({"layer": "unlocated_scope", "camera_id": u.camera_id});
            if let Some(x) =
                region_feature(frame, format!("scope-{}", u.camera_id), &r, props, opts)
            {
                f.push(x);
            }
        }
    }
    for l in &d.landmarks {
        let props =
            json!({"layer": "landmark", "landmark_id": l.id, "kind": l.kind, "name": l.name});
        f.push(feature(
            l.id.clone(),
            point_geometry(frame, l.position, opts),
            props,
        ));
    }
    for c in &d.cameras {
        let Some(p) = c.position else { continue };
        let props = json!({
            "layer": "camera", "camera_id": c.id, "label": c.label, "mount": c.mount,
            "height_m": c.height_m, "azimuth_deg": c.azimuth_deg, "tilt_deg": c.tilt_deg,
            "hfov_deg": c.hfov_deg, "vfov_deg": c.vfov_deg, "resolution": c.resolution,
            "max_range_m": c.max_range_m, "group": c.group, "geometry": c.geometry,
            "configured_status": c.status,
        });
        f.push(feature(c.id.clone(), point_geometry(frame, p, opts), props));
    }
    collection(engine, "infrastructure", f)
}

/// Статическая геометрия камер при номинальной позе: F (поле зрения на
/// земле), O (закрыто препятствиями), CV-пригодная часть F, G = F_cv \ O \ M
/// и верхняя оценка покрытия (для приближённых поз).
pub fn camera_geometry_geojson(engine: &CoverageEngine, opts: &ExportOptions) -> Value {
    let frame = engine.frame();
    let mut f = Vec::new();
    for c in &engine.district().cameras {
        let Ok(env) = engine.envelope(c) else {
            continue;
        };
        let base = |layer: &str, area: f64| json!({"layer": layer, "camera_id": c.id, "envelope": env.kind, "area_m2": area});
        if let Some(n) = &env.nominal {
            for (layer, r) in [
                ("camera_fov", &n.footprint),
                ("camera_cv_usable", &n.cv_usable),
                ("camera_occluded", &n.occluded),
                ("camera_static_mask", &n.static_mask),
                ("camera_visible", &n.usable_all),
            ] {
                if let Some(x) = region_feature(
                    frame,
                    format!("{}:{layer}", c.id),
                    r,
                    base(layer, geom::area(r)),
                    opts,
                ) {
                    f.push(x);
                }
            }
        }
        let r = &env.max_usable;
        if let Some(x) = region_feature(
            frame,
            format!("{}:camera_envelope_max", c.id),
            r,
            base("camera_envelope_max", geom::area(r)),
            opts,
        ) {
            f.push(x);
        }
    }
    collection(engine, "camera_geometry", f)
}

/// Слои покрытия района в момент анализа: взаимоисключающие категории
/// (`role = "category"`) и тематические слои (`role = "thematic"`).
pub fn layers_geojson(engine: &CoverageEngine, analysis: &Analysis, opts: &ExportOptions) -> Value {
    let frame = engine.frame();
    let study = engine.study_area_m2();
    let mut f = Vec::new();
    for name in LAYER_NAMES {
        let Some(r) = analysis.dissolved_layer(name) else {
            continue;
        };
        let area = geom::area(&r);
        let role = if CATEGORY_LAYERS.contains(&name) {
            "category"
        } else {
            "thematic"
        };
        let props = json!({
            "layer": name, "role": role, "area_m2": area,
            "share_pct": if study > 0.0 { 100.0 * area / study } else { 0.0 },
            "time_s": analysis.time_s,
        });
        if let Some(x) = region_feature(frame, name.to_string(), &r, props, opts) {
            f.push(x);
        }
    }
    collection(engine, "coverage_layers", f)
}

/// Динамические слои камер: фактическое покрытие в S и уникальная область U_i.
pub fn camera_layers_geojson(
    engine: &CoverageEngine,
    analysis: &Analysis,
    opts: &ExportOptions,
) -> Value {
    let frame = engine.frame();
    let mut f = Vec::new();
    for (i, a) in analysis.actuals.iter().enumerate() {
        let unique = analysis.unique_region(i);
        for (layer, r) in [
            ("camera_actual", &a.usable),
            ("camera_possible", &a.possible),
            ("camera_unique", &unique),
        ] {
            let props = json!({"layer": layer, "camera_id": a.camera_id, "status": a.status, "area_m2": geom::area(r)});
            if let Some(x) =
                region_feature(frame, format!("{}:{layer}", a.camera_id), r, props, opts)
            {
                f.push(x);
            }
        }
    }
    collection(engine, "camera_layers", f)
}

/// Области изменений «до/после».
pub fn change_geojson(
    engine: &CoverageEngine,
    before: &Analysis,
    after: &Analysis,
    opts: &ExportOptions,
) -> Value {
    let frame = engine.frame();
    let mut f = Vec::new();
    for name in CHANGE_LAYERS {
        let Some(r) = change_region(before, after, name) else {
            continue;
        };
        let r = geom::union_all([&r]);
        let props = json!({"layer": name, "area_m2": geom::area(&r)});
        if let Some(x) = region_feature(frame, name.to_string(), &r, props, opts) {
            f.push(x);
        }
    }
    collection(engine, "changes", f)
}

/// Статистика анализа: общие показатели, кварталы, зоны, камеры, время.
pub fn analysis_json(analysis: &Analysis) -> Value {
    json!({
        "time_s": analysis.time_s,
        "label": analysis.label,
        "totals": analysis.totals,
        "blocks": analysis.blocks,
        "zones": analysis.zones,
        "cameras": analysis.cameras,
        "timing": analysis.timing,
    })
}

/// Описание сценария в ответе.
#[derive(Debug, Clone, Serialize)]
pub struct ScenarioInfo<'a> {
    pub id: &'a str,
    pub title: &'a str,
    pub description: &'a str,
    pub eval_time_s: f64,
    pub events: &'a [Event],
}

/// Полный документ сценария: статистика, слои, слои камер, сравнение с базой
/// и рейтинг критичности. Формат одинаков для `export` и HTTP-ответа `serve`.
pub fn scenario_payload(
    engine: &CoverageEngine,
    info: &ScenarioInfo<'_>,
    analysis: &Analysis,
    baseline: Option<&Analysis>,
    opts: &ExportOptions,
) -> Value {
    let comparison = baseline.map(|b| compare(b, analysis));
    let changes = baseline.map(|b| change_geojson(engine, b, analysis, opts));
    json!({
        "metadata": metadata(engine),
        "synthetic": engine.district().synthetic,
        "scenario": info,
        "analysis": analysis_json(analysis),
        "criticality": n_minus_1(analysis),
        "comparison": comparison,
        "layers": layers_geojson(engine, analysis, opts),
        "camera_layers": camera_layers_geojson(engine, analysis, opts),
        "changes": changes,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::analysis::evaluate;
    use crate::model::ModelParams;
    use crate::synthetic::{demo_district, DEMO_SEED};

    #[test]
    fn geojson_is_wgs84_and_marked_synthetic() {
        let engine = CoverageEngine::new(demo_district(DEMO_SEED), ModelParams::default()).unwrap();
        let opts = ExportOptions::default();
        let infra = infrastructure_geojson(&engine, &opts);
        assert_eq!(infra["type"], "FeatureCollection");
        assert_eq!(infra["metadata"]["synthetic"], true);
        let feats = infra["features"].as_array().unwrap();
        assert!(feats.iter().any(|f| f["properties"]["layer"] == "camera"));
        // Координаты — градусы вблизи синтетической привязки.
        let anchor = &engine.district().anchor;
        for f in feats.iter().filter(|f| f["geometry"]["type"] == "Point") {
            let c = f["geometry"]["coordinates"].as_array().unwrap();
            let (lon, lat) = (c[0].as_f64().unwrap(), c[1].as_f64().unwrap());
            assert!((lon - anchor.lon_deg).abs() < 0.05 && (lat - anchor.lat_deg).abs() < 0.05);
        }
        let state = engine.initial_state();
        let a = evaluate(&engine, &state, None).unwrap();
        let layers = layers_geojson(&engine, &a, &opts);
        let cats: Vec<&str> = layers["features"]
            .as_array()
            .unwrap()
            .iter()
            .filter(|f| f["properties"]["role"] == "category")
            .map(|f| f["properties"]["layer"].as_str().unwrap())
            .collect();
        assert!(cats.contains(&"blind") && cats.contains(&"single"));
        // Сумма площадей категорий равна S (до упрощения геометрии).
        let sum: f64 = layers["features"]
            .as_array()
            .unwrap()
            .iter()
            .filter(|f| f["properties"]["role"] == "category")
            .map(|f| f["properties"]["area_m2"].as_f64().unwrap())
            .sum();
        assert!(
            (sum - engine.study_area_m2()).abs() < 1.0,
            "{sum} vs {}",
            engine.study_area_m2()
        );
    }
}
