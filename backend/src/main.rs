use std::{env, io};
use tokio::net::TcpListener;

#[tokio::main]
async fn main() -> io::Result<()> {
    let bind = env::var("CITYLENS_BIND").unwrap_or_else(|_| "127.0.0.1:8080".into());
    let mode = env::var("CITYLENS_MODE").unwrap_or_else(|_| "LOCAL".into());
    let mock = match mode.as_str() {
        "LOCAL" | "DISTRIBUTED" => false,
        "MOCK" => true,
        _ => {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "Invalid CITYLENS_MODE",
            ))
        }
    };
    let listener = TcpListener::bind(bind).await?;
    axum::serve(listener, citylens_backend::router(mock)).await
}
