use std::path::PathBuf;

use axum::{
    body::{to_bytes, Body},
    http::{Method, Request, StatusCode},
    Router,
};
use citylens_backend::{open_pool, router, Settings};
use serde_json::{json, Value};
use tower::ServiceExt;
use uuid::Uuid;

const TOKEN: &str = "test-service-token";
const START: &str = "2026-01-01T10:00:00Z";
const END: &str = "2026-01-01T10:02:00Z";

struct Database(PathBuf);

impl Database {
    fn new() -> Self {
        Self(std::env::temp_dir().join(format!("citylens-test-{}.sqlite", Uuid::new_v4())))
    }

    fn url(&self) -> String {
        format!("sqlite://{}", self.0.display())
    }
}

impl Drop for Database {
    fn drop(&mut self) {
        for suffix in ["", "-shm", "-wal"] {
            let _ = std::fs::remove_file(format!("{}{suffix}", self.0.display()));
        }
    }
}

async fn call(
    app: &Router,
    method: Method,
    path: &str,
    body: Value,
    authorized: bool,
) -> (StatusCode, Value) {
    let mut request = Request::builder()
        .method(method)
        .uri(path)
        .header("content-type", "application/json");
    if authorized {
        request = request.header("authorization", format!("Bearer {TOKEN}"));
    }
    let response = app
        .clone()
        .oneshot(request.body(Body::from(body.to_string())).unwrap())
        .await
        .unwrap();
    let status = response.status();
    let bytes = to_bytes(response.into_body(), 1024 * 1024).await.unwrap();
    (
        status,
        serde_json::from_slice(&bytes).unwrap_or_else(|_| {
            if bytes.is_empty() {
                Value::Null
            } else {
                json!(String::from_utf8_lossy(&bytes))
            }
        }),
    )
}

async fn get(app: &Router, path: &str) -> Value {
    let (status, body) = call(app, Method::GET, path, Value::Null, false).await;
    assert_eq!(status, StatusCode::OK, "{path}: {body}");
    body
}

async fn write(app: &Router, path: &str, body: Value, expected: StatusCode) {
    let (status, response) = call(app, Method::POST, path, body, true).await;
    assert_eq!(status, expected, "{path}: {response}");
}

fn worker(id: &str) -> Value {
    json!({"worker_id":id,"execution_provider":"CUDA","inference_fps":8.0})
}

async fn setup_camera(app: &Router, id: &str, worker_id: &str) {
    write(app, "/api/v1/cameras", json!({
        "id":id,"name":id,"enabled":true,"target_fps":5,"adaptive_fps":true,"location":null,
        "worker_id":worker_id,"source":{"type":"rtsp","uri":"rtsp://user:secret@example.invalid/video"},
        "calibration":{"private_key":"camera-secret"}
    }), StatusCode::CREATED).await;
    let (status, response) = call(
        app,
        Method::PUT,
        &format!("/api/v1/cameras/{id}/zones"),
        json!([
            {"id":"line","camera_id":id,"name":"line","enabled":true,"type":"line",
             "points":[{"x":0.2,"y":0.1},{"x":0.2,"y":0.9}]},
            {"id":"polygon","camera_id":id,"name":"polygon","enabled":true,"type":"polygon",
             "points":polygon()}
        ]),
        true,
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{response}");
}

fn polygon() -> Value {
    json!([{"x":0.1,"y":0.2},{"x":0.7,"y":0.5},{"x":0.6,"y":0.8}])
}

fn event(id: &str, camera: &str, worker: &str) -> Value {
    json!({"event_id":id,"camera_id":camera,"zone_id":"line","worker_id":worker,
        "session_id":"session","timestamp":"2026-01-01T10:00:10Z","source_time_ms":10000,
        "type":"line_crossing","track_id":"track","object_class":"person",
        "direction":"forward","confidence":0.9,"data_quality":"valid"})
}

fn occupancy(camera: &str, worker: &str, second: u32, duration: u32, count: u32) -> Value {
    json!({"camera_id":camera,"zone_id":"polygon","worker_id":worker,"session_id":"session",
        "timestamp":format!("2026-01-01T10:00:{second:02}Z"),"source_time_ms":second * 1000,
        "observed_duration_sec":duration,"people_count":count,"data_quality":"valid","coverage":0.9})
}

fn geometry(camera: &str, worker: &str) -> Value {
    json!({"camera_id":camera,"zone_id":"polygon","worker_id":worker,"timestamp":START,
        "space_type":"sidewalk","polygon":polygon(),"length_m":10,"width_m":2,"area_m2":20,
        "method":"calibrated","version":1,"data_quality":"valid","confidence":0.9,"counting_zone_ids":["line"]})
}

#[tokio::test]
async fn migrated_storage_and_health() {
    let db = Database::new();
    let pool = open_pool(&db.url()).await.unwrap();
    assert_eq!(
        sqlx::query_scalar::<_, String>("PRAGMA journal_mode")
            .fetch_one(&pool)
            .await
            .unwrap(),
        "wal"
    );
    assert_eq!(
        sqlx::query_scalar::<_, i64>("PRAGMA foreign_keys")
            .fetch_one(&pool)
            .await
            .unwrap(),
        1
    );
    assert_eq!(
        sqlx::query_scalar::<_, i64>("PRAGMA busy_timeout")
            .fetch_one(&pool)
            .await
            .unwrap(),
        5000
    );
    assert_eq!(
        sqlx::query_scalar::<_, i64>("SELECT count(*) FROM _sqlx_migrations WHERE success=1")
            .fetch_one(&pool)
            .await
            .unwrap(),
        1
    );
    pool.close().await;
    let app = router(&db.url(), false, TOKEN.into(), Settings::default())
        .await
        .unwrap();
    assert_eq!(
        get(&app, "/health").await,
        json!({"status":"ok","stage":"mvp"})
    );
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn five_cameras_can_ingest_concurrently_and_event_retries_count_once() {
    let db = Database::new();
    let app = router(&db.url(), false, TOKEN.into(), Settings::default())
        .await
        .unwrap();
    for id in ["worker-a", "worker-b", "worker-c"] {
        write(&app, "/api/v1/workers", worker(id), StatusCode::NO_CONTENT).await;
    }
    let mut tasks = tokio::task::JoinSet::new();
    for i in 0..5 {
        let app = app.clone();
        tasks.spawn(async move {
            let camera = format!("cam-{i}");
            let worker = ["worker-a", "worker-b", "worker-c"][i % 3];
            setup_camera(&app, &camera, worker).await;
            let event = event(&format!("event-{i}"), &camera, worker);
            tokio::join!(
                write(
                    &app,
                    "/api/v1/ingest/events",
                    event.clone(),
                    StatusCode::NO_CONTENT
                ),
                write(
                    &app,
                    "/api/v1/ingest/events",
                    event.clone(),
                    StatusCode::NO_CONTENT
                ),
                write(
                    &app,
                    "/api/v1/ingest/occupancy",
                    occupancy(&camera, worker, 30, 30, 8),
                    StatusCode::NO_CONTENT
                ),
            );
            let mut changed = event.clone();
            changed["confidence"] = json!(0.8);
            write(&app, "/api/v1/ingest/events", changed, StatusCode::CONFLICT).await;
            let stats = get(
                &app,
                &format!(
                    "/api/v1/cameras/{camera}/stats?interval_start={START}&interval_end={END}"
                ),
            )
            .await;
            assert_eq!(stats[0]["counts"]["person"], 1);
            assert_eq!(stats[0]["observed_duration_sec"], 30.0);
        });
    }
    while let Some(task) = tasks.join_next().await {
        task.unwrap();
    }
    let restarted = router(&db.url(), false, TOKEN.into(), Settings::default())
        .await
        .unwrap();
    assert_eq!(
        get(&restarted, "/api/v1/cameras")
            .await
            .as_array()
            .unwrap()
            .len(),
        5
    );
    assert_eq!(
        get(&restarted, "/api/v1/workers").await[0]["camera_ids"],
        json!(["cam-0", "cam-3"])
    );
}

#[tokio::test]
async fn analytics_distinguishes_unavailable_zero_and_metric_data() {
    let app = router("sqlite::memory:", false, TOKEN.into(), Settings::default())
        .await
        .unwrap();
    write(
        &app,
        "/api/v1/workers",
        worker("worker"),
        StatusCode::NO_CONTENT,
    )
    .await;
    setup_camera(&app, "camera", "worker").await;
    let path = format!(
        "/api/v1/cameras/camera/zones/polygon/analytics?interval_start={START}&interval_end={END}"
    );
    let missing = get(&app, &path).await;
    assert_eq!(missing["data_quality"], "unavailable");
    assert!(missing["flow_per_min"].is_null());
    write(
        &app,
        "/api/v1/ingest/occupancy",
        occupancy("camera", "worker", 30, 30, 8),
        StatusCode::NO_CONTENT,
    )
    .await;
    let unknown = get(&app, &path).await;
    assert_eq!(unknown["people_count"], 8);
    assert!(unknown["density_per_m2"].is_null());
    assert!(unknown["occupancy_score"].is_null());
    write(
        &app,
        "/api/v1/ingest/geometry",
        geometry("camera", "worker"),
        StatusCode::NO_CONTENT,
    )
    .await;
    let zero = get(&app, &path).await;
    assert_eq!(zero["flow_per_min"], 0.0);
    assert_eq!(zero["density_per_m2"], 0.4);
    write(
        &app,
        "/api/v1/ingest/events",
        event("event", "camera", "worker"),
        StatusCode::NO_CONTENT,
    )
    .await;
    write(
        &app,
        "/api/v1/ingest/occupancy",
        occupancy("camera", "worker", 40, 20, 16),
        StatusCode::NO_CONTENT,
    )
    .await;
    let result = get(&app, &path).await;
    assert_eq!(result["observed_duration_sec"], 40.0);
    assert_eq!(result["crossings"], 1);
    assert_eq!(result["flow_per_min"], 1.5);
    assert_eq!(result["flow_per_min_per_m"], 0.75);
    assert!((result["mean_density_per_m2"].as_f64().unwrap() - 0.6).abs() < 1e-10);
    assert_eq!(result["max_density_per_m2"], 0.8);
    assert_eq!(result["occupancy_score"], 3);
    let mut unknown_geometry = geometry("camera", "worker");
    unknown_geometry["version"] = json!(2);
    unknown_geometry["width_m"] = Value::Null;
    unknown_geometry["area_m2"] = Value::Null;
    write(
        &app,
        "/api/v1/ingest/geometry",
        unknown_geometry,
        StatusCode::NO_CONTENT,
    )
    .await;
    let result = get(&app, &path).await;
    assert_eq!(result["flow_per_min"], 1.5);
    assert!(result["flow_per_min_per_m"].is_null());
    assert!(result["occupancy_score"].is_null());
}

#[tokio::test]
async fn telemetry_visibility_authorization_and_worker_offline() {
    let db = Database::new();
    let app = router(&db.url(), false, TOKEN.into(), Settings::default())
        .await
        .unwrap();
    write(
        &app,
        "/api/v1/workers",
        worker("worker"),
        StatusCode::NO_CONTENT,
    )
    .await;
    setup_camera(&app, "camera", "worker").await;
    let public = get(&app, "/api/v1/cameras/camera").await;
    assert_eq!(public["status"], "online");
    assert!(!public.to_string().contains("secret"));
    let engine = "/api/v1/engine/cameras/camera/config";
    assert_eq!(
        call(&app, Method::GET, engine, Value::Null, false).await.0,
        StatusCode::UNAUTHORIZED
    );
    let (status, config) = call(&app, Method::GET, engine, Value::Null, true).await;
    assert_eq!(status, StatusCode::OK);
    assert!(config["camera"]["source"]["uri"]
        .as_str()
        .unwrap()
        .contains("secret"));
    let path = "/api/v1/ingest/events";
    assert_eq!(
        call(
            &app,
            Method::POST,
            path,
            event("test", "camera", "worker"),
            false
        )
        .await
        .0,
        StatusCode::UNAUTHORIZED
    );
    write(
        &app,
        path,
        event("test", "camera", "foreign"),
        StatusCode::CONFLICT,
    )
    .await;
    let mut invalid = event("test", "camera", "worker");
    invalid["confidence"] = json!(1.1);
    write(&app, path, invalid, StatusCode::UNPROCESSABLE_ENTITY).await;
    let mut telemetry: Value = serde_json::from_str(include_str!(
        "../../contracts/examples/synthetic-telemetry.json"
    ))
    .unwrap();
    telemetry["camera_id"] = json!("camera");
    telemetry["visibility"]["camera_id"] = json!("other");
    telemetry["worker_id"] = json!("worker");
    write(
        &app,
        "/api/v1/ingest/telemetry",
        telemetry.clone(),
        StatusCode::UNPROCESSABLE_ENTITY,
    )
    .await;
    telemetry["visibility"]["camera_id"] = json!("camera");
    telemetry["target_inference_fps"] = json!(10);
    write(
        &app,
        "/api/v1/ingest/telemetry",
        telemetry,
        StatusCode::NO_CONTENT,
    )
    .await;
    let val = get(&app, "/api/v1/cameras/camera/telemetry").await;
    assert_eq!(val["target_inference_fps"], 10);
    assert!(val["received_at"].is_string());
    let visibility = get(&app, "/api/v1/cameras/camera/visibility").await;
    assert_eq!(visibility["status"], "degraded");
    assert_eq!(visibility["blind_zones"].as_array().unwrap().len(), 1);
    let pool = open_pool(&db.url()).await.unwrap();
    sqlx::query("UPDATE workers SET last_seen_ms=0")
        .execute(&pool)
        .await
        .unwrap();
    pool.close().await;
    assert_eq!(get(&app, "/api/v1/workers").await[0]["status"], "offline");
    assert_eq!(
        get(&app, "/api/v1/cameras/camera/visibility").await["status"],
        "offline"
    );
    write(
        &app,
        "/api/v1/workers/worker/heartbeat",
        worker("worker"),
        StatusCode::NO_CONTENT,
    )
    .await;
    assert_eq!(get(&app, "/api/v1/workers").await[0]["status"], "online");
    let (code, camera) = call(
        &app,
        Method::PATCH,
        "/api/v1/cameras/camera",
        json!({"enabled":false,"location":null}),
        true,
    )
    .await;
    assert_eq!(code, StatusCode::OK, "{camera}");
    assert_eq!(camera["status"], "disabled");
    write(
        &app,
        path,
        event("test", "camera", "worker"),
        StatusCode::CONFLICT,
    )
    .await;
}

#[tokio::test]
async fn mock_has_five_read_only_cameras_and_ignores_real_file() {
    let db = Database::new();
    let app = router(&db.url(), true, String::new(), Settings::default())
        .await
        .unwrap();
    assert!(!db.0.exists());
    assert_eq!(get(&app, "/api/v1/info").await["synthetic"], true);
    assert_eq!(
        get(&app, "/api/v1/cameras").await.as_array().unwrap().len(),
        5
    );
    assert_eq!(
        get(&app, "/api/v1/workers").await.as_array().unwrap().len(),
        5
    );
    let analytics = get(
        &app,
        "/api/v1/cameras/synthetic-camera-02/zones/synthetic-polygon-02/analytics",
    )
    .await;
    assert_eq!(analytics["people_count"], 12);
    assert!(analytics["occupancy_score"].is_number());
    write(
        &app,
        "/api/v1/workers",
        worker("worker"),
        StatusCode::FORBIDDEN,
    )
    .await;
    assert_eq!(get(&app, "/mock/telemetry").await["schema_version"], "1");
}
