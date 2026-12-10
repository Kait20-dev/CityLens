//! Аналитический пример из задания: S = 100 м², камеры 45 и 35 м² с
//! пересечением 15 м² → покрытие 65 м², уникальный вклад первой 30 м².
//! Области камер заданы готовыми полигонами (обследование), поэтому
//! результат проверяется точно.

use citylens_coverage::camera::{
    CameraConfig, CameraStatus, GeometryConfidence, MountType, PreparedCoverage,
};
use citylens_coverage::criticality::compare;
use citylens_coverage::events::{apply_event, Event, EventKind};
use citylens_coverage::model::{District, Intensity, ModelParams, Registry, WalkZone, ZoneKind};
use citylens_coverage::synthetic::synthetic_anchor;
use citylens_coverage::{evaluate, CoverageEngine};

const TOL: f64 = 1e-6;

fn rect(x0: f64, y0: f64, x1: f64, y1: f64) -> Vec<Vec<[f64; 2]>> {
    vec![vec![[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]
}

fn camera(id: &str, coverage: Vec<Vec<[f64; 2]>>, pos: [f64; 2]) -> CameraConfig {
    CameraConfig {
        id: id.into(),
        label: format!("analytic {id}"),
        position: Some(pos),
        height_m: Some(6.0),
        azimuth_deg: Some(90.0),
        tilt_deg: Some(30.0),
        hfov_deg: 90.0,
        vfov_deg: 60.0,
        resolution: [1920, 1080],
        max_range_m: 50.0,
        mount: MountType::Pole,
        status: CameraStatus::Online,
        last_telemetry_s: Some(0.0),
        geometry_version: 1,
        geometry: GeometryConfidence::Surveyed,
        ground_mapping: None,
        bad_visibility_mask: Vec::new(),
        prepared_coverage: Some(PreparedCoverage {
            polygons: vec![coverage],
            includes_occlusion: true,
        }),
        group: None,
    }
}

/// S = [0,10]×[0,10]; A = [0,4.5]×[0,10] (45); B = [3,6.5]×[0,10] (35); A∩B = 15.
fn district() -> District {
    District {
        id: "analytic".into(),
        name: "Аналитический пример (SYNTHETIC)".into(),
        synthetic: true,
        generator: None,
        seed: None,
        anchor: synthetic_anchor(),
        bounds: [-20.0, -20.0, 30.0, 30.0],
        blocks: Vec::new(),
        obstacles: Vec::new(),
        zones: vec![WalkZone {
            id: "S".into(),
            name: "S".into(),
            kind: ZoneKind::Plaza,
            polygons: vec![rect(0.0, 0.0, 10.0, 10.0)],
            block_id: None,
            intensity: Intensity::Medium,
            priority: Some(1.0),
        }],
        basemap: Vec::new(),
        landmarks: Vec::new(),
        cameras: vec![
            camera("A", rect(0.0, 0.0, 4.5, 10.0), [-5.0, 5.0]),
            camera("B", rect(3.0, 0.0, 6.5, 10.0), [-5.0, 6.0]),
        ],
        registry: Registry {
            declared_complete: true,
            gaps: Vec::new(),
            unlocated_scopes: Vec::new(),
        },
    }
}

#[test]
fn analytic_example_coverage_65_unique_30() {
    let engine = CoverageEngine::new(district(), ModelParams::default()).unwrap();
    let state = engine.initial_state();
    let a = evaluate(&engine, &state, None).unwrap();
    let t = &a.totals;
    assert!((t.study_area_m2 - 100.0).abs() < TOL);
    assert!(
        (t.confirmed_m2 - 65.0).abs() < TOL,
        "C = {}",
        t.confirmed_m2
    );
    assert!((t.k_min_pct - 65.0).abs() < TOL);
    assert!((t.blind_m2 - 35.0).abs() < TOL);
    assert!((t.redundant_m2 - 15.0).abs() < TOL);
    assert!((t.single_m2 - 50.0).abs() < TOL);
    assert!((t.double_m2 - 15.0).abs() < TOL);
    let ua = a.camera("A").unwrap().unique_m2;
    let ub = a.camera("B").unwrap().unique_m2;
    assert!((ua - 30.0).abs() < TOL, "U_A = {ua}");
    assert!((ub - 20.0).abs() < TOL, "U_B = {ub}");
    // Резервируемая другими часть первой камеры: 45 − 30 = 15.
    assert!((a.camera("A").unwrap().reserved_m2 - 15.0).abs() < TOL);
}

#[test]
fn disabling_first_camera_loses_exactly_its_unique_area() {
    let engine = CoverageEngine::new(district(), ModelParams::default()).unwrap();
    let state = engine.initial_state();
    let before = evaluate(&engine, &state, None).unwrap();
    let after = evaluate(&engine, &state.with_offline(&["A"]), Some(&before)).unwrap();
    let c = compare(&before, &after);
    assert!((after.totals.confirmed_m2 - 35.0).abs() < TOL);
    assert!((c.lost_confirmed_m2 - 30.0).abs() < TOL);
    assert!((c.newly_blind_m2 - 30.0).abs() < TOL);
}

#[test]
fn unknown_camera_is_uncertainty_not_blind_zone() {
    let engine = CoverageEngine::new(district(), ModelParams::default()).unwrap();
    let mut state = engine.initial_state();
    let lost = Event {
        id: "lost".into(),
        time_s: 10.0,
        camera_id: "A".into(),
        kind: EventKind::TelemetryLost,
        note: String::new(),
    };
    apply_event(&engine, &mut state, &lost).unwrap();
    let a = evaluate(&engine, &state, None).unwrap();
    let t = &a.totals;
    // Подтверждено только B (35); A может видеть 30 м² сверх B — это неизвестность.
    assert!((t.confirmed_m2 - 35.0).abs() < TOL);
    assert!((t.unknown_m2 - 30.0).abs() < TOL);
    assert!(
        (t.blind_m2 - 35.0).abs() < TOL,
        "blind must not grow: {}",
        t.blind_m2
    );
    assert!((t.k_max_pct - 65.0).abs() < TOL);
}
