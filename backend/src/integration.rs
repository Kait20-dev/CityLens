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
    Ok(Json(result))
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
            let q = analytics::AnalyticsQuery {
                interval_start: Some(query.interval_start.clone()),
                interval_end: Some(query.interval_end.clone()),
            };
            resources.insert(
                format!("{zp}/analytics"),
                analytics::zone_analytics(State(app.clone()), Path((id.clone(), zid)), Query(q))
                    .await?
                    .0,
            );
        }
    }
    let result = json!({"timestamp":crate::timestamp(app.clock()),"resources":resources,"synthetic":app.mock});
    if result.to_string().len() > 2_000_000 {
        return Err(crate::ApiError::bad("Dashboard response limit exceeded"));
    }
    Ok(Json(result))
}

fn same_origin(request: &axum::extract::Request) -> bool {
    let host = request.headers().get("host").and_then(|v| v.to_str().ok());
    let origin = request
        .headers()
        .get("origin")
        .and_then(|v| v.to_str().ok());
    match (host, origin) {
        (Some(host), Some(origin)) => {
            origin
                .strip_prefix("https://")
                .or_else(|| origin.strip_prefix("http://"))
                == Some(host)
        }
        _ => false,
    }
}

pub(crate) fn operator_authenticated(app: &App, request: &axum::extract::Request) -> bool {
    use subtle::ConstantTimeEq;
    same_origin(request)
        && request
            .headers()
            .get("cookie")
            .and_then(|v| v.to_str().ok())
            .is_some_and(|cookies| {
                cookies
                    .split(';')
                    .filter_map(|c| c.trim().strip_prefix("citylens_operator="))
                    .any(|value| {
                        bool::from(value.as_bytes().ct_eq(app.operator_session.as_bytes()))
                    })
            })
}

#[derive(Deserialize)]
pub(crate) struct Login {
    password: String,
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
    let data = axum::body::to_bytes(request.into_body(), 1024)
        .await
        .map_err(|_| crate::ApiError::bad("Login body too large"))?;
    let body: Login =
        serde_json::from_slice(&data).map_err(|_| crate::ApiError::bad("Invalid login"))?;
    if !bool::from(password.as_bytes().ct_eq(body.password.as_bytes())) {
        tokio::time::sleep(std::time::Duration::from_secs(1)).await;
        return Err(crate::ApiError(
            axum::http::StatusCode::UNAUTHORIZED,
            "Invalid operator credentials".into(),
        ));
    }
    let secure = std::env::var("CITYLENS_OPERATOR_HTTPS").as_deref() == Ok("true");
    Ok((
        [(
            axum::http::header::SET_COOKIE,
            format!(
                "citylens_operator={}; HttpOnly; SameSite=Strict; Path=/api/v1; Max-Age=3600{}",
                app.operator_session,
                if secure { "; Secure" } else { "" }
            ),
        )],
        axum::http::StatusCode::NO_CONTENT,
    )
        .into_response())
}
