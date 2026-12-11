use crate::{analytics, cameras, ingest, ApiResult, App};
use axum::{
    extract::{Path, Query, State},
    Json,
};
use serde::Deserialize;
use serde_json::{json, Value};

#[derive(Deserialize)]
pub(crate) struct DashboardQuery {
    interval_start: String,
    interval_end: String,
}

pub(crate) async fn media(
    State(app): State<App>,
    Path(id): Path<String>,
) -> ApiResult<Json<Value>> {
    cameras::require_camera(&app, &id).await?;
    // The operator publishes only processed output under an encoded camera directory.
    // No original camera URI participates in constructing browser links.
    let safe = id
        .bytes()
        .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_'));
    let root = std::env::var("CITYLENS_MEDIA_ROOT").unwrap_or_else(|_| "media.local".into());
    let mut result = json!({"camera_id":id,"archive":null,"preview":null,"live":null});
    if safe {
        for (key, file) in [
            ("archive", "processed.mp4"),
            ("preview", "preview.jpg"),
            ("live", "index.m3u8"),
        ] {
            if std::path::Path::new(&root).join(&id).join(file).is_file() {
                result[key] = json!(format!("/media/{id}/{file}"));
            }
        }
    }
    if let Some(playlist) = crate::live_media::playlist(&id).await {
        result["live"] = json!(playlist);
    }
    Ok(Json(result))
}

#[derive(Deserialize)]
pub(crate) struct TimelineQuery {
    interval_start: String,
    interval_end: String,
    step_sec: i64,
}

pub(crate) async fn timeline(
    State(app): State<App>,
    Query(query): Query<TimelineQuery>,
) -> ApiResult<Json<Value>> {
    let start = crate::parse_time(&query.interval_start)?;
    let end = crate::parse_time(&query.interval_end)?;
    let step = query
        .step_sec
        .checked_mul(1000)
        .ok_or_else(|| crate::ApiError::bad("Invalid step_sec"))?;
    Ok(Json(
        crate::reports::analysis::timeline(&app, start, end, step).await?,
    ))
}

#[derive(Default)]
pub(crate) struct DashboardCache {
    pub generation: u64,
    pub entries: std::collections::HashMap<String, (std::time::Instant, Value)>,
}

pub(crate) async fn dashboard(
    State(app): State<App>,
    Query(query): Query<DashboardQuery>,
) -> ApiResult<Json<Value>> {
    let start = crate::parse_time(&query.interval_start)?;
    let end = crate::parse_time(&query.interval_end)?;
    if !(60_000..=86_400_000).contains(&(end - start)) {
        return Err(crate::ApiError::bad(
            "Dashboard interval must be one minute to 24 hours",
        ));
    }
    let key = format!("{start}:{end}");
    let generation = {
        let cache = app
            .dashboard
            .lock()
            .map_err(|_| crate::ApiError::internal())?;
        if std::env::var("CITYLENS_DASHBOARD_CACHE").as_deref() != Ok("false") {
            if let Some((at, value)) = cache
                .entries
                .get(&key)
                .filter(|(at, _)| at.elapsed().as_secs() < 5)
            {
                let mut value = value.clone();
                value["cache"] =
                    json!({"hit":true,"age_ms":at.elapsed().as_millis(),"ttl_ms":5000});
                return Ok(Json(value));
            }
        }
        cache.generation
    };
    let Json(cameras) = cameras::list(State(app.clone())).await?;
    if cameras.len() > 64 {
        return Err(crate::ApiError::bad("Dashboard limit is 64 cameras"));
    }
    let mut resources = serde_json::Map::new();
    resources.insert("/api/v1/cameras".into(), json!(cameras));
    resources.insert("/health".into(), json!({"status":"ok"}));
    resources.insert("/api/v1/info".into(), json!({"synthetic":app.mock}));
    resources.insert(
        "/api/v1/workers".into(),
        json!(ingest::workers(State(app.clone())).await?.0),
    );
    for camera in &cameras {
        let id = crate::field(camera, "id").to_owned();
        let path = format!("/api/v1/cameras/{id}");
        let zones = cameras::zones(State(app.clone()), Path(id.clone()))
            .await?
            .0;
        if zones.len() > 64 {
            return Err(crate::ApiError::bad("Dashboard zone limit exceeded"));
        }
        resources.insert(format!("{path}/zones"), json!(zones));
        if let Ok(Json(v)) = ingest::latest_telemetry(State(app.clone()), Path(id.clone())).await {
            resources.insert(format!("{path}/telemetry"), v);
        }
        if let Ok(Json(v)) = ingest::latest_visibility(State(app.clone()), Path(id.clone())).await {
            resources.insert(format!("{path}/visibility"), v);
        }
        resources.insert(
            format!("{path}/media"),
            media(State(app.clone()), Path(id.clone())).await?.0,
        );
        for zone in &zones {
            if zone["type"] != "polygon" {
                continue;
            }
            let zid = crate::field(zone, "id").to_owned();
            let zp = format!("{path}/zones/{zid}");
            if let Ok(Json(v)) =
                analytics::latest_geometry(State(app.clone()), Path((id.clone(), zid.clone())))
                    .await
            {
                resources.insert(format!("{zp}/geometry"), v);
            }
        }
    }
    let summary = crate::reports::analysis::dashboard_summary(&app, start, end).await?;
    // Dashboard and Reports use the same time-weighted aggregates.
    for camera in summary["cameras"].as_array().into_iter().flatten() {
        let id = crate::field(camera, "camera_id");
        resources.insert(
            format!("/api/v1/cameras/{id}/directions"),
            camera["directions"].clone(),
        );
        for zone in camera["zones"].as_array().into_iter().flatten() {
            let zid = crate::field(zone, "zone_id");
            let m = &zone["metrics"];
            resources.insert(format!("/api/v1/cameras/{id}/zones/{zid}/analytics"),json!({
                "people_count":m["mean_occupancy_people"],"density_per_m2":m["mean_density_per_m2"],
                "flow_per_min":m["flow_per_min"],"occupancy_score":m["occupancy_score"],
                "crossings":m["forward_crossings"].as_u64().zip(m["backward_crossings"].as_u64()).map(|(a,b)|a+b),
                "data_quality":m["data_quality"],"interval_end":query.interval_end
            }));
        }
    }
    let result = json!({"timestamp":crate::timestamp(app.clock()),"resources":resources,
        "synthetic":app.mock,"metrics":summary["metrics"],"peak":summary["peak"],"history":summary["history"],
        "events":summary["events"],"cache":{"hit":false,"age_ms":0,"ttl_ms":5000}});

    if result.to_string().len() > 2_000_000 {
        return Err(crate::ApiError::bad("Dashboard response limit exceeded"));
    }
    {
        let mut cache = app
            .dashboard
            .lock()
            .map_err(|_| crate::ApiError::internal())?;
        if cache.generation == generation {
            if cache.entries.len() >= 16 {
                cache.entries.clear();
            }
            cache
                .entries
                .insert(key, (std::time::Instant::now(), result.clone()));
        }
    }
    Ok(Json(result))
}

fn same_origin(request: &axum::extract::Request) -> bool {
    let host = request.headers().get("host").and_then(|v| v.to_str().ok());
    let origin = request
        .headers()
        .get("origin")
        .and_then(|v| v.to_str().ok());
    let secure = std::env::var("CITYLENS_OPERATOR_HTTPS").as_deref() == Ok("true");
    match (host, origin) {
        (Some(host), Some(origin)) => {
            origin == format!("{}://{host}", if secure { "https" } else { "http" })
        }
        _ => false,
    }
}

#[derive(Default)]
pub(crate) struct Operator {
    sessions: std::collections::HashMap<String, i64>,
    attempts: Vec<i64>,
}

fn cookie(request: &axum::extract::Request) -> Option<&str> {
    request
        .headers()
        .get("cookie")?
        .to_str()
        .ok()?
        .split(';')
        .find_map(|c| c.trim().strip_prefix("citylens_operator="))
}

pub(crate) fn session(app: &App, request: &axum::extract::Request) -> bool {
    cookie(request).is_some_and(|key| {
        let Ok(mut auth) = app.operator.lock() else {
            return false;
        };
        auth.sessions.retain(|_, expiry| *expiry > crate::now());
        auth.sessions.contains_key(key)
    })
}

pub(crate) fn operator_authenticated(app: &App, request: &axum::extract::Request) -> bool {
    same_origin(request) && session(app, request)
}

#[derive(Deserialize)]
struct Login {
    password: String,
}

fn session_cookie(value: &str, seconds: u64) -> String {
    format!(
        "citylens_operator={value}; HttpOnly; SameSite=Strict; Path=/; Max-Age={seconds}{}",
        if std::env::var("CITYLENS_OPERATOR_HTTPS").as_deref() == Ok("true") {
            "; Secure"
        } else {
            ""
        }
    )
}

pub(crate) async fn login(
    State(app): State<App>,
    request: axum::extract::Request,
) -> ApiResult<axum::response::Response> {
    use axum::response::IntoResponse;
    use subtle::ConstantTimeEq;
    if !same_origin(&request) {
        return Err(crate::ApiError(
            axum::http::StatusCode::FORBIDDEN,
            "Same-origin login required".into(),
        ));
    }
    let password = std::env::var("CITYLENS_OPERATOR_PASSWORD").unwrap_or_default();
    if password.len() < 16 {
        return Err(crate::ApiError(
            axum::http::StatusCode::SERVICE_UNAVAILABLE,
            "Operator login not configured".into(),
        ));
    }
    {
        let mut auth = app
            .operator
            .lock()
            .map_err(|_| crate::ApiError::internal())?;
        let now = crate::now();
        auth.attempts.retain(|at| *at > now - 60_000);
        if auth.attempts.len() >= 5 {
            return Err(crate::ApiError(
                axum::http::StatusCode::TOO_MANY_REQUESTS,
                "Login rate limit; retry in one minute".into(),
            ));
        }
        auth.attempts.push(now);
    }
    let data = axum::body::to_bytes(request.into_body(), 1024)
        .await
        .map_err(|_| crate::ApiError::bad("Login body too large"))?;
    let body: Login =
        serde_json::from_slice(&data).map_err(|_| crate::ApiError::bad("Invalid login"))?;
    if !bool::from(password.as_bytes().ct_eq(body.password.as_bytes())) {
        return Err(crate::ApiError(
            axum::http::StatusCode::UNAUTHORIZED,
            "Invalid operator credentials".into(),
        ));
    }
    let key = uuid::Uuid::new_v4().to_string();
    {
        let mut auth = app
            .operator
            .lock()
            .map_err(|_| crate::ApiError::internal())?;
        auth.sessions.retain(|_, expiry| *expiry > crate::now());
        if auth.sessions.len() >= 128 {
            return Err(crate::ApiError::conflict("Session capacity reached"));
        }
        auth.sessions.insert(key.clone(), crate::now() + 3_600_000);
    }
    Ok((
        [(axum::http::header::SET_COOKIE, session_cookie(&key, 3600))],
        axum::http::StatusCode::NO_CONTENT,
    )
        .into_response())
}

pub(crate) async fn logout(
    State(app): State<App>,
    request: axum::extract::Request,
) -> ApiResult<axum::response::Response> {
    use axum::response::IntoResponse;
    if !same_origin(&request) {
        return Err(crate::ApiError(
            axum::http::StatusCode::FORBIDDEN,
            "Same-origin logout required".into(),
        ));
    }
    if let Some(key) = cookie(&request) {
        app.operator
            .lock()
            .map_err(|_| crate::ApiError::internal())?
            .sessions
            .remove(key);
    }
    Ok((
        [(axum::http::header::SET_COOKIE, session_cookie("", 0))],
        axum::http::StatusCode::NO_CONTENT,
    )
        .into_response())
}

pub(crate) async fn media_authorize(
    State(app): State<App>,
    request: axum::extract::Request,
) -> ApiResult<axum::http::StatusCode> {
    if !session(&app, &request) && !crate::authenticated(&app, &request) {
        return Err(crate::ApiError(
            axum::http::StatusCode::UNAUTHORIZED,
            "Media session required".into(),
        ));
    }
    Ok(axum::http::StatusCode::NO_CONTENT)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[tokio::test]
    async fn expired_operator_session_is_rejected_server_side() {
        let app = App {
            db: crate::open_pool("sqlite::memory:").await.unwrap(),
            schema: std::sync::Arc::new(crate::schema::Schemas::load().unwrap()),
            settings: crate::Settings::default(),
            reports: std::sync::Arc::new(
                crate::reports::Reports::new(crate::ReportOptions::default()).unwrap(),
            ),
            mock: false,
            token: "synthetic-token".into(),
            mock_clock: None,
            dashboard: Default::default(),
            operator: Default::default(),
            videos: std::sync::Arc::new(crate::videos::files::Config::from_env().unwrap()),
        };
        app.operator
            .lock()
            .unwrap()
            .sessions
            .insert("expired".into(), crate::now() - 1);
        let request = axum::http::Request::builder()
            .header("cookie", "citylens_operator=expired")
            .body(axum::body::Body::empty())
            .unwrap();
        assert!(!session(&app, &request));
        assert!(app.operator.lock().unwrap().sessions.is_empty());
    }
}
