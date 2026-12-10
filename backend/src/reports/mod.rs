pub(crate) mod analysis;
mod export;
mod provider;

use std::{sync::Arc, time::Duration};

use axum::{
    extract::{Path, Query, State},
    http::StatusCode,
    middleware,
    response::Response,
    routing::{get, post, put},
    Json, Router,
};
use serde::Deserialize;
use serde_json::{json, Value};
use tokio::sync::Semaphore;
use uuid::Uuid;

use crate::{authorize_write, decode, now, timestamp, ApiError, ApiResult, App, StartupError};

pub struct ReportOptions {
    pub provider: String,
    pub model: String,
    pub url: Option<String>,
    pub api_key: Option<String>,
    pub timeout_seconds: u64,
    pub concurrency: usize,
}

impl Default for ReportOptions {
    fn default() -> Self {
        Self {
            provider: "deterministic".into(),
            model: String::new(),
            url: None,
            api_key: None,
            timeout_seconds: 20,
            concurrency: 2,
        }
    }
}

pub(crate) struct Reports {
    provider: Option<Box<dyn provider::Provider>>,
    slots: Arc<Semaphore>,
    reads: Arc<Semaphore>,
}

impl Reports {
    pub(crate) fn new(options: ReportOptions) -> Result<Self, StartupError> {
        if !(1..=90).contains(&options.timeout_seconds) || !(1..=8).contains(&options.concurrency) {
            return Err("Invalid report concurrency or timeout".into());
        }
        Ok(Self {
            provider: provider::configured(
                &options.provider,
                options.model,
                options.url,
                options.api_key,
                Duration::from_secs(options.timeout_seconds),
            )?,
            slots: Arc::new(Semaphore::new(options.concurrency)),
            reads: Arc::new(Semaphore::new(2)),
        })
    }
}

pub(crate) fn routes(app: App) -> Router<App> {
    let mut generate = Router::new().route("/api/v1/reports", post(create));
    if !app.mock {
        generate =
            generate.route_layer(middleware::from_fn_with_state(app.clone(), authorize_write));
    }
    let districts_write = Router::new()
        .route("/api/v1/report-districts/{id}", put(put_district))
        .route_layer(middleware::from_fn_with_state(app, authorize_write));
    Router::new()
        .route("/api/v1/report-districts", get(districts))
        .route("/api/v1/analytics/summary", post(summary))
        .route("/api/v1/reports", get(list))
        .route("/api/v1/reports/{id}", get(detail))
        .route("/api/v1/reports/{id}/status", get(status))
        .route("/api/v1/reports/{id}/export/{format}", get(download))
        .merge(generate)
        .merge(districts_write)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct District {
    camera_ids: Vec<String>,
}

async fn districts(State(app): State<App>) -> ApiResult<Json<Value>> {
    let rows: Vec<(String, Option<String>)> = sqlx::query_as(
        "SELECT d.id,c.camera_id FROM report_districts d
         LEFT JOIN report_district_cameras c ON c.district_id = d.id ORDER BY d.id,c.camera_id",
    )
    .fetch_all(&app.db)
    .await?;
    let mut result = std::collections::BTreeMap::<String, Vec<String>>::new();
    for (id, camera) in rows {
        result.entry(id).or_default().extend(camera);
    }
    Ok(Json(json!(result
        .into_iter()
        .map(|(id, camera_ids)| json!({"id":id,"camera_ids":camera_ids}))
        .collect::<Vec<_>>())))
}

async fn put_district(
    State(app): State<App>,
    Path(id): Path<String>,
    Json(body): Json<District>,
) -> ApiResult<StatusCode> {
    if !analysis::valid_id(&id)
        || body.camera_ids.len() > 64
        || body.camera_ids.iter().any(|id| !analysis::valid_id(id))
    {
        return Err(ApiError::bad("Invalid district id or camera list"));
    }
    let mut tx = app.db.begin_with("BEGIN IMMEDIATE").await?;
    sqlx::query("INSERT INTO report_districts(id) VALUES (?) ON CONFLICT DO NOTHING")
        .bind(&id)
        .execute(&mut *tx)
        .await?;
    sqlx::query("DELETE FROM report_district_cameras WHERE district_id=?")
        .bind(&id)
        .execute(&mut *tx)
        .await?;
    for camera in body.camera_ids {
        sqlx::query("INSERT INTO report_district_cameras(district_id,camera_id) VALUES (?,?) ON CONFLICT DO NOTHING")
            .bind(&id).bind(camera).execute(&mut *tx).await?;
    }
    tx.commit().await?;
    Ok(StatusCode::NO_CONTENT)
}

fn busy() -> ApiError {
    ApiError(
        StatusCode::TOO_MANY_REQUESTS,
        "Report capacity reached; retry later".into(),
    )
}

async fn calculate(app: &App, selection: &analysis::Selection) -> ApiResult<Value> {
    let _permit = app.reports.reads.try_acquire().map_err(|_| busy())?;
    analysis::summarize(app, selection).await
}

async fn summary(
    State(app): State<App>,
    Json(selection): Json<analysis::Selection>,
) -> ApiResult<Json<Value>> {
    Ok(Json(calculate(&app, &selection).await?))
}

async fn create(
    State(app): State<App>,
    Json(selection): Json<analysis::Selection>,
) -> ApiResult<(StatusCode, Json<Value>)> {
    let permit = app
        .reports
        .slots
        .clone()
        .try_acquire_owned()
        .map_err(|_| busy())?;
    // Freeze the facts before accepting a job. No database transaction spans the LLM call.
    let summary = calculate(&app, &selection).await?;
    let id = Uuid::new_v4().to_string();
    let created = now();
    sqlx::query("INSERT INTO reports(id,created_ms,updated_ms,state) VALUES (?,?,?,'running')")
        .bind(&id)
        .bind(created)
        .bind(created)
        .execute(&app.db)
        .await?;
    let job = id.clone();
    tokio::spawn(async move {
        let _permit = permit;
        let document = generate(&app.reports, summary).await;
        if sqlx::query("UPDATE reports SET state='completed',body=?,updated_ms=? WHERE id=? AND state='running'")
            .bind(document.to_string()).bind(now()).bind(&job).execute(&app.db).await.is_err()
        {
            eprintln!("CityLens report job could not persist its result");
            let _ = sqlx::query("UPDATE reports SET state='failed',updated_ms=? WHERE id=? AND state='running'")
                .bind(now()).bind(&job).execute(&app.db).await;
        }
    });
    Ok((
        StatusCode::ACCEPTED,
        Json(json!({"id":id,"status":"running","created_at":timestamp(created)})),
    ))
}

async fn generate(reports: &Reports, summary: Value) -> Value {
    let allowed: Vec<_> = provider::TOPICS
        .into_iter()
        .filter(|t| {
            summary["anomaly_counts"][t.id()]
                .as_u64()
                .unwrap_or_default()
                > 0
        })
        .collect();
    let mut reason = None;
    let mut source = "deterministic";
    let mut topics = allowed.iter().take(3).copied().collect::<Vec<_>>();
    if let Some(provider) = &reports.provider {
        let input = provider::context(&summary, &allowed);
        match provider
            .choose(&input)
            .await
            .and_then(|out| provider::interpret(&out, &allowed))
        {
            Ok(valid) => {
                topics = valid;
                source = "llm";
            }
            Err(error) => {
                reason = Some(error);
            }
        }
    }
    let cameras = summary["cameras"].as_array().map_or(0, Vec::len);
    let quality = summary["metrics"]["data_quality"]
        .as_str()
        .unwrap_or("unavailable");
    json!({
        "analysis":summary,
        "generation":{"source":source,"provider":reports.provider.as_ref().map(|driver| driver.name()),"fallback_reason":reason},
        "sections":{
            "summary": if quality == "unavailable" { "В выбранном окне нет достаточных наблюдений для оценки." }
                else { "Показатели рассчитаны по доступным интервалам наблюдения." },
            "key_metrics":summary["metrics"],
            "problem_areas":summary["anomalies"],
            "flow_dynamics":summary["comparison"],
            "data_quality":{"status":quality,"selected_cameras":cameras,"insufficient_cameras":summary["insufficient_cameras"]},
            "hypotheses":topics.iter().map(|t| json!({"topic":t.id(),"text":t.hypothesis()})).collect::<Vec<_>>(),
            "recommendations":topics.iter().map(|t| json!({"topic":t.id(),"text":t.recommendation()})).collect::<Vec<_>>(),
            "limitations":[
                "Пересечения контрольных линий не являются количеством уникальных людей.",
                "Отсутствующие метрические размеры исключают соответствующие зоны из метрических расчётов.",
                "Статистическое отклонение не доказывает опасность или её причину.",
                "Обозначения гипотез требуют независимой проверки."
            ]
        }
    })
}

type Stored = (String, i64, i64, String, Option<String>);

async fn recover_stale(app: &App) -> ApiResult<()> {
    sqlx::query(
        "UPDATE reports SET state='failed',updated_ms=? WHERE state='running' AND updated_ms<?",
    )
    .bind(now())
    .bind(now() - 180_000)
    .execute(&app.db)
    .await?;
    Ok(())
}

async fn find(app: &App, id: &str) -> ApiResult<Stored> {
    let mut row: Stored =
        sqlx::query_as("SELECT id,created_ms,updated_ms,state,body FROM reports WHERE id=?")
            .bind(id)
            .fetch_optional(&app.db)
            .await?
            .ok_or_else(|| ApiError::missing("Report not found"))?;
    if row.3 == "running" && row.2 < now() - 180_000 {
        recover_stale(app).await?;
        row = sqlx::query_as("SELECT id,created_ms,updated_ms,state,body FROM reports WHERE id=?")
            .bind(id)
            .fetch_one(&app.db)
            .await?;
    }
    Ok(row)
}

fn metadata(id: String, created: i64, updated: i64, status: String) -> Value {
    json!({"id":id,"created_at":timestamp(created),"updated_at":timestamp(updated),"status":status})
}

async fn status(State(app): State<App>, Path(id): Path<String>) -> ApiResult<Json<Value>> {
    let (id, created, updated, state, _) = find(&app, &id).await?;
    Ok(Json(metadata(id, created, updated, state)))
}

async fn detail(State(app): State<App>, Path(id): Path<String>) -> ApiResult<Json<Value>> {
    let (id, created, updated, state, body) = find(&app, &id).await?;
    let mut report = metadata(id, created, updated, state);
    report["document"] = body
        .as_deref()
        .map(decode)
        .transpose()?
        .unwrap_or(Value::Null);
    Ok(Json(report))
}

#[derive(Deserialize)]
struct Pages {
    limit: Option<u32>,
    offset: Option<u32>,
}

async fn list(State(app): State<App>, Query(page): Query<Pages>) -> ApiResult<Json<Vec<Value>>> {
    recover_stale(&app).await?;
    let rows: Vec<(String, i64, i64, String)> = sqlx::query_as(
        "SELECT id,created_ms,updated_ms,state FROM reports ORDER BY created_ms DESC,id DESC LIMIT ? OFFSET ?"
    ).bind(page.limit.unwrap_or(25).clamp(1,100)).bind(page.offset.unwrap_or_default())
        .fetch_all(&app.db).await?;
    Ok(Json(
        rows.into_iter()
            .map(|(id, c, u, s)| metadata(id, c, u, s))
            .collect(),
    ))
}

async fn download(
    State(app): State<App>,
    Path((id, format)): Path<(String, String)>,
) -> ApiResult<Response> {
    let (_, _, _, _, body) = find(&app, &id).await?;
    let body = body.ok_or_else(|| ApiError::conflict("Report is not available for export"))?;
    export::render(&format, &decode(&body)?)
}
