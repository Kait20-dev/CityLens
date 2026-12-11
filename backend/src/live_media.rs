use std::{path::PathBuf, time::Duration};

use axum::{
    body::to_bytes,
    extract::{Path, Request},
    http::{header, StatusCode},
    middleware,
    response::{IntoResponse, Response},
    routing::{get, put},
    Router,
};
use tokio::fs;
use uuid::Uuid;

use crate::{
    authorize_write,
    videos::files::{file_body, write_body},
    ApiError, ApiResult, App,
};

pub(crate) fn routes(app: App) -> Router<App> {
    Router::new()
        .route("/api/v1/live-media/{camera}/{file}", get(play))
        .merge(
            Router::new()
                .route("/api/v1/live-media/{camera}/{file}", put(publish))
                .route_layer(middleware::from_fn_with_state(app, authorize_write)),
        )
}

// Only the explicitly configured public stream can bypass operator media access.
fn directory(camera: &str) -> ApiResult<PathBuf> {
    if camera.is_empty()
        || !camera
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'_' | b'-'))
        || std::env::var("CITYLENS_PUBLIC_LIVE_CAMERA").as_deref() != Ok(camera)
    {
        return Err(ApiError::missing("Public live stream unavailable"));
    }
    let root = std::env::var_os("CITYLENS_MEDIA_ROOT")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("media.local"));
    Ok(root.join(".public-live").join(camera))
}

fn segment(file: &str) -> bool {
    file.strip_suffix(".ts").is_some_and(|stem| {
        !stem.is_empty()
            && stem.len() <= 120
            && stem
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_'))
    })
}

pub(crate) async fn playlist(camera: &str) -> Option<String> {
    let directory = directory(camera).ok()?;
    let age = fs::metadata(directory.join("index.m3u8"))
        .await
        .ok()?
        .modified()
        .ok()?
        .elapsed()
        .ok()?;
    (age < Duration::from_secs(45)).then(|| format!("/api/v1/live-media/{camera}/index.m3u8"))
}

async fn play(Path((camera, file)): Path<(String, String)>) -> ApiResult<Response> {
    let directory = directory(&camera)?;
    let content_type = match file.as_str() {
        "index.m3u8" if playlist(&camera).await.is_some() => "application/vnd.apple.mpegurl",
        _ if segment(&file) => "video/mp2t",
        _ => return Err(ApiError::missing("Live media unavailable")),
    };
    let (body, length) = file_body(&directory.join(file)).await?;
    Ok((
        [
            (header::CONTENT_TYPE, content_type.to_owned()),
            (header::CONTENT_LENGTH, length.to_string()),
            (header::CACHE_CONTROL, "no-store".to_owned()),
        ],
        body,
    )
        .into_response())
}

fn segment_names(playlist: &str) -> ApiResult<Vec<&str>> {
    if playlist.lines().next() != Some("#EXTM3U") {
        return Err(ApiError::bad("Invalid live playlist"));
    }
    let mut segments = Vec::new();
    for line in playlist.lines().skip(1).filter(|line| !line.is_empty()) {
        if segment(line) {
            segments.push(line);
        } else if line != "#EXT-X-DISCONTINUITY"
            && line != "#EXT-X-INDEPENDENT-SEGMENTS"
            && !line.split_once(':').is_some_and(|(tag, value)| {
                matches!(
                    tag,
                    "#EXT-X-VERSION"
                        | "#EXT-X-TARGETDURATION"
                        | "#EXT-X-MEDIA-SEQUENCE"
                        | "#EXT-X-DISCONTINUITY-SEQUENCE"
                        | "#EXTINF"
                        | "#EXT-X-PROGRAM-DATE-TIME"
                ) && !value.contains(['/', '"', '<', '>'])
            })
        {
            return Err(ApiError::bad("Unsupported live playlist entry"));
        }
    }
    if segments.is_empty() || segments.len() > 20 {
        return Err(ApiError::bad("Invalid live playlist window"));
    }
    Ok(segments)
}

async fn publish(
    Path((camera, file)): Path<(String, String)>,
    request: Request,
) -> ApiResult<StatusCode> {
    let directory = directory(&camera)?;
    fs::create_dir_all(&directory)
        .await
        .map_err(|_| ApiError::internal())?;
    let temp = directory.join(format!(".{}", Uuid::new_v4()));
    if segment(&file) {
        write_body(request.into_body(), &temp, 8 * 1024 * 1024).await?;
    } else if file == "index.m3u8" {
        let data = to_bytes(request.into_body(), 16 * 1024)
            .await
            .map_err(|_| ApiError::bad("Invalid live playlist"))?;
        let text =
            std::str::from_utf8(&data).map_err(|_| ApiError::bad("Invalid live playlist"))?;
        for name in segment_names(text)? {
            if !fs::metadata(directory.join(name))
                .await
                .is_ok_and(|metadata| metadata.is_file())
            {
                return Err(ApiError::conflict("Missing live segment"));
            }
        }
        write_body(data.into(), &temp, 16 * 1024).await?;
    } else {
        return Err(ApiError::missing("Live media unavailable"));
    }
    if fs::rename(&temp, directory.join(&file)).await.is_err() {
        let _ = fs::remove_file(temp).await;
        return Err(ApiError::internal());
    }
    if file == "index.m3u8" {
        let mut entries = fs::read_dir(&directory)
            .await
            .map_err(|_| ApiError::internal())?;
        while let Some(entry) = entries
            .next_entry()
            .await
            .map_err(|_| ApiError::internal())?
        {
            let aged = entry
                .metadata()
                .await
                .ok()
                .and_then(|m| m.modified().ok())
                .and_then(|m| m.elapsed().ok())
                .is_some_and(|a| a > Duration::from_secs(300));
            if aged && entry.file_name().to_str().is_some_and(segment) {
                let _ = fs::remove_file(entry.path()).await;
            }
        }
    }
    Ok(StatusCode::NO_CONTENT)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn public_playlist_only_references_local_transport_streams() {
        assert_eq!(
            segment_names("#EXTM3U\n#EXT-X-VERSION:3\n#EXTINF:2.0,\nsegment-1.ts\n").unwrap(),
            ["segment-1.ts"]
        );
        assert!(segment_names("#EXTM3U\n../private.ts\n").is_err());
        assert!(segment_names(
            "#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI=\"https://example.test/a\"\na.ts\n"
        )
        .is_err());
    }
}
