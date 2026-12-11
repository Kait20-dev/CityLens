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
        3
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

fn report_request() -> Value {
    json!({"interval_start":START,"interval_end":END})
}

fn approx(actual: &Value, expected: f64) {
    let actual = actual.as_f64().expect("number");
    assert!((actual - expected).abs() < 1e-8, "{actual} != {expected}");
}

#[tokio::test]
async fn reports_aggregate_zone_time_and_keep_missing_geometry_null() {
    let db = Database::new();
    let app = router(&db.url(), false, TOKEN.into(), Settings::default())
        .await
        .unwrap();
    let empty = call(
        &app,
        Method::POST,
        "/api/v1/analytics/summary",
        report_request(),
        false,
    )
    .await;
    assert_eq!(empty.0, StatusCode::OK, "{}", empty.1);
    assert_eq!(empty.1["metrics"]["data_quality"], "unavailable");
    assert!(empty.1["metrics"]["flow_per_min"].is_null());
    let worker_id = "reports-synthetic-worker";
    write(
        &app,
        "/api/v1/workers",
        worker(worker_id),
        StatusCode::NO_CONTENT,
    )
    .await;
    for id in ["a", "b", "c"] {
        setup_camera(&app, id, worker_id).await;
    }
    write(
        &app,
        "/api/v1/ingest/geometry",
        geometry("a", worker_id),
        StatusCode::NO_CONTENT,
    )
    .await;
    for (id, when, sec, people) in [
        ("a", "10:01:00", 60, 10),
        ("a", "10:01:30", 60, 20),
        ("b", "10:01:00", 60, 6),
    ] {
        let mut sample = occupancy(id, worker_id, 59, sec, people);
        sample["timestamp"] = json!(format!("2026-01-01T{when}Z"));
        write(
            &app,
            "/api/v1/ingest/occupancy",
            sample,
            StatusCode::NO_CONTENT,
        )
        .await;
    }
    for id in ["a", "b"] {
        write(
            &app,
            "/api/v1/ingest/events",
            event(id, id, worker_id),
            StatusCode::NO_CONTENT,
        )
        .await;
    }
    let status = call(
        &app,
        Method::PUT,
        "/api/v1/report-districts/synthetic",
        json!({"camera_ids":["a","b","c"]}),
        true,
    )
    .await
    .0;
    assert_eq!(status, StatusCode::NO_CONTENT);
    let mut scope = report_request();
    scope["district_id"] = json!("synthetic");
    let (status, report) = call(
        &app,
        Method::POST,
        "/api/v1/analytics/summary",
        scope.clone(),
        false,
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{report}");
    let m = &report["metrics"];
    approx(&m["mean_occupancy_people"], 1860.0 / 150.0);
    approx(&m["observed_zone_seconds"], 150.0);
    approx(&m["observation_fraction"], 150.0 / 360.0);
    approx(&m["flow_per_min"], 0.8);
    approx(&m["mean_density_per_m2"], 1500.0 / 1800.0);
    approx(&m["flow_per_min_per_m"], 1.0 / 3.0);
    assert_eq!(m["peak_occupancy_people"], 20.0);
    assert_eq!(m["forward_crossings"], 2);
    assert_eq!(report["insufficient_cameras"], 1);
    assert_eq!(report["comparison"]["status"], "insufficient_data");
    scope["camera_ids"] = json!(["b"]);
    scope["zone_id"] = json!("polygon");
    let (status, b) = call(
        &app,
        Method::POST,
        "/api/v1/analytics/summary",
        scope,
        false,
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(b["metrics"]["forward_crossings"], 1);
    assert!(b["metrics"]["occupancy_score"].is_null());
    assert!(b["metrics"]["mean_density_per_m2"].is_null());
    assert!(!report.to_string().contains("camera-secret"));
    assert!(!report.to_string().contains("example.invalid"));
}

async fn wait_report(app: &Router, id: &str) -> Value {
    let path = format!("/api/v1/reports/{id}/status");
    tokio::time::timeout(std::time::Duration::from_secs(4), async {
        loop {
            let item = get(app, &path).await;
            if item["status"] != "running" {
                assert_eq!(item["status"], "completed", "{item}");
                return get(app, &format!("/api/v1/reports/{id}")).await;
            }
            tokio::time::sleep(std::time::Duration::from_millis(10)).await;
        }
    })
    .await
    .expect("report completes")
}

#[tokio::test]
async fn saved_reports_export_four_formats_and_mark_mock() {
    use citylens_backend::{router_with_reports, ReportOptions};

    let app = router_with_reports(
        "sqlite::memory:",
        true,
        String::new(),
        Settings::default(),
        ReportOptions {
            provider: "mock".into(),
            ..Default::default()
        },
    )
    .await
    .unwrap();
    let (status, job) = call(
        &app,
        Method::POST,
        "/api/v1/reports",
        report_request(),
        false,
    )
    .await;
    assert_eq!(status, StatusCode::ACCEPTED, "{job}");
    let id = job["id"].as_str().unwrap();
    let complete = wait_report(&app, id).await;
    assert_eq!(complete["document"]["analysis"]["synthetic"], true);
    assert_eq!(complete["document"]["generation"]["provider"], "mock");
    assert_eq!(get(&app, "/api/v1/reports").await[0]["id"], id);
    for (format, expected_type, snippet) in [
        ("json", "application/json", "mean_occupancy_people"),
        ("csv", "text/csv", "scope,camera_id"),
        ("markdown", "text/markdown", "Основные показатели"),
        ("html", "text/html", "<!doctype html>"),
    ] {
        let response = app
            .clone()
            .oneshot(
                Request::builder()
                    .uri(format!("/api/v1/reports/{id}/export/{format}"))
                    .body(Body::empty())
                    .unwrap(),
            )
            .await
            .unwrap();
        assert_eq!(response.status(), StatusCode::OK);
        assert!(response.headers()["content-type"]
            .to_str()
            .unwrap()
            .starts_with(expected_type));
        let body = to_bytes(response.into_body(), 1024 * 1024).await.unwrap();
        assert!(String::from_utf8_lossy(&body).contains(snippet));
    }
}

#[tokio::test]
async fn llm_jobs_allow_ingest_and_fall_back_on_invalid_unavailable_and_timeout() {
    use axum::{routing::post, Json};
    use citylens_backend::{router_with_reports, ReportOptions};
    use std::{sync::Arc, time::Duration};
    use tokio::{net::TcpListener, sync::Notify};

    for (scenario, reason) in [
        ("invalid", "invalid_response"),
        ("offline", "unavailable"),
        ("slow", "timeout"),
    ] {
        let db = Database::new();
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let start = Arc::new(Notify::new());
        let release = Arc::new(Notify::new());
        let started = start.clone();
        let finish = release.clone();
        let server = Router::new().route("/api/chat", post(move |Json(body): Json<Value>| {
            let start = started.clone();
            let finish = finish.clone();
            async move {
                assert!(!body.to_string().contains("camera-secret"));
                assert!(!body.to_string().contains("example.invalid"));
                assert!(!body.to_string().contains("do-not-send-this-name"));
                start.notify_one();
                finish.notified().await;
                if scenario == "offline" {
                    (StatusCode::BAD_GATEWAY, Json(Value::Null))
                } else {
                    (StatusCode::OK, Json(json!({"message":{"content":"{\"topics\":[\"invented_camera\"],\"count\":999}"}})))
                }
            }
        }));
        let service = tokio::spawn(async move {
            axum::serve(listener, server).await.unwrap();
        });
        let app = router_with_reports(
            &db.url(),
            false,
            TOKEN.into(),
            Settings::default(),
            ReportOptions {
                provider: "ollama".into(),
                model: "synthetic-qwen".into(),
                url: Some(format!("http://{addr}")),
                concurrency: 1,
                timeout_seconds: if scenario == "slow" { 1 } else { 5 },
                ..Default::default()
            },
        )
        .await
        .unwrap();
        write(
            &app,
            "/api/v1/workers",
            worker("report-worker"),
            StatusCode::NO_CONTENT,
        )
        .await;
        setup_camera(&app, "do-not-send-this-name", "report-worker").await;
        let (status, _) = call(
            &app,
            Method::POST,
            "/api/v1/reports",
            report_request(),
            false,
        )
        .await;
        assert_eq!(status, StatusCode::UNAUTHORIZED);
        let (status, job) = call(
            &app,
            Method::POST,
            "/api/v1/reports",
            report_request(),
            true,
        )
        .await;
        assert_eq!(status, StatusCode::ACCEPTED, "{job}");
        tokio::time::timeout(Duration::from_secs(1), start.notified())
            .await
            .unwrap();
        let (status, _) = call(
            &app,
            Method::POST,
            "/api/v1/reports",
            report_request(),
            true,
        )
        .await;
        assert_eq!(status, StatusCode::TOO_MANY_REQUESTS);
        tokio::time::timeout(
            Duration::from_millis(500),
            write(
                &app,
                "/api/v1/ingest/events",
                event("test-event", "do-not-send-this-name", "report-worker"),
                StatusCode::NO_CONTENT,
            ),
        )
        .await
        .unwrap();
        if scenario != "slow" {
            release.notify_one();
        }
        let doc = wait_report(&app, job["id"].as_str().unwrap()).await;
        assert_eq!(doc["document"]["generation"]["source"], "deterministic");
        assert_eq!(doc["document"]["generation"]["fallback_reason"], reason);
        assert!(!doc["document"].to_string().contains("invented_camera"));
        service.abort();
    }
}

#[tokio::test]
async fn hourly_anomalies_use_repeated_hours_and_explain_evidence() {
    use chrono::{DateTime, Utc};

    let db = Database::new();
    let app = router(&db.url(), false, TOKEN.into(), Settings::default())
        .await
        .unwrap();
    let worker_id = "synthetic-analyst-worker";
    write(
        &app,
        "/api/v1/workers",
        worker(worker_id),
        StatusCode::NO_CONTENT,
    )
    .await;
    setup_camera(&app, "synthetic-analyst-camera", worker_id).await;
    let camera = "synthetic-analyst-camera";
    let mut shape = geometry(camera, worker_id);
    shape["timestamp"] = json!("2026-01-01T00:00:00Z");
    write(
        &app,
        "/api/v1/ingest/geometry",
        shape,
        StatusCode::NO_CONTENT,
    )
    .await;

    let start = DateTime::parse_from_rfc3339("2026-01-08T10:00:00Z")
        .unwrap()
        .timestamp_millis();
    let utc = |ms| {
        DateTime::<Utc>::from_timestamp_millis(ms)
            .unwrap()
            .to_rfc3339()
    };
    let pool = open_pool(&db.url()).await.unwrap();
    let mut tx = pool.begin().await.unwrap();
    let mut offsets: Vec<(i64, u64)> = (0..4)
        .map(|hour| (hour * 3_600_000, if hour >= 2 { 100 } else { 10 }))
        .collect();
    offsets.extend((1..=3).map(|day| (3 * 3_600_000 - day * 86_400_000, 10)));
    for (offset, people) in offsets {
        for step in 0..12 {
            let from = start + offset + step * 300_000;
            let at = from + 300_000;
            let body = json!({"people_count":people,"data_quality":"valid","coverage":1.0});
            sqlx::query("INSERT INTO occupancy(camera_id,zone_id,session_id,timestamp_ms,observed_from_ms,received_ms,payload)
                         VALUES (?,'polygon','session',?,?,?,?)")
                .bind(camera).bind(at).bind(from).bind(at).bind(body.to_string()).execute(&mut *tx).await.unwrap();
        }
        let count = if offset == 3 * 3_600_000 { 480 } else { 2 };
        for occurrence in 0..count {
            let at = start + offset + 1_000 + i64::from(occurrence) * 1_000;
            let payload = json!({"object_class":"person","type":"line_crossing","data_quality":"valid","session_id":"session","direction":"forward"});
            sqlx::query(
                "INSERT INTO events(id,camera_id,zone_id,timestamp_ms,received_ms,payload)
                         VALUES (?,?,'line',?,?,?)",
            )
            .bind(format!("{offset}-{occurrence}"))
            .bind(camera)
            .bind(at)
            .bind(at)
            .bind(payload.to_string())
            .execute(&mut *tx)
            .await
            .unwrap();
        }
    }
    for minute in 0..8 {
        let at = start + minute * 60_000;
        sqlx::query(
            "INSERT INTO telemetry(camera_id,session_id,sequence,timestamp_ms,received_ms,payload)
                     VALUES (?,'session',?,?,?,?)",
        )
        .bind(camera)
        .bind(minute)
        .bind(at)
        .bind(at)
        .bind(json!({"target_inference_fps":10,"inference_fps":2}).to_string())
        .execute(&mut *tx)
        .await
        .unwrap();
    }
    tx.commit().await.unwrap();

    let (status, result) = call(
        &app,
        Method::POST,
        "/api/v1/analytics/summary",
        json!({
            "interval_start":utc(start).replace("+00:00","Z"),
            "interval_end":utc(start+4*3_600_000).replace("+00:00","Z"),
            "camera_ids":[camera]
        }),
        false,
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{result}");
    for kind in [
        "high_flow",
        "flow_change",
        "sustained_density",
        "compute_capacity",
    ] {
        assert_eq!(result["anomaly_counts"][kind], 1, "{result}");
    }
    approx(&result["metrics"]["elevated_density_zone_seconds"], 7200.0);
    assert_eq!(result["high_density_camera_hours"], 2);
    approx(&result["peak_hours"][0]["flow_per_min"], 8.0);
}

#[tokio::test]
async fn dashboard_batches_public_resources_and_media_does_not_expose_sources() {
    let app = router("sqlite::memory:", true, String::new(), Settings::default())
        .await
        .unwrap();
    let end = chrono::Utc::now();
    let start = end - chrono::Duration::minutes(10);
    let path = format!(
        "/api/v1/dashboard?interval_start={}&interval_end={}",
        start.format("%Y-%m-%dT%H:%M:%SZ"),
        end.format("%Y-%m-%dT%H:%M:%SZ")
    );
    let result = get(&app, &path).await;
    assert_eq!(result["synthetic"], true);
    assert_eq!(
        result["resources"]["/api/v1/cameras"]
            .as_array()
            .unwrap()
            .len(),
        5
    );
    let media = get(&app, "/api/v1/cameras/synthetic-camera-01/media").await;
    assert!(media["archive"].is_null());
    assert!(!result.to_string().contains("synthetic.mp4"));
}

#[tokio::test]
async fn timeline_returns_measured_frames_and_marks_gaps_unavailable() {
    let db = Database::new();
    let app = router(&db.url(), false, TOKEN.into(), Settings::default())
        .await
        .unwrap();
    write(
        &app,
        "/api/v1/workers",
        worker("timeline-worker"),
        StatusCode::NO_CONTENT,
    )
    .await;
    setup_camera(&app, "timeline-camera", "timeline-worker").await;
    write(
        &app,
        "/api/v1/ingest/geometry",
        geometry("timeline-camera", "timeline-worker"),
        StatusCode::NO_CONTENT,
    )
    .await;
    write(
        &app,
        "/api/v1/ingest/occupancy",
        occupancy("timeline-camera", "timeline-worker", 59, 59, 10),
        StatusCode::NO_CONTENT,
    )
    .await;
    let path = format!("/api/v1/timeline?interval_start={START}&interval_end={END}&step_sec=60");
    let result = get(&app, &path).await;
    assert_eq!(result["synthetic"], false);
    let frames = result["frames"].as_array().unwrap();
    assert_eq!(frames.len(), 2, "{result}");
    assert_eq!(frames[0]["interval_start"], "2026-01-01T10:00:00.000Z");
    let zone = &frames[0]["zones"][0];
    assert_eq!(zone["camera_id"], "timeline-camera");
    assert_eq!(zone["zone_id"], "polygon");
    approx(&zone["people_count"], 10.0);
    approx(&zone["density_per_m2"], 0.5);
    assert_eq!(frames[1]["zones"][0]["data_quality"], "unavailable");
    assert!(frames[1]["zones"][0]["occupancy_score"].is_null());
    for bad in [
        format!("/api/v1/timeline?interval_start={START}&interval_end={END}&step_sec=10"),
        format!("/api/v1/timeline?interval_start={END}&interval_end={START}&step_sec=60"),
        "/api/v1/timeline?interval_start=2026-01-01T00:00:00Z&interval_end=2026-01-03T00:00:01Z&step_sec=3600".into(),
    ] {
        let (status, _) = call(&app, Method::GET, &bad, Value::Null, false).await;
        assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY, "{bad}");
    }
}

#[tokio::test]
async fn reports_do_not_apply_new_area_to_old_observations() {
    let db = Database::new();
    let app = router(&db.url(), false, TOKEN.into(), Settings::default())
        .await
        .unwrap();
    write(
        &app,
        "/api/v1/workers",
        worker("history-worker"),
        StatusCode::NO_CONTENT,
    )
    .await;
    setup_camera(&app, "history-camera", "history-worker").await;
    let first = geometry("history-camera", "history-worker");
    write(
        &app,
        "/api/v1/ingest/geometry",
        first.clone(),
        StatusCode::NO_CONTENT,
    )
    .await;
    let mut second = first;
    second["timestamp"] = json!("2026-01-01T10:01:00Z");
    second["version"] = json!(2);
    second["area_m2"] = json!(100);
    write(
        &app,
        "/api/v1/ingest/geometry",
        second,
        StatusCode::NO_CONTENT,
    )
    .await;
    write(
        &app,
        "/api/v1/ingest/occupancy",
        occupancy("history-camera", "history-worker", 59, 59, 10),
        StatusCode::NO_CONTENT,
    )
    .await;
    let (status, result) = call(
        &app,
        Method::POST,
        "/api/v1/analytics/summary",
        report_request(),
        false,
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(result["metrics"]["mean_occupancy_people"], 10.0);
    assert!(result["metrics"]["mean_density_per_m2"].is_null());
    let path = format!("/api/v1/dashboard?interval_start={START}&interval_end={END}");
    let dashboard = get(&app, &path).await;
    assert_eq!(dashboard["metrics"], result["metrics"]);
    assert_eq!(dashboard["peak"]["people"], 10.0);
    for key in ["timestamp", "camera_id", "zone_id"] {
        assert!(dashboard["peak"][key]
            .as_str()
            .is_some_and(|s| !s.is_empty()));
    }
    let frames = dashboard["history"].as_array().unwrap();
    assert_eq!(frames.len(), 12);
    assert!(frames.iter().any(|frame| frame["people"] == 10.0));
    assert!(frames.iter().any(|frame| frame["people"].is_null()));
    assert!(dashboard["events"].as_array().unwrap().is_empty());
}
