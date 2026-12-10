//! Локальный HTTP-сервер демонстрационного стенда (только 127.0.0.1).
//!
//! * `GET /` и статические файлы стенда из каталога `demo/`;
//! * `GET /data/<путь>` — документы стенда, вычисляемые ядром (кешируются);
//! * `GET /api/health` — признак живого пересчёта;
//! * `POST /api/evaluate` — пересчёт с изменениями пользователя.
//!
//! Сервер учебный: без TLS и авторизации, слушает только loopback.

use std::collections::HashMap;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use crate::demo::{Demo, EvaluateRequest};

const MAX_BODY: usize = 1 << 20;
const MAX_HEADER_LINES: usize = 100;

struct App {
    demo: Demo,
    root: PathBuf,
    cache: Mutex<HashMap<String, Arc<Vec<u8>>>>,
}

struct Response {
    status: u16,
    content_type: &'static str,
    body: Arc<Vec<u8>>,
}

fn text(status: u16, msg: &str) -> Response {
    let body = serde_json::json!({"error": msg}).to_string().into_bytes();
    Response {
        status,
        content_type: "application/json; charset=utf-8",
        body: Arc::new(body),
    }
}

fn reason(status: u16) -> &'static str {
    match status {
        200 => "OK",
        400 => "Bad Request",
        404 => "Not Found",
        405 => "Method Not Allowed",
        413 => "Payload Too Large",
        _ => "Internal Server Error",
    }
}

fn content_type(path: &Path) -> &'static str {
    match path.extension().and_then(|e| e.to_str()).unwrap_or("") {
        "html" => "text/html; charset=utf-8",
        "js" | "mjs" => "text/javascript; charset=utf-8",
        "css" => "text/css; charset=utf-8",
        "json" | "geojson" | "map" => "application/json; charset=utf-8",
        "svg" => "image/svg+xml",
        "png" => "image/png",
        "txt" | "md" => "text/plain; charset=utf-8",
        _ => "application/octet-stream",
    }
}

/// Безопасное сопоставление URL-пути с файлом внутри `root`.
fn static_path(root: &Path, url_path: &str) -> Option<PathBuf> {
    let rel = url_path.trim_start_matches('/');
    let rel = if rel.is_empty() { "index.html" } else { rel };
    let mut p = root.to_path_buf();
    for seg in rel.split('/') {
        if seg.is_empty() || seg == "." || seg == ".." || seg.contains(['\\', ':']) {
            return None;
        }
        p.push(seg);
    }
    let canon = p.canonicalize().ok()?;
    let root = root.canonicalize().ok()?;
    (canon.starts_with(&root) && canon.is_file()).then_some(canon)
}

impl App {
    fn data(&self, rel: &str) -> Response {
        if let Some(b) = self.cache.lock().ok().and_then(|c| c.get(rel).cloned()) {
            return Response {
                status: 200,
                content_type: "application/json; charset=utf-8",
                body: b,
            };
        }
        match self.demo.document(rel) {
            Ok(Some(v)) => {
                let body = Arc::new(v.to_string().into_bytes());
                if let Ok(mut c) = self.cache.lock() {
                    c.insert(rel.to_string(), body.clone());
                }
                Response {
                    status: 200,
                    content_type: "application/json; charset=utf-8",
                    body,
                }
            }
            Ok(None) => text(404, "unknown document"),
            Err(e) => text(500, &e),
        }
    }

    fn route(&self, method: &str, path: &str, body: &[u8]) -> Response {
        let path = path.split(['?', '#']).next().unwrap_or("/");
        match (method, path) {
            ("GET", "/api/health") => Response {
                status: 200,
                content_type: "application/json; charset=utf-8",
                body: Arc::new(
                    serde_json::json!({"ok": true, "live": true, "synthetic": true})
                        .to_string()
                        .into_bytes(),
                ),
            },
            ("POST", "/api/evaluate") => match serde_json::from_slice::<EvaluateRequest>(body) {
                Ok(req) => match self.demo.evaluate_request(req) {
                    Ok(v) => Response {
                        status: 200,
                        content_type: "application/json; charset=utf-8",
                        body: Arc::new(v.to_string().into_bytes()),
                    },
                    Err(e) => text(400, &e),
                },
                Err(e) => text(400, &format!("bad request body: {e}")),
            },
            ("GET", p) if p.starts_with("/data/") => self.data(&p["/data/".len()..]),
            ("GET", p) => match static_path(&self.root, p) {
                Some(file) => match std::fs::read(&file) {
                    Ok(bytes) => Response {
                        status: 200,
                        content_type: content_type(&file),
                        body: Arc::new(bytes),
                    },
                    Err(_) => text(404, "not found"),
                },
                None => text(404, "not found"),
            },
            _ => text(405, "method not allowed"),
        }
    }
}

fn read_request(stream: &TcpStream) -> Result<(String, String, Vec<u8>), u16> {
    let mut reader = BufReader::new(stream);
    let mut line = String::new();
    reader.read_line(&mut line).map_err(|_| 400u16)?;
    let mut parts = line.split_whitespace();
    let method = parts.next().ok_or(400u16)?.to_string();
    let path = parts.next().ok_or(400u16)?.to_string();
    let mut len = 0usize;
    for _ in 0..MAX_HEADER_LINES {
        let mut h = String::new();
        if reader.read_line(&mut h).map_err(|_| 400u16)? == 0 {
            break;
        }
        let h = h.trim_end();
        if h.is_empty() {
            break;
        }
        if let Some((k, v)) = h.split_once(':') {
            if k.trim().eq_ignore_ascii_case("content-length") {
                len = v.trim().parse().map_err(|_| 400u16)?;
            }
        }
    }
    if len > MAX_BODY {
        return Err(413);
    }
    let mut body = vec![0u8; len];
    reader.read_exact(&mut body).map_err(|_| 400u16)?;
    Ok((method, path, body))
}

fn handle(app: &App, mut stream: TcpStream) {
    let _ = stream.set_read_timeout(Some(Duration::from_secs(15)));
    let resp = match read_request(&stream) {
        Ok((m, p, b)) => app.route(&m, &p, &b),
        Err(code) => text(code, reason(code)),
    };
    let head = format!(
        "HTTP/1.1 {} {}\r\nContent-Type: {}\r\nContent-Length: {}\r\nCache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nConnection: close\r\n\r\n",
        resp.status,
        reason(resp.status),
        resp.content_type,
        resp.body.len()
    );
    let _ = stream.write_all(head.as_bytes());
    let _ = stream.write_all(&resp.body);
    let _ = stream.flush();
}

pub fn serve(port: u16, root: &Path) -> Result<(), String> {
    if !root.join("index.html").is_file() {
        return Err(format!("demo directory not found: {}", root.display()));
    }
    let demo = Demo::new()?;
    // Прогрев: базовый сценарий и индекс.
    let _ = demo.baseline()?;
    let app = Arc::new(App {
        demo,
        root: root.to_path_buf(),
        cache: Mutex::new(HashMap::new()),
    });
    let listener = TcpListener::bind(("127.0.0.1", port))
        .map_err(|e| format!("bind 127.0.0.1:{port}: {e}"))?;
    println!("CityLens Coverage — демонстрационный стенд (СИНТЕТИЧЕСКИЕ ДАННЫЕ)");
    println!("откройте http://127.0.0.1:{port}/  (Ctrl+C — остановить)");
    for stream in listener.incoming() {
        match stream {
            Ok(s) => {
                let app = app.clone();
                std::thread::spawn(move || handle(&app, s));
            }
            Err(e) => eprintln!("accept: {e}"),
        }
    }
    Ok(())
}
