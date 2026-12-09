use axum::{routing::get, Json, Router};
use serde::Serialize;

#[derive(Serialize)]
struct Health {
    status: &'static str,
    stage: &'static str,
}

async fn health() -> Json<Health> {
    Json(Health {
        status: "ok",
        stage: "bootstrap",
    })
}

pub fn router(mock: bool) -> Router {
    let router = Router::new().route("/health", get(health));
    if mock {
        return router.route("/mock/telemetry", get(mock_telemetry));
    }
    router
}

async fn mock_telemetry() -> impl axum::response::IntoResponse {
    const TELEMETRY: &str = include_str!("../../contracts/examples/synthetic-telemetry.json");
    (
        [(axum::http::header::CONTENT_TYPE, "application/json")],
        TELEMETRY,
    )
}
