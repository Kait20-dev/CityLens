use axum::{
    extract::{Path, State},
    http::StatusCode,
    Json,
};
use serde_json::{json, Value};
use sqlx::{Sqlite, Transaction};

use crate::{
    cameras, decode, field, now, parse_time, timestamp, worker_online, ApiError, ApiResult, App,
};

type Tx = Transaction<'static, Sqlite>;

async fn camera_for_ingest(app: &App, body: &Value) -> ApiResult<Tx> {
    let mut tx = app.db.begin_with("BEGIN IMMEDIATE").await?;
    let camera: String = sqlx::query_scalar("SELECT payload FROM cameras WHERE id = ?")
        .bind(field(body, "camera_id"))
        .fetch_optional(&mut *tx)
        .await?
        .ok_or_else(|| ApiError::missing("Camera not found"))?;
    let camera = decode(&camera)?;
    let assigned = camera["worker_id"].as_str();
    if assigned != body["worker_id"].as_str() {
        return Err(ApiError::conflict(
            "Worker does not match camera assignment",
        ));
    }
    if camera["enabled"] == false {
        return Err(ApiError::conflict("Camera is disabled"));
    }
    Ok(tx)
}

async fn zone_type(tx: &mut Tx, camera: &str, zone: &str) -> ApiResult<String> {
    let payload: String = sqlx::query_scalar(
        "SELECT payload FROM zones WHERE camera_id = ? AND id = ? AND configured = 1",
    )
    .bind(camera)
    .bind(zone)
    .fetch_optional(&mut **tx)
    .await?
    .ok_or_else(|| ApiError::missing("Zone not found"))?;
    let value = decode(&payload)?;
    if value["enabled"] == false {
        return Err(ApiError::conflict("Zone is disabled"));
    }
    Ok(field(&value, "type").to_owned())
}

pub(crate) async fn register_worker(
    State(app): State<App>,
    Json(body): Json<Value>,
) -> ApiResult<StatusCode> {
    app.schema.check("worker", &body)?;
    let id = field(&body, "worker_id");
    sqlx::query(
        "INSERT INTO workers (id, execution_provider, inference_fps, last_seen_ms) VALUES (?, ?, ?, ?)
         ON CONFLICT(id) DO UPDATE SET execution_provider = excluded.execution_provider,
         inference_fps = excluded.inference_fps, last_seen_ms = MAX(workers.last_seen_ms, excluded.last_seen_ms)",
    )
    .bind(id).bind(field(&body, "execution_provider")).bind(body["inference_fps"].as_f64())
    .bind(now()).execute(&app.db).await?;
    Ok(StatusCode::NO_CONTENT)
}

pub(crate) async fn heartbeat(
    State(app): State<App>,
    Path(id): Path<String>,
    Json(body): Json<Value>,
) -> ApiResult<StatusCode> {
    app.schema.check("worker", &body)?;
    if id != field(&body, "worker_id") {
        return Err(ApiError::bad("worker_id must match the path"));
    }
    let rows = sqlx::query(
        "UPDATE workers SET execution_provider = ?, inference_fps = ?, last_seen_ms = MAX(last_seen_ms, ?) WHERE id = ?",
    )
    .bind(field(&body, "execution_provider")).bind(body["inference_fps"].as_f64())
    .bind(now()).bind(id).execute(&app.db).await?.rows_affected();
    if rows == 0 {
        return Err(ApiError::missing("Worker not found"));
    }
    Ok(StatusCode::NO_CONTENT)
}

pub(crate) async fn workers(State(app): State<App>) -> ApiResult<Json<Vec<Value>>> {
    let mut tx = app.db.begin().await?;
    let rows: Vec<(String, String, Option<f64>, i64)> = sqlx::query_as(
        "SELECT id, execution_provider, inference_fps, last_seen_ms FROM workers ORDER BY id",
    )
    .fetch_all(&mut *tx)
    .await?;
    let mut workers = Vec::new();
    let current = app.clock();
    for (id, provider, fps, seen) in rows {
        let cameras: Vec<String> =
            sqlx::query_scalar("SELECT id FROM cameras WHERE worker_id = ? ORDER BY id")
                .bind(&id)
                .fetch_all(&mut *tx)
                .await?;
        let status = if worker_online(seen, current, app.settings) {
            "online"
        } else {
            "offline"
        };
        workers.push(
            json!({"worker_id":id, "execution_provider":provider, "inference_fps":fps,
            "last_seen_at":timestamp(seen), "status":status, "camera_ids":cameras}),
        );
    }
    Ok(Json(workers))
}

pub(crate) async fn event(
    State(app): State<App>,
    Json(body): Json<Value>,
) -> ApiResult<StatusCode> {
    app.schema.check("event", &body)?;
    let event_id = field(&body, "event_id");
    // Previously accepted retries succeed even after the assignment has changed.
    let previous: Option<String> = sqlx::query_scalar("SELECT payload FROM events WHERE id = ?")
        .bind(event_id)
        .fetch_optional(&app.db)
        .await?;
    if let Some(previous) = previous {
        return repeated(&previous, &body);
    }
    let ms = parse_time(field(&body, "timestamp"))?;
    let mut tx = camera_for_ingest(&app, &body).await?;
    let camera = field(&body, "camera_id");
    let zone = field(&body, "zone_id");
    let kind = zone_type(&mut tx, camera, zone).await?;
    if (field(&body, "type") == "line_crossing") != (kind == "line") {
        return Err(ApiError::bad("Event type is incompatible with zone type"));
    }
    let changed =
        sqlx::query("INSERT INTO events VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING")
            .bind(event_id)
            .bind(camera)
            .bind(zone)
            .bind(ms)
            .bind(now())
            .bind(body.to_string())
            .execute(&mut *tx)
            .await?
            .rows_affected();
    if changed == 0 {
        let previous: String = sqlx::query_scalar("SELECT payload FROM events WHERE id = ?")
            .bind(event_id)
            .fetch_one(&mut *tx)
            .await?;
        return repeated(&previous, &body);
    }
    tx.commit().await?;
    Ok(StatusCode::NO_CONTENT)
}

fn repeated(previous: &str, body: &Value) -> ApiResult<StatusCode> {
    if decode(previous)? != *body {
        return Err(ApiError::conflict(
            "Identifier already used with a different payload",
        ));
    }
    Ok(StatusCode::NO_CONTENT)
}

pub(crate) async fn telemetry(
    State(app): State<App>,
    Json(body): Json<Value>,
) -> ApiResult<StatusCode> {
    app.schema.check("telemetry", &body)?;
    let mut visibility = body["visibility"].clone();
    if visibility["camera_id"] != body["camera_id"]
        || visibility
            .get("worker_id")
            .is_some_and(|id| id != &body["worker_id"])
        || visibility
            .get("session_id")
            .is_some_and(|id| id != &body["session_id"])
    {
        return Err(ApiError::bad(
            "Telemetry and visibility references must match",
        ));
    }
    if let Some(worker) = body.get("worker_id") {
        visibility["worker_id"] = worker.clone();
    }
    visibility["session_id"] = body["session_id"].clone();
    let sequence = body["sequence"]
        .as_i64()
        .ok_or_else(|| ApiError::bad("Invalid sequence"))?;
    let ms = parse_time(field(&body, "timestamp"))?;
    let seen = now();
    let mut tx = camera_for_ingest(&app, &body).await?;
    let changed =
        sqlx::query("INSERT INTO telemetry VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING")
            .bind(field(&body, "camera_id"))
            .bind(field(&body, "session_id"))
            .bind(sequence)
            .bind(ms)
            .bind(seen)
            .bind(body.to_string())
            .execute(&mut *tx)
            .await?
            .rows_affected();
    if changed > 0 {
        insert_visibility(&mut tx, &visibility, seen).await?;
    }
    tx.commit().await?;
    Ok(StatusCode::NO_CONTENT)
}

async fn insert_visibility(tx: &mut Tx, body: &Value, seen: i64) -> ApiResult<()> {
    sqlx::query("INSERT INTO visibility (camera_id, timestamp_ms, received_ms, payload) VALUES (?, ?, ?, ?)")
        .bind(field(body, "camera_id")).bind(parse_time(field(body, "timestamp"))?)
        .bind(seen).bind(body.to_string()).execute(&mut **tx).await?;
    Ok(())
}

pub(crate) async fn visibility(
    State(app): State<App>,
    Json(body): Json<Value>,
) -> ApiResult<StatusCode> {
    app.schema.check("visibility", &body)?;
    let mut tx = camera_for_ingest(&app, &body).await?;
    insert_visibility(&mut tx, &body, now()).await?;
    tx.commit().await?;
    Ok(StatusCode::NO_CONTENT)
}

pub(crate) async fn occupancy(
    State(app): State<App>,
    Json(body): Json<Value>,
) -> ApiResult<StatusCode> {
    app.schema.check("occupancy", &body)?;
    if (body["data_quality"] == "unavailable") != body["people_count"].is_null() {
        return Err(ApiError::bad(
            "Unavailable observations require a null count",
        ));
    }
    if !body["people_count"].is_null() && body["people_count"].as_i64().is_none() {
        return Err(ApiError::bad(
            "people_count must be a non-negative SQLite integer",
        ));
    }
    let ms = parse_time(field(&body, "timestamp"))?;
    let duration = (body["observed_duration_sec"]
        .as_f64()
        .expect("validated number")
        * 1000.0)
        .round() as i64;
    let mut tx = camera_for_ingest(&app, &body).await?;
    let camera = field(&body, "camera_id");
    let zone = field(&body, "zone_id");
    if zone_type(&mut tx, camera, zone).await? != "polygon" {
        return Err(ApiError::bad("Occupancy requires a polygon zone"));
    }
    sqlx::query("INSERT INTO occupancy VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING")
        .bind(camera)
        .bind(zone)
        .bind(field(&body, "session_id"))
        .bind(ms)
        .bind(ms - duration)
        .bind(now())
        .bind(body.to_string())
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok(StatusCode::NO_CONTENT)
}

pub(crate) async fn geometry(
    State(app): State<App>,
    Json(body): Json<Value>,
) -> ApiResult<StatusCode> {
    app.schema.check("geometry", &body)?;
    if body["uncertainty"]["relative_min"].as_f64() > body["uncertainty"]["relative_max"].as_f64() {
        return Err(ApiError::bad("Invalid uncertainty range"));
    }
    let ms = parse_time(field(&body, "timestamp"))?;
    let mut tx = camera_for_ingest(&app, &body).await?;
    let camera = field(&body, "camera_id");
    let zone = field(&body, "zone_id");
    if zone_type(&mut tx, camera, zone).await? != "polygon" {
        return Err(ApiError::bad("Geometry requires a polygon zone"));
    }
    if let Some(lines) = body["counting_zone_ids"].as_array() {
        for line in lines {
            if zone_type(&mut tx, camera, line.as_str().expect("validated line id")).await?
                != "line"
            {
                return Err(ApiError::bad("Counting zone must be a line"));
            }
        }
    }
    let version = body["version"]
        .as_i64()
        .ok_or_else(|| ApiError::bad("Invalid version"))?;
    let changed =
        sqlx::query("INSERT INTO geometry VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING")
            .bind(camera)
            .bind(zone)
            .bind(version)
            .bind(ms)
            .bind(now())
            .bind(body.to_string())
            .execute(&mut *tx)
            .await?
            .rows_affected();
    if changed == 0 {
        let previous: String = sqlx::query_scalar(
            "SELECT payload FROM geometry WHERE camera_id = ? AND zone_id = ? AND version = ?",
        )
        .bind(camera)
        .bind(zone)
        .bind(version)
        .fetch_one(&mut *tx)
        .await?;
        return repeated(&previous, &body);
    }
    tx.commit().await?;
    Ok(StatusCode::NO_CONTENT)
}

pub(crate) async fn latest_telemetry(
    State(app): State<App>,
    Path(id): Path<String>,
) -> ApiResult<Json<Value>> {
    cameras::require_camera(&app, &id).await?;
    let row: Option<(String, i64)> = sqlx::query_as(
        "SELECT payload, received_ms FROM telemetry WHERE camera_id = ?
         ORDER BY timestamp_ms DESC, received_ms DESC, sequence DESC, session_id DESC LIMIT 1",
    )
    .bind(id)
    .fetch_optional(&app.db)
    .await?;
    Ok(Json(received(row)?))
}

pub(crate) async fn latest_visibility(
    State(app): State<App>,
    Path(id): Path<String>,
) -> ApiResult<Json<Value>> {
    let available = cameras::available(&app, &id).await?;
    let row: Option<(String, i64)> = sqlx::query_as(
        "SELECT payload, received_ms FROM visibility WHERE camera_id = ?
         ORDER BY timestamp_ms DESC, received_ms DESC, id DESC LIMIT 1",
    )
    .bind(&id)
    .fetch_optional(&app.db)
    .await?;
    let mut value = received(row)?;
    if !available {
        let updated_at = value.get("timestamp").cloned().unwrap_or(Value::Null);
        let received_at = value.get("received_at").cloned().unwrap_or(Value::Null);
        value = json!({"camera_id":id, "timestamp":updated_at, "received_at":received_at,
            "status":"offline", "coverage":null, "issues":[], "blind_zones":[]});
    }
    Ok(Json(value))
}

pub(crate) fn received(row: Option<(String, i64)>) -> ApiResult<Value> {
    match row {
        None => Ok(Value::Null),
        Some((body, ms)) => {
            let mut value = decode(&body)?;
            value["received_at"] = json!(timestamp(ms));
            Ok(value)
        }
    }
}
