//! User video upload, asynchronous GPU processing jobs and the processed video archive.
//!
//! The HTTP upload only stores and validates the file and creates a `queued` job; a GPU
//! worker on a compute node claims jobs one at a time, so at most one archive job uses the
//! GPU. Statistics are computed here with the same occupancy formula as camera analytics.

pub(crate) mod files;
mod stats;
mod store;

use axum::{
    extract::{DefaultBodyLimit, Multipart, Path, Query, Request, State},
    http::{header, HeaderMap, StatusCode},
    middleware::{self, Next},
    response::{IntoResponse, Response},
    routing::{get, post, put},
    Json, Router,
};
use serde::Deserialize;
use serde_json::{json, Value};

use crate::{now, ApiError, ApiResult, App};
use store::Job;

const MIB: usize = 1024 * 1024;
const MAX_LAYOUT_ZONES: usize = 16;
const MAX_LAYOUT_LINES: usize = 32;
const MAX_POLYGON_POINTS: usize = 64;

pub(crate) fn routes(app: &App) -> Router<App> {
    let upload_limit = usize::try_from(app.videos.max_upload)
        .unwrap_or(usize::MAX)
        .saturating_add(MIB);
    let operator = Router::new()
        .route(
            "/api/v1/videos/upload",
            post(upload).layer(DefaultBodyLimit::max(upload_limit)),
        )
        .route("/api/v1/videos/jobs/{id}", get(job))
        .route("/api/v1/videos", get(list))
        .route("/api/v1/videos/{id}", get(detail))
        .route("/api/v1/videos/{id}/layout", put(layout))
        .route_layer(middleware::from_fn_with_state(
            app.clone(),
            operator_or_service,
        ));
    let worker = Router::new()
        .route("/api/v1/videos/worker/heartbeat", post(heartbeat))
        .route("/api/v1/videos/worker/claim", post(claim))
        .route("/api/v1/videos/worker/jobs/{id}/progress", post(progress))
        .route(
            "/api/v1/videos/worker/jobs/{id}/files/{name}",
            get(download).put(upload_artifact),
        )
        .route(
            "/api/v1/videos/worker/jobs/{id}/complete",
            post(complete).layer(DefaultBodyLimit::max(64 * MIB)),
        )
        .route("/api/v1/videos/worker/jobs/{id}/fail", post(fail))
        .route(
            "/api/v1/videos/imports",
            post(import).layer(DefaultBodyLimit::max(64 * MIB)),
        )
        .route_layer(middleware::from_fn_with_state(app.clone(), service_only));
    operator.merge(worker)
}

async fn operator_or_service(State(app): State<App>, request: Request, next: Next) -> Response {
    let read = matches!(
        *request.method(),
        axum::http::Method::GET | axum::http::Method::HEAD
    );
    if app.mock && !read {
        return ApiError(StatusCode::FORBIDDEN, "MOCK is read-only".into()).into_response();
    }
    // Browsers send no Origin on same-origin GET, so reads accept the SameSite=Strict
    // session cookie alone; every state change also needs the same-origin check.
    let operator = if read {
        crate::integration::session(&app, &request)
    } else {
        crate::integration::operator_authenticated(&app, &request)
    };
    if operator || crate::authenticated(&app, &request) {
        return next.run(request).await;
    }
    ApiError(StatusCode::UNAUTHORIZED, "Требуется вход оператора".into()).into_response()
}

async fn service_only(State(app): State<App>, request: Request, next: Next) -> Response {
    if app.mock {
        return ApiError(StatusCode::FORBIDDEN, "MOCK is read-only".into()).into_response();
    }
    if crate::authenticated(&app, &request) {
        return next.run(request).await;
    }
    ApiError(StatusCode::UNAUTHORIZED, "Invalid service token".into()).into_response()
}

fn job_id(id: &str) -> ApiResult<uuid::Uuid> {
    uuid::Uuid::parse_str(id).map_err(|_| ApiError::missing("Video not found"))
}

async fn create_dir(path: &std::path::Path) -> ApiResult<()> {
    tokio::fs::create_dir_all(path)
        .await
        .map_err(|_| ApiError::internal())
}

// ---------------------------------------------------------------- operator API

struct Received {
    size: u64,
    file_name: Option<String>,
    title: Option<String>,
}

async fn receive(mut form: Multipart, path: &std::path::Path, limit: u64) -> ApiResult<Received> {
    let mut received = Received {
        size: 0,
        file_name: None,
        title: None,
    };
    let mut has_file = false;
    while let Some(field) = form
        .next_field()
        .await
        .map_err(|_| ApiError::bad("Malformed multipart upload"))?
    {
        match field.name() {
            Some("file") if !has_file => {
                received.file_name = field.file_name().map(str::to_owned);
                received.size = files::write_field(field, path, limit).await?;
                has_file = true;
            }
            Some("title") => {
                let text = field.text().await.unwrap_or_default();
                received.title = files::display_title(Some(&format!("{text}.x")));
            }
            _ => {}
        }
    }
    if !has_file || received.size == 0 {
        return Err(ApiError::bad("Attach a non-empty video in the file field"));
    }
    Ok(received)
}

async fn upload(
    State(app): State<App>,
    headers: HeaderMap,
    form: Multipart,
) -> ApiResult<Response> {
    let config = &app.videos;
    let declared = headers
        .get(header::CONTENT_LENGTH)
        .and_then(|v| v.to_str().ok()?.parse::<u64>().ok());
    if declared.is_some_and(|size| size > config.max_upload + MIB as u64) {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Video exceeds the upload size limit".into(),
        ));
    }
    create_dir(&config.root).await?;
    files::ensure_space(
        &config.root,
        declared.unwrap_or(config.max_upload),
        config.min_free,
    )?;
    let id = uuid::Uuid::new_v4();
    let dir = config.job_dir(&id);
    create_dir(&dir).await?;
    let source = dir.join("source.media");
    let stored = async {
        let received = receive(form, &source, config.max_upload).await?;
        let probe = files::probe(config, &source).await?;
        Ok::<_, ApiError>((received, probe))
    }
    .await;
    let (received, probe) = match stored {
        Ok(value) => value,
        Err(error) => {
            let _ = tokio::fs::remove_dir_all(&dir).await;
            return Err(error);
        }
    };
    let time = now();
    let title = received
        .title
        .or_else(|| files::display_title(received.file_name.as_deref()))
        .unwrap_or_else(|| format!("Видео {}", crate::timestamp(time)[..16].replace('T', " ")));
    let id_text = id.to_string();
    sqlx::query(
        "INSERT INTO video_jobs (id, origin, status, stage, progress, title, media_key,
            size_bytes, probe, duration_sec, created_ms, updated_ms, provenance)
         VALUES (?, 'upload', 'queued', 'queued', 0, ?, ?, ?, ?, ?, ?, ?, ?)",
    )
    .bind(&id_text)
    .bind(&title)
    .bind(format!("video-{id_text}"))
    .bind(i64::try_from(received.size).unwrap_or(i64::MAX))
    .bind(probe.to_string())
    .bind(probe["duration_sec"].as_f64())
    .bind(time)
    .bind(time)
    .bind(json!({"source": "operator_upload"}).to_string())
    .execute(&app.db)
    .await?;
    let status_url = format!("/api/v1/videos/jobs/{id_text}");
    Ok((
        StatusCode::ACCEPTED,
        [(header::LOCATION, status_url.clone())],
        Json(
            json!({"job_id": id_text, "status": "queued", "status_url": status_url,
            "video_url": format!("/api/v1/videos/{id_text}"), "title": title, "probe": probe}),
        ),
    )
        .into_response())
}

async fn job(State(app): State<App>, Path(id): Path<String>) -> ApiResult<Json<Value>> {
    job_id(&id)?;
    let time = now();
    store::expire_leases(&app.db, &app.videos, time).await?;
    let job = store::find(&app.db, &id).await?;
    Ok(Json(
        store::view(&app.db, &app.videos, &job, time, false).await?,
    ))
}

#[derive(Deserialize)]
struct ListQuery {
    status: Option<String>,
    limit: Option<i64>,
    offset: Option<i64>,
}

async fn list(State(app): State<App>, Query(query): Query<ListQuery>) -> ApiResult<Json<Value>> {
    let time = now();
    store::expire_leases(&app.db, &app.videos, time).await?;
    if query
        .status
        .as_deref()
        .is_some_and(|s| !matches!(s, "queued" | "processing" | "completed" | "failed"))
    {
        return Err(ApiError::bad("Unknown status filter"));
    }
    let limit = query.limit.unwrap_or(100).clamp(1, 200);
    let offset = query.offset.unwrap_or(0).max(0);
    let jobs = sqlx::query_as::<_, Job>(&format!(
        "SELECT {} FROM video_jobs WHERE (?1 IS NULL OR status = ?1)
         ORDER BY created_ms DESC, id LIMIT ?2 OFFSET ?3",
        store::COLUMNS
    ))
    .bind(&query.status)
    .bind(limit)
    .bind(offset)
    .fetch_all(&app.db)
    .await?;
    let (total,): (i64,) =
        sqlx::query_as("SELECT COUNT(*) FROM video_jobs WHERE (?1 IS NULL OR status = ?1)")
            .bind(&query.status)
            .fetch_one(&app.db)
            .await?;
    let mut items = Vec::with_capacity(jobs.len());
    for job in &jobs {
        items.push(store::view(&app.db, &app.videos, job, time, false).await?);
    }
    Ok(Json(
        json!({"items": items, "total": total, "limit": limit, "offset": offset}),
    ))
}

async fn detail(State(app): State<App>, Path(id): Path<String>) -> ApiResult<Json<Value>> {
    job_id(&id)?;
    let time = now();
    store::expire_leases(&app.db, &app.videos, time).await?;
    let job = store::find(&app.db, &id).await?;
    let mut value = store::view(&app.db, &app.videos, &job, time, true).await?;
    value["series"] = store::series(&app.db, &id).await?;
    Ok(Json(value))
}

fn point(value: &Value) -> Option<[f64; 2]> {
    let pair = value.as_array().filter(|p| p.len() == 2)?;
    let (x, y) = (pair[0].as_f64()?, pair[1].as_f64()?);
    ((0.0..=1.0).contains(&x) && (0.0..=1.0).contains(&y)).then_some([x, y])
}

fn safe_id(value: &Value) -> Option<String> {
    value
        .as_str()
        .filter(|id| {
            !id.is_empty()
                && id.len() <= 64
                && id
                    .bytes()
                    .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_'))
        })
        .map(str::to_owned)
}

fn name(value: &Value, fallback: &str) -> String {
    let text: String = value
        .as_str()
        .unwrap_or(fallback)
        .chars()
        .filter(|c| !c.is_control())
        .take(80)
        .collect();
    if text.trim().is_empty() {
        fallback.into()
    } else {
        text
    }
}

/// Validates a manual layout of normalised zones (polygons) and control lines.
fn validate_layout(body: &Value) -> Result<Value, ApiError> {
    let zones = body["zones"]
        .as_array()
        .filter(|z| (1..=MAX_LAYOUT_ZONES).contains(&z.len()));
    let zones = zones.ok_or_else(|| ApiError::bad("Layout needs 1 to 16 zones"))?;
    let lines = body["lines"].as_array().cloned().unwrap_or_default();
    if lines.len() > MAX_LAYOUT_LINES {
        return Err(ApiError::bad("Layout allows up to 32 lines"));
    }
    let mut ids = std::collections::HashSet::new();
    let mut out_zones = Vec::new();
    for zone in zones {
        let id = safe_id(&zone["id"]).ok_or_else(|| ApiError::bad("Invalid zone id"))?;
        let points: Option<Vec<[f64; 2]>> = zone["points"]
            .as_array()
            .filter(|p| (3..=MAX_POLYGON_POINTS).contains(&p.len()))
            .map(|p| p.iter().filter_map(point).collect())
            .filter(|p: &Vec<[f64; 2]>| p.len() == zone["points"].as_array().map_or(0, Vec::len));
        let points = points.ok_or_else(|| ApiError::bad("Zone needs 3 to 64 points in 0..1"))?;
        if !ids.insert(id.clone()) {
            return Err(ApiError::bad("Duplicate layout identifier"));
        }
        out_zones.push(json!({"id": id, "name": name(&zone["name"], &id),
            "kind": "pedestrian_zone", "points": points, "method": "manual"}));
    }
    let zone_ids: Vec<String> = out_zones
        .iter()
        .map(|z| z["id"].as_str().unwrap_or_default().to_owned())
        .collect();
    let mut out_lines = Vec::new();
    for line in &lines {
        let id = safe_id(&line["id"]).ok_or_else(|| ApiError::bad("Invalid line id"))?;
        let (a, b) = point(&line["a"])
            .zip(point(&line["b"]))
            .ok_or_else(|| ApiError::bad("Line ends must be points in 0..1"))?;
        if (a[0] - b[0]).hypot(a[1] - b[1]) < 0.01 {
            return Err(ApiError::bad("Line is too short"));
        }
        let zone = line["zone_id"].as_str().unwrap_or(&zone_ids[0]).to_owned();
        if !zone_ids.contains(&zone) || !ids.insert(id.clone()) {
            return Err(ApiError::bad(
                "Line must reference a zone and have a unique id",
            ));
        }
        out_lines.push(
            json!({"id": id, "name": name(&line["name"], &id), "zone_id": zone,
            "a": a, "b": b, "method": "manual"}),
        );
    }
    Ok(json!({"zones": out_zones, "lines": out_lines}))
}

/// Saves a manual layout and queues a re-analysis that reuses the stored tracks.
async fn layout(
    State(app): State<App>,
    Path(id): Path<String>,
    Json(body): Json<Value>,
) -> ApiResult<Response> {
    job_id(&id)?;
    let job = store::find(&app.db, &id).await?;
    if job.origin != "upload" {
        return Err(ApiError::conflict(
            "Imported records keep their original layout",
        ));
    }
    let trace = app.videos.job_dir(&job_id(&id)?).join("trace.jsonl.gz");
    if !matches!(job.status.as_str(), "completed" | "failed") || !trace.is_file() {
        return Err(ApiError::conflict(
            "Layout can be refined after the first processing has stored tracks",
        ));
    }
    let layout = validate_layout(&body)?;
    let changed = sqlx::query(
        "UPDATE video_jobs SET layout = ?, layout_source = 'manual', status = 'queued',
            stage = 'queued_reanalysis', progress = 0, reanalyze = 1, attempts = 0,
            error = NULL, updated_ms = ?
         WHERE id = ? AND status IN ('completed', 'failed')",
    )
    .bind(layout.to_string())
    .bind(now())
    .bind(&id)
    .execute(&app.db)
    .await?
    .rows_affected();
    if changed == 0 {
        return Err(ApiError::conflict("Video state changed; reload and retry"));
    }
    Ok((
        StatusCode::ACCEPTED,
        Json(json!({"job_id": id, "status": "queued", "stage": "queued_reanalysis"})),
    )
        .into_response())
}

// ---------------------------------------------------------------- worker API

#[derive(Deserialize)]
struct Heartbeat {
    worker_id: String,
    gpu_available: bool,
    gpu_name: Option<String>,
    engine: Option<String>,
    detail: Option<Value>,
}

fn worker_name(id: &str) -> ApiResult<()> {
    safe_id(&json!(id))
        .map(|_| ())
        .ok_or_else(|| ApiError::bad("Invalid worker_id"))
}

async fn heartbeat(State(app): State<App>, Json(body): Json<Heartbeat>) -> ApiResult<StatusCode> {
    worker_name(&body.worker_id)?;
    let clip = |s: Option<String>| s.map(|v| v.chars().take(120).collect::<String>());
    let detail = body
        .detail
        .map(|d| d.to_string())
        .filter(|d| d.len() <= 4096);
    sqlx::query(
        "INSERT INTO video_workers (id, gpu_available, gpu_name, engine, detail, last_seen_ms)
         VALUES (?, ?, ?, ?, ?, ?)
         ON CONFLICT(id) DO UPDATE SET gpu_available = excluded.gpu_available,
            gpu_name = excluded.gpu_name, engine = excluded.engine, detail = excluded.detail,
            last_seen_ms = excluded.last_seen_ms",
    )
    .bind(&body.worker_id)
    .bind(body.gpu_available)
    .bind(clip(body.gpu_name))
    .bind(clip(body.engine))
    .bind(detail)
    .bind(now())
    .execute(&app.db)
    .await?;
    let time = now();
    sqlx::query(
        "UPDATE video_jobs SET lease_until_ms = ? WHERE status = 'processing' AND worker_id = ?",
    )
    .bind(time + app.videos.lease_ms)
    .bind(&body.worker_id)
    .execute(&app.db)
    .await?;
    Ok(StatusCode::NO_CONTENT)
}

#[derive(Deserialize)]
struct WorkerRef {
    worker_id: String,
}

/// Hands the oldest queued job to a GPU worker, but only while no other job is processing.
async fn claim(State(app): State<App>, Json(body): Json<WorkerRef>) -> ApiResult<Response> {
    worker_name(&body.worker_id)?;
    let time = now();
    store::expire_leases(&app.db, &app.videos, time).await?;
    let ready: Option<(i64,)> = sqlx::query_as(
        "SELECT gpu_available FROM video_workers WHERE id = ? AND last_seen_ms >= ?",
    )
    .bind(&body.worker_id)
    .bind(time - app.videos.worker_stale_ms)
    .fetch_optional(&app.db)
    .await?;
    if ready.is_none_or(|(gpu,)| gpu == 0) {
        return Err(ApiError::conflict(
            "Send a heartbeat with an available GPU first",
        ));
    }
    // One statement keeps "one active archive job" atomic across concurrent workers.
    let claimed: Option<(String,)> = sqlx::query_as(
        "UPDATE video_jobs SET status = 'processing', stage = 'claimed', progress = 0,
            worker_id = ?1, lease_until_ms = ?2, started_ms = ?3, updated_ms = ?3,
            attempts = attempts + 1
         WHERE id = (SELECT id FROM video_jobs WHERE status = 'queued'
                     ORDER BY created_ms, id LIMIT 1)
           AND NOT EXISTS (SELECT 1 FROM video_jobs WHERE status = 'processing')
         RETURNING id",
    )
    .bind(&body.worker_id)
    .bind(time + app.videos.lease_ms)
    .bind(time)
    .fetch_optional(&app.db)
    .await?;
    let Some((id,)) = claimed else {
        return Ok(StatusCode::NO_CONTENT.into_response());
    };
    let job = store::find(&app.db, &id).await?;
    let base = format!("/api/v1/videos/worker/jobs/{id}");
    let layout = (job.layout_source.as_deref() == Some("manual"))
        .then(|| serde_json::from_str::<Value>(job.layout.as_deref().unwrap_or("null")).ok())
        .flatten();
    Ok(Json(json!({
        "job_id": id, "reanalyze": job.reanalyze == 1, "title": job.title,
        "probe": serde_json::from_str::<Value>(&job.probe).unwrap_or(Value::Null),
        "layout": layout, "lease_ms": app.videos.lease_ms,
        "files": {"source": format!("{base}/files/source"),
                  "trace": (job.reanalyze == 1).then(|| format!("{base}/files/trace.jsonl.gz"))},
    }))
    .into_response())
}

async fn owned(app: &App, id: &str, worker: &str) -> ApiResult<Job> {
    job_id(id)?;
    let job = store::find(&app.db, id).await?;
    if job.status != "processing" || job.worker_id.as_deref() != Some(worker) {
        return Err(ApiError::conflict("Job is not leased to this worker"));
    }
    Ok(job)
}

#[derive(Deserialize)]
struct Progress {
    worker_id: String,
    stage: String,
    progress: f64,
}

async fn progress(
    State(app): State<App>,
    Path(id): Path<String>,
    Json(body): Json<Progress>,
) -> ApiResult<StatusCode> {
    owned(&app, &id, &body.worker_id).await?;
    let stage = safe_id(&json!(body.stage)).ok_or_else(|| ApiError::bad("Invalid stage"))?;
    if !body.progress.is_finite() {
        return Err(ApiError::bad("Invalid progress"));
    }
    let time = now();
    sqlx::query(
        "UPDATE video_jobs SET stage = ?, progress = ?, lease_until_ms = ?, updated_ms = ?
         WHERE id = ? AND status = 'processing'",
    )
    .bind(stage)
    .bind(body.progress.clamp(0.0, 0.99))
    .bind(time + app.videos.lease_ms)
    .bind(time)
    .bind(&id)
    .execute(&app.db)
    .await?;
    Ok(StatusCode::NO_CONTENT)
}

fn worker_header(headers: &HeaderMap) -> ApiResult<String> {
    let worker = headers
        .get("x-citylens-worker")
        .and_then(|v| v.to_str().ok())
        .unwrap_or_default();
    worker_name(worker)?;
    Ok(worker.to_owned())
}

async fn download(
    State(app): State<App>,
    Path((id, name)): Path<(String, String)>,
    headers: HeaderMap,
) -> ApiResult<Response> {
    let job = owned(&app, &id, &worker_header(&headers)?).await?;
    let dir = app.videos.job_dir(&job_id(&job.id)?);
    let path = match name.as_str() {
        "source" => dir.join("source.media"),
        "trace.jsonl.gz" | "mask.png" => dir.join(&name),
        _ => return Err(ApiError::missing("Unknown file")),
    };
    let (body, size) = files::file_body(&path).await?;
    Ok((
        [
            (header::CONTENT_TYPE, "application/octet-stream".to_owned()),
            (header::CONTENT_LENGTH, size.to_string()),
        ],
        body,
    )
        .into_response())
}

async fn upload_artifact(
    State(app): State<App>,
    Path((id, name)): Path<(String, String)>,
    headers: HeaderMap,
    body: axum::body::Body,
) -> ApiResult<StatusCode> {
    let job = owned(&app, &id, &worker_header(&headers)?).await?;
    let (public, limit) =
        files::artifact(&name, &app.videos).ok_or_else(|| ApiError::missing("Unknown file"))?;
    let dir = if public {
        app.videos.media_dir(&job.media_key)
    } else {
        app.videos.job_dir(&job_id(&job.id)?)
    };
    create_dir(&dir).await?;
    let declared = headers
        .get(header::CONTENT_LENGTH)
        .and_then(|v| v.to_str().ok()?.parse::<u64>().ok())
        .unwrap_or(0);
    files::ensure_space(&dir, declared, app.videos.min_free / 4)?;
    files::write_body(body, &dir.join(&name), limit).await?;
    Ok(StatusCode::NO_CONTENT)
}

#[derive(Deserialize)]
struct Complete {
    worker_id: String,
    analysis: Value,
    layout: Value,
    #[serde(default)]
    provenance: Value,
}

async fn complete(
    State(app): State<App>,
    Path(id): Path<String>,
    Json(body): Json<Complete>,
) -> ApiResult<Json<Value>> {
    let job = owned(&app, &id, &body.worker_id).await?;
    if !app
        .videos
        .media_dir(&job.media_key)
        .join("processed.mp4")
        .is_file()
    {
        return Err(ApiError::conflict(
            "Upload processed.mp4 before completing the job",
        ));
    }
    let parsed: stats::Analysis = serde_json::from_value(body.analysis.clone())
        .map_err(|_| ApiError::bad("Invalid analysis"))?;
    stats::validate(&parsed).map_err(ApiError::bad)?;
    let (summary, series) = stats::compute(app.settings, &parsed);
    let source = if job.reanalyze == 1 { "manual" } else { "auto" };
    let time = now();
    sqlx::query(
        "UPDATE video_jobs SET status = 'completed', stage = 'completed', progress = 1,
            finished_ms = ?, updated_ms = ?, lease_until_ms = NULL, worker_id = NULL,
            reanalyze = 0, error = NULL, duration_sec = ?, analysis = ?, summary = ?,
            series = ?, layout = ?, layout_source = ?, provenance = ?
         WHERE id = ? AND status = 'processing'",
    )
    .bind(time)
    .bind(time)
    .bind(parsed.duration_sec)
    .bind(body.analysis.to_string())
    .bind(summary.to_string())
    .bind(series.to_string())
    .bind(body.layout.to_string())
    .bind(source)
    .bind(json!({"source": job.origin, "worker": body.provenance}).to_string())
    .bind(&id)
    .execute(&app.db)
    .await?;
    Ok(Json(
        json!({"job_id": id, "status": "completed", "summary": summary}),
    ))
}

#[derive(Deserialize)]
struct Fail {
    worker_id: String,
    error: String,
    #[serde(default)]
    retryable: bool,
}

async fn fail(
    State(app): State<App>,
    Path(id): Path<String>,
    Json(body): Json<Fail>,
) -> ApiResult<Json<Value>> {
    let job = owned(&app, &id, &body.worker_id).await?;
    let message: String = body
        .error
        .chars()
        .filter(|c| !c.is_control())
        .take(500)
        .collect();
    let retry = body.retryable && job.attempts < app.videos.max_attempts;
    // A failed re-analysis keeps the previous completed results visible.
    let status = if retry {
        "queued"
    } else if job.summary.is_some() {
        "completed"
    } else {
        "failed"
    };
    sqlx::query(
        "UPDATE video_jobs SET status = ?, stage = ?, progress = ?, error = ?,
            worker_id = NULL, lease_until_ms = NULL, updated_ms = ?,
            finished_ms = CASE WHEN ? THEN finished_ms ELSE ? END,
            reanalyze = CASE WHEN ? THEN reanalyze ELSE 0 END
         WHERE id = ? AND status = 'processing'",
    )
    .bind(status)
    .bind(if retry { "retry_queued" } else { "failed" })
    .bind(if status == "completed" { 1.0 } else { 0.0 })
    .bind(&message)
    .bind(now())
    .bind(retry)
    .bind(now())
    .bind(retry)
    .bind(&id)
    .execute(&app.db)
    .await?;
    Ok(Json(json!({"job_id": id, "status": status})))
}

#[derive(Deserialize)]
struct Import {
    id: Option<String>,
    title: String,
    media_key: String,
    duration_sec: Option<f64>,
    recorded_at: Option<String>,
    analysis: Option<Value>,
    layout: Option<Value>,
    #[serde(default)]
    provenance: Value,
}

/// Registers already processed material (no inference). Idempotent by id.
async fn import(State(app): State<App>, Json(body): Json<Import>) -> ApiResult<Response> {
    let key = safe_id(&json!(body.media_key)).ok_or_else(|| ApiError::bad("Invalid media_key"))?;
    if !app.videos.media_dir(&key).join("processed.mp4").is_file() {
        return Err(ApiError::bad("media_key has no processed.mp4"));
    }
    let id = match &body.id {
        Some(id) => job_id(id).map_err(|_| ApiError::bad("id must be a UUID"))?,
        None => uuid::Uuid::new_v5(
            &uuid::Uuid::NAMESPACE_URL,
            format!("citylens-import:{key}").as_bytes(),
        ),
    };
    let title = files::display_title(Some(&format!("{}.x", body.title)))
        .ok_or_else(|| ApiError::bad("Invalid title"))?;
    let recorded = body
        .recorded_at
        .as_deref()
        .map(crate::parse_time)
        .transpose()?;
    let (summary, series, duration) = match &body.analysis {
        Some(value) => {
            let parsed: stats::Analysis = serde_json::from_value(value.clone())
                .map_err(|_| ApiError::bad("Invalid analysis"))?;
            stats::validate(&parsed).map_err(ApiError::bad)?;
            let (summary, series) = stats::compute(app.settings, &parsed);
            (
                Some(summary.to_string()),
                Some(series.to_string()),
                Some(parsed.duration_sec),
            )
        }
        None => (
            None,
            None,
            body.duration_sec.filter(|d| d.is_finite() && *d > 0.0),
        ),
    };
    let time = now();
    let created = recorded.unwrap_or(time);
    sqlx::query(
        "INSERT INTO video_jobs (id, origin, status, stage, progress, title, media_key,
            duration_sec, created_ms, updated_ms, finished_ms, analysis, summary, series,
            layout, layout_source, provenance, probe)
         VALUES (?1, 'import', 'completed', 'imported', 1, ?2, ?3, ?4, ?5, ?6, ?6, ?7, ?8, ?9,
            ?10, 'import', ?11, '{}')
         ON CONFLICT(id) DO UPDATE SET title = excluded.title, media_key = excluded.media_key,
            duration_sec = excluded.duration_sec, updated_ms = excluded.updated_ms,
            analysis = excluded.analysis, summary = excluded.summary, series = excluded.series,
            layout = excluded.layout, provenance = excluded.provenance
         WHERE video_jobs.origin = 'import'",
    )
    .bind(id.to_string())
    .bind(&title)
    .bind(&key)
    .bind(duration)
    .bind(created)
    .bind(time)
    .bind(body.analysis.as_ref().map(Value::to_string))
    .bind(summary)
    .bind(series)
    .bind(body.layout.as_ref().map(Value::to_string))
    .bind(json!({"source": "import", "detail": body.provenance}).to_string())
    .execute(&app.db)
    .await?;
    Ok((
        StatusCode::CREATED,
        Json(json!({"id": id.to_string(), "status": "completed", "media_key": key})),
    )
        .into_response())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn manual_layout_is_validated_and_normalised() {
        let body = json!({"zones": [{"id": "z1", "name": "Тротуар",
            "points": [[0.1, 0.5], [0.9, 0.5], [0.9, 0.9]]}],
            "lines": [{"id": "l1", "a": [0.2, 0.6], "b": [0.8, 0.6]}]});
        let layout = validate_layout(&body).unwrap();
        assert_eq!(layout["lines"][0]["zone_id"], json!("z1"));
        let outside = json!({"zones": [{"id": "z1", "points": [[0, 0], [2, 0], [1, 1]]}]});
        assert!(validate_layout(&outside).is_err());
        let traversal = json!({"zones": [{"id": "../x", "points": [[0, 0], [1, 0], [1, 1]]}]});
        assert!(validate_layout(&traversal).is_err());
    }
}
