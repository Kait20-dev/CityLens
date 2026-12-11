mod analytics;
mod cameras;
mod ingest;
mod integration;
mod live_media;
mod mock;
mod reports;
pub use reports::ReportOptions;
mod schema;
mod videos;

use std::{sync::Arc, time::Duration};

use axum::{
    extract::{DefaultBodyLimit, Request, State},
    http::{header, StatusCode},
    middleware::{self, Next},
    response::{IntoResponse, Response},
    routing::{get, post},
    Json, Router,
};
use chrono::{DateTime, SecondsFormat, Utc};
use serde_json::{json, Value};
use sqlx::{
    sqlite::{SqliteConnectOptions, SqliteJournalMode, SqlitePoolOptions},
    SqlitePool,
};
use subtle::ConstantTimeEq;

pub type StartupError = Box<dyn std::error::Error + Send + Sync>;
pub(crate) type ApiResult<T> = Result<T, ApiError>;

#[derive(Clone, Copy)]
pub struct Settings {
    pub offline_secs: u64,
    pub current_window_secs: u64,
    pub density_weight: f64,
    pub flow_weight: f64,
    pub density_reference: f64,
    pub flow_reference: f64,
}

impl Default for Settings {
    fn default() -> Self {
        Self {
            offline_secs: 30,
            current_window_secs: 60,
            density_weight: 0.6,
            flow_weight: 0.4,
            density_reference: 2.0,
            flow_reference: 20.0,
        }
    }
}

#[derive(Clone)]
pub(crate) struct App {
    db: SqlitePool,
    schema: Arc<schema::Schemas>,
    settings: Settings,
    reports: Arc<reports::Reports>,
    mock: bool,
    token: Arc<str>,
    mock_clock: Option<i64>,
    dashboard: Arc<std::sync::Mutex<integration::DashboardCache>>,
    operator: Arc<std::sync::Mutex<integration::Operator>>,
    videos: Arc<videos::files::Config>,
}

impl App {
    fn clock(&self) -> i64 {
        self.mock_clock.unwrap_or_else(now)
    }
}

#[derive(Debug)]
pub(crate) struct ApiError(StatusCode, String);

impl ApiError {
    fn bad(message: &str) -> Self {
        Self(StatusCode::UNPROCESSABLE_ENTITY, message.into())
    }

    fn missing(message: &str) -> Self {
        Self(StatusCode::NOT_FOUND, message.into())
    }

    fn conflict(message: &str) -> Self {
        Self(StatusCode::CONFLICT, message.into())
    }

    fn internal() -> Self {
        Self(StatusCode::INTERNAL_SERVER_ERROR, "Storage error".into())
    }
}

impl IntoResponse for ApiError {
    fn into_response(self) -> Response {
        (self.0, Json(json!({"message": self.1}))).into_response()
    }
}

impl From<sqlx::Error> for ApiError {
    fn from(error: sqlx::Error) -> Self {
        if let Some(db) = error.as_database_error() {
            if db.is_unique_violation() || db.is_foreign_key_violation() {
                return Self::conflict("Conflicting identifier or reference");
            }
            if db
                .code()
                .and_then(|code| code.parse::<i32>().ok())
                .is_some_and(|code| matches!(code & 255, 5 | 6))
            {
                return Self(StatusCode::SERVICE_UNAVAILABLE, "Database busy".into());
            }
        }
        Self::internal()
    }
}

pub async fn open_pool(url: &str) -> Result<SqlitePool, StartupError> {
    let memory = url == "sqlite::memory:";
    let mut options = url
        .parse::<SqliteConnectOptions>()?
        .create_if_missing(true)
        .foreign_keys(true)
        .busy_timeout(Duration::from_secs(5));
    if !memory {
        options = options.journal_mode(SqliteJournalMode::Wal);
    }
    let pool = SqlitePoolOptions::new()
        .max_connections(if memory { 1 } else { 5 })
        .connect_with(options)
        .await?;
    sqlx::migrate!().run(&pool).await?;
    Ok(pool)
}

pub async fn router(
    database_url: &str,
    mock: bool,
    token: String,
    settings: Settings,
) -> Result<Router, StartupError> {
    router_with_reports(
        database_url,
        mock,
        token,
        settings,
        ReportOptions::default(),
    )
    .await
}

pub async fn router_with_reports(
    database_url: &str,
    mock: bool,
    token: String,
    settings: Settings,
    report_options: ReportOptions,
) -> Result<Router, StartupError> {
    if !mock && token.trim().is_empty() {
        return Err("CITYLENS_SERVICE_TOKEN is required outside MOCK".into());
    }
    if !(1..=86400).contains(&settings.offline_secs)
        || !(1..=3600).contains(&settings.current_window_secs)
        || [settings.density_weight, settings.flow_weight]
            .iter()
            .any(|v| !v.is_finite() || !(0.0..=1.0).contains(v))
        || [settings.density_reference, settings.flow_reference]
            .iter()
            .any(|v| !v.is_finite() || *v <= 0.0)
    {
        return Err("Invalid CityLens analytics or timeout settings".into());
    }

    let state = App {
        db: open_pool(if mock {
            "sqlite::memory:"
        } else {
            database_url
        })
        .await?,
        schema: Arc::new(schema::Schemas::load()?),
        settings,
        reports: Arc::new(reports::Reports::new(report_options)?),
        mock,
        token: token.into(),
        mock_clock: mock.then(now),
        dashboard: Arc::new(std::sync::Mutex::new(integration::DashboardCache::default())),
        operator: Arc::new(std::sync::Mutex::new(integration::Operator::default())),
        videos: Arc::new(videos::files::Config::from_env()?),
    };
    if mock {
        mock::seed(&state)
            .await
            .map_err(|error| format!("MOCK seed: {}", error.1))?;
    }

    let writes = Router::new()
        .route("/api/v1/cameras", post(cameras::create))
        .route(
            "/api/v1/cameras/{id}",
            axum::routing::patch(cameras::patch).delete(cameras::delete),
        )
        .route(
            "/api/v1/cameras/{id}/zones",
            axum::routing::put(cameras::put_zones),
        )
        .route("/api/v1/workers", post(ingest::register_worker))
        .route("/api/v1/workers/{id}/heartbeat", post(ingest::heartbeat))
        .route("/api/v1/ingest/events", post(ingest::event))
        .route("/api/v1/ingest/telemetry", post(ingest::telemetry))
        .route("/api/v1/ingest/visibility", post(ingest::visibility))
        .route("/api/v1/ingest/occupancy", post(ingest::occupancy))
        .route("/api/v1/ingest/geometry", post(ingest::geometry))
        .route_layer(middleware::from_fn_with_state(
            state.clone(),
            authorize_write,
        ));
    let engine = Router::new()
        .route(
            "/api/v1/engine/cameras/{id}/config",
            get(cameras::engine_config),
        )
        .route_layer(middleware::from_fn_with_state(state.clone(), authorize));

    let mut app = Router::new()
        .route(
            "/health",
            get(|| async { Json(json!({"status":"ok","stage":"mvp"})) }),
        )
        .route("/api/v1/info", get(info))
        .route("/api/v1/cameras", get(cameras::list))
        .route("/api/v1/cameras/{id}", get(cameras::get))
        .route("/api/v1/cameras/{id}/zones", get(cameras::zones))
        .route("/api/v1/cameras/{id}/stats", get(analytics::stats))
        .route(
            "/api/v1/cameras/{id}/zones/{zone}/analytics",
            get(analytics::zone_analytics),
        )
        .route(
            "/api/v1/cameras/{id}/zones/{zone}/geometry",
            get(analytics::latest_geometry),
        )
        .route(
            "/api/v1/cameras/{id}/visibility",
            get(ingest::latest_visibility),
        )
        .route(
            "/api/v1/cameras/{id}/telemetry",
            get(ingest::latest_telemetry),
        )
        .route("/api/v1/workers", get(ingest::workers))
        .route(
            "/api/v1/operator/session",
            post(integration::login).delete(integration::logout),
        )
        .route(
            "/api/v1/operator/media-access",
            get(integration::media_authorize),
        )
        .route("/api/v1/dashboard", get(integration::dashboard))
        .route("/api/v1/timeline", get(integration::timeline))
        .route("/api/v1/cameras/{id}/media", get(integration::media))
        .merge(reports::routes(state.clone()))
        .merge(videos::routes(&state))
        .merge(live_media::routes(state.clone()))
        .merge(writes)
        .merge(engine);
    if mock {
        app = app.route("/mock/telemetry", get(mock::legacy_telemetry));
    }
    Ok(app
        .layer(middleware::from_fn_with_state(
            state.clone(),
            invalidate_dashboard,
        ))
        .layer(DefaultBodyLimit::max(256 * 1024))
        .with_state(state))
}

async fn info(State(app): State<App>) -> Json<Value> {
    Json(json!({"synthetic": app.mock}))
}

fn authenticated(app: &App, request: &Request) -> bool {
    !app.token.is_empty()
        && request
            .headers()
            .get(header::AUTHORIZATION)
            .and_then(|value| value.to_str().ok())
            .and_then(|value| value.split_once(' '))
            .filter(|(scheme, _)| scheme.eq_ignore_ascii_case("Bearer"))
            .is_some_and(|(_, token)| bool::from(token.as_bytes().ct_eq(app.token.as_bytes())))
}

async fn authorize(State(app): State<App>, request: Request, next: Next) -> ApiResult<Response> {
    if !authenticated(&app, &request) {
        return Err(ApiError(
            StatusCode::UNAUTHORIZED,
            "Invalid service token".into(),
        ));
    }
    Ok(next.run(request).await)
}

async fn authorize_write(
    State(app): State<App>,
    request: Request,
    next: Next,
) -> ApiResult<Response> {
    if app.mock {
        return Err(ApiError(StatusCode::FORBIDDEN, "MOCK is read-only".into()));
    }
    let operator_route = request.uri().path() == "/api/v1/reports"
        || request
            .uri()
            .path()
            .starts_with("/api/v1/report-districts/");
    if operator_route && integration::operator_authenticated(&app, &request) {
        return Ok(next.run(request).await);
    }
    authorize(State(app), request, next).await
}

pub(crate) fn parse_time(value: &str) -> ApiResult<i64> {
    if !value.ends_with('Z') {
        return Err(ApiError::bad("Timestamp must be UTC with a Z suffix"));
    }
    DateTime::parse_from_rfc3339(value)
        .map(|time| time.timestamp_millis())
        .map_err(|_| ApiError::bad("Invalid timestamp"))
}

pub(crate) fn timestamp(ms: i64) -> String {
    DateTime::from_timestamp_millis(ms)
        .expect("validated or server timestamp")
        .to_rfc3339_opts(SecondsFormat::Millis, true)
}

pub(crate) fn now() -> i64 {
    Utc::now().timestamp_millis()
}

pub(crate) fn field<'a>(value: &'a Value, key: &str) -> &'a str {
    value[key].as_str().expect("validated string field")
}

pub(crate) fn decode(payload: &str) -> ApiResult<Value> {
    serde_json::from_str(payload).map_err(|_| ApiError::internal())
}

pub(crate) fn worker_online(last_seen: i64, current: i64, settings: Settings) -> bool {
    current - last_seen < settings.offline_secs as i64 * 1000
}

async fn invalidate_dashboard(State(app): State<App>, request: Request, next: Next) -> Response {
    let changes = !matches!(
        *request.method(),
        axum::http::Method::GET | axum::http::Method::HEAD
    );
    let response = next.run(request).await;
    if changes && response.status().is_success() {
        if let Ok(mut cache) = app.dashboard.lock() {
            cache.generation = cache.generation.wrapping_add(1);
            cache.entries.clear();
        }
    }
    response
}
