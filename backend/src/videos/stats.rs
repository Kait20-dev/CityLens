//! Statistics of a processed video, computed from the worker's per-second samples.
//!
//! People are always counted per frame inside a zone (mean and max per sample), never as
//! the number of issued track IDs. Metric values need a valid calibration of the zone;
//! without it they and the dependent occupancy score stay `null` (N/A).

use std::collections::{BTreeMap, HashMap, HashSet};

use serde::Deserialize;
use serde_json::{json, Value};

use crate::{analytics, Settings};

const MAX_SAMPLES: usize = 86_400;
const MAX_ZONES: usize = 16;
const MAX_LINES: usize = 32;
const MAX_CROSSINGS: usize = 1_000_000;
const ROLLING_WINDOW_SEC: f64 = 60.0;

#[derive(Deserialize)]
pub(crate) struct Analysis {
    pub duration_sec: f64,
    #[serde(default)]
    pub frame_width: Option<u32>,
    #[serde(default)]
    pub frame_height: Option<u32>,
    pub zones: Vec<ZoneIn>,
    #[serde(default)]
    pub lines: Vec<LineIn>,
    pub samples: Vec<SampleIn>,
    #[serde(default)]
    pub crossings: Vec<CrossingIn>,
}

#[derive(Deserialize)]
pub(crate) struct ZoneIn {
    pub id: String,
    #[serde(default)]
    pub name: Option<String>,
    #[serde(default)]
    pub area_m2: Option<f64>,
    #[serde(default)]
    pub length_m: Option<f64>,
    #[serde(default)]
    pub width_m: Option<f64>,
    #[serde(default)]
    pub geometry_quality: Option<String>,
}

#[derive(Deserialize)]
pub(crate) struct LineIn {
    pub id: String,
    #[serde(default)]
    pub zone_id: Option<String>,
}

#[derive(Deserialize)]
pub(crate) struct SampleIn {
    pub t: f64,
    pub dt: f64,
    pub observed: bool,
    #[serde(default)]
    pub visibility: Option<String>,
    #[serde(default)]
    pub zones: HashMap<String, ZoneSample>,
}

#[derive(Deserialize, Clone, Copy)]
pub(crate) struct ZoneSample {
    pub mean: f64,
    pub max: u32,
}

#[derive(Deserialize)]
pub(crate) struct CrossingIn {
    pub t: f64,
    pub line: String,
    pub direction: String,
    #[serde(default = "person")]
    pub class: String,
}

fn person() -> String {
    "person".into()
}

fn positive(value: Option<f64>) -> Option<f64> {
    value.filter(|v| v.is_finite() && *v > 0.0)
}

fn finite(value: f64) -> Option<f64> {
    value.is_finite().then_some(value)
}

fn round(value: Option<f64>, digits: i32) -> Value {
    let scale = 10f64.powi(digits);
    value.map_or(Value::Null, |v| json!((v * scale).round() / scale))
}

fn valid_id(id: &str) -> bool {
    !id.is_empty()
        && id.len() <= 64
        && id
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_'))
}

fn validate_sample(sample: &SampleIn, zones: &HashSet<&str>, horizon: f64) -> bool {
    sample.t.is_finite()
        && (0.0..=horizon).contains(&sample.t)
        && sample.dt.is_finite()
        && sample.dt > 0.0
        && sample.dt <= 10.0
        && sample.zones.keys().all(|z| zones.contains(z.as_str()))
        && sample
            .zones
            .values()
            .all(|z| z.mean.is_finite() && z.mean >= 0.0 && z.mean <= f64::from(z.max) + 1e-9)
}

/// Checks bounds and references of a worker analysis before anything is stored.
pub(crate) fn validate(analysis: &Analysis) -> Result<(), &'static str> {
    if !analysis.duration_sec.is_finite() || !(0.0..=86_400.0).contains(&analysis.duration_sec) {
        return Err("Invalid analysis duration");
    }
    if analysis.zones.is_empty() || analysis.zones.len() > MAX_ZONES {
        return Err("Analysis needs 1 to 16 zones");
    }
    if analysis.lines.len() > MAX_LINES
        || analysis.samples.len() > MAX_SAMPLES
        || analysis.crossings.len() > MAX_CROSSINGS
    {
        return Err("Analysis limits exceeded");
    }
    let zones: HashSet<&str> = analysis.zones.iter().map(|z| z.id.as_str()).collect();
    let lines: HashSet<&str> = analysis.lines.iter().map(|l| l.id.as_str()).collect();
    if zones.len() != analysis.zones.len() || lines.len() != analysis.lines.len() {
        return Err("Duplicate zone or line identifier");
    }
    if !zones.iter().chain(lines.iter()).all(|id| valid_id(id)) {
        return Err("Invalid zone or line identifier");
    }
    if analysis
        .lines
        .iter()
        .any(|l| l.zone_id.as_deref().is_some_and(|z| !zones.contains(z)))
    {
        return Err("Line references an unknown zone");
    }
    let horizon = analysis.duration_sec + 2.0;
    if !analysis
        .samples
        .iter()
        .all(|s| validate_sample(s, &zones, horizon))
    {
        return Err("Invalid analysis sample");
    }
    if !analysis.crossings.iter().all(|c| {
        c.t.is_finite()
            && (0.0..=horizon).contains(&c.t)
            && lines.contains(c.line.as_str())
            && matches!(c.direction.as_str(), "forward" | "backward")
    }) {
        return Err("Invalid analysis crossing");
    }
    let metric = analysis
        .zones
        .iter()
        .flat_map(|z| [z.area_m2, z.length_m, z.width_m])
        .flatten();
    if metric.into_iter().any(|v| !v.is_finite() || v < 0.0) {
        return Err("Invalid zone geometry");
    }
    Ok(())
}

struct ZoneGeometry {
    area: Option<f64>,
    length: Option<f64>,
    width: Option<f64>,
}

fn geometry(zone: &ZoneIn) -> ZoneGeometry {
    let valid = zone.geometry_quality.as_deref() == Some("valid");
    let pick = |v: Option<f64>| if valid { positive(v) } else { None };
    ZoneGeometry {
        area: pick(zone.area_m2),
        length: pick(zone.length_m),
        width: pick(zone.width_m),
    }
}

fn has_lines(analysis: &Analysis, zone: &str) -> bool {
    analysis
        .lines
        .iter()
        .any(|l| l.zone_id.as_deref() == Some(zone))
}

fn person_crossings<'a>(analysis: &'a Analysis, zone: &str) -> Vec<&'a CrossingIn> {
    let lines: HashSet<&str> = analysis
        .lines
        .iter()
        .filter(|l| l.zone_id.as_deref() == Some(zone))
        .map(|l| l.id.as_str())
        .collect();
    analysis
        .crossings
        .iter()
        .filter(|c| c.class == "person" && lines.contains(c.line.as_str()))
        .collect()
}

fn zone_summary(settings: Settings, analysis: &Analysis, zone: &ZoneIn) -> Value {
    let geo = geometry(zone);
    let observed: Vec<(&SampleIn, ZoneSample)> = analysis
        .samples
        .iter()
        .filter(|s| s.observed)
        .filter_map(|s| s.zones.get(&zone.id).map(|z| (s, *z)))
        .collect();
    let seconds: f64 = observed.iter().map(|(s, _)| s.dt).sum();
    let mean =
        (seconds > 0.0).then(|| observed.iter().map(|(s, z)| z.mean * s.dt).sum::<f64>() / seconds);
    let max = observed.iter().map(|(_, z)| z.max).max();
    let lines = has_lines(analysis, &zone.id);
    let crossings = person_crossings(analysis, &zone.id);
    let forward = crossings
        .iter()
        .filter(|c| c.direction == "forward")
        .count();
    let flow = (lines && seconds > 0.0).then(|| crossings.len() as f64 * 60.0 / seconds);
    let mean_density = mean.zip(geo.area).and_then(|(p, a)| finite(p / a));
    let max_density = max
        .zip(geo.area)
        .and_then(|(p, a)| finite(f64::from(p) / a));
    let specific = flow.zip(geo.width).and_then(|(f, w)| finite(f / w));
    let score = (seconds > 0.0)
        .then(|| analytics::score(settings, mean_density, specific))
        .flatten();
    json!({
        "zone_id": zone.id, "name": zone.name.clone().unwrap_or_else(|| zone.id.clone()),
        "observed_duration_sec": round(Some(seconds), 2),
        "people_mean": round(mean, 2), "people_max": max,
        "crossings": lines.then_some(crossings.len()),
        "crossings_forward": lines.then_some(forward),
        "crossings_backward": lines.then(|| crossings.len() - forward),
        "flow_per_min": round(flow, 2), "flow_per_min_per_m": round(specific, 3),
        "area_m2": round(geo.area, 2), "length_m": round(geo.length, 2),
        "width_m": round(geo.width, 2),
        "density_mean_per_m2": round(mean_density, 3),
        "density_max_per_m2": round(max_density, 3),
        "occupancy_score": score,
        "geometry_quality": if geo.area.is_some() { "valid" } else { "unavailable" },
    })
}

fn visibility(analysis: &Analysis) -> Value {
    let mut seconds = BTreeMap::<&str, f64>::new();
    for sample in &analysis.samples {
        let label = sample
            .visibility
            .as_deref()
            .filter(|l| matches!(*l, "healthy" | "degraded" | "offline"))
            .unwrap_or("unknown");
        *seconds.entry(label).or_default() += sample.dt;
    }
    let known: f64 = ["healthy", "degraded", "offline"]
        .iter()
        .filter_map(|k| seconds.get(k))
        .sum();
    let share = (known > 0.0).then(|| seconds.get("healthy").copied().unwrap_or(0.0) / known);
    let label = match share {
        None => "unknown",
        Some(s) if s >= 0.8 => "good",
        Some(s) if s >= 0.5 => "fair",
        Some(_) => "poor",
    };
    json!({"healthy_share": round(share, 3), "label": label, "seconds": seconds})
}

fn line_totals(analysis: &Analysis) -> Vec<Value> {
    analysis
        .lines
        .iter()
        .map(|line| {
            let own = analysis
                .crossings
                .iter()
                .filter(|c| c.line == line.id && c.class == "person");
            let forward = own.clone().filter(|c| c.direction == "forward").count();
            let total = own.count();
            json!({"line_id": line.id, "zone_id": line.zone_id, "forward": forward,
                "backward": total - forward, "total": total})
        })
        .collect()
}

/// Summary and per-second series of a processed video.
pub(crate) fn compute(settings: Settings, analysis: &Analysis) -> (Value, Value) {
    let zones: Vec<Value> = analysis
        .zones
        .iter()
        .map(|z| zone_summary(settings, analysis, z))
        .collect();
    let lines = line_totals(analysis);
    let observed: f64 = analysis
        .samples
        .iter()
        .filter(|s| s.observed)
        .map(|s| s.dt)
        .sum();
    let primary = &zones[0];
    let crossings_total = (!lines.is_empty()).then(|| {
        lines
            .iter()
            .filter_map(|l| l["total"].as_u64())
            .sum::<u64>()
    });
    let areas: Vec<f64> = zones.iter().filter_map(|z| z["area_m2"].as_f64()).collect();
    let usable = (!areas.is_empty()).then(|| areas.iter().sum::<f64>());
    let summary = json!({
        "duration_sec": round(Some(analysis.duration_sec), 2),
        "observed_duration_sec": round(Some(observed), 2),
        "frame_width": analysis.frame_width, "frame_height": analysis.frame_height,
        "headline": {
            "zone_id": primary["zone_id"],
            "people_mean": primary["people_mean"], "people_max": primary["people_max"],
            "crossings": crossings_total,
            "density_mean_per_m2": primary["density_mean_per_m2"],
            "density_max_per_m2": primary["density_max_per_m2"],
            "occupancy_score": primary["occupancy_score"],
        },
        "usable_area_m2": round(usable, 2),
        "zones": zones, "lines": lines, "visibility": visibility(analysis),
        "score_formula": {
            "density_weight": settings.density_weight, "flow_weight": settings.flow_weight,
            "density_reference_per_m2": settings.density_reference,
            "flow_reference_per_min_per_m": settings.flow_reference,
        },
    });
    (summary, series(settings, analysis))
}

struct Rolling {
    flow: Option<f64>,
    score: Option<u8>,
}

fn rolling(
    settings: Settings,
    zone: &ZoneIn,
    window: &[&SampleIn],
    own: &[&CrossingIn],
    end: f64,
    lines: bool,
) -> Rolling {
    let geo = geometry(zone);
    let start = end - ROLLING_WINDOW_SEC;
    let inside: Vec<&&SampleIn> = window
        .iter()
        .filter(|s| s.observed && s.t >= start)
        .collect();
    let seconds: f64 = inside.iter().map(|s| s.dt).sum();
    if seconds <= 0.0 {
        return Rolling {
            flow: None,
            score: None,
        };
    }
    let count = own.iter().filter(|c| c.t > start && c.t <= end).count();
    let flow = lines.then(|| count as f64 * 60.0 / seconds);
    let people = inside
        .iter()
        .filter_map(|s| s.zones.get(&zone.id).map(|z| z.mean * s.dt))
        .sum::<f64>()
        / seconds;
    let density = geo.area.and_then(|a| finite(people / a));
    let specific = flow.zip(geo.width).and_then(|(f, w)| finite(f / w));
    Rolling {
        flow,
        score: analytics::score(settings, density, specific),
    }
}

/// Columnar per-sample series used to synchronise statistics with video playback.
fn series(settings: Settings, analysis: &Analysis) -> Value {
    let mut samples: Vec<&SampleIn> = analysis.samples.iter().collect();
    samples.sort_by(|a, b| a.t.total_cmp(&b.t));
    let mut crossings: Vec<&CrossingIn> = analysis
        .crossings
        .iter()
        .filter(|c| c.class == "person")
        .collect();
    crossings.sort_by(|a, b| a.t.total_cmp(&b.t));
    let times: Vec<Value> = samples.iter().map(|s| round(Some(s.t), 2)).collect();
    let cumulative: Vec<usize> = samples
        .iter()
        .map(|s| crossings.partition_point(|c| c.t <= s.t + s.dt))
        .collect();
    let mut zones = serde_json::Map::new();
    for zone in &analysis.zones {
        let geo = geometry(zone);
        let own = person_crossings(analysis, &zone.id);
        let lines = has_lines(analysis, &zone.id);
        let (mut people, mut peak, mut density, mut flow, mut score) =
            (vec![], vec![], vec![], vec![], vec![]);
        for (index, sample) in samples.iter().enumerate() {
            let value = sample.zones.get(&zone.id).filter(|_| sample.observed);
            people.push(round(value.map(|z| z.mean), 2));
            peak.push(value.map_or(Value::Null, |z| json!(z.max)));
            let d = value.zip(geo.area).and_then(|(z, a)| finite(z.mean / a));
            density.push(round(d, 3));
            let r = rolling(
                settings,
                zone,
                &samples[..=index],
                &own,
                sample.t + sample.dt,
                lines,
            );
            flow.push(round(r.flow, 2));
            score.push(r.score.map_or(Value::Null, |s| json!(s)));
        }
        zones.insert(
            zone.id.clone(),
            json!({"people": people, "people_max": peak, "density_per_m2": density,
                "flow_per_min_60s": flow, "occupancy_score_60s": score}),
        );
    }
    json!({"t": times, "crossings_cumulative": cumulative, "zones": zones,
        "rolling_window_sec": ROLLING_WINDOW_SEC})
}

#[cfg(test)]
mod tests {
    use super::*;

    fn analysis(calibrated: bool) -> Analysis {
        let quality = if calibrated { "valid" } else { "unavailable" };
        serde_json::from_value(json!({
            "duration_sec": 4.0,
            "zones": [{"id": "z1", "area_m2": 10.0, "length_m": 5.0, "width_m": 2.0,
                       "geometry_quality": quality}],
            "lines": [{"id": "l1", "zone_id": "z1"}],
            "samples": [
                {"t": 0.0, "dt": 1.0, "observed": true, "visibility": "healthy",
                 "zones": {"z1": {"mean": 2.0, "max": 3}}},
                {"t": 1.0, "dt": 1.0, "observed": true, "visibility": "healthy",
                 "zones": {"z1": {"mean": 4.0, "max": 5}}},
                {"t": 2.0, "dt": 1.0, "observed": false, "visibility": "offline", "zones": {}},
                {"t": 3.0, "dt": 1.0, "observed": true, "visibility": "degraded",
                 "zones": {"z1": {"mean": 0.0, "max": 0}}}
            ],
            "crossings": [
                {"t": 0.5, "line": "l1", "direction": "forward"},
                {"t": 1.5, "line": "l1", "direction": "backward"},
                {"t": 1.6, "line": "l1", "direction": "forward", "class": "car"}
            ]
        }))
        .unwrap()
    }

    #[test]
    fn computes_people_from_frame_counts_and_score_with_backend_formula() {
        let a = analysis(true);
        validate(&a).unwrap();
        let (summary, series) = compute(Settings::default(), &a);
        let zone = &summary["zones"][0];
        assert_eq!(zone["people_mean"], json!(2.0));
        assert_eq!(zone["people_max"], json!(5));
        assert_eq!(zone["crossings"], json!(2));
        assert_eq!(zone["crossings_forward"], json!(1));
        assert_eq!(zone["flow_per_min"], json!(40.0));
        assert_eq!(zone["density_mean_per_m2"], json!(0.2));
        assert_eq!(zone["density_max_per_m2"], json!(0.5));
        let expected = analytics::score(Settings::default(), Some(0.2), Some(20.0));
        assert_eq!(zone["occupancy_score"], json!(expected));
        assert_eq!(summary["observed_duration_sec"], json!(3.0));
        assert_eq!(summary["visibility"]["label"], json!("fair"));
        assert_eq!(series["crossings_cumulative"], json!([1, 2, 2, 2]));
        assert_eq!(series["zones"]["z1"]["people"][2], Value::Null);
    }

    #[test]
    fn keeps_metric_values_unavailable_without_calibration() {
        let (summary, _) = compute(Settings::default(), &analysis(false));
        let zone = &summary["zones"][0];
        assert_eq!(zone["area_m2"], Value::Null);
        assert_eq!(zone["density_mean_per_m2"], Value::Null);
        assert_eq!(zone["occupancy_score"], Value::Null);
        assert_eq!(zone["people_mean"], json!(2.0));
        assert_eq!(summary["usable_area_m2"], Value::Null);
    }

    #[test]
    fn rejects_unknown_references_and_bad_numbers() {
        let mut a = analysis(true);
        a.crossings[0].line = "missing".into();
        assert!(validate(&a).is_err());
        let mut b = analysis(true);
        b.samples[0].dt = f64::NAN;
        assert!(validate(&b).is_err());
    }
}
