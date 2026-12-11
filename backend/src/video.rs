use std::{
    io::ErrorKind,
    path::{Path as FsPath, PathBuf},
};

use axum::{
    body::Body,
    extract::{Path, Query, Request, State},
    http::{header, StatusCode},
    middleware,
    response::{IntoResponse, Response},
    routing::{get, post, put},
    Json, Router,
};
use futures_util::{stream, TryStreamExt};
use serde::Deserialize;
use serde_json::{json, Value};
use sqlx::Row;
use tokio::{
    fs,
    io::{AsyncReadExt, AsyncWriteExt},
};
use uuid::Uuid;

use crate::{authorize_write, integration, now, ApiError, ApiResult, App};

const VIDEO_LIMIT: usize = 128 * 1024 * 1024;
const LEASE_MS: i64 = 20 * 60 * 1000;

pub(crate) fn routes(app: App) -> Router<App> {
    let worker = Router::new()
        .route("/api/v1/video-worker/claim", post(claim))
        .route("/api/v1/video-worker/{id}/{lease}/input", get(input))
        .route("/api/v1/video-worker/{id}/{lease}/output", put(output))
        .route("/api/v1/video-worker/{id}/{lease}/finish", post(finish))
        .route_layer(middleware::from_fn_with_state(app, authorize_write));
    Router::new()
        .route("/api/v1/videos", get(archive).post(upload))
        .route("/api/v1/videos/{id}", get(status))
        .merge(worker)
}

pub(crate) fn media_root() -> PathBuf {
    std::env::var_os("CITYLENS_MEDIA_ROOT")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("media.local"))
}

fn sources() -> PathBuf {
    media_root().join(".uploads")
}

fn safe_id(id: &str) -> ApiResult<()> {
    if Uuid::parse_str(id).is_ok_and(|value| value.to_string() == id) {
        Ok(())
    } else {
        Err(ApiError::missing("Video job not found"))
    }
}

fn operator(app: &App, request: &Request, write: bool) -> ApiResult<()> {
    if app.mock {
        return Err(ApiError(StatusCode::FORBIDDEN, "MOCK is read-only".into()));
    }
    if if write {
        integration::operator_authenticated(app, request)
    } else {
        integration::session(app, request)
    } {
        Ok(())
    } else {
        Err(ApiError(
            StatusCode::UNAUTHORIZED,
            "Operator session required".into(),
        ))
    }
}

pub(crate) async fn store(body: Body, path: &FsPath, limit: usize) -> ApiResult<()> {
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(path)
        .await
        .map_err(|_| ApiError::internal())?;
    let result = async {
        let mut stream = body.into_data_stream();
        let mut size = 0;
        while let Some(bytes) = stream
            .try_next()
            .await
            .map_err(|_| ApiError::bad("Incomplete upload"))?
        {
            size += bytes.len();
            if size > limit {
                return Err(ApiError(
                    StatusCode::PAYLOAD_TOO_LARGE,
                    "Video exceeds upload limit".into(),
                ));
            }
            file.write_all(&bytes)
                .await
                .map_err(|_| ApiError::internal())?;
        }
        if size == 0 {
            return Err(ApiError::bad("Empty video"));
        }
        file.sync_all().await.map_err(|_| ApiError::internal())
    }
    .await;
    drop(file);
    if result.is_err() {
        let _ = fs::remove_file(path).await;
    }
    result
}

#[derive(Deserialize)]
struct Upload {
    name: String,
}

async fn upload(
    State(app): State<App>,
    Query(query): Query<Upload>,
    request: Request,
) -> ApiResult<impl IntoResponse> {
    operator(&app, &request, true)?;
    let name = query.name.trim();
    if name.is_empty()
        || name.len() > 255
        || name
            .chars()
            .any(|c| c.is_control() || matches!(c, '/' | '\\'))
    {
        return Err(ApiError::bad("Invalid video filename"));
    }
    fs::create_dir_all(sources())
        .await
        .map_err(|_| ApiError::internal())?;
    #[cfg(unix)]
    fs::set_permissions(sources(), unix_permissions(0o700))
        .await
        .map_err(|_| ApiError::internal())?;
    let expired: Vec<String> = sqlx::query_scalar(
        "DELETE FROM video_jobs WHERE status = 'receiving' AND created_ms < ? RETURNING id",
    )
    .bind(now() - LEASE_MS)
    .fetch_all(&app.db)
    .await?;
    for id in expired {
        let _ = fs::remove_file(sources().join(id)).await;
    }
    let id = Uuid::new_v4().to_string();
    let inserted = sqlx::query(
        "INSERT INTO video_jobs(id, name, created_ms, status)
         SELECT ?, ?, ?, 'receiving' WHERE (SELECT COUNT(*) FROM video_jobs WHERE status IN ('receiving','queued','processing')) < 12",
    ).bind(&id).bind(name).bind(now()).execute(&app.db).await?;
    if inserted.rows_affected() != 1 {
        return Err(ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Video queue is full".into(),
        ));
    }
    let source = sources().join(&id);
    if let Err(error) = store(request.into_body(), &source, VIDEO_LIMIT).await {
        sqlx::query("DELETE FROM video_jobs WHERE id = ?")
            .bind(&id)
            .execute(&app.db)
            .await?;
        return Err(error);
    }
    let updated = sqlx::query(
        "UPDATE video_jobs SET status = 'queued' WHERE id = ? AND status = 'receiving'",
    )
    .bind(&id)
    .execute(&app.db)
    .await?;
    if updated.rows_affected() != 1 {
        let _ = fs::remove_file(source).await;
        return Err(ApiError::conflict("Upload expired"));
    }
    Ok((
        StatusCode::ACCEPTED,
        Json(json!({"id": id, "status": "queued"})),
    ))
}

fn job(row: sqlx::sqlite::SqliteRow) -> Value {
    let id: String = row.get("id");
    let status: String = row.get("status");
    let result: Option<String> = row.get("result");
    let error: Option<String> = row.get("error");
    json!({
        "id": id, "name": row.get::<String,_>("name"), "status": status, "created_at": crate::timestamp(row.get("created_ms")),
        "result": result.and_then(|value| serde_json::from_str::<Value>(&value).ok()),
        "error": error, "video": (status == "completed").then(|| format!("/media/{id}/processed.mp4")),
    })
}

#[cfg(unix)]
fn unix_permissions(mode: u32) -> std::fs::Permissions {
    use std::os::unix::fs::PermissionsExt;
    std::fs::Permissions::from_mode(mode)
}

async fn status(
    State(app): State<App>,
    Path(id): Path<String>,
    request: Request,
) -> ApiResult<Json<Value>> {
    operator(&app, &request, false)?;
    safe_id(&id)?;
    let row = sqlx::query("SELECT * FROM video_jobs WHERE id = ? AND status <> 'receiving'")
        .bind(id)
        .fetch_optional(&app.db)
        .await?
        .ok_or_else(|| ApiError::missing("Video job not found"))?;
    Ok(Json(job(row)))
}

async fn archive(State(app): State<App>, request: Request) -> ApiResult<Json<Vec<Value>>> {
    operator(&app, &request, false)?;
    let rows = sqlx::query(
        "SELECT * FROM video_jobs WHERE status <> 'receiving' ORDER BY created_ms DESC",
    )
    .fetch_all(&app.db)
    .await?;
    Ok(Json(rows.into_iter().map(job).collect()))
}

async fn claim(State(app): State<App>) -> ApiResult<Response> {
    let lease = Uuid::new_v4().to_string();
    let current = now();
    let row = sqlx::query(
        "UPDATE video_jobs SET status = 'processing', lease = ?, lease_until_ms = ?
         WHERE id = (SELECT id FROM video_jobs WHERE status = 'queued'
                      OR (status = 'processing' AND lease_until_ms < ?) ORDER BY created_ms LIMIT 1)
         AND NOT EXISTS (SELECT 1 FROM video_jobs WHERE status = 'processing' AND lease_until_ms >= ?)
         RETURNING id",
    ).bind(&lease).bind(current + LEASE_MS).bind(current).bind(current)
        .fetch_optional(&app.db).await?;
    Ok(match row {
        Some(row) => Json(json!({"id":row.get::<String,_>("id"), "lease":lease})).into_response(),
        None => StatusCode::NO_CONTENT.into_response(),
    })
}

async fn owns(app: &App, id: &str, lease: &str) -> ApiResult<()> {
    safe_id(id)?;
    safe_id(lease)?;
    if sqlx::query_scalar::<_, bool>(
        "SELECT EXISTS(SELECT 1 FROM video_jobs WHERE id = ? AND lease = ? AND status = 'processing' AND lease_until_ms >= ?)",
    ).bind(id).bind(lease).bind(now()).fetch_one(&app.db).await? {
        Ok(())
    } else {
        Err(ApiError::conflict("Video lease expired"))
    }
}

pub(crate) async fn serve_file(path: PathBuf, content_type: &'static str) -> ApiResult<Response> {
    let file = fs::File::open(path).await.map_err(|error| {
        if error.kind() == ErrorKind::NotFound {
            ApiError::missing("Media unavailable")
        } else {
            ApiError::internal()
        }
    })?;
    let length = file
        .metadata()
        .await
        .map_err(|_| ApiError::internal())?
        .len();
    let stream = stream::try_unfold(file, |mut file| async move {
        let mut bytes = vec![0; 65536];
        let count = file.read(&mut bytes).await?;
        bytes.truncate(count);
        Ok::<_, std::io::Error>((count != 0).then_some((bytes, file)))
    });
    Ok((
        [
            (header::CONTENT_TYPE, content_type.to_owned()),
            (header::CONTENT_LENGTH, length.to_string()),
            (header::CACHE_CONTROL, "no-store".to_owned()),
        ],
        Body::from_stream(stream),
    )
        .into_response())
}

async fn input(
    State(app): State<App>,
    Path((id, lease)): Path<(String, String)>,
) -> ApiResult<Response> {
    owns(&app, &id, &lease).await?;
    serve_file(sources().join(id), "application/octet-stream").await
}

async fn output(
    State(app): State<App>,
    Path((id, lease)): Path<(String, String)>,
    request: Request,
) -> ApiResult<StatusCode> {
    owns(&app, &id, &lease).await?;
    let directory = media_root().join(id);
    fs::create_dir_all(&directory)
        .await
        .map_err(|_| ApiError::internal())?;
    #[cfg(unix)]
    fs::set_permissions(&directory, unix_permissions(0o755))
        .await
        .map_err(|_| ApiError::internal())?;
    let temp = directory.join(format!(".{}", Uuid::new_v4()));
    store(request.into_body(), &temp, VIDEO_LIMIT).await?;
    let result = fs::rename(&temp, directory.join(format!(".{lease}"))).await;
    if result.is_err() {
        let _ = fs::remove_file(temp).await;
        return Err(ApiError::internal());
    }
    Ok(StatusCode::NO_CONTENT)
}

#[derive(Deserialize, serde::Serialize)]
struct Metrics {
    people_in_zone: Option<u64>,
    line_crossings: Option<u64>,
    flow_per_min: Option<f64>,
    visibility_percent: Option<f64>,
}

#[derive(Deserialize)]
#[serde(tag = "status", rename_all = "snake_case")]
enum Completion {
    Completed { result: Metrics },
    Failed,
    Queued,
}

async fn finish(
    State(app): State<App>,
    Path((id, lease)): Path<(String, String)>,
    Json(completion): Json<Completion>,
) -> ApiResult<StatusCode> {
    safe_id(&id)?;
    safe_id(&lease)?;
    let (status, result, error) = match completion {
        Completion::Completed { result } => {
            if result.flow_per_min.is_some_and(|v| v < 0.0)
                || result
                    .visibility_percent
                    .is_some_and(|v| !(0.0..=100.0).contains(&v))
            {
                return Err(ApiError::bad("Invalid video metrics"));
            }
            (
                "completed",
                Some(serde_json::to_string(&result).map_err(|_| ApiError::internal())?),
                None,
            )
        }
        Completion::Failed => ("failed", None, Some("Не удалось обработать видео")),
        Completion::Queued => ("queued", None, None),
    };
    let mut tx = app.db.begin().await?;
    let updated = sqlx::query(
        "UPDATE video_jobs SET status = ?, result = ?, error = ?, lease_until_ms = NULL
         WHERE id = ? AND lease = ? AND status = 'processing' AND lease_until_ms >= ?",
    )
    .bind(status)
    .bind(result)
    .bind(error)
    .bind(&id)
    .bind(&lease)
    .bind(now())
    .execute(&mut *tx)
    .await?;
    if updated.rows_affected() != 1 {
        let prior: Option<String> =
            sqlx::query_scalar("SELECT status FROM video_jobs WHERE id = ? AND lease = ?")
                .bind(id)
                .bind(lease)
                .fetch_optional(&mut *tx)
                .await?;
        return if prior.as_deref() == Some(status) {
            Ok(StatusCode::NO_CONTENT)
        } else {
            Err(ApiError::conflict("Video lease expired"))
        };
    }
    let directory = media_root().join(&id);
    if status == "completed" {
        let staged = directory.join(format!(".{lease}"));
        #[cfg(unix)]
        fs::set_permissions(&staged, unix_permissions(0o644))
            .await
            .map_err(|_| ApiError::internal())?;
        fs::rename(staged, directory.join("processed.mp4"))
            .await
            .map_err(|_| ApiError::internal())?;
    }
    if let Err(error) = tx.commit().await {
        if status == "completed" {
            let _ = fs::rename(
                directory.join("processed.mp4"),
                directory.join(format!(".{lease}")),
            )
            .await;
        }
        return Err(error.into());
    }
    if status != "queued" {
        let _ = fs::remove_file(sources().join(id)).await;
    }
    Ok(StatusCode::NO_CONTENT)
}
