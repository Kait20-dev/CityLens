use std::{env, str::FromStr};

use citylens_backend::{router_with_reports, ReportOptions, Settings, StartupError};
use tokio::net::TcpListener;

fn setting<T: FromStr>(name: &str, default: T) -> Result<T, StartupError> {
    match env::var(name) {
        Ok(value) => value.parse().map_err(|_| format!("Invalid {name}").into()),
        Err(env::VarError::NotPresent) => Ok(default),
        Err(error) => Err(error.into()),
    }
}

fn optional_setting(name: &str) -> Option<String> {
    env::var(name).ok().filter(|value| !value.trim().is_empty())
}

#[tokio::main]
async fn main() -> Result<(), StartupError> {
    let bind = setting("CITYLENS_BIND", "127.0.0.1:8080".to_owned())?;
    let mode = setting("CITYLENS_MODE", "LOCAL".to_owned())?;
    let mock = match mode.as_str() {
        "LOCAL" | "DISTRIBUTED" => false,
        "MOCK" => true,
        _ => return Err("Invalid CITYLENS_MODE".into()),
    };
    let defaults = Settings::default();
    let settings = Settings {
        offline_secs: setting("CITYLENS_OFFLINE_SECS", defaults.offline_secs)?,
        current_window_secs: setting("CITYLENS_CURRENT_WINDOW_SECS", defaults.current_window_secs)?,
        density_weight: setting("CITYLENS_DENSITY_WEIGHT", defaults.density_weight)?,
        flow_weight: setting("CITYLENS_FLOW_WEIGHT", defaults.flow_weight)?,
        density_reference: setting("CITYLENS_DENSITY_REFERENCE", defaults.density_reference)?,
        flow_reference: setting("CITYLENS_FLOW_REFERENCE", defaults.flow_reference)?,
    };
    let database = setting("CITYLENS_DATABASE_URL", "sqlite://citylens.db".to_owned())?;
    let token = setting("CITYLENS_SERVICE_TOKEN", String::new())?;
    let reports = ReportOptions {
        provider: setting("CITYLENS_REPORT_PROVIDER", "deterministic".to_owned())?,
        model: setting("CITYLENS_REPORT_MODEL", String::new())?,
        url: optional_setting("CITYLENS_REPORT_URL"),
        api_key: optional_setting("CITYLENS_REPORT_API_KEY"),
        timeout_seconds: setting("CITYLENS_REPORT_TIMEOUT_SECS", 20)?,
        concurrency: setting("CITYLENS_REPORT_CONCURRENCY", 2)?,
    };
    let app = router_with_reports(&database, mock, token, settings, reports).await?;
    let listener = TcpListener::bind(bind).await?;
    axum::serve(listener, app).await?;
    Ok(())
}
