use axum::{
    extract::{Path, State},
    response::IntoResponse,
    Json,
};
use serde_json::{json, Value};

use crate::{cameras, ingest, timestamp, ApiResult, App};

pub(crate) async fn legacy_telemetry() -> impl IntoResponse {
    const TELEMETRY: &str = include_str!("../../contracts/examples/synthetic-telemetry.json");
    (
        [(axum::http::header::CONTENT_TYPE, "application/json")],
        TELEMETRY,
    )
}

pub(crate) async fn seed(app: &App) -> ApiResult<()> {
    let state = State(app.clone());
    let current = app.clock();
    let shape = json!([{"x":0.1,"y":0.2},{"x":0.85,"y":0.2},{"x":0.75,"y":0.8},{"x":0.15,"y":0.8}]);
    for (index, provider, fps, visibility, coverage, count, crossings) in [
        (1, "CPU", 4, "healthy", Some(0.98), Some(3), 2),
        (2, "CUDA", 12, "degraded", Some(0.72), Some(12), 9),
        (3, "CoreML", 8, "healthy", Some(0.90), Some(25), 16),
        (4, "OpenVINO", 5, "blind", Some(0.12), None, 0),
        (5, "CPU", 3, "unknown", None, None, 0),
    ] {
        let worker = format!("synthetic-worker-{index:02}");
        let camera = format!("synthetic-camera-{index:02}");
        let session = format!("synthetic-session-{index:02}");
        let zone = format!("synthetic-polygon-{index:02}");
        let line = format!("synthetic-line-{index:02}");
        ingest::register_worker(
            state.clone(),
            Json(json!({
                "worker_id":worker,"execution_provider":provider,"inference_fps":fps
            })),
        )
        .await?;
        let _ = cameras::create(
            state.clone(),
            Json(json!({
                "id":camera, "worker_id":worker, "name":format!("Синтетическая камера {index}"),
                "source":{"type":"file","uri":"synthetic.mp4"},
                "location":{"latitude":55.75 + index as f64 * 0.01,"longitude":37.62},
                "enabled":true, "target_fps":fps, "adaptive_fps":true
            })),
        )
        .await?;
        let _ = cameras::put_zones(state.clone(), Path(camera.clone()), Json(vec![
            json!({"id":zone,"camera_id":camera,"name":"Синтетическая зона","type":"polygon","points":shape,"enabled":true}),
            json!({"id":line,"camera_id":camera,"name":"Синтетическая линия","type":"line",
                "points":[{"x":0.4,"y":0.2},{"x":0.4,"y":0.8}],"enabled":true}),
        ])).await?;
        let quality = match visibility {
            "healthy" => "valid",
            "degraded" => "degraded",
            _ => "unavailable",
        };
        ingest::geometry(state.clone(), Json(json!({
            "camera_id":camera,"zone_id":zone,"worker_id":worker,
            "timestamp":timestamp(current-300_000),"space_type":if index==2 {"crosswalk"} else {"sidewalk"},
            "polygon":shape,"length_m":(index!=5).then_some(10.0+f64::from(index)*2.0),
            "width_m":(index!=5).then_some(f64::from(index+1)),
            "area_m2":(index!=5).then_some(f64::from(index+1)*(10.0+f64::from(index)*2.0)),
            "method":"synthetic","version":1,"data_quality":"valid","confidence":0.9,
            "counting_zone_ids":[line]
        }))).await?;
        ingest::occupancy(
            state.clone(),
            Json(json!({
                "camera_id":camera,"zone_id":zone,"worker_id":worker,"session_id":session,
                "timestamp":timestamp(current),"source_time_ms":60_000,"observed_duration_sec":60,
                "people_count":count,"data_quality":quality,"coverage":coverage
            })),
        )
        .await?;
        for event in 0..crossings {
            ingest::event(state.clone(), Json(json!({
                "event_id":format!("synthetic-event-{index:02}-{event:02}"),"camera_id":camera,
                "zone_id":line,"worker_id":worker,"session_id":session,
                "timestamp":timestamp(current-1000*(event+1)),"source_time_ms":60_000-1000*(event+1),
                "type":"line_crossing","track_id":format!("synthetic-track-{event:02}"),
                "object_class":"person","direction":"forward","confidence":0.9,"data_quality":quality
            }))).await?;
        }
        ingest::telemetry(state.clone(), Json(json!({
            "schema_version":"1","camera_id":camera,"worker_id":worker,"session_id":session,"sequence":0,
            "timestamp":timestamp(current),"source_time_ms":60_000,"source_fps":25.0,"inference_fps":fps,
            "target_inference_fps":fps,"execution_provider":provider,"processing_latency_ms":1000/fps,
            "dropped_frames":25-fps,"processed_frames":fps,"active_objects":count.map(|n| json!({"person":n})).unwrap_or(json!({})),
            "mode":if index==2 {"boost"} else {"normal"},
            "visibility":{"camera_id":camera,"timestamp":timestamp(current),"status":visibility,"coverage":coverage,
                "issues":if index==2 || index==4 {json!(["occlusion"])} else {json!([])},
                "blind_zones":if index==2 || index==4 {Value::Array(vec![shape.clone()])} else {json!([])}}
        }))).await?;
    }
    Ok(())
}
