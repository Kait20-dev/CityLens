//! CLI библиотеки покрытия: сводка, экспорт, бенчмарки, растровое сравнение,
//! оптимизация и локальный демонстрационный стенд.
//!
//! Все команды работают с синтетическим районом `synthetic::demo_district`.

mod alloc;
mod bench;
mod demo;
mod serve;

use std::path::{Path, PathBuf};
use std::process::ExitCode;

use citylens_coverage::analysis::evaluate;
use citylens_coverage::engine::CoverageEngine;
use citylens_coverage::model::ModelParams;
use citylens_coverage::synthetic::{demo_district, DEMO_SEED};

#[global_allocator]
static GLOBAL: alloc::Counting = alloc::Counting;

const USAGE: &str = "usage: citylens-coverage <command>
  summary [--zones]              сводка по синтетическому району
  export [DIR]                   документы стенда (по умолчанию demo/data)
  bench [--quick] [--out FILE]   CPU-бенчмарки 10/50/100/1000 камер
  raster                         сравнение с растром 0.5/1/2/5 м
  optimize                       жадное размещение кандидатов
  serve [--port N] [--demo DIR]  локальный стенд http://127.0.0.1:N/";

fn arg_value<'a>(args: &'a [String], name: &str) -> Option<&'a str> {
    args.iter()
        .position(|a| a == name)
        .and_then(|i| args.get(i + 1))
        .map(String::as_str)
}

fn default_demo_dir() -> PathBuf {
    let local = PathBuf::from("demo");
    if local.join("index.html").is_file() {
        return local;
    }
    Path::new(env!("CARGO_MANIFEST_DIR")).join("demo")
}

fn summary(show_zones: bool) -> Result<(), String> {
    let district = demo_district(DEMO_SEED);
    println!(
        "district: {} | blocks {} | obstacles {} | zones {} | cameras {}",
        district.name,
        district.blocks.len(),
        district.obstacles.len(),
        district.zones.len(),
        district.cameras.len()
    );
    let engine =
        CoverageEngine::new(district, ModelParams::default()).map_err(|e| e.to_string())?;
    let state = engine.initial_state();
    let a = evaluate(&engine, &state, None).map_err(|e| e.to_string())?;
    let t = &a.totals;
    println!(
        "S = {:.0} m² | C_min {:.1}% | C_max {:.1}% | blind {:.0} | unknown {:.0} | residual {:.4}",
        t.study_area_m2,
        t.k_min_pct,
        t.k_max_pct,
        t.blind_m2,
        t.unknown_m2,
        t.partition_residual_m2
    );
    println!(
        "single {:.0} | double {:.0} | triple+ {:.0} | degraded {:.0} | static blind {:.0} | dynamic blind {:.0}",
        t.single_m2, t.double_m2, t.triple_plus_m2, t.degraded_only_m2, t.static_blind_m2, t.dynamic_blind_m2
    );
    println!("timing: {:?}", a.timing);
    for b in &a.blocks {
        println!(
            "{} {:<28} {:<24} S={:>7.0} Kmin={:>5.1}% Kmax={:>5.1}% red={:>6.0} cams={} dom={:?} {:.0}% sole={:?}",
            b.id,
            b.name,
            b.profile,
            b.areas.area_m2,
            b.k_min_pct,
            b.k_max_pct,
            b.areas.redundant_m2,
            b.cameras_observing.len(),
            b.dominant_camera,
            b.dominant_share_pct,
            b.sole_source_cameras
        );
    }
    for c in &a.cameras {
        println!(
            "{} {:?} {:?} fov={:>6.0} occl={:>6.0} nom={:>6.0} act={:>6.0} uniq={:>6.0} [{:.0}..{:.0}] wloss={:>6.0} sole={:?}",
            c.id,
            c.status,
            c.envelope,
            c.fov_m2.unwrap_or(0.0),
            c.occluded_m2.unwrap_or(0.0),
            c.nominal_m2,
            c.actual_m2,
            c.unique_m2,
            c.unique_min_m2,
            c.unique_max_m2,
            c.weighted_loss,
            c.sole_source_zones
        );
    }
    if show_zones {
        for z in &a.zones {
            println!(
                "{:<16} {:<4} {:<13} S={:>6.0} Kmin={:>5.1}% Kmax={:>5.1}% obs={:?}",
                z.id,
                z.block_id.as_deref().unwrap_or("-"),
                format!("{:?}", z.kind),
                z.areas.area_m2,
                z.k_min_pct,
                z.k_max_pct,
                z.observers
            );
        }
    }
    Ok(())
}

fn profile_tiles(n: usize) -> Result<(), String> {
    use citylens_coverage::engine::cameras_by_tile;
    use citylens_coverage::tiles::compute_tile;
    let district = citylens_coverage::synthetic::bench_district(DEMO_SEED, n);
    let engine =
        CoverageEngine::new(district, ModelParams::default()).map_err(|e| e.to_string())?;
    let state = engine.initial_state();
    let actuals = engine.actuals(&state).map_err(|e| e.to_string())?;
    let by_tile = cameras_by_tile(&engine, &actuals);
    let mut rows = Vec::new();
    for (ti, cams) in by_tile.iter().enumerate() {
        let t = std::time::Instant::now();
        let _ = compute_tile(&engine, ti, cams, &actuals);
        rows.push((t.elapsed().as_secs_f64() * 1e3, ti, cams.clone()));
    }
    rows.sort_by(|a, b| b.0.total_cmp(&a.0));
    let total: f64 = rows.iter().map(|r| r.0).sum();
    println!(
        "{n} cameras, {} tiles, sum of tile times {total:.1} ms; slowest:",
        rows.len()
    );
    for (ms, ti, cams) in rows.iter().take(5) {
        let ids: Vec<&str> = cams
            .iter()
            .map(|&c| actuals[c].camera_id.as_str())
            .collect();
        let verts: Vec<usize> = cams
            .iter()
            .map(|&c| citylens_coverage::geom::vertex_count(&actuals[c].usable))
            .collect();
        println!(
            "tile {ti} {:?}: {ms:.1} ms cams {ids:?} verts {verts:?}",
            engine.tiles()[*ti].rect
        );
    }
    Ok(())
}

fn export(dir: &Path) -> Result<(), String> {
    let demo = demo::Demo::new()?;
    let mut total = 0usize;
    for rel in demo.document_paths() {
        let doc = demo
            .document(&rel)?
            .ok_or_else(|| format!("missing document {rel}"))?;
        let path = dir.join(&rel);
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent).map_err(|e| format!("{}: {e}", parent.display()))?;
        }
        let text = serde_json::to_string(&doc).map_err(|e| e.to_string())?;
        std::fs::write(&path, &text).map_err(|e| format!("{}: {e}", path.display()))?;
        total += text.len();
        println!("{:>10} B  {}", text.len(), rel);
    }
    println!(
        "total {:.1} MB in {}",
        total as f64 / 1_048_576.0,
        dir.display()
    );
    Ok(())
}

fn print_json(rel: &str) -> Result<(), String> {
    let demo = demo::Demo::new()?;
    let doc = demo.document(rel)?.ok_or("missing document")?;
    let mut v = doc;
    if let Some(m) = v.as_object_mut() {
        m.remove("metadata");
        m.remove("candidates");
    }
    println!(
        "{}",
        serde_json::to_string_pretty(&v).map_err(|e| e.to_string())?
    );
    Ok(())
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let result = match args.first().map(String::as_str) {
        Some("summary") => summary(args.iter().any(|a| a == "--zones")),
        Some("export") => {
            let dir = args
                .get(1)
                .filter(|a| !a.starts_with("--"))
                .map(PathBuf::from)
                .unwrap_or_else(|| default_demo_dir().join("data"));
            export(&dir)
        }
        Some("bench") => bench::bench(
            args.iter().any(|a| a == "--quick"),
            arg_value(&args, "--out"),
        ),
        Some("profile-tiles") => profile_tiles(
            arg_value(&args, "--n")
                .and_then(|v| v.parse().ok())
                .unwrap_or(50),
        ),
        Some("raster") => print_json("raster.json"),
        Some("optimize") => print_json("optimization.json"),
        Some("serve") => {
            let port = match arg_value(&args, "--port").map(str::parse::<u16>) {
                None => 8765,
                Some(Ok(p)) => p,
                Some(Err(e)) => {
                    eprintln!("bad --port: {e}");
                    return ExitCode::from(2);
                }
            };
            let dir = arg_value(&args, "--demo")
                .map(PathBuf::from)
                .unwrap_or_else(default_demo_dir);
            serve::serve(port, &dir)
        }
        _ => {
            eprintln!("{USAGE}");
            return ExitCode::from(2);
        }
    };
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("error: {e}");
            ExitCode::FAILURE
        }
    }
}
