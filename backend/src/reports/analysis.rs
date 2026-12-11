use std::collections::{BTreeMap, BTreeSet};

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sqlx::{Sqlite, Transaction};

use crate::{analytics::score, decode, parse_time, timestamp, ApiError, ApiResult, App};

const HOUR: i64 = 3_600_000;
const DAY: i64 = 24 * HOUR;
const ROW_LIMIT: usize = 200_000;
const MAX_CAMERAS: usize = 64;
const MIN_COVERAGE: f64 = 0.5;
type Tx<'a> = Transaction<'a, Sqlite>;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Selection {
    pub interval_start: String,
    pub interval_end: String,
    pub district_id: Option<String>,
    #[serde(default)]
    pub camera_ids: Vec<String>,
    pub zone_id: Option<String>,
}

#[derive(Clone, Copy)]
struct Window {
    start: i64,
    end: i64,
}

impl Window {
    fn seconds(self) -> f64 {
        (self.end - self.start) as f64 / 1000.0
    }

    fn intersect(self, other: Self) -> Option<Self> {
        let start = self.start.max(other.start);
        let end = self.end.min(other.end);
        (start < end).then_some(Self { start, end })
    }
}

struct Sample {
    window: Window,
    session: String,
    people: f64,
    valid: bool,
    visibility: Option<f64>,
}

#[derive(Clone)]
struct Event {
    time: i64,
    line: String,
    session: String,
    direction: String,
}

struct Zone {
    id: String,
    area: Option<f64>,
    width: Option<f64>,
    lines: BTreeSet<String>,
    samples: Vec<Sample>,
}

struct Camera {
    id: String,
    zones: Vec<Zone>,
    events: Vec<Event>,
    fps: Vec<(i64, f64)>,
}

struct Geometry {
    time: i64,
    area: Option<f64>,
    width: Option<f64>,
    lines: BTreeSet<String>,
}

#[derive(Default)]
struct RawZone {
    id: String,
    geometry: Vec<Geometry>,
    samples: Vec<Sample>,
}

struct RawCamera {
    id: String,
    zones: Vec<RawZone>,
    fallback_lines: BTreeSet<String>,
    events: Vec<Event>,
    fps: Vec<(i64, f64)>,
}

#[derive(Debug, Default, Clone)]
struct Totals {
    observed: f64,
    valid: f64,
    person_seconds: f64,
    peak: Option<f64>,
    peak_start: Option<i64>,
    area_seconds: f64,
    density_person_seconds: f64,
    peak_density: Option<f64>,
    elevated_density_seconds: f64,
    flow_seconds: f64,
    width_seconds: f64,
    metric_crossings: u64,
    forward: u64,
    backward: u64,
    visibility_seconds: f64,
    visibility_weighted: f64,
    expected: f64,
}

#[derive(Clone, Serialize)]
pub(super) struct Metrics {
    mean_occupancy_people: Option<f64>,
    peak_occupancy_people: Option<f64>,
    flow_per_min: Option<f64>,
    flow_per_min_per_m: Option<f64>,
    mean_density_per_m2: Option<f64>,
    peak_density_per_m2: Option<f64>,
    occupancy_score: Option<u8>,
    forward_crossings: Option<u64>,
    backward_crossings: Option<u64>,
    observed_zone_seconds: f64,
    expected_zone_seconds: f64,
    observation_fraction: f64,
    valid_observation_fraction: f64,
    visibility_coverage: Option<f64>,
    metric_area_zone_seconds: f64,
    elevated_density_zone_seconds: Option<f64>,
    data_quality: &'static str,
}

fn ratio(value: f64, duration: f64) -> Option<f64> {
    (duration > 0.0)
        .then(|| value / duration)
        .filter(|v| v.is_finite())
}

impl Totals {
    fn augment(&mut self, other: Self) {
        self.observed += other.observed;
        self.valid += other.valid;
        self.person_seconds += other.person_seconds;
        self.peak = max(self.peak, other.peak);
        self.area_seconds += other.area_seconds;
        self.density_person_seconds += other.density_person_seconds;
        self.peak_density = max(self.peak_density, other.peak_density);
        self.elevated_density_seconds += other.elevated_density_seconds;
        self.flow_seconds += other.flow_seconds;
        self.width_seconds += other.width_seconds;
        self.metric_crossings += other.metric_crossings;
        self.forward += other.forward;
        self.backward += other.backward;
        self.visibility_seconds += other.visibility_seconds;
        self.visibility_weighted += other.visibility_weighted;
        self.expected += other.expected;
    }

    fn metrics(self, app: &App) -> Metrics {
        let mean_density = ratio(self.density_person_seconds, self.area_seconds);
        let specific = ratio(self.metric_crossings as f64 * 60.0, self.width_seconds);
        let coverage = ratio(self.observed, self.expected).unwrap_or_default();
        Metrics {
            mean_occupancy_people: ratio(self.person_seconds, self.observed),
            peak_occupancy_people: self.peak,
            flow_per_min: ratio(
                (self.forward + self.backward) as f64 * 60.0,
                self.flow_seconds,
            ),
            flow_per_min_per_m: specific,
            mean_density_per_m2: mean_density,
            peak_density_per_m2: self.peak_density,
            occupancy_score: if self.observed > 0.0 {
                score(app.settings, mean_density, specific)
            } else {
                None
            },
            forward_crossings: (self.flow_seconds > 0.0).then_some(self.forward),
            backward_crossings: (self.flow_seconds > 0.0).then_some(self.backward),
            observed_zone_seconds: self.observed,
            expected_zone_seconds: self.expected,
            observation_fraction: coverage,
            valid_observation_fraction: ratio(self.valid, self.expected).unwrap_or_default(),
            visibility_coverage: ratio(self.visibility_weighted, self.visibility_seconds),
            metric_area_zone_seconds: self.area_seconds,
            elevated_density_zone_seconds: (self.area_seconds > 0.0)
                .then_some(self.elevated_density_seconds),
            data_quality: if self.observed == 0.0 {
                "unavailable"
            } else if coverage < 1.0 - 1e-9 || self.valid < self.observed {
                "degraded"
            } else {
                "valid"
            },
        }
    }
}

fn max(a: Option<f64>, b: Option<f64>) -> Option<f64> {
    a.into_iter().chain(b).reduce(f64::max)
}

fn check_count(count: usize) -> ApiResult<()> {
    if count > ROW_LIMIT {
        return Err(ApiError::bad(
            "Report exceeds the sample limit; shorten the period or select fewer cameras",
        ));
    }
    Ok(())
}

pub(super) fn valid_id(value: &str) -> bool {
    !value.trim().is_empty() && value.len() <= 128 && !value.chars().any(char::is_control)
}

async fn selected(tx: &mut Tx<'_>, selection: &Selection) -> ApiResult<Vec<String>> {
    if selection.camera_ids.len() > MAX_CAMERAS
        || selection.camera_ids.iter().any(|id| !valid_id(id))
        || selection
            .district_id
            .as_deref()
            .is_some_and(|id| !valid_id(id))
        || selection.zone_id.as_deref().is_some_and(|id| !valid_id(id))
        || selection.zone_id.is_some() && selection.camera_ids.len() != 1
    {
        return Err(ApiError::bad(
            "Select up to 64 cameras; zone_id requires one camera",
        ));
    }
    if let Some(district) = &selection.district_id {
        let exists: bool =
            sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM report_districts WHERE id = ?)")
                .bind(district)
                .fetch_one(&mut **tx)
                .await?;
        if !exists {
            return Err(ApiError::missing("District not found"));
        }
    }
    let ids: Vec<String> = sqlx::query_scalar(
        "SELECT cameras.id FROM cameras
         WHERE (? IS NULL OR EXISTS (SELECT 1 FROM report_district_cameras d
             WHERE d.district_id = ? AND d.camera_id = cameras.id))
         AND (CASE WHEN ? THEN json_extract(cameras.payload,'$.enabled') = 1
             ELSE cameras.id IN (SELECT value FROM json_each(?)) END)
         ORDER BY cameras.id LIMIT 65",
    )
    .bind(&selection.district_id)
    .bind(&selection.district_id)
    .bind(selection.camera_ids.is_empty())
    .bind(json!(selection.camera_ids).to_string())
    .fetch_all(&mut **tx)
    .await?;
    if ids.len() > MAX_CAMERAS {
        return Err(ApiError::bad(
            "Scope exceeds 64 cameras; select a smaller scope",
        ));
    }
    if !selection.camera_ids.is_empty()
        && ids.len() != selection.camera_ids.iter().collect::<BTreeSet<_>>().len()
    {
        return Err(ApiError::missing("Camera not found in selected scope"));
    }
    Ok(ids)
}

fn geometry(time: i64, data: Value) -> Geometry {
    let metric = |key| {
        data[key]
            .as_f64()
            .filter(|v| *v > 0.0 && data["data_quality"] != "unavailable")
    };
    Geometry {
        time,
        area: metric("area_m2"),
        width: metric("width_m"),
        lines: data["counting_zone_ids"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(Value::as_str)
            .map(str::to_owned)
            .collect(),
    }
}

struct ReadWindows {
    span: Window,
    periods: Window,
    report: Window,
    relevant: String,
}

impl ReadWindows {
    fn new(report: Window, before: Window) -> Self {
        let periods = Window {
            start: before.start,
            end: report.end,
        };
        let mut ranges = vec![periods];
        let full = hours(report)
            .into_iter()
            .filter(|w| w.seconds() >= 3600.0)
            .collect::<Vec<_>>();
        if let (Some(first), Some(last)) = (full.first(), full.last()) {
            ranges.extend((1..=7).map(|days| Window {
                start: first.start - days * DAY,
                end: last.end - days * DAY,
            }));
        }
        let start = ranges
            .iter()
            .map(|w| w.start)
            .min()
            .unwrap_or(periods.start);
        let relevant =
            json!(ranges.iter().map(|w| [w.start, w.end]).collect::<Vec<_>>()).to_string();
        Self {
            span: Window {
                start,
                end: report.end,
            },
            periods,
            report,
            relevant,
        }
    }
}

async fn read_camera(
    tx: &mut Tx<'_>,
    id: String,
    zone: Option<&str>,
    windows: &ReadWindows,
    count: &mut usize,
) -> ApiResult<RawCamera> {
    let span = windows.span;
    let zones: Vec<String> = sqlx::query_scalar(
        "SELECT id FROM zones WHERE camera_id = ? AND (? IS NULL AND (configured = 1 OR EXISTS(
             SELECT 1 FROM occupancy o WHERE o.camera_id = zones.camera_id AND o.zone_id = zones.id
               AND o.timestamp_ms >= ? AND o.observed_from_ms < ?))
           OR id = ?) AND json_extract(payload,'$.type') = 'polygon' ORDER BY id LIMIT 257",
    )
    .bind(&id)
    .bind(zone)
    .bind(windows.periods.start)
    .bind(windows.periods.end)
    .bind(zone)
    .fetch_all(&mut **tx)
    .await?;
    if zones.len() > 256 {
        return Err(ApiError::bad("Camera exceeds the report zone limit"));
    }
    if zone.is_some() && zones.is_empty() {
        return Err(ApiError::missing("Pedestrian polygon not found"));
    }
    let mut by_zone = BTreeMap::new();
    for zone_id in zones {
        let mut bucket = RawZone {
            id: zone_id.clone(),
            ..Default::default()
        };
        let geometries: Vec<(i64, String)> = sqlx::query_as(
            "SELECT timestamp_ms,payload FROM (
                 SELECT timestamp_ms,payload,version FROM geometry WHERE camera_id = ? AND zone_id = ?
                 AND timestamp_ms >= ? AND timestamp_ms < ?
                 UNION ALL SELECT timestamp_ms,payload,version FROM (SELECT timestamp_ms,payload,version FROM geometry
                 WHERE camera_id = ? AND zone_id = ? AND timestamp_ms < ?
                 ORDER BY timestamp_ms DESC,version DESC LIMIT 1)
             ) ORDER BY timestamp_ms,version LIMIT ?",
        )
        .bind(&id)
        .bind(&zone_id)
        .bind(span.start)
        .bind(span.end)
        .bind(&id)
        .bind(&zone_id)
        .bind(span.start)
        .bind((ROW_LIMIT + 1 - *count) as i64)
        .fetch_all(&mut **tx)
        .await?;
        *count += geometries.len();
        check_count(*count)?;
        bucket.geometry = geometries
            .into_iter()
            .map(|(time, body)| Ok(geometry(time, decode(&body)?)))
            .collect::<ApiResult<_>>()?;
        by_zone.insert(zone_id, bucket);
    }
    let rows: Vec<(String, i64, i64, String, String)> = sqlx::query_as(
        "SELECT zone_id,timestamp_ms,observed_from_ms,session_id,payload FROM occupancy
         WHERE camera_id = ? AND timestamp_ms > ? AND timestamp_ms <= ? AND observed_from_ms < ?
         AND (? IS NULL OR zone_id = ?)
         AND EXISTS (SELECT 1 FROM json_each(?) w
             WHERE occupancy.timestamp_ms > json_extract(w.value,'$[0]')
               AND occupancy.observed_from_ms < json_extract(w.value,'$[1]'))
         ORDER BY timestamp_ms,received_ms,session_id LIMIT ?",
    )
    .bind(&id)
    .bind(span.start)
    .bind(span.end + 300_000)
    .bind(span.end)
    .bind(zone)
    .bind(zone)
    .bind(&windows.relevant)
    .bind((ROW_LIMIT + 1 - *count) as i64)
    .fetch_all(&mut **tx)
    .await?;
    *count += rows.len();
    check_count(*count)?;
    for (zone, end, start, session, body) in rows {
        let Some(bucket) = by_zone.get_mut(&zone) else {
            continue;
        };
        let value = decode(&body)?;
        if let Some(people) = value["people_count"]
            .as_f64()
            .filter(|_| value["data_quality"] != "unavailable")
        {
            if let Some(window) = span.intersect(Window { start, end }) {
                bucket.samples.push(Sample {
                    window,
                    session,
                    people,
                    valid: value["data_quality"] == "valid",
                    visibility: value["coverage"].as_f64(),
                });
            }
        }
    }
    let events: Vec<(i64, String, String)> = sqlx::query_as(
        "SELECT timestamp_ms,zone_id,payload FROM events WHERE camera_id = ? AND timestamp_ms >= ? AND timestamp_ms < ?
         AND json_extract(payload,'$.object_class') = 'person' AND json_extract(payload,'$.type') = 'line_crossing'
         AND json_extract(payload,'$.data_quality') != 'unavailable'
         AND EXISTS (SELECT 1 FROM json_each(?) w WHERE events.timestamp_ms >= json_extract(w.value,'$[0]')
            AND events.timestamp_ms < json_extract(w.value,'$[1]'))
         ORDER BY timestamp_ms,id LIMIT ?"
    ).bind(&id).bind(span.start).bind(span.end).bind(&windows.relevant).bind((ROW_LIMIT + 1 - *count) as i64)
        .fetch_all(&mut **tx).await?;
    *count += events.len();
    check_count(*count)?;
    let events = events
        .into_iter()
        .map(|(time, line, body)| {
            let value = decode(&body)?;
            Ok(Event {
                time,
                line,
                session: crate::field(&value, "session_id").into(),
                direction: crate::field(&value, "direction").into(),
            })
        })
        .collect::<ApiResult<_>>()?;
    // One point per camera-minute prevents high telemetry reporting cadence from dominating.
    let fps: Vec<(i64, f64)> = sqlx::query_as(
        "SELECT (timestamp_ms / 60000) * 60000 + 59999,
         AVG(1.0 * json_extract(payload,'$.inference_fps') / json_extract(payload,'$.target_inference_fps'))
         FROM telemetry WHERE camera_id=? AND timestamp_ms>=? AND timestamp_ms<?
         AND json_extract(payload,'$.target_inference_fps') > 0 AND json_extract(payload,'$.inference_fps') IS NOT NULL
         GROUP BY timestamp_ms / 60000 ORDER BY timestamp_ms / 60000 LIMIT ?"
    ).bind(&id).bind(windows.report.start).bind(windows.report.end)
      .bind((ROW_LIMIT + 1 - *count) as i64).fetch_all(&mut **tx).await?;
    *count += fps.len();
    check_count(*count)?;
    let fallback_lines = if by_zone.len() == 1 {
        let rows: Vec<String> = sqlx::query_scalar(
            "SELECT id FROM zones WHERE camera_id = ? AND configured = 1 AND json_extract(payload,'$.type') = 'line'
             AND 1 = (SELECT COUNT(*) FROM zones polygon WHERE polygon.camera_id = zones.camera_id
               AND polygon.configured = 1 AND json_extract(polygon.payload,'$.type') = 'polygon') LIMIT 2"
        ).bind(&id).fetch_all(&mut **tx).await?;
        if rows.len() == 1 {
            rows.into_iter().collect()
        } else {
            BTreeSet::new()
        }
    } else {
        BTreeSet::new()
    };
    Ok(RawCamera {
        id,
        fallback_lines,
        zones: by_zone.into_values().collect(),
        events,
        fps,
    })
}

impl RawZone {
    fn window(&self, window: Window, fallback_lines: &BTreeSet<String>) -> Zone {
        let config = self
            .geometry
            .iter()
            .rev()
            .find(|item| item.time < window.end);
        // An interval spanning multiple geometry versions has no single valid area.
        let changed = self
            .geometry
            .iter()
            .any(|g| g.time > window.start && g.time < window.end);
        let start = self
            .samples
            .partition_point(|sample| sample.window.end <= window.start);
        let end = self
            .samples
            .partition_point(|sample| sample.window.end <= window.end + 300_000);
        Zone {
            id: self.id.clone(),
            area: config.filter(|_| !changed).and_then(|g| g.area),
            width: config.filter(|_| !changed).and_then(|g| g.width),
            lines: config
                .filter(|g| !g.lines.is_empty())
                .map_or_else(|| fallback_lines.clone(), |g| g.lines.clone()),
            samples: self.samples[start..end]
                .iter()
                .filter_map(|s| {
                    Some(Sample {
                        window: window.intersect(s.window)?,
                        session: s.session.clone(),
                        ..*s
                    })
                })
                .collect(),
        }
    }
}

impl RawCamera {
    fn window(&self, window: Window) -> Camera {
        let start = self
            .events
            .partition_point(|event| event.time < window.start);
        let end = self.events.partition_point(|event| event.time < window.end);
        let empty = BTreeSet::new();
        let fallback = if self.zones.len() == 1 {
            &self.fallback_lines
        } else {
            &empty
        };
        Camera {
            id: self.id.clone(),
            zones: self
                .zones
                .iter()
                .map(|z| z.window(window, fallback))
                .collect(),
            events: self.events[start..end].to_vec(),
            fps: self
                .fps
                .iter()
                .copied()
                .filter(|(at, _)| window.start <= *at && *at < window.end)
                .collect(),
        }
    }
}

// Latest ending sample wins overlaps. Matching flow uses only its owning session.
fn disjoint(samples: &[Sample]) -> Vec<(Window, &Sample)> {
    let mut changes = BTreeMap::<i64, (Vec<usize>, Vec<usize>)>::new();
    for (index, s) in samples.iter().enumerate() {
        changes.entry(s.window.start).or_default().0.push(index);
        changes.entry(s.window.end).or_default().1.push(index);
    }
    let mut active = BTreeSet::<usize>::new();
    let mut previous = None;
    let mut slices = Vec::new();
    for (time, (starts, ends)) in changes {
        if let (Some(start), Some(last)) = (previous, active.last()) {
            slices.push((Window { start, end: time }, &samples[*last]));
        }
        for i in ends {
            active.remove(&i);
        }
        active.extend(starts);
        previous = Some(time);
    }
    slices
}

impl Camera {
    fn totals(&self, window: Window, density_threshold: f64) -> (Totals, Vec<(&str, Totals)>) {
        let mut per_zone = Vec::new();
        let mut sources = Vec::new();
        for zone in &self.zones {
            let slices = disjoint(&zone.samples);
            let mut t = Totals {
                expected: window.seconds(),
                ..Default::default()
            };
            for (piece, sample) in &slices {
                let seconds = piece.seconds();
                t.observed += seconds;
                if sample.valid {
                    t.valid += seconds;
                }
                t.person_seconds += sample.people * seconds;
                if t.peak.is_none_or(|peak| sample.people > peak) {
                    t.peak = Some(sample.people);
                    t.peak_start = Some(piece.start);
                }
                if let Some(area) = zone.area {
                    t.area_seconds += area * seconds;
                    t.density_person_seconds += sample.people * seconds;
                    let density = ratio(sample.people, area);
                    t.peak_density = max(t.peak_density, density);
                    if density.is_some_and(|d| d >= density_threshold) {
                        t.elevated_density_seconds += seconds;
                    }
                }
                if !zone.lines.is_empty() {
                    t.flow_seconds += seconds;
                    t.width_seconds += zone.width.unwrap_or_default() * seconds;
                }
                if let Some(coverage) = sample.visibility {
                    t.visibility_seconds += seconds;
                    t.visibility_weighted += coverage * seconds;
                }
            }
            sources.push(slices);
            per_zone.push((zone.id.as_str(), t));
        }

        for event in &self.events {
            // A shared physical line contributes once per camera. Prefer a measured width,
            // then use stable zone ordering when more than one zone owns the event.
            let eligible = self.zones.iter().enumerate().filter(|(i, zone)| {
                let ranges = &sources[*i];
                zone.lines.contains(&event.line)
                    && ranges
                        .get(ranges.partition_point(|(w, _)| w.end <= event.time))
                        .is_some_and(|(w, s)| w.start <= event.time && s.session == event.session)
            });
            if let Some((i, zone)) = eligible.min_by_key(|(_, zone)| zone.width.is_none()) {
                let counts = &mut per_zone[i].1;
                if event.direction == "forward" {
                    counts.forward += 1;
                } else if event.direction == "backward" {
                    counts.backward += 1;
                }
                if zone.width.is_some() {
                    counts.metric_crossings += 1;
                }
            }
        }

        let mut total = Totals {
            expected: if per_zone.is_empty() {
                window.seconds()
            } else {
                0.0
            },
            ..Default::default()
        };
        for (_, t) in &per_zone {
            total.augment(t.clone());
        }
        (total, per_zone)
    }
}

fn totals(app: &App, cameras: &[RawCamera], window: Window) -> Totals {
    let mut out = Totals::default();
    for camera in cameras {
        out.augment(
            camera
                .window(window)
                .totals(window, app.settings.density_reference)
                .0,
        );
    }
    out
}

pub(crate) const TIMELINE_MAX_FRAMES: i64 = 288;

/// Zone load per frame for the dashboard timeline. Frames reuse the report aggregates,
/// read only the requested range and never fill gaps: an unobserved zone is "unavailable".
pub(crate) async fn timeline(app: &App, start: i64, end: i64, step: i64) -> ApiResult<Value> {
    if !(60_000..=DAY).contains(&step)
        || end <= start
        || end - start > 2 * DAY
        || (end - start + step - 1) / step > TIMELINE_MAX_FRAMES
        || start < 8 * DAY
        || end > app.clock() + 60_000
    {
        return Err(ApiError::bad(
            "Timeline must be historical, at most two days and 288 frames, step 60..86400 s",
        ));
    }
    let cameras = read_interval(app, start, end).await?;
    let app = app.clone();
    tokio::task::spawn_blocking(move || {
        let frames = (0..)
            .map(|i| start + i * step)
            .take_while(|at| *at < end)
            .map(|at| {
                let frame = Window { start: at, end: (at + step).min(end) };
                let mut zones = Vec::new();
                for raw in &cameras {
                    let camera = raw.window(frame);
                    for (zone_id, totals) in camera.totals(frame, app.settings.density_reference).1 {
                        let m = totals.metrics(&app);
                        zones.push(json!({
                            "camera_id":camera.id,"zone_id":zone_id,
                            "people_count":m.mean_occupancy_people,"density_per_m2":m.mean_density_per_m2,
                            "flow_per_min":m.flow_per_min,"occupancy_score":m.occupancy_score,
                            "observation_fraction":m.observation_fraction,"data_quality":m.data_quality
                        }));
                    }
                }
                json!({"interval_start":timestamp(frame.start),"interval_end":timestamp(frame.end),"zones":zones})
            })
            .collect::<Vec<_>>();
        json!({
            "synthetic":app.mock,"interval_start":timestamp(start),"interval_end":timestamp(end),
            "step_sec":step / 1000,"frames":frames
        })
    })
    .await
    .map_err(|_| ApiError::internal())
}

async fn read_interval(app: &App, start: i64, end: i64) -> ApiResult<Vec<RawCamera>> {
    let window = Window { start, end };
    let windows = ReadWindows {
        span: window,
        periods: window,
        report: window,
        relevant: json!([[start, end]]).to_string(),
    };
    let selection = Selection {
        interval_start: timestamp(start),
        interval_end: timestamp(end),
        district_id: None,
        camera_ids: Vec::new(),
        zone_id: None,
    };
    let mut tx = app.db.begin().await?;
    let ids = selected(&mut tx, &selection).await?;
    let mut cameras = Vec::new();
    let mut count = 0;
    for id in ids {
        cameras.push(read_camera(&mut tx, id, None, &windows, &mut count).await?);
    }
    tx.commit().await?;
    Ok(cameras)
}

pub(crate) async fn dashboard_summary(app: &App, start: i64, end: i64) -> ApiResult<Value> {
    if start < 8 * DAY || end > app.clock() + 60_000 {
        return Err(ApiError::bad("Dashboard interval must be historical"));
    }
    let cameras = read_interval(app, start, end).await?;
    let app = app.clone();
    tokio::task::spawn_blocking(move || {
        let window = Window { start, end };
        let mut city = Totals::default();
        let mut rows = Vec::new();
        let mut peak: Option<(f64, i64, String, String)> = None;
        let mut events = Vec::new();
        for raw in &cameras {
            let camera = raw.window(window);
            let (total, zones) = camera.totals(window, app.settings.density_reference);
            let observed = total.observed > 0.0 || !raw.events.is_empty();
            city.augment(total);
            for (id, zone) in &zones {
                if let (Some(people), Some(at)) = (zone.peak, zone.peak_start) {
                    if peak.as_ref().is_none_or(|prior| people > prior.0 || (people == prior.0 && at < prior.1)) {
                        peak = Some((people, at, raw.id.clone(), (*id).to_owned()));
                    }
                }
            }
            let forward = raw.events.iter().filter(|e| e.direction == "forward").count();
            let backward = raw.events.iter().filter(|e| e.direction == "backward").count();
            rows.push(json!({"camera_id":raw.id,"directions":{"forward":observed.then_some(forward),"backward":observed.then_some(backward)},
                "zones":zones.into_iter().map(|(id,t)| json!({"zone_id":id,"metrics":t.metrics(&app)})).collect::<Vec<_>>() }));
            for event in raw.events.iter().rev().take(50) {
                events.push((event.time, &raw.id, &event.line, &event.direction));
            }
        }
        events.sort_unstable_by(|a,b| b.cmp(a));
        let latest: Vec<_> = events.into_iter().take(50).map(|(at,camera,line,direction)|
            json!({"timestamp":timestamp(at),"camera_id":camera,"zone_id":line,"direction":direction})).collect();
        let history: Vec<_> = (0..12).map(|i| {
            let frame = Window { start:start+(end-start)*i/12, end:start+(end-start)*(i+1)/12 };
            let m = totals(&app, &cameras, frame).metrics(&app);
            let mut crossings = 0;
            let mut counts = BTreeMap::new();
            for camera in &cameras {
                let count = camera.events.partition_point(|e| e.time < frame.end)
                    - camera.events.partition_point(|e| e.time < frame.start);
                crossings += count;
                let observed = camera.zones.iter().any(|z| z.samples.iter().any(|s| s.window.intersect(frame).is_some()));
                counts.insert(&camera.id, (count > 0 || observed).then_some(count));
            }
            json!({"timestamp":timestamp(frame.end),"people":m.mean_occupancy_people,
                "camera_crossings":counts,"crossings":(crossings > 0 || m.observed_zone_seconds > 0.0).then_some(crossings),
                "flow":m.flow_per_min,"density":m.mean_density_per_m2,"congestion":m.occupancy_score})
        }).collect();
        let peak = peak.map(|(people,at,camera,zone)| json!({"people":people,"timestamp":timestamp(at),"camera_id":camera,"zone_id":zone}));
        json!({"metrics":city.metrics(&app),"peak":peak,"cameras":rows,"history":history,"events":latest})
    })
    .await
    .map_err(|_| ApiError::internal())
}

fn comparison(now: &Metrics, previous: &Metrics, same_zones: bool) -> Value {
    if !same_zones
        || now.observation_fraction < MIN_COVERAGE
        || previous.observation_fraction < MIN_COVERAGE
        || (now.observation_fraction - previous.observation_fraction).abs() > 0.25
    {
        return json!({"status":"insufficient_data","flow_change_pct":null,"occupancy_change_pct":null,"density_change_pct":null});
    }
    let change = |a: Option<f64>, b: Option<f64>| match a.zip(b) {
        Some((a, b)) if b > 0.0 => ratio((a - b) * 100.0, b),
        _ => None,
    };
    json!({
        "status":"comparable_observation",
        "flow_change_pct":change(now.flow_per_min, previous.flow_per_min),
        "occupancy_change_pct":change(now.mean_occupancy_people, previous.mean_occupancy_people),
        "density_change_pct":change(now.mean_density_per_m2, previous.mean_density_per_m2)
    })
}

#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize)]
#[serde(rename_all = "snake_case")]
pub(super) enum AnomalyKind {
    HighFlow,
    SustainedDensity,
    FlowChange,
    ObservationQuality,
    ComputeCapacity,
}

#[derive(Serialize)]
struct Anomaly {
    kind: AnomalyKind,
    camera_id: String,
    interval_start: String,
    interval_end: String,
    evidence: Value,
}

struct Distribution {
    mean: f64,
    median: f64,
    std: f64,
    mad: f64,
}

fn median(values: &mut [f64]) -> f64 {
    values.sort_unstable_by(f64::total_cmp);
    (values[(values.len() - 1) / 2] + values[values.len() / 2]) / 2.0
}

fn distribution(values: &mut [f64]) -> Distribution {
    let mean = values.iter().sum::<f64>() / values.len() as f64;
    let std = (values.iter().map(|v| (v - mean).powi(2)).sum::<f64>() / values.len() as f64).sqrt();
    let middle = median(values);
    let mad = median(
        &mut values
            .iter()
            .map(|v| (v - middle).abs())
            .collect::<Vec<_>>(),
    );
    Distribution {
        mean,
        median: middle,
        std,
        mad,
    }
}

fn observed_zones(app: &App, cameras: &[RawCamera], window: Window) -> BTreeSet<(String, String)> {
    let mut keys = BTreeSet::new();
    for raw in cameras {
        let camera = raw.window(window);
        for (zone, totals) in camera.totals(window, app.settings.density_reference).1 {
            if totals.observed >= MIN_COVERAGE * window.seconds() {
                keys.insert((camera.id.clone(), zone.to_owned()));
            }
        }
    }
    keys
}

fn hours(window: Window) -> Vec<Window> {
    let mut buckets = Vec::new();
    let mut start = window.start;
    while start < window.end {
        let end = ((start.div_euclid(HOUR) + 1) * HOUR).min(window.end);
        buckets.push(Window { start, end });
        start = end;
    }
    buckets
}

fn anomalies(app: &App, cameras: &[RawCamera], buckets: &[Window]) -> Vec<Anomaly> {
    let mut results = Vec::new();
    for raw in cameras {
        let mut recent = Vec::<f64>::new();
        let mut dense: Option<(i64, i64, usize)> = None;
        let mut previous_visibility = None;
        for &piece in buckets {
            let camera = raw.window(piece);
            let m = camera
                .totals(piece, app.settings.density_reference)
                .0
                .metrics(app);
            let emit = |kind, start, end, evidence| Anomaly {
                kind,
                camera_id: camera.id.clone(),
                interval_start: timestamp(start),
                interval_end: timestamp(end),
                evidence,
            };
            let full = piece.seconds() >= 3600.0;
            let reliable = full && m.observation_fraction >= MIN_COVERAGE;
            if reliable {
                if let Some(flow) = m.flow_per_min {
                    let mut history: Vec<f64> = (1..=7)
                        .filter_map(|days| {
                            let time = days * DAY;
                            let past = Window {
                                start: piece.start - time,
                                end: piece.end - time,
                            };
                            let m = raw
                                .window(past)
                                .totals(past, app.settings.density_reference)
                                .0
                                .metrics(app);
                            (m.observation_fraction >= MIN_COVERAGE)
                                .then_some(m.flow_per_min)
                                .flatten()
                        })
                        .collect();
                    if history.len() >= 3 {
                        let reference = distribution(&mut history);
                        let limit = reference.median + (3.0 * 1.4826 * reference.mad).max(3.0);
                        if flow > limit && flow > reference.mean + reference.std.max(2.0) {
                            results.push(emit(AnomalyKind::HighFlow, piece.start, piece.end, json!({
                                "flow_per_min":flow,"same_hour_days":history.len(),"mean":reference.mean,
                                "median":reference.median,"std":reference.std,"mad":reference.mad,"threshold":limit
                            })));
                        }
                    }
                    if recent.len() >= 3 {
                        let reference = distribution(&mut recent.clone());
                        let limit = (3.0 * reference.std).max(0.5 * reference.mean).max(3.0);
                        if (flow - reference.mean).abs() > limit {
                            results.push(emit(AnomalyKind::FlowChange, piece.start, piece.end,
                                json!({"flow_per_min":flow,"moving_mean":reference.mean,"std":reference.std,"threshold_delta":limit})));
                        }
                    }
                    recent.push(flow);
                    if recent.len() > 4 {
                        recent.remove(0);
                    }
                } else {
                    recent.clear();
                }
            } else {
                recent.clear();
            }

            if reliable
                && m.mean_density_per_m2
                    .is_some_and(|d| d >= app.settings.density_reference)
            {
                dense = Some(match dense {
                    Some((start, _, count)) => (start, piece.end, count + 1),
                    None => (piece.start, piece.end, 1),
                });
            } else if let Some((start, end, count)) = dense.take().filter(|(_, _, n)| *n >= 2) {
                results.push(emit(AnomalyKind::SustainedDensity, start, end,
                    json!({"consecutive_hours":count,"density_threshold_per_m2":app.settings.density_reference})));
            }
            let visibility = m
                .visibility_coverage
                .unwrap_or(m.valid_observation_fraction);
            if full
                && (m.observation_fraction < MIN_COVERAGE
                    || visibility < 0.5
                    || previous_visibility.is_some_and(|v: f64| v - visibility >= 0.25))
            {
                results.push(emit(AnomalyKind::ObservationQuality, piece.start, piece.end, json!({
                    "observation_fraction":m.observation_fraction,"quality_index":visibility,"previous_quality_index":previous_visibility
                })));
            }
            previous_visibility = full.then_some(visibility);
            if full && camera.fps.len() >= 5 {
                let low = camera.fps.iter().filter(|(_, ratio)| *ratio < 0.8).count();
                if low * 5 >= camera.fps.len() * 3 {
                    results.push(emit(AnomalyKind::ComputeCapacity, piece.start, piece.end,
                        json!({"low_minutes":low,"sampled_minutes":camera.fps.len(),"actual_to_target_threshold":0.8})));
                }
            }
        }
        if let Some((start, end, count)) = dense.filter(|(_, _, n)| *n >= 2) {
            results.push(Anomaly { kind: AnomalyKind::SustainedDensity, camera_id: raw.id.clone(),
                interval_start: timestamp(start), interval_end: timestamp(end),
                evidence: json!({"consecutive_hours":count,"density_threshold_per_m2":app.settings.density_reference}) });
        }
    }
    results.sort_by(|a, b| {
        (&a.interval_start, &a.camera_id, a.kind).cmp(&(&b.interval_start, &b.camera_id, b.kind))
    });
    results
}

fn hourly(app: &App, cameras: &[RawCamera], buckets: &[Window]) -> (Vec<Value>, Vec<Value>) {
    let mut activity = Vec::new();
    let result = buckets.iter().map(|&hour| {
        let metrics = totals(app, cameras, hour).metrics(app);
        if metrics.observation_fraction >= MIN_COVERAGE && hour.seconds() >= 3600.0 {
            if let Some(flow) = metrics.flow_per_min {
                activity.push((flow, hour.start));
            }
        }
        json!({"interval_start":timestamp(hour.start),"interval_end":timestamp(hour.end),"metrics":metrics})
    }).collect();
    activity.sort_by(|a, b| b.0.total_cmp(&a.0).then_with(|| a.1.cmp(&b.1)));
    let peaks = activity
        .into_iter()
        .take(3)
        .map(|(flow, start)| json!({"interval_start":timestamp(start),"flow_per_min":flow}))
        .collect();
    (result, peaks)
}

pub(crate) async fn summarize(app: &App, selection: &Selection) -> ApiResult<Value> {
    let window = Window {
        start: parse_time(&selection.interval_start)?,
        end: parse_time(&selection.interval_end)?,
    };
    let length = window.end - window.start;
    if !(60_000..=7 * DAY).contains(&length)
        || window.start < 8 * DAY
        || window.end > app.clock() + 60_000
    {
        return Err(ApiError::bad(
            "Report interval must be historical, minute to seven days, after 1970-01-09",
        ));
    }
    let before = Window {
        start: window.start - length,
        end: window.start,
    };
    let windows = ReadWindows::new(window, before);
    let mut tx = app.db.begin().await?;
    let ids = selected(&mut tx, selection).await?;
    let mut cameras = Vec::new();
    let mut count = 0;
    for id in ids {
        cameras.push(
            read_camera(
                &mut tx,
                id,
                selection.zone_id.as_deref(),
                &windows,
                &mut count,
            )
            .await?,
        );
    }
    tx.commit().await?;
    let scope = json!({"district_id":selection.district_id,"requested_camera_ids":selection.camera_ids,"zone_id":selection.zone_id});
    let app = app.clone();
    tokio::task::spawn_blocking(move || {
        let metrics = totals(&app, &cameras, window).metrics(&app);
        let previous = totals(&app, &cameras, before).metrics(&app);
        let current_zones = observed_zones(&app, &cameras, window);
        let dynamic = comparison(&metrics, &previous, !current_zones.is_empty() && current_zones == observed_zones(&app, &cameras, before));
        let buckets = hours(window);
        let (series, peak_hours) = hourly(&app, &cameras, &buckets);
        let anomalies = anomalies(&app, &cameras, &buckets);
        let mut insufficient = 0;
        let mut high_density_camera_hours = 0;
        let mut camera_rows = Vec::new();
        for raw in &cameras {
            let camera = raw.window(window);
            let (total, zones) = camera.totals(window, app.settings.density_reference);
            let camera_metrics = total.metrics(&app);
            if camera_metrics.observation_fraction < MIN_COVERAGE { insufficient += 1; }
            high_density_camera_hours += buckets.iter().filter(|&&w| w.seconds() >= 3600.0 && {
                let m = raw.window(w).totals(w, app.settings.density_reference).0.metrics(&app);
                m.observation_fraction >= MIN_COVERAGE && m.mean_density_per_m2.is_some_and(|d| d >= app.settings.density_reference)
            }).count();
            camera_rows.push(json!({"camera_id":camera.id,"metrics":camera_metrics,
                "zones":zones.into_iter().map(|(id, t)| json!({"zone_id":id,"metrics":t.metrics(&app)})).collect::<Vec<_>>() }));
        }
        let anomaly_totals = anomalies.iter().fold(BTreeMap::new(), |mut acc, item| {
            *acc.entry(item.kind).or_insert(0_u64) += 1;
            acc
        });
        json!({
            "synthetic":app.mock,"scope":scope,
            "interval_start":timestamp(window.start),"interval_end":timestamp(window.end),
            "previous_interval_start":timestamp(before.start),"previous_interval_end":timestamp(before.end),
            "time_zone":"Europe/Moscow",
            "metrics":metrics,"previous_metrics":previous,"comparison":dynamic,"peak_hours":peak_hours,
            "series":series,"cameras":camera_rows,"anomalies":anomalies.into_iter().take(1000).collect::<Vec<_>>(),
            "anomaly_counts":anomaly_totals,"insufficient_cameras":insufficient,"high_density_camera_hours":high_density_camera_hours,
            "methodology":{
                "interval":"[start,end); ISO timestamps UTC; display hours in Europe/Moscow (UTC+03)",
                "occupancy":"person-seconds / observed zone-seconds; peak is the maximum single-zone sample",
                "density":"person-seconds / observed area-seconds, only zones with known positive area",
                "flow":"observed, deduplicated person line-crossings per observed zone-minute, not unique people",
                "specific_flow":"width-known crossings per observed width-minute",
                "geometry":"metric values unavailable for windows spanning geometry changes; otherwise last version at window end",
                "coverage":"valid and observed fractions of selected zone-time; visibility is an image-space estimate",
                "comparison":"same-length previous period; matching sufficiently observed zones, both fractions >= 0.5 and absolute difference <= 0.25",
                "high_density":"known-area seconds at or above density reference, and separately full camera-hours above it with >= 50% coverage",
                "score":"existing CityLens weighted density and specific-flow model on 1–10",
                "density_reference_per_m2":app.settings.density_reference,
                "flow_reference_per_min_per_m":app.settings.flow_reference,
                "density_weight":app.settings.density_weight,"flow_weight":app.settings.flow_weight,
                "anomaly_detail_limit":1000
            }
        })
    }).await.map_err(|_| ApiError::internal())
}
