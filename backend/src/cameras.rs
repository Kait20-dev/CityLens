use axum::{
    extract::{Path, State},
    http::StatusCode,
    Json,
};
use serde_json::{json, Value};
use sqlx::{Sqlite, Transaction};
use uuid::Uuid;

use crate::{decode, field, worker_online, ApiError, ApiResult, App};

type CameraRow = (String, Option<i64>);

async fn find(app: &App, id: &str) -> ApiResult<CameraRow> {
    sqlx::query_as(
        "SELECT cameras.payload, workers.last_seen_ms FROM cameras
         LEFT JOIN workers ON workers.id = cameras.worker_id WHERE cameras.id = ?",
    )
    .bind(id)
    .fetch_optional(&app.db)
    .await?
    .ok_or_else(|| ApiError::missing("Camera not found"))
}

fn public(app: &App, row: CameraRow) -> ApiResult<Value> {
    let (body, seen) = row;
    let camera = decode(&body)?;
    let status = match seen {
        _ if camera["enabled"] == false => "disabled",
        Some(seen) if worker_online(seen, app.clock(), app.settings) => "online",
        Some(_) => "offline",
        None => "unknown",
    };
    Ok(json!({
        "id": camera["id"], "name": camera["name"], "location": camera["location"],
        "source": {"type": camera["source"]["type"]}, "enabled": camera["enabled"],
        "target_fps": camera["target_fps"], "adaptive_fps": camera["adaptive_fps"],
        "worker_id": camera["worker_id"], "status": status
    }))
}

pub(crate) async fn list(State(app): State<App>) -> ApiResult<Json<Vec<Value>>> {
    let rows = sqlx::query_as(
        "SELECT cameras.payload, workers.last_seen_ms FROM cameras
         LEFT JOIN workers ON workers.id = cameras.worker_id ORDER BY cameras.id",
    )
    .fetch_all(&app.db)
    .await?;
    rows.into_iter()
        .map(|row| public(&app, row))
        .collect::<ApiResult<Vec<_>>>()
        .map(Json)
}

pub(crate) async fn get(State(app): State<App>, Path(id): Path<String>) -> ApiResult<Json<Value>> {
    Ok(Json(public(&app, find(&app, &id).await?)?))
}

pub(crate) async fn require_camera(app: &App, id: &str) -> ApiResult<()> {
    find(app, id).await.map(|_| ())
}

pub(crate) async fn available(app: &App, id: &str) -> ApiResult<bool> {
    let (payload, seen) = find(app, id).await?;
    Ok(decode(&payload)?["enabled"] == true
        && seen.is_none_or(|seen| worker_online(seen, app.clock(), app.settings)))
}

pub(crate) async fn create(
    State(app): State<App>,
    Json(mut camera): Json<Value>,
) -> ApiResult<(StatusCode, Json<Value>)> {
    app.schema.check("camera_create", &camera)?;
    if camera.get("id").is_none() {
        camera["id"] = json!(Uuid::new_v4().to_string());
    }
    let id = field(&camera, "id");
    sqlx::query("INSERT INTO cameras (id, worker_id, payload) VALUES (?, ?, ?)")
        .bind(id)
        .bind(camera["worker_id"].as_str())
        .bind(camera.to_string())
        .execute(&app.db)
        .await?;
    Ok((
        StatusCode::CREATED,
        Json(public(&app, find(&app, id).await?)?),
    ))
}

pub(crate) async fn patch(
    State(app): State<App>,
    Path(id): Path<String>,
    Json(patch): Json<Value>,
) -> ApiResult<Json<Value>> {
    app.schema.check("camera_patch", &patch)?;
    let mut tx = app.db.begin_with("BEGIN IMMEDIATE").await?;
    let payload: String = sqlx::query_scalar("SELECT payload FROM cameras WHERE id = ?")
        .bind(&id)
        .fetch_optional(&mut *tx)
        .await?
        .ok_or_else(|| ApiError::missing("Camera not found"))?;
    let mut camera = decode(&payload)?;
    let fields = camera.as_object_mut().ok_or_else(ApiError::internal)?;
    for (key, value) in patch.as_object().expect("validated patch") {
        if key == "calibration" && value.is_null() {
            fields.remove(key);
        } else {
            fields.insert(key.clone(), value.clone());
        }
    }
    app.schema.check("camera", &camera)?;
    sqlx::query("UPDATE cameras SET worker_id = ?, payload = ? WHERE id = ?")
        .bind(camera["worker_id"].as_str())
        .bind(camera.to_string())
        .bind(&id)
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    get(State(app), Path(id)).await
}

pub(crate) async fn delete(
    State(app): State<App>,
    Path(id): Path<String>,
) -> ApiResult<StatusCode> {
    let rows = sqlx::query("DELETE FROM cameras WHERE id = ?")
        .bind(&id)
        .execute(&app.db)
        .await?
        .rows_affected();
    if rows == 0 {
        return Err(ApiError::missing("Camera not found"));
    }
    Ok(StatusCode::NO_CONTENT)
}

async fn read_zones(tx: &mut Transaction<'_, Sqlite>, id: &str) -> ApiResult<Vec<Value>> {
    let rows: Vec<String> = sqlx::query_scalar(
        "SELECT payload FROM zones WHERE camera_id = ? AND configured = 1 ORDER BY id",
    )
    .bind(id)
    .fetch_all(&mut **tx)
    .await?;
    rows.iter().map(|row| decode(row)).collect()
}

async fn config_camera(tx: &mut Transaction<'_, Sqlite>, id: &str) -> ApiResult<Value> {
    let payload: String = sqlx::query_scalar("SELECT payload FROM cameras WHERE id = ?")
        .bind(id)
        .fetch_optional(&mut **tx)
        .await?
        .ok_or_else(|| ApiError::missing("Camera not found"))?;
    decode(&payload)
}

pub(crate) async fn zones(
    State(app): State<App>,
    Path(id): Path<String>,
) -> ApiResult<Json<Vec<Value>>> {
    let mut tx = app.db.begin().await?;
    config_camera(&mut tx, &id).await?;
    Ok(Json(read_zones(&mut tx, &id).await?))
}

pub(crate) async fn put_zones(
    State(app): State<App>,
    Path(id): Path<String>,
    Json(zones): Json<Vec<Value>>,
) -> ApiResult<Json<Vec<Value>>> {
    let mut identifiers = std::collections::HashSet::new();
    for zone in &zones {
        app.schema.check("zone", zone)?;
        if field(zone, "camera_id") != id || !identifiers.insert(field(zone, "id")) {
            return Err(ApiError::bad(
                "Zones must match camera_id and have distinct ids",
            ));
        }
    }
    let mut tx = app.db.begin_with("BEGIN IMMEDIATE").await?;
    config_camera(&mut tx, &id).await?;
    sqlx::query("UPDATE zones SET configured = 0 WHERE camera_id = ?")
        .bind(&id)
        .execute(&mut *tx)
        .await?;
    for zone in &zones {
        let changed = sqlx::query(
            "INSERT INTO zones (camera_id, id, payload) VALUES (?, ?, ?)
             ON CONFLICT(camera_id, id) DO UPDATE SET payload = excluded.payload, configured = 1
             WHERE json_extract(zones.payload, '$.type') = json_extract(excluded.payload, '$.type')",
        )
        .bind(&id).bind(field(zone, "id")).bind(zone.to_string())
        .execute(&mut *tx).await?.rows_affected();
        if changed == 0 {
            return Err(ApiError::conflict("A zone id cannot change type"));
        }
    }
    tx.commit().await?;
    Ok(Json(zones))
}

pub(crate) async fn engine_config(
    State(app): State<App>,
    Path(id): Path<String>,
) -> ApiResult<Json<Value>> {
    let mut tx = app.db.begin().await?;
    let camera = config_camera(&mut tx, &id).await?;
    let zones = read_zones(&mut tx, &id).await?;
    Ok(Json(json!({"camera": camera, "zones": zones})))
}
