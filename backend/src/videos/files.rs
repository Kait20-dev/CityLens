//! Video storage: limits, streaming writes, ffprobe validation and free-space checks.
//!
//! User file names never reach the file system: every stored file has a fixed name inside
//! a directory named by the server-generated job UUID.

use std::path::{Path, PathBuf};

use axum::body::Body;
use futures_util::{stream, StreamExt};
use serde_json::{json, Value};
use tokio::io::{AsyncReadExt, AsyncWriteExt};

use crate::ApiError;

const MIB: u64 = 1024 * 1024;
const GIB: u64 = 1024 * MIB;
/// Container formats accepted from ffprobe `format_name`.
const FORMATS: [&str; 5] = ["mov", "mp4", "matroska", "webm", "avi"];

#[derive(Clone, Debug)]
pub(crate) struct Config {
    pub root: PathBuf,
    pub media_root: PathBuf,
    pub max_upload: u64,
    pub max_artifact: u64,
    pub max_duration_sec: f64,
    pub min_free: u64,
    pub ffprobe: String,
    pub lease_ms: i64,
    pub worker_stale_ms: i64,
    pub max_attempts: i64,
}

fn env_number<T: std::str::FromStr>(name: &str, default: T) -> Result<T, String> {
    match std::env::var(name) {
        Ok(v) => v.trim().parse().map_err(|_| format!("Invalid {name}")),
        Err(_) => Ok(default),
    }
}

impl Config {
    pub(crate) fn from_env() -> Result<Self, String> {
        let path = |name: &str, default: &str| {
            PathBuf::from(std::env::var(name).unwrap_or_else(|_| default.into()))
        };
        let config = Self {
            root: path("CITYLENS_VIDEO_ROOT", "videos.local"),
            media_root: path("CITYLENS_MEDIA_ROOT", "media.local"),
            max_upload: env_number("CITYLENS_VIDEO_MAX_UPLOAD_BYTES", 2 * GIB)?,
            max_artifact: env_number("CITYLENS_VIDEO_MAX_ARTIFACT_BYTES", 8 * GIB)?,
            max_duration_sec: env_number("CITYLENS_VIDEO_MAX_DURATION_SEC", 1800.0)?,
            min_free: env_number("CITYLENS_VIDEO_MIN_FREE_BYTES", 2 * GIB)?,
            ffprobe: std::env::var("CITYLENS_FFPROBE").unwrap_or_else(|_| "ffprobe".into()),
            lease_ms: env_number("CITYLENS_VIDEO_LEASE_SECS", 180i64)? * 1000,
            worker_stale_ms: env_number("CITYLENS_VIDEO_WORKER_STALE_SECS", 60i64)? * 1000,
            max_attempts: env_number("CITYLENS_VIDEO_MAX_ATTEMPTS", 3i64)?,
        };
        let sane = config.max_upload >= MIB
            && config.max_artifact >= MIB
            && config.max_duration_sec.is_finite()
            && (1.0..=86_400.0).contains(&config.max_duration_sec)
            && config.lease_ms >= 10_000
            && config.worker_stale_ms >= 5_000
            && (1..=10).contains(&config.max_attempts);
        sane.then_some(config)
            .ok_or_else(|| "Invalid CityLens video settings".into())
    }

    pub(crate) fn job_dir(&self, id: &uuid::Uuid) -> PathBuf {
        self.root.join(id.to_string())
    }

    pub(crate) fn media_dir(&self, key: &str) -> PathBuf {
        self.media_root.join(key)
    }
}

/// Artifacts a worker may store: name, private (job directory) or published (media), limit.
pub(crate) fn artifact(name: &str, config: &Config) -> Option<(bool, u64)> {
    match name {
        "processed.mp4" => Some((true, config.max_artifact)),
        "preview.jpg" => Some((true, 20 * MIB)),
        "trace.jsonl.gz" => Some((false, config.max_artifact)),
        "mask.png" => Some((false, 64 * MIB)),
        _ => None,
    }
}

/// Free bytes on the file system holding `path`; `None` where the platform gives no answer.
#[cfg(unix)]
pub(crate) fn available_space(path: &Path) -> Option<u64> {
    use std::os::unix::ffi::OsStrExt;
    let c_path = std::ffi::CString::new(path.as_os_str().as_bytes()).ok()?;
    let mut stat = std::mem::MaybeUninit::<libc::statvfs>::uninit();
    // SAFETY: `c_path` is a valid NUL-terminated string and `stat` points to writable memory
    // of the exact type statvfs fills; it is read only after a successful return.
    let result = unsafe { libc::statvfs(c_path.as_ptr(), stat.as_mut_ptr()) };
    if result != 0 {
        return None;
    }
    // SAFETY: statvfs returned 0, so the structure is fully initialised.
    let stat = unsafe { stat.assume_init() };
    #[allow(clippy::unnecessary_cast)]
    Some(stat.f_bavail as u64 * stat.f_frsize as u64)
}

#[cfg(not(unix))]
pub(crate) fn available_space(_path: &Path) -> Option<u64> {
    None
}

pub(crate) fn ensure_space(dir: &Path, needed: u64, reserve: u64) -> Result<(), ApiError> {
    match available_space(dir) {
        Some(free) if free < needed.saturating_add(reserve) => Err(ApiError(
            axum::http::StatusCode::INSUFFICIENT_STORAGE,
            "Not enough free disk space for this video".into(),
        )),
        _ => Ok(()),
    }
}

/// Display title from an untrusted client file name: no path, no control characters.
pub(crate) fn display_title(name: Option<&str>) -> Option<String> {
    let base = name?.rsplit(['/', '\\']).next()?;
    let stem = base.rsplit_once('.').map_or(base, |(stem, _)| stem);
    let clean: String = stem
        .chars()
        .map(|c| {
            if c.is_alphanumeric() || " -_.()".contains(c) {
                c
            } else {
                ' '
            }
        })
        .collect::<String>()
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ");
    let clean: String = clean.chars().take(80).collect();
    (!clean.is_empty()).then_some(clean)
}

/// Streams a multipart field into `path`, enforcing `limit`. Removes the file on failure.
pub(crate) async fn write_field(
    mut field: axum::extract::multipart::Field<'_>,
    path: &Path,
    limit: u64,
) -> Result<u64, ApiError> {
    let mut file = tokio::fs::File::create(path)
        .await
        .map_err(|_| ApiError::internal())?;
    let mut written = 0u64;
    let result = async {
        while let Some(chunk) = field
            .chunk()
            .await
            .map_err(|_| ApiError::bad("Upload interrupted or malformed"))?
        {
            written += chunk.len() as u64;
            if written > limit {
                return Err(ApiError(
                    axum::http::StatusCode::PAYLOAD_TOO_LARGE,
                    "Video exceeds the upload size limit".into(),
                ));
            }
            file.write_all(&chunk)
                .await
                .map_err(|_| ApiError::internal())?;
        }
        file.flush().await.map_err(|_| ApiError::internal())?;
        Ok(written)
    }
    .await;
    if result.is_err() {
        drop(file);
        let _ = tokio::fs::remove_file(path).await;
    }
    result
}

/// Streams a raw request body into `path` atomically (temporary name, then rename).
pub(crate) async fn write_body(body: Body, path: &Path, limit: u64) -> Result<u64, ApiError> {
    let temp = path.with_extension("upload.part");
    let mut file = tokio::fs::File::create(&temp)
        .await
        .map_err(|_| ApiError::internal())?;
    let mut stream = body.into_data_stream();
    let mut written = 0u64;
    let result = async {
        while let Some(chunk) = stream.next().await {
            let chunk = chunk.map_err(|_| ApiError::bad("Upload interrupted"))?;
            written += chunk.len() as u64;
            if written > limit {
                return Err(ApiError(
                    axum::http::StatusCode::PAYLOAD_TOO_LARGE,
                    "Artifact exceeds its size limit".into(),
                ));
            }
            file.write_all(&chunk)
                .await
                .map_err(|_| ApiError::internal())?;
        }
        file.sync_all().await.map_err(|_| ApiError::internal())?;
        Ok(written)
    }
    .await;
    drop(file);
    match result {
        Ok(size) => {
            tokio::fs::rename(&temp, path)
                .await
                .map_err(|_| ApiError::internal())?;
            Ok(size)
        }
        Err(error) => {
            let _ = tokio::fs::remove_file(&temp).await;
            Err(error)
        }
    }
}

/// Response body streaming a stored file in 256 KiB chunks.
pub(crate) async fn file_body(path: &Path) -> Result<(Body, u64), ApiError> {
    let file = tokio::fs::File::open(path)
        .await
        .map_err(|_| ApiError::missing("File not found"))?;
    let size = file
        .metadata()
        .await
        .map_err(|_| ApiError::internal())?
        .len();
    let chunks = stream::unfold(file, |mut file| async move {
        let mut buffer = vec![0u8; 256 * 1024];
        match file.read(&mut buffer).await {
            Ok(0) => None,
            Ok(n) => {
                buffer.truncate(n);
                Some((Ok::<_, std::io::Error>(buffer), file))
            }
            Err(error) => Some((Err(error), file)),
        }
    });
    Ok((Body::from_stream(chunks), size))
}

fn rational(value: &Value) -> Option<f64> {
    let (n, d) = value.as_str()?.split_once('/')?;
    let (n, d) = (n.parse::<f64>().ok()?, d.parse::<f64>().ok()?);
    (d > 0.0 && n > 0.0).then(|| n / d)
}

/// Runs ffprobe and returns validated stream facts, or a user-facing rejection.
pub(crate) async fn probe(config: &Config, path: &Path) -> Result<Value, ApiError> {
    let command = tokio::process::Command::new(&config.ffprobe)
        .args([
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
        ])
        .arg(path)
        .kill_on_drop(true)
        .output();
    let output = tokio::time::timeout(std::time::Duration::from_secs(60), command)
        .await
        .map_err(|_| ApiError::bad("Video probing timed out"))?
        .map_err(|_| {
            ApiError(
                axum::http::StatusCode::SERVICE_UNAVAILABLE,
                "ffprobe is not available on the server".into(),
            )
        })?;
    if !output.status.success() {
        return Err(ApiError::bad("File is not a readable video"));
    }
    let data: Value =
        serde_json::from_slice(&output.stdout).map_err(|_| ApiError::bad("Unreadable video"))?;
    facts(config, &data)
}

/// Pure validation of ffprobe JSON (unit tested without ffprobe).
pub(crate) fn facts(config: &Config, data: &Value) -> Result<Value, ApiError> {
    let format = data["format"]["format_name"].as_str().unwrap_or_default();
    if !format.split(',').any(|f| FORMATS.contains(&f)) {
        return Err(ApiError::bad(
            "Unsupported container: use MP4, MOV, MKV, WebM or AVI",
        ));
    }
    let video = data["streams"]
        .as_array()
        .into_iter()
        .flatten()
        .find(|s| s["codec_type"] == "video" && s["disposition"]["attached_pic"] != 1)
        .ok_or_else(|| ApiError::bad("File has no video stream"))?;
    let width = video["width"].as_u64().unwrap_or(0);
    let height = video["height"].as_u64().unwrap_or(0);
    if !(16..=7680).contains(&width) || !(16..=7680).contains(&height) {
        return Err(ApiError::bad("Unsupported video resolution"));
    }
    let duration = data["format"]["duration"]
        .as_str()
        .or_else(|| video["duration"].as_str())
        .and_then(|d| d.parse::<f64>().ok())
        .filter(|d| d.is_finite() && *d > 0.0)
        .ok_or_else(|| ApiError::bad("Video duration is unknown"))?;
    if duration < 1.0 || duration > config.max_duration_sec {
        return Err(ApiError::bad(&format!(
            "Video must last from 1 s to {:.0} s",
            config.max_duration_sec
        )));
    }
    let fps = rational(&video["avg_frame_rate"]).or_else(|| rational(&video["r_frame_rate"]));
    let rotation = video["side_data_list"]
        .as_array()
        .into_iter()
        .flatten()
        .find_map(|s| s["rotation"].as_f64())
        .unwrap_or(0.0);
    Ok(json!({
        "format": format, "codec": video["codec_name"], "width": width, "height": height,
        "fps": fps.map(|f| (f * 1000.0).round() / 1000.0), "duration_sec": duration,
        "rotation": rotation,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn config() -> Config {
        Config {
            root: "v".into(),
            media_root: "m".into(),
            max_upload: GIB,
            max_artifact: GIB,
            max_duration_sec: 600.0,
            min_free: 0,
            ffprobe: "ffprobe".into(),
            lease_ms: 60_000,
            worker_stale_ms: 30_000,
            max_attempts: 3,
        }
    }

    #[test]
    fn titles_drop_paths_and_markup() {
        assert_eq!(
            display_title(Some("C:\\x\\..\\<script>a b.mp4")).as_deref(),
            Some("script a b")
        );
        assert_eq!(display_title(Some("../../.mp4")), None);
        assert_eq!(
            display_title(Some("Невский 1.mov")).as_deref(),
            Some("Невский 1")
        );
    }

    #[test]
    fn accepts_real_video_and_rejects_audio_or_long_files() {
        let ok = json!({"format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": "12.5"},
            "streams": [{"codec_type": "video", "codec_name": "h264", "width": 1920,
                         "height": 1080, "avg_frame_rate": "30000/1001"}]});
        let facts = facts(&config(), &ok).unwrap();
        assert_eq!(facts["fps"], json!(29.97));
        let audio = json!({"format": {"format_name": "mp3", "duration": "3"},
            "streams": [{"codec_type": "audio"}]});
        assert!(super::facts(&config(), &audio).is_err());
        let long = json!({"format": {"format_name": "matroska,webm", "duration": "900"},
            "streams": [{"codec_type": "video", "width": 640, "height": 360}]});
        assert!(super::facts(&config(), &long).is_err());
    }

    #[test]
    fn only_known_artifacts_are_writable() {
        assert!(artifact("processed.mp4", &config()).unwrap().0);
        assert!(!artifact("trace.jsonl.gz", &config()).unwrap().0);
        assert!(artifact("../source.mp4", &config()).is_none());
    }
}
