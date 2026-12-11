//! SQLite access for video jobs and GPU workers.

use serde_json::{json, Value};
use sqlx::SqlitePool;

use super::files::Config;
use crate::{timestamp, ApiError, ApiResult};

pub(crate) const COLUMNS: &str = "id, origin, status, stage, progress, title, media_key, \
    size_bytes, probe, duration_sec, created_ms, updated_ms, started_ms, finished_ms, worker_id, \
    lease_until_ms, attempts, reanalyze, error, layout, layout_source, summary, provenance";

#[derive(sqlx::FromRow, Clone)]
pub(crate) struct Job {
    pub id: String,
    pub origin: String,
    pub status: String,
    pub stage: String,
    pub progress: f64,
    pub title: String,
    pub media_key: String,
    pub size_bytes: Option<i64>,
    pub probe: String,
    pub duration_sec: Option<f64>,
    pub created_ms: i64,
    pub updated_ms: i64,
    pub started_ms: Option<i64>,
    pub finished_ms: Option<i64>,
    pub worker_id: Option<String>,
    pub lease_until_ms: Option<i64>,
    pub attempts: i64,
    pub reanalyze: i64,
    pub error: Option<String>,
    pub layout: Option<String>,
    pub layout_source: Option<String>,
    pub summary: Option<String>,
    pub provenance: String,
}

fn parse(text: Option<&str>) -> Value {
    text.and_then(|t| serde_json::from_str(t).ok())
        .unwrap_or(Value::Null)
}

pub(crate) async fn find(db: &SqlitePool, id: &str) -> ApiResult<Job> {
    sqlx::query_as::<_, Job>(&format!("SELECT {COLUMNS} FROM video_jobs WHERE id = ?"))
        .bind(id)
        .fetch_optional(db)
        .await?
        .ok_or_else(|| ApiError::missing("Video not found"))
}

/// Returns processing jobs whose worker stopped renewing the lease to the queue, or fails
/// them after the configured number of attempts.
pub(crate) async fn expire_leases(db: &SqlitePool, config: &Config, now: i64) -> ApiResult<()> {
    sqlx::query(
        "UPDATE video_jobs SET
            status = CASE WHEN attempts >= ? AND summary IS NULL THEN 'failed'
                          WHEN attempts >= ? THEN 'completed' ELSE 'queued' END,
            stage = CASE WHEN attempts >= ? THEN 'worker_lost' ELSE 'requeued' END,
            error = CASE WHEN attempts >= ?
                         THEN 'GPU-worker перестал отвечать во время обработки' ELSE error END,
            progress = CASE WHEN attempts >= ? AND summary IS NOT NULL THEN 1 ELSE 0 END,
            reanalyze = CASE WHEN attempts >= ? THEN 0 ELSE reanalyze END,
            worker_id = NULL, lease_until_ms = NULL, updated_ms = ?
         WHERE status = 'processing' AND lease_until_ms < ?",
    )
    .bind(config.max_attempts)
    .bind(config.max_attempts)
    .bind(config.max_attempts)
    .bind(config.max_attempts)
    .bind(config.max_attempts)
    .bind(config.max_attempts)
    .bind(now)
    .bind(now)
    .execute(db)
    .await?;
    Ok(())
}

pub(crate) struct Workers {
    pub gpu_online: i64,
    pub online: i64,
}

pub(crate) async fn workers(db: &SqlitePool, config: &Config, now: i64) -> ApiResult<Workers> {
    let (online, gpu_online): (i64, i64) = sqlx::query_as(
        "SELECT COUNT(*), COALESCE(SUM(gpu_available), 0) FROM video_workers
         WHERE last_seen_ms >= ?",
    )
    .bind(now - config.worker_stale_ms)
    .fetch_one(db)
    .await?;
    Ok(Workers { gpu_online, online })
}

async fn queue_state(db: &SqlitePool, config: &Config, job: &Job, now: i64) -> ApiResult<Value> {
    let (ahead,): (i64,) = sqlx::query_as(
        "SELECT COUNT(*) FROM video_jobs WHERE status = 'queued' AND created_ms < ?",
    )
    .bind(job.created_ms)
    .fetch_one(db)
    .await?;
    let (active,): (i64,) =
        sqlx::query_as("SELECT COUNT(*) FROM video_jobs WHERE status = 'processing'")
            .fetch_one(db)
            .await?;
    let workers = workers(db, config, now).await?;
    let (code, reason) = if workers.gpu_online == 0 {
        if workers.online == 0 {
            (
                "gpu_worker_offline",
                "GPU-worker не подключён: задача ждёт вычислительный узел",
            )
        } else {
            (
                "gpu_unavailable",
                "GPU на вычислительном узле недоступна: задача остаётся в очереди",
            )
        }
    } else if active > 0 {
        ("gpu_busy", "GPU занята другим архивным заданием")
    } else if ahead > 0 {
        ("queued_behind", "Задача ждёт своей очереди")
    } else {
        (
            "waiting_claim",
            "Задача будет взята GPU-worker в ближайшие секунды",
        )
    };
    Ok(
        json!({"position": ahead + 1, "reason_code": code, "reason": reason,
        "gpu_workers_online": workers.gpu_online, "workers_online": workers.online}),
    )
}

fn media(config: &Config, key: &str) -> Value {
    let dir = config.media_dir(key);
    let url = |file: &str| {
        dir.join(file)
            .is_file()
            .then(|| format!("/media/{key}/{file}"))
    };
    json!({"video": url("processed.mp4"), "preview": url("preview.jpg")})
}

/// Public representation of a job; `detail` adds layout and provenance.
pub(crate) async fn view(
    db: &SqlitePool,
    config: &Config,
    job: &Job,
    now: i64,
    detail: bool,
) -> ApiResult<Value> {
    let time = |ms: Option<i64>| ms.map(timestamp);
    let summary = parse(job.summary.as_deref());
    let mut value = json!({
        "id": job.id, "job_id": job.id, "origin": job.origin, "status": job.status,
        "stage": job.stage, "progress": job.progress, "title": job.title,
        "created_at": timestamp(job.created_ms), "updated_at": timestamp(job.updated_ms),
        "started_at": time(job.started_ms), "finished_at": time(job.finished_ms),
        "lease_until": time(job.lease_until_ms),
        "duration_sec": job.duration_sec, "size_bytes": job.size_bytes,
        "probe": parse(Some(&job.probe)), "error": job.error, "attempts": job.attempts,
        "reanalysis": job.reanalyze == 1, "layout_source": job.layout_source,
        "media": media(config, &job.media_key),
        "headline": summary.get("headline").cloned().unwrap_or(Value::Null),
        "observed_duration_sec": summary.get("observed_duration_sec").cloned().unwrap_or(Value::Null),
        "queue": Value::Null,
    });
    if job.status == "queued" {
        value["queue"] = queue_state(db, config, job, now).await?;
    }
    if detail {
        value["summary"] = summary;
        value["layout"] = parse(job.layout.as_deref());
        value["provenance"] = parse(Some(&job.provenance));
        value["editable_layout"] = json!(job.origin == "upload");
    }
    Ok(value)
}

pub(crate) async fn series(db: &SqlitePool, id: &str) -> ApiResult<Value> {
    let row: Option<(Option<String>,)> =
        sqlx::query_as("SELECT series FROM video_jobs WHERE id = ?")
            .bind(id)
            .fetch_optional(db)
            .await?;
    Ok(row.map_or(Value::Null, |(s,)| parse(s.as_deref())))
}
