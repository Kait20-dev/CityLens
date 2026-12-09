use axum::{
    body::{to_bytes, Body},
    http::{Request, StatusCode},
};
use serde_json::{json, Value};
use tower::ServiceExt;

#[tokio::test]
async fn health_reports_bootstrap_stage() {
    let response = citylens_backend::router(false)
        .oneshot(Request::get("/health").body(Body::empty()).unwrap())
        .await
        .unwrap();

    assert_eq!(response.status(), StatusCode::OK);
    let bytes = to_bytes(response.into_body(), 1024).await.unwrap();
    let payload: Value = serde_json::from_slice(&bytes).unwrap();
    assert_eq!(payload, json!({"status": "ok", "stage": "bootstrap"}));
}

#[tokio::test]
async fn planned_api_is_unavailable() {
    let response = citylens_backend::router(false)
        .oneshot(Request::get("/api/v1/cameras").body(Body::empty()).unwrap())
        .await
        .unwrap();

    assert_eq!(response.status(), StatusCode::NOT_FOUND);
}

#[tokio::test]
async fn telemetry_fixture_requires_mock_mode() {
    for mock in [false, true] {
        let response = citylens_backend::router(mock)
            .oneshot(Request::get("/mock/telemetry").body(Body::empty()).unwrap())
            .await
            .unwrap();

        if mock {
            assert_eq!(response.status(), StatusCode::OK);
            assert_eq!(response.headers()["content-type"], "application/json");
            let bytes = to_bytes(response.into_body(), 4096).await.unwrap();
            assert_eq!(
                bytes.as_ref(),
                include_bytes!("../../contracts/examples/synthetic-telemetry.json")
            );
        } else {
            assert_eq!(response.status(), StatusCode::NOT_FOUND);
        }
    }
}
