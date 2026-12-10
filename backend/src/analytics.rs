use std::collections::{BTreeMap, HashMap};

use axum::{
    extract::{Path, Query, State},
    Json,
};
use serde::Deserialize;
use serde_json::{json, Value};
use sqlx::{Sqlite, Transaction};

use crate::{
    cameras, decode, field, ingest, parse_time, timestamp, ApiError, ApiResult, App, Settings,
};

#[derive(Deserialize)]
pub(crate) struct StatsQuery {
    interval_start: String,
    interval_end: String,
    zone_id: Option<String>,
}

#[derive(Deserialize)]
pub(crate) struct AnalyticsQuery {
    pub(crate) interval_start: Option<String>,
    pub(crate) interval_end: Option<String>,
}

#[derive(Clone, Copy)]
struct Window {
    start: i64,
    end: i64,
}

impl Window {
    fn parse(start: &str, end: &str) -> ApiResult<Self> {
        let start = parse_time(start)?;
        let end = parse_time(end)?;
        if !(1..=86_400_000).contains(&(end - start)) {
            return Err(ApiError::bad(
                "Interval must be positive and at most 24 hours",
            ));
        }
        Ok(Self { start, end })
    }

    fn duration(self) -> f64 {
        (self.end - self.start) as f64 / 1000.0
    }

    fn contains(self, ms: i64) -> bool {
        self.start <= ms && ms < self.end
    }
}

struct Sample {
    coverage: Option<f64>,
    people: Option<i64>,
    quality: String,
    session: String,
    at: i64,
    interval: Window,
}

fn merge_windows(mut windows: Vec<Window>) -> Vec<Window> {
    windows.sort_unstable_by_key(|window| window.start);
    let mut merged: Vec<Window> = Vec::new();
    for window in windows {
        if let Some(last) = merged.last_mut().filter(|last| window.start <= last.end) {
            last.end = last.end.max(window.end);
        } else {
            merged.push(window);
        }
    }
    merged
}

async fn require_zone(tx: &mut Transaction<'_, Sqlite>, camera: &str, zone: &str) -> ApiResult<()> {
    let exists: bool =
        sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM zones WHERE camera_id = ? AND id = ?)")
            .bind(camera)
            .bind(zone)
            .fetch_one(&mut **tx)
            .await?;
    if !exists {
        return Err(ApiError::missing("Zone not found"));
    }
    Ok(())
}

async fn samples(
    tx: &mut Transaction<'_, Sqlite>,
    camera: &str,
    zone: Option<&str>,
    window: Window,
) -> ApiResult<Vec<Sample>> {
    let rows: Vec<(i64, i64, String)> = sqlx::query_as(
        "SELECT timestamp_ms, observed_from_ms, payload FROM occupancy
         WHERE camera_id = ? AND (? IS NULL OR zone_id = ?) AND timestamp_ms >= ? AND timestamp_ms < ?
         AND observed_from_ms < ? ORDER BY timestamp_ms, received_ms, session_id",
    ).bind(camera).bind(zone).bind(zone).bind(window.start).bind(window.end + 300_000)
        .bind(window.end).fetch_all(&mut **tx).await?;
    rows.into_iter()
        .map(|(at, from, payload)| {
            let value = decode(&payload)?;
            Ok(Sample {
                coverage: value["coverage"].as_f64(),
                people: value["people_count"].as_i64(),
                quality: field(&value, "data_quality").to_owned(),
                session: field(&value, "session_id").to_owned(),
                at,
                interval: Window {
                    start: window.start.max(from),
                    end: window.end.min(at),
                },
            })
        })
        .collect()
}

async fn events(
    tx: &mut Transaction<'_, Sqlite>,
    camera: &str,
    zone: Option<&str>,
    window: Window,
) -> ApiResult<Vec<(i64, Value)>> {
    let rows: Vec<(i64, String)> = sqlx::query_as(
        "SELECT timestamp_ms, payload FROM events
         WHERE camera_id = ? AND (? IS NULL OR zone_id = ?) AND timestamp_ms >= ? AND timestamp_ms < ?",
    ).bind(camera).bind(zone).bind(zone).bind(window.start).bind(window.end)
        .fetch_all(&mut **tx).await?;
    rows.into_iter()
        .map(|(ms, data)| Ok((ms, decode(&data)?)))
        .collect()
}

fn observed(samples: &[Sample]) -> f64 {
    merge_windows(
        samples
            .iter()
            .filter(|sample| sample.people.is_some() && sample.interval.duration() > 0.0)
            .map(|sample| sample.interval)
            .collect(),
    )
    .iter()
    .map(|window| window.duration())
    .sum()
}

fn data_quality(duration: f64, window: Window, samples: &[Sample]) -> &'static str {
    if duration == 0.0 {
        "unavailable"
    } else if duration + 0.0005 < window.duration()
        || samples.iter().any(|sample| sample.quality != "valid")
    {
        "degraded"
    } else {
        "valid"
    }
}

fn average(values: impl Iterator<Item = f64>) -> Option<f64> {
    let (sum, count) = values.fold((0.0, 0), |(sum, count), value| (sum + value, count + 1));
    (count > 0).then(|| sum / f64::from(count))
}

pub(crate) async fn stats(
    State(app): State<App>,
    Path(camera): Path<String>,
    Query(query): Query<StatsQuery>,
) -> ApiResult<Json<Vec<Value>>> {
    let window = Window::parse(&query.interval_start, &query.interval_end)?;
    cameras::require_camera(&app, &camera).await?;
    let mut tx = app.db.begin().await?;
    let zone = query.zone_id.as_deref();
    if let Some(zone) = zone {
        require_zone(&mut tx, &camera, zone).await?;
    }
    let samples = samples(&mut tx, &camera, zone, window).await?;
    let duration = observed(&samples);
    let mut counts = BTreeMap::<String, u64>::new();
    for (_, event) in events(&mut tx, &camera, zone, window).await? {
        if event["data_quality"] != "unavailable" {
            *counts
                .entry(field(&event, "object_class").to_owned())
                .or_default() += 1;
        }
    }
    let coverage = average(
        samples
            .iter()
            .filter(|s| s.people.is_some())
            .filter_map(|s| s.coverage),
    );
    Ok(Json(vec![json!({
        "camera_id":camera, "zone_id":zone, "interval_start":timestamp(window.start),
        "interval_end":timestamp(window.end), "counts":counts, "observed_duration_sec":duration,
        "unavailable_duration_sec":(window.duration()-duration).max(0.0),
        "coverage":coverage, "data_quality":data_quality(duration, window, &samples)
    })]))
}

async fn geometry_as_of(
    tx: &mut Transaction<'_, Sqlite>,
    camera: &str,
    zone: &str,
    end: i64,
) -> ApiResult<Value> {
    let row: Option<(String, i64)> = sqlx::query_as(
        "SELECT payload, received_ms FROM geometry WHERE camera_id = ? AND zone_id = ? AND timestamp_ms < ?
         ORDER BY timestamp_ms DESC, version DESC LIMIT 1",
    ).bind(camera).bind(zone).bind(end).fetch_optional(&mut **tx).await?;
    ingest::received(row)
}

pub(crate) async fn latest_geometry(
    State(app): State<App>,
    Path((camera, zone)): Path<(String, String)>,
) -> ApiResult<Json<Value>> {
    let mut tx = app.db.begin().await?;
    require_zone(&mut tx, &camera, &zone).await?;
    Ok(Json(
        geometry_as_of(&mut tx, &camera, &zone, app.clock() + 1).await?,
    ))
}

fn finite(value: f64) -> Option<f64> {
    value.is_finite().then_some(value)
}

pub(crate) fn score(settings: Settings, density: Option<f64>, specific: Option<f64>) -> Option<u8> {
    let density = if settings.density_weight == 0.0 {
        0.0
    } else {
        density? / settings.density_reference
    };
    let flow = if settings.flow_weight == 0.0 {
        0.0
    } else {
        specific? / settings.flow_reference
    };
    let ratio = settings.density_weight * density + settings.flow_weight * flow;
    Some(1 + (9.0 * ratio.clamp(0.0, 1.0)).round() as u8)
}

pub(crate) async fn zone_analytics(
    State(app): State<App>,
    Path((camera, zone)): Path<(String, String)>,
    Query(query): Query<AnalyticsQuery>,
) -> ApiResult<Json<Value>> {
    let clock = app.clock();
    let (window, current) = match (&query.interval_start, &query.interval_end) {
        (Some(start), Some(end)) => (Window::parse(start, end)?, false),
        (None, None) => (
            Window {
                start: clock - app.settings.current_window_secs as i64 * 1000,
                end: clock + 1,
            },
            true,
        ),
        _ => {
            return Err(ApiError::bad(
                "Provide both interval_start and interval_end",
            ))
        }
    };
    let available = !current || cameras::available(&app, &camera).await?;
    let mut tx = app.db.begin().await?;
    require_zone(&mut tx, &camera, &zone).await?;
    let geometry = geometry_as_of(&mut tx, &camera, &zone, window.end).await?;
    let samples = if available {
        samples(&mut tx, &camera, Some(&zone), window).await?
    } else {
        Vec::new()
    };
    let duration = observed(&samples);

    let latest = samples
        .iter()
        .rev()
        .find(|sample| window.contains(sample.at));
    let people = latest.and_then(|sample| sample.people);
    let usable_geometry = geometry["data_quality"] != "unavailable";
    let area = geometry["area_m2"].as_f64().filter(|_| usable_geometry);
    let width = geometry["width_m"].as_f64().filter(|_| usable_geometry);
    let density = people
        .zip(area)
        .and_then(|(count, area)| finite(count as f64 / area));
    let densities = || {
        samples
            .iter()
            .filter(|s| s.interval.duration() > 0.0)
            .filter_map(|sample| {
                sample
                    .people
                    .zip(area)
                    .and_then(|(count, area)| finite(count as f64 / area))
            })
    };
    let mean_density = average(densities()).filter(|value| value.is_finite());
    let max_density = densities().reduce(f64::max);
    let lines = geometry["counting_zone_ids"]
        .as_array()
        .filter(|lines| !lines.is_empty());
    let mut crossings = None;
    let mut flow = None;
    if available {
        if let Some(lines) = lines {
            let mut by_session = HashMap::<&str, Vec<Window>>::new();
            for sample in samples
                .iter()
                .filter(|s| s.people.is_some() && s.interval.duration() > 0.0)
            {
                by_session
                    .entry(&sample.session)
                    .or_default()
                    .push(sample.interval);
            }
            for windows in by_session.values_mut() {
                *windows = merge_windows(std::mem::take(windows));
            }
            let mut total = 0;
            let mut observed = 0;
            for (ms, event) in events(&mut tx, &camera, None, window).await? {
                if event["type"] == "line_crossing"
                    && event["object_class"] == "person"
                    && event["data_quality"] != "unavailable"
                    && lines.contains(&event["zone_id"])
                {
                    total += 1;
                    if by_session
                        .get(field(&event, "session_id"))
                        .is_some_and(|windows| {
                            windows
                                .get(windows.partition_point(|window| window.end <= ms))
                                .is_some_and(|window| window.contains(ms))
                        })
                    {
                        observed += 1;
                    }
                }
            }
            if duration > 0.0 || total > 0 {
                crossings = Some(total);
            }
            if duration > 0.0 {
                flow = Some(f64::from(observed) * 60.0 / duration);
            }
        }
    }
    let specific = flow
        .zip(width)
        .and_then(|(flow, width)| finite(flow / width));
    let score = if duration > 0.0 && (!current || people.is_some()) {
        score(
            app.settings,
            if current { density } else { mean_density },
            specific,
        )
    } else {
        None
    };
    Ok(Json(json!({
        "camera_id":camera, "zone_id":zone, "interval_start":timestamp(window.start),
        "interval_end":timestamp(window.end), "people_count":people,
        "occupancy_updated_at":latest.map(|s| timestamp(s.at)),
        "crossings":crossings, "observed_duration_sec":duration,
        "flow_per_min":flow, "density_per_m2":density, "mean_density_per_m2":mean_density,
        "max_density_per_m2":max_density, "flow_per_min_per_m":specific, "occupancy_score":score,
        "geometry_version":geometry["version"], "data_quality":data_quality(duration, window, &samples)
    })))
}
