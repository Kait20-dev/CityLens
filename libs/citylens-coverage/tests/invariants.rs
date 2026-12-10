//! Инварианты расчёта на синтетическом демонстрационном районе.

use std::sync::OnceLock;

use citylens_coverage::analysis::Analysis;
use citylens_coverage::camera::CameraStatus;
use citylens_coverage::criticality::{compare, n_minus_1};
use citylens_coverage::events::{
    apply_event, apply_visibility_report, AdapterOutcome, Event, EventKind, MaskGeometry,
    NormalizedPoint, Severity, VisibilityReport,
};
use citylens_coverage::geom;
use citylens_coverage::optimize::{greedy_placement, Objective};
use citylens_coverage::synthetic::scenarios::{
    demo_scenarios, CRITICAL_BLOCK_CAMERA, FULLY_REDUNDANT_CAMERA, HIGH_UNIQUE_CAMERA,
};
use citylens_coverage::synthetic::{demo_candidates, demo_district, DEMO_SEED};
use citylens_coverage::{evaluate, CoverageEngine, InfrastructureState, ModelParams};

/// Допуск площадей, м² (ошибки округления булевых операций).
const EPS: f64 = 0.01;

/// Допуск сумм по району, м²: результаты булевых операций привязываются к
/// сетке 0,1 мм, и невязка суммы категорий растёт с периметром слоёв
/// (≈ 0,1 м² на 92 718 м², то есть 10⁻⁶ от S).
fn district_tol() -> f64 {
    base().totals.study_area_m2 * 1e-5
}

fn engine() -> &'static CoverageEngine {
    static E: OnceLock<CoverageEngine> = OnceLock::new();
    E.get_or_init(|| CoverageEngine::new(demo_district(DEMO_SEED), ModelParams::default()).unwrap())
}

fn base() -> &'static Analysis {
    static A: OnceLock<Analysis> = OnceLock::new();
    A.get_or_init(|| evaluate(engine(), &engine().initial_state(), None).unwrap())
}

fn event(camera: &str, t: f64, kind: EventKind) -> Event {
    Event {
        id: format!("{camera}-{t}"),
        time_s: t,
        camera_id: camera.into(),
        kind,
        note: String::new(),
    }
}

fn with_events(events: &[Event]) -> InfrastructureState {
    let mut s = engine().initial_state();
    for e in events {
        apply_event(engine(), &mut s, e).unwrap();
    }
    s
}

#[test]
fn coverage_bounded_by_study_area_and_categories_partition_it() {
    let t = &base().totals;
    assert!(t.confirmed_m2 <= t.study_area_m2 + EPS);
    assert!(t.possible_m2 <= t.study_area_m2 + EPS);
    assert!(t.confirmed_m2 <= t.possible_m2 + EPS, "C_min ⊆ C_max");
    assert!(t.k_min_pct <= t.k_max_pct + 1e-9);
    let sum = t.blind_m2
        + t.unknown_m2
        + t.degraded_only_m2
        + t.single_m2
        + t.double_m2
        + t.triple_plus_m2;
    let tol = district_tol();
    assert!(
        (sum - t.study_area_m2).abs() < tol,
        "partition: {sum} vs {}",
        t.study_area_m2
    );
    assert!(t.partition_residual_m2 < tol);
    // C_min = ухудшенное ∪ надёжные уровни.
    let conf = t.degraded_only_m2 + t.single_m2 + t.double_m2 + t.triple_plus_m2;
    assert!((conf - t.confirmed_m2).abs() < tol);
}

#[test]
fn categories_are_pairwise_disjoint() {
    let names = [
        "blind",
        "unknown",
        "degraded_only",
        "single",
        "double",
        "triple_plus",
    ];
    let layers: Vec<_> = names
        .iter()
        .map(|n| base().dissolved_layer(n).unwrap())
        .collect();
    for i in 0..layers.len() {
        for j in i + 1..layers.len() {
            // Общие границы категорий имеют длину в километры; сдвиг вершин
            // при привязке к сетке 0,1 мм даёт перекрытия порядка 0,01 м².
            let ov = geom::area(&geom::intersect(&layers[i], &layers[j]));
            assert!(ov < district_tol(), "{} ∩ {} = {ov}", names[i], names[j]);
        }
    }
}

#[test]
fn no_double_counting_unique_plus_redundant_equals_confirmed() {
    let a = base();
    let sum_unique: f64 = a.cameras.iter().map(|c| c.unique_m2).sum();
    let sum_actual: f64 = a.cameras.iter().map(|c| c.actual_m2).sum();
    let tol = district_tol();
    assert!(a.totals.redundant_m2 <= a.totals.confirmed_m2 + EPS);
    assert!((sum_unique + a.totals.redundant_m2 - a.totals.confirmed_m2).abs() < tol);
    assert!(sum_actual + EPS >= a.totals.confirmed_m2);
    // Объединение слоя совпадает с суммой по плиткам (плитки не пересекаются).
    let dissolved = geom::area(&a.dissolved_layer("confirmed").unwrap());
    assert!((dissolved - a.totals.confirmed_m2).abs() < tol);
}

#[test]
fn disabling_camera_loses_exactly_its_unique_area_and_never_adds() {
    for id in ["CAM-01", "CAM-09", "CAM-16", "CAM-31", "CAM-05"] {
        let after = evaluate(
            engine(),
            &engine().initial_state().with_offline(&[id]),
            Some(base()),
        )
        .unwrap();
        let c = compare(base(), &after);
        let unique = base().camera(id).unwrap().unique_m2;
        assert!(after.totals.confirmed_m2 <= base().totals.confirmed_m2 + EPS);
        assert!(
            c.gained_confirmed_m2 < EPS,
            "{id}: gained {}",
            c.gained_confirmed_m2
        );
        assert!(
            (c.lost_confirmed_m2 - unique).abs() < district_tol(),
            "{id}: lost {} vs U {unique}",
            c.lost_confirmed_m2
        );
    }
}

#[test]
fn adding_cameras_never_decreases_coverage() {
    let mut state = engine().initial_state();
    state
        .cameras
        .extend(demo_candidates(DEMO_SEED).into_iter().take(4));
    let after = evaluate(engine(), &state, Some(base())).unwrap();
    assert!(after.totals.confirmed_m2 + EPS >= base().totals.confirmed_m2);
    assert!(after.totals.blind_m2 <= base().totals.blind_m2 + EPS);
    for (zb, za) in base().zones.iter().zip(&after.zones) {
        assert!(
            za.areas.confirmed_m2 + EPS >= zb.areas.confirmed_m2,
            "zone {}",
            zb.id
        );
    }
}

#[test]
fn incremental_result_equals_full_recomputation() {
    let sc = demo_scenarios(engine().district());
    for s in sc.iter().skip(1) {
        let state = s.state(engine(), &engine().initial_state()).unwrap();
        let inc = evaluate(engine(), &state, Some(base())).unwrap();
        let full = evaluate(engine(), &state, None).unwrap();
        assert!(inc.timing.tiles_recomputed <= full.timing.tiles_recomputed);
        let (a, b) = (&inc.totals, &full.totals);
        for (x, y) in [
            (a.confirmed_m2, b.confirmed_m2),
            (a.possible_m2, b.possible_m2),
            (a.blind_m2, b.blind_m2),
            (a.unknown_m2, b.unknown_m2),
            (a.redundant_m2, b.redundant_m2),
            (a.dynamic_blind_m2, b.dynamic_blind_m2),
        ] {
            assert!((x - y).abs() < 1e-6, "{}: {x} vs {y}", s.id);
        }
        for (ci, cf) in inc.cameras.iter().zip(&full.cameras) {
            assert!((ci.unique_m2 - cf.unique_m2).abs() < 1e-6);
        }
    }
}

#[test]
fn unknown_status_is_not_counted_as_blind() {
    let lost: Vec<Event> = ["CAM-18", "CAM-19", "CAM-41"]
        .iter()
        .map(|id| event(id, 5.0, EventKind::TelemetryLost))
        .collect();
    let after = evaluate(engine(), &with_events(&lost), Some(base())).unwrap();
    assert!(after.totals.blind_m2 <= base().totals.blind_m2 + EPS);
    assert!(after.totals.unknown_m2 > base().totals.unknown_m2 + 100.0);
    assert!(after.totals.confirmed_m2 < base().totals.confirmed_m2);
    for id in ["CAM-18", "CAM-19", "CAM-41"] {
        assert_eq!(after.camera(id).unwrap().status, CameraStatus::Unknown);
    }
}

#[test]
fn glare_mask_creates_dynamic_blind_zone_and_clearing_restores_state() {
    let glare = MaskGeometry::Image {
        polygons: vec![vec![[0.3, 0.3], [1.0, 0.3], [1.0, 1.0], [0.3, 1.0]]],
    };
    let e1 = event(
        "CAM-19",
        5.0,
        EventKind::Glare {
            mask: glare,
            severity: Severity::Full,
        },
    );
    let after = evaluate(
        engine(),
        &with_events(std::slice::from_ref(&e1)),
        Some(base()),
    )
    .unwrap();
    assert!(
        after.totals.dynamic_blind_m2 > 10.0,
        "dyn blind {}",
        after.totals.dynamic_blind_m2
    );
    assert!(after.totals.confirmed_m2 < base().totals.confirmed_m2);
    let e2 = event("CAM-19", 6.0, EventKind::VisibilityCleared);
    let restored = evaluate(engine(), &with_events(&[e1, e2]), Some(&after)).unwrap();
    assert!((restored.totals.confirmed_m2 - base().totals.confirmed_m2).abs() < 1e-6);
    assert!(restored.totals.dynamic_blind_m2 < EPS);
}

#[test]
fn unplaceable_mask_and_unconfirmed_view_change_become_uncertainty() {
    let mask = MaskGeometry::Image {
        polygons: vec![vec![[0.5, 0.5], [0.9, 0.5], [0.9, 0.9], [0.5, 0.9]]],
    };
    let events = [
        event("CAM-28", 5.0, EventKind::PartialOcclusion { mask }),
        event(
            "CAM-20",
            5.0,
            EventKind::ViewChange {
                azimuth_deg: None,
                tilt_deg: None,
                confirmed: false,
            },
        ),
    ];
    let after = evaluate(engine(), &with_events(&events), Some(base())).unwrap();
    assert!(after.totals.blind_m2 <= base().totals.blind_m2 + EPS);
    let c20 = after.camera("CAM-20").unwrap();
    assert!(c20.actual_m2 < EPS && c20.possible_m2 > 100.0);
}

#[test]
fn visibility_adapter_maps_statuses() {
    let e = engine();
    let mut s = e.initial_state();
    let report = |cam: &str, status: &str, zones: Vec<Vec<NormalizedPoint>>| VisibilityReport {
        camera_id: cam.into(),
        timestamp: "2026-12-10T12:00:00Z".into(),
        status: status.into(),
        coverage: None,
        issues: Vec::new(),
        blind_zones: zones,
    };
    let quad = vec![
        NormalizedPoint { x: 0.4, y: 0.5 },
        NormalizedPoint { x: 0.9, y: 0.5 },
        NormalizedPoint { x: 0.9, y: 0.95 },
        NormalizedPoint { x: 0.4, y: 0.95 },
    ];
    let out = apply_visibility_report(
        e,
        &mut s,
        &report("CAM-19", "degraded", vec![quad.clone()]),
        1.0,
    )
    .unwrap();
    assert!(
        matches!(out, AdapterOutcome::Applied { mask_area_m2 } if mask_area_m2 > 1.0),
        "{out:?}"
    );
    let out =
        apply_visibility_report(e, &mut s, &report("CAM-28", "degraded", vec![quad]), 1.0).unwrap();
    assert!(matches!(out, AdapterOutcome::Uncertain { .. }), "{out:?}");
    apply_visibility_report(e, &mut s, &report("CAM-05", "offline", vec![]), 1.0).unwrap();
    assert_eq!(s.runtime["CAM-05"].reported_status, CameraStatus::Offline);
    apply_visibility_report(e, &mut s, &report("CAM-05", "healthy", vec![]), 2.0).unwrap();
    assert_eq!(s.runtime["CAM-05"].reported_status, CameraStatus::Online);
    apply_visibility_report(e, &mut s, &report("CAM-19", "healthy", vec![]), 2.0).unwrap();
    assert!(s.runtime["CAM-19"].masks.is_empty());
}

#[test]
fn demo_scenarios_match_their_design() {
    let sc = demo_scenarios(engine().district());
    let run = |id: &str| {
        let s = sc.iter().find(|s| s.id == id).unwrap();
        let st = s.state(engine(), &engine().initial_state()).unwrap();
        let a = evaluate(engine(), &st, Some(base())).unwrap();
        compare(base(), &a)
    };
    // Камера сценария 2 — первая в рейтинге N−1 по взвешенной потере.
    let rank = n_minus_1(base());
    assert_eq!(rank[0].camera_id, HIGH_UNIQUE_CAMERA);
    let c2 = run("s2-unique-offline");
    assert!(c2.lost_confirmed_m2 > 500.0);
    // Сценарий 3: полностью резервируемая камера — потерь нет.
    assert!(base().camera(FULLY_REDUNDANT_CAMERA).unwrap().unique_m2 < EPS);
    let c3 = run("s3-redundant-offline");
    assert!(c3.lost_confirmed_m2 < EPS && c3.newly_blind_m2 < EPS);
    // Квартал B4 зависит от одной камеры.
    let b4 = base().blocks.iter().find(|b| b.id == "B4").unwrap();
    assert_eq!(b4.dominant_camera.as_deref(), Some(CRITICAL_BLOCK_CAMERA));
    assert!(b4.dominant_share_pct > 70.0);
    // Сценарий 4: засветка — динамическая слепая зона и ухудшение.
    let c4 = run("s4-glare");
    assert!(c4.after.dynamic_blind_m2 > 10.0);
    // Сценарий 5: групповой отказ теряет больше, чем отказ одной камеры группы.
    let c5 = run("s5-group-failure");
    assert!(c5.lost_confirmed_m2 > 1000.0);
    // Сценарий 6: неполные сведения — растёт неизвестное, слепое не растёт.
    let c6 = run("s6-incomplete");
    assert!(c6.delta.unknown_m2 > 1000.0);
    assert!(
        c6.delta.blind_m2 < EPS,
        "blind grew by {}",
        c6.delta.blind_m2
    );
}

#[test]
fn greedy_placement_is_verified_and_gains_do_not_increase() {
    let cands = demo_candidates(DEMO_SEED);
    let r = greedy_placement(
        engine(),
        &engine().initial_state(),
        base(),
        &cands,
        4,
        Objective::Weighted,
    )
    .unwrap();
    assert!(!r.steps.is_empty());
    let last = r.steps.last().unwrap();
    assert!((last.cumulative_k_min_pct - r.verified_k_min_pct).abs() < 1e-3);
    for w in r.steps.windows(2) {
        assert!(w[1].weighted_gain <= w[0].weighted_gain + 1e-6);
    }
}

#[test]
fn demo_district_is_deterministic() {
    let a = serde_json::to_string(&demo_district(DEMO_SEED)).unwrap();
    let b = serde_json::to_string(&demo_district(DEMO_SEED)).unwrap();
    assert_eq!(a, b);
    let d = demo_district(DEMO_SEED);
    assert!(d.synthetic);
    assert!((30..=50).contains(&d.cameras.len()));
    assert!((6..=12).contains(&d.blocks.len()));
    let [x0, y0, x1, y1] = d.bounds;
    let km2 = (x1 - x0) * (y1 - y0) / 1e6;
    assert!((1.0..=2.0).contains(&km2), "area {km2} km²");
}
