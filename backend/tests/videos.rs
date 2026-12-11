//! End-to-end HTTP test of the video upload → queue → worker → archive cycle.
//! Needs ffmpeg/ffprobe on PATH; skipped (with a message) where they are missing.

use std::path::{Path, PathBuf};
use std::process::Command;

use axum::{
    body::{to_bytes, Body},
    http::{Method, Request, StatusCode},
    Router,
};
use citylens_backend::{router, Settings};
use serde_json::{json, Value};
use tower::ServiceExt;
use uuid::Uuid;

const TOKEN: &str = "video-test-token";

struct Scratch(PathBuf);

impl Drop for Scratch {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

fn synthetic_video(path: &Path) -> bool {
    Command::new("ffmpeg")
        .args([
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=320x180:rate=10",
            "-t",
            "2",
        ])
        .args(["-pix_fmt", "yuv420p", "-y"])
        .arg(path)
        .status()
        .is_ok_and(|s| s.success())
}

fn multipart(file: &[u8], name: &str) -> (String, Vec<u8>) {
    let boundary = "citylens-test-boundary";
    let mut body = format!(
        "--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\n\
         Content-Type: video/mp4\r\n\r\n"
    )
    .into_bytes();
    body.extend_from_slice(file);
    body.extend_from_slice(format!("\r\n--{boundary}--\r\n").as_bytes());
    (format!("multipart/form-data; boundary={boundary}"), body)
}

async fn send(app: &Router, request: Request<Body>) -> (StatusCode, Vec<u8>) {
    let response = app.clone().oneshot(request).await.unwrap();
    let status = response.status();
    let bytes = to_bytes(response.into_body(), 64 * 1024 * 1024)
        .await
        .unwrap();
    (status, bytes.to_vec())
}

async fn call(app: &Router, method: Method, path: &str, body: Value) -> (StatusCode, Value) {
    let request = Request::builder()
        .method(method)
        .uri(path)
        .header("content-type", "application/json")
        .header("authorization", format!("Bearer {TOKEN}"))
        .body(Body::from(body.to_string()))
        .unwrap();
    let (status, bytes) = send(app, request).await;
    (
        status,
        serde_json::from_slice(&bytes).unwrap_or(Value::Null),
    )
}

async fn upload(app: &Router, file: &[u8], name: &str) -> (StatusCode, Value) {
    let (content_type, body) = multipart(file, name);
    let request = Request::builder()
        .method(Method::POST)
        .uri("/api/v1/videos/upload")
        .header("content-type", content_type)
        .header("authorization", format!("Bearer {TOKEN}"))
        .body(Body::from(body))
        .unwrap();
    let (status, bytes) = send(app, request).await;
    (
        status,
        serde_json::from_slice(&bytes).unwrap_or(Value::Null),
    )
}

async fn put_file(app: &Router, job: &str, name: &str, worker: &str, data: &[u8]) -> StatusCode {
    let request = Request::builder()
        .method(Method::PUT)
        .uri(format!("/api/v1/videos/worker/jobs/{job}/files/{name}"))
        .header("authorization", format!("Bearer {TOKEN}"))
        .header("x-citylens-worker", worker)
        .body(Body::from(data.to_vec()))
        .unwrap();
    send(app, request).await.0
}

fn analysis() -> Value {
    json!({
        "duration_sec": 2.0, "frame_width": 320, "frame_height": 180,
        "zones": [{"id": "zone-1", "name": "Зона", "geometry_quality": "unavailable"}],
        "lines": [{"id": "line-1", "zone_id": "zone-1"}],
        "samples": [
            {"t": 0.0, "dt": 1.0, "observed": true, "visibility": "healthy",
             "zones": {"zone-1": {"mean": 1.5, "max": 2}}},
            {"t": 1.0, "dt": 1.0, "observed": true, "visibility": "healthy",
             "zones": {"zone-1": {"mean": 0.5, "max": 1}}}
        ],
        "crossings": [{"t": 0.4, "line": "line-1", "direction": "forward"}]
    })
}

#[tokio::test]
async fn upload_queue_worker_archive_cycle() {
    let root = std::env::temp_dir().join(format!("citylens-video-{}", Uuid::new_v4()));
    let scratch = Scratch(root);
    std::fs::create_dir_all(&scratch.0).unwrap();
    let clip = scratch.0.join("clip.mp4");
    if !synthetic_video(&clip) {
        eprintln!("ffmpeg is not available: video cycle test skipped");
        return;
    }
    std::env::set_var("CITYLENS_VIDEO_ROOT", scratch.0.join("videos"));
    std::env::set_var("CITYLENS_MEDIA_ROOT", scratch.0.join("media"));
    std::env::set_var("CITYLENS_VIDEO_MIN_FREE_BYTES", "0");
    let db = format!("sqlite://{}", scratch.0.join("db.sqlite").display());
    let app = router(&db, false, TOKEN.into(), Settings::default())
        .await
        .unwrap();

    // Rejections: not a video, then a real (synthetic) video is accepted with 202.
    let (status, _) = upload(&app, b"not a video", "../../etc/passwd.mp4").await;
    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY);
    let video = std::fs::read(&clip).unwrap();
    let (status, accepted) = upload(&app, &video, "C:\\fake\\Невский <b>.mp4").await;
    assert_eq!(status, StatusCode::ACCEPTED, "{accepted}");
    assert_eq!(accepted["title"], json!("Невский b"));
    let id = accepted["job_id"].as_str().unwrap().to_owned();
    let stored = std::fs::read_dir(scratch.0.join("videos")).unwrap().count();
    assert_eq!(stored, 1, "the rejected upload left files behind");

    // No GPU worker: the job stays queued with an explicit reason.
    let job_path = format!("/api/v1/videos/jobs/{id}");
    let heartbeat = "/api/v1/videos/worker/heartbeat";
    let claim_path = "/api/v1/videos/worker/claim";
    let (_, job) = call(&app, Method::GET, &job_path, Value::Null).await;
    assert_eq!(job["status"], json!("queued"));
    assert_eq!(job["queue"]["reason_code"], json!("gpu_worker_offline"));
    let beat = |worker: &str, gpu: bool| json!({"worker_id": worker, "gpu_available": gpu});
    call(&app, Method::POST, heartbeat, beat("w1", false)).await;
    let (_, job) = call(&app, Method::GET, &job_path, Value::Null).await;
    assert_eq!(job["queue"]["reason_code"], json!("gpu_unavailable"));
    let claim = |worker: &str| json!({"worker_id": worker});
    let (status, _) = call(&app, Method::POST, claim_path, claim("w1")).await;
    assert_eq!(status, StatusCode::CONFLICT);

    // GPU available: one claim succeeds, a second worker gets nothing (one active job).
    call(&app, Method::POST, heartbeat, beat("w1", true)).await;
    call(&app, Method::POST, heartbeat, beat("w2", true)).await;
    let (status, claimed) = call(&app, Method::POST, claim_path, claim("w1")).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(claimed["job_id"], json!(id));
    let (status, _) = call(&app, Method::POST, claim_path, claim("w2")).await;
    assert_eq!(status, StatusCode::NO_CONTENT);

    let source = Request::builder()
        .uri(format!("/api/v1/videos/worker/jobs/{id}/files/source"))
        .header("authorization", format!("Bearer {TOKEN}"))
        .header("x-citylens-worker", "w1")
        .body(Body::empty())
        .unwrap();
    let (status, bytes) = send(&app, source).await;
    assert_eq!((status, bytes.len()), (StatusCode::OK, video.len()));
    assert_eq!(
        put_file(&app, &id, "..%2Fx", "w1", b"x").await,
        StatusCode::NOT_FOUND
    );
    assert_eq!(
        put_file(&app, &id, "preview.jpg", "w2", b"x").await,
        StatusCode::CONFLICT
    );

    let progress = json!({"worker_id": "w1", "stage": "inference", "progress": 0.5});
    let progress_path = format!("/api/v1/videos/worker/jobs/{id}/progress");
    let (status, _) = call(&app, Method::POST, &progress_path, progress).await;
    assert_eq!(status, StatusCode::NO_CONTENT);
    let complete_path = format!("/api/v1/videos/worker/jobs/{id}/complete");
    let done = json!({"worker_id": "w1", "analysis": analysis(), "layout": {"zones": []}});
    let (status, _) = call(&app, Method::POST, &complete_path, done.clone()).await;
    assert_eq!(
        status,
        StatusCode::CONFLICT,
        "completion without processed.mp4"
    );
    for (name, data) in [
        ("processed.mp4", &video[..]),
        ("preview.jpg", b"jpg"),
        ("trace.jsonl.gz", b"gz"),
    ] {
        assert_eq!(
            put_file(&app, &id, name, "w1", data).await,
            StatusCode::NO_CONTENT
        );
    }
    let (status, result) = call(&app, Method::POST, &complete_path, done).await;
    assert_eq!(status, StatusCode::OK, "{result}");

    // Archive and detail survive a restart of the Backend on the same database.
    drop(app);
    let app = router(&db, false, TOKEN.into(), Settings::default())
        .await
        .unwrap();
    let (_, list) = call(&app, Method::GET, "/api/v1/videos", Value::Null).await;
    assert_eq!(list["total"], json!(1));
    let (_, detail) = call(
        &app,
        Method::GET,
        &format!("/api/v1/videos/{id}"),
        Value::Null,
    )
    .await;
    assert_eq!(detail["status"], json!("completed"));
    let media = format!("/media/video-{id}/processed.mp4");
    assert_eq!(detail["media"]["video"], json!(media));
    assert_eq!(detail["summary"]["headline"]["people_mean"], json!(1.0));
    assert_eq!(detail["summary"]["headline"]["crossings"], json!(1));
    assert_eq!(
        detail["summary"]["headline"]["occupancy_score"],
        Value::Null
    );
    assert_eq!(detail["series"]["crossings_cumulative"], json!([1, 1]));

    // Manual layout queues a re-analysis that reuses stored tracks.
    let layout = json!({"zones": [{"id": "z", "points": [[0, 0.5], [1, 0.5], [1, 1]]}],
        "lines": [{"id": "l", "a": [0.1, 0.7], "b": [0.9, 0.7]}]});
    let layout_path = format!("/api/v1/videos/{id}/layout");
    let (status, _) = call(&app, Method::PUT, &layout_path, layout).await;
    assert_eq!(status, StatusCode::ACCEPTED);
    let (_, job) = call(&app, Method::GET, &job_path, Value::Null).await;
    assert_eq!(job["stage"], json!("queued_reanalysis"));

    // Without operator session or token the archive is closed.
    let anonymous = Request::builder()
        .uri("/api/v1/videos")
        .body(Body::empty())
        .unwrap();
    assert_eq!(send(&app, anonymous).await.0, StatusCode::UNAUTHORIZED);
}
