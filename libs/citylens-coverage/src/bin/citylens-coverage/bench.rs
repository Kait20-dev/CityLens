//! CPU-бенчмарки: 10 / 50 / 100 / 1000 камер.
//!
//! Измеряется фактическое время на этой машине (медиана повторов) и объём
//! памяти по счётчику аллокатора. Ничего не экстраполируется.

use std::time::Instant;

use serde::Serialize;
use serde_json::json;

use citylens_coverage::analysis::evaluate;
use citylens_coverage::engine::CoverageEngine;
use citylens_coverage::export::{camera_layers_geojson, layers_geojson, ExportOptions};
use citylens_coverage::model::ModelParams;
use citylens_coverage::synthetic::{bench_district, DEMO_SEED};

use crate::alloc;

#[derive(Debug, Serialize)]
pub struct BenchRow {
    pub cameras: usize,
    pub repeats: usize,
    pub prepare_ms: f64,
    pub full_cold_ms: f64,
    pub full_warm_ms: f64,
    pub single_update_ms: f64,
    pub single_update_tiles: usize,
    pub single_offline_ms: f64,
    pub mass_outage_ms: f64,
    pub mass_outage_cameras: usize,
    pub mass_outage_tiles: usize,
    pub export_ms: f64,
    pub export_bytes: usize,
    pub tiles_total: usize,
    pub peak_alloc_full_cold_mb: f64,
    pub retained_analysis_mb: f64,
    pub k_min_pct: f64,
}

fn median(mut v: Vec<f64>) -> f64 {
    v.sort_by(f64::total_cmp);
    v[v.len() / 2]
}

fn ms(t: Instant) -> f64 {
    t.elapsed().as_secs_f64() * 1e3
}

fn mb(bytes: usize) -> f64 {
    bytes as f64 / (1024.0 * 1024.0)
}

fn run_one(n: usize, repeats: usize) -> Result<BenchRow, String> {
    let e = |x: citylens_coverage::CoverageError| x.to_string();
    let district = bench_district(DEMO_SEED, n);
    let actual_n = district.cameras.len();
    let t = Instant::now();
    let engine = CoverageEngine::new(district.clone(), ModelParams::default()).map_err(e)?;
    let prepare_ms = ms(t);

    let (mut cold, mut warm, mut upd, mut off, mut mass, mut exp) =
        (vec![], vec![], vec![], vec![], vec![], vec![]);
    let (mut peak_mb, mut retained_mb, mut k_min, mut tiles_total) = (0.0, 0.0, 0.0, 0);
    let (mut upd_tiles, mut mass_tiles, mut mass_n, mut export_bytes) = (0, 0, 0, 0);
    for _ in 0..repeats {
        // Холодный расчёт: новое ядро, пустой кеш геометрии камер.
        let engine_cold =
            CoverageEngine::new(district.clone(), ModelParams::default()).map_err(e)?;
        let state = engine_cold.initial_state();
        let before = alloc::current();
        alloc::reset_peak();
        let t = Instant::now();
        let base = evaluate(&engine_cold, &state, None).map_err(e)?;
        cold.push(ms(t));
        peak_mb = mb(alloc::peak().saturating_sub(before));
        retained_mb = mb(alloc::current().saturating_sub(before));
        k_min = base.totals.k_min_pct;
        tiles_total = base.timing.tiles_total;

        // Тёплый: геометрия камер в кеше, все плитки пересчитываются.
        let state = engine.initial_state();
        let _ = evaluate(&engine, &state, None).map_err(e)?;
        let t = Instant::now();
        let base = evaluate(&engine, &state, None).map_err(e)?;
        warm.push(ms(t));

        // Изменение азимута одной камеры (новая версия геометрии).
        let mut s1 = state.clone();
        if let Some(c) = s1.cameras.iter_mut().find(|c| c.azimuth_deg.is_some()) {
            c.azimuth_deg = c.azimuth_deg.map(|a| (a + 10.0).rem_euclid(360.0));
            c.geometry_version += 1;
        }
        let t = Instant::now();
        let a1 = evaluate(&engine, &s1, Some(&base)).map_err(e)?;
        upd.push(ms(t));
        upd_tiles = a1.timing.tiles_recomputed;

        // Отключение одной камеры.
        let first = state.cameras[0].id.clone();
        let s2 = state.with_offline(&[first.as_str()]);
        let t = Instant::now();
        let _ = evaluate(&engine, &s2, Some(&base)).map_err(e)?;
        off.push(ms(t));

        // Массовый отказ: каждая третья камера.
        let ids: Vec<String> = state
            .cameras
            .iter()
            .step_by(3)
            .map(|c| c.id.clone())
            .collect();
        let refs: Vec<&str> = ids.iter().map(String::as_str).collect();
        let s3 = state.with_offline(&refs);
        let t = Instant::now();
        let a3 = evaluate(&engine, &s3, Some(&base)).map_err(e)?;
        mass.push(ms(t));
        mass_tiles = a3.timing.tiles_recomputed;
        mass_n = ids.len();

        // Экспорт слоёв района и слоёв камер в GeoJSON (с сериализацией в строку).
        let opts = ExportOptions::default();
        let t = Instant::now();
        let l = layers_geojson(&engine, &base, &opts);
        let c = camera_layers_geojson(&engine, &base, &opts);
        let text = serde_json::to_string(&json!([l, c])).map_err(|x| x.to_string())?;
        exp.push(ms(t));
        export_bytes = text.len();
    }
    Ok(BenchRow {
        cameras: actual_n,
        repeats,
        prepare_ms,
        full_cold_ms: median(cold),
        full_warm_ms: median(warm),
        single_update_ms: median(upd),
        single_update_tiles: upd_tiles,
        single_offline_ms: median(off),
        mass_outage_ms: median(mass),
        mass_outage_cameras: mass_n,
        mass_outage_tiles: mass_tiles,
        export_ms: median(exp),
        export_bytes,
        tiles_total,
        peak_alloc_full_cold_mb: peak_mb,
        retained_analysis_mb: retained_mb,
        k_min_pct: k_min,
    })
}

pub fn bench(quick: bool, out: Option<&str>) -> Result<(), String> {
    let sizes: &[usize] = if quick {
        &[10, 50, 100]
    } else {
        &[10, 50, 100, 1000]
    };
    let threads = std::thread::available_parallelism()
        .map(|n| n.get())
        .unwrap_or(1);
    let cpu = std::env::var("PROCESSOR_IDENTIFIER").unwrap_or_else(|_| "unknown".into());
    println!(
        "machine: {cpu}; logical threads: {threads}; os: {}",
        std::env::consts::OS
    );
    println!(
        "{:>6} {:>4} {:>9} {:>9} {:>9} {:>11} {:>10} {:>10} {:>9} {:>9} {:>9} {:>8}",
        "cams",
        "rep",
        "prep_ms",
        "cold_ms",
        "warm_ms",
        "upd1_ms/t",
        "off1_ms",
        "mass_ms/t",
        "exp_ms",
        "exp_MB",
        "peak_MB",
        "Kmin%"
    );
    let mut rows = Vec::new();
    for &n in sizes {
        let repeats = if n >= 1000 { 1 } else { 3 };
        let r = run_one(n, repeats)?;
        println!(
            "{:>6} {:>4} {:>9.1} {:>9.1} {:>9.1} {:>7.1}/{:<3} {:>10.1} {:>6.1}/{:<3} {:>9.1} {:>9.2} {:>9.1} {:>8.1}",
            r.cameras,
            r.repeats,
            r.prepare_ms,
            r.full_cold_ms,
            r.full_warm_ms,
            r.single_update_ms,
            r.single_update_tiles,
            r.single_offline_ms,
            r.mass_outage_ms,
            r.mass_outage_tiles,
            r.export_ms,
            mb(r.export_bytes),
            r.peak_alloc_full_cold_mb,
            r.k_min_pct
        );
        rows.push(r);
    }
    if let Some(path) = out {
        let doc = json!({
            "machine": {"cpu": cpu, "logical_threads": threads, "os": std::env::consts::OS},
            "profile": if cfg!(debug_assertions) { "debug" } else { "release" },
            "district": "synthetic demo layout, bench cameras on street poles",
            "rows": rows,
        });
        let text = serde_json::to_string_pretty(&doc).map_err(|x| x.to_string())?;
        std::fs::write(path, text).map_err(|x| format!("{path}: {x}"))?;
        println!("written {path}");
    }
    Ok(())
}
